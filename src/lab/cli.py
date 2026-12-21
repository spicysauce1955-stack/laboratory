"""Human-facing CLI — a thin mirror of the MCP tools (FR-F2). Entry point: ``lab``.

Wired to the local backend by default; structured JSON output mirrors the MCP §9 returns.
"""

from __future__ import annotations

import atexit
import errno
import json
import math
import os
import shutil
import sys
import tempfile
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, NoReturn

import typer

from lab import __version__, events
from lab import notes as lab_notes
from lab._util import (
    atomic_write_text,
    parse_duration,
    unwritable_dest_message,
    wrap_with_extras,
)
from lab.core import (
    ConfirmationRefused,
    Lab,
    LabError,
    default_lab,
    default_disk_gb,
    job_status_view,
    openshift_request,
    orphan_key,
    refuse_register_backend,
    resolve_backend_profile,
)
from lab.env import load_lab_env
from lab.events import store as events_store
from lab.events.annotate import digest_of, refs_from
from lab.events.sanitize import sanitize_argv
from lab.dashboard import DEFAULT_DASHBOARD_ROWS
from lab.list_view import DEFAULT_LIST_LIMIT, list_view
from lab.manifest import git_work_tree, repo_root
from lab.metrics import DEFAULT_MAX_POINTS
from lab.models import JobManifest, JobSpec, ResourceRequest
from lab.queue_view import queue_list_view
from lab.scheduler.models import Guardrails, Triggers
from lab.scheduler.price import PriceFeed
from lab.scheduler.queue import (
    QueueStore,
    UnreadableEntriesError,
    default_queue,
    wait_for_queue_drain,
)
from lab.scheduler.register import parse_expires, parse_window
from lab.scheduler.register import register as sched_register
from lab.scheduler.register import register_sweep as sched_register_sweep
from lab.scheduler.register import worst_case_cost
from lab.scheduler.tick import Scheduler
from lab.store import JobStore

app = typer.Typer(
    help="Laboratory — remote experiment runner (CLI mirror of the MCP tools, spec §9).",
    no_args_is_help=True,
)

# Commands that are long-lived servers, not one-shot calls: a client tears them down with
# SIGTERM/SIGKILL, so `main()`'s post-dispatch close (see its docstring) never runs. Opening a
# ledger call for one of these would leave a permanent dangling `open` every session — exempt
# from compaction, so it accumulates until the 90-day cap, one per agent session, each counting
# as a failure in `--stats`/`lab report`. `mcp` is the only case today; a second long-lived
# command later is a one-line addition here, not a second special case in `_load_env`. (A
# SIGTERM handler was considered instead — it does not cover SIGKILL, so not opening the call in
# the first place is the fix.) The tool calls *inside* the server are still recorded — that's
# `EventMiddleware`'s job in `mcp_server.py`, unaffected by this.
_LONG_LIVED_COMMANDS = frozenset({"mcp"})


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


def _group_action(ctx: typer.Context) -> str:
    """The ledger's action name for this invocation: the leaf subcommand for a two-level group
    dispatch (``lab queue list`` -> ``"queue list"``), or the top-level command name otherwise.

    ``ctx.invoked_subcommand`` only ever resolves to the *immediate* child of the top-level
    group, so a group sub-app's (``queue``, ``scheduler``) own subcommands would otherwise all
    collapse to one indistinguishable action name. This is spec-mandated, not cosmetic: the
    design doc names ``action: "scheduler tick"`` as what the scheduler's systemd timer records.
    The group names are read off ``app.registered_groups`` rather than hardcoded, so a third
    sub-app added later doesn't silently regress back to this bug.
    """
    action = ctx.invoked_subcommand
    assert action is not None  # only called when the caller has already checked this
    group_names = {g.name for g in app.registered_groups if g.name}
    if action in group_names and action in sys.argv:
        rest = sys.argv[sys.argv.index(action) + 1 :]
        leaf = next((tok for tok in rest if not tok.startswith("-")), None)
        if leaf:
            return f"{action} {leaf}"
    return action


@app.callback()
def _load_env(
    # Deliberately bare ``typer.Context``, not ``Context | None``: typer's own parameter-type
    # resolver only special-cases the exact type (it doesn't unwrap ``Optional``), so a Union
    # annotation here makes it try to build a real CLI option for it and crash at startup. The
    # ``None`` default exists only so this function stays callable directly, the way it always
    # was, for unit tests that check `.env`-loading in isolation without going through typer.
    ctx: typer.Context = None,  # type: ignore[assignment]
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Print the installed lab version and exit.",
    ),
) -> None:
    """Apply the git-ignored ``.env`` before any command (cloud creds/project; real env wins).

    ``repo_root()`` honours ``LAB_REPO_DIR``, which matters most on the scheduler host: its
    systemd unit's ``WorkingDirectory`` need not be the repo, and it is the host that most needs a
    service-account key. A cwd-derived lookup found no ``.env`` there and the failure surfaced one
    layer down as an opaque auth error (GCP-CREDS-2).
    """
    load_lab_env(repo_root())
    _warn_if_repo_override_shadows_cwd()
    # Opened here, closed in main(): a killed process leaves a visible dangling `open` line.
    # ``ctx.invoked_subcommand`` (not ``click.get_current_context()`` — typer 0.26 vendors its
    # own click fork under ``typer._click``, entirely disconnected from the top-level ``click``
    # package, so the latter's context stack is always empty here) is already resolved by the
    # time this callback runs: the group dispatches by name before invoking its own callback.
    # Long-lived server commands (``_LONG_LIVED_COMMANDS``) never open a call at all — see that
    # constant's docstring for why.
    if ctx is not None and ctx.invoked_subcommand:
        action = _group_action(ctx)
        if action not in _LONG_LIVED_COMMANDS:
            events.begin("cli", action, {"argv": sanitize_argv(sys.argv[1:])})


def _warn_if_repo_override_shadows_cwd() -> None:
    """Warn when ``LAB_REPO_DIR`` points somewhere other than the work tree you are standing in.

    The override governs ``Lab.repo`` — the tree whose commit is pinned into the manifest and
    whose contents are rsynced as the SkyPilot workdir. That is right on the scheduler host, whose
    cwd is not a repo at all. But a laptop that has it set in ``.env`` and then runs `lab submit`
    from a second checkout or a git worktree would silently launch the *other* tree's code and
    record a commit that never contained the change — FR-B1 provenance wrong with no error
    anywhere. Only fires when cwd really is inside a different work tree, so the scheduler's
    intended use stays quiet.
    """
    override = (os.environ.get("LAB_REPO_DIR") or "").strip()
    if not override:
        return
    here = git_work_tree(Path.cwd())
    if here is not None and here != repo_root():  # cwd IS a work tree, and not the one we'd use
        typer.echo(
            f"warning: LAB_REPO_DIR={override} overrides the repo used for provenance and the "
            f"workdir upload, but you are inside {here}. Jobs will pin and upload "
            f"{repo_root()}, not the tree you are standing in.",
            err=True,
        )


def _lab(backend: str = "local") -> Lab:
    return default_lab(backend=backend)


def _lab_for(job_id: str) -> Lab:
    """Build a Lab over whichever backend actually ran the job (from its manifest)."""
    home = repo_root() / "runs"
    provisioner = JobStore(home).read_manifest(job_id).backend.provisioner
    return default_lab(home=home, backend=provisioner)


def _lab_for_or_fail(job_id: str) -> Lab:
    """`_lab_for`, but a job missing from the local store is a structured error (FR-F3).

    Deliberately does NOT fall back to the scheduler's mirrored manifest the way
    `_lab_for_mirrored_or_fail` does: this is used by `confirm`, which reaches into a live
    backend, and cross-machine SkyPilot client/server version skew (`lab._skycompat`) makes
    acting on a job this machine never locally supervised a real correctness risk, not just an
    inconvenience — see `cancel`'s own docstring."""
    try:
        return _lab_for(job_id)
    except FileNotFoundError:
        msg = (
            f"unknown job id {job_id!r} — not in local runs/ "
            "(for scheduler-launched jobs, `lab status`/`fetch`/`metrics`/`logs` read the "
            "mirrored manifest; this command does not)"
        )
        _emit({"error": msg})
        _fail(2, msg)


class _MirrorReadFailed(Exception):
    """`default_queue().read_mirrored(...)` raised. Carries the original error's text so every
    caller can phrase its own "not yet available" message without repeating the try/except that
    turns a raw crash into that soft message (see `_read_mirrored`)."""


def _read_mirrored(job_id: str) -> JobManifest | None:
    """Read ``job_id`` out of the scheduler's mirrored queue (spec §4.3), or ``None`` if the
    mirror has nothing for it.

    ``read_mirrored`` can currently raise outright on a partial/stub mirrored manifest (a
    separate, in-flight fix elsewhere in ``scheduler/queue.py``/``r2queue.py``); that is not this
    code path's bug to swallow, so it is turned into `_MirrorReadFailed` here, ONCE, rather than
    every caller wrapping its own try/except around the same `read_mirrored` call
    (`_read_mirrored_manifest_or_fail` and `_cancel_redirect_message` used to each do this
    separately, with near-identical degraded messages drifting out of sync).
    """
    from lab.scheduler.queue import default_queue

    try:
        return default_queue().read_mirrored(job_id)
    except Exception as e:  # noqa: BLE001 — a still-landing mirror bug must not crash callers
        raise _MirrorReadFailed(str(e)) from e


def _read_mirrored_manifest_or_fail(job_id: str) -> JobManifest:
    """Look up ``job_id`` in the scheduler's mirrored queue (spec §4.3).

    Raises :class:`FileNotFoundError`, like local ``JobStore.read_manifest``, when the mirror
    has nothing for this job either — so callers can treat "absent everywhere" uniformly.
    """
    try:
        mirrored = _read_mirrored(job_id)
    except _MirrorReadFailed as e:
        msg = f"job {job_id!r} manifest not yet available (mirror read failed: {e}); try again shortly"
        _emit({"error": msg})
        _fail(2, msg)
    if mirrored is None:
        raise FileNotFoundError(job_id)
    return mirrored


def _lab_for_mirrored(job_id: str) -> Lab:
    """`_lab_for`, but falls back to the scheduler's mirrored manifest (spec §4.3) when the job
    never ran locally — the same fallback `job_status_view` already uses for `lab status`.

    Used by `logs`/`metrics`/`fetch`: these only read durable/remote state (R2 artifacts, or
    status the backend itself reports), so building the backend handle from a mirrored
    manifest's ``backend.provisioner`` is safe in a way that acting via `cancel` is not.

    Every backend's own bookkeeping (e.g. `collect_artifacts`/`status` calling
    `store.update_manifest`) assumes a local manifest already exists, which is otherwise true for
    every job this machine has ever touched. A mirror-only job has no such manifest, so it needs
    one seeded somewhere for that bookkeeping to read/write — but NOT into the real local store:
    that would make this job completely indistinguishable from one genuinely supervised by this
    machine, which is exactly what `cancel` (`_lab_for`, reading straight off `runs/`) and
    `reconcile`'s `unsupervised` pass (`Lab.list_jobs`, same directory) both rely on never being
    true for a job only ever launched by the scheduler — see `cancel`'s docstring for why acting
    on one directly is a real correctness risk (SkyPilot client/server skew, `lab._skycompat`),
    and `reconcile`'s module docstring for why a dead-supervisor `running` job would otherwise be
    flagged (and, under `--apply`, destroyed) despite running fine under the scheduler's own
    supervision. So the mirrored manifest is seeded into a throwaway `JobStore` over a fresh temp
    directory instead: `collect_artifacts`/`status` get a local manifest to update exactly as
    they expect, and nothing is ever written under `runs/<job_id>/`. The temp directory is
    cleaned up at process exit (`atexit`) rather than immediately, since the returned `Lab` (and
    its `.store`) must stay valid for the rest of this one-shot CLI invocation.
    """
    home = repo_root() / "runs"
    store = JobStore(home)
    try:
        provisioner = store.read_manifest(job_id).backend.provisioner
    except FileNotFoundError:
        mirrored = _read_mirrored_manifest_or_fail(job_id)
        tmp_home = Path(tempfile.mkdtemp(prefix="lab-mirror-"))
        atexit.register(shutil.rmtree, tmp_home, ignore_errors=True)
        JobStore(tmp_home).write_manifest(mirrored)
        return default_lab(home=tmp_home, backend=mirrored.backend.provisioner)
    return default_lab(home=home, backend=provisioner)


def _mirror_knows(job_id: str) -> bool:
    """Does the scheduler's mirrored queue have a usable manifest for ``job_id``?

    The "is this id real?" half of the mirror fallback, for `wait`'s up-front guard over several
    ids at once (it cannot use `_read_mirrored_manifest_or_fail`, which exits the process). A
    mirror that cannot answer — the `_read_mirrored` degradation, or a partial manifest reading
    as `None` — counts as "does not know", so the id falls through to the same `unknown job
    id(s)` exit 2 it has always produced rather than being silently accepted and then crashing
    mid-wait.
    """
    try:
        return _read_mirrored(job_id) is not None
    except _MirrorReadFailed:
        return False


def _lab_for_wait(job_id: str) -> Lab:
    """The Lab `wait` polls with: the backend that actually ran ``job_id``, over the **real**
    local ``runs/`` home even when the job is known only via the scheduler's mirror.

    Deliberately NOT `_lab_for_mirrored`: that seeds the mirrored manifest into a throwaway
    `JobStore`, which for a one-shot read is exactly right but for a *wait* would be fatal —
    `Lab._resolve_manifest` tries the local store first, so every later poll would re-read that
    frozen snapshot instead of the mirror and the wait could never observe the job reach
    terminal. Nothing is written anywhere here; the mirrored manifest is read only to learn which
    backend to build, and `runs/<job_id>/` stays absent, which is what keeps `cancel` and
    reconcile's `unsupervised` pass correctly treating the job as not locally supervised.

    This builds the Lab from `ids[0]` only, so for a mixed `lab wait <deferred_job> <local_job>`
    it is merely a *default*: `Lab._resolve_manifest` refreshes each job through
    `Lab._backend_for(<that job's own manifest>.backend.provisioner)`. Before a mirror-only id was
    accepted here, `ids[0]` was always locally supervised and the two could not disagree; now they
    can, and routing off `ids[0]` would refresh a local job through SkyPilot — whose
    dead-supervisor branch tears down a cluster that never existed and raises a false exit-3
    "a paid machine may still be billing". See `Lab._backend_for`.
    """
    try:
        return _lab_for(job_id)
    except FileNotFoundError:
        provisioner = _read_mirrored_manifest_or_fail(job_id).backend.provisioner
        return default_lab(home=repo_root() / "runs", backend=provisioner)


def _lab_for_mirrored_or_fail(job_id: str) -> Lab:
    """`_lab_for_mirrored`, but a job missing from both local runs/ and the mirror is a
    structured error (FR-F3)."""
    try:
        return _lab_for_mirrored(job_id)
    except FileNotFoundError:
        msg = (
            f"unknown job id {job_id!r} — not in local runs/ and not in the scheduler's "
            "mirrored queue"
        )
        _emit({"error": msg})
        _fail(2, msg)


def _json_default(o: Any) -> Any:
    """``json.dumps`` hook for what it cannot encode: dates as ISO-8601 (``T`` separator, the
    form the MCP tools return), anything else as ``str`` — which is what this used to do for
    datetimes too, printing ``2026-11-19 10:24:56+00:00`` on the CLI and ``…T10:24:56…`` over
    MCP for the same field."""
    if isinstance(o, date):  # datetime is a date subclass
        return o.isoformat()
    return str(o)


def _finite(obj: Any) -> Any:
    """``obj`` with every non-finite float (NaN, ±Infinity) replaced by ``None``, recursively.

    Python's ``json`` writes those as bare ``NaN``/``Infinity`` tokens, which are not JSON: a
    strict parser (``jq``, ``JSON.parse``) rejects the whole payload, so one diverged loss made
    ``lab metrics`` unreadable. ``null`` is what the MCP tools return for the same value.
    """
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def _dumps(obj: Any) -> str:
    """Strict JSON for anything the CLI prints or writes for a caller to parse."""
    try:
        return json.dumps(obj, indent=2, default=_json_default, allow_nan=False)
    except ValueError:  # a non-finite float somewhere: the rare case pays for the walk
        return json.dumps(_finite(obj), indent=2, default=_json_default, allow_nan=False)


def _emit(obj: Any) -> None:
    """Print a command's JSON payload, and annotate the open ledger call with its ids/digest.

    Nearly every command funnels its result through here, which makes it the one place to learn
    what a call produced without touching each command. Output is strict JSON (``null`` for a
    non-finite float) with ISO-8601 timestamps — see :func:`_dumps`.
    """
    call = events.current()
    if call is not None:
        try:
            call.ref(**refs_from(obj))
            call.result(**digest_of(obj))
        except Exception as e:  # noqa: BLE001 — annotating the ledger must never fail a command
            events_store.debug(f"annotate failed: {e}")
    typer.echo(_dumps(obj))


def _fail(code: int, cause: BaseException | str | None = None) -> NoReturn:
    """Exit with ``code``, recording why in the ledger, then raise the ``typer.Exit`` every
    call site already raised before this task.

    Not ``raise typer.Exit(code) from e``-and-catch-it-in-main: click's own dispatcher special-
    cases ``Exit`` and converts it straight to a return value even with ``standalone_mode=False``
    (see ``main``'s docstring), discarding the exception — and its ``__cause__`` — before any
    caller-level ``except`` could ever see it. So the reason is recorded explicitly, here, at the
    point it's known, instead of being reconstructed after the fact.
    """
    if cause is not None:
        if isinstance(cause, BaseException):
            events.note("cli.error", type=type(cause).__name__, message=str(cause))
        else:
            events.note("cli.error", type="Exit", message=cause)
    raise typer.Exit(code=code)


def _parse_grid(items: list[str]) -> dict[str, list[str]]:
    """Parse repeated `--grid key=v1,v2,...` options into {key: [values]}.

    Values stay strings — the experiment (e.g. Hydra) coerces types, so the lab doesn't guess.
    """
    grid: dict[str, list[str]] = {}
    for item in items:
        if "=" not in item:
            raise typer.BadParameter(f"--grid expects key=v1,v2,... (got {item!r})")
        key, vals = item.split("=", 1)
        key = key.strip()
        values = [v.strip() for v in vals.split(",") if v.strip()]
        if not values:
            raise typer.BadParameter(f"--grid {key!r} has no values")
        if key in grid:
            raise typer.BadParameter(f"--grid {key!r} given more than once")
        grid[key] = values
    return grid


@app.command()
def submit(
    command: str = typer.Option(..., "--command", "-c", help="entrypoint, e.g. 'python experiments/x.py'"),
    backend: str = typer.Option("local", "--backend", help="local | skypilot | cpu | openshift"),
    cloud: str | None = typer.Option(None, "--cloud", help="vast | do | gcp (default vast; --backend cpu defaults to do)"),
    cache: bool = typer.Option(False, "--cache", help="reuse a prior succeeded identical job (FR-B5)"),
    seed: int | None = typer.Option(None, help="explicit seed (recorded in the manifest)"),
    code_ref: str = typer.Option("HEAD", help="git ref to pin"),
    cpus: int | None = typer.Option(None),
    memory: str | None = typer.Option(None, help="e.g. 8 or 8+ (GB)"),
    gpus: int | None = typer.Option(None),
    disk_size: int | None = typer.Option(None, "--disk-size", help="boot/attached volume size in GB (skypilot; DO volume size). cpu backend defaults to 50"),
    accelerators: str | None = typer.Option(None, "--accelerators", help="sky-catalog name, e.g. RTX4090:1 — no underscore (required for Vast)"),
    accelerator_pool: str | None = typer.Option(None, "--accelerator-pool", help="comma-separated accelerators to fall through when a launch dies in provisioning, e.g. 'RTX4090:1,RTX3090:1'. --accelerators is attempt 1. Off by default; never raises --price-cap"),
    max_launch_attempts: int | None = typer.Option(None, "--max-launch-attempts", help="bound on launch attempts (default: pool size, else 1; max 6). Each extra attempt can cost a full provisioning timeout"),
    timeout: str | None = typer.Option(
        None, help="hard wall-clock cap, e.g. 2h / 30m / 45s — on overrun the job is killed, the "
        "machine torn down, and the run marked timed_out (FR-I1)"
    ),
    provision_timeout: str | None = typer.Option(None, "--provision-timeout", help="abort if the host doesn't reach UP in time, e.g. 10m (skypilot; default per-cloud: vast 8m, do 12m, gcp 20m; 15m when --region/--zone is pinned)"),
    region: str | None = typer.Option(None, "--region", help="pin the cloud region, e.g. europe-west1 (skypilot; default: the optimizer picks)"),
    zone: str | None = typer.Option(None, "--zone", help="pin the zone, e.g. europe-west1-b (skypilot)"),
    price_cap: float | None = typer.Option(None, "--price-cap", help="ceiling on compute $/hr, applied by SkyPilot's optimizer against its own catalog estimate — on Vast that catalog under-reports ~4x, so the rental can bill above this"),
    price_cap_strict: bool = typer.Option(False, "--price-cap-strict", help="destroy the machine if the rental bills above --price-cap (default: warn and keep running)"),
    with_pkg: list[str] = typer.Option(None, "--with", help="extra runtime package(s) for this job (repeatable; layered via uv run --with)"),
    spot: bool = typer.Option(False, "--spot", help="use spot/interruptible instances (skypilot)"),
    no_fallback: bool = typer.Option(
        False, "--no-fallback", "--spot-only",
        help="with --spot, do NOT fall back to on-demand if spot is scarce (wait/skip instead)",
    ),
    no_dirty: bool = typer.Option(
        False, "--no-dirty",
        help="refuse to launch from a dirty working tree (default: snapshot the diff, FR-B1)",
    ),
    no_preflight: bool = typer.Option(
        False, "--no-preflight",
        help="skip the pre-launch credential/quota checks (see `lab doctor`)",
    ),
    allow_unknown_config: bool = typer.Option(
        False, "--allow-unknown-config",
        help="don't fail the job when the entrypoint reports it ignored some config keys",
    ),
    mount: list[str] = typer.Option(
        None, "--mount",
        help="openshift: mount an existing PVC into the job, PVC:/abs/path[:ro] (repeatable)",
    ),
    secret_env: list[str] = typer.Option(
        None, "--secret-env",
        help="openshift: expose a Kubernetes Secret's keys as env vars, by Secret NAME "
        "(repeatable; the values never leave the cluster)",
    ),
    expires: str | None = typer.Option(
        None, "--expires",
        help="openshift: fail the job if it has not finished by then — a duration from submit "
        "(7d, +36h) or an ISO time (default 7d)",
    ),
) -> None:
    """Submit a job without blocking; prints {job_id, cached, status} (FR-A1).

    Provenance is fail-closed (FR-B1): the manifest always pins a real commit, and a dirty tree is
    snapshotted into a reproducible diff (pass --no-dirty to refuse instead). On --timeout overrun
    the job is killed, the machine torn down, and the run marked timed_out with the wall in its
    end_reason.
    """
    resources = ResourceRequest(
        cpus=cpus, memory=memory, gpus=gpus, disk_size=disk_size, accelerators=accelerators,
        cloud=cloud, region=region, zone=zone, max_hourly_usd=price_cap,
        price_cap_strict=price_cap_strict,
        accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
        timeout=timeout, provision_timeout=provision_timeout, use_spot=spot,
        spot_fallback=not no_fallback,
        openshift=openshift_request(mount, secret_env, expires),
    )
    try:
        provisioner, resources = resolve_backend_profile(backend, resources)
    except LabError as e:  # e.g. --backend cpu with --accelerators, unknown --cloud (FR-F3)
        _emit({"error": str(e)})
        _fail(1, e)
    lab = _lab(provisioner)
    spec = JobSpec(
        code_ref=code_ref,
        command=wrap_with_extras(command, with_pkg),
        seed=seed,
        resources=resources,
        submitted_by="human",
        allow_unknown_config=allow_unknown_config,
    )
    if cache and (cached_id := lab.find_cached(spec)) is not None:
        _emit({"job_id": cached_id, "cached": True, "status": lab.status(cached_id).value})
        return
    try:
        job_id = lab.submit(spec, allow_dirty=not no_dirty, preflight=not no_preflight)
    except LabError as e:  # fail-loud, actionable (FR-F3)
        _emit({"error": str(e)})
        _fail(1, e)
    _emit({"job_id": job_id, "cached": False, "status": lab.status(job_id).value})


@app.command()
def confirm(
    run_id: str = typer.Argument(..., help="the run to re-derive and verify"),
    metric: list[str] = typer.Option(
        None, "--metric", help="metric(s) to judge (repeatable; default: every baseline metric)"
    ),
    rtol: float = typer.Option(1e-3, "--rtol", help="relative tolerance for a match"),
    atol: float = typer.Option(1e-12, "--atol", help="absolute tolerance for a match (float noise floor)"),
    no_wait: bool = typer.Option(
        False, "--no-wait", help="submit the fresh re-run and return its id without comparing"
    ),
    timeout: float | None = typer.Option(
        None, help="seconds to wait for the re-run (default: no limit)"
    ),
) -> None:
    """Re-derive a prior result from its pinned provenance and check it still holds (FR-B).

    Relaunches the run fresh (no cache) and compares its final metric(s) against the original within
    tolerance: match / drift / rerun_failed. Refuses a non-succeeded or dirty producer outright.
    Exits non-zero unless the verdict is 'match' (or '--no-wait'), so it can gate a writeup.
    """
    lab = _lab_for_or_fail(run_id)
    try:
        result = lab.confirm(
            run_id, metrics=metric or None, rtol=rtol, atol=atol, wait=not no_wait, timeout=timeout
        )
    except LabError as e:  # the gate (non-succeeded/dirty) and missing-baseline are fail-loud
        _emit({"error": str(e)})
        _fail(1, e)
    _emit(result)
    if result["verdict"] not in {"match", "pending"}:
        _fail(1, f"confirm verdict: {result['verdict']!r}")


@app.command()
def sweep(
    command: str = typer.Option(..., "--command", "-c", help="entrypoint, e.g. 'python experiments/x.py'"),
    grid: list[str] = typer.Option([], "--grid", "-g", help="key=v1,v2,... (repeatable; optional when --seeds is given)"),
    backend: str = typer.Option("local", "--backend", help="local | skypilot | cpu | openshift"),
    cloud: str | None = typer.Option(None, "--cloud", help="vast | do | gcp (default vast; --backend cpu defaults to do)"),
    seed: int | None = typer.Option(None),
    cpus: int | None = typer.Option(None),
    memory: str | None = typer.Option(None),
    gpus: int | None = typer.Option(None),
    disk_size: int | None = typer.Option(None, "--disk-size", help="boot/attached volume size in GB per job (skypilot; DO volume size). cpu backend defaults to 50"),
    accelerators: str | None = typer.Option(None, "--accelerators"),
    accelerator_pool: str | None = typer.Option(None, "--accelerator-pool", help="comma-separated accelerators to fall through when a launch dies in provisioning, e.g. 'RTX4090:1,RTX3090:1'. --accelerators is attempt 1. Off by default; never raises --price-cap"),
    max_launch_attempts: int | None = typer.Option(None, "--max-launch-attempts", help="bound on launch attempts (default: pool size, else 1; max 6). Each extra attempt can cost a full provisioning timeout"),
    timeout: str | None = typer.Option(None, help="wall-clock per job, e.g. 2h"),
    provision_timeout: str | None = typer.Option(None, "--provision-timeout", help="abort a host that doesn't reach UP in time, e.g. 10m (skypilot; default per-cloud: vast 8m, do 12m, gcp 20m; 15m when --region/--zone is pinned)"),
    region: str | None = typer.Option(None, "--region", help="pin the cloud region for every job, e.g. europe-west1 (skypilot)"),
    zone: str | None = typer.Option(None, "--zone", help="pin the zone for every job, e.g. europe-west1-b (skypilot)"),
    price_cap: float | None = typer.Option(None, "--price-cap", help="ceiling on compute $/hr per job, applied against SkyPilot's catalog estimate (Vast rentals can bill above it)"),
    price_cap_strict: bool = typer.Option(False, "--price-cap-strict", help="destroy the machine if the rental bills above --price-cap (default: warn and keep running)"),
    with_pkg: list[str] = typer.Option(None, "--with", help="extra runtime package(s) per job (repeatable; layered via uv run --with)"),
    spot: bool = typer.Option(False, "--spot", help="use spot/interruptible instances (skypilot)"),
    no_fallback: bool = typer.Option(
        False, "--no-fallback", "--spot-only",
        help="with --spot, do NOT fall back to on-demand if spot is scarce (wait/skip instead)",
    ),
    sweep_max_cost: float | None = typer.Option(None, "--sweep-max-cost", help="up-front admission cap in USD: refuse the sweep if its total would exceed your daily budget (cost-safety); during-run enforcement is on register-sweep"),
    seeds: str | None = typer.Option(None, "--seeds", help="seed set as a range '0-31' or comma list '0,1,2'; declares seeds as a sharded axis (P1-2)"),
    shard_size: int | None = typer.Option(None, "--shard-size", help="max seeds per sub-job; each cell's seeds are split into shards of this size"),
    results_file: str = typer.Option("results.csv", "--results-file", help="per-run row-structured result file to aggregate per cell"),
    seed_column: str = typer.Option("seed", "--seed-column", help="column in --results-file identifying each row's seed"),
    row_key: str | None = typer.Option(
        None, "--row-key",
        help="comma-separated columns identifying a result row, e.g. 'seed,alpha' when an "
        "inner-loop axis writes multiple rows per seed (default: the seed column alone)",
    ),
    allow_unknown_config: bool = typer.Option(
        False, "--allow-unknown-config",
        help="don't fail jobs when the entrypoint reports it ignored some config keys",
    ),
    mount: list[str] = typer.Option(
        None, "--mount",
        help="openshift: mount an existing PVC into the job, PVC:/abs/path[:ro] (repeatable)",
    ),
    secret_env: list[str] = typer.Option(
        None, "--secret-env",
        help="openshift: expose a Kubernetes Secret's keys as env vars, by Secret NAME "
        "(repeatable; the values never leave the cluster)",
    ),
    expires: str | None = typer.Option(
        None, "--expires",
        help="openshift: fail the job if it has not finished by then — a duration from submit "
        "(7d, +36h) or an ISO time (default 7d)",
    ),
    embarrassingly_parallel: bool = typer.Option(
        False, "--embarrassingly-parallel",
        help="run every (grid cell, seed) as an independent task of ONE fleet run on machines "
        "the lab rents directly (on --providers), under a hard --budget (one run id; --timeout "
        "is per task, --disk-size per machine)",
    ),
    optimize: bool = typer.Option(
        False, "--optimize",
        help="with --embarrassingly-parallel: rent/release machines live to finish soonest "
        "within --budget (default: a fixed fleet of --machines x one --accelerators model)",
    ),
    budget: float | None = typer.Option(
        None, "--budget",
        help="with --embarrassingly-parallel (required): hard cap in USD; at the cap every "
        "machine stops and unfinished tasks are reported",
    ),
    machines: int | None = typer.Option(
        None, "--machines", help="fleet size of a fixed fleet (required without --optimize)"
    ),
    max_machines: int = typer.Option(
        20, "--max-machines", help="most machines a fleet run rents at once (--optimize)"
    ),
    work_key: str | None = typer.Option(
        None, "--work-key",
        help="grid key whose value is a task's work in cycles (default: every task is 1 cycle)",
    ),
    cycles_metric: str | None = typer.Option(
        None, "--cycles-metric",
        help="metric the entrypoint logs as cycles done, for live per-machine rates",
    ),
    image: str | None = typer.Option(
        None, "--image",
        help="container image of fleet machines (default vastai/base-image:cuda-12.8.1-auto)",
    ),
    uv_project: str = typer.Option(
        ".", "--uv-project", help="uv project (relative to the repo) each fleet task runs in"
    ),
    verifier: str | None = typer.Option(
        None, "--verifier",
        help="path/to/file.py:func(result_dir) -> bool, run on this machine for every result",
    ),
    referee: str | None = typer.Option(
        None, "--referee",
        help="a live run: this function on this machine judges messages from running tasks and "
        "publishes the value they share (docs/guides/fleet.md, Live tasks)",
    ),
    live_poll_s: float | None = typer.Option(
        None, "--live-poll-s",
        help="seconds between the live run's polls of task messages, 1 to 60 (default 2)",
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y",
        help="accept the fleet run's --budget without a prompt (required with no terminal; "
        "without it there exits 4)",
    ),
    providers: str = typer.Option(
        "vast", "--providers",
        help="with --embarrassingly-parallel: comma-separated providers to rent on, of vast, "
        "runpod, salad (default vast); runpod needs RUNPOD_API_KEY (or RUNPOD_API_KEY_FILE), "
        "salad SALAD_API_KEY (or SALAD_API_KEY_FILE), SALAD_ORG and SALAD_PROJECT",
    ),
    salad_priority: str = typer.Option(
        "batch", "--salad-priority",
        help="with salad in --providers: batch | low | medium | high, the priority Salad "
        "machines are rented at (default batch, the cheapest)",
    ),
    vast_interruptible: bool = typer.Option(
        False, "--vast-interruptible",
        help="with vast in --providers: rent Vast machines as interruptible (bid) rentals "
        "where the bid (min bid x 1.10) bills at most 0.85 x the on-demand price; an outbid "
        "machine is destroyed and its task handed out again",
    ),
    vast_unverified: bool = typer.Option(
        False, "--vast-unverified",
        help="with vast in --providers: search unverified Vast hosts too (verified=any; "
        "their dead-launch and boot rates are not measured yet)",
    ),
) -> None:
    """Submit a parameter-grid sweep: one job per point under a sweep_id (FR-A5). A seeds-only
    sweep (no --grid) is one cell sharded over --seeds.

    With --embarrassingly-parallel the whole grid x seeds is instead ONE fleet run on directly
    rented machines (Vast unless --providers names others), bounded by --budget: it prints the
    budget to stderr and asks (exit 4 with no terminal and no --yes), then prints
    {sweep_id, count: 1, job_ids: [run_id]} -- plus `warnings` when the preflight found
    something that does not block (e.g. a stale fleet watcher on a RunPod run)."""
    resources = ResourceRequest(
        cpus=cpus, memory=memory, gpus=gpus, disk_size=disk_size, accelerators=accelerators,
        cloud=cloud, region=region, zone=zone, max_hourly_usd=price_cap,
        price_cap_strict=price_cap_strict,
        accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
        timeout=timeout, provision_timeout=provision_timeout, use_spot=spot,
        spot_fallback=not no_fallback,
        openshift=openshift_request(mount, secret_env, expires),
    )
    try:
        provisioner, resources = resolve_backend_profile(backend, resources)
    except LabError as e:  # e.g. --backend cpu with --accelerators (FR-F3)
        _emit({"error": str(e)})
        _fail(1, e)
    lab = _lab(provisioner)
    try:
        sweep_id, job_ids = lab.sweep(
            wrap_with_extras(command, with_pkg),
            _parse_grid(grid),
            seed=seed,
            resources=resources,
            sweep_max_cost=sweep_max_cost,
            # only consult the control budget when there's a cap to admit against (avoids an
            # unnecessary queue read on every plain sweep)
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
    except ConfirmationRefused as e:
        # Nothing was created. Exit 4 (reconcile --apply's contract for the same refusal), so a
        # script can tell "needs --yes" from a real error.
        typer.echo(str(e), err=True)
        _emit({"aborted": True, "error": str(e)})
        _fail(ConfirmationRefused.exit_code, e)
    except LabError as e:
        # A sweep refused partway also names the sweep_id + ids it already launched.
        _emit({"error": str(e), **getattr(e, "details", {})})
        _fail(1, e)
    if lab.store.has_sweep_plan(sweep_id):
        plan = lab.sweep_plan(sweep_id)
        _emit({**plan.view(), **lab.sweep_extras()})
    else:
        _emit({"sweep_id": sweep_id, "count": len(job_ids), "job_ids": job_ids,
               **lab.sweep_extras()})


@app.command()
def export(
    target_id: str = typer.Argument(..., help="a job id or a sweep-... id"),
    to: Path = typer.Option(..., "--to", help="destination directory for the bundle"),
    logs: bool = typer.Option(False, "--logs", help="also include per-job logs.txt (redacted)"),
) -> None:
    """Export a committable provenance bundle: manifests + result tables + resolved config +
    code diffs (+ sweep plan/aggregates), with an index.json tying files to commits and spend.

    The part of git-ignored runs/ that belongs in version control next to the paper — excluded
    blobs are listed in the index under `skipped`, never silently dropped (field-report #5).
    """
    try:
        _emit(_lab().export(target_id, to, include_logs=logs))
    except LabError as e:
        _emit({"error": str(e)})
        _fail(1, e)
    except OSError as e:
        if (msg := unwritable_dest_message(to, e)) is None:
            raise
        _emit({"error": f"export: {msg}"})
        _fail(1, e)


@app.command()
def lint(
    command: str = typer.Option(..., "--command", "-c", help="entrypoint, e.g. 'python experiments/x.py'"),
    grid: list[str] = typer.Option([], "--grid", "-g", help="key=v1,v2,... (repeatable)"),
    key: list[str] = typer.Option([], "--key", help="extra override key(s) to check (repeatable)"),
    seeds: str | None = typer.Option(
        None, "--seeds",
        help="the --seeds a sharded sweep will use; checks the seeds= key it appends to each shard",
    ),
) -> None:
    """Pre-submit check: will the entrypoint accept the override keys a sweep passes?

    When the script declares its keys with `get_overrides(known={...})`, lint checks against that
    declaration — the keys it will refuse at runtime (`check: "declared"`). Otherwise it falls
    back to a grep for keys the source never mentions (`check: "heuristic"`), the
    silent-dropped-override trap (field-report #1). Exits 1 on findings.
    """
    from lab.lint import lint_keys
    from lab.sharding import parse_seeds

    script = next((tok for tok in command.split() if tok.endswith(".py")), None)
    if script is None or not Path(script).exists():
        msg = f"could not find a .py entrypoint in {command!r} to lint"
        _emit({"error": msg})
        _fail(2, msg)
    keys = list(_parse_grid(grid)) + list(key)
    if seeds is not None:
        try:
            parse_seeds(seeds)
        except ValueError as e:
            raise typer.BadParameter(f"bad --seeds {seeds!r}: {e}") from e
        keys.append("seeds")  # what `lab sweep --seeds` appends to every shard (seed axis key)
    result = lint_keys(Path(script).read_text(), keys)
    _emit({"script": script, "checked_keys": sorted(set(keys)), **result})
    if missing := result["missing_keys"]:
        what = "undeclared" if result["check"] == "declared" else "unreferenced"
        _fail(1, f"lint: {len(missing)} {what} config key(s): {missing}")


@app.command()
def mcp() -> None:
    """Run the MCP server on stdio (the command scaffolded into ``.mcp.json``)."""
    from lab.mcp_server import build_server, run_stdio

    run_stdio(build_server(default_lab()))  # stdout is the JSON-RPC stream; diagnostics -> stderr


@app.command()
def init(
    check: bool = typer.Option(
        False, "--check", help="Report what init would do and exit non-zero if anything is stale."
    ),
) -> None:
    """Scaffold this project to drive the lab: MCP server, skill, example entrypoint, ignores."""
    from lab.init import scaffold

    report = scaffold(Path.cwd(), check=check)
    for warning in report.get("warnings", []):
        print(f"warning: {warning}", file=sys.stderr)
    for dest in report["conflicts"]:
        copy = f"{dest}.new" if f"{dest}.new" in report.get("new_copies", []) else None
        if check:
            beside = f"; `lab init` would write the current version beside it as {copy}"
            msg = f"{dest} differs from the version lab ships and would be left as-is"
        else:
            beside = f"; the current version is beside it as {copy}"
            msg = f"{dest} differs from the version lab ships and was left as-is"
        print(f"warning: {msg}{beside if copy else ''}", file=sys.stderr)
    if report.get("skill_changed"):
        # The one file whose content is *instructions*. A silent refresh is how a capability can
        # ship and still be recorded as impossible eight days later, so say it out loud — on
        # stderr, leaving stdout the JSON report a caller parses.
        moved = report.get("from_version") or "an earlier version"
        print(
            f"note: the laboratory skill changed ({moved} -> {report.get('to_version')}). "
            "Re-read it before your next run — especially "
            "\"Corrections — things that are no longer true\", which retires advice you may "
            "still be following.",
            file=sys.stderr,
        )
    _emit(report)
    if check and not report["ok"]:
        stale = len(report["created"]) + len(report["refreshed"]) + len(report["merged"])
        conflicts = len(report["conflicts"])
        _fail(
            1,
            f"init --check: scaffold is stale ({stale} file(s) would change, "
            f"{conflicts} conflict(s) need a hand merge)",
        )


@app.command()
def status(job_id: str) -> None:
    """Show a job's state + cost + teardown_status (FR-A2, FR-I2, FR-C2); scheduler-launched
    jobs fall back to the mirrored manifest (spec §4.3). Same shape as the MCP status tool.

    Two derived fields save you the arithmetic: `is_failed_launch` (terminal but never really
    ran — never priced, a transient launch error, or destroyed over its price cap; it cost a slot
    and no money, so don't count it as an experiment failure) and `age_s` (seconds alive, frozen
    at the final lifetime once terminal). Never subtract `started_at` from a date yourself, and
    never read `cost: null` as $0 — it means "not known".
    """
    try:
        _emit(job_status_view(repo_root() / "runs", repo_root(), job_id))
    except FileNotFoundError:
        msg = f"unknown job id {job_id!r}"
        _emit({"error": msg})
        _fail(2, msg)
    except LabError as e:  # e.g. an expired OpenShift login: "log in again: oc login"
        _emit({"error": str(e)})
        typer.echo(f"lab status: {e}", err=True)
        _fail(1, e)


@app.command()
def logs(job_id: str, tail: int = typer.Option(100, help="last N lines (0 = none)")) -> None:
    """Tail a job's logs (FR-D1); scheduler-launched jobs fall back to the mirrored manifest
    (spec §4.3), same as `lab status`."""
    try:
        lines = _lab_for_mirrored_or_fail(job_id).logs(job_id, tail=tail)
    except LabError as e:  # e.g. an OpenShift controller that cannot be reached
        typer.echo(f"lab logs: {e}", err=True)
        _fail(1, e)
    for line in lines:
        typer.echo(line)


@app.command()
def note(
    job_id: str | None = typer.Argument(None, help="the job this is about, if there is one"),
    text: str = typer.Option(..., "--text", "-m", help="what you concluded, in your own words"),
    kind: str = typer.Option(
        "NOTE", "--kind", help=f"one of: {', '.join(lab_notes.KINDS)} (free text is fine too)"
    ),
    usd: float | None = typer.Option(None, "--usd", help="dollars this cost, if it cost any"),
    sweep: str | None = typer.Option(None, "--sweep", help="the sweep this is about"),
    agent: str | None = typer.Option(
        None,
        "--agent",
        help="mark the note as agent-written. Bare `--agent=` (or `--agent=agent`) records "
        "author \"agent\"; `--agent NAME` / `--agent=NAME` records NAME as the author. A "
        "value-less `--agent` with nothing after it (not even `=`) is rejected: unlike a plain "
        "boolean flag, this option always consumes the next token as its value, so `--agent -m "
        "...` would otherwise silently swallow `-m` — write `--agent=` instead.",
    ),
    last: bool = typer.Option(
        False, "--last",
        help="attach this note to the most recent failure, so the next run that hits it sees it",
    ),
    extra_args: list[str] = typer.Argument(
        default_factory=list,
        hidden=True,
        help="(internal) catches a stray token so a real mistake gets a clear error, not a raw "
        "click parse failure",
    ),
) -> None:
    """Record what went wrong (or surprised you) next to the run's own logs.

    Files the note in `runs/<job_id>/notes.jsonl` beside `logs.txt` and in a user-global index,
    so it travels with the run into an export bundle *and* is readable from another project. A
    note with no job id is still worth writing — a submit that dies before provisioning never
    gets one, and those are often the notes worth most.
    """
    # `--agent` is parsed as an ordinary value-bearing option, never a boolean flag — so its value
    # is bound directly by click/typer at parse time and never touches `job_id`'s positional slot
    # or `extra_args`, regardless of where `--agent`/`--agent NAME` falls on the command line.
    # There is no shape-based guessing here: `job_id` (and any genuinely stray token) are parsed
    # exactly as declared.
    if agent is not None and agent.startswith("-"):
        # click has no concept of "this option's value looks like it was actually another flag"
        # — given `--agent -m foo`, it binds `-m` to `--agent` as a plain string and leaves `foo`
        # dangling. That is a real, silent misparse risk this option's own shape can't rule out,
        # so catch the one shape a real agent name never has (a leading `-`) and fail loudly
        # instead of filing a note under a bogus author.
        msg = (
            f"--agent got {agent!r}, which looks like another flag rather than an agent name. "
            "--agent always consumes the next token as its value now (no bare, value-less form "
            "followed by another flag) — write --agent= for an unnamed agent, or --agent=NAME "
            "to name it."
        )
        _emit({"error": msg})
        _fail(2, msg)
    author = "human" if agent is None else ("agent" if agent == "" else agent)
    if extra_args:
        joined = " ".join(repr(a) for a in extra_args)
        msg = (
            f"unexpected extra argument(s): {joined}. If this was meant as the note text, "
            "pass it with -m/--text (it looks like that flag was left off)."
        )
        _emit({"error": msg})
        _fail(2, msg)
    facets: dict[str, Any] = {}
    home = repo_root() / "runs"
    if job_id is not None:
        try:
            manifest = JobStore(home).read_manifest(job_id)
            facets = lab_notes.facets_of(manifest)
        except Exception:  # noqa: BLE001 — annotating an unknown job is still allowed
            facets = {}
    # A signature cannot be typed by hand: the ledger masks a message before signing it, so the
    # key computed from what was printed is not the key the digest groups by. `--last` reads it
    # back off the ledger, which is what makes the push loop closeable by a person at all.
    signature = lab_notes.last_failure_signature() if last else None
    written = lab_notes.write(
        text=text, job_id=job_id, sweep_id=sweep, kind=kind, usd=usd,
        author=author, facets=facets, home=home,
        signature=signature,
    )
    if written is None:
        _fail(1, "could not record the note (notes disabled, or the store is unwritable)")
    _emit({
        "note_id": written.id,
        "kind": written.kind,
        "job_id": written.job_id,
        "signature": written.signature,
    })


@app.command()
def notes(
    job_id: str | None = typer.Argument(None, help="only notes about this job"),
    kind: str | None = typer.Option(None, "--kind", help="only this kind"),
    limit: int | None = typer.Option(None, "--limit", "-n", help="most recent N"),
    fmt: str = typer.Option("json", "--format", help="json | md (a TEAM-LOG table)"),
    all_projects: bool = typer.Option(False, "--all-projects", help="not just this project"),
    include_retired: bool = typer.Option(False, "--include-retired", help="show retired notes"),
    retire: str | None = typer.Option(None, "--retire", help="retire this note id"),
    reason: str | None = typer.Option(None, "--reason", help="why it is no longer true"),
) -> None:
    """Read the notes people left, or retire one that has stopped being true.

    Retiring matters more than it looks: a channel that never retires anything distributes stale
    advice, which is the failure this whole feature exists to stop.
    """
    if retire is not None:
        if not reason:
            msg = "--retire needs --reason (what changed, so the next reader knows)"
            _emit({"error": msg})
            _fail(2, msg)
        try:
            retired = lab_notes.retire(retire, reason=reason)
        except KeyError:
            msg = f"unknown note id {retire!r}"
            _emit({"error": msg})
            _fail(2, msg)
        _emit({"note_id": retired.id, "retired": retired.retired})
        return
    found = lab_notes.search(
        project=None if all_projects else lab_notes.local_project_name(),
        job_id=job_id, kind=kind, limit=limit, include_retired=include_retired,
    )
    if fmt == "md":
        typer.echo(lab_notes.as_markdown(found))
        return
    _emit({"notes": [n.to_record() for n in found]})


@app.command()
def history(
    limit: int = typer.Option(50, "--limit", "-n", help="most recent N calls"),
    since: str | None = typer.Option(None, "--since", help="window: a duration back from now (2d / 30m / 3h30m) or an absolute UTC date (2026-09-06)"),
    action: str | None = typer.Option(None, "--action", help="filter to one command/tool"),
    job: str | None = typer.Option(None, "--job", help="calls that touched this job id"),
    session: str | None = typer.Option(None, "--session", help="filter to one session id"),
    failures: bool = typer.Option(False, "--failures", help="only calls that did not succeed"),
    all_projects: bool = typer.Option(False, "--all-projects", help="across every project"),
    full: bool = typer.Option(False, "--full", help="include params and the failure trace"),
    stats: bool = typer.Option(False, "--stats", help="aggregate view instead of rows"),
) -> None:
    """Read the lab's own event ledger — what was run, what it did, why it failed.

    This is *not* `lab logs`, which tails one job's stdout.
    """
    cutoff = _since_cutoff(since)
    project = None if all_projects else repo_root().name
    found = events.read(
        since=since, project=project, action=action, session=session, job=job,
        # +1: room for this call's own open row, which `_exclude_self` drops. A bound lets the
        # reader stop at the newest day file that satisfies it instead of parsing the ledger.
        failures_only=failures, limit=limit + 1 if limit > 0 and not stats else None,
    )
    found = _exclude_self(found)
    if not stats:
        found = found[:limit]
    if stats:
        _emit(events.stats_dict(events.stats(found, since=cutoff)))
        return
    # Only built when needed: `--full`'s forensic view cross-references each row's job manifest
    # and logs.txt path (spec: "the ledger is a jumping-off point rather than a silo").
    job_store = JobStore(repo_root() / "runs") if full else None
    _emit({"events": [events.row(e, full=full, job_store=job_store) for e in found]})


def _exclude_self(found: list[events.Event]) -> list[events.Event]:
    """Drop this very invocation's own still-open call.

    `_load_env` opens this command's own ledger entry before its body runs, and the matching
    close only lands after the body returns (in `main`) — so a `read()` taken mid-body always
    sees itself as a dangling `running-or-died` row, freshest-first, ahead of everything real.
    Left in, `lab history`/`lab report` would always report on themselves.
    """
    current = events.current()
    if current is None:
        return found
    return [e for e in found if e.id != current.id]


def _since_cutoff(since: str | None) -> datetime | None:
    """Validate ``--since`` and turn it into the cutoff datetime the display layer wants.

    ``events.read`` calls ``parse_duration`` internally with no guard, so a bad duration string
    (``--since garbage``) propagated a raw ``ValueError`` all the way out as an unhandled
    traceback — the same class of input ``wait``'s ``--timeout`` already guards (see below).
    Validating here, before ``events.read`` ever runs, produces a real ``BadParameter`` message
    instead. The returned cutoff is reused by both commands so what they display as the window
    (``report``'s markdown header, ``history --stats``'s ``since`` field) reflects what was
    actually applied rather than always reading as unfiltered.

    ``events.since_cutoff`` accepts an absolute UTC date/time as well as a duration back from
    now: three ledger records show someone investigating an incident reaching for ``--since
    2026-09-06`` and getting ``could not convert string to float``, which is the wrong answer to
    the most natural thing to type while reading a ledger by date.
    """
    if since is None:
        return None
    try:
        return events.since_cutoff(since)
    except ValueError as e:
        raise typer.BadParameter(f"bad --since {since!r}: {e}") from e


@app.command()
def report(
    since: str = typer.Option("7d", "--since", help="window: a duration back from now (7d / 3h30m) or an absolute UTC date (2026-09-06)"),
    all_projects: bool = typer.Option(False, "--all-projects", help="across every project"),
    out: str | None = typer.Option(None, "--out", help="write to this file instead of stdout"),
) -> None:
    """A pasteable markdown digest of what failed and what it cost (field-report shaped)."""
    cutoff = _since_cutoff(since)
    project = None if all_projects else repo_root().name
    found = _exclude_self(events.read(since=since, project=project))
    text = events.report(found, since=cutoff)
    if out:
        try:
            Path(out).write_text(text)
        except OSError as e:
            msg = f"lab report --out {out!r}: could not write file ({e})"
            _emit({"error": msg})
            _fail(1, msg)
        _emit({"written": out})
        return
    typer.echo(text)


@app.command()
def metrics(
    job_id: str,
    name: list[str] = typer.Option(None, "--name", "-n", help="filter to these metric names"),
    since_step: int | None = typer.Option(None, help="only points with step > since_step"),
    max_points: int = typer.Option(
        DEFAULT_MAX_POINTS, "--max-points", min=0,
        help="points per series: the newest N (0 = every point). What was cut is reported "
        "under `truncated`",
    ),
    downsample: bool = typer.Option(
        False, "--downsample",
        help="spread --max-points evenly over the whole series (always keeping the newest point) "
        "instead of returning only the newest",
    ),
) -> None:
    """Query a job's incremental metric series (FR-D2 — the early-kill loop); scheduler-launched
    jobs fall back to the mirrored manifest (spec §4.3), same as `lab status`.

    Bounded by default: each series returns its newest --max-points (200) points, and
    `truncated` names every series that had more ({returned, omitted}). Poll with --since-step
    for what's new; --downsample for the shape of a whole run; --max-points 0 for everything.
    """
    try:
        view = _lab_for_mirrored_or_fail(job_id).metrics_view(
            job_id, names=name or None, since_step=since_step,
            max_points=max_points, downsample=downsample,
        )
    except LabError as e:  # e.g. an OpenShift controller that cannot be reached
        _emit({"error": str(e)})
        _fail(1, e)
    _emit(view)


@app.command()
def fetch(
    job_id: str,
    include_checkpoints: bool = typer.Option(
        False, "--include-checkpoints",
        help="openshift: also copy the job's checkpoint/ (warns above 5 GiB: it crosses the "
        "Kubernetes API proxy)",
    ),
) -> None:
    """Collect artifacts into runs/<job_id>/; prints local paths (FR-E2). Artifacts live in R2
    regardless of which machine ran the job, so scheduler-launched jobs fall back to the
    mirrored manifest (spec §4.3), same as `lab status`.

    A mirror-only job's `Lab` is built over a throwaway temp `JobStore` (see
    `_lab_for_mirrored`'s docstring), so its artifacts initially land under that temp directory,
    not this project's own `runs/<job_id>/output/` — and the temp directory is removed via
    `atexit`, after this process exits. Left alone, the `local_paths` reported here would point
    into a directory that is gone by the time anything can actually read them back, defeating
    the point of `fetch`. So any artifact not already under this project's own `runs/` is copied
    (plain file copy — never `manifest.json`, which is what would make `cancel`/`reconcile`'s
    unsupervised-job pass start treating this job as locally supervised; see
    `_lab_for_mirrored`) into the real `runs/<job_id>/output/` before the paths are reported.
    """
    try:
        arts = _lab_for_mirrored_or_fail(job_id).fetch_artifacts(
            job_id, include_checkpoints=include_checkpoints
        )
    except LabError as e:  # --include-checkpoints off openshift; an unreachable controller
        _emit({"error": str(e)})
        _fail(1, e)
    real_runs = (repo_root() / "runs").resolve()
    real_out = real_runs / job_id / "output"
    local_paths: list[str] = []
    for a in arts:
        src = Path(a.path).resolve()
        if src.is_relative_to(real_runs):
            # Already durable — this machine actually ran the job locally.
            local_paths.append(str(src))
            continue
        dest = real_out / a.name  # `a.name` is `path`'s slash-path relative to output/
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        local_paths.append(str(dest))
    _emit({"local_paths": local_paths, "artifacts": [a.model_dump() for a in arts]})


@app.command()
def cancel(job_id: str) -> None:
    """Cancel a job and tear down its machine (FR-A3, FR-C2).

    Deliberately does NOT fall back to the mirrored manifest the way `logs`/`metrics`/`fetch`
    do: cancelling reaches into a live backend from this machine, and cross-machine SkyPilot
    client/server version skew (`lab._skycompat`) makes acting on a job this machine never
    locally supervised a real correctness risk. A scheduler-launched job is cancelled by
    registering the cancellation with the scheduler instead (`lab queue cancel <reg_id>`,
    applied on its next tick, within 60s) — so a job absent from local `runs/` but present in
    the mirror gets a redirect to that command instead of a generic "unknown job id".
    """
    try:
        the_lab = _lab_for(job_id)
    except FileNotFoundError:
        msg = _cancel_redirect_message(job_id)
        _emit({"error": msg})
        _fail(2, msg)
    try:
        state = the_lab.cancel(job_id)
    except LabError as e:  # e.g. the cluster refused the cancel: the job was left as it was
        _emit({"error": str(e)})
        _fail(1, e)
    _emit({"job_id": job_id, "state": state.value})


def _cancel_redirect_message(job_id: str) -> str:
    """The error `cancel` gives for a job absent from local `runs/`: tells apart a job this
    machine has never heard of at all from one that IS real, just launched elsewhere by the
    scheduler — which needs `lab queue cancel`, never a local `cancel` attempt (see `cancel`'s
    docstring). Best-effort: a `read_mirrored` crash on a not-yet-fixed partial manifest (a
    separate, in-flight fix elsewhere) must not crash `cancel`'s own error path, so it degrades
    to a plain "could not check" message instead of asserting the job is unknown outright
    (`_read_mirrored` is where that degradation actually happens — shared with
    `_read_mirrored_manifest_or_fail`, not reimplemented here). The later `list_entries()` call
    (finding the matching registration, for a friendlier redirect) gets the same treatment: a
    transient queue-store error there degrades to the generic "scheduler-launched, reg_id not
    found" message rather than propagating a raw exception out of `cancel`.
    """
    from lab.scheduler.queue import default_queue

    generic = (
        f"unknown job id {job_id!r} — not in local runs/ and not in the scheduler's mirrored "
        "queue either (for scheduler-launched jobs, `lab status`/`fetch`/`metrics`/`logs` read "
        "the mirrored manifest)"
    )
    try:
        mirrored = _read_mirrored(job_id)
    except _MirrorReadFailed as e:
        return (
            f"job {job_id!r} is not in local runs/, and its mirrored manifest could not be read "
            f"({e}) — try again shortly, or check `lab queue list` for a matching registration"
        )
    if mirrored is None:
        return generic
    try:
        reg_id = next(
            (r.reg_id for r in default_queue().list_entries() if r.job_id == job_id), None
        )
    except Exception:  # noqa: BLE001 — a transient queue-store error must not crash `cancel`
        reg_id = None
    if reg_id is not None:
        return (
            f"job {job_id!r} is scheduler-launched (registration {reg_id!r}) — cancel it with "
            f"`lab queue cancel {reg_id}` (applied on the scheduler's next tick, within 60s); "
            "`lab cancel` does not act on jobs this machine never locally supervised"
        )
    return (
        f"job {job_id!r} is scheduler-launched — cancel it via `lab queue cancel` for the "
        "registration that launched it (its reg_id could not be found in the current queue)"
    )


@app.command(name="sweep-status")
def sweep_status(sweep_id: str) -> None:
    """Summarize a sweep's outcomes: preemptions, on-demand fallback, per-point spend."""
    _emit(_lab().sweep_summary(sweep_id))


@app.command(name="sweep-aggregate")
def sweep_aggregate(
    sweep_id: str,
    strict: bool = typer.Option(
        False, "--strict",
        help="only aggregate succeeded shards (exclude recovered rows from timed-out/failed "
        "shards; those rows carry a _shard_status column and show up in seeds_partial)",
    ),
    row_key: str | None = typer.Option(
        None, "--row-key",
        help="declare the columns identifying a result row (e.g. 'seed,alpha') for sweeps "
        "created before --row-key existed; persisted onto the plan for future aggregates",
    ),
) -> None:
    """Row-concatenate each cell's shard results into one per-cell result (P1-2). By default
    partial rows from non-succeeded shards are included (stamped + listed in seeds_partial).
    Shards' lab.search hits.jsonl are concatenated per cell too (cell hits_ref / hits)."""
    try:
        plan = _lab().aggregate_sweep(sweep_id, include_partial=not strict, row_key=row_key)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(1, e)
    _emit(plan.view())


@app.command(name="sweep-retry")
def sweep_retry(sweep_id: str) -> None:
    """Resubmit only the missing shards of incomplete cells, then re-aggregate (P1-2)."""
    try:
        plan = _lab().retry_sweep(sweep_id)
    except LabError as e:
        _emit({"error": str(e), **getattr(e, "details", {})})
        _fail(1, e)
    _emit(plan.view())


@app.command(name="list")
def list_jobs(
    spend_alert: float | None = typer.Option(
        None, "--spend-alert", metavar="USD",
        help="warn on stderr when this project's realized spend has reached USD. Derived from "
        "the job manifests on every read (no meter): landed jobs at their actual cost, running "
        "jobs at rate x elapsed-so-far bounded by their own --timeout (24h if unset), so a "
        "manifest abandoned at running by a dead supervisor cannot inflate the total — those are "
        "named in spend.unsupervised_suspect_jobs. Jobs whose rate was never readable are named "
        "in spend.unknown_cost_jobs, never counted as $0.",
    ),
    limit: int = typer.Option(
        DEFAULT_LIST_LIMIT, "--limit", "-n", min=0,
        help="the newest N jobs (0 = every job); jobs_omitted says how many were left out. "
        "spend always covers every job",
    ),
) -> None:
    """List jobs, with this project's realized spend so far (FR-H1, FR-I2).

    Bounded by default to the newest --limit (100) jobs, in the listing's usual oldest-to-newest
    order; `jobs_total`/`jobs_omitted` say what the page left out. `spend` covers every job.
    """
    view = list_view(_lab(), limit=limit, spend_alert=spend_alert)
    if view["spend"]["alert"] is not None:
        # A $45 crossing was found ~2 landings late in a retrospective audit. Say it the moment
        # it is read — on stderr, so stdout stays the JSON a caller parses.
        print(view["spend"]["alert"]["message"], file=sys.stderr)
    _emit(view)


@app.command()
def ps() -> None:
    """What's running right now, across every project on this machine (FR-C2 gap fix).

    Unlike `list` (this project's own jobs, terminal or not), `ps` walks the machine-wide job
    registry and reports every currently non-terminal job it finds, wherever it was submitted
    from — the check to run before anything that could disturb a live job.
    """
    _emit(_lab().ps())


@app.command()
def wait(
    job_ids: list[str] = typer.Argument(None, help="job id(s) to wait for"),
    sweep: str | None = typer.Option(None, "--sweep", help="wait for all jobs in this sweep_id"),
    interval: float = typer.Option(10.0, help="seconds between cheap status polls (FR-G2)"),
    timeout: str | None = typer.Option(
        None, help="give up after this long, e.g. 600 / '10m' / '2h' (bare numbers = seconds)"
    ),
    done_file: Path | None = typer.Option(
        None, "--done-file",
        help="summary JSON a hook can watch — atomically rewritten after each job finishes "
        "(carries `pending`), and finally with the complete verdict",
    ),
    fail_fast: bool = typer.Option(
        False, "--fail-fast",
        help="exit 4 as soon as any job is failed/timed_out (preempted/cancelled don't trip it), "
        "also when every job has already finished; surviving jobs are NOT cancelled — `pending` "
        "in the summary names them",
    ),
) -> None:
    """Block until the job(s) reach a terminal state, then exit (FR-G1).

    Run as a Claude Code background task — its completion is the push signal the session acts on,
    so the agent need not poll. Exit codes: 0 clean; 1 gave up on --timeout; 2 bad args;
    3 teardown leaked (a paid machine may still bill); 4 --fail-fast tripped; 6 teardown outcome
    unknown (verify with the provider). When several apply, 3 > 6 > 4 > 1: a leak on a job that
    already finished is reported even if another job is still running at --timeout.

    Scheduler-launched (deferred) job ids work too: they have no local runs/ record, so they are
    read from the scheduler queue's mirrored manifest — the same fallback `lab status` uses — and
    named in the summary's `mirrored` list, since their state can be one scheduler tick stale. A
    wait whose every job is mirrored polls no faster than every 30s. Never hand-roll a
    `lab status` poll loop for one of these.
    """
    try:
        timeout_s = parse_duration(timeout)
    except ValueError as e:
        raise typer.BadParameter(f"bad --timeout {timeout!r}: {e}") from e
    ids = _lab().jobs_in_sweep(sweep) if sweep else list(job_ids or [])
    if not ids:
        msg = f"sweep {sweep!r} matched no jobs" if sweep else "pass job id(s) or --sweep <sweep_id>"
        _emit({"error": msg})
        _fail(2, msg)
    store = JobStore(repo_root() / "runs")
    # Local runs/ OR the scheduler's mirror (spec §4.3): a scheduler-launched job has no local
    # record at all, and rejecting its id here is what left a `lab status` poll loop as the only
    # way to watch a deferred job (98,654 such calls in one five-day campaign).
    missing = [j for j in ids if not store.manifest_path(j).exists() and not _mirror_knows(j)]
    if missing:  # fail-loud (FR-F3), not a raw traceback
        msg = f"unknown job id(s): {missing}"
        _emit({"error": msg})
        _fail(2, msg)
    the_lab = _lab_for_wait(ids[0])
    on_update = (
        (lambda s: atomic_write_text(done_file, _dumps(s)))
        if done_file is not None
        else None
    )
    summary = the_lab.wait_summary(
        ids, interval=interval, timeout=timeout_s, fail_fast=fail_fast, on_update=on_update
    )
    all_terminal = summary["all_terminal"]
    teardown_leaks = summary["teardown_leaks"]
    teardown_unknown = summary.get("teardown_unknown") or []
    teardown_unconfirmed = summary["teardown_unconfirmed"]
    _emit(summary)
    if teardown_unknown:
        typer.echo(
            f"[lab] warning: teardown outcome UNKNOWN for {teardown_unknown} — the machine may "
            "already be gone OR may still be billing, and the client cannot tell which. Verify "
            "against the provider (`doctl compute droplet list`, `gcloud compute instances list "
            "--filter=\"name~'^lab-'\"`, `vastai show_instances`), then `lab reconcile --apply "
            "--yes` if anything remains.",
            err=True,
        )
    release_problems = [j["job_id"] for j in summary["jobs"] if j.get("gpu_release_problems")]
    if release_problems:
        typer.echo(
            f"[lab] warning: GPU release not confirmed for some segment(s) of "
            f"{release_problems} (see `gpu_release_problems`) — the controller keeps retrying and "
            "each segment's activeDeadlineSeconds ends its pods regardless; nothing is billed. "
            "`lab reconcile` lists any lab pods still present.",
            err=True,
        )
    if teardown_unconfirmed and not teardown_leaks and not teardown_unknown:
        typer.echo(
            f"[lab] warning: teardown not confirmed for {teardown_unconfirmed} "
            "(status is null, not 'failed') — run `lab reconcile` to be sure no machine or "
            "block volume is still billing.",
            err=True,
        )
    # Precedence 3 > 6 > 4 > 1 (docs/COMPATIBILITY.md). Money outranks everything: exit 3 is the
    # documented URGENT "a paid machine may still be billing — run `lab reconcile` now" alarm
    # (FR-C2), and exit 6 is the same concern without the certainty — an unverified machine costs
    # the same as a verified one (R10). Both are checked before the fail-fast *and* the timeout
    # exits: a job that already finished with a leaked teardown is billing now, whether or not
    # some other job in the same wait is still running. Checking the timeout first used to report
    # that as exit 1 ("gave up"), while `lab wait <that job>` alone exited 3.
    if teardown_leaks:
        _fail(3, "teardown leaked on at least one job")
    if teardown_unknown:
        _fail(6, "teardown outcome unknown on at least one job — verify with the provider")
    if summary["failed_fast"]:
        _fail(4, "fail-fast: a job failed/timed out")
    if not all_terminal:
        _fail(1, "gave up: --timeout elapsed before all jobs reached a terminal state")


@app.command()
def dashboard(
    sweep: str | None = typer.Option(None, "--sweep", help="only jobs in this sweep_id"),
    interval: float = typer.Option(2.0, help="refresh seconds"),
    limit: int = typer.Option(
        DEFAULT_DASHBOARD_ROWS, "--limit", "-n", min=0,
        help="show the most recent N jobs (0 = every job)",
    ),
) -> None:
    """Live terminal dashboard of job status + cost + latest metrics (FR-D3). Ctrl-C to exit.

    Shows the most recent --limit (40) jobs; a caption says how many more there are.
    """
    from lab.dashboard import run_dashboard

    lab = _lab()
    ids = lab.jobs_in_sweep(sweep) if sweep else None
    run_dashboard(lab, ids, interval=interval, limit=limit)


# Every orphan list `reconcile` can report. The dry-run leak alarm reads the UNION: each pass
# covers a blind spot of the others (the GCP compute pass exists precisely for clusters SkyPilot's
# registry has lost, where `sky_orphans` is empty by definition), so reading a subset silences the
# alarm exactly where the missing pass was needed. Add a pass -> add it here (FR-C2).
_ORPHAN_FIELDS = (
    "orphans",  # Vast-direct rentals
    "sky_orphans",  # SkyPilot-tracked clusters (DO/GCP/Vast)
    "gcp_orphans",  # GCE instances via the compute API
    "gcp_disk_orphans",  # unattached GCE persistent disks
    "do_volume_orphans",  # detached DO block volumes
    # Destructive since the remediation added 2026-08-21: `--apply` tears these down and finalises
    # them. Anything `--apply` destroys must appear in the confirmation preview and must make a dry
    # run say "action required" — leaving it out meant a bare `lab reconcile --apply` with no other
    # orphans skipped the prompt and still killed machines.
    "unsupervised",
    "openshift_orphans",  # lab segment Jobs still holding GPUs for a terminal job
    "runpod_orphans",  # RunPod fleet pods this store owns with no live run
    "salad_orphans",  # Salad fleet container groups this store owns with no live run
)
# Deliberately NOT here: `gcp_unmatched` — `lab-*` GCE names that do not match our cluster-node
# shape. It is advisory (something in this project is named like us but is not ours to destroy),
# so it must not exit 3 and send the reader to `--apply` (GCP-LEAK-7).
# Cleaned by `--apply`, so shown in its confirmation preview, but no leak: never a dry run's exit 3.
_CLEANUP_FIELDS = (
    "openshift_leftovers",  # finished segment Jobs (no live pod) awaiting their TTL (M11)
)


def _describe_orphan(item: Any) -> str:
    """One line naming a single doomed resource, however each pass shapes its entries.

    Vast emits ``{id, label}`` — the label is the only human-readable thing it has, and it is what
    lets an operator recognise which job a rental belonged to, so it must not be dropped.
    """
    if not isinstance(item, dict):
        return str(item)
    name = item.get("name") or item.get("label") or item.get("cluster") or item.get("id")
    extra = [str(v) for v in (item.get("zone") or item.get("region"), item.get("status")) if v]
    if item.get("label") and item.get("id") is not None:
        extra.insert(0, f"id={item['id']}")
    return f"{name}{f'  ({", ".join(extra)})' if extra else ''}"


def _doomed(report: dict[str, Any]) -> list[tuple[str, Any]]:
    """Every ``(pass, resource)`` `--apply` would destroy. Empty = nothing to confirm."""
    return [(field, item) for field in (*_ORPHAN_FIELDS, *_CLEANUP_FIELDS)
            for item in report.get(field) or []]


def _lines(doomed: list[tuple[str, Any]]) -> list[str]:
    return [f"{field}: {_describe_orphan(item)}" for field, item in doomed]


def _stdin_is_a_tty() -> bool:
    """Whether there is a human to prompt. Test seam — a CliRunner swaps ``sys.stdin`` during
    invoke, so patching the stream's own ``isatty`` from a test cannot reach it."""
    return sys.stdin.isatty()


@app.command()
def reconcile(
    apply: bool = typer.Option(
        False, "--apply", help="destroy orphaned rentals (default: dry-run report only)"
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="skip the confirmation prompt (for unattended use)"
    ),
) -> None:
    """Cross-check cloud instances against local jobs to find leaks (FR-C2).

    Dry-run by default. ``--apply`` destroys every Vast.ai rental and SkyPilot-tracked ``lab-*``
    cluster (the ``sky.status`` pass covers DO/GCP) with no live local job — use this to clean up
    after a teardown failure (look for ``teardown_status: "failed"`` in ``lab status``). The
    Vast-direct pass is skipped when vastai-sdk isn't installed. Exits 3 if orphans are found in
    dry-run mode — re-run with --apply, or destroy by hand via ``vastai destroy_instance <id>``.

    ``--apply`` lists what it is about to destroy and asks first; ``--yes`` skips the prompt for
    unattended use. The narrowed GCP predicate makes a destructive false positive unlikely, not
    *recoverable* — the prompt is what keeps a bug in it from costing someone a VM they cared
    about. Declining exits 4 and destroys nothing.

    The GCP passes only claim resources matching SkyPilot's real node shape
    (``lab-…-<head|worker>-<uuid8>-<compute|tpu|mig>``), and report the project they swept as
    ``gcp_project`` — check it matches the project SkyPilot launches into. Anything else named
    ``lab-*`` is listed under ``gcp_unmatched`` and never destroyed.
    """
    lab = _lab(backend="skypilot")
    approved: set[str] | None = None
    try:
        if apply and not yes:
            # Price the blast radius, then make the approval *binding*: the confirmed pass is a
            # second, independent sweep, so a resource that becomes an orphan in between (a job
            # whose supervisor dies, dropping its live cluster out of running_clusters) would
            # otherwise be destroyed without ever having been shown. Diagnostics go to stderr —
            # stdout carries only JSON, which callers parse (§9).
            dry = lab.reconcile(apply=False)
            doomed = _doomed(dry)
            if doomed:
                if not _stdin_is_a_tty():
                    # Nobody to ask. Fail closed and say exactly how to proceed — a bare
                    # click.Abort here would exit 1 with no JSON at all.
                    typer.echo(
                        f"refusing to destroy {len(doomed)} resource(s) with no terminal to "
                        "confirm at — re-run with --yes to proceed unattended.",
                        err=True,
                    )
                    _emit({"aborted": True, "reason": "no tty", "would_destroy": _lines(doomed)})
                    _fail(4, f"refusing to destroy {len(doomed)} resource(s) with no tty to confirm at")
                project = dry.get("gcp_project")
                typer.echo(
                    f"about to destroy {len(doomed)} resource(s)"
                    f"{f' in project {project}' if project else ''}:",
                    err=True,
                )
                for line in _lines(doomed):
                    typer.echo(f"  {line}", err=True)
                if not typer.confirm("proceed?", err=True):
                    _emit({"aborted": True, "would_destroy": _lines(doomed)})
                    _fail(4, f"user declined to destroy {len(doomed)} resource(s)")
                approved = {orphan_key(field, item) for field, item in doomed}
        report = lab.reconcile(apply=apply, only=approved)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(2, e)
    _emit(report)
    if unmatched := report.get("gcp_unmatched"):
        # Not an orphan field (see above) — it is not `--apply`-able, so exit 3's "re-run with
        # --apply" would be wrong advice. But it must not be silent either: if these are in fact
        # our own nodes under a name shape we stopped recognising, the leak passes have gone
        # blind and would report clean while the VMs bill (GCP-LEAK-7).
        typer.echo(
            f"warning: {len(unmatched)} `lab-*` GCP resource(s) did not match our node shape and "
            "were NOT considered for cleanup — check whether they are ours:",
            err=True,
        )
        for name in unmatched:
            typer.echo(f"  {name}", err=True)
    if foreign := [*(report.get("other_projects") or []),
                   *(report.get("openshift_other_projects") or [])]:
        # Informational, not an alarm: these are almost always another project's *live* jobs.
        # Printed because the operator needs to see that the account holds lab resources this
        # sweep deliberately did not consider — silence there is what made destroying them
        # look reasonable (incident 2026-08-20).
        owners = sorted({str(f.get("project")) for f in foreign})
        typer.echo(
            f"note: {len(foreign)} `lab-*` resource(s) belong to other project(s) "
            f"({', '.join(owners)}) and were not considered for cleanup. To clean up a leak "
            "there, run `lab reconcile` from that project — only it can tell leaked from live.",
            err=True,
        )
    if unattributed := [*(report.get("unattributed") or []),
                        *(report.get("openshift_unattributed") or [])]:
        # Same treatment as `gcp_unmatched`, and for the same reason: not `--apply`-able, so
        # exit 3's "re-run with --apply" would be wrong advice. These are `lab-*` resources that
        # no *known* job store claims — which on a machine running several lab projects is the
        # normal state for someone else's live job, not evidence of a leak (incident 2026-08-20).
        typer.echo(
            f"warning: {len(unattributed)} `lab-*` resource(s) could not be attributed to a known "
            "lab job and were NOT considered for cleanup — they may belong to another project on "
            "this machine. Check before destroying anything by hand:",
            err=True,
        )
        for name in unattributed:
            typer.echo(f"  {name}", err=True)
    if unconfirmed := report.get("destroy_outcomes"):
        # A destroy whose result we could not read is the worst of the three states, because it
        # reads as either of the other two. Say so, name every one, and exit non-zero — the
        # incident's operator was told `sky_destroyed: []` and exit 0 while seven machines died.
        typer.echo(
            f"warning: {len(unconfirmed)} destroy(s) did not confirm success. An `unknown` "
            "outcome means the resource may be gone OR may still be billing — verify against the "
            "cloud provider's own console/API before trusting either answer:",
            err=True,
        )
        for out in unconfirmed:
            typer.echo(
                f"  {out.get('pass')}: {out.get('resource')} — {out.get('outcome')}: "
                f"{out.get('error')}",
                err=True,
            )
        _fail(5, f"{len(unconfirmed)} destroy(s) did not confirm success — verify with the cloud")
    if any(report.get(k) for k in _ORPHAN_FIELDS) and not apply:
        # action required: re-run with --apply
        _fail(3, "orphaned resource(s) found in dry-run — re-run with --apply")


@app.command()
def doctor(
    cloud: str | None = typer.Option(
        None, "--cloud", help="vast | do | gcp | openshift | fleet | local (default vast; local has nothing to check; fleet = sweep --embarrassingly-parallel)"
    ),
    accelerators: str | None = typer.Option(
        None, "--gpu", "--accelerators", help="check quota for this accelerator, e.g. T4:1"
    ),
    cpus: int | None = typer.Option(None, help="check vCPU quota for this size"),
    disk_size: int | None = typer.Option(None, "--disk-size", help="check disk quota for this size"),
    region: str | None = typer.Option(None, "--region", help="check quota in this region"),
    zone: str | None = typer.Option(None, "--zone", help="check quota in this zone's region"),
    spot: bool = typer.Option(False, "--spot", help="price the spec as spot"),
    as_json: bool = typer.Option(False, "--json", help="emit the structured findings"),
    no_cache: bool = typer.Option(False, "--no-cache", help="re-run every check, ignoring the cache"),
    providers: str = typer.Option(
        "vast", "--providers",
        help="with --cloud fleet: comma-separated providers a fleet run would rent on (vast, "
        "runpod, salad; default vast) -- their keys and the fleet watcher are checked",
    ),
) -> None:
    """Check whether a launch on this cloud would work, before it costs a provision.

    Verifies credentials (including SkyPilot's daemon, which does not inherit ``.env``), project
    and billing, enabled APIs, IAM permissions, and quota for the shape you ask about — then
    reports what the catalog says it will cost. Exits 1 if any check fails.

    Quota is checked at both levels GCP enforces: a fresh project can hold regional GPU quota and
    still be blocked by a global ``GPUS_ALL_REGIONS`` of 0.
    """
    from lab import doctor as doctor_mod

    resources = ResourceRequest(
        cpus=cpus, disk_size=disk_size, accelerators=accelerators,
        cloud=cloud, region=region, zone=zone, use_spot=spot,
    )
    try:
        doctor_mod.validate_doctor_cloud(cloud)
        names = doctor_mod.validate_doctor_providers(cloud, providers)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(2, e)
    # Apply the same disk defaults a real submit would, so the quota check asks about the size
    # that would actually be provisioned rather than the one the user happened to type.
    resources = resources.model_copy(update={"disk_size": default_disk_gb(resources)})
    repo = repo_root()  # its uv.lock is what a job would fetch from (ocp_egress)
    results = doctor_mod.run_checks(cloud, resources, home=repo / "runs",
                                    use_cache=not no_cache, repo=repo, providers=names)
    if as_json:
        _emit(doctor_mod.doctor_view(cloud, results))
    else:
        typer.echo(f"lab doctor — {cloud or 'vast'}")
        typer.echo(doctor_mod.format_report(results))
    if failing := [r.name for r in results if r.status == "fail"]:
        _fail(1, f"doctor: failing check(s): {failing}")


@app.command()
def register(
    command: str = typer.Option(
        ..., "--command", "-c", help="entrypoint, e.g. 'uv run experiments/x.py'"
    ),
    expires: str = typer.Option(
        ...,
        "--expires",
        help="run-by deadline: +3d / +12h / ISO timestamp (required guardrail)",
    ),
    seed: int | None = typer.Option(None),
    cpus: int | None = typer.Option(None),
    memory: str | None = typer.Option(None),
    gpus: int | None = typer.Option(None),
    accelerators: str | None = typer.Option(
        None, "--gpu", "--accelerators", help="sky-catalog name, e.g. RTX4090:1 — no underscore"
    ),
    accelerator_pool: str | None = typer.Option(None, "--accelerator-pool", help="comma-separated accelerators to fall through when a launch dies in provisioning, e.g. 'RTX4090:1,RTX3090:1'. --accelerators is attempt 1. Off by default; never raises --price-cap"),
    max_launch_attempts: int | None = typer.Option(None, "--max-launch-attempts", help="bound on launch attempts (default: pool size, else 1; max 6). Each extra attempt can cost a full provisioning timeout"),
    cloud: str | None = typer.Option(
        None, "--cloud", help="vast | do | gcp (default vast; price/offer triggers are Vast-only)"
    ),
    region: str | None = typer.Option(
        None, "--region", help="pin the cloud region, e.g. europe-west1 (skypilot)"
    ),
    zone: str | None = typer.Option(None, "--zone", help="pin the zone, e.g. europe-west1-b"),
    price_cap: float | None = typer.Option(
        None, "--price-cap",
        help="ceiling on compute $/hr, applied against SkyPilot's catalog estimate (Vast "
             "rentals can bill above it); unlike --max-hourly this is not a wait-until trigger",
    ),
    price_cap_strict: bool = typer.Option(
        False, "--price-cap-strict",
        help="destroy the machine if the rental bills above --price-cap (default: warn and keep "
             "running). Matters most for deferred jobs: they launch unattended, so an unnoticed "
             "overrun bills longest",
    ),
    timeout: str | None = typer.Option(
        None, help="wall-clock limit per job, e.g. 2h (cost bound, FR-I1)"
    ),
    window: str | None = typer.Option(
        None, "--window", help="daily launch window, e.g. 23:00-07:00"
    ),
    tz: str = typer.Option("UTC", "--tz", help="IANA timezone for --window"),
    not_before: str | None = typer.Option(
        None, "--not-before", help="absolute earliest start (ISO)"
    ),
    max_hourly: float | None = typer.Option(
        None, "--max-hourly", help="launch only if a matching Vast offer is at/below this $/h"
    ),
    offer_query: str | None = typer.Option(
        None, "--offer-query", help="extra vastai search filter"
    ),
    max_cost: float | None = typer.Option(None, "--max-cost", help="per-job worst-case $ cap"),
    after: list[str] = typer.Option(
        None, "--after", help="reg_id(s) that must succeed first (repeatable)"
    ),
    hold: bool = typer.Option(False, "--hold", help="register held; release with `lab queue release`"),
    backend: str | None = typer.Option(
        None, "--backend",
        help="not a choice here: the scheduler host launches registrations with its own "
        "backend. `openshift` is refused — `lab submit --backend openshift` already waits for "
        "the GPU window",
    ),
    spot: bool = typer.Option(False, "--spot", help="use spot/interruptible instances (skypilot)"),
    no_fallback: bool = typer.Option(
        False, "--no-fallback", "--spot-only",
        help="with --spot, do NOT fall back to on-demand if spot is scarce (wait/skip instead)",
    ),
) -> None:
    """Register a deferred job; the scheduler launches it when all triggers hold (spec §6)."""
    try:
        refuse_register_backend(backend)
    except LabError as e:  # R6: an OpenShift job waits for its window on the cluster
        _emit({"error": str(e)})
        _fail(1, e)
    if accelerators and timeout is None:
        msg = "--timeout is required for GPU registrations (it is the cost bound)"
        _emit({"error": msg})
        _fail(1, msg)
    queue = default_queue()
    try:
        expires_at = parse_expires(expires)
        win = parse_window(window, tz) if window else None
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    triggers = Triggers(
        not_before=(
            datetime.fromisoformat(not_before.replace("Z", "+00:00")) if not_before else None
        ),
        window=win,
        max_hourly_usd=max_hourly,
        offer_query=offer_query,
        after=list(after or []),
    )
    guardrails = Guardrails(expires_at=expires_at, max_cost_usd=max_cost)
    spec = JobSpec(
        command=command,
        seed=seed,
        resources=ResourceRequest(
            cpus=cpus, memory=memory, gpus=gpus, accelerators=accelerators, cloud=cloud,
            region=region, zone=zone, max_hourly_usd=price_cap,
            price_cap_strict=price_cap_strict,
            accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
            timeout=timeout, use_spot=spot, spot_fallback=not no_fallback,
        ),
        submitted_by="human",
    )
    try:
        # The hold is written before the entry (the commit point), inside `register`.
        reg = sched_register(repo_root(), queue, spec, triggers, guardrails, hold=hold)
    except LabError as e:  # fail-loud, actionable (FR-F3)
        _emit({"error": str(e)})
        _fail(1, e)
    _emit(
        {
            "reg_id": reg.reg_id,
            "state": "held" if hold else reg.state.value,
            "bundle_key": reg.bundle_key,
            "expires_at": reg.guardrails.expires_at,
            "worst_case_cost_usd": worst_case_cost(triggers, spec.resources),
        }
    )


@app.command(name="register-sweep")
def register_sweep(
    command: str = typer.Option(
        ..., "--command", "-c", help="entrypoint, e.g. 'uv run experiments/x.py'"
    ),
    grid: list[str] = typer.Option(..., "--grid", "-g", help="key=v1,v2,... (repeatable)"),
    expires: str = typer.Option(
        ..., "--expires", help="run-by deadline: +3d / +12h / ISO timestamp (required guardrail)"
    ),
    seed: int | None = typer.Option(None),
    cpus: int | None = typer.Option(None),
    memory: str | None = typer.Option(None),
    gpus: int | None = typer.Option(None),
    accelerators: str | None = typer.Option(
        None, "--gpu", "--accelerators", help="sky-catalog name, e.g. RTX4090:1 — no underscore"
    ),
    accelerator_pool: str | None = typer.Option(None, "--accelerator-pool", help="comma-separated accelerators to fall through when a launch dies in provisioning, e.g. 'RTX4090:1,RTX3090:1'. --accelerators is attempt 1. Off by default; never raises --price-cap"),
    max_launch_attempts: int | None = typer.Option(None, "--max-launch-attempts", help="bound on launch attempts (default: pool size, else 1; max 6). Each extra attempt can cost a full provisioning timeout"),
    cloud: str | None = typer.Option(
        None, "--cloud", help="vast | do | gcp (default vast; price/offer triggers are Vast-only)"
    ),
    region: str | None = typer.Option(
        None, "--region", help="pin the cloud region, e.g. europe-west1 (skypilot)"
    ),
    zone: str | None = typer.Option(None, "--zone", help="pin the zone, e.g. europe-west1-b"),
    price_cap: float | None = typer.Option(
        None, "--price-cap",
        help="ceiling on compute $/hr, applied against SkyPilot's catalog estimate (Vast "
             "rentals can bill above it); unlike --max-hourly this is not a wait-until trigger",
    ),
    price_cap_strict: bool = typer.Option(
        False, "--price-cap-strict",
        help="destroy the machine if the rental bills above --price-cap (default: warn and keep "
             "running). Matters most for deferred jobs: they launch unattended, so an unnoticed "
             "overrun bills longest",
    ),
    timeout: str | None = typer.Option(
        None, help="wall-clock limit per job, e.g. 2h (cost bound, FR-I1)"
    ),
    with_pkg: list[str] = typer.Option(
        None, "--with", help="extra runtime package(s) per job (repeatable; uv run --with)"
    ),
    window: str | None = typer.Option(
        None, "--window", help="daily launch window, e.g. 23:00-07:00"
    ),
    tz: str = typer.Option("UTC", "--tz", help="IANA timezone for --window"),
    not_before: str | None = typer.Option(
        None, "--not-before", help="absolute earliest start (ISO)"
    ),
    max_hourly: float | None = typer.Option(
        None, "--max-hourly", help="launch only if a matching Vast offer is at/below this $/h"
    ),
    offer_query: str | None = typer.Option(
        None, "--offer-query", help="extra vastai search filter"
    ),
    max_cost: float | None = typer.Option(None, "--max-cost", help="per-point worst-case $ cap"),
    sweep_max_cost: float | None = typer.Option(
        None, "--sweep-max-cost",
        help="cap total sweep spend in USD; refused if worst case exceeds the daily budget",
    ),
    spot: bool = typer.Option(False, "--spot", help="use spot/interruptible instances (skypilot)"),
    no_fallback: bool = typer.Option(
        False, "--no-fallback", "--spot-only",
        help="with --spot, do NOT fall back to on-demand if spot is scarce (wait/skip instead)",
    ),
    backend: str | None = typer.Option(
        None, "--backend",
        help="not a choice here: the scheduler host launches registrations with its own "
        "backend. `openshift` is refused — `lab submit --backend openshift` already waits for "
        "the GPU window",
    ),
) -> None:
    """Register a grid as N deferred points sharing one sweep_id + ceiling; the scheduler paces them."""
    try:
        refuse_register_backend(backend)
    except LabError as e:  # R6: an OpenShift job waits for its window on the cluster
        _emit({"error": str(e)})
        _fail(1, e)
    if accelerators and timeout is None:
        msg = "--timeout is required for GPU registrations (it is the cost bound)"
        _emit({"error": msg})
        _fail(1, msg)
    queue = default_queue()
    try:
        expires_at = parse_expires(expires)
        win = parse_window(window, tz) if window else None
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    triggers = Triggers(
        not_before=(
            datetime.fromisoformat(not_before.replace("Z", "+00:00")) if not_before else None
        ),
        window=win,
        max_hourly_usd=max_hourly,
        offer_query=offer_query,
    )
    guardrails = Guardrails(expires_at=expires_at, max_cost_usd=max_cost)
    resources = ResourceRequest(
        cpus=cpus, memory=memory, gpus=gpus, accelerators=accelerators, cloud=cloud,
            region=region, zone=zone, max_hourly_usd=price_cap,
            price_cap_strict=price_cap_strict,
            accelerator_pool=accelerator_pool, max_launch_attempts=max_launch_attempts,
        timeout=timeout, use_spot=spot, spot_fallback=not no_fallback,
    )
    try:
        sweep_id, regs = sched_register_sweep(
            repo_root(), queue, wrap_with_extras(command, with_pkg), _parse_grid(grid),
            resources=resources, triggers=triggers, guardrails=guardrails, seed=seed,
            sweep_max_cost=sweep_max_cost,
            daily_budget=queue.read_control().budget_usd_per_day,
            submitted_by="human",
        )
    except LabError as e:  # fail-loud, actionable (FR-F3)
        _emit({"error": str(e)})
        _fail(1, e)
    _emit({"sweep_id": sweep_id, "count": len(regs), "reg_ids": [r.reg_id for r in regs]})


queue_app = typer.Typer(help="Manage deferred registrations (spec §6).", no_args_is_help=True)
app.add_typer(queue_app, name="queue")


def _require_entry(queue: QueueStore, reg_id: str) -> None:
    try:
        queue.get_entry(reg_id)
    except FileNotFoundError:
        msg = f"unknown registration {reg_id!r}"
        _emit({"error": msg})
        _fail(2, msg)


@queue_app.command(name="list")
def queue_list() -> None:
    """Entries + state + skip reason, plus scheduler heartbeat age/pause-ack and which host
    wrote it. `heartbeat_paused` is what the *last completed tick* actually observed and acted
    on -- unlike `control.paused` below (which flips the instant a write lands), it's the signal
    a redeploy cutover needs to confirm the running scheduler has genuinely stopped launching."""
    view = queue_list_view(default_queue())  # shared with the MCP tool (lab.queue_view)
    if view.warning is not None:
        typer.echo(view.warning, err=True)
    _emit(view.payload)


@queue_app.command(name="show")
def queue_show(reg_id: str) -> None:
    """Full registration record."""
    queue = default_queue()
    _require_entry(queue, reg_id)
    _emit(json.loads(queue.get_entry(reg_id).model_dump_json()))


@queue_app.command(name="cancel")
def queue_cancel(reg_id: str) -> None:
    """Write the cancel marker; the scheduler applies it on its next tick (spec §5)."""
    queue = default_queue()
    _require_entry(queue, reg_id)
    queue.request_cancel(reg_id)
    _emit({"reg_id": reg_id, "cancel_requested": True})


@queue_app.command(name="gc")
def queue_gc(
    apply: bool = typer.Option(
        False, "--apply", help="actually delete orphaned bundles (default: dry-run report)"
    ),
) -> None:
    """Delete code bundles no live registration references (dry-run unless --apply).

    A shared sweep bundle is kept until all of its points are terminal.
    """
    from lab.scheduler.gc import gc_bundles

    _emit(gc_bundles(default_queue(), apply=apply))


@queue_app.command(name="hold")
def queue_hold(reg_id: str) -> None:
    """Hold a pending entry (skipped until released)."""
    queue = default_queue()
    _require_entry(queue, reg_id)
    queue.hold(reg_id)
    _emit({"reg_id": reg_id, "held": True})


@queue_app.command(name="release")
def queue_release(reg_id: str) -> None:
    """Release a held entry."""
    default_queue().release(reg_id)
    _emit({"reg_id": reg_id, "held": False})


@queue_app.command(name="pause")
def queue_pause() -> None:
    """Globally stop the scheduler from launching (heartbeat keeps beating)."""
    queue = default_queue()
    queue.write_control(queue.read_control().model_copy(update={"paused": True}))
    _emit({"paused": True})


@queue_app.command(name="resume")
def queue_resume() -> None:
    queue = default_queue()
    queue.write_control(queue.read_control().model_copy(update={"paused": False}))
    _emit({"paused": False})


@queue_app.command(name="wait-drain")
def queue_wait_drain(
    interval: float = typer.Option(10.0, help="seconds between polls"),
    timeout: str | None = typer.Option(
        None, help="give up after this long, e.g. '30m' (bare numbers = seconds)"
    ),
) -> None:
    """Block until no registration is launching/launched, or --timeout elapses — the safety gate
    to run before pausing the queue for a scheduler redeploy (never pause first: pausing stops
    the sync that would let this ever observe a real drain)."""
    try:
        # 0 is "check once, don't wait" — the redeploy's race check runs exactly that.
        timeout_s = parse_duration(timeout, allow_zero=True)
    except ValueError as e:
        raise typer.BadParameter(f"bad --timeout {timeout!r}: {e}") from e
    queue = default_queue()
    try:
        blocking = wait_for_queue_drain(queue, interval=interval, timeout=timeout_s)
    except UnreadableEntriesError as e:
        # Fail closed, but as data: an entry that can't be read may be in flight.
        _emit({"drained": False, "blocking": [], "unreadable": sorted(e.reg_ids)})
        _fail(1, str(e))
    if blocking:
        _emit({"drained": False, "blocking": [r.reg_id for r in blocking]})
        _fail(1, f"{len(blocking)} registration(s) still in flight after timeout")
    _emit({"drained": True, "blocking": []})


@queue_app.command(name="budget")
def queue_budget(
    per_day: float | None = typer.Option(
        None, "--per-day", min=0.0, help="trailing-24h estimated-spend cap, USD (>= 0)"
    ),
    clear_budget: bool = typer.Option(
        False, "--clear-budget", help="remove the daily cap (budget_usd_per_day -> null)"
    ),
    max_concurrent: int | None = typer.Option(
        None, "--max-concurrent", min=1, help="max scheduler-launched jobs running at once (>= 1)"
    ),
    auto_reconcile: bool | None = typer.Option(
        None, "--auto-reconcile/--no-auto-reconcile"
    ),
) -> None:
    """Edit control.json guardrails."""
    if clear_budget and per_day is not None:
        raise typer.BadParameter("--clear-budget conflicts with --per-day")
    queue = default_queue()
    control = queue.read_control()
    updates: dict[str, object] = {}
    if clear_budget:
        updates["budget_usd_per_day"] = None
    if per_day is not None:
        updates["budget_usd_per_day"] = per_day
    if max_concurrent is not None:
        updates["max_concurrent"] = max_concurrent
    if auto_reconcile is not None:
        updates["auto_reconcile"] = auto_reconcile
    control = control.model_copy(update=updates)
    queue.write_control(control)
    _emit(control.model_dump())


scheduler_app = typer.Typer(help="Scheduler host commands (spec §4).", no_args_is_help=True)
app.add_typer(scheduler_app, name="scheduler")

fleet_app = typer.Typer(help="Fleet watcher host commands (design §7.6).", no_args_is_help=True)
app.add_typer(fleet_app, name="fleet")


@fleet_app.command(name="watch")
def fleet_watch(
    providers: str = typer.Option(
        ..., "--providers",
        help="comma-separated providers to watch (vast,runpod,salad); one this host holds no "
        "key for is named on stderr and left out of the pass and of the heartbeat",
    ),
    once: bool = typer.Option(
        False, "--once", help="run one pass and exit (required: the systemd timer repeats it)"
    ),
) -> None:
    """One fleet watcher pass -- what the watcher host's systemd timer runs every 60 s: end the
    billing machines of fleet runs in this R2 bucket whose loop has been silent for more than
    15 min, and write the watcher's heartbeat. Exit 1 when the heartbeat could not be written."""
    if not once:
        raise typer.BadParameter(
            "lab fleet watch runs one pass and exits: pass --once (the systemd timer repeats "
            "it every 60 s)", param_hint="--once")
    from lab.fleet.watch import WatchRefused

    names = [p.strip() for p in providers.split(",") if p.strip()]
    try:
        out = Lab.fleet_watch_once(names)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--providers") from e
    except WatchRefused as e:  # no R2: the pass cannot run at all
        typer.echo(f"lab fleet watch: {e}", err=True)
        _fail(1, e)
    _emit(out)
    if not out.get("heartbeat_written"):
        _fail(1, "the fleet watcher's heartbeat could not be written")


@scheduler_app.command(name="tick")
def scheduler_tick(
    backend: str = typer.Option(
        "local", "--backend", help="local | skypilot (droplet uses skypilot)"
    ),
) -> None:
    """One idempotent scheduling pass — what the systemd timer runs every ~60s."""
    price_feed: PriceFeed | None = None
    if backend == "skypilot":
        from lab.scheduler.price import VastPriceFeed

        price_feed = VastPriceFeed()
    sched = Scheduler(
        default_queue(), home=repo_root() / "runs", backend=backend, price_feed=price_feed
    )
    _emit(json.loads(sched.tick().model_dump_json()))


def _last_error_note(call: events.Call | None) -> dict[str, Any] | None:
    """The most recent ``cli.error`` note ``_fail`` left on ``call``, promoted into the ledger's
    ``error`` field: the reason for a non-zero exit, recorded at the point it was known (see
    ``_fail``'s docstring for why it can't be reconstructed here from the exception instead)."""
    if call is None:
        return None
    for entry in reversed(call.notes):
        if entry.get("k") == "cli.error":
            d = entry.get("d") or {}
            return {"type": d.get("type"), "message": d.get("message"), "where": None}
    return None


def _caused_by_broken_pipe(exc: BaseException) -> bool:
    """Is this ``SystemExit`` really "the reader closed the pipe"?

    Three layers can turn a closed stdout into an exit code and they do not agree. click and
    typer both have an ``errno.EPIPE`` branch that swaps in a ``PacifyFlushWrapper`` and exits 1 —
    but for ``--help`` neither of them sees it first. **rich** does: it renders the help through
    its own Console, and ``rich/console.py::on_broken_pipe`` raises a bare ``SystemExit(1)``
    (verified against the installed rich, by tracing the real failure rather than reading the
    code). The only durable evidence is therefore the ``BrokenPipeError`` still sitting in the
    exception's context chain, which every one of those paths preserves.
    """
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen and len(seen) < 6:
        seen.add(id(cur))
        if isinstance(cur, BrokenPipeError):
            return True
        if isinstance(cur, OSError) and cur.errno == errno.EPIPE:
            return True
        cur = cur.__cause__ or cur.__context__
    return type(sys.stdout).__name__ == "PacifyFlushWrapper"  # click/typer's EPIPE branch


# Names other tools use for operations this one spells differently. Not typos — click already
# suggests those by edit distance (`lab stat` -> "Did you mean 'status'?"), and `kill` is nowhere
# near `cancel`. On 2026-08-19 something reached for `lab kill <job_id>` 19 times across 13 jobs
# after a failure burst; every attempt exited 2 with no suggestion, and none of those 13 jobs was
# ever cancelled through the tool. Suggest only — never dispatch: each of these maps onto a
# destructive operation, and silently reinterpreting one would be worse than the gap it closes.
_COMMAND_SYNONYMS = {
    "kill": "cancel",
    "stop": "cancel",
    "abort": "cancel",
    "terminate": "cancel",
    "rm": "cancel",
    "delete": "cancel",
    "ps": "list",
    "jobs": "list",
    "tail": "logs",
    "log": "logs",
    "ls": "list",
    "run": "submit",
}


def _synonym_hint(argv: list[str]) -> str | None:
    """The ``lab <real>`` a mistyped subcommand most likely meant, or ``None``.

    Only the first non-flag token is considered — that is the subcommand position — and only when
    it is not a real command, so a genuine `lab list` is never second-guessed.
    """
    from lab.cli import app as _app  # local: module-level self-reference during import

    real = {c.name for c in typer.main.get_command(_app).commands.values()}  # type: ignore[attr-defined]
    for token in argv:
        if token.startswith("-"):
            continue
        if token in real:
            return None
        return _COMMAND_SYNONYMS.get(token)
    return None


@contextmanager
def _capturing_usage_errors(sink: list[dict[str, Any]]) -> Iterator[None]:
    """Recover a click/typer usage error's own message, for the one window it still exists.

    click's dispatch (vendored as ``typer._click``/``typer.core``) catches every
    ``ClickException`` — unknown command, bad flag, bad type, extra argument — prints it via
    ``e.show()`` (or, since this project has ``rich`` installed, ``rich_utils.rich_format_error``)
    and *then* re-raises as a bare ``SystemExit`` carrying only the exit code. By the time that
    reaches ``main()``'s own ``except SystemExit`` the exception — and therefore its message — is
    already gone (see ``main``'s docstring re: why ``standalone_mode=False`` isn't the fix
    either). The only place left to recover it is the formatting call itself: both paths print
    the same ``e.format_message()``, so wrapping both, for the duration of one ``app()`` call,
    recovers the message into ``sink`` without changing a single byte of what's printed to
    stderr — the wrapper always calls straight through to the original after recording.
    """
    from typer._click.exceptions import ClickException, UsageError

    def record(exc: ClickException) -> None:
        if type(exc).__name__ == "NoArgsIsHelpError":
            return  # its "message" is the whole --help text — rich_format_error skips it too
        sink.append({"type": type(exc).__name__, "message": exc.format_message(), "where": None})

    orig_exc_show = ClickException.show
    orig_usage_show = UsageError.show

    def patched_exc_show(self: ClickException, file: Any = None) -> None:
        record(self)
        orig_exc_show(self, file)

    def patched_usage_show(self: UsageError, file: Any = None) -> None:
        record(self)
        orig_usage_show(self, file)

    orig_rich_format_error = None
    rich_utils = None
    if typer.core.HAS_RICH:
        from typer import rich_utils as _rich_utils

        rich_utils = _rich_utils
        orig_rich_format_error = rich_utils.rich_format_error

        def patched_rich_format_error(self: ClickException) -> None:
            record(self)
            assert orig_rich_format_error is not None
            orig_rich_format_error(self)

        rich_utils.rich_format_error = patched_rich_format_error  # type: ignore[attr-defined]

    ClickException.show = patched_exc_show  # type: ignore[method-assign]
    UsageError.show = patched_usage_show  # type: ignore[method-assign]
    try:
        yield
    finally:
        ClickException.show = orig_exc_show  # type: ignore[method-assign]
        UsageError.show = orig_usage_show  # type: ignore[method-assign]
        if rich_utils is not None and orig_rich_format_error is not None:
            rich_utils.rich_format_error = orig_rich_format_error  # type: ignore[attr-defined]


openshift_app = typer.Typer(
    help="Operate the OpenShift GPU-window backend (one-time setup, windows, controller, gc).",
    no_args_is_help=True,
)
app.add_typer(openshift_app, name="openshift")
openshift_window_app = typer.Typer(help="The daily GPU windows.", no_args_is_help=True)
openshift_app.add_typer(openshift_window_app, name="window")


def _ocp_target(namespace: str | None) -> tuple[str | None, str]:
    """(kubeconfig context, namespace). The context is pinned by name -- ``LAB_OCP_CONTEXT``,
    else the kubeconfig's current one as of now -- so every call of the command goes to the same
    cluster even if something switches the machine-global current-context meanwhile (R29). The
    namespace: the flag, else ``LAB_OCP_NAMESPACE``, else the context's own."""
    from lab.openshift.client import current_context, ocp_context, ocp_namespace

    context = ocp_context() or current_context()
    return context, (namespace or "").strip() or ocp_namespace(context)


def _ocp_cluster(context: str | None) -> str:
    """Test seam: the API server host ``context`` points at (host[:port]; never a credential)."""
    from lab.openshift.client import cluster_host

    return cluster_host(context)


def _ocp_announce(context: str | None, namespace: str) -> dict[str, Any]:
    """Name the cluster an operator command acts on -- first thing on stderr, and returned for
    its JSON. The machine-global kubeconfig current-context can be switched by anything outside
    this shell (R29); a command that writes to a cluster must make the target unmistakable."""
    host = _ocp_cluster(context)
    typer.echo(f"[lab] target: context {context or '(current)'} ({host or 'unknown host'}), "
               f"namespace {namespace}", err=True)
    return {"context": context, "cluster": host or None}


def _ocp_ops(namespace: str, context: str | None) -> Any:
    """Test seam: the operator's cluster calls (``lab.openshift.kube.AdminOps``)."""
    from lab.openshift.kube import admin_ops

    return admin_ops(namespace, context=context)


def _ocp_controller_client(namespace: str, context: str | None) -> Any:
    """Test seam: a controller client for ``namespace``; the token is read from its Secret."""
    from lab.openshift.client import controller_client
    from lab.openshift.kube import api_client

    return controller_client(api_client(context=context), namespace)


def _ocp_real_kube(namespace: str) -> Any:
    """Test seam: the controller's in-cluster Kubernetes access."""
    from lab.openshift.kube import real_kube_ops

    return real_kube_ops(namespace, in_cluster=True)


@openshift_app.command(name="setup")
def openshift_setup(
    namespace: str | None = typer.Option(
        None, "--namespace", help="target namespace (default: LAB_OCP_NAMESPACE, else the "
        "kubeconfig context's)"),
    storage_class: str | None = typer.Option(
        None, "--storage-class", help="a ReadWriteMany StorageClass (default: "
        "LAB_OCP_STORAGE_CLASS); required unless the cluster default is known to be RWX"),
    size: str = typer.Option("200Gi", "--size", help="size of the shared volume"),
    lab_wheel: Path | None = typer.Option(
        None, "--lab-wheel", help="ship this locally built lab wheel (<= 900 KiB) to the "
        "controller instead of installing a release from GitHub"),
) -> None:
    """One-time (and re-runnable) namespace setup: volume, RBAC, token, controller, service.

    Idempotent: objects are created if absent and patched if present, except the token Secret
    (a re-run keeps the token) and the volume claim (immutable). Needs namespaced rights only.
    Waits up to 5 minutes for the controller's /healthz, watching its pod meanwhile: an image
    that cannot be pulled, a crash loop, an unschedulable pod, a volume that cannot be
    provisioned or mounted, or a pod that cannot be created ends the wait early (at once, or
    after a minute for what can clear on its own: a pull error, Insufficient resources, a mount).

    Exit codes: 0 the controller is ready; 2 refused or failed before or while applying;
    5 applied, but the controller is not ready -- `controller_problem` in the JSON (and stderr)
    says why, with its log tail. What was applied stays applied: fix the cause and re-run.
    """
    from lab.openshift import admin
    from lab.openshift.kube import KubeError
    from lab.openshift.objects import OcpSettings

    try:
        context, ns = _ocp_target(namespace)
        target = _ocp_announce(context, ns)
        settings = OcpSettings.from_env(ns)
        if storage_class:
            settings = settings.model_copy(update={"storage_class": storage_class})
        report = admin.setup(
            _ocp_ops(ns, context), settings, size=size, lab_wheel=lab_wheel,
            health=lambda: _ocp_controller_client(ns, context).healthz(),
        )
        report.update(target)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(2, e)
    except KubeError as e:  # a refused API call is a report, not a traceback
        _emit({"error": str(e)})
        typer.echo(f"error: {e}", err=True)
        _fail(2, e)
    _emit(report)
    if report["controller"] != "ready":
        problem = report.get("controller_problem") or {}
        message = problem.get("message") or "the controller did not report ready"
        typer.echo(f"error: the controller is not ready: {message}", err=True)
        state = "; ".join(f"{label}: {problem[k]}" for k, label in (
            ("pod_phase", "pod"), ("container_state", "container")) if problem.get(k))
        if state:
            typer.echo(f"  {state}", err=True)
        tail = problem.get("log_tail") or []
        if tail:
            typer.echo(f"  last {len(tail)} line(s) of its log:", err=True)
            for line in tail:
                typer.echo(f"    {line}", err=True)
        typer.echo("  everything listed under `applied` stays applied: fix the cause, then re-run "
                   "`lab openshift setup` (`oc logs deploy/lab-controller` has the whole log)",
                   err=True)
        _fail(5, f"the controller is not ready: {message}")


@openshift_window_app.command(name="set")
def openshift_window_set(
    ranges: str = typer.Argument(..., help='e.g. "20:00-08:00" or "mon-fri 20:00-08:00, sat '
                                 'sun 00:00-24:00" (a range belongs to the day it starts on)'),
    tz: str = typer.Option(..., "--tz", help="IANA timezone, e.g. Europe/Berlin"),
    gpus: str | None = typer.Option(
        None, "--gpus", help="per-model GPU cap inside a window, e.g. H100=4,A100=2 (required)"),
    grace: str | None = typer.Option(
        None, "--grace", help="time a running job gets to checkpoint before a window closes "
        "(default 10m)"),
) -> None:
    """Set the daily windows in which the controller may run jobs, and the per-model GPU cap."""
    from lab.openshift import admin
    from lab.openshift.kube import KubeError

    if not (gpus or "").strip():
        raise typer.BadParameter("--gpus is required, e.g. --gpus H100=4", param_hint="--gpus")
    try:
        context, ns = _ocp_target(None)
        target = _ocp_announce(context, ns)
        try:
            client: Any = _ocp_controller_client(ns, context)
        except (LabError, KubeError):
            client = None  # the schedule is written either way; the running segments unknown
        report = admin.set_window(_ocp_ops(ns, context), ns, ranges=ranges, tz=tz, gpus=gpus,
                                  grace=grace, client=client)
        report.update(target)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(2, e)
    except KubeError as e:  # a refused API call is a report, not a traceback
        _emit({"error": str(e)})
        typer.echo(f"error: {e}", err=True)
        _fail(2, e)
    _emit(report)
    for warning in report.get("warnings") or []:
        typer.echo(f"warning: {warning}", err=True)
    for seg in report.get("segments_past_new_close") or []:
        # Their pods keep the close they started with: only the controller stops them earlier.
        typer.echo(f"warning: running job {seg['job_id']} keeps its segment's close "
                   f"{seg['segment_close_at']} (later than the new {seg['new_close_at']}); the "
                   "controller alone stops it at the new close", err=True)


@openshift_window_app.command(name="show")
def openshift_window_show() -> None:
    """Show the windows, whether one is open now, and the GPUs in use (when the controller
    answers) -- and `schedule_error` when the controller cannot read or parse them."""
    from lab.openshift import admin
    from lab.openshift.kube import KubeError

    try:
        context, ns = _ocp_target(None)
        target = _ocp_announce(context, ns)
        try:
            client: Any = _ocp_controller_client(ns, context)
        except (LabError, KubeError):
            client = None  # no controller to ask; the ConfigMap is still the truth
        report = admin.show_window(_ocp_ops(ns, context), ns, client)
        report.update(target)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(2, e)
    except KubeError as e:  # a refused API call is a report, not a traceback
        _emit({"error": str(e)})
        typer.echo(f"error: {e}", err=True)
        _fail(2, e)
    _emit(report)
    if report.get("schedule_error"):
        typer.echo(f"warning: the controller cannot use the schedule: {report['schedule_error']} "
                   "-- it starts and stops nothing until it can (a controller older than this "
                   "lab: re-run `lab openshift setup`; else `lab doctor --cloud openshift`, "
                   "`oc logs deploy/lab-controller`)", err=True)


@openshift_app.command(name="controller")
def openshift_controller(
    namespace: str = typer.Option(..., "--namespace", help="the namespace this pod runs in"),
) -> None:
    """In-cluster entry point (run by the lab-controller Deployment, not by a person)."""
    from lab.openshift import admin
    from lab.openshift.controller import run_forever

    try:
        controller, server = admin.build_controller(namespace, kube=_ocp_real_kube(namespace))
    except LabError as e:
        _emit({"error": str(e)})
        # ...and as one plain line, last: the pod log's tail is what `lab openshift setup` shows.
        typer.echo(f"lab-controller: {e}", err=True)
        _fail(2, e)
    run_forever(controller, server)


def _ocp_job_store() -> JobStore:
    """Test seam: this project's job store, whose jobs are the only ones ``gc`` may delete."""
    return JobStore(repo_root() / "runs")


@openshift_app.command(name="gc")
def openshift_gc(
    yes: bool = typer.Option(False, "--yes", "-y", help="delete without asking"),
) -> None:
    """Delete this project's finished jobs' files (results, logs, checkpoints) from the shared
    volume.

    It SEES every job in the namespace but deletes only this project's (the job's runs-dir hash
    is this ``runs/``'s) whose outputs this machine has already fetched; other projects' jobs,
    unattributable ones and unfetched results are listed (``other_projects``, ``unattributed``,
    ``unfetched``) and never deleted. Lists first and asks; with no terminal and no --yes it
    refuses and exits 4. Jobs that are not finished are never touched.
    """
    from lab.openshift import admin
    from lab.openshift.kube import KubeError

    try:
        context, ns = _ocp_target(None)
        target = _ocp_announce(context, ns)
        client = _ocp_controller_client(ns, context)
        report = admin.gc(
            client, store=_ocp_job_store(), yes=yes, is_tty=_stdin_is_a_tty,
            confirm=lambda q: typer.confirm(q, err=True),
        )
        report.update({"namespace": ns, **target})
    except LabError as e:
        _emit({"error": str(e)})
        _fail(2, e)
    except KubeError as e:  # a refused API call is a report, not a traceback
        _emit({"error": str(e)})
        typer.echo(f"error: {e}", err=True)
        _fail(2, e)
    _emit(report)
    kept = [(k, x) for k in ("other_projects", "unattributed", "unfetched")
            for x in report.get(k) or []]
    if kept:
        # Informational: the volume is namespace-wide, the proof of ownership is this runs/.
        typer.echo(f"note: {len(kept)} finished job(s) on the volume were kept (not provably "
                   "this project's, or their outputs are not fetched here):", err=True)
        for k, x in kept:
            why = x.get("reason") or (f"project {x.get('project')}" if k == "other_projects"
                                      else "no owner recorded")
            typer.echo(f"  {k}: {x.get('job_id')} — {why}", err=True)
    if report.get("aborted"):
        _fail(4, f"not deleting ({report['reason']})")
    if report.get("failed"):
        _fail(5, f"{len(report['failed'])} job(s) could not be deleted")


workload_app = typer.Typer(
    help="Growing, tracked sets of work items on OpenShift.", no_args_is_help=True
)
app.add_typer(workload_app, name="workload")


def _workload_call(fn: Any) -> Any:
    """Run a library call; a ``LabError`` (a 409 conflict, an unknown workload) is an
    ``{"error": ...}`` on stdout and exit 1, like every other command."""
    from lab.workloads import RequestIdMismatch

    try:
        return fn()
    except RequestIdMismatch as e:  # a bad argument, like an unreadable --file
        _emit({"error": str(e)})
        _fail(2, e)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(1, e)


@workload_app.command(name="create")
def workload_create(
    command: str = typer.Option(..., "--command", "-c", help="entrypoint every item runs"),
    max_workers: int = typer.Option(..., "--max-workers", help="most items running at once"),
    accelerators: str | None = typer.Option(None, "--accelerators", help="e.g. H100:1 (default: CPU-only)"),
    cpus: int | None = typer.Option(None),
    memory: str | None = typer.Option(None, help="e.g. 8 or 8+ (GB)"),
    mount: list[str] = typer.Option(None, "--mount", help="mount an existing PVC, PVC:/abs/path[:ro] (repeatable)"),
    secret_env: list[str] = typer.Option(None, "--secret-env", help="expose a Secret's keys as env vars, by Secret NAME (repeatable)"),
    max_attempts: int = typer.Option(3, "--max-attempts", help="attempts per item before it fails"),
    name: str | None = typer.Option(None, help="a label for the workload"),
    request_id: str | None = typer.Option(None, "--request-id", help="makes a retried create return the same workload"),
    no_dirty: bool = typer.Option(False, "--no-dirty", help="refuse to create from a dirty working tree (default: snapshot the diff, FR-B1)"),
    no_preflight: bool = typer.Option(False, "--no-preflight", help="skip the pre-launch checks (see `lab doctor`)"),
) -> None:
    """Create a workload; prints {workload_id, replayed, context, namespace}. Add items with `append`."""
    from lab.workloads import create_resources

    def go() -> Any:
        resources = create_resources(
            accelerators=accelerators, cpus=cpus, memory=memory, mount=mount,
            secret_env=secret_env)
        return _lab("openshift").workloads.create(
            command=command, resources=resources, max_workers=max_workers,
            max_attempts=max_attempts, name=name, request_id=request_id,
            allow_dirty=not no_dirty, preflight=not no_preflight)

    _emit(_workload_call(go))


@workload_app.command(name="append")
def workload_append(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID", help="the workload to add items to"),
    file: Path = typer.Option(..., "--file", help="JSON append request: {request_id, params, items}"),
    request_id: str | None = typer.Option(None, "--request-id", help="fills the file's request_id, or must equal it"),
) -> None:
    """Append params and items. Replay-safe: resending the same request returns its receipt."""
    try:
        body = json.loads(file.read_text())
    except (OSError, ValueError) as e:
        _emit({"error": f"cannot read request file {file}: {e}"})
        _fail(2, e)
    if not isinstance(body, dict):
        _emit({"error": f"{file} must hold a JSON object"})
        _fail(2, "request file is not an object")
    from lab.workloads import apply_request_id

    _emit(_workload_call(lambda: _lab("openshift").workloads.append(
        workload_id, apply_request_id(body, request_id))))


@workload_app.command(name="status")
def workload_status(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
) -> None:
    """One workload's phase, progress, intake, per-state item counts, worker limit, code and lab version."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.status(workload_id)))


@workload_app.command(name="items")
def workload_items(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
    state: str | None = typer.Option(None, "--state", help="only items in this state"),
    group: str | None = typer.Option(None, "--group", help="only items of this group"),
    limit: int | None = typer.Option(None, "--limit", help="page size"),
    cursor: str | None = typer.Option(None, "--cursor", help="the previous page's next cursor"),
) -> None:
    """One page of a workload's items."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.items(
        workload_id, states=[state] if state else None, group=group, limit=limit,
        cursor=cursor)))


@workload_app.command(name="manifest")
def workload_manifest(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
    limit: int | None = typer.Option(None, "--limit", help="one page of this many items (default: the whole manifest)"),
    cursor: str | None = typer.Option(None, "--cursor", help="the previous page's next cursor"),
) -> None:
    """The workload's provenance manifest: every item, unless --limit/--cursor ask for one page."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.manifest(
        workload_id, limit=limit, cursor=cursor)))


@workload_app.command(name="seal")
def workload_seal(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
) -> None:
    """Declare the workload complete: no more appends."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.seal(workload_id)))


@workload_app.command(name="list")
def workload_list() -> None:
    """Every workload on the cluster."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.list_workloads()))


@workload_app.command(name="pause")
def workload_pause(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
) -> None:
    """Stop handing out items: running items are asked to stop (saving a checkpoint if they
    can) and go back to the queue; workers then exit. Completed results are kept. Safe to repeat."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.pause(workload_id)))


@workload_app.command(name="resume")
def workload_resume(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
) -> None:
    """Undo a pause: workers start again (in the next window). Also clears `blocked`, paused or
    not, so a worker is tried at once (`already` says whether it was paused)."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.resume(workload_id)))


@workload_app.command(name="cancel")
def workload_cancel(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
) -> None:
    """Cancel every queued item and accept nothing more; running items are stopped. Results
    already accepted are kept (and one a running item still completes is accepted)."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.cancel(workload_id)))


@workload_app.command(name="retry")
def workload_retry(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
    items: list[str] = typer.Option(None, "--items", help="only this item key, group/param (repeatable: --items g1/p1 --items g2/p1); default every failed item"),
) -> None:
    """Put failed items back in the queue with a fresh attempt budget. Their attempt history is
    kept. Safe to repeat: an item already queued again is left alone."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.retry(
        workload_id, list(items) if items else None)))


@workload_app.command(name="results")
def workload_results(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
    to: Path | None = typer.Option(None, "--to", help="also download every result to DIR/<group>/<param>/: its result.json (checked against result_sha256), then each file it lists, checked against its sha256 (files already there and identical are skipped)"),
    limit: int | None = typer.Option(None, "--limit", help="at most this many results (default: all)"),
    cursor: str | None = typer.Option(None, "--cursor", help="the previous page's next_cursor"),
) -> None:
    """The accepted results: each item's key, group, params, accepted attempt, the sha256 of
    its result.json (result_sha256) and its file count. With --to, downloads and verifies them
    (result.json against result_sha256, each file against result.json); a mismatch exits 1."""
    _emit(_workload_call(lambda: _lab("openshift").workloads.results(
        workload_id, to=to, limit=limit, cursor=cursor)))


@workload_app.command(name="wait")
def workload_wait(
    workload_id: str = typer.Argument(..., metavar="WORKLOAD_ID"),
    until: str = typer.Option(..., "--until", help="caught-up | finished (a cancelled workload also ends the wait, with exit 4)"),
    timeout: str | None = typer.Option(None, help="give up after this long, e.g. 30m (default: no limit)"),
    poll: str = typer.Option("30s", help="seconds between reads, e.g. 30s (floor 30s)"),
) -> None:
    """Block until the workload is caught up (or finished); prints its status. Exit 0 only when
    --until is reached, 4 when the workload was cancelled instead (so `wait && publish` cannot
    publish it), 1 on --timeout (the last status is printed) or an error, 2 bad args."""
    from lab.workloads import WaitArgError, WaitTimeout, wait_args

    try:
        args = wait_args(until, timeout, poll)
    except WaitArgError as e:
        raise typer.BadParameter(str(e)) from e
    try:
        out = _lab("openshift").workloads.wait(
            workload_id, until=args.until, timeout_s=args.timeout_s, poll_s=args.poll_s)
    except WaitTimeout as e:
        _emit(e.status)
        _fail(1, e)
    except LabError as e:
        _emit({"error": str(e)})
        _fail(1, e)
    _emit(out)
    if out.get("progress") == "cancelled":
        _fail(4, f"workload {workload_id} was cancelled before it was {until}")


def main(argv: list[str] | None = None) -> None:
    """Console entry point.

    Runs ``app()`` in ordinary (standalone) click dispatch — so stdout, stderr and every exit
    code (``lab wait``'s 3 teardown / 4 fail-fast included) are exactly what they were before
    this module started keeping a ledger — then folds the outcome into it afterward.

    ``standalone_mode=False`` looked like the natural way to tell a usage error apart from a
    command that ran and failed, and to recover the ``__cause__`` behind every existing
    ``raise typer.Exit(code=1) from e`` site for free. Neither held up: click's own dispatcher
    special-cases ``Exit`` and converts it straight to a plain return value even when
    ``standalone_mode=False`` — discarding the exception, and therefore its ``__cause__``,
    before any caller-level ``except`` could ever see it — and the exception it actually raises
    lives in ``typer._click``, a private vendored fork of click with no relationship to the
    top-level ``click`` package (confirmed: ``typer.Exit.__mro__`` has no ``click`` class in it,
    and a probe showed ``app(args=[...], standalone_mode=False)`` *returning* the exit code
    rather than raising). So: real standalone dispatch, and ``_fail`` records the reason for a
    non-zero exit explicitly, at the point it's known, instead of this function trying to
    reconstruct it after the fact.
    """
    outcome, code, error = "ok", 0, None
    usage_errors: list[dict[str, Any]] = []
    try:
        with _capturing_usage_errors(usage_errors):
            app(args=argv)
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if code == 1 and _caused_by_broken_pipe(e):
            # `lab submit --help | head -3`: the reader closed the pipe mid-write. click catches
            # the EPIPE itself and exits 1 (core.py:1102) — so this never arrives as a
            # BrokenPipeError we could catch, and the exit code depends purely on whether the
            # caller piped. That is why the same `--help` looked non-deterministic across 31
            # recorded calls, half of them filed as failures in `lab history` (F6). A reader
            # walking away is not our failure; every other CLI exits 0.
            events.finish_current(outcome="ok", exit_code=0, error=None)
            sys.exit(0)
        # click's own dispatch (`typer/core.py::_main`) catches a Ctrl-C raised *during a
        # command* itself and re-raises it as `Exit(130)` before we ever see a raw
        # KeyboardInterrupt — so the common case arrives here, not in the handler below.
        outcome = "ok" if code == 0 else ("interrupted" if code == 130 else "error")
    except KeyboardInterrupt:
        # Only reachable for a Ctrl-C outside that window (e.g. during shell-completion
        # handling or before click's dispatch takes over) — kept as a safety net.
        code, outcome = 130, "interrupted"
    except Exception as e:  # noqa: BLE001 — record, then behave exactly as before
        traceback.print_exc()
        code, outcome, error = 1, "crash", events.error_dict(e)
    call = events.current()
    if call is None:
        if outcome != "ok":
            # Parsing never reached the group callback (unknown command, group-level bad flag),
            # so no call is open. Synthesise one: a caller getting the interface wrong is a
            # finding, and the sanitized argv on it is what tells the reader what was typed.
            events.begin("cli", "<unparsed>", {"argv": sanitize_argv(sys.argv[1:])})
            if outcome == "error":
                outcome = "usage_error"
            if usage_errors:
                error = usage_errors[-1]
            if hint := _synonym_hint(list(argv if argv is not None else sys.argv[1:])):
                typer.echo(f"lab: did you mean `lab {hint}`?", err=True)
    elif outcome == "error":
        note = _last_error_note(call)
        if note is not None:
            error = note
        elif code == 2:
            # A known command's own option parsing rejected the input (bad flag, bad type) —
            # click's parser raised before the command body ever ran, so no `_fail` call
            # recorded a reason. `_capturing_usage_errors` is what makes the argv already on the
            # open record more than the only explanation: it carries the message click itself
            # printed (which flag, which value, why) straight into the ledger.
            outcome = "usage_error"
            if usage_errors:
                error = usage_errors[-1]
        else:
            error = {"type": "Exit", "message": f"exited {code}", "where": None}
    # Hand the failure to whoever has hit it before. Stderr, so stdout stays parseable JSON, and
    # only on a signed error — an unsigned one would match every note and become a nag (R10).
    if outcome != "ok" and (advice := lab_notes.push_for_error(error)) is not None:
        typer.echo(advice, err=True)
    events.finish_current(outcome=outcome, exit_code=code, error=error)
    sys.exit(code)


if __name__ == "__main__":
    main()
