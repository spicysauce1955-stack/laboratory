"""The fleet watcher: ends the billing machines of fleet runs whose loop has gone silent.

A fleet run's loop (:mod:`lab.fleet.loop`) runs on a laptop. When the laptop sleeps or the loop
dies, its machines bill on: a Vast or RunPod worker deletes its own rental once the loop's
heartbeat is ``deadman_s`` (600 s) old, but a self-delete can fail, and a Salad machine cannot end
its own billing at all. ``lab fleet watch --once`` -- run every 60 s by a systemd timer on a small
always-on droplet (``deploy/fleet-watcher``) -- is the backstop. One pass (:func:`watch_once`):

1. **Lists** every instance whose label has a fleet label's shape, once per provider
   (:meth:`~lab.fleet.providers.base.Provider.fleet_instances`): one account-wide listing per
   provider per minute, never one per run. A listing that is not whole
   (:class:`~lab.fleet.providers.base.ListingError`, a row naming another provider or no usable
   id) is *nothing known on that provider this minute*, never "gone".
2. **Reads**, only for a run with an instance that bills and only *after* every listing, what
   this bucket says of it (:func:`read_run`): whether its ``spec.json`` is here and when it was
   written, and its loop's newest heartbeat -- ``loop_heartbeat.json``, and when that is missing
   (a loop from before it, ruling R6) or stale, the ``loop_heartbeat_at`` of the run's newest
   assignments (``machines/*/assignment.json``, which the loop rewrites every tick: one listing,
   then the :data:`ASSIGNMENTS_READ` newest by the store's time) -- each time the later of the
   one written in the object and the store's ``LastModified`` of it, so a laptop clock running
   behind never makes a live loop read silent. Listing first is what keeps a
   rental made after a nap safe: the loop writes its heartbeat *before* it rents, so any rental a
   listing shows is never newer than the heartbeat read after it. A read that fails, reads as
   nonsense or would start past the deadline is *nothing known about that run this minute*.
3. **Decides** (:func:`plan_watch`, pure). A run is acted on only when its instances' labels
   parse as fleet machine labels of it (``<cluster name>-mNN``, :func:`parse_fleet_label`), its
   ``spec.json`` is in this bucket, at least one of them bills, and its loop is silent: the
   newest heartbeat older than :data:`SILENT_AFTER_S` (15 min -- more than the workers' 600 s
   dead-man plus slack, so on Vast and RunPod they should already have ended themselves), or no
   heartbeat at all and a ``spec.json`` older than that. Then every listed instance of the run is
   destroyed, stopped (non-billing) RunPod pods included; the run itself is never ended -- except
   a billing instance the provider says was created less than :data:`SILENT_AFTER_S` ago
   (ruling R20), reported as ``too_young`` and left alone: a truly silent loop cannot have
   rented in that window, so such a rental is a live loop whose heartbeat is stale for another
   reason (its PUT failed, or the laptop slept between the heartbeat and the create). A run
   whose only billing instances are too young is not acted on at all. A fleet-shaped label with
   no ``spec.json`` here is reported (``unattributed``) and never touched -- another bucket's
   run, another project's, or a name that only looks like one -- and a SkyPilot cluster name
   (``lab-break-hashes-…``) is no fleet machine label at all.
4. **Destroys** each through its own provider and appends each outcome -- ``confirmed``,
   ``failed`` or ``unknown`` (a destroy that raises or answers anything else) -- to the run's
   ``watcher_log.jsonl``. The loop folds the ``confirmed`` lines in on its next scheduled tick
   and carries on; anything else is left to its own teardown and checks.
5. **Writes its heartbeat**, ``fleet/_watcher/heartbeat.json``: when the pass ended, the lab
   version, the watcher's id (:func:`watcher_id`) and what it covers -- the bucket, the
   providers it could act on *this pass* (``providers``: those it holds keys for,
   :func:`build_watch_providers`, ruling R7, **and listed whole this pass** -- a provider it
   could not list, it could not end anything on; ``configured`` names every one it holds keys
   for, for diagnostics) and the Salad org and project. The Salad gate and ``lab doctor`` read
   it; the deploy waits for it. A transient listing failure so costs a run at most a minute of
   Salad offers, never a Salad machine rented under a watcher that cannot end it.

**A pass is bounded** (the unit's ``TimeoutStartSec=50``): once :data:`WATCH_DEADLINE_S` has
passed since it began it starts no listing, read or destroy, and only writes what it did and its
heartbeat. :func:`run_once` builds every provider client to end its calls by that deadline and
every R2 call by :data:`WATCH_HARD_DEADLINE_S`. What a pass leaves is the next minute's.

``fleet/_watcher/`` is not a run: no fleet label names it (run ids are job ids), and the watcher
never lists ``fleet/``. Imports neither ``requests``, ``vastai-sdk`` nor ``boto3`` at module scope.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, cast

from lab import __version__
from lab.backends.skypilot import parse_cluster_name
from lab.fleet.coord import HOST_JSON_MAX_BYTES, WATCHER_HEARTBEAT_KEY, FleetStore
from lab.fleet.providers import PROVIDER_NAMES, ProviderSet, build_providers, provider_title
from lab.fleet.providers.base import (
    Id,
    Instance,
    KeyFileError,
    ListingError,
    Provider,
    id_sort_key,
    read_key,
)
from lab.fleet.vast import is_fleet_label
from lab.redact import redact

if TYPE_CHECKING:
    from lab.storage import R2Store

#: A run's loop is silent once its newest heartbeat is older than this: more than the workers'
#: 600 s dead-man plus slack (design §7.6).
SILENT_AFTER_S = 900.0
#: No listing, read or destroy starts this long after a pass began (the unit kills it at 50 s).
WATCH_DEADLINE_S = 40.0
#: Every R2 call of a pass -- its closing writes included -- ends by this long after it began.
WATCH_HARD_DEADLINE_S = 45.0
#: The watcher's R2 client: one attempt, short timeouts, and each call bounded as a whole.
R2_CONNECT_TIMEOUT_S = 3
R2_READ_TIMEOUT_S = 5
R2_CALL_BOUND_S = 8.0
#: The watcher's id in its heartbeat (the deploy sets the droplet's name); else the host name.
WATCHER_ID_ENV = "LAB_FLEET_WATCHER_ID"
#: With the loop's heartbeat missing or stale, this many of a run's newest assignments (by the
#: store's ``LastModified``; any it gives no time for as well) are read for a fresher one. A
#: loop writes its assignments one tick at a time, so the newest write holds its newest time;
#: three is margin, and keeps a long run's reads from growing with its machines.
ASSIGNMENTS_READ = 3
#: Destroy outcomes, as everywhere else; anything else a provider answers reads ``unknown``.
OUTCOMES = ("confirmed", "failed", "unknown")

_ORDER = {name: i for i, name in enumerate(PROVIDER_NAMES)}
_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")


class WatchRefused(RuntimeError):
    """A pass that cannot run at all (no R2 to read or write)."""


class _DeadlinePassed(RuntimeError):
    """The pass's deadline passed before a read could start."""


# ------------------------------------------------------------------------------- pure decisions


def parse_fleet_label(label: str) -> tuple[str, int] | None:
    """``(run_id, machine index)`` for a fleet machine label -- ``<cluster name>-mNN``
    (:func:`lab.fleet.vast.fleet_label`), whose cluster name
    :func:`~lab.backends.skypilot.parse_cluster_name` reads a job id from -- else ``None``: a
    SkyPilot cluster name, one in another case or with stray spaces, anything else. Shape only:
    it proves no ownership."""
    if not isinstance(label, str) or not is_fleet_label(label):
        return None
    head, _, index = label.rpartition("-m")
    ident = parse_cluster_name(head)
    return None if ident is None else (ident.job_id, int(index))


@dataclass(frozen=True)
class RunView:
    """What this bucket says of one run, read after the listings. ``spec_exists``: its
    ``spec.json`` is here. ``heartbeat_at``: the newest heartbeat its loop wrote that could be
    found (``None``: none). ``spec_written_at``: when its ``spec.json`` was written, by the
    store's clock (``None``: not known)."""

    run_id: str
    spec_exists: bool
    heartbeat_at: datetime | None
    spec_written_at: datetime | None


@dataclass(frozen=True)
class WatchPlan:
    """``destroy``: what to destroy, every instance that bills first. ``unattributed``:
    fleet-shaped instances of runs with no ``spec.json`` in this bucket -- reported, never
    touched. ``too_young``: billing instances of silent runs created less than the silence
    window ago (ruling R20) -- reported, never touched. ``silent_runs``: the runs acted on."""

    destroy: list[Instance] = field(default_factory=list)
    unattributed: list[Instance] = field(default_factory=list)
    too_young: list[Instance] = field(default_factory=list)
    silent_runs: list[str] = field(default_factory=list)


def is_silent(view: RunView, now: datetime, *, silent_after_s: float = SILENT_AFTER_S) -> bool:
    """Has ``view``'s loop been silent for more than ``silent_after_s`` at ``now``? Its newest
    heartbeat says; with none, the age of its ``spec.json`` (the loop writes its heartbeat
    before its first rent). A run with no ``spec.json``, or with neither time known, is never
    silent: nothing proves it."""
    if not view.spec_exists:
        return False
    since = view.heartbeat_at if view.heartbeat_at is not None else view.spec_written_at
    return since is not None and (now - since).total_seconds() > silent_after_s


def _by_id(i: Instance) -> tuple[int, str, tuple[int, int, str]]:
    return (_ORDER.get(i.provider, len(_ORDER)), i.provider, id_sort_key(i.instance_id))


def _by_run(instances: Sequence[Instance]) -> dict[str, list[Instance]]:
    """The instances whose labels are fleet machine labels, by run id (others are dropped)."""
    out: dict[str, list[Instance]] = {}
    for inst in instances:
        parsed = parse_fleet_label(inst.label)
        if parsed is not None:
            out.setdefault(parsed[0], []).append(inst)
    return out


def is_too_young(inst: Instance, now: datetime, *,
                 silent_after_s: float = SILENT_AFTER_S) -> bool:
    """Was billing instance ``inst`` created, by its provider's own clock, less than
    ``silent_after_s`` before ``now`` (or after it: a clock ahead of ours reads as young)?
    ``False`` with no creation time: the watcher then acts as it did before ruling R20."""
    return (inst.bills and inst.created_at is not None
            and (now - inst.created_at).total_seconds() < silent_after_s)


def plan_watch(
    now: datetime,
    runs: Mapping[str, RunView],
    instances: Sequence[Instance],
    *,
    silent_after_s: float = SILENT_AFTER_S,
) -> WatchPlan:
    """What a pass does with what it listed and read (pure). Only instances whose label is a
    fleet machine label count; a run absent from ``runs`` was not read this minute (nothing of
    it bills, or its reads failed) and is left alone. A run with no ``spec.json`` is reported,
    all its instances ``unattributed``. Of a run whose loop :func:`is_silent`, each billing
    instance created within ``silent_after_s`` (:func:`is_too_young`, ruling R20) is reported
    as ``too_young`` and left alone; when another of its instances bills, every other listed one
    is destroyed -- a stopped one that bills nothing too, after every one that bills (a stopped
    one alone, like a too-young one alone, never makes a run actionable)."""
    destroy: list[Instance] = []
    unattributed: list[Instance] = []
    too_young: list[Instance] = []
    silent: list[str] = []
    for run_id, group in sorted(_by_run(instances).items()):
        group = sorted(group, key=_by_id)
        view = runs.get(run_id)
        if view is None or view.run_id != run_id:
            continue
        if not view.spec_exists:
            unattributed += group
            continue
        if not is_silent(view, now, silent_after_s=silent_after_s):
            continue
        young = [i for i in group if is_too_young(i, now, silent_after_s=silent_after_s)]
        rest = [i for i in group if not is_too_young(i, now, silent_after_s=silent_after_s)]
        too_young += young
        if any(i.bills for i in rest):
            destroy += rest
            silent.append(run_id)
    destroy.sort(key=lambda i: not i.bills)  # stable: by run, provider and id otherwise
    return WatchPlan(destroy=destroy, unattributed=unattributed, too_young=too_young,
                     silent_runs=silent)


# ------------------------------------------------------------------------------- the I/O shell


def _safe(text: object) -> str:
    """``text`` fit for a log line or the pass's JSON: credentials masked, URL queries cut."""
    return _URL_QUERY.sub(r"\1?<query-redacted>", redact(str(text)))[:500]


def _err(e: BaseException) -> str:
    return _safe(f"{type(e).__name__}: {e}")


def _say(msg: str) -> None:
    """A diagnostic on stderr (stdout carries the pass's JSON alone). Never raises."""
    try:
        sys.stderr.write(f"lab-fleet-watch: {_safe(msg)}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value: object, what: str) -> datetime:
    """An ISO 8601 time (``Z`` or an offset; a naive one is UTC), or :class:`ValueError`."""
    if not isinstance(value, str):
        raise ValueError(f"{what} carries no readable time")
    t = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t


def _time_in(r2: R2Store, key: str, field_name: str) -> datetime | None:
    """The time in field ``field_name`` of the JSON object at ``key``: ``None`` when there is no
    such object; :class:`ValueError` when it is too large, not JSON, or has no readable time
    there -- nonsense where a heartbeat should be proves nothing, so it is never "none"."""
    data = r2.get_bytes(key, max_bytes=HOST_JSON_MAX_BYTES)
    if data is None:
        return None
    obj = json.loads(data.decode())
    if not isinstance(obj, dict):
        raise ValueError(f"{key} is not a JSON object")
    return _parse_time(obj.get(field_name), f"{key} ({field_name})")


def read_run(
    r2: R2Store,
    run_id: str,
    *,
    now: datetime,
    silent_after_s: float = SILENT_AFTER_S,
    go_on: Callable[[], bool] = lambda: True,
) -> RunView:
    """What this bucket says of ``run_id`` (see the module docstring, step 2): its
    ``spec.json`` (HEAD: whether it is here, and when it was written), its loop's heartbeat --
    and, when that is missing or no fresher than ``silent_after_s`` at ``now`` (ruling R6), the
    ``loop_heartbeat_at`` of the run's assignments: one listing of its ``machines/``, then the
    :data:`ASSIGNMENTS_READ` newest by the store's time and every one it gives no time for,
    newest first, until one is fresh. Raises when a read fails or reads as nonsense, and when
    ``go_on`` says no before a read starts (the pass's deadline): then nothing is known about
    the run.

    Each of those times is the later of the one the loop wrote (by the laptop's clock) and the
    object's ``LastModified`` (by the store's): only the loop writes either object, so a write
    the store dates is evidence the loop was alive then, and a laptop clock running more than
    the silence window behind (final review, minor 4) can no longer make a live run read
    silent. It only ever adds evidence of life. The heartbeat's ``LastModified`` costs a HEAD,
    asked only when the time it carries is not fresh; the assignments' come with their
    listing."""
    fs = FleetStore(r2, run_id)

    def later(a: datetime | None, b: datetime | None) -> datetime | None:
        return a if b is None or (a is not None and a >= b) else b

    def read() -> None:
        if not go_on():
            raise _DeadlinePassed("not read: the pass's deadline passed")

    def fresh(t: datetime | None) -> bool:
        return t is not None and (now - t).total_seconds() <= silent_after_s

    read()
    written = r2.last_modified(fs.spec_key())
    if written is None:
        return RunView(run_id, spec_exists=False, heartbeat_at=None, spec_written_at=None)
    read()
    newest = _time_in(r2, fs.loop_heartbeat_key(), "at")
    if newest is not None and not fresh(newest):
        read()  # the store's time of the same object: a laptop clock behind cannot hide it
        newest = later(newest, r2.last_modified(fs.loop_heartbeat_key()))
    if not fresh(newest):
        read()
        listed = [(k, t) for k, t in r2.list_times(f"{fs.prefix}/machines/")
                  if k.endswith("/assignment.json")]
        stamped = dict(listed)
        timed = sorted(((t, k) for k, t in listed if t is not None), reverse=True)
        keys = [k for k, t in listed if t is None] + [k for _, k in timed[:ASSIGNMENTS_READ]]
        for key in keys:
            read()
            at = _time_in(r2, key, "loop_heartbeat_at")
            newest = later(newest, later(at, stamped.get(key)))
            if fresh(newest):
                break
    return RunView(run_id, spec_exists=True, heartbeat_at=newest, spec_written_at=written)


def _whole(name: str, found: object) -> list[Instance]:
    """``name``'s listing, or :class:`ListingError` when it cannot be trusted whole: not a list,
    or a row that is not an instance of ``name`` with a usable id and label."""
    if not isinstance(found, list):
        raise ListingError(f"the listing returned a {type(found).__name__}, not a list")
    for inst in found:
        iid = inst.instance_id if isinstance(inst, Instance) else None
        if (not isinstance(inst, Instance) or inst.provider != name or isinstance(iid, bool)
                or not isinstance(iid, (int, str)) or not isinstance(inst.label, str)):
            raise ListingError("a listed row is not one of its instances with a usable id")
    return found


def _destroy(provider: Provider, instance_id: Id) -> str:
    """The provider's verdict on destroying ``instance_id``; ``unknown`` when it raises or
    answers anything but the three outcomes."""
    try:
        out = provider.destroy(instance_id)
    except Exception as e:  # noqa: BLE001 — a destroy whose result cannot be read
        _say(f"destroying {instance_id} raised ({_err(e)}): unknown")
        return "unknown"
    return out if out in OUTCOMES else "unknown"


def _row(inst: Instance, run_id: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {} if run_id is None else {"run_id": run_id}
    row.update(provider=inst.provider, instance_id=inst.instance_id, label=inst.label,
               bills=inst.bills,
               created_at=_iso(inst.created_at) if inst.created_at is not None else None)
    return row


def _view_json(view: RunView, now: datetime, silent_after_s: float) -> dict[str, Any]:
    return {
        "spec_exists": view.spec_exists,
        "heartbeat_at": _iso(view.heartbeat_at) if view.heartbeat_at else None,
        "spec_written_at": _iso(view.spec_written_at) if view.spec_written_at else None,
        "silent": is_silent(view, now, silent_after_s=silent_after_s),
    }


def watch_once(
    r2: R2Store,
    providers: ProviderSet,
    *,
    now: Callable[[], datetime],
    coverage: dict[str, Any],
    deadline_s: float = WATCH_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
    silent_after_s: float = SILENT_AFTER_S,
) -> dict[str, Any]:
    """One pass (the module docstring's five steps) over ``providers`` -- the ones the watcher
    holds keys for -- and the bucket ``r2``. ``now``: the wall clock heartbeats are aged on;
    ``coverage``: what the heartbeat says it covers (:func:`coverage_for`: ``watcher_id``,
    ``bucket``, ``providers``, ``salad_org``, ``salad_project``). No listing, read or destroy
    starts once ``deadline_s`` has passed on ``clock``; what it did and its heartbeat are
    written anyway. Returns what it did, as JSON-ready data."""
    deadline = clock() + deadline_s

    def go_on() -> bool:
        return clock() < deadline

    started = now()
    instances: list[Instance] = []
    listed: dict[str, int] = {}
    unreadable_providers: dict[str, str] = {}
    for name, provider in providers.items():
        if not go_on():
            unreadable_providers[name] = "not listed: the pass's deadline passed"
            continue
        try:
            found = _whole(name, provider.fleet_instances())
        except Exception as e:  # noqa: BLE001 — not whole is "nothing known", never "gone"
            unreadable_providers[name] = _err(e)
            _say(f"{provider_title(name)} could not be listed whole; nothing is done there this "
                 f"minute ({_err(e)})")
            continue
        listed[name] = len(found)
        instances += found

    runs: dict[str, RunView] = {}
    unreadable_runs: dict[str, str] = {}
    for run_id, group in sorted(_by_run(instances).items()):
        if not any(i.bills for i in group):
            continue  # a stopped pod alone never makes a run actionable: not even read
        try:
            runs[run_id] = read_run(r2, run_id, now=now(), silent_after_s=silent_after_s,
                                    go_on=go_on)
        except Exception as e:  # noqa: BLE001 — unreadable is "nothing known about it"
            unreadable_runs[run_id] = _err(e)
            if not isinstance(e, _DeadlinePassed):
                _say(f"run {run_id} could not be read; nothing is done for it this minute "
                     f"({_err(e)})")

    decided = now()
    plan = plan_watch(decided, runs, instances, silent_after_s=silent_after_s)
    for inst in plan.too_young:
        _say(f"run {_run_of(inst)}: {provider_title(inst.provider)} instance {inst.instance_id} "
             f"was created {_iso(inst.created_at) if inst.created_at else '?'}, within the "
             "silence window: a silent loop cannot have rented it, so it is left alone (R20)")
    destroyed: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    lines: dict[str, list[dict[str, Any]]] = {}
    for inst in plan.destroy:
        run_id = _run_of(inst)
        if not go_on():
            deferred.append(_row(inst, run_id))
            continue
        outcome = _destroy(providers[inst.provider], inst.instance_id)
        line = {"at": _iso(now()), "instance_id": inst.instance_id, "provider": inst.provider,
                "label": inst.label, "outcome": outcome}
        lines.setdefault(run_id, []).append(line)
        destroyed.append({"run_id": run_id, **line})
        if outcome != "confirmed":
            _say(f"run {run_id}: destroying {provider_title(inst.provider)} instance "
                 f"{inst.instance_id} is {outcome}; tried again next minute while it is listed")
    if deferred:
        _say(f"the pass's deadline passed: {len(deferred)} destroy(s) left to the next minute")

    log_errors: dict[str, str] = {}
    for run_id, run_lines in lines.items():
        try:
            FleetStore(r2, run_id).append_watcher_log(run_lines)
        except Exception as e:  # noqa: BLE001 — the loop still sees the machine gone by listing
            log_errors[run_id] = _err(e)
            _say(f"run {run_id}: its watcher log could not be written ({_err(e)})")

    # What the heartbeat vouches for: only providers this pass listed whole. A provider whose
    # listing failed (or was never reached) is one the watcher could end nothing on, and the
    # Salad gate trusts this list (final review, Important 2).
    configured = [str(n) for n in coverage.get("providers") or []]
    covered = [n for n in configured if n in listed]
    heartbeat = {**coverage, "providers": covered, "configured": configured,
                 "at": _iso(now()), "lab_version": __version__}
    heartbeat_error: str | None = None
    try:
        r2.put_text(WATCHER_HEARTBEAT_KEY, json.dumps(heartbeat))
    except Exception as e:  # noqa: BLE001 — reported: a watcher that cannot say so looks dead
        heartbeat_error = _err(e)
        _say(f"the watcher's heartbeat could not be written ({heartbeat_error})")
    return {
        "at": _iso(started),
        "watcher_id": coverage.get("watcher_id"),
        "lab_version": __version__,
        "bucket": coverage.get("bucket"),
        "providers": list(providers),
        "covered": covered,
        "listed": listed,
        "unreadable_providers": unreadable_providers,
        "runs": {r: _view_json(v, decided, silent_after_s) for r, v in runs.items()},
        "unreadable_runs": unreadable_runs,
        "destroyed": destroyed,
        "deferred": deferred,
        "unattributed": [_row(i) for i in plan.unattributed],
        "too_young": [_row(i, _run_of(i)) for i in plan.too_young],
        "log_errors": log_errors,
        "deadline_passed": not go_on(),
        "heartbeat_written": heartbeat_error is None,
        "heartbeat_error": heartbeat_error,
    }


def _run_of(inst: Instance) -> str:
    parsed = parse_fleet_label(inst.label)
    assert parsed is not None  # only fleet machine labels are ever planned
    return parsed[0]


# ------------------------------------------------------------------------------- building a pass


def watcher_id() -> str:
    """This watcher's id: ``$LAB_FLEET_WATCHER_ID`` (the deploy sets the droplet's name, and
    waits for a heartbeat carrying it), else the host name."""
    return os.environ.get(WATCHER_ID_ENV, "").strip() or socket.gethostname()


def _key_missing(name: str) -> str | None:
    """Why provider ``name`` cannot be watched here for want of a key (or Salad's org and
    project), or ``None``. Presence only, where each client reads it: no key is ever printed.
    A ``_FILE`` that cannot be read raises :class:`KeyFileError` (its text names the path)."""
    if name == "vast":
        if os.environ.get("VAST_API_KEY", "").strip():
            return None
        from lab.doctor import _vast_key_files

        files = _vast_key_files()
        if any(p.is_file() for p in files):
            return None
        return ("no Vast API key ($VAST_API_KEY is unset and none of "
                + ", ".join(str(p) for p in files) + " exists)")
    if name == "runpod":
        return None if read_key("RUNPOD_API_KEY") else (
            "no RunPod API key ($RUNPOD_API_KEY or $RUNPOD_API_KEY_FILE)")
    if name == "salad":
        missing = [v for v in ("SALAD_ORG", "SALAD_PROJECT") if not os.environ.get(v, "").strip()]
        if not read_key("SALAD_API_KEY"):
            missing.insert(0, "SALAD_API_KEY (or SALAD_API_KEY_FILE)")
        return "missing " + ", ".join(missing) if missing else None
    return None


def _default_factories(
    deadline: float, clock: Callable[[], float]
) -> dict[str, Callable[[], Provider]]:
    """The read path's bounded clients (:mod:`lab.backends.fleet`): one attempt per request,
    every call bounded, none started -- or left running -- past ``deadline`` on ``clock``, and
    Vast's calls 2 s apart. Salad's is on ``SALAD_ORG``/``SALAD_PROJECT`` (the watcher's own
    scope, which its heartbeat names; no run's pinned pair)."""
    from lab.backends import fleet as fleet_backend

    return {
        "vast": lambda: fleet_backend._vast_fleet(deadline=deadline, clock=clock),
        "runpod": lambda: fleet_backend._runpod_fleet(deadline=deadline, clock=clock),
        "salad": lambda: fleet_backend._salad_fleet(
            org=None, project=None, deadline=deadline, clock=clock),
    }


def _check_names(names: Sequence[str]) -> None:
    """:class:`ValueError` naming every one of ``names`` that is no provider at all."""
    unknown = [n for n in names if n not in PROVIDER_NAMES]
    if unknown:
        raise ValueError(f"unknown provider(s) {', '.join(repr(n) for n in unknown)} "
                         f"(known: {', '.join(PROVIDER_NAMES)})")


def build_watch_providers(
    names: Sequence[str],
    *,
    deadline: float,
    clock: Callable[[], float],
    factories: Mapping[str, Callable[[], Provider]] | None = None,
) -> ProviderSet:
    """Ruling R7: the providers of ``names`` (in that order, each once) whose keys are present
    and whose clients can be built (:func:`_default_factories`, or ``factories``' own); each
    other one is named on stderr, without a secret, and left out -- of the pass and of the
    heartbeat's coverage. Never fatal; a name that is no provider at all is a
    :class:`ValueError`."""
    _check_names(names)
    builders = {**_default_factories(deadline, clock), **(factories or {})}
    out: ProviderSet = {}
    for name in dict.fromkeys(names):
        title = provider_title(name)
        try:
            why = _key_missing(name)
        except KeyFileError as e:
            why = str(e)
        if why is not None:
            _say(f"{title} is not watched: {why}")
            continue
        try:
            out.update(build_providers([name], salad_priority="batch", overrides=builders))
        except Exception as e:  # noqa: BLE001 — no client (no SDK, not available yet): left out
            _say(f"{title} is not watched: its client cannot be built ({_err(e)})")
    return out


def coverage_for(bucket: str, providers: Mapping[str, Provider]) -> dict[str, Any]:
    """What this watcher is configured to cover: its id, the bucket, the providers it holds keys
    for and -- when it watches Salad -- the Salad org and project (the Salad gate checks them).
    :func:`watch_once` narrows ``providers`` in the heartbeat to those its pass listed whole,
    and keeps this list as ``configured``."""
    salad = "salad" in providers
    return {
        "watcher_id": watcher_id(),
        "bucket": bucket,
        "providers": list(providers),
        "salad_org": (os.environ.get("SALAD_ORG", "").strip() or None) if salad else None,
        "salad_project": (os.environ.get("SALAD_PROJECT", "").strip() or None) if salad else None,
    }


def _watch_r2(hard_deadline: float, clock: Callable[[], float]) -> R2Store | None:
    """The pass's R2 store (``None`` when R2 is not configured): one attempt, short timeouts,
    and every call -- reads and the closing writes -- bounded as a whole and ended by
    ``hard_deadline`` on ``clock`` (:class:`~lab.backends.fleet.BoundedClient`)."""
    from botocore.config import Config  # type: ignore[import-untyped]

    from lab import storage
    from lab.backends.fleet import BoundedClient

    if not storage.r2_enabled():
        return None
    store = storage.R2Store.from_env(config=Config(
        connect_timeout=R2_CONNECT_TIMEOUT_S, read_timeout=R2_READ_TIMEOUT_S,
        retries={"total_max_attempts": 1, "mode": "standard"}))
    if store is None:
        return None
    return cast("R2Store", BoundedClient(store, R2_CALL_BOUND_S, deadline=hard_deadline,
                                         clock=clock, what="R2"))


def run_once(names: Sequence[str], *, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """``lab fleet watch --once``: one bounded pass over the providers of ``names`` this host
    holds keys for. A name that is no provider is a :class:`ValueError`; no R2 is
    :class:`WatchRefused`."""
    names = list(names)
    if not names:
        raise ValueError("no provider to watch: name at least one of " + ", ".join(PROVIDER_NAMES))
    _check_names(names)  # before anything is built: a typo is a usage error even with no R2
    start = clock()
    deadline = start + WATCH_DEADLINE_S
    r2 = _watch_r2(start + WATCH_HARD_DEADLINE_S, clock)
    if r2 is None:
        raise WatchRefused("R2 is not configured (LAB_R2_ENDPOINT and credentials): the fleet "
                           "watcher has no bucket to read runs from or write its heartbeat to")
    providers = build_watch_providers(names, deadline=deadline, clock=clock)
    return watch_once(r2, providers, now=_utcnow, coverage=coverage_for(r2.bucket, providers),
                      deadline_s=max(0.0, deadline - clock()), clock=clock)
