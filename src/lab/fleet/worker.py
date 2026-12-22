"""The fleet worker: the one program that runs on each rented machine.

**Standard library only, Python >= 3.10.** It runs before any environment exists, on whatever
python3 the image has (3.12 on ``vastai/base-image``, 3.10 on the cuda devel image), as a lone
file fetched through a pre-signed URL. It knows nothing of ``lab`` and re-declares the wire shapes
it needs (``Assignment`` in, ``MachineStatus`` and ``ResultRecord`` out — ``lab.fleet.model``);
a test pins that what it writes validates as those models.

Everything per run comes from the :class:`Assignment` the laptop's loop writes (ruling R1): the
command, ``uv_project``, the cycles metric, the task timeout, the bundle URL, ``deadline_at`` and
the loop's own heartbeat. The command line carries only where to read and write and the deadline
it boots with.

**The machine bounds its own life (Review Focus 1).** A watchdog thread arms before anything else
— before the bundle download and before uv — and ends the rental:

* at ``deadline_at`` (the newest assignment's; the laptop may move it either way: extend a slice,
  or shorten it once the billed price turns out above the offer's), even while a task runs — the
  task's process group is killed first;
* when the loop looks dead: its ``loop_heartbeat_at`` is older than ``deadman_s`` by this box's
  clock, *or* this box has not seen that heartbeat advance for ``deadman_s`` (an assignment that
  cannot be read at all counts as not advancing). Either alone suffices, so neither a skewed clock
  nor an unreachable bucket keeps a box alive.

**Ending the rental** is per provider (``--provider``, default ``vast``):

* Vast (ruling R8, spike §1): ``DELETE /api/v0/instances/$CONTAINER_ID/`` with
  ``Authorization: Bearer $CONTAINER_API_KEY``; 200 ``success: true`` or 404 ``no_such_instance``
  is done. There is no ``poweroff`` fallback: it does nothing in a Vast container.
* RunPod (L1, 2026-12-20): ``DELETE /v2/pods/$RUNPOD_POD_ID`` with the pod-scoped
  ``$RUNPOD_API_KEY`` RunPod injects (it can read and delete only its own pod); 204 (deleted) or
  404 (already gone) is done, and it exits 0. Exiting is a layer of its own (spec 7.5): the pod
  runs with ``restarts: NEVER`` and ``terminateOnExit``, so RunPod removes a pod whose main
  process exits. So one failed round of DELETEs -- or no key or pod id to send one with -- is
  not looped on: the worker publishes ``ending`` with the error and exits
  :data:`END_FAILED_EXIT`, which its supervisor reads as "exit now, non-zero".
* Salad: nothing on the box can stop its billing. The worker publishes ``ending`` and exits
  :data:`NO_SELF_STOP_EXIT`, which its boot supervisor reads as "ended, do not restart"; the
  loop's teardown and the watcher destroy the container group.

A DELETE is retried with backoff (:data:`END_DELAYS`: one round). When a round fails, the status
says ``ending`` with the error, so the laptop destroys by id — and on Vast, where nothing else on
the box can end the rental, the worker keeps retrying rounds and heartbeating.
``LAB_FLEET_END_CMD`` (a shell command) replaces the DELETE for tests, and
``LAB_FLEET_RUNPOD_API`` RunPod's base URL. The keys, Vast's other injected tokens and the test
hooks are removed from this process's environment at start, so no child — uv, the installer, a
task — ever inherits them.

**Outputs.** A task runs as ``uv run --frozen --no-default-groups --project <uv_project> <command>
<overrides…>`` from the bundle root, in its own process group, with ``LAB_RUN_ID``,
``LAB_TASK_ID``, ``LAB_SEED``, ``LAB_ATTEMPT`` and ``LAB_RUN_DIR=<work>/tasks/<task>/<attempt>``;
its stdout/stderr go to ``$LAB_RUN_DIR/lab-task.log``. On exit the run dir is tarred and PUT, then
the ``ResultRecord`` (sha256 per file) is PUT — the JSON last, so its presence means the tar is
complete. A timeout is exit code 124 (GNU ``timeout``'s), a signal ``128 + n``.

**Delivery contract (the laptop's loop relies on it).** After a task exits, the worker stays in
phase ``uploading`` until the result is delivered. It packages ``$LAB_RUN_DIR``, PUTs the tar,
then PUTs the ``ResultRecord`` JSON. Each failed step is retried without limit, the wait
doubling from 1 s to 60 s, with the error in the status. Nothing but the machine ending
(deadline, dead-man, ``release``) or the newest assignment no longer naming this
``(task_id, attempt)`` stops the retries, and then nothing is recorded as done. The run is marked
done (never run again on this machine) only once the JSON PUT has succeeded. Each retry takes the
URLs from the newest assignment when it still names this run, so re-issuing the run with fresh
pre-signed URLs (same task and attempt, any ``seq``) rescues a delivery whose URLs expired. For
the laptop this means: read a result only from its JSON key, and keep a machine's lease while its
status heartbeats ``uploading``.

**Polling (ruling R38).** The assignment is read every ``--poll-s`` (10 s) while a task runs and
every ``--idle-poll-s`` (2 s) while the machine has no task -- idle, or its result just
delivered, when the next assignment is due any moment: the loop hands a delivered machine its
next task within seconds (its hand-off ticks, :mod:`lab.fleet.loop`). Going idle wakes the poll
at once, and a newer assignment wakes the main thread at once, so the worker's share of the gap
between a result and the next task is at most one idle poll.

**Live runs (spec 3.3-3.5).** An assignment carrying ``live_state_url`` and
``live_outbox_put_url`` is a live run's task, run through a :class:`LiveChannel`: before the task
starts, the run's live state is read into ``$LAB_RUN_DIR/live_in.json`` (``LAB_LIVE_IN``) -- the
task waits until it has been read once (R-P7); while it runs, the state is re-read every
``live_poll_s`` (default 2 s) and the file replaced atomically on a newer ``version``, and the
lines the task appends to ``$LAB_RUN_DIR/live_out.jsonl`` (``LAB_LIVE_OUT``) are checked every
``min(1 s, live_poll_s / 2)`` and PUT, as the attempt's whole outbox, to its pre-signed outbox
URL; a last outbox marked ``final`` goes up before the result. Times are on R2's clock (its
``Date`` header, :func:`http_call_dated`). Without those fields nothing of this exists: no
thread, file, request or variable (spec 3.8).

Status (``MachineStatus``) is PUT on every phase change and every ``heartbeat_s`` (15 s), with the
latest value of the cycles metric from ``metrics.jsonl`` and the rate between its first and latest
points, and the GPU the box runs on as ``nvidia-smi`` names it (read once, after the watchdog is
armed; ``None`` when it cannot be read; ``LAB_FLEET_GPU_NAME_CMD`` replaces it for tests). It also
carries the box's boot timeline (``boot``): the worker's start and its container's
(:func:`container_start_epoch`) as Unix times, and the seconds from the worker's start to the end
of each boot stage (``gpu``, ``assignment``, ``bundle``, ``uv``, ``synced``), which the loop logs
once the box is ready.
``seq_seen`` is -1 until an assignment has been read. Pre-signed query strings never reach the
log or a status: :func:`redact` strips them from every message.
"""

from __future__ import annotations

import argparse
import email.utils
import hashlib
import json
import math
import os
import platform
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from typing import IO, Any, Callable

VAST_API = "https://console.vast.ai/api/v0"
RUNPOD_API = "https://api.runpod.io/v2"
PROVIDERS = ("vast", "runpod", "salad")
#: A Salad worker's exit once it has ended: nothing on the box can stop the billing, so it stops
#: working. Its boot supervisor reads this code as "ended, do not restart" (any other non-zero
#: exit is a crash it restarts), and exits non-zero itself.
NO_SELF_STOP_EXIT = 3
#: A RunPod worker's exit once a round of DELETEs of its own pod has failed (or it has no key or
#: pod id to send one with). Its supervisor exits non-zero on it at once -- never a restart --
#: so the pod's main process ends and RunPod removes the pod (``terminateOnExit``). Never 0: a
#: restart policy must not read a pod nothing could delete as a clean end.
END_FAILED_EXIT = 4
#: The GPU's name, as ``nvidia-smi`` reads it: the first line is the first GPU.
GPU_NAME_CMD = ("nvidia-smi", "--query-gpu=name", "--format=csv,noheader")
GPU_NAME_TIMEOUT_S = 30.0
#: The uv a box installs when it has none, by either way (review M-4: never "latest"). To move
#: it, change the version and take both digests from astral's ``uv-<triple>.tar.gz.sha256``
#: beside each tarball of that release, checking them against the tarballs.
UV_VERSION = "0.11.8"
#: astral's installer for that version (it downloads with curl or wget).
UV_INSTALLER = f"https://astral.sh/uv/{UV_VERSION}/install.sh"
#: astral's release tarballs (``uv-<triple>.tar.gz``): the fallback for a box with no curl/wget.
UV_RELEASE_BASE = f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}"
UV_RELEASE_TRIPLES = {
    "x86_64": "x86_64-unknown-linux-gnu", "amd64": "x86_64-unknown-linux-gnu",
    "aarch64": "aarch64-unknown-linux-gnu", "arm64": "aarch64-unknown-linux-gnu",
}
#: astral's published sha256 of each tarball of :data:`UV_VERSION` (its ``.sha256`` files,
#: checked against the tarballs on 2026-12-21). A tarball that hashes otherwise is not used.
UV_RELEASE_SHA256 = {
    "x86_64-unknown-linux-gnu":
        "56dd1b66701ecb62fe896abb919444e4b83c5e8645cca953e6ddd496ff8a0feb",
    "aarch64-unknown-linux-gnu":
        "eee8dd658d20e5ac85fec9c2326b6cbc9d83a1eef09ef07433e58698ac849591",
}
UV_MAX_BYTES = 200 * 1024 * 1024
#: Backoff between end-rental attempts (one more attempt than delays).
END_DELAYS: tuple[float, ...] = (2.0, 4.0, 8.0, 16.0, 30.0)
#: Between rounds of end-rental attempts once a round has failed.
END_RETRY_S = 60.0
#: Backoff between attempts of a pre-signed GET/PUT.
IO_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
#: Result delivery retries without limit (the watchdog bounds it), doubling up to this cap.
UPLOAD_FIRST_DELAY_S = 1.0
UPLOAD_MAX_DELAY_S = 60.0
#: Removed from this process's environment at start, so no child process ever inherits them:
#: the providers' keys and tokens, and the test hooks.
SCRUBBED_ENV = ("CONTAINER_API_KEY", "JUPYTER_TOKEN", "OPEN_BUTTON_TOKEN", "RUNPOD_API_KEY",
                "LAB_FLEET_END_CMD", "LAB_FLEET_RUNPOD_API", "LAB_FLEET_GPU_NAME_CMD",
                "LAB_FLEET_WORKER_LOCK")
TIMEOUT_EXIT = 124
HTTP_TIMEOUT_S = 30.0
STATUS_TIMEOUT_S = 10.0
KILL_GRACE_S = 3.0
TASK_LOG = "lab-task.log"
#: Live runs (spec 3.3-3.5), each equal to ``lab.fleet.live``'s (a test pins them): the most
#: bytes one ``LAB_LIVE_OUT`` line may hold (its newline not counted), the most messages one
#: attempt may send, the files ``LAB_LIVE_IN``/``LAB_LIVE_OUT`` name in the task's run dir, how
#: many R2 ``Date`` samples the clock offset is the median of, and the most versions one outbox's
#: ``seen`` records (the lab looks at no more).
LIVE_LINE_MAX_BYTES = 4096
LIVE_MAX_MESSAGES = 1000
LIVE_IN_NAME = "live_in.json"
LIVE_OUT_NAME = "live_out.jsonl"
CLOCK_SAMPLES = 15
LIVE_SEEN_MAX = 10_000
#: The live state's poll interval when an assignment names none (``--live-poll-s``'s default).
LIVE_POLL_DEFAULT_S = 2.0
#: ``LAB_LIVE_OUT`` is checked at least this often, and at least twice per poll interval.
LIVE_SCAN_MAX_S = 1.0
#: The most of ``LAB_LIVE_OUT`` one read takes (a periodic check reads one; the last, all).
LIVE_READ_BYTES = 1 << 22
#: A live GET or PUT gives up on a silent socket after this: a hung one delays its path.
LIVE_TIMEOUT_S = 10.0


def log(msg: str) -> None:
    """Best effort, and never raises: a full disk (ENOSPC) or a dead stdout must not take down
    the thread that is ending the rental."""
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(f"{stamp} lab-fleet-worker: {redact(msg, 1000)}", flush=True)
    except Exception:  # noqa: BLE001 — logging is never worth a stuck rental
        pass


def _quiet_log(msg: str) -> None:
    """``log`` for the paths that must survive anything (the watchdog, the ending sequence): even
    a ``log`` that raised would be swallowed here."""
    try:
        log(msg)
    except BaseException:  # noqa: BLE001
        pass


def _finite_deadline(value: float) -> float:
    """A deadline that compares: a non-finite one (``nan`` never compares true) is read as
    already passed — fail closed, since only the laptop's own arithmetic produces deadlines."""
    return value if math.isfinite(value) else 0.0


def exit_process(code: int = 0) -> None:
    """End the process at once, skipping interpreter cleanup (which can block or fail on a dead
    stdout). Indirect so tests can observe it."""
    os._exit(code)


_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")


def redact(text: str, limit: int = 300) -> str:
    """``text`` with every URL's query string (a pre-signed signature) cut, capped at ``limit``."""
    return _QUERY.sub(r"\1?<redacted>", text)[:limit]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_time(text: str) -> float:
    """An ISO-8601 timestamp as epoch seconds. Accepts what pydantic writes (``Z``, 0–6 fraction
    digits), which Python 3.10's ``fromisoformat`` does not; a naive time is read as UTC."""
    s = text.strip()
    if s[-1:] in ("Z", "z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.*T\d\d:\d\d:\d\d)\.(\d+)(.*)$", s)
    if m:
        s = f"{m.group(1)}.{(m.group(2) + '000000')[:6]}{m.group(3)}"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# -- HTTP ------------------------------------------------------------------------------------------


def http_call(
    method: str,
    url: str,
    *,
    data: bytes | IO[bytes] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = HTTP_TIMEOUT_S,
) -> tuple[int, bytes]:
    """``(status, body)`` for any HTTP response, 2xx or not. Raises ``OSError`` when no response
    came back at all (DNS, refused, timeout)."""
    status, body, _ = http_call_dated(method, url, data=data, headers=headers, timeout=timeout)
    return status, body


def http_call_dated(
    method: str,
    url: str,
    *,
    data: bytes | IO[bytes] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = HTTP_TIMEOUT_S,
) -> tuple[int, bytes, str | None]:
    """:func:`http_call` plus the response's ``Date`` header as sent (``None`` without one): R2's
    clock, which a live run's times are put on (spec 3.5)."""
    try:
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(), resp.headers.get("Date")
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:  # noqa: BLE001 — the status is what matters
            body = b""
        date = e.headers.get("Date") if e.headers is not None else None
        return int(e.code), body, date
    except (HTTPException, ValueError) as e:  # a garbled reply or URL: no response either
        raise OSError(f"{type(e).__name__}: {e}") from e


def get_to_file(url: str, dest: Path, delays: tuple[float, ...] = IO_DELAYS) -> str | None:
    """GET ``url`` into ``dest`` with retries; ``None`` on success, else the last error."""
    err = "not attempted"
    for i in range(len(delays) + 1):
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp, \
                    dest.open("wb") as f:
                shutil.copyfileobj(resp, f, 1 << 20)
            return None
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}"
        except (OSError, HTTPException, ValueError) as e:
            err = f"{type(e).__name__}: {e}"
        if i < len(delays):
            time.sleep(delays[i])
    return redact(err)


def put_file(url: str, path: Path, content_type: str,
             delays: tuple[float, ...] = IO_DELAYS) -> str | None:
    """PUT a file (streamed, with an explicit length: a pre-signed PUT refuses chunked bodies)
    with retries; ``None`` on success, else the last error."""
    err = "not attempted"
    size = path.stat().st_size
    for i in range(len(delays) + 1):
        try:
            with path.open("rb") as f:
                status, _ = http_call("PUT", url, data=f, headers={
                    "Content-Type": content_type, "Content-Length": str(size)})
            if 200 <= status < 300:
                return None
            err = f"HTTP {status}"
        except OSError as e:
            err = f"{type(e).__name__}: {e}"
        if i < len(delays):
            time.sleep(delays[i])
    return redact(err)


# -- ending the rental -----------------------------------------------------------------------------


def end_rental(
    container_id: str | None,
    api_key: str | None,
    *,
    end_cmd: str | None = None,
    base_url: str | None = None,
    delays: tuple[float, ...] = END_DELAYS,
    provider: str = "vast",
) -> tuple[bool, str | None]:
    """End this machine's own rental: ``(True, None)`` once it is gone, else ``(False, error)``.

    Without ``end_cmd``, on Vast: ``DELETE {base_url}/instances/<id>/`` (default
    :data:`VAST_API`) with the per-instance key (it can touch only its own instance, spike §1),
    body ``{}``; HTTP 200 ``success: true`` and 404 ``no_such_instance`` are done. On RunPod,
    ``container_id``/``api_key`` are ``RUNPOD_POD_ID`` and the pod-scoped ``RUNPOD_API_KEY``:
    ``DELETE {base_url}/pods/<id>`` (default :data:`RUNPOD_API`); 204 and 404 are done. Anything
    else is retried after each of ``delays``. Salad has no such call: never done. The error text
    never carries the key."""
    if provider not in ("vast", "runpod"):
        return False, f"cannot end rental: {provider} has no call that ends it from the box"
    runpod = provider == "runpod"
    if end_cmd is None and not (container_id and api_key):
        names = "RUNPOD_POD_ID/RUNPOD_API_KEY" if runpod else "CONTAINER_ID/CONTAINER_API_KEY"
        return False, f"cannot end rental: {names} not in the environment"
    base = base_url or (RUNPOD_API if runpod else VAST_API)
    delete_once = _delete_pod_once if runpod else _delete_once
    err = "not attempted"
    for i in range(len(delays) + 1):
        if end_cmd is not None:
            try:
                rc = subprocess.run(end_cmd, shell=True, timeout=60,
                                    stdin=subprocess.DEVNULL).returncode
                if rc == 0:
                    return True, None
                err = f"end command exited {rc}"
            except (OSError, subprocess.SubprocessError) as e:
                err = f"end command failed: {type(e).__name__}"
        else:
            err = delete_once(str(container_id), str(api_key), base)
            if not err:
                return True, None
        log(f"end rental attempt {i + 1} failed: {err}")
        if i < len(delays):
            time.sleep(delays[i])
    return False, err


def _delete_once(container_id: str, api_key: str, base_url: str) -> str:
    """One DELETE; ``""`` when the instance is gone, else what went wrong."""
    url = f"{base_url.rstrip('/')}/instances/{container_id}/"
    try:
        status, body = http_call("DELETE", url, data=b"{}", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    except OSError as e:
        return f"DELETE failed: {type(e).__name__}"
    try:
        obj = json.loads(body.decode("utf-8", "replace") or "null")
    except ValueError:
        obj = None
    obj = obj if isinstance(obj, dict) else {}
    if status == 200 and obj.get("success") is True:
        return ""
    if status == 404 and obj.get("error") == "no_such_instance":
        return ""
    detail = obj.get("error") or obj.get("msg") or ""
    return f"DELETE HTTP {status} {str(detail)[:80]}".strip().replace(api_key, "<key>")


def _delete_pod_once(pod_id: str, api_key: str, base_url: str) -> str:
    """One DELETE of this RunPod pod; ``""`` when it is gone (204 deleted, 404 already gone),
    else what went wrong."""
    url = f"{base_url.rstrip('/')}/pods/{pod_id}"
    try:
        status, body = http_call("DELETE", url, headers={"Authorization": f"Bearer {api_key}"})
    except OSError as e:
        return f"DELETE failed: {type(e).__name__}"
    if status in (204, 404):
        return ""
    try:
        obj = json.loads(body.decode("utf-8", "replace") or "null")
    except ValueError:
        obj = None
    detail = (obj.get("error") or obj.get("detail") or "") if isinstance(obj, dict) else ""
    return f"DELETE HTTP {status} {str(detail)[:80]}".strip().replace(api_key, "<key>")


def read_gpu_name(cmd: str | None = None) -> str | None:
    """The GPU this box runs on as ``nvidia-smi`` names it (its first line: the first GPU), or
    ``None`` when it cannot be read. Never raises. ``cmd``: a shell command run instead (the
    test hook ``LAB_FLEET_GPU_NAME_CMD``)."""
    try:
        if cmd is not None:
            out = subprocess.run(cmd, shell=True, capture_output=True, stdin=subprocess.DEVNULL,
                                 timeout=GPU_NAME_TIMEOUT_S)
        else:
            out = subprocess.run(list(GPU_NAME_CMD), capture_output=True,
                                 stdin=subprocess.DEVNULL, timeout=GPU_NAME_TIMEOUT_S)
        if out.returncode != 0:
            return None
        lines = out.stdout.decode("utf-8", "replace").splitlines()
    except Exception:  # noqa: BLE001 — a GPU that cannot be named is unnamed, never a crash
        return None
    name = lines[0].strip() if lines else ""
    return redact(name, 100) or None


def container_start_epoch(proc: Path = Path("/proc"), now: float | None = None) -> float | None:
    """When this container's first process (PID 1) started, as a Unix time: ``now`` less the
    host's uptime plus PID 1's start (field 22 of ``/proc/1/stat``: clock ticks since the host
    booted; ``/proc/uptime`` is the host's in a container). ``None`` when it cannot be read or
    is implausible: in the future (an ``/proc/uptime`` namespaced to the container makes the two
    disagree) or over a week ago (a host's own PID 1, not a container's)."""
    try:
        uptime = float((proc / "uptime").read_text().split()[0])
        stat = (proc / "1" / "stat").read_text()
        start_ticks = int(stat.rsplit(")", 1)[1].split()[19])
        hz = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None
    t = time.time() if now is None else now
    at = t - uptime + start_ticks / hz
    return at if t - 7 * 86400.0 <= at <= t + 1.0 else None


# -- uv ----------------------------------------------------------------------------------------------


def find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    home = Path(os.path.expanduser("~"))
    for cand in (home / ".local" / "bin" / "uv", home / ".cargo" / "bin" / "uv"):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def uv_from_release(work: Path) -> str | None:
    """Stdlib-only install of ``uv`` :data:`UV_VERSION` from astral's release tarball, for a box
    with neither curl nor wget (the installer needs one). The tarball must hash to
    :data:`UV_RELEASE_SHA256`; then only a regular-file member named exactly ``uv`` is extracted,
    to ``work/uv-bin/uv``. ``None`` (with a log line) when that is not possible."""
    machine = platform.machine()
    triple = UV_RELEASE_TRIPLES.get(machine.lower())
    if triple is None:
        log(f"uv release fallback skipped: unsupported architecture {machine!r}")
        return None
    work.mkdir(parents=True, exist_ok=True)
    archive = work / "uv.tar.gz"
    err = get_to_file(f"{UV_RELEASE_BASE}/uv-{triple}.tar.gz", archive, delays=(2.0, 4.0))
    if err is not None:
        log(f"uv release download failed: {err}")
        return None
    try:  # (hashlib.file_digest is 3.11+; this runs on 3.10)
        h = hashlib.sha256()
        with archive.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
    except OSError as e:
        log(f"uv release unreadable: {type(e).__name__}")
        return None
    if digest != UV_RELEASE_SHA256.get(triple):
        log(f"uv release rejected: its sha256 {digest[:16]}... is not astral's published one "
            f"for uv {UV_VERSION} ({triple})")
        archive.unlink(missing_ok=True)
        return None
    dest = work / "uv-bin" / "uv"
    try:
        with tarfile.open(archive, "r:gz") as tf:
            for m in tf:
                parts = m.name.split("/")
                if (not m.isreg() or parts[-1] != "uv" or m.name.startswith("/")
                        or ".." in parts):
                    continue
                if m.size > UV_MAX_BYTES:
                    log("uv release member too large")
                    return None
                src = tf.extractfile(m)
                if src is None:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out)
                dest.chmod(0o755)
                break
            else:
                log("uv release archive has no regular-file member named uv")
                return None
    except (OSError, tarfile.TarError, EOFError) as e:
        log(f"uv release extract failed: {type(e).__name__}")
        return None
    if dest.is_file() and not dest.is_symlink() and os.access(dest, os.X_OK):
        return str(dest)
    log("uv release binary is not an executable file")
    return None


def ensure_uv(work: Path) -> str | None:
    """The path of a ``uv`` binary, installing it with the official installer when missing
    (``curl … | sh``, else python's urllib fetches the installer), else from the release tarball
    (:func:`uv_from_release`). The installer downloads uv with curl or wget, so on a box with
    neither it is not tried at all: fetching and running it there only cost time (9.5-10.3 s
    against 2.4-2.7 s for the tarball alone, measured in docker). Its directory is put on
    ``PATH`` so tasks find it too. ``None`` when it could not be installed."""
    uv = find_uv()
    if uv is None and not (shutil.which("curl") or shutil.which("wget")):
        uv = uv_from_release(work)
    elif uv is None:
        work.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "UV_NO_MODIFY_PATH": "1", "INSTALLER_NO_MODIFY_PATH": "1"}
        with (work / "uv-install.log").open("ab") as out:

            def sh(*args: str) -> None:
                try:
                    subprocess.run(["sh", *args], env=env, stdout=out, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, timeout=600)
                except (OSError, subprocess.SubprocessError) as e:
                    log(f"uv installer failed: {type(e).__name__}")

            # The pipe's status is sh's, which is 0 on an empty script: judge by the binary.
            if shutil.which("curl"):
                sh("-c", f"curl -LsSf {UV_INSTALLER} | sh")
            uv = find_uv()
            if uv is None:
                script = work / "uv-install.sh"
                if get_to_file(UV_INSTALLER, script, delays=(2.0, 4.0)) is None:
                    sh(str(script))
                uv = find_uv()
            if uv is None:
                uv = uv_from_release(work)
    if uv is not None:
        bindir = str(Path(uv).parent)
        path = os.environ.get("PATH", "")
        if bindir not in path.split(os.pathsep):
            os.environ["PATH"] = bindir + (os.pathsep + path if path else "")
    return uv


# -- the assignment (re-declared from lab.fleet.model.Assignment) ------------------------------------


class Assign:
    """A parsed assignment. Raises ``ValueError``/``KeyError``/``TypeError`` on a bad shape."""

    def __init__(self, d: dict[str, Any]) -> None:
        self.seq = _int(d["seq"])
        self.action = str(d["action"])
        if self.action not in ("run", "idle", "release"):
            raise ValueError(f"unknown action {self.action!r}")
        self.bundle_url = _str(d["bundle_url"])
        self.command = _str(d["command"])
        self.uv_project = _str(d.get("uv_project") or ".")
        metric = d.get("cycles_metric")
        self.cycles_metric = _str(metric) if metric is not None else None
        tmo = d.get("task_timeout_s")
        self.task_timeout_s = float(tmo) if tmo is not None else None
        self.loop_heartbeat_at = parse_time(_str(d["loop_heartbeat_at"]))
        self.deadline_at = parse_time(_str(d["deadline_at"]))
        # A live run's (spec 3.3-3.4): the state's pre-signed GET, this attempt's outbox PUT and
        # how often to read the state; absent from a static run's assignment.
        state_url, outbox_url = d.get("live_state_url"), d.get("live_outbox_put_url")
        self.live_state_url = _str(state_url) if state_url is not None else None
        self.live_outbox_put_url = _str(outbox_url) if outbox_url is not None else None
        self.live_poll_s = _live_poll_s(d.get("live_poll_s"))
        self.task_id: str | None = None
        self.seed = 0
        self.overrides: list[str] = []
        self.attempt: int | None = None
        self.tar_url: str | None = None
        self.json_url: str | None = None
        if self.action == "run":
            task = d["task"]
            if not isinstance(task, dict):
                raise TypeError("a run assignment needs a task")
            self.task_id = _str(task["task_id"])
            self.seed = _int(task["seed"])
            overrides = task.get("overrides") or []
            if not isinstance(overrides, list):
                raise TypeError("overrides must be a list")
            self.overrides = [_str(o) for o in overrides]
            self.attempt = _int(d["attempt"])
            self.tar_url = _str(d["result_tar_put_url"])
            self.json_url = _str(d["result_json_put_url"])
            if (self.live_state_url is None) != (self.live_outbox_put_url is None):
                raise ValueError("a live run needs both live_state_url and live_outbox_put_url")

    @property
    def run_key(self) -> str | None:
        return f"{self.task_id}/{self.attempt}" if self.action == "run" else None

    @property
    def live(self) -> bool:
        """A live run's task: a run carrying both live URLs. Anything else runs as before."""
        return (self.action == "run" and self.live_state_url is not None
                and self.live_outbox_put_url is not None)


def _live_poll_s(v: object) -> float:
    """``live_poll_s``: :data:`LIVE_POLL_DEFAULT_S` when absent, else a finite number of seconds
    above 0 (0 or less would spin on R2; the lab sends 1 to 60)."""
    if v is None:
        return LIVE_POLL_DEFAULT_S
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise TypeError(f"live_poll_s: expected a number, got {type(v).__name__}")
    f = float(v)
    if not (math.isfinite(f) and f > 0):
        raise ValueError(f"live_poll_s must be a finite number of seconds > 0, not {v!r}")
    return f


def _str(v: object) -> str:
    if not isinstance(v, str):
        raise TypeError(f"expected a string, got {type(v).__name__}")
    return v


def _int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise TypeError(f"expected an integer, got {type(v).__name__}")
    return v


def _safe_name(s: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", s)
    return "_" if cleaned in ("", ".", "..") else cleaned


# -- metrics -----------------------------------------------------------------------------------------


class MetricTail:
    """Incremental reader of one series in ``metrics.jsonl``: the latest value, and the rate
    between the first and latest points (by their ``wall_time``, else when this saw them).

    A point with no ``wall_time`` is dated by the read that saw it, and a read sees what was
    written since the last one -- up to a heartbeat's worth of lines at once. Of those, only the
    latest is the value *at* that read, so the first point is the latest line of the first read,
    not its earliest: the earliest, dated at the read, counts every line read with it as work
    done in no time. That read up to 1.6x high on a task's first statuses (Task 9, live: an
    entrypoint logging every 5 s, read every 15 s), and an optimise run ranks offers by it."""

    def __init__(self, path: Path, name: str | None) -> None:
        self.path, self.name = path, name
        self.offset = 0
        self.partial = b""
        self.first: tuple[float, float] | None = None
        self.last: tuple[float, float] | None = None
        self.lock = threading.Lock()

    def poll(self) -> tuple[float | None, float | None]:
        with self.lock:
            if self.name is not None:
                self._read()
            if self.last is None:
                return None, None
            rate = None
            if self.first is not None and self.last[0] > self.first[0]:
                rate = (self.last[1] - self.first[1]) / (self.last[0] - self.first[0])
                rate = rate if rate >= 0 else None
            return self.last[1], rate

    def _read(self) -> None:
        try:
            with self.path.open("rb") as f:
                f.seek(self.offset)
                chunk = f.read(1 << 22)
        except OSError:
            return
        self.offset += len(chunk)
        lines = (self.partial + chunk).split(b"\n")
        self.partial = lines.pop()  # a half-written last line waits for its newline
        seen = time.time()  # when this read saw what it read: the date of an undated point
        for line in lines:
            try:
                obj = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(obj, dict) or obj.get("name") != self.name:
                continue
            v, wt = obj.get("value"), obj.get("wall_time")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                continue
            if isinstance(wt, (int, float)) and not isinstance(wt, bool):
                t = float(wt)
                if self.first is None:
                    self.first = (t, float(v))
            else:
                t = seen
            self.last = (t, float(v))
        if self.first is None and self.last is not None:
            self.first = self.last  # undated: the value at this read is its latest line


def last_line(path: Path, limit: int = 200) -> str | None:
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 4096))
            tail = f.read()
    except OSError:
        return None
    for raw in reversed(tail.splitlines()):
        text = raw.decode("utf-8", "replace").strip()
        if text:
            return redact(text, limit)
    return None


# -- results -----------------------------------------------------------------------------------------


def digest_files(root: Path) -> dict[str, dict[str, Any]]:
    """``{relative posix path: {"bytes", "sha256"}}`` for every regular file under ``root``."""
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(root.rglob("*"), key=lambda q: q.relative_to(root).as_posix()):
        if p.is_symlink() or not p.is_file():
            continue
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        out[p.relative_to(root).as_posix()] = {"bytes": p.stat().st_size, "sha256": h.hexdigest()}
    return out


def tar_dir(root: Path, out: Path) -> None:
    with tarfile.open(out, "w:gz") as t:
        for p in sorted(root.rglob("*"), key=lambda q: q.relative_to(root).as_posix()):
            t.add(str(p), arcname=p.relative_to(root).as_posix(), recursive=False)


def self_check(run_dir: Path) -> str:
    """``passed``/``failed`` from ``verification.json`` ``{"passed": bool}``; ``none`` when the
    task wrote none. A file that does not say ``passed: true`` is ``failed`` (fail closed)."""
    path = run_dir / "verification.json"
    if not path.exists():
        return "none"
    try:
        obj = json.loads(path.read_text())
    except (OSError, ValueError):
        return "failed"
    return "passed" if isinstance(obj, dict) and obj.get("passed") is True else "failed"


def extract(tar_path: Path, dest: Path) -> None:
    with tarfile.open(tar_path) as t:
        if hasattr(tarfile, "data_filter"):
            t.extractall(dest, filter="data")
            return
        for m in t.getmembers():  # pre-3.10.12: refuse what the data filter would
            parts = Path(m.name).parts
            if m.name.startswith("/") or ".." in parts or not (m.isfile() or m.isdir()):
                raise ValueError(f"unsafe bundle member {m.name!r}")
        t.extractall(dest)


def kill_group(proc: subprocess.Popen[bytes], grace: float = KILL_GRACE_S) -> None:
    """SIGTERM the task's process group, SIGKILL whatever is left after ``grace``."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(grace)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        pass


def exit_code(rc: int) -> int:
    return 128 - rc if rc < 0 else rc


# -- live runs ---------------------------------------------------------------------------------------


def _iso_ms(epoch: float) -> str:
    """``epoch`` as the lab's times are written: UTC, milliseconds, ``+00:00``."""
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="milliseconds")


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def live_payload(raw: bytes) -> str | None:
    """One ``LAB_LIVE_OUT`` line (its newline cut) as its payload's compact JSON, or ``None`` when
    it is dropped: over :data:`LIVE_LINE_MAX_BYTES`, not UTF-8, not a JSON object, NaN or an
    infinity in it, or a compact form over the limit (the loop's own test of a payload,
    ``lab.fleet.live``) or not sendable as UTF-8 (a lone surrogate escape)."""
    if len(raw) > LIVE_LINE_MAX_BYTES:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
        if not isinstance(obj, dict):
            return None
        text = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        size = len(text.encode("utf-8"))
    except (ValueError, RecursionError):  # Unicode errors and JSONDecodeError are ValueErrors
        return None
    return text if size <= LIVE_LINE_MAX_BYTES else None


def _state_version(body: bytes) -> int | None:
    """The ``version`` of a live state document (``{"version", "public", "published_at"}``), or
    ``None`` when ``body`` is not one."""
    try:
        doc = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    v = doc.get("version") if isinstance(doc, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


class LiveChannel:
    """One live attempt's two paths (spec 3.3-3.5) between its run dir and R2.

    **Down.** :meth:`prime` reads the run's live state (``fleet/<run>/live/state.json``, through
    the assignment's pre-signed GET) into ``LAB_LIVE_IN`` before the task starts, so the task's
    first line already sees the current version -- v_0, or a later one after swaps (R-P7).
    While the task runs, a thread re-reads it every ``live_poll_s`` and, when its ``version`` is
    newer than the one the file holds, replaces the file with the same JSON (a temporary file,
    then a rename: the task never reads half of one) and records the version in the outbox's
    ``seen`` with when it was written. **Only a version first written by that running poll is a
    sighting; the one :meth:`prime` reads never is.** The loop (``LiveRun.note_seen``) takes each
    machine's first sighting of a version as publish-to-worker latency, and a primed version may
    have been published before this machine booted or while it sat idle: reporting it would turn
    boot and idle time into down latency.

    **Up.** Another thread checks ``LAB_LIVE_OUT`` every ``min(1 s, live_poll_s / 2)`` and, when
    the outbox changed (lines completed, or a new sighting), PUTs all of it through the
    attempt's pre-signed PUT, overwriting the last. Every complete line takes the next number
    (``seq``, from 1), blank or invalid ones included, so the numbers are the archive's
    (``lab.fleet.live.parse_live_lines``); a line over :data:`LIVE_LINE_MAX_BYTES` (newline not
    counted), not a JSON object, or past :data:`LIVE_MAX_MESSAGES` is dropped and counted, and
    the task is never killed for it. A last partial line waits for its newline. :meth:`stop`
    reads the last lines and PUTs the outbox once more, marked ``final``, before the result.

    The outbox: ``{"task_id", "attempt", "machine", "clock_offset_s", "seen": [{"version",
    "at"}], "dropped", "final", "messages": [{"seq", "read_at", "payload"}]}`` (UTF-8).
    ``read_at`` and ``at`` are on R2's clock: each live response's ``Date`` minus the midpoint of
    the request's local send and receive is one sample of the offset, and the median of the last
    :data:`CLOCK_SAMPLES` is applied (``clock_offset_s``).

    Messages are untrusted (spec 3.9): no payload reaches a log, nor does a URL. Each request
    takes its URL from the newest assignment while that still names this run, so a re-issued
    assignment's fresh links replace expiring ones."""

    def __init__(self, worker: Worker, a: Assign, run_dir: Path) -> None:
        if not a.live or a.run_key is None:
            raise ValueError("a live channel needs a live run's assignment")
        self.worker, self.a, self.run_dir = worker, a, run_dir
        self.in_path = (run_dir / LIVE_IN_NAME).absolute()
        self.out_path = (run_dir / LIVE_OUT_NAME).absolute()
        self.poll_s = a.live_poll_s
        self.scan_s = min(LIVE_SCAN_MAX_S, a.live_poll_s / 2)
        self.lock = threading.Lock()  # what both threads touch: seen, dirty, offsets
        self.stopping = threading.Event()
        self.threads: list[threading.Thread] = []
        self.version: int | None = None  # the version LAB_LIVE_IN holds
        self.offsets: deque[float] = deque(maxlen=CLOCK_SAMPLES)
        self.seen: list[dict[str, Any]] = []
        self.messages: list[str] = []  # each message's JSON, in seq order
        self.dropped = 0
        self.lines = 0  # complete lines of LAB_LIVE_OUT numbered so far
        self.offset = 0  # bytes of LAB_LIVE_OUT read so far
        self.partial = b""  # the line being written; at most LIVE_LINE_MAX_BYTES + 1 bytes kept
        self.dirty = False  # the outbox changed since its last PUT began
        self.errors: dict[str, str] = {}  # the last error logged per path

    # ---- the channel's life ------------------------------------------------------------------

    def prime(self) -> bool:
        """Write the live state to ``LAB_LIVE_IN`` before the task starts (R-P7): retried after
        each of :data:`IO_DELAYS`, then every ``live_poll_s``, while the newest assignment still
        names this run and the machine is not ending. ``True`` once written; ``False`` when it
        gave up for one of those reasons. What it reads is never a sighting (class docstring)."""
        delays = list(IO_DELAYS)
        primed = False
        while self._mine():
            err = self._read_state(sighting=False)
            self._note("state", None if err is None else f"live state not read yet: {err}")
            if err is None:
                primed = True
                break
            self._status_error(f"live state not read yet: {err}")
            if not self.worker._wait_while_mine(self.a, delays.pop(0) if delays else self.poll_s):
                break
        self._status_error(None)
        return primed

    def start(self) -> None:
        """Run both paths, each in its own thread (a slow PUT never holds up a state read), until
        :meth:`stop`."""
        self.threads = [
            _thread(lambda: self._every(self.scan_s, self._up, "outbox"), "live-out"),
            _thread(lambda: self._every(self.poll_s, self._down, "state"), "live-in"),
        ]

    def stop(self, final: bool = True) -> None:
        """End both threads -- joined, so none of their PUTs can land after the final one --
        then, with ``final``, read the last lines and PUT the outbox marked ``final``, retried
        after each of :data:`IO_DELAYS` while the run is still this machine's. A failure is
        logged, never raised: the result archive carries ``LAB_LIVE_OUT`` and the loop reads it
        from there with the same numbers."""
        self.stopping.set()
        for t in self.threads:
            t.join()
        if not final:
            return
        try:
            self._scan(to_end=True)
        except Exception as e:  # noqa: BLE001 — the result still goes up
            log(f"live outbox for {self.a.run_key}: reading the last lines failed: "
                f"{type(e).__name__}")
        err: str | None = None
        for i in range(len(IO_DELAYS) + 1):
            err = self._put(final=True)
            if err is None or i == len(IO_DELAYS):
                break
            if not self.worker._wait_while_mine(self.a, IO_DELAYS[i]):
                break
        if err is not None:
            log(f"final outbox for {self.a.run_key} not uploaded: {err}; the result archive "
                "carries its lines")

    def _every(self, period: float, step: Callable[[], None], what: str) -> None:
        """``step`` every ``period`` s, the first one period from now, until :meth:`stop`; a step
        that overran its period is followed at once. Nothing it raises ends the thread."""
        due = time.monotonic() + period
        while not self.stopping.wait(max(0.0, due - time.monotonic())):
            try:
                step()
            except Exception as e:  # noqa: BLE001 — a live path must outlive any one step
                log(f"live {what} for {self.a.run_key} failed: {type(e).__name__}: {e}")
            due = max(due + period, time.monotonic())

    def _mine(self) -> bool:
        """The machine is not ending and the newest assignment still names this run."""
        cur = self.worker.current()
        return not self.worker.ending and (cur is None or cur.run_key == self.a.run_key)

    def _src(self) -> Assign:
        """The newest assignment while it still names this run (its links are the freshest),
        else the one this channel was made for."""
        cur = self.worker.current()
        return cur if cur is not None and cur.run_key == self.a.run_key and cur.live else self.a

    def _note(self, path: str, err: str | None) -> None:
        """Log a path's error when it changes, and its recovery: a path failing every poll
        would otherwise fill the log."""
        last = self.errors.get(path)
        if err == last:
            return
        if err is None:
            self.errors.pop(path, None)
            log(f"live {path} for {self.a.run_key}: working again")
        else:
            self.errors[path] = err
            log(f"live {path} for {self.a.run_key}: {err}")

    def _status_error(self, err: str | None) -> None:
        with self.worker.lock:
            if not self.worker.ending:  # never over the reason the machine is ending
                self.worker.error = None if err is None else redact(err)

    # ---- R2's clock --------------------------------------------------------------------------

    def _observe(self, date: str | None, sent: float, received: float) -> None:
        """One sample of the offset to R2's clock: its ``Date`` minus the midpoint of the
        request's local send and receive. An absent or unreadable ``Date`` is none."""
        if not date:
            return
        try:
            server = email.utils.parsedate_to_datetime(date)
            if server.tzinfo is None:
                server = server.replace(tzinfo=timezone.utc)
            offset = server.timestamp() - (sent + received) / 2
        except Exception:  # noqa: BLE001 — TypeError on 3.10, ValueError later: no sample
            return
        if math.isfinite(offset):
            with self.lock:
                self.offsets.append(offset)

    @property
    def offset_s(self) -> float | None:
        """R2's clock minus this one: the median of the last samples, ``None`` before any."""
        with self.lock:
            return statistics.median(self.offsets) if self.offsets else None

    def _r2_iso(self, local: float) -> str:
        """A local epoch time on R2's clock (unchanged while there is no sample, or when the
        offset would put it out of range)."""
        try:
            return _iso_ms(local + (self.offset_s or 0.0))
        except (OverflowError, ValueError, OSError):
            return _iso_ms(local)

    # ---- down: the live state ----------------------------------------------------------------

    def _down(self) -> None:
        self._note("state", self._read_state(sighting=True))

    def _read_state(self, *, sighting: bool) -> str | None:
        """One GET of the live state; ``LAB_LIVE_IN`` is replaced when its version is newer than
        the one held. ``None`` when the file holds the current version, else what went wrong."""
        url = self._src().live_state_url
        assert url is not None
        sent = time.time()
        try:
            status, body, date = http_call_dated("GET", url, timeout=LIVE_TIMEOUT_S)
        except OSError as e:
            return f"{type(e).__name__}: {e}"
        self._observe(date, sent, time.time())
        if status != 200:
            return f"HTTP {status}"
        version = _state_version(body)
        if version is None:
            return "not a live state document"
        if self.version is not None and version <= self.version:
            return None
        tmp = self.in_path.with_name(LIVE_IN_NAME + ".tmp")
        try:
            tmp.write_bytes(body)
            os.replace(tmp, self.in_path)
        except OSError as e:
            return f"writing {LIVE_IN_NAME}: {type(e).__name__}"
        self.version = version
        if sighting:
            at = self._r2_iso(time.time())
            with self.lock:
                if len(self.seen) < LIVE_SEEN_MAX:
                    self.seen.append({"version": version, "at": at})
                    self.dirty = True
        return None

    # ---- up: the outbox ----------------------------------------------------------------------

    def _up(self) -> None:
        self._scan()
        with self.lock:
            due = self.dirty
        if due:
            self._note("outbox", self._put(final=False))

    def _scan(self, *, to_end: bool = False) -> None:
        """Take what ``LAB_LIVE_OUT`` gained since the last read: :data:`LIVE_READ_BYTES` of it,
        or (``to_end``) all of it. A file not written yet holds nothing."""
        while True:
            try:
                with self.out_path.open("rb") as f:
                    f.seek(self.offset)
                    chunk = f.read(LIVE_READ_BYTES)
            except OSError:
                return
            if not chunk:
                return
            read_at = self._r2_iso(time.time())
            with self.lock:
                self.offset += len(chunk)
                if self._take(chunk, read_at):
                    self.dirty = True
            if not to_end or len(chunk) < LIVE_READ_BYTES:
                return

    def _take(self, chunk: bytes, read_at: str) -> bool:
        """Number and judge the lines ``chunk`` completes (the kept partial line first); ``True``
        when it completed any. The caller holds ``self.lock``."""
        pos, completed = 0, False
        while self.lines < LIVE_MAX_MESSAGES:
            nl = chunk.find(b"\n", pos)
            if nl < 0:
                break
            size = len(self.partial) + nl - pos
            raw = self.partial + chunk[pos:nl] if size <= LIVE_LINE_MAX_BYTES else None
            self.partial, pos = b"", nl + 1
            self.lines += 1
            completed = True
            payload = live_payload(raw) if raw is not None else None
            if payload is None:
                self.dropped += 1
            else:
                self.messages.append(
                    f'{{"seq":{self.lines},"read_at":"{read_at}","payload":{payload}}}')
        if self.lines >= LIVE_MAX_MESSAGES:  # past the limit: counted, never parsed
            past = chunk.count(b"\n", pos)
            if past:
                self.lines += past
                self.dropped += past
                self.partial, pos = b"", chunk.rfind(b"\n") + 1
                completed = True
        rest = chunk[pos:pos + LIVE_LINE_MAX_BYTES + 1]  # enough to know a line is over
        self.partial = (self.partial + rest)[:LIVE_LINE_MAX_BYTES + 1]
        return completed

    def _body(self, final: bool) -> bytes:
        """The whole outbox as it stands (the wire format in the class docstring)."""
        off = self.offset_s
        with self.lock:
            head = json.dumps({
                "task_id": self.a.task_id, "attempt": self.a.attempt,
                "machine": self.worker.key,
                "clock_offset_s": None if off is None else round(off, 3),
                "seen": self.seen, "dropped": self.dropped, "final": final,
            }, separators=(",", ":"))
            messages = ",".join(self.messages)
        return f'{head[:-1]},"messages":[{messages}]}}'.encode()

    def _put(self, final: bool) -> str | None:
        """PUT the outbox; ``None`` once it landed, else what went wrong (and it stays due)."""
        url = self._src().live_outbox_put_url
        assert url is not None
        with self.lock:
            self.dirty = False  # first: a change from here on is in this body or the next
        body = self._body(final)
        sent = time.time()
        try:
            status, _, date = http_call_dated(
                "PUT", url, data=body, headers={"Content-Type": "application/json"},
                timeout=LIVE_TIMEOUT_S)
        except OSError as e:
            err: str | None = f"{type(e).__name__}: {e}"
        else:
            self._observe(date, sent, time.time())
            err = None if 200 <= status < 300 else f"HTTP {status}"
        if err is not None:
            with self.lock:
                self.dirty = True
        return err


# -- the worker --------------------------------------------------------------------------------------


class Worker:
    def __init__(self, ns: argparse.Namespace) -> None:
        self.key: str = ns.machine_key
        self.assign_url: str = ns.assign_url
        self.status_url: str = ns.status_url
        self.run_id: str = ns.run_id if ns.run_id is not None else os.environ.get("LAB_RUN_ID", "")
        self.deadman_s = float(ns.deadman_s)
        self.poll_s = float(ns.poll_s)
        self.idle_poll_s = float(ns.idle_poll_s)
        self.heartbeat_s = float(ns.heartbeat_s)
        self.work = Path(ns.work_dir).expanduser()
        self.bundle = self.work / "bundle"
        self.provider: str = ns.provider
        # The credentials leave the environment here, before any child process exists: this
        # rental's id and the key that can end it (RunPod's pod-scoped one, or Vast's
        # per-instance one; Salad has none).
        runpod = self.provider == "runpod"
        self.rental_id = os.environ.get("RUNPOD_POD_ID" if runpod else "CONTAINER_ID") or None
        key_name = "RUNPOD_API_KEY" if runpod else "CONTAINER_API_KEY"
        self.rental_key = os.environ.get(key_name) or None
        self.api_base = (os.environ.get("LAB_FLEET_RUNPOD_API") or None) if runpod else None
        self.end_cmd = os.environ.get("LAB_FLEET_END_CMD") or None
        self.gpu_cmd = os.environ.get("LAB_FLEET_GPU_NAME_CMD") or None
        for name in SCRUBBED_ENV:
            os.environ.pop(name, None)

        self.lock = threading.Lock()
        self.publish_lock = threading.Lock()
        self.deadline = _finite_deadline(float(ns.deadline_epoch))
        self.hb_value: float | None = None
        self.hb_seen = time.monotonic()
        self.assign: Assign | None = None
        self.got_assign = threading.Event()
        # R38: set on going idle (the poll reads at once, then every idle_poll_s) and on every
        # assignment read (the idle main thread looks at it at once)
        self.wake_poll = threading.Event()
        self.new_assign = threading.Event()
        self.phase = "booting"
        self.task_id: str | None = None
        self.attempt: int | None = None
        self.cycles: float | None = None
        self.rate: float | None = None
        self.last_log: str | None = None
        self.error: str | None = None
        self.gpu_name: str | None = None
        # the boot timeline (``MachineStatus.boot``): Unix times, then seconds from the start
        self.boot: dict[str, float] = {"worker_start": round(time.time(), 3)}
        started = container_start_epoch()
        if started is not None:
            self.boot["container_start"] = round(started, 3)
        self.proc: subprocess.Popen[bytes] | None = None
        self.tail: MetricTail | None = None
        self.task_log: Path | None = None
        self.ending = False
        self.uv = "uv"
        self.done = self._load_done()

    # ---- threads -----------------------------------------------------------------------------

    def run(self) -> None:
        """Never returns: the process ends in :meth:`end` (``os._exit``)."""
        _thread(self._watchdog, "watchdog")  # first, before anything can stall — even a log line
        log(f"starting machine {self.key} (python {sys.version.split()[0]})")
        _thread(self._heartbeat, "heartbeat")
        _thread(self._poll, "poll")
        try:
            self._main()
        except BaseException as e:  # noqa: BLE001 — a crash must still end the rental
            self.end(f"worker error: {type(e).__name__}: {e}")
        self._park()

    def _watchdog(self) -> None:
        """Ticks for the life of the process. Nothing it calls may stop it: an exception is
        logged (best effort) and the next tick tries again. ``end`` does not return to the
        thread that latches it, and returns at once to any later caller."""
        tick = min(1.0, self.poll_s)
        while True:
            try:
                reason = self.expired()
                if reason:
                    self.end(reason)
            except BaseException as e:  # noqa: BLE001 — the watchdog must outlive anything
                _quiet_log(f"watchdog tick failed: {type(e).__name__}: {e}")
            time.sleep(tick)

    def expired(self) -> str | None:
        with self.lock:
            now = time.time()
            if now >= self.deadline:
                return f"deadline reached (epoch {self.deadline:.0f})"  # formatting cannot raise
            local_age = time.monotonic() - self.hb_seen
            wall_age = now - self.hb_value if self.hb_value is not None else 0.0
            age = max(local_age, wall_age)
            if age > self.deadman_s:
                return (f"dead-man: no fresh loop heartbeat for {age:.0f}s "
                        f"(limit {self.deadman_s:.0f}s)")
        return None

    def _heartbeat(self) -> None:
        while True:
            try:
                self.refresh()
                self.publish()
            except Exception as e:  # noqa: BLE001 — the heartbeat thread must not die
                log(f"heartbeat failed: {type(e).__name__}: {e}")
            time.sleep(self.heartbeat_s)

    def _poll(self) -> None:
        while True:
            try:
                status, body = http_call("GET", self.assign_url)
                if status == 200:
                    self.accept(Assign(json.loads(body.decode("utf-8"))))
                elif status != 404:  # 404: the loop has not written one yet
                    log(f"assignment read: HTTP {status}")
            except OSError as e:
                log(f"assignment read failed: {type(e).__name__}: {e}")
            except (ValueError, KeyError, TypeError) as e:
                log(f"assignment malformed, ignored: {type(e).__name__}: {e}")
            except Exception as e:  # noqa: BLE001 — the poll thread must not die
                log(f"assignment poll failed: {type(e).__name__}: {e}")
            self.wake_poll.wait(self.poll_interval())
            self.wake_poll.clear()

    def poll_interval(self) -> float:
        """``idle_poll_s`` while the machine has no task (idle, or its result just delivered:
        the next assignment is due any moment), else ``poll_s``."""
        with self.lock:
            idle = self.phase == "idle"
        return self.idle_poll_s if idle else self.poll_s

    def accept(self, a: Assign) -> None:
        with self.lock:
            if self.assign is not None and a.seq < self.assign.seq:
                return  # an older instruction than one already acted on
            self.assign = a
            self.deadline = _finite_deadline(a.deadline_at)
            if self.hb_value is None or a.loop_heartbeat_at > self.hb_value:
                self.hb_value = a.loop_heartbeat_at
                self.hb_seen = time.monotonic()
        self.got_assign.set()
        self.new_assign.set()

    def current(self) -> Assign | None:
        with self.lock:
            return self.assign

    # ---- status ------------------------------------------------------------------------------

    def refresh(self) -> None:
        with self.lock:
            tail, task_log = self.tail, self.task_log
        if tail is None:
            return
        cycles, rate = tail.poll()
        line = last_line(task_log) if task_log is not None else None
        with self.lock:
            if self.tail is tail:
                self.cycles, self.rate = cycles, rate
                self.last_log = line

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "machine_key": self.key,
                "seq_seen": self.assign.seq if self.assign is not None else -1,
                "phase": self.phase,
                "task_id": self.task_id,
                "attempt": self.attempt,
                "cycles_done": self.cycles,
                "rate_cps": self.rate,
                "last_log_line": self.last_log,
                "heartbeat_at": now_iso(),
                "error": self.error,
                "gpu_name": self.gpu_name,
                "boot": dict(self.boot),
            }

    def publish(self) -> None:
        """PUT the status. The snapshot is taken under the publish lock, so PUTs land in the
        order their snapshots were taken and a slow heartbeat never overwrites a newer phase."""
        with self.publish_lock:
            body = json.dumps(self.snapshot()).encode()
            try:
                status, _ = http_call("PUT", self.status_url, data=body,
                                 headers={"Content-Type": "application/json"},
                                 timeout=STATUS_TIMEOUT_S)
                if not 200 <= status < 300:
                    log(f"status PUT: HTTP {status}")
            except OSError as e:
                log(f"status PUT failed: {type(e).__name__}: {e}")

    def set_phase(self, phase: str, *, error: str | None = None, clear_task: bool = False) -> None:
        with self.lock:
            if self.ending:
                return
            self.phase = phase
            if error is not None:
                self.error = error
            if clear_task:
                self.task_id = self.attempt = None
                self.cycles = self.rate = None
                self.last_log = None
                self.tail = self.task_log = None
        self.publish()  # first: the loop hands a task to a machine whose status reads idle
        if phase == "idle":
            self.wake_poll.set()

    # ---- ending ------------------------------------------------------------------------------

    def end(self, reason: str) -> None:
        """Kill any task, then end the rental, and exit the process once it is ended.

        The first caller latches ``ending`` and **never returns**: from then on it is the only
        thing that can end the rental (every later caller returns at once, and the main thread
        parks), so no exception may escape it. Each step is guarded on its own — a failing log
        line, task kill or status PUT cannot keep the DELETE from being attempted. On Vast a failed
        round is retried every ``END_RETRY_S`` for as long as the process lives; on RunPod, after
        one failed round the worker exits :data:`END_FAILED_EXIT` (the exit is what removes the
        pod); on Salad it exits :data:`NO_SELF_STOP_EXIT` without a call."""
        with self.lock:
            if self.ending:
                return
            self.ending = True
            self.phase = "ending"
            self.error = redact(reason)
            proc = self.proc
        _quiet_log(f"ending the rental: {reason}")
        if proc is not None:
            _guarded("killing the task", lambda: kill_group(proc))
        if self.provider == "salad":
            _guarded("publishing status", self.publish)
            _quiet_log("Salad: nothing on this box can end its billing: exiting "
                       f"{NO_SELF_STOP_EXIT} for the loop or the watcher to destroy it")
            exit_process(NO_SELF_STOP_EXIT)
        while True:
            _guarded("publishing status", self.publish)
            try:
                ok, err = end_rental(self.rental_id, self.rental_key, end_cmd=self.end_cmd,
                                     base_url=self.api_base, delays=END_DELAYS,
                                     provider=self.provider)
            except BaseException as e:  # noqa: BLE001 — the latched ender must not die
                ok, err = False, f"{type(e).__name__}: {e}"
            if ok:
                _quiet_log("rental ended")
                exit_process()
            try:
                with self.lock:
                    self.error = redact(f"{reason}; end rental failed: {err}")
            except BaseException:  # noqa: BLE001
                pass
            _guarded("publishing status", self.publish)
            if self.provider == "runpod":  # the exit is the next layer: RunPod removes the pod
                _quiet_log(f"the pod could not be deleted: exiting {END_FAILED_EXIT} for RunPod "
                           "to remove it")
                exit_process(END_FAILED_EXIT)
            try:
                time.sleep(END_RETRY_S)
            except BaseException:  # noqa: BLE001
                pass

    def _park(self) -> None:
        while True:
            time.sleep(3600)

    # ---- the main thread ---------------------------------------------------------------------

    def _boot_mark(self, stage: str) -> None:
        """The end of boot ``stage``, in seconds from the worker's start (the first time only)."""
        with self.lock:
            self.boot.setdefault(stage, round(time.time() - self.boot["worker_start"], 3))

    def _main(self) -> None:
        self._kill_orphan()
        gpu = read_gpu_name(self.gpu_cmd)  # a stuck nvidia-smi is bounded by its timeout
        with self.lock:
            self.gpu_name = gpu
        self._boot_mark("gpu")
        log(f"GPU: {gpu or 'unnamed (nvidia-smi gave no name)'}")
        self.publish()
        self.got_assign.wait()
        self._boot_mark("assignment")
        a = self.current()
        assert a is not None
        if a.action == "release":
            self.end("released by the loop before setup")
            return
        if not self._setup():
            return
        self.set_phase("idle")
        while not self.ending:
            a = self.current()
            assert a is not None
            if a.action == "release":
                self.end("released by the loop")
                return
            if a.action == "run" and a.run_key not in self.done:
                self._run_task(a)
                continue
            with self.lock:
                idle = self.phase == "idle"
            if not idle:
                self.set_phase("idle")
            self.new_assign.wait(self.idle_poll_s)  # woken by the poll's next read
            self.new_assign.clear()

    def _setup(self) -> bool:
        ready = self.work / "bundle.ready"
        if not ready.exists():
            self.work.mkdir(parents=True, exist_ok=True)
            tar_path = self.work / "bundle.tar.gz"
            err: str | None = "not attempted"
            for _ in range(3):  # each round re-reads the URL: an old one may have expired
                a = self.current()
                assert a is not None
                err = get_to_file(a.bundle_url, tar_path)
                if err is None:
                    break
            if err is not None:
                self.end(f"bundle download failed: {err}")
                return False
            shutil.rmtree(self.bundle, ignore_errors=True)
            self.bundle.mkdir(parents=True)
            try:
                extract(tar_path, self.bundle)
            except (OSError, ValueError, tarfile.TarError) as e:
                self.end(f"bundle unreadable: {type(e).__name__}: {e}")
                return False
            ready.touch()
        self._boot_mark("bundle")
        self.set_phase("syncing")
        uv = ensure_uv(self.work)
        if uv is None:
            self.end("uv is missing and could not be installed")
            return False
        self._boot_mark("uv")
        self.uv = uv
        a = self.current()
        assert a is not None
        sync_log = self.work / "uv-sync.log"
        for attempt in range(3):
            with sync_log.open("ab") as out:
                try:
                    rc = subprocess.run(
                        [uv, "sync", "--frozen", "--no-default-groups", "--project",
                         a.uv_project],
                        cwd=self.bundle, stdout=out, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL, timeout=1800,
                    ).returncode
                except subprocess.TimeoutExpired:
                    rc = TIMEOUT_EXIT
            if rc == 0:
                self._boot_mark("synced")
                return True
            log(f"uv sync attempt {attempt + 1} exited {rc}")
            time.sleep(5 * (attempt + 1))
        self.end(f"uv sync failed: {last_line(sync_log) or 'no output'}")
        return False

    def _run_task(self, a: Assign) -> None:
        assert a.task_id is not None and a.attempt is not None and a.run_key is not None
        run_dir = self.work / "tasks" / _safe_name(a.task_id) / str(a.attempt)
        shutil.rmtree(run_dir, ignore_errors=True)
        run_dir.mkdir(parents=True)
        task_log = run_dir / TASK_LOG
        env = dict(os.environ)
        env.update({
            "LAB_RUN_ID": self.run_id, "LAB_TASK_ID": a.task_id, "LAB_SEED": str(a.seed),
            "LAB_ATTEMPT": str(a.attempt), "LAB_RUN_DIR": str(run_dir),
        })
        live: LiveChannel | None = None
        if a.live:  # a static run makes no live file, thread or request (spec 3.8)
            live = LiveChannel(self, a, run_dir)
            if not live.prime():  # R-P7: never started without the live state
                if not self.ending:
                    log(f"task {a.run_key} not started: the run was taken away before its live "
                        "state could be read")
                    self.set_phase("idle", clear_task=True)
                return
            env.update({"LAB_LIVE_IN": str(live.in_path), "LAB_LIVE_OUT": str(live.out_path)})
        argv = [self.uv, "run", "--frozen", "--no-default-groups", "--project", a.uv_project,
                *shlex.split(a.command), *a.overrides]
        started = now_iso()
        with task_log.open("wb") as out:
            with self.lock:
                if self.ending:
                    return
                self.phase, self.error = "running", None
                self.task_id, self.attempt = a.task_id, a.attempt
                self.cycles = self.rate = None
                self.last_log = None
                self.tail = MetricTail(run_dir / "metrics.jsonl", a.cycles_metric)
                self.task_log = task_log
                try:
                    proc = subprocess.Popen(argv, cwd=self.bundle, env=env, stdout=out,
                                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            start_new_session=True)
                except OSError as e:
                    proc = None
                    self.error = redact(f"task did not start: {type(e).__name__}: {e}")
                self.proc = proc
            if live is not None:
                if proc is None:
                    live = None  # nothing ran: nothing to read or send
                else:
                    live.start()
            self.publish()
            code: int
            why: str | None
            if proc is None:
                code, why = 127, "did not start"
            else:
                (self.work / "task.pgid").write_text(str(proc.pid))
                code, why = self._wait_task(proc, a)
                with self.lock:
                    self.proc = None
                (self.work / "task.pgid").unlink(missing_ok=True)
        if live is not None and (self.ending or why == "preempted"):
            live.stop(final=False)  # the machine is ending, or the run is no longer its own
            live = None
        if self.ending:
            return
        if why == "preempted":
            log(f"task {a.run_key} preempted by a newer assignment")
            self.set_phase("idle", clear_task=True)
            return
        ended = now_iso()
        self.refresh()
        tail = self.tail
        cycles = tail.poll()[0] if tail is not None else None
        timeout_msg = why if why and why.startswith("timed out") else None
        self.set_phase("uploading", error=timeout_msg)
        if live is not None:
            live.stop()  # the last lines, and the final outbox before the result (spec 3.3)
        if not self._deliver(a, run_dir, code, cycles, started, ended):
            if not self.ending:
                log(f"result for {a.run_key} abandoned: the loop took the run away")
                self.set_phase("idle", clear_task=True)
            return
        self.done.add(a.run_key)  # only now: a delivered result is the only "done"
        try:
            self._save_done()
        except OSError as e:  # the in-memory set still holds; only a restart would forget
            log(f"recording {a.run_key} as done failed: {type(e).__name__}: {e}")
        with self.lock:
            self.error = timeout_msg  # the delivery is no longer a problem
        self.set_phase("idle", clear_task=True)

    def _wait_task(self, proc: subprocess.Popen[bytes], a: Assign) -> tuple[int, str | None]:
        t0 = time.monotonic()
        while True:
            try:
                rc = proc.wait(timeout=0.25)
                kill_group(proc, grace=0)  # stray children of the group do not outlive it
                return exit_code(rc), None
            except subprocess.TimeoutExpired:
                pass
            if self.ending:
                kill_group(proc)
                return TIMEOUT_EXIT, "ending"
            if a.task_timeout_s is not None and time.monotonic() - t0 > a.task_timeout_s:
                kill_group(proc)
                return TIMEOUT_EXIT, f"timed out after {a.task_timeout_s:g}s"
            cur = self.current()
            if cur is not None and cur.run_key != a.run_key:
                kill_group(proc)
                return 128 + int(signal.SIGTERM), "preempted"

    def _deliver(self, a: Assign, run_dir: Path, code: int, cycles: float | None,
                 started: str, ended: str) -> bool:
        """Package the run dir, PUT the tar, then PUT the ResultRecord JSON — retrying each failed
        step without limit, the wait doubling from ``UPLOAD_FIRST_DELAY_S`` to
        ``UPLOAD_MAX_DELAY_S``, for as long as this run is still the machine's assignment (see
        the module docstring's delivery contract). ``True`` once the JSON has landed; ``False``
        when the machine is ending or the loop took the run away."""
        out_dir = self.work / "results"
        stem = f"{_safe_name(a.task_id or 'task')}-{a.attempt}"
        tar_path, json_path = out_dir / f"{stem}.tar.gz", out_dir / f"{stem}.json"
        delay = UPLOAD_FIRST_DELAY_S
        packaged = tar_landed = False
        while True:
            # A re-issued assignment for the same run may carry fresh URLs (an old one expires).
            cur = self.current()
            src = cur if cur is not None and cur.run_key == a.run_key else a
            assert src.tar_url is not None and src.json_url is not None
            err: str | None
            try:
                if not packaged:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    record = {
                        "task_id": a.task_id, "attempt": a.attempt, "machine_key": self.key,
                        "exit_code": code, "cycles": cycles, "started_at": started,
                        "ended_at": ended, "files": digest_files(run_dir),
                        "self_check": self_check(run_dir),
                    }
                    tar_dir(run_dir, tar_path)
                    json_path.write_text(json.dumps(record))
                    packaged = True
                # The tar first: the JSON's presence is what says the tar is complete.
                err = None
                if not tar_landed:
                    err = put_file(src.tar_url, tar_path, "application/gzip", delays=())
                    tar_landed = err is None
                if tar_landed:
                    err = put_file(src.json_url, json_path, "application/json", delays=())
                    if err is None:
                        tar_path.unlink(missing_ok=True)
                        return True
            except (OSError, tarfile.TarError) as e:
                err = f"packaging the result: {type(e).__name__}: {e}"
            log(f"result for {a.run_key} not delivered: {err}; retrying in {delay:g}s")
            with self.lock:
                self.error = redact(f"result upload retrying: {err}")
            self.publish()
            if not self._wait_while_mine(a, delay):
                return False
            delay = min(delay * 2, UPLOAD_MAX_DELAY_S)

    def _wait_while_mine(self, a: Assign, seconds: float) -> bool:
        """Sleep ``seconds``; ``False`` as soon as the machine is ending or the newest assignment
        is no longer run ``a``."""
        until = time.monotonic() + seconds
        while True:
            cur = self.current()
            if self.ending or (cur is not None and cur.run_key != a.run_key):
                return False
            left = until - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(0.25, left))

    # ---- restart bookkeeping -----------------------------------------------------------------

    def _load_done(self) -> set[str]:
        try:
            raw = json.loads((self.work / "done.json").read_text())
        except (OSError, ValueError):
            return set()
        return {str(x) for x in raw} if isinstance(raw, list) else set()

    def _save_done(self) -> None:
        tmp = self.work / "done.json.tmp"
        tmp.write_text(json.dumps(sorted(self.done)))
        os.replace(tmp, self.work / "done.json")

    def _kill_orphan(self) -> None:
        """A previous worker that crashed mid-task left its task running in its own session."""
        pgid_file = self.work / "task.pgid"
        try:
            pgid = int(pgid_file.read_text().strip())
        except (OSError, ValueError):
            return
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        pgid_file.unlink(missing_ok=True)


def _guarded(what: str, step: Callable[[], None]) -> None:
    """Run one step of the ending sequence; whatever it raises is logged and swallowed."""
    try:
        step()
    except BaseException as e:  # noqa: BLE001 — see Worker.end
        _quiet_log(f"{what} failed: {type(e).__name__}: {e}")


def _thread(target: Callable[[], None], name: str) -> threading.Thread:
    t = threading.Thread(target=target, name=name, daemon=True)
    t.start()
    return t


def _interval_s(text: str) -> float:
    """A poll or heartbeat interval or the dead-man: a finite number of seconds above 0 (0 would
    spin on R2 or end the rental at once; a negative or NaN one breaks the waits; an infinite
    one never reads an assignment, never publishes, or never ends a rental its loop lost)."""
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of seconds: {text!r}") from None
    if not (math.isfinite(v) and v > 0):
        raise argparse.ArgumentTypeError(f"must be a finite number of seconds > 0, not {text!r}")
    return v


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="lab-fleet-worker", description=__doc__.split("\n")[0]
                                if __doc__ else None)
    p.add_argument("--machine-key", required=True)
    p.add_argument("--assign-url", required=True)
    p.add_argument("--status-url", required=True)
    p.add_argument("--deadline-epoch", type=float, required=True)
    p.add_argument("--deadman-s", type=_interval_s, default=600.0)
    p.add_argument("--run-id", default=None, help="LAB_RUN_ID for tasks (else $LAB_RUN_ID)")
    p.add_argument("--work-dir", default="~/lab-fleet")
    p.add_argument("--poll-s", type=_interval_s, default=10.0,
                   help="assignment poll interval while a task runs")
    p.add_argument("--idle-poll-s", type=_interval_s, default=2.0,
                   help="assignment poll interval with no task (idle, or a result delivered)")
    p.add_argument("--heartbeat-s", type=_interval_s, default=15.0)
    p.add_argument("--provider", choices=PROVIDERS, default="vast",
                   help="where this box is rented: how it ends its own rental")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv)
    worker = Worker(ns)  # no I/O that can fail before the watchdog is armed in run()
    worker.run()
    return 0  # unreachable: run() ends the process


if __name__ == "__main__":
    sys.exit(main())
