"""The controller's HTTP API (port 8080), reached from the laptop through a ``pods/portforward``
tunnel to this pod (or, with ``LAB_OCP_TRANSPORT=proxy``, the API server's service proxy) --
there is no Route or Ingress. See :mod:`lab.openshift.client`.

Anything inside the cluster network can reach a ClusterIP Service directly, bypassing Kubernetes
auth, so every route except ``/healthz`` requires the shared token (``X-Lab-Token``, constant-time
compare), and file access is confined to a job's own ``run/`` (and, where allowed, ``checkpoint/``)
directory: path traversal here would read other users' results or the controller's own files.

The token is never logged or echoed: ``log_message`` keeps only the request line, and error bodies
are built from our own text. A successful ``/healthz`` is not logged at all: the readiness probe
asks every few seconds. ``/healthz`` is 503 once the tick loop has stalled (:data:`STALE_TICKS`),
which is what the liveness probe restarts the controller on. Ticks that complete but keep failing
tick-wide (the schedule unreadable: an API server the controller cannot reach) are reported in its
body -- ``consecutive_failed_ticks``, ``last_tick_error`` -- and on a job's record, never as a 503:
a restart cannot fix an outside fault (F16). A schedule that cannot be read or parsed is
"unknown" on every route that reads it, never a 500 (F19): the record is what shows those
failing ticks. Stdlib server only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import sys
import traceback
import stat
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import ValidationError

import lab
from lab.backends.local import tail_lines
from lab.events.sanitize import mask_text
from lab.metrics import parse_point
from lab.openshift.gpus import cap_key
from lab.openshift.kube import KubeError
from lab.openshift.objects import OcpJobSpec, OcpSettings
from lab.openshift.schedule import Schedule, next_open, open_interval
from lab.openshift.state import TERMINAL, BundleMissing, JobExists, VolumeStore
from lab.openshift.wrapper import JOB_ID_RE

MAX_BUNDLE_BYTES = 512 << 20
MAX_SPEC_BYTES = 1 << 20
CHUNK = 1 << 20
DEFAULT_INDEX = "https://pypi.org/simple/"
EGRESS_TIMEOUT_S = 10.0
#: ``GET /v1/probe/egress?host=...``: at most this many hosts a request, each asked once with this
#: timeout, all at once (E1: the hosts a job's ``uv.lock`` downloads from).
MAX_EGRESS_HOSTS = 10
HOST_PROBE_TIMEOUT_S = 5.0
DEFAULT_TAIL = 200
MAX_TAIL = 100_000
#: ``/v1/jobs/{id}/metrics`` returns at most this many points a page by default, and never more
#: than the second (I6: the whole file in memory could take the 512 MiB controller down).
DEFAULT_METRICS_PAGE = 5000
MAX_METRICS_PAGE = 20000
#: A metrics line longer than this is skipped, never held whole.
MAX_METRICS_LINE = 1 << 20
#: ``/healthz`` answers 503 once the last completed tick is older than this many tick intervals:
#: a tick loop that has stalled (a hung call, a stuck volume) starts and stops nothing, and the
#: Deployment's liveness probe restarts the container on it (I2).
STALE_TICKS = 10
#: ...and, before the first tick, once the server has been up this long (s).
STARTUP_ALLOWANCE_S = 300.0

EgressFetch = Callable[[str, float], int]


def _http_get_status(url: str, timeout: float) -> int:
    req = urllib.request.Request(url, method="GET")  # noqa: S310 — operator-configured index
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return int(resp.status)


def _http_reach(url: str, timeout: float) -> int:
    """The HTTP status ``url`` answers a ``HEAD`` with -- any status: an answer is the host
    reached (an index's root may well be a 401 or a 404). Raises when nothing answered (DNS, a
    refused connection, a proxy that refused the tunnel, TLS, a timeout)."""
    req = urllib.request.Request(url, method="HEAD")  # noqa: S310 — a host from the job's lock
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


class _Refuse(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _confined(job_dir: Path, rel: str) -> Path:
    """The file ``rel`` (relative to ``job_dir``, already URL-decoded once) names, or a refusal.

    Only ``run/...`` (and ``checkpoint/...``) qualify; ``..``, empty, absolute and NUL-bearing
    paths are refused before touching the disk, and the resolved path (symlinks followed) must
    still lie under the allowed directory.
    """
    if "\x00" in rel or "\\" in rel:
        raise _Refuse(400, "invalid path")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise _Refuse(400, "invalid path")
    if parts[0] not in ("run", "checkpoint"):
        raise _Refuse(404, "no such file")
    base = (job_dir / parts[0]).resolve()
    target = (job_dir / rel).resolve()
    if not target.is_relative_to(base):
        raise _Refuse(404, "no such file")
    return target


def _file_in_job(job_dir: Path, name: str) -> Path | None:
    """``job_dir/name`` if it is a regular file that resolves inside ``job_dir``, else None."""
    p = (job_dir / name).resolve()
    if p.is_relative_to(job_dir.resolve()) and p.is_file():
        return p
    return None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _list_files(job_dir: Path, *, include_checkpoints: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for top in ("run", "checkpoint") if include_checkpoints else ("run",):
        base = job_dir / top
        if not base.is_dir():
            continue
        root = base.resolve()
        for p in sorted(base.rglob("*")):
            try:
                real = p.resolve()
                if not real.is_relative_to(root) or not real.is_file():
                    continue
                out.append({"path": p.relative_to(job_dir).as_posix(),
                            "bytes": real.stat().st_size, "sha256": _sha256(real)})
            except OSError:
                continue
    return out


def make_server(
    store: VolumeStore,
    *,
    token: str,
    schedule_reader: Callable[[], Schedule | None],
    port: int = 8080,
    last_tick_reader: Callable[[], datetime | None] = lambda: None,
    tick_health_reader: Callable[[], tuple[int, str | None]] = lambda: (0, None),
    settings: OcpSettings | None = None,
    egress_fetch: EgressFetch = _http_get_status,
    host_fetch: EgressFetch = _http_reach,
    request_timeout: float | None = 60.0,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    host: str = "",
    tick_interval_s: float = 30.0,
) -> ThreadingHTTPServer:
    if not token:
        raise ValueError("the controller API needs a non-empty token")
    token_b = token.encode()
    served_since = now()

    def health() -> tuple[int, dict[str, Any]]:
        """``/healthz``: 200, or 503 when the tick loop has stalled (see :data:`STALE_TICKS`).
        Ticks that keep failing tick-wide are in the body and stay 200 (F16)."""
        ticked = last_tick_reader()
        failed, error = tick_health_reader()
        t = now()
        body: dict[str, Any] = {"ok": True, "lab_version": lab.__version__,
                                "last_tick_at": ticked.isoformat() if ticked else None,
                                "consecutive_failed_ticks": failed, "last_tick_error": error}
        if ticked is None:
            stale = (t - served_since).total_seconds() > STARTUP_ALLOWANCE_S
            why = f"no tick completed in {STARTUP_ALLOWANCE_S:g}s since the server started"
        else:
            stale = (t - ticked).total_seconds() > STALE_TICKS * tick_interval_s
            why = f"no tick completed since {ticked.isoformat()}"
        if not stale:
            return 200, body
        return 503, {**body, "ok": False, "reason": "tick stale", "error": f"tick stale: {why}"}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "lab-controller"
        # Socket timeout: a client that stalls mid-body (or idles on a keep-alive connection,
        # before any auth) must not hold a thread, and its temp file, forever.
        timeout = request_timeout

        # -------------------------------------------------------------- plumbing
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # The request line only -- never headers, which carry the token.
            sys.stderr.write(f"lab-controller http: {self.address_string()} {format % args}\n")

        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            # The readiness probe asks every few seconds; a line each buried everything else. A
            # health check that fails still logs (a non-2xx here, and log_error).
            if (isinstance(code, int) and 200 <= code < 300
                    and urlsplit(getattr(self, "path", "")).path == "/healthz"):
                return
            super().log_request(code, size)

        def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj, default=str).encode())

        def _error(self, status: int, message: str, *, close: bool = False) -> None:
            if close:
                self.close_connection = True
            self._json(status, {"error": message})

        def send_error(self, code: int, message: str | None = None,
                       explain: str | None = None) -> None:
            self.close_connection = True
            self._json(code, {"error": message or "error"})

        def _authed(self) -> bool:
            given = (self.headers.get("X-Lab-Token") or "").encode()
            return hmac.compare_digest(given, token_b)

        def _dispatch(self, routes: Callable[[list[str], dict[str, list[str]]], None]) -> None:
            try:
                split = urlsplit(self.path)
                query = parse_qs(split.query)
                path = unquote(split.path)  # decoded exactly once
                if path == "/healthz" and self.command == "GET":
                    self._json(*health())
                    return
                if not self._authed():
                    self._error(401, "missing or invalid token", close=True)
                    return
                routes(path.split("/")[1:] if path.startswith("/") else [], query)
            except _Refuse as r:
                self._error(r.status, r.message, close=self.command == "PUT")
            except BrokenPipeError:
                self.close_connection = True
            except (TimeoutError, ConnectionError):
                self.close_connection = True  # a stalled or vanished client: nothing to answer
            except Exception as exc:  # noqa: BLE001 — a 500 with no detail beats a dropped socket
                # Type and traceback only: no headers, so the token cannot reach the log.
                sys.stderr.write(f"lab-controller http: 500 on {self.command} "
                                 f"{type(exc).__name__}\n{traceback.format_exc()}")
                self._error(500, "internal error", close=True)

        def _job_id(self, raw: str) -> str:
            if JOB_ID_RE.fullmatch(raw) is None:
                raise _Refuse(400, "not a job id")
            return raw

        def _length(self, limit: int) -> int:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or self.headers.get("Transfer-Encoding"):
                raise _Refuse(411, "Content-Length required")
            try:
                length = int(raw_len)
            except ValueError:
                raise _Refuse(400, "bad Content-Length") from None
            if length < 0:
                raise _Refuse(400, "bad Content-Length")
            if length > limit:
                raise _Refuse(413, f"body exceeds {limit} bytes")
            return length

        def _chunks(self, length: int, limit: int) -> Iterator[bytes]:
            """The body in pieces of at most ``CHUNK``; never more than ``limit`` in total."""
            got = 0
            while got < length:
                chunk = self.rfile.read(min(CHUNK, length - got))
                if not chunk:
                    raise _Refuse(400, "body shorter than Content-Length")
                got += len(chunk)
                if got > limit:  # defence in depth; the declared length was already checked
                    raise _Refuse(413, f"body exceeds {limit} bytes")
                yield chunk

        def _body(self, limit: int) -> bytes:
            return b"".join(self._chunks(self._length(limit), limit))

        # ---------------------------------------------------------------- verbs
        def do_GET(self) -> None:  # noqa: N802
            self._dispatch(self._get)

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch(self._put)

        def _method_not_allowed(self) -> None:
            self._dispatch(lambda _p, _q: self._error(405, "method not allowed"))

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch(self._delete)

        do_POST = do_PATCH = _method_not_allowed  # noqa: N815

        # --------------------------------------------------------------- routes
        def _put(self, parts: list[str], query: dict[str, list[str]]) -> None:
            if len(parts) == 4 and parts[:2] == ["v1", "jobs"] and parts[3] in ("bundle", "spec"):
                jid = self._job_id(parts[2])
                if parts[3] == "bundle":
                    length = self._length(MAX_BUNDLE_BYTES)
                    try:
                        store.put_bundle_stream(jid, self._chunks(length, MAX_BUNDLE_BYTES))
                    except JobExists as e:
                        raise _Refuse(409, str(e)) from None
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = self._body(MAX_SPEC_BYTES)
                try:
                    spec = OcpJobSpec.model_validate_json(data)
                except ValidationError as e:
                    msg = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                                    for x in e.errors())
                    raise _Refuse(400, f"invalid spec: {msg}") from None
                if spec.job_id != jid:
                    raise _Refuse(400, "spec.job_id does not match the URL")
                try:
                    store.put_spec(spec)
                except JobExists as e:
                    raise _Refuse(409, str(e)) from None
                except BundleMissing as e:
                    raise _Refuse(412, str(e)) from None
                self._json(201, {"job_id": jid, "state": "queued"})
                return
            raise _Refuse(404, "no such route")

        def _delete(self, parts: list[str], query: dict[str, list[str]]) -> None:
            """``DELETE /v1/jobs/{id}``: remove a *terminal* job's directory (``lab openshift
            gc``). A job that is not finished -- or finished with its segment's GPU release not
            yet confirmed (``active_job``) -- is never removed, whatever the caller says. Whose
            job it is, is the caller's to prove (``gc`` deletes only its own job store's)."""
            if len(parts) != 3 or parts[:2] != ["v1", "jobs"]:
                raise _Refuse(404, "no such route")
            jid = self._job_id(parts[2])
            job_dir = store.job_dir(jid)
            if not (job_dir / "state.json").is_file():
                raise _Refuse(404, "no such job")
            try:
                rec = store.record(jid)
            except (OSError, ValueError):
                raise _Refuse(409, "the job's record is unreadable; not removing it") from None
            state = rec.state
            if state not in TERMINAL:
                raise _Refuse(409, f"job is {state.value}, not finished")
            if rec.active_job is not None:
                # Finished, but its segment's GPUs are not confirmed released: the controller
                # retries that release every tick, and the pod may still have this directory
                # mounted. Never removed under it.
                raise _Refuse(409, f"job is {state.value} but the GPU release of its segment "
                                   f"{rec.active_job} is not confirmed yet; not removing it")
            # state.json goes last: a delete that could not finish leaves the job listed (and
            # retryable), never a half-removed directory that no listing will ever show again.
            for entry in job_dir.iterdir():
                if entry.name == "state.json":
                    continue
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    try:
                        entry.unlink()
                    except OSError:
                        pass
            if any(e.name != "state.json" for e in job_dir.iterdir()):
                raise _Refuse(500, "could not remove all of the job's files (not owned by the "
                                   "controller?); the job was kept")
            try:
                (job_dir / "state.json").unlink()
                job_dir.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                raise _Refuse(500, "could not remove the job's directory") from None
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _list_jobs(self, *, sizes: bool) -> None:
            """``GET /v1/jobs``: each job's ``{job_id, state, terminal_at, bytes, runs_dir_hash,
            project, active_close_at}``. ``bytes`` is ``null`` unless the query asks ``sizes=1``
            (`lab openshift gc`), and then it is filled for *finished* jobs only -- the gc
            candidates -- without
            ``venv/`` and ``code/``. Live (EFS): sizing every job directory, venvs included, took
            this past 60 s with 26 jobs. ``runs_dir_hash``/``project`` come from the job's spec
            (``null`` when it cannot be read): whose job it is, which ``gc`` must prove before it
            deletes anything (C1)."""
            out: list[dict[str, Any]] = []
            for jid in store.job_ids():
                try:
                    rec = store.record(jid)
                except (OSError, ValueError):
                    continue
                try:
                    spec = store.spec(jid)
                    owner: dict[str, Any] = {"runs_dir_hash": spec.runs_dir_hash or None,
                                             "project": spec.project or None}
                except (OSError, ValueError):
                    owner = {"runs_dir_hash": None, "project": None}
                sized = sizes and rec.state in TERMINAL
                close = rec.active_close_at if rec.active_job else None
                out.append({
                    "job_id": jid,
                    "state": rec.state.value,
                    "terminal_at": rec.terminal_at.isoformat() if rec.terminal_at else None,
                    "bytes": _job_bytes(store.job_dir(jid)) if sized else None,
                    **owner,
                    # The close its active segment was started for (fixed in its pod): M3.
                    "active_close_at": close.isoformat() if close else None,
                })
            self._json(200, out)

        def _get(self, parts: list[str], query: dict[str, list[str]]) -> None:
            if parts == ["v1", "jobs"]:
                self._list_jobs(sizes=(query.get("sizes") or ["0"])[0] == "1")
            elif parts == ["v1", "schedule"]:
                self._schedule()
            elif parts == ["v1", "storage"]:
                st = os.statvfs(store.root)
                self._json(200, {"free_bytes": st.f_bavail * st.f_frsize,
                                 "total_bytes": st.f_blocks * st.f_frsize})
            elif parts == ["v1", "probe", "egress"]:
                self._egress(_egress_hosts(query.get("host") or []))
            elif len(parts) >= 3 and parts[:2] == ["v1", "jobs"]:
                self._job_get(self._job_id(parts[2]), parts[3:], query)
            else:
                raise _Refuse(404, "no such route")

        def _job_get(self, jid: str, rest: list[str], query: dict[str, list[str]]) -> None:
            job_dir = store.job_dir(jid)
            if not (job_dir / "state.json").is_file():
                raise _Refuse(404, "no such job")
            if not rest:
                rec = store.record(jid).model_dump(mode="json")
                rec["volume_free_bytes"] = store.free_bytes()
                rec["next_window_at"] = self._next_window()
                ticked = last_tick_reader()  # a stalled controller shows on `lab status`
                rec["controller_last_tick_at"] = ticked.isoformat() if ticked else None
                # ...and so does one whose ticks complete but keep failing (F16)
                failed, error = tick_health_reader()
                rec["controller_consecutive_failed_ticks"] = failed
                rec["controller_last_tick_error"] = error
                self._json(200, rec)
            elif rest == ["logs"]:
                n = _int(query, "tail", DEFAULT_TAIL, 0, MAX_TAIL)
                log = _file_in_job(job_dir, "logs.txt")
                self._json(200, {"lines": tail_lines(log, n) if log else []})
            elif rest == ["metrics"]:
                since = _int(query, "since_step", None, None, None)
                names = [x for x in (query.get("names") or [""])[0].split(",") if x] or None
                cap = _int(query, "max_points", DEFAULT_METRICS_PAGE, 1, MAX_METRICS_PAGE)
                offset = _int(query, "offset", 0, 0, None)
                mf = _file_in_job(job_dir, "run/metrics.jsonl")
                self._json(200, _metrics_page(mf, names=names, since_step=since,
                                              max_points=cap or DEFAULT_METRICS_PAGE,
                                              offset=offset or 0))
            elif rest == ["files"]:
                inc = (query.get("include_checkpoints") or ["0"])[0] == "1"
                self._json(200, _list_files(job_dir, include_checkpoints=inc))
            elif rest[0] == "files" and len(rest) > 1:
                # Components were split after the single decode, so a decoded "%2f" is a separator
                # and "%2e%2e" is "..": both reach _confined's checks.
                self._serve_file(_confined(job_dir, "/".join(rest[1:])))
            else:
                raise _Refuse(404, "no such route")

        def _serve_file(self, path: Path) -> None:
            # NONBLOCK so a FIFO planted in run/ cannot hang the open; NOFOLLOW so a symlink
            # swapped in after the resolve check is refused; fstat so only regular files go out.
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            except OSError:
                raise _Refuse(404, "no such file") from None
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise _Refuse(404, "no such file")
            except BaseException:
                os.close(fd)
                raise
            with os.fdopen(fd, "rb") as f:
                size = st.st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                left = size
                while left > 0:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        self.close_connection = True  # file shrank; the length is now a lie
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def _next_window(self) -> str | None:
            """When the next window opens; ``None`` inside one, with no schedule, and when the
            schedule cannot be read or parsed (unknown, F19): a job's record never fails on it."""
            sched, _error = _read_schedule(schedule_reader)
            if sched is None:
                return None
            t = now()
            if open_interval(sched, t) is not None:
                return None
            nxt = next_open(sched, t)
            return nxt.isoformat() if nxt else None

        def _schedule(self) -> None:
            sched, error = _read_schedule(schedule_reader)
            if error is not None:  # unknown, said so: never a 500 (F19)
                self._json(200, {"schedule": None, "schedule_error": error, "open": None,
                                 "next_open": None, "gpus_in_use": _gpus_in_use(store)})
                return
            if sched is None:
                self._json(200, {"schedule": None})
                return
            t = now()
            iv = open_interval(sched, t)
            nxt = next_open(sched, t)
            self._json(200, {
                "schedule": sched.model_dump(mode="json"),
                "open": None if iv is None else {"open_at": iv.open_at.isoformat(),
                                                 "close_at": iv.close_at.isoformat()},
                "next_open": nxt.isoformat() if nxt else None,
                "gpus_in_use": _gpus_in_use(store),
            })

        def _egress(self, hosts: list[str]) -> None:
            """``{index, detail}``: whether the configured index answers a ``GET`` with a 2xx/3xx.
            With ``?host=<scheme://host[:port]>`` (repeatable, at most
            :data:`MAX_EGRESS_HOSTS`), also ``hosts``: ``[{host, reachable, detail}]``, each
            host's root asked once, all at once, through the pod's own proxy settings -- the
            hosts a job's ``uv.lock`` downloads from (E1). Without it, the reply is what it
            always was (an older laptop asks no hosts; an older controller ignores them)."""
            url = (settings.index_url if settings and settings.index_url else DEFAULT_INDEX)
            shown = _without_userinfo(url)

            def index() -> dict[str, Any]:
                try:
                    status = egress_fetch(url, EGRESS_TIMEOUT_S)
                except Exception as exc:  # noqa: BLE001 — any failure is the answer
                    return {"index": False, "detail": f"{shown}: {type(exc).__name__}: {exc}"}
                return {"index": 200 <= status < 400, "detail": f"{shown}: HTTP {status}"}

            if not hosts:
                self._json(200, index())
                return
            self._json(200, _probe_hosts(index, shown, hosts, host_fetch))

    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv


def _egress_hosts(values: list[str]) -> list[str]:
    """The ``host`` query values as ``scheme://host[:port]``, deduplicated in order; a refusal for
    anything else: not http(s), a user name or password, a path, a query, more than
    :data:`MAX_EGRESS_HOSTS`. The probe asks only a host's root, never a URL a caller chose."""
    out: list[str] = []
    for raw in values:
        sp = urlsplit(raw.strip())
        try:
            sp.port  # noqa: B018 — validates it
        except ValueError:
            raise _Refuse(400, "invalid host: a bad port") from None
        if (sp.scheme not in ("http", "https") or not sp.hostname or "@" in sp.netloc
                or sp.path not in ("", "/") or sp.query or sp.fragment):
            raise _Refuse(400, "invalid host: give scheme://host[:port] only")
        origin = f"{sp.scheme}://{sp.netloc.lower()}"
        if origin not in out:
            out.append(origin)
    if len(out) > MAX_EGRESS_HOSTS:
        raise _Refuse(400, f"at most {MAX_EGRESS_HOSTS} hosts a probe")
    return out


#: How much of a host probe's failure the reply repeats (masked first).
HOST_DETAIL_MAX = 300


def _probe_hosts(index: Callable[[], dict[str, Any]], index_shown: str, hosts: list[str],
                 fetch: EgressFetch) -> dict[str, Any]:
    """The index probe and one request to each host's root, all at once; bounded as a whole
    (a probe that has not answered by then is reported unreachable)."""

    def reach(host: str) -> dict[str, Any]:
        try:
            status = fetch(f"{host}/", HOST_PROBE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 — no answer is the answer
            why = mask_text(f"{type(exc).__name__}: {exc}")[:HOST_DETAIL_MAX]
            return {"host": host, "reachable": False, "detail": why}
        return {"host": host, "reachable": True, "detail": f"HTTP {status}"}

    pool = ThreadPoolExecutor(max_workers=len(hosts) + 1, thread_name_prefix="egress-probe")
    try:
        index_f = pool.submit(index)
        host_fs = [pool.submit(reach, h) for h in hosts]
        bound = max(EGRESS_TIMEOUT_S, HOST_PROBE_TIMEOUT_S) + 5.0
        wait_futures([index_f, *host_fs], timeout=bound)
        out = (index_f.result() if index_f.done() else
               {"index": False, "detail": f"{index_shown}: no answer within {bound:g} s"})
        out["hosts"] = [f.result() if f.done() else
                        {"host": h, "reachable": False,
                         "detail": f"no answer within {bound:g} s"}
                        for h, f in zip(hosts, host_fs, strict=True)]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


#: How much of an unreadable schedule's error ``GET /v1/schedule`` repeats (masked first).
SCHEDULE_ERROR_MAX = 300


def _read_schedule(
    reader: Callable[[], Schedule | None],
) -> tuple[Schedule | None, str | None]:
    """``(schedule, None)``, or ``(None, why)`` when it cannot be read or parsed (F19).

    A ``lab-schedule`` someone edited by hand into nonsense, or an API server the controller
    cannot reach, used to escape ``GET /v1/jobs/{id}`` as a 500: every ``lab status`` then said
    "the controller is unavailable" and never showed the failing ticks that name the cause. The
    reason is masked (FR-J1) and capped; the tick loop reports the same failure on its own."""
    try:
        return reader(), None
    except Exception as exc:  # noqa: BLE001 — any failure to read it is "unknown"
        what = str(exc) if isinstance(exc, KubeError) else f"{type(exc).__name__}: {exc}"
        return None, mask_text(f"schedule unreadable: {what}")[:SCHEDULE_ERROR_MAX]


def _gpus_in_use(store: VolumeStore) -> dict[str, int]:
    """GPUs held by jobs with an active segment, per cap key (Pending counts: ``active_job`` is
    set whatever the pod is doing)."""
    in_use: dict[str, int] = {}
    for jid in store.job_ids():
        try:
            if store.record(jid).active_job is None:
                continue
            gpu = store.spec(jid).gpu
        except (OSError, ValueError):
            continue
        key = cap_key(gpu.cap_key)  # as the caps are keyed (M2)
        in_use[key] = in_use.get(key, 0) + gpu.count
    return in_use


#: Left out of a job's size: the controller removes them when the job finishes (they are the
#: bulk of an unfinished one, and walking a venv on an NFS-like volume is what made sizing slow).
_UNSIZED = frozenset({"venv", "code"})


def _job_bytes(root: Path) -> int | None:
    """Total size of the regular files under the job directory ``root``, its top-level ``venv/``
    and ``code/`` left out; ``None`` when it cannot be read."""
    total = 0
    try:
        for dirpath, dirs, files in os.walk(root):
            if dirpath == os.fspath(root):
                dirs[:] = [d for d in dirs if d not in _UNSIZED]
            for name in files:
                try:
                    st = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    total += st.st_size
    except OSError:
        return None
    return total


def _metrics_page(path: Path | None, *, names: list[str] | None, since_step: int | None,
                  max_points: int, offset: int) -> dict[str, Any]:
    """One page of a job's ``run/metrics.jsonl``: the points (``names``, ``since_step``
    exclusive) in file order from byte ``offset``, at most ``max_points``. Streamed a line at a
    time: memory is bounded by the page, never the file (I6).

    ``truncated`` is true when the page stopped at ``max_points`` before the end of the file;
    then ``next_offset`` is where the next page starts (the same filters) and
    ``next_since_step`` the largest step returned. Paging by offset is exact even when steps go
    backwards in file order (a job resumed from a checkpoint logs some steps again); a caller
    paging by step alone (``since_step=next_since_step``) is exact only when they never do. A
    line still being written (no newline yet) is never consumed: the next read sees it whole."""
    out: dict[str, Any] = {"points": [], "truncated": False}
    if path is None:
        return out
    wanted = set(names) if names is not None else None
    points: list[dict[str, Any]] = out["points"]
    try:
        f = path.open("rb")
    except OSError:
        return out
    with f:
        size = os.fstat(f.fileno()).st_size
        pos = min(offset, size)
        f.seek(pos)
        full = False
        while not full:
            line = f.readline(MAX_METRICS_LINE)
            if not line.endswith(b"\n"):
                if len(line) < MAX_METRICS_LINE:
                    break  # the end, or a line still being written: left for the next read
                skipped = _skip_line(f)  # over-long: never held whole
                if skipped is None:
                    break  # ...and not finished yet either
                pos += len(line) + skipped
                continue
            pos += len(line)
            pt = parse_point(line)
            if pt is None or (wanted is not None and pt["name"] not in wanted):
                continue
            if since_step is not None and pt["step"] <= since_step:
                continue
            points.append(pt)
            full = len(points) >= max_points
        if full and pos < max(size, os.fstat(f.fileno()).st_size):
            out.update(truncated=True, next_offset=pos,
                       next_since_step=max(p["step"] for p in points))
    return out


def _skip_line(f: Any) -> int | None:
    """Read past the rest of an over-long line: the bytes skipped, or ``None`` when it has no
    newline yet (the reader stops before it)."""
    skipped = 0
    while True:
        chunk = f.readline(MAX_METRICS_LINE)
        skipped += len(chunk)
        if chunk.endswith(b"\n"):
            return skipped
        if len(chunk) < MAX_METRICS_LINE:
            return None


def _int(query: dict[str, list[str]], key: str, default: int | None,
         lo: int | None, hi: int | None) -> int | None:
    raw = (query.get(key) or [""])[0]
    if raw == "":
        return default
    try:
        v = int(raw)
    except ValueError:
        raise _Refuse(400, f"{key} must be an integer") from None
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _without_userinfo(url: str) -> str:
    """``url`` with any ``user:password@`` removed, for echoing back."""
    sp = urlsplit(url)
    if "@" not in sp.netloc:
        return url
    return sp._replace(netloc=sp.netloc.rpartition("@")[2]).geturl()
