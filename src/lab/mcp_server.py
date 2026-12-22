"""MCP server exposing the lab as structured tools (FR-F1, spec §9).

Run (stdio):  uv run python -m lab.mcp_server   (or ``lab mcp``; both go through ``run_stdio``)

Tools return JSON-serializable dicts so FastMCP emits ``structuredContent``. Unknown jobs and
submission errors raise ``ToolError`` (fail-loud, FR-F3). ``submit`` chooses the backend
(``local``/``skypilot``); job-scoped tools pick the backend the job actually ran on (from its
manifest), mirroring the CLI. ``build_server(lab)`` lets tests inject a Lab at a temp home;
``__main__`` runs the default repo-rooted lab.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import IO, Any

import fastmcp
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from mcp.types import CallToolRequestParams

from lab import __version__, events
from lab._util import parse_duration, unwritable_dest_message, wrap_with_extras
from lab.core import (
    Lab,
    LabError,
    default_lab,
    job_status_view,
    openshift_request,
    refuse_register_backend,
    resolve_backend_profile,
)
from lab.env import load_lab_env
from lab.events import store as events_store
from lab.events.annotate import digest_of, refs_from
from lab.list_view import DEFAULT_LIST_LIMIT, list_view
from lab.manifest import repo_root
from lab.metrics import DEFAULT_MAX_POINTS
from lab.models import JobManifest, JobSpec, ResourceRequest
from lab.queue_view import queue_list_view
from lab.store import JobStore


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


class _StdoutForDiagnostics(io.TextIOBase):
    """``sys.stdout`` while the stdio server runs: text goes to stderr, ``.buffer`` is the
    transport's private copy of the real stdout (the stdio transport wraps ``sys.stdout.buffer``
    when it starts, and nothing else should ever reach that stream)."""

    def __init__(self, transport: IO[bytes]) -> None:
        super().__init__()
        self._transport = transport

    @property
    def buffer(self) -> IO[bytes]:
        return self._transport

    def write(self, s: str) -> int:
        return sys.stderr.write(s)

    def flush(self) -> None:
        sys.stderr.flush()

    def fileno(self) -> int:
        return sys.stderr.fileno()

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True


def run_stdio(server: FastMCP) -> None:
    """Serve ``server`` over stdio with stdout reserved for JSON-RPC.

    Over stdio the server's stdout *is* the protocol stream, and plenty of code a tool reaches
    prints to it: diagnostics written for the CLI's terminal (an export whose artifact fetch
    failed, a teardown falling back to a provider API), libraries, and child processes that
    inherit fd 1. Each such line used to land in the JSON-RPC stream as a non-JSON message. So the
    transport gets a duplicate of the real stdout to itself, and fd 1 — plus any ``print()`` or
    ``sys.stdout`` write, including through a stream object captured before this ran — is pointed
    at stderr, where a stdio client already expects diagnostics.
    """
    sys.stdout.flush()
    transport = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = _StdoutForDiagnostics(transport)
    # No banner: FastMCP's start-up banner is decoration for a human terminal, and rendering it
    # is what asks PyPI for a newer FastMCP — a network call on every agent session's start.
    server.run(show_banner=False)


def _since_cutoff(since: str | None) -> datetime | None:
    """Validate ``since`` and turn it into the cutoff datetime callers reflect back.

    ``events.read`` calls ``parse_duration`` internally with no guard, so a bad duration string
    (``since="garbage"``) would propagate a raw ``ValueError`` out of the tool body (FastMCP
    would still mask it as a ``ToolError``, but with its generic wrapper message rather than a
    clean one). Validating here up front produces a real error before ``events.read`` runs, and
    the same cutoff is threaded through to ``stats``/``report_dict`` so what they report as the
    window (``report``'s markdown header, ``history --stats``'s ``since`` field) reflects what
    was actually applied instead of always reading as unfiltered. Mirrors the CLI's
    ``_since_cutoff`` in ``cli.py``."""
    if since is None:
        return None
    try:
        return events.since_cutoff(since)  # a duration back from now, or an absolute UTC date
    except ValueError as e:
        raise ToolError(f"bad since {since!r}: {e}") from e


def _exclude_self(found: list[events.Event]) -> list[events.Event]:
    """Drop this very tool call's own still-open ledger entry.

    ``EventMiddleware`` opens a call before the tool body runs and only closes it after the
    tool returns, so a ``events.read()`` taken mid-body always sees itself as a dangling
    ``running-or-died`` row, freshest-first, ahead of everything real. Left in, ``history`` and
    ``report`` would always report on themselves. Mirrors the CLI's ``_exclude_self``."""
    current = events.current()
    if current is None:
        return found
    return [e for e in found if e.id != current.id]


class EventMiddleware(Middleware):
    """Record every tool call in the ledger (one open/close pair), leaving results untouched.

    A ``ToolError`` is a *handled* failure — the tool rejecting a bad input the same way a CLI
    ``_fail`` site does — so it's recorded as ``outcome="error"``, matching the spec: "A
    ``ToolError`` records ``outcome:"error"``; anything else propagating out records ``crash``."
    """

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        name = context.message.name
        arguments = context.message.arguments or {}
        with events.record("mcp", name, dict(arguments), error_types=(ToolError,)) as call:
            result = await call_next(context)
            payload = result.structured_content
            try:
                call.ref(**refs_from(payload))
                call.result(**digest_of(payload))
            except Exception as e:  # noqa: BLE001 — annotating must never turn a success into
                # a crash returned to the client for a tool call that actually succeeded.
                events_store.debug(f"annotate failed: {e}")
            return result


def build_server(lab: Lab) -> FastMCP:
    # Belt and braces with `run_stdio`'s show_banner=False: the update check is the banner's
    # only network call, and a stdio server for an agent must make none on start.
    fastmcp.settings.check_for_updates = "off"
    # serverInfo.version is how a client tells which lab it is talking to; FastMCP otherwise
    # reports its own version there.
    mcp: FastMCP = FastMCP("laboratory", version=__version__)
    mcp.add_middleware(EventMiddleware())
    home = lab.home
    store = JobStore(home)

    def _require(job_id: str) -> JobManifest:
        try:
            return store.read_manifest(job_id)
        except FileNotFoundError as e:
            raise ToolError(f"job '{job_id}' not found") from e

    def _lab(backend: str = "local") -> Lab:
        return default_lab(home=home, backend=backend)

    def _lab_for(job_id: str) -> Lab:
        return default_lab(home=home, backend=_require(job_id).backend.provisioner)

    def _manifest_or_mirror(job_id: str) -> tuple[JobManifest, bool]:
        """Local store first; the scheduler's mirrored manifest second (spec §4.3) — the same
        fallback ``job_status_view`` already gives ``status``, extended to the other read-only
        job-scoped tools (metrics/logs/fetch_artifacts) so a deferred job is observable from
        every read surface, not write-only. Returns ``(manifest, mirrored)``; raises ``ToolError``
        when the job is in neither place. Deliberately NOT used by ``cancel`` — a job this project
        never supervised must never look cancellable from here."""
        try:
            return store.read_manifest(job_id), False
        except FileNotFoundError:
            from lab.scheduler.queue import default_queue  # local import: avoids a module cycle

            try:
                mirrored = default_queue().read_mirrored(job_id)
            except Exception as e:  # noqa: BLE001 — a still-landing mirror bug must not crash
                # this tool call; mirrors the CLI's `_read_mirrored` guard for the same
                # `read_mirrored` failure mode.
                raise ToolError(
                    f"job {job_id!r} manifest not yet available "
                    f"(mirror read failed: {e}); try again shortly"
                ) from e
            if mirrored is None:
                raise ToolError(
                    f"job '{job_id}' not found (locally or in the scheduler mirror)"
                ) from None
            return mirrored, True

    def _lab_for_mirrored(job_id: str, manifest: JobManifest) -> tuple[Lab, Path]:
        """A ``Lab`` over the backend that actually ran a job known only via the scheduler
        mirror (not in this project's local ``runs/``).

        The manifest is loaded into a throwaway ``JobStore`` rooted at a fresh temp directory,
        live for this call only — never the real ``runs/`` — so a read (logs/metrics/
        fetch_artifacts) can never leave behind anything ``cancel``/``reconcile`` would later
        mistake for a job this machine genuinely supervises (SkyPilot client/server skew makes a
        cross-machine teardown attempt on such a job actively dangerous; see ``lab._skycompat``).
        Uses ``JobStore.write_manifest``, never ``.create`` — ``create`` also stamps the job into
        the user-global ``~/.lab/jobs/index.jsonl`` ownership ledger (`lab.attribution`), which a
        `reconcile` run from ANY project trusts as proof of local ownership; writing there would
        recreate exactly the false-attribution failure mode CLAUDE.md's 2026-08-20 incident notes
        describe, just from the read side instead of the destroy side.

        Returns ``(lab, tmp_home)``. Unlike the CLI's equivalent (a short-lived, one-shot
        process that lets `atexit` sweep this up once at exit), the MCP server stays up
        serving tool calls indefinitely — an `atexit`-based cleanup here would leak one temp
        directory (inodes, and for `fetch_artifacts`, real R2-downloaded bytes) per mirrored
        call for the life of the process. So `tmp_home` is handed back to the caller, which
        MUST remove it (`shutil.rmtree`) once it is done with the returned `Lab` — see the
        three tool bodies below, each wrapping its call in `try`/`finally`."""
        tmp_home = Path(tempfile.mkdtemp(prefix=f"lab-mcp-mirror-{job_id}-"))
        JobStore(tmp_home).write_manifest(manifest)
        return default_lab(home=tmp_home, backend=manifest.backend.provisioner), tmp_home

    def _lab_for_any(job_id: str) -> tuple[Lab, Path | None]:
        """`_lab_for`, extended with the mirror fallback for read-only job-scoped tools. Never
        used by `cancel` (must stay local-only, see `_manifest_or_mirror`).

        Returns ``(lab, tmp_home)``: ``tmp_home`` is the throwaway directory backing a mirrored
        job's ``Lab`` (see `_lab_for_mirrored`) and must be cleaned up by the caller once done
        with ``lab``; it is ``None`` for a locally-known job, which has nothing to clean up."""
        manifest, mirrored = _manifest_or_mirror(job_id)
        if mirrored:
            return _lab_for_mirrored(job_id, manifest)
        return default_lab(home=home, backend=manifest.backend.provisioner), None

    @mcp.tool
    def submit(
        command: str,
        backend: str = "local",
        cache: bool = False,
        seed: int | None = None,
        code_ref: str = "HEAD",
        cpus: int | None = None,
        memory: str | None = None,
        gpus: int | None = None,
        disk_size: int | None = None,
        accelerators: str | None = None,
        accelerator_pool: str | None = None,
        max_launch_attempts: int | None = None,
        cloud: str | None = None,
        region: str | None = None,
        zone: str | None = None,
        price_cap: float | None = None,
        price_cap_strict: bool = False,
        timeout: str | None = None,
        provision_timeout: str | None = None,
        with_pkg: list[str] | None = None,
        use_spot: bool = False,
        spot_fallback: bool = True,
        allow_dirty: bool = True,
        allow_unknown_config: bool = False,
        preflight: bool = True,
        mount: list[str] | None = None,
        secret_env: list[str] | None = None,
        expires: str | None = None,
    ) -> dict[str, Any]:
        """Submit a job without blocking (backend local|skypilot|cpu|openshift); returns {job_id, cached, status} (FR-A1). cache=True reuses a prior identical succeeded job (FR-B5); with_pkg layers extra runtime packages via uv run --with. provision_timeout (skypilot, e.g. '10m'; per-cloud default: vast 8m, do 12m, gcp 20m; 15m when region/zone is pinned) aborts a host that never reaches UP. use_spot uses spot instances (skypilot); spot_fallback=False makes it spot-only. allow_dirty=False refuses a dirty working tree (default snapshots the diff, FR-B1). disk_size sizes the boot/attached volume in GB (skypilot; DO volume size). cloud picks the skypilot cloud: vast (default) | do | gcp — GCP runs both CPU and GPU jobs (accelerators e.g. 'T4:1'/'L4:1', spot allowed). backend="cpu" provisions a cheap CPU box (DigitalOcean by default, cloud="gcp" to override; default 4 vCPU + 50GB volume, up to 48; --accelerators rejected). region/zone pin where it lands (default: SkyPilot's optimizer picks the cheapest available). price_cap caps compute $/hr, but is NOT a hard ceiling on its own: the optimizer applies it to SkyPilot's catalog, which under-reports Vast ~4x, so a rental can bill above it. The cheapest live Vast offer is checked before launching (an impossible cap fails the submit) and the billed rate is checked after boot (recorded as cost.over_cap); pass price_cap_strict=True to destroy a machine that bills above the cap instead of warning. preflight=False skips the pre-launch credential/quota checks (see the doctor tool). accelerator_pool is a comma-separated fallback list of accelerators tried in order when a launch dies in provisioning (accelerators is attempt 1); max_launch_attempts bounds the attempts. Off by default, and it never raises price_cap — campaign data does not show rotation improving the landing rate, so it is an operator lever, not a default. backend="openshift" submits to the researcher's OpenShift cluster, where the job runs only inside the daily GPU windows (pausing at a window's close and resuming at the next; status shows state "paused" with openshift.paused_reason/next_window_at; a "running" job whose pod cannot start yet says why in openshift.waiting_reason, e.g. a namespace quota or no free GPU). accelerators (e.g. 'H100:2') is optional there — without it the job is CPU-only — and the cloud/placement/price/disk options are refused. mount (['pvc:/abs/path[:ro]']) mounts existing PVCs, secret_env (Secret names, never values) exposes a Secret's keys as env vars, expires ('7d' default, '+36h' or ISO) fails a job not finished by then; these three are openshift-only. timeout there counts running time only. Nothing is billed: cost is a real 0."""
        resources = ResourceRequest(
            cpus=cpus, memory=memory, gpus=gpus, disk_size=disk_size, accelerators=accelerators,
            cloud=cloud, region=region, zone=zone, max_hourly_usd=price_cap,
            price_cap_strict=price_cap_strict,
            accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
            timeout=timeout, provision_timeout=provision_timeout, use_spot=use_spot,
            spot_fallback=spot_fallback,
            openshift=openshift_request(mount, secret_env, expires),
        )
        try:
            provisioner, resources = resolve_backend_profile(backend, resources)
        except LabError as e:
            raise ToolError(str(e)) from e
        the_lab = _lab(provisioner)
        spec = JobSpec(
            code_ref=code_ref,
            command=wrap_with_extras(command, with_pkg),
            seed=seed,
            resources=resources,
            submitted_by="agent",
            allow_unknown_config=allow_unknown_config,
        )
        if cache and (cached_id := the_lab.find_cached(spec)) is not None:
            return {"job_id": cached_id, "cached": True, "status": the_lab.status(cached_id).value}
        try:
            job_id = the_lab.submit(spec, allow_dirty=allow_dirty, preflight=preflight)
        except LabError as e:
            raise ToolError(str(e)) from e
        return {"job_id": job_id, "cached": False, "status": the_lab.status(job_id).value}

    @mcp.tool
    def confirm(
        run_id: str,
        metric: list[str] | None = None,
        rtol: float = 1e-3,
        atol: float = 1e-12,
        wait: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Reproducibility gate (FR-B): re-derive a prior result from its pinned provenance and check it still holds. Relaunches run_id fresh (no cache) from its committed commit, then compares the re-run's final metric(s) against the original's snapshot within tolerance -> verdict 'match'|'drift'|'rerun_failed' with per-metric deltas. Raises ToolError for a non-succeeded or dirty producer (no honest result to re-derive) or a missing baseline. metric restricts which metrics are judged (default: all). wait=False submits the re-run and returns {confirm_id, verdict:'pending'}."""
        # No mirror fallback here (unlike metrics/logs/fetch_artifacts): Lab.confirm() re-reads
        # run_id's manifest itself (self.manifest(orig_id) inside core.py) to build the relaunch,
        # and the relaunch is a brand-new job it persists into *this* Lab's real local store —
        # exactly the kind of write the mirror-read helpers above are built to avoid making up
        # for a job we don't supervise. Loading run_id into a throwaway JobStore the way
        # `_lab_for_mirrored` does would make the new, real, billing confirm-run's own manifest
        # live only in that throwaway dir too (same `self.home` for both), i.e. genuinely
        # unsupervised the moment this call returns — worse than today's ToolError, not better.
        # Making confirm mirror-aware without that trap needs `Lab.confirm` itself to accept a
        # pre-loaded baseline manifest while still writing the new job to the real store, which
        # is a core.py behavior change beyond a read-only fallback — out of scope here.
        _require(run_id)
        try:
            return _lab_for(run_id).confirm(
                run_id, metrics=metric or None, rtol=rtol, atol=atol, wait=wait, timeout=timeout
            )
        except LabError as e:
            raise ToolError(str(e)) from e

    @mcp.tool
    def sweep(
        command: str,
        grid: dict[str, list[Any]] | None = None,
        backend: str = "local",
        seed: int | None = None,
        cpus: int | None = None,
        memory: str | None = None,
        gpus: int | None = None,
        disk_size: int | None = None,
        accelerators: str | None = None,
        accelerator_pool: str | None = None,
        max_launch_attempts: int | None = None,
        cloud: str | None = None,
        region: str | None = None,
        zone: str | None = None,
        price_cap: float | None = None,
        price_cap_strict: bool = False,
        timeout: str | None = None,
        provision_timeout: str | None = None,
        with_pkg: list[str] | None = None,
        use_spot: bool = False,
        spot_fallback: bool = True,
        sweep_max_cost: float | None = None,
        seeds: str | list[int] | None = None,
        shard_size: int | None = None,
        results_file: str = "results.csv",
        seed_column: str = "seed",
        row_key: str | list[str] | None = None,
        allow_unknown_config: bool = False,
        mount: list[str] | None = None,
        secret_env: list[str] | None = None,
        expires: str | None = None,
        embarrassingly_parallel: bool = False,
        optimize: bool = False,
        budget: float | None = None,
        machines: int | None = None,
        max_machines: int = 20,
        work_key: str | None = None,
        cycles_metric: str | None = None,
        image: str | None = None,
        uv_project: str = ".",
        verifier: str | None = None,
        referee: str | None = None,
        live_poll_s: float | None = None,
        yes: bool = False,
        providers: str | list[str] = "vast",
        salad_priority: str = "batch",
        vast_interruptible: bool = False,
        vast_unverified: bool = False,
    ) -> dict[str, Any]:
        """Submit a parameter-grid sweep (one job per point under a sweep_id); {sweep_id, job_ids} (FR-A5). embarrassingly_parallel=True instead runs every (grid cell, seed) as an independent task of ONE fleet run on machines the lab rents directly and returns {sweep_id: run_id, job_ids: [run_id]}; it requires budget (USD, a hard cap: at the cap every machine stops and unfinished tasks are reported) and yes=True (the MCP server has no terminal to confirm the budget at; without yes it refuses and rents nothing). Fixed mode (default) needs accelerators naming one GPU model (e.g. 'RTX_4090') and machines; optimize=True rents/releases live to finish soonest within budget, up to max_machines. work_key names the grid key whose value is a task's work in cycles (default 1 per task); cycles_metric the metric the entrypoint logs as cycles done; image the machines' container image (default vastai/base-image:cuda-12.8.1-auto); uv_project the uv project tasks run in; verifier 'path/file.py:func' checks each result on this machine; referee 'path/file.py:func' makes it a live run: that function on this machine judges messages from running tasks and publishes the value they share (live_poll_s, 1 to 60, default 2, is how often it polls; only with referee); timeout is per task, disk_size per machine; cloud must be unset or 'vast'. providers (a comma list or a list of vast, runpod, salad; default 'vast') names where it rents -- runpod needs RUNPOD_API_KEY (or RUNPOD_API_KEY_FILE), salad SALAD_API_KEY (or SALAD_API_KEY_FILE), SALAD_ORG and SALAD_PROJECT, else it is refused naming the setting; salad_priority (batch|low|medium|high, default batch, the cheapest) applies only with salad in providers. vast_interruptible=True (with vast in providers) rents Vast machines as interruptible (bid) rentals where the bid (min bid x 1.10) bills at most 0.85 x the on-demand price; an outbid machine is destroyed and its task handed out again. vast_unverified=True (with vast in providers) searches unverified Vast hosts too (verified=any). Watch it with status/wait like any job (status's fleet block breaks machines and spend down per provider when it names any but vast). with_pkg layers extra runtime packages via uv run --with. provision_timeout (skypilot, e.g. '10m'; per-cloud default: vast 8m, do 12m, gcp 20m; 15m when region/zone is pinned) aborts a host that never reaches UP. use_spot uses spot instances (skypilot); spot_fallback=False makes it spot-only. price_cap caps compute $/hr per job but is not a hard ceiling on Vast (see submit); price_cap_strict=True destroys a machine that bills above it. sweep_max_cost is an up-front admission cap: the sweep is refused if its total would exceed the daily budget (during-run enforcement is on register_sweep). disk_size sizes the boot/attached volume in GB (skypilot; DO volume size). cloud picks the skypilot cloud: vast (default) | do | gcp. backend="cpu" provisions a cheap CPU box (DigitalOcean by default, cloud="gcp" to override; default 4 vCPU + 50GB volume, up to 48; --accelerators rejected). With seeds + shard_size each cell's seeds are split into shards of at most shard_size, run as independent jobs (own timeout + teardown) and aggregated per cell; returns {sweep_id, cells:[{coords, shard_job_ids, aggregate_ref, seeds_expected, seeds_present, status}]}. results_file/seed_column name the per-run result table and its seed column; row_key (e.g. 'seed,alpha') names the columns identifying a row when an inner-loop axis writes multiple rows per seed. backend="openshift" runs every point on the OpenShift cluster inside its GPU windows, with mount/secret_env/expires as on submit."""
        from lab.scheduler.queue import default_queue

        resources = ResourceRequest(
            cpus=cpus, memory=memory, gpus=gpus, disk_size=disk_size, accelerators=accelerators,
            cloud=cloud, region=region, zone=zone, max_hourly_usd=price_cap,
            price_cap_strict=price_cap_strict,
            accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
            timeout=timeout, provision_timeout=provision_timeout, use_spot=use_spot,
            spot_fallback=spot_fallback,
            openshift=openshift_request(mount, secret_env, expires),
        )
        try:
            provisioner, resources = resolve_backend_profile(backend, resources)
        except LabError as e:
            raise ToolError(str(e)) from e
        the_lab = _lab(provisioner)
        try:
            sweep_id, job_ids = the_lab.sweep(
                wrap_with_extras(command, with_pkg),
                grid or {},
                seed=seed,
                resources=resources,
                sweep_max_cost=sweep_max_cost,
                daily_budget=(
                    default_queue().read_control().budget_usd_per_day
                    if sweep_max_cost is not None
                    else None
                ),
                seeds=seeds,
                shard_size=shard_size,
                results_file=results_file,
                seed_column=seed_column,
                row_key=row_key,
                allow_unknown_config=allow_unknown_config,
                embarrassingly_parallel=embarrassingly_parallel,
                optimize=optimize,
                budget_usd=budget,
                machines=machines,
                max_machines=max_machines,
                work_key=work_key,
                cycles_metric=cycles_metric,
                image=image,
                uv_project=uv_project,
                verifier=verifier,
                referee=referee,
                live_poll_s=live_poll_s,
                yes=yes,
                providers=providers,
                salad_priority=salad_priority,
                vast_interruptible=vast_interruptible,
                vast_unverified=vast_unverified,
            )
        except LabError as e:  # incl. ConfirmationRefused: an MCP call has no terminal to ask at
            raise ToolError(str(e)) from e
        if the_lab.store.has_sweep_plan(sweep_id):
            return {**the_lab.sweep_plan(sweep_id).view(), **the_lab.sweep_extras()}
        return {"sweep_id": sweep_id, "job_ids": job_ids, **the_lab.sweep_extras()}

    @mcp.tool
    def status(job_id: str) -> dict[str, Any]:
        """Return a job's state + timing + cost + teardown_status (FR-A2/FR-I2/FR-C2); cheap to poll (FR-G2). teardown_status "failed" is a money alarm: a paid machine may still be running — call reconcile. "unknown" means the destroy's outcome could not be read (verify against the provider itself, then reconcile); treat any unrecognised value as "unknown", never as success. is_failed_launch=true means the job reached a terminal state without ever really running (failed_launch_reason: never_reached_up / transient_launch_error / price_cap_destroyed) — it cost a slot and no money, so do not count it as an experiment failure; note that cost:null on its own is "not known", never $0, and never the test. age_s is seconds alive, computed for you (never subtract started_at yourself): it counts up while running and freezes at the final lifetime once terminal, and is null before a job starts or when no end time was recorded. Scheduler-launched (deferred) jobs are read from the mirrored manifest (mirrored=true; may be a tick stale)."""
        try:
            view = job_status_view(home, lab.repo, job_id)
        except FileNotFoundError as e:
            raise ToolError(f"job '{job_id}' not found (locally or in the scheduler mirror)") from e
        except LabError as e:  # e.g. an expired OpenShift login: "log in again: oc login"
            raise ToolError(str(e)) from e
        view["started_at"] = _iso(view["started_at"])
        view["ended_at"] = _iso(view["ended_at"])
        view["last_log_at"] = _iso(view["last_log_at"])
        return view

    @mcp.tool
    def wait(
        job_ids: list[str] | None = None,
        sweep: str | None = None,
        timeout: float | str = 600,
        interval: float = 10,
        fail_fast: bool = False,
    ) -> dict[str, Any]:
        """Block until the job(s) (or every job in a sweep) reach a terminal state, up to timeout (seconds or '10m'/'2h'), then return the FR-C2 verdict: {all_terminal, failed_fast, pending, mirrored, teardown_leaks, teardown_unknown, teardown_unconfirmed, jobs}. fail_fast=True returns as soon as any job is failed/timed_out; failed_fast=true whenever fail_fast was set and any job failed/timed_out, even if every job had already finished (offender listed first; pending names still-running — and still-billing — jobs; nothing is cancelled). Non-empty teardown_leaks = a paid machine may still be billing — call reconcile. teardown_unknown = the destroy's outcome could not be read; verify against the provider. teardown_unconfirmed = teardown never recorded either way; treat as suspect, not clean. An OpenShift job's entry also carries gpu_release_problems: run segments whose GPU release was not confirmed (failed/unknown) — not billed and never a leak alarm, but worth a `reconcile`. Scheduler-launched (deferred) job ids work here: they are read from the mirrored manifest and listed in `mirrored` (state may be a scheduler tick stale, and such a wait polls no faster than every 30s)."""
        try:
            timeout_s = parse_duration(timeout)
        except ValueError as e:
            raise ToolError(f"bad timeout {timeout!r}: {e}") from e
        ids = _lab().jobs_in_sweep(sweep) if sweep else list(job_ids or [])
        if not ids:
            raise ToolError("pass job id(s) or sweep=<sweep_id>")
        # Local runs/ OR the scheduler's mirror: a scheduler-launched (deferred) job has no local
        # record, and `_require` alone rejected its id outright. Unlike the read-only tools this
        # deliberately does NOT go through `_lab_for_any`/`_lab_for_mirrored`: their throwaway
        # JobStore holds a frozen snapshot of the mirrored manifest, which `Lab._resolve_manifest`
        # (local store first) would then re-read on every poll — a wait that could never see the
        # job finish. Reading straight from `home` keeps each poll going back to the mirror.
        manifests = [_manifest_or_mirror(j)[0] for j in ids]  # raises ToolError on an unknown id
        return default_lab(home=home, backend=manifests[0].backend.provisioner).wait_summary(
            ids, interval=interval, timeout=timeout_s, fail_fast=fail_fast
        )

    @mcp.tool
    def export(job_or_sweep_id: str, to: str, include_logs: bool = False) -> dict[str, Any]:
        """Export a committable provenance bundle for a job or sweep to a directory: manifests + result tables (results.csv etc.) + resolved config + code diffs (+ sweep plan/cell aggregates), indexed by index.json (files tied to commit/seed/state/spend). Blobs (.npz/checkpoints) and oversized files are excluded and listed under `skipped`. Use this to move the durable subset of runs/ into the analysis repo (field-report #5)."""
        try:
            return lab.export(job_or_sweep_id, Path(to), include_logs=include_logs)
        except LabError as e:
            raise ToolError(str(e)) from e
        except OSError as e:
            if (msg := unwritable_dest_message(to, e)) is None:
                raise
            raise ToolError(f"export: {msg}") from e

    @mcp.tool
    def reconcile() -> dict[str, Any]:
        """Dry-run cloud leak sweep (FR-C2): cross-checks provider instances (Vast rentals, SkyPilot-tracked clusters covering DO/GCP, GCE instances + unattached disks, DO volumes) against local jobs. Read-only — it never destroys anything; run `lab reconcile --apply --yes` at the CLI to clean up (`--apply` alone prompts, and refuses with exit 4 when there is no terminal). Non-empty orphans/sky_orphans/gcp_orphans/gcp_disk_orphans/do_volume_orphans/runpod_orphans/salad_orphans/unsupervised means something may still be billing (`runpod_pass`/`salad_pass` say whether the RunPod and Salad fleet passes ran or were skipped for want of a key; a pass that cannot list its account whole fails the call, like every blind pass). Non-empty openshift_orphans is not money: those segment Jobs hold a shared cluster's GPUs -- other people's time -- so clean them up just as promptly. `gcp_unmatched` lists `lab-*` GCE resources that did NOT match our node shape: they are never destroyed, but if they look like ours the leak passes have gone blind. `openshift_orphans` are lab segment Jobs still holding GPUs (not billed; other people's GPU time) for a job that is already terminal (provably this project's only; `openshift_leftovers` are finished segment Jobs with no live pod, holding nothing -- cleaned by --apply, no alarm; `openshift_other_projects`/`openshift_unattributed` are reported, never destroyed; `openshift_workload_workers` are this project's workload worker Jobs -- the workload controller's to stop, never destroyed, no alarm; `openshift_pass` says ran or why skipped). `gcp_project` names the project actually swept — check it is the one SkyPilot launches into."""
        try:
            return _lab("skypilot").reconcile(apply=False)
        except LabError as e:
            raise ToolError(str(e)) from e

    @mcp.tool
    def doctor(
        cloud: str | None = None,
        accelerators: str | None = None,
        cpus: int | None = None,
        disk_size: int | None = None,
        region: str | None = None,
        zone: str | None = None,
        use_spot: bool = False,
        use_cache: bool = True,
        providers: str | list[str] = "vast",
    ) -> dict[str, Any]:
        """Check whether a launch on this cloud would work, BEFORE it costs a provision — run this when a submit fails to provision, or before the first job on a new cloud/shape. Returns {cloud, ok, checks:[{name,status,detail,fix}], blocking:[...]} where status is ok|warn|fail|skip. cloud="local" (the default backend) returns a trivial ok report: nothing there can fail. Verifies credentials (including SkyPilot's API-server daemon, which does not inherit .env), project, billing, enabled APIs, IAM permissions, and quota for the requested shape, then reports the catalog's instance type and price band. GCP GPU quota is checked at both levels Google enforces: a project can hold regional NVIDIA_*_GPUS quota and still be blocked by a global GPUS_ALL_REGIONS of 0. status="skip" means the check could not answer and is never a blocker; only "fail" is a definitive negative. use_cache=False re-runs every check instead of reusing cached results (e.g. right after fixing credentials or quota). cloud="fleet" checks a sweep with embarrassingly_parallel=True; providers (a comma list or a list of vast, runpod, salad; default 'vast', fleet only) selects whose keys -- and, for runpod/salad, the fleet watcher -- are checked."""
        from lab import doctor as doctor_mod
        from lab.core import default_disk_gb

        try:
            doctor_mod.validate_doctor_cloud(cloud)
            names = doctor_mod.validate_doctor_providers(cloud, providers)
        except LabError as e:
            raise ToolError(str(e)) from e
        resources = ResourceRequest(
            cpus=cpus, disk_size=disk_size, accelerators=accelerators,
            cloud=cloud, region=region, zone=zone, use_spot=use_spot,
        )
        resources = resources.model_copy(update={"disk_size": default_disk_gb(resources)})
        return doctor_mod.doctor_view(cloud, doctor_mod.run_checks(
            cloud, resources, home=home, use_cache=use_cache, repo=lab.repo, providers=names))

    @mcp.tool
    def metrics(
        job_id: str,
        names: list[str] | None = None,
        since_step: int | None = None,
        max_points: int = DEFAULT_MAX_POINTS,
        downsample: bool = False,
    ) -> dict[str, Any]:
        """Query incremental metric series; returns {series:{name:[{step,value,wall_time}]}, max_points, truncated} (FR-D2). BOUNDED by default: each series returns its newest max_points (200) points, and `truncated` names every series that had more as {name: {returned, omitted}} — read it before concluding a run is short. Poll with since_step=<last step seen> for only what is new (cheap: the file is read from the end); downsample=True spreads max_points evenly over the whole series (always keeping the newest point) to see a run's shape; max_points=0 returns every point (can be tens of MB on a long run). Non-finite values (a diverged loss) come back as null. Scheduler-launched (deferred) jobs fall back to the mirrored manifest (spec §4.3), matching `status`; since their logs/metrics only live durably on the scheduler host, this may legitimately return an empty series rather than an error."""
        if max_points < 0:
            raise ToolError(f"max_points must be >= 0 (0 = every point), got {max_points}")
        the_lab, tmp_home = _lab_for_any(job_id)
        try:
            return the_lab.metrics_view(
                job_id, names=names, since_step=since_step,
                max_points=max_points, downsample=downsample,
            )
        finally:
            # The server is long-lived (unlike the CLI's atexit sweep) — a mirrored job's
            # throwaway JobStore dir must be removed right after this call, not left to leak.
            if tmp_home is not None:
                shutil.rmtree(tmp_home, ignore_errors=True)

    @mcp.tool
    def logs(job_id: str, tail: int | None = 100) -> dict[str, Any]:
        """Tail a job's logs; returns {lines: [...]} (FR-D1). tail=N gives the last N lines,
        tail=0 none, tail=None the whole log. Scheduler-launched (deferred) jobs
        fall back to the mirrored manifest (spec §4.3), matching `status`; since their logs only
        live durably on the scheduler host, this may legitimately return an empty list rather
        than an error."""
        the_lab, tmp_home = _lab_for_any(job_id)
        try:
            return {"lines": the_lab.logs(job_id, tail=tail)}
        finally:
            if tmp_home is not None:
                shutil.rmtree(tmp_home, ignore_errors=True)

    @mcp.tool
    def fetch_artifacts(job_id: str, include_checkpoints: bool = False) -> dict[str, Any]:
        """Collect artifacts into runs/<job_id>/; returns {local_paths, artifacts} (FR-E2).
        Scheduler-launched (deferred) jobs fall back to the mirrored manifest (spec §4.3),
        matching `status`, and are first collected into a throwaway temp directory instead of
        runs/<job_id>/ (this project's runs/ never supervised them) — populated from R2 when
        the job's manifest carries an artifacts_uri, empty otherwise. Before that temp
        directory is removed, any collected files are copied into the real runs/<job_id>/
        output/ (no manifest.json is written there, so cancel/reconcile still correctly treat
        the job as not locally supervised) so the returned local_paths remain valid once this
        call has returned — the server is long-lived and can never rely on process-exit cleanup
        timing the way the CLI's one-shot `fetch` does. include_checkpoints=True (openshift
        jobs only; refused for any other backend) also copies the job's checkpoint/ into
        runs/<job_id>/checkpoint/ — it crosses the Kubernetes API proxy, so it warns above
        5 GiB."""
        the_lab, tmp_home = _lab_for_any(job_id)
        try:
            try:
                arts = the_lab.fetch_artifacts(job_id, include_checkpoints=include_checkpoints)
            except LabError as e:
                raise ToolError(str(e)) from e
            if tmp_home is not None and arts:
                # Mirrored job: `arts[*].path` points into `tmp_home`, which is deleted in the
                # `finally` below — before the caller ever sees this call's return value. Copy
                # the bytes into the real, durable runs/<job_id>/output/ first and rewrite the
                # paths to match. Deliberately a plain file copy, never `store.create`/
                # `write_manifest`: writing a manifest.json here would make this mirror-only job
                # look locally supervised to `cancel`/`reconcile` (see `_lab_for_mirrored`).
                real_out = store.output_dir(job_id)
                real_out.mkdir(parents=True, exist_ok=True)
                copied = []
                for a in arts:
                    dest = real_out / a.name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(a.path, dest)
                    copied.append(a.model_copy(update={"path": str(dest)}))
                arts = copied
            return {
                "local_paths": [a.path for a in arts],
                "artifacts": [a.model_dump() for a in arts],
            }
        finally:
            if tmp_home is not None:
                shutil.rmtree(tmp_home, ignore_errors=True)

    @mcp.tool
    def cancel(job_id: str) -> dict[str, Any]:
        """Cancel a job and tear down its machine; returns {state} (FR-A3, FR-C2)."""
        _require(job_id)
        try:
            return {"job_id": job_id, "state": _lab_for(job_id).cancel(job_id).value}
        except LabError as e:  # e.g. the cluster refused an OpenShift cancel; job untouched
            raise ToolError(str(e)) from e

    @mcp.tool
    def sweep_status(sweep_id: str) -> dict[str, Any]:
        """Summarize a sweep's outcomes: preemptions, on-demand fallback, per-point spend."""
        return _lab().sweep_summary(sweep_id)

    @mcp.tool
    def sweep_aggregate(
        sweep_id: str, strict: bool = False, row_key: str | list[str] | None = None
    ) -> dict[str, Any]:
        """Row-concatenate each cell's shard results into one per-cell result; returns the cell view (P1-2). By default rows recovered from non-succeeded shards (timed-out etc.) are included — stamped with a _shard_status column and listed per-cell in seeds_partial. strict=True aggregates succeeded shards only. row_key (e.g. 'seed,alpha') declares the columns identifying a row for sweeps created before row_key existed; it persists onto the plan. Shards' lab.search hits.jsonl files are concatenated per cell too, under the same rules (each cell's hits_ref = path, hits = count; null when no shard searched)."""
        try:
            return _lab().aggregate_sweep(
                sweep_id, include_partial=not strict, row_key=row_key
            ).view()
        except LabError as e:
            raise ToolError(str(e)) from e

    @mcp.tool
    def sweep_retry(sweep_id: str) -> dict[str, Any]:
        """Resubmit only the missing shards of incomplete cells, then re-aggregate (P1-2)."""
        try:
            return _lab().retry_sweep(sweep_id).view()
        except LabError as e:
            raise ToolError(str(e)) from e

    @mcp.tool(name="list")
    def list_jobs(
        spend_alert: float | None = None, limit: int = DEFAULT_LIST_LIMIT
    ) -> dict[str, Any]:
        """List jobs; returns {jobs: [...], jobs_total, jobs_omitted, limit, spend: {...}} (FR-H1, FR-I2). BOUNDED: `jobs` is the newest `limit` (default 100) jobs, oldest-to-newest; `jobs_omitted` says how many older ones were left out, and limit=0 returns every job. `spend` always covers every job, not just the page. `spend` is this project's realized USD so far, derived from the job manifests on every read (there is no meter): landed jobs at their recorded actual cost, still-running jobs at rate x elapsed-so-far (that part is `running_usd`, and it is included in `realized_usd`) BOUNDED by each job's own --timeout (24h when it declares none), because a manifest left at `running` by a dead supervisor would otherwise add money nobody spent on every read; jobs that hit that bound are named in `unsupervised_suspect_jobs` (probably orphaned — confirm with `reconcile`) and the total is a lower bound for them. Jobs whose rate was never readable are named in `unknown_cost_jobs` and left OUT of the total — never counted as $0. `scope` states exactly what is and is not included; read it before quoting the number. spend_alert=<usd> sets a threshold: `spend.alert` stays null until the total reaches it, then carries {threshold_usd, realized_usd, over_by_usd, message}."""
        try:
            return list_view(_lab(), limit=limit, spend_alert=spend_alert)
        except ValueError as e:
            raise ToolError(str(e)) from e

    @mcp.tool(name="ps")
    def ps() -> dict[str, Any]:
        """What's running right now, across every project on this machine — the check to run
        before anything that could disturb a live job. Unlike `list` (this project's own jobs),
        `ps` walks the machine-wide job registry and reports every currently non-terminal job,
        wherever it was submitted from."""
        return _lab().ps()

    from lab.scheduler.models import Guardrails, Triggers
    from lab.scheduler.queue import default_queue
    from lab.scheduler.register import parse_expires, parse_window
    from lab.scheduler.register import register as sched_register
    from lab.scheduler.register import register_sweep as sched_register_sweep
    from lab.scheduler.register import worst_case_cost

    @mcp.tool
    def register(
        command: str,
        expires: str,
        seed: int | None = None,
        cpus: int | None = None,
        memory: str | None = None,
        accelerators: str | None = None,
        cloud: str | None = None,
        timeout: str | None = None,
        window: str | None = None,
        tz: str = "UTC",
        not_before: str | None = None,
        max_hourly: float | None = None,
        offer_query: str | None = None,
        max_cost: float | None = None,
        after: list[str] | None = None,
        gpus: int | None = None,
        accelerator_pool: str | None = None,
        max_launch_attempts: int | None = None,
        region: str | None = None,
        zone: str | None = None,
        price_cap: float | None = None,
        price_cap_strict: bool = False,
        use_spot: bool = False,
        spot_fallback: bool = True,
        hold: bool = False,
        backend: str | None = None,
    ) -> dict[str, Any]:
        """Register a deferred job: launched by the scheduler when all triggers hold (time window HH:MM-HH:MM, Vast price <= max_hourly $/h, after=reg_ids succeeded). expires (+3d / ISO) is the required run-by guardrail; worst-case cost = max_hourly x timeout. cloud picks the skypilot cloud: vast (default) | do | gcp — max_hourly/offer_query gate on Vast offers and are rejected for other clouds. max_hourly is a wait-until trigger; price_cap is the ceiling on the launched machine's compute $/hr (same semantics as submit: not a hard ceiling on Vast, whose rentals can bill above SkyPilot's catalog), and price_cap_strict=True destroys a machine that bills above it — this matters most here, since a deferred job launches unattended and an unnoticed overrun bills longest. region/zone pin placement; use_spot uses spot instances and spot_fallback=False makes it spot-only; accelerator_pool/max_launch_attempts rotate accelerators on a launch that dies in provisioning (off by default, never raises price_cap). hold=True registers it held (state "held"; released with `lab queue release`). backend is not a choice here (the scheduler host launches with its own); backend="openshift" is refused — submit it with backend="openshift" instead, which already waits for the GPU window."""
        from datetime import datetime

        try:
            refuse_register_backend(backend)
        except LabError as e:
            raise ToolError(str(e)) from e
        if accelerators and timeout is None:
            raise ToolError("timeout is required for GPU registrations (it is the cost bound)")
        try:
            expires_at = parse_expires(expires)
            win = parse_window(window, tz) if window else None
            not_before_dt = (
                datetime.fromisoformat(not_before.replace("Z", "+00:00")) if not_before else None
            )
        except ValueError as e:
            raise ToolError(str(e)) from e
        triggers = Triggers(
            not_before=not_before_dt,
            window=win,
            max_hourly_usd=max_hourly,
            offer_query=offer_query,
            after=list(after or []),
        )
        spec = JobSpec(
            command=command,
            seed=seed,
            resources=ResourceRequest(
                cpus=cpus, memory=memory, gpus=gpus, accelerators=accelerators, cloud=cloud,
                region=region, zone=zone, max_hourly_usd=price_cap,
                price_cap_strict=price_cap_strict,
                accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
                timeout=timeout, use_spot=use_spot, spot_fallback=spot_fallback,
            ),
            submitted_by="agent",
        )
        queue = default_queue()
        try:
            # The hold is written before the entry (the commit point), inside `register`, exactly
            # as `lab register --hold` does: a hold written afterwards left an R2 blip's worth of
            # window in which an unheld, eligible registration could launch.
            reg = sched_register(
                lab.repo, queue, spec, triggers,
                Guardrails(expires_at=expires_at, max_cost_usd=max_cost), hold=hold,
            )
        except Exception as e:  # noqa: BLE001
            raise ToolError(str(e)) from e
        return {
            "reg_id": reg.reg_id,
            "state": "held" if hold else reg.state.value,
            "expires_at": _iso(reg.guardrails.expires_at),
            "worst_case_cost_usd": worst_case_cost(triggers, spec.resources),
        }

    @mcp.tool
    def register_sweep(
        command: str,
        grid: dict[str, list[Any]],
        expires: str,
        seed: int | None = None,
        cpus: int | None = None,
        memory: str | None = None,
        accelerators: str | None = None,
        cloud: str | None = None,
        timeout: str | None = None,
        window: str | None = None,
        tz: str = "UTC",
        not_before: str | None = None,
        max_hourly: float | None = None,
        offer_query: str | None = None,
        max_cost: float | None = None,
        sweep_max_cost: float | None = None,
        gpus: int | None = None,
        accelerator_pool: str | None = None,
        max_launch_attempts: int | None = None,
        region: str | None = None,
        zone: str | None = None,
        price_cap: float | None = None,
        price_cap_strict: bool = False,
        use_spot: bool = False,
        spot_fallback: bool = True,
        with_pkg: list[str] | None = None,
        backend: str | None = None,
    ) -> dict[str, Any]:
        """Register a parameter grid as N deferred points sharing one sweep_id + ceiling + bundle;
        the always-on scheduler paces them (subject to triggers and the queue-wide max_concurrent
        control) and stops launching once finished-spend hits sweep_max_cost (it never kills a
        running point). grid is {key: [values]}. expires (+3d / ISO) is the required run-by
        guardrail. cloud: vast (default) | do | gcp — max_hourly/offer_query are Vast-only.
        price_cap/price_cap_strict, region/zone, use_spot/spot_fallback,
        accelerator_pool/max_launch_attempts and gpus apply to every point, with the same
        semantics as on register; with_pkg layers extra runtime packages via uv run --with.
        backend="openshift" is refused (submit/sweep with it instead: it already waits for the
        GPU window); no other backend is a choice here. Returns {sweep_id, count, reg_ids}."""
        from datetime import datetime

        try:
            refuse_register_backend(backend)
        except LabError as e:
            raise ToolError(str(e)) from e
        if accelerators and timeout is None:
            raise ToolError("timeout is required for GPU registrations (it is the cost bound)")
        try:
            expires_at = parse_expires(expires)
            win = parse_window(window, tz) if window else None
            not_before_dt = (
                datetime.fromisoformat(not_before.replace("Z", "+00:00")) if not_before else None
            )
        except ValueError as e:
            raise ToolError(str(e)) from e
        triggers = Triggers(
            not_before=not_before_dt,
            window=win,
            max_hourly_usd=max_hourly,
            offer_query=offer_query,
        )
        queue = default_queue()
        try:
            sweep_id, regs = sched_register_sweep(
                lab.repo, queue, wrap_with_extras(command, with_pkg), grid,
                resources=ResourceRequest(
                    cpus=cpus, memory=memory, gpus=gpus, accelerators=accelerators, cloud=cloud,
                    region=region, zone=zone, max_hourly_usd=price_cap,
                    price_cap_strict=price_cap_strict,
                    accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
                    timeout=timeout, use_spot=use_spot, spot_fallback=spot_fallback,
                ),
                triggers=triggers,
                guardrails=Guardrails(expires_at=expires_at, max_cost_usd=max_cost),
                seed=seed,
                sweep_max_cost=sweep_max_cost,
                daily_budget=queue.read_control().budget_usd_per_day,
                submitted_by="agent",
            )
        except Exception as e:  # noqa: BLE001
            raise ToolError(str(e)) from e
        return {"sweep_id": sweep_id, "count": len(regs), "reg_ids": [r.reg_id for r in regs]}

    @mcp.tool
    def queue_list() -> dict[str, Any]:
        """List deferred registrations: state, cancel_requested, job_id, last skip reason, expiry; scheduler heartbeat age/host/tick_count; heartbeat_paused -- the pause state the *last completed tick* actually observed and acted on (unlike control.paused, which flips the instant a write lands); and scheduler_skew {verdict, host_version, client_version, detail}. verdict host_older or unknown means the always-on scheduler may be silently dropping registration fields it does not know (that is how price_cap was once lost on the deferred path) -- redeploy it before trusting a newer field; treat an unrecognised verdict as unknown. Diagnostic only, never a gate."""
        return queue_list_view(default_queue()).payload  # the same view `lab queue list` emits

    @mcp.tool
    def queue_show(reg_id: str) -> dict[str, Any]:
        """Full registration record (triggers, guardrails, provenance, state history fields)."""
        import json as _json

        try:
            reg = default_queue().get_entry(reg_id)
        except FileNotFoundError as e:
            raise ToolError(f"registration '{reg_id}' not found") from e
        loaded: dict[str, Any] = _json.loads(reg.model_dump_json())
        return loaded

    @mcp.tool
    def queue_cancel(reg_id: str) -> dict[str, Any]:
        """Request cancellation; the scheduler applies it on its next tick (also cancels a launched job)."""
        queue = default_queue()
        try:
            queue.get_entry(reg_id)
        except FileNotFoundError as e:
            raise ToolError(f"registration '{reg_id}' not found") from e
        queue.request_cancel(reg_id)
        return {"reg_id": reg_id, "cancel_requested": True}

    @mcp.tool
    def queue_pause(paused: bool = True) -> dict[str, Any]:
        """Pause/resume all scheduler launches (global switch; heartbeat keeps beating)."""
        queue = default_queue()
        queue.write_control(queue.read_control().model_copy(update={"paused": paused}))
        return {"paused": paused}

    @mcp.tool
    def history(
        limit: int = 50,
        since: str | None = None,
        action: str | None = None,
        job: str | None = None,
        session: str | None = None,
        failures: bool = False,
        all_projects: bool = False,
        full: bool = False,
        stats: bool = False,
    ) -> dict[str, Any]:
        """Read the lab's own event ledger: which commands/tools ran, their outcome, duration,
        ids, cost and — with `full` — the internal trace behind a failure. This is what you
        already tried; it is *not* `logs`, which tails one job's stdout. session restricts to
        one session id (the grouping `LAB_SESSION_ID` or a per-process default provides).
        `stats` returns the aggregate view instead (failure rates per action, ranked error
        signatures, dollars burned)."""
        cutoff = _since_cutoff(since)
        project = None if all_projects else repo_root().name
        found = _exclude_self(
            events.read(
                since=since, project=project, action=action, job=job, session=session,
                # +1 for this call's own open row (`_exclude_self`); a bound lets the reader stop.
                failures_only=failures, limit=limit + 1 if limit > 0 and not stats else None,
            )
        )
        if stats:
            return events.stats_dict(events.stats(found, since=cutoff))
        # Only built when needed: `full=True`'s forensic view cross-references each row's job
        # manifest and logs.txt path (spec: "the ledger is a jumping-off point rather than a
        # silo"). `store` is the same `JobStore(home)` every other tool in this server uses.
        job_store = store if full else None
        return {"events": [events.row(e, full=full, job_store=job_store) for e in found[:limit]]}

    @mcp.tool
    def report(since: str = "7d", all_projects: bool = False) -> dict[str, Any]:
        """A markdown digest of what failed in the window and what it cost — triage table plus
        per-finding attempted/observed/cost. Paste into an issue or hand to a developer."""
        cutoff = _since_cutoff(since)
        project = None if all_projects else repo_root().name
        found = _exclude_self(events.read(since=since, project=project))
        return events.report_dict(found, since=cutoff)

    # ------------------------------------------------------------ workloads (OpenShift)

    def _workloads() -> Any:
        try:
            return _lab("openshift").workloads
        except LabError as e:
            raise ToolError(str(e)) from e

    def _wl(fn: Any) -> Any:
        try:
            return fn()
        except LabError as e:
            raise ToolError(str(e)) from e

    @mcp.tool
    def workload_create(
        command: str,
        max_workers: int,
        accelerators: str | None = None,
        cpus: int | None = None,
        memory: str | None = None,
        mount: list[str] | None = None,
        secret_env: list[str] | None = None,
        max_attempts: int = 3,
        name: str | None = None,
        request_id: str | None = None,
        allow_dirty: bool = True,
        preflight: bool = True,
    ) -> dict[str, Any]:
        """Create a workload on the OpenShift backend: one ID for a growing set of work items, pulled by worker jobs that run `command` (it loops over `lab.workload.items()`); returns {workload_id, replayed, context, namespace}. Add items with workload_append. max_workers bounds items running at once; max_attempts (default 3) is per item. accelerators (e.g. 'H100:1') is optional (CPU-only without it); mount ['pvc:/abs/path[:ro]'] and secret_env (Secret names, never values) work as in submit. request_id makes a retried create return the same workload. allow_dirty=False refuses a dirty tree (default snapshots the diff, FR-B1); preflight=False skips the pre-launch checks."""
        from lab.workloads import create_resources

        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.create(
            command=command,
            resources=create_resources(
                accelerators=accelerators, cpus=cpus, memory=memory, mount=mount,
                secret_env=secret_env),
            max_workers=max_workers, max_attempts=max_attempts, name=name,
            request_id=request_id, allow_dirty=allow_dirty, preflight=preflight))
        return out

    @mcp.tool
    def workload_append(
        workload_id: str, request: dict[str, Any], request_id: str | None = None
    ) -> dict[str, Any]:
        """Append params and items to a workload. request is {request_id, params: [{id, values}], items: [{group, params: [param ids]}]}; request_id (optional) fills the request's own or must equal it. Replay-safe: resending the same request (same request_id) returns the stored receipt with replayed=true and adds nothing, so retry freely after a lost reply."""
        from lab.workloads import apply_request_id

        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.append(workload_id, apply_request_id(request, request_id)))
        return out

    @mcp.tool
    def workload_status(workload_id: str) -> dict[str, Any]:
        """One workload's phase, progress (working / caught_up / finished / cancelled), intake (open/closed), per-state item counts, worker limit, max_attempts, code and lab version."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.status(workload_id))
        return out

    @mcp.tool
    def workload_items(
        workload_id: str,
        state: str | None = None,
        group: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """One page of a workload's items (limit, default 50), optionally only one state or group; pass the returned next_cursor back as cursor for the next page (null: that was the last)."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.items(
            workload_id, states=[state] if state else None, group=group, limit=limit,
            cursor=cursor))
        return out

    @mcp.tool
    def workload_manifest(
        workload_id: str, limit: int = 100, cursor: str | None = None
    ) -> dict[str, Any]:
        """One page of the workload's provenance manifest: its header (phase, complete, code, uv_lock_sha256, item_count) and up to limit items (default 100) with their params; pass the returned next_cursor back as cursor for the next page (null: that was the last)."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.manifest(workload_id, limit=limit, cursor=cursor))
        return out

    @mcp.tool
    def workload_seal(workload_id: str) -> dict[str, Any]:
        """Declare the workload complete: no more appends are accepted."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.seal(workload_id))
        return out

    @mcp.tool
    def workload_list() -> list[dict[str, Any]]:
        """Every workload on the cluster (local=true marks ones this machine created)."""
        wl = _workloads()
        out: list[dict[str, Any]] = _wl(lambda: wl.list_workloads())
        return out

    @mcp.tool
    def workload_pause(workload_id: str) -> dict[str, Any]:
        """Pause a workload: no new items are handed out; running items are asked to stop (saving a checkpoint if they can) and go back to the queue, and the workers exit. Completed results are kept. Idempotent (already=true when it was paused)."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.pause(workload_id))
        return out

    @mcp.tool
    def workload_resume(workload_id: str) -> dict[str, Any]:
        """Undo a pause (workers start again in the next window). Also clears a blocked workload's back-off, paused or not, so a worker is tried at once. Idempotent: on a workload that is not paused it answers already=true."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.resume(workload_id))
        return out

    @mcp.tool
    def workload_cancel(workload_id: str) -> dict[str, Any]:
        """Cancel a workload: every queued item becomes cancelled and nothing more is accepted; running items are stopped. Results already accepted are kept, and one a running item still completes is accepted. Idempotent."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.cancel(workload_id))
        return out

    @mcp.tool
    def workload_retry(workload_id: str, items: list[str] | None = None) -> dict[str, Any]:
        """Put failed items back in the queue with a fresh attempt budget: items (keys 'group/param') or, when omitted, every failed item. Attempt history is kept. An item already queued or running is a no-op (already=true); an unknown, succeeded or cancelled key is an error naming it."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.retry(workload_id, items))
        return out

    @mcp.tool
    def workload_results(
        workload_id: str, to: str | None = None, limit: int = 100, cursor: str | None = None
    ) -> dict[str, Any]:
        """A page of the workload's accepted results (at most limit, default 100): each item's key, group, param_id, params, accepted attempt, result_sha256 (the sha256 of its result.json) and files (how many it lists); pass next_cursor back as cursor for the next page (null: no more). With to (a directory), also downloads that page's results to <to>/<group>/<param_id>/: result.json first, checked against result_sha256, then each file it lists, checked against its sha256 (an identical file already there is skipped; a mismatch is an error naming the file)."""
        wl = _workloads()
        out: dict[str, Any] = _wl(lambda: wl.results(
            workload_id, to=None if to is None else Path(to), limit=limit, cursor=cursor))
        return out

    @mcp.tool
    def workload_wait(
        workload_id: str,
        until: str,
        timeout: float | str = 600,
        poll: str = "30s",
    ) -> dict[str, Any]:
        """Block until the workload is 'caught-up' (everything appended so far is done) or 'finished' (sealed and done); a cancelled workload also ends the wait. timeout is seconds or '10m'/'2h' (default 600s: an MCP call cannot be backgrounded); poll floors at 30s. Returns the status (progress 'cancelled' means it ended without reaching until); on timeout the last status with timed_out=true."""
        from lab.workloads import WaitArgError, WaitTimeout, wait_args

        try:
            args = wait_args(until, timeout, poll)
        except WaitArgError as e:
            raise ToolError(str(e)) from e
        wl = _workloads()
        try:
            out: dict[str, Any] = wl.wait(
                workload_id, until=args.until, timeout_s=args.timeout_s, poll_s=args.poll_s)
            return out
        except WaitTimeout as e:
            return {**e.status, "timed_out": True}
        except LabError as e:
            raise ToolError(str(e)) from e

    return mcp


if __name__ == "__main__":
    # Before default_lab(): the .env carries the cloud project/credentials the backends read.
    load_lab_env(repo_root())
    run_stdio(build_server(default_lab()))
