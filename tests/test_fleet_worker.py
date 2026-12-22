"""`lab.fleet.worker` (the stdlib program on each rented machine) and `lab.fleet.onstart`.

A local `http.server` thread serving GET/PUT/DELETE on an in-memory dict stands in for the
pre-signed R2 URLs and the Vast per-instance API. The worker runs as a real subprocess on a
trivial entrypoint, through a fake `uv` shim on PATH (no network, no real uv sync); its rental
"ends" through `LAB_FLEET_END_CMD`, which touches a marker file. Intervals are injected small so
the whole module runs in seconds.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lab.fleet import boot as boot_mod
from lab.fleet import live as live_mod
from lab.fleet import worker as worker_mod
from lab.fleet.model import Assignment, FleetTask, MachineStatus, ResultRecord
from lab.fleet.onstart import MAX_ONSTART_CHARS, build_onstart, worker_args

WORKER = Path(worker_mod.__file__)
RUN_ID = "20261217-120000-a1b2c3"
SIG = "X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=" + "ab" * 32


# -- the pre-signed URL / Vast API stand-in ------------------------------------------------------


class Server:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.puts: list[tuple[str, bytes]] = []
        self.deletes: list[dict[str, Any]] = []
        self.delete_responses: list[tuple[int, dict[str, Any]]] = []
        self.put_fail: dict[str, int] = {}  # path -> how many more PUTs to refuse with a 503
        self.gets: list[tuple[float, str]] = []  # (time.monotonic(), path) of every GET
        # (time.time(), method, path) of every request, in arrival order
        self.requests: list[tuple[float, str, str]] = []
        # R2's clock minus this one: what every response's ``Date`` header says it is
        self.skew_s = 0.0
        self.lock = threading.Lock()
        self.base = ""

    def url(self, path: str) -> str:
        return f"{self.base}{path}?{SIG}"

    def put_json(self, path: str, text: str) -> None:
        with self.lock:
            self.blobs[path] = text.encode()

    def statuses(self) -> list[MachineStatus]:
        with self.lock:
            bodies = [b for p, b in self.puts if p.startswith("/status/")]
        return [MachineStatus.model_validate_json(b) for b in bodies]


def _handler(srv: Server) -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        def _path(self) -> str:
            return self.path.split("?", 1)[0]

        def _note(self) -> None:
            with srv.lock:
                srv.requests.append((time.time(), self.command, self._path()))

        def date_time_string(self, timestamp: float | None = None) -> str:
            # the Date header send_response adds to every reply: on "R2's" clock
            return super().date_time_string(
                time.time() + srv.skew_s if timestamp is None else timestamp)

        def do_GET(self) -> None:  # noqa: N802
            self._note()
            with srv.lock:
                srv.gets.append((time.monotonic(), self._path()))
                body = srv.blobs.get(self._path())
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_PUT(self) -> None:  # noqa: N802
            self._note()
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n)
            with srv.lock:
                refuse = srv.put_fail.get(self._path(), 0) > 0
                if refuse:
                    srv.put_fail[self._path()] -= 1
                else:
                    srv.blobs[self._path()] = body
                    srv.puts.append((self._path(), body))
            self.send_response(503 if refuse else 200)
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            self._note()
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n)
            with srv.lock:
                srv.deletes.append({
                    "path": self._path(), "auth": self.headers.get("Authorization"),
                    "body": body,
                })
                code, obj = (srv.delete_responses.pop(0) if srv.delete_responses
                             else (500, {"success": False, "error": "server_error"}))
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a: object) -> None:
            pass

    return H


@pytest.fixture
def server() -> Iterator[Server]:
    srv = Server()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(srv))
    srv.base = f"http://127.0.0.1:{httpd.server_address[1]}"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield srv
    httpd.shutdown()
    httpd.server_close()


# -- the bundle, the entrypoint and the fake uv --------------------------------------------------

ENTRY = r"""
import json, os, sys, time
rd = os.environ["LAB_RUN_DIR"]
mode = "ok"
for a in sys.argv[1:]:
    if a.startswith("mode="):
        mode = a.split("=", 1)[1]
with open(os.path.join(rd, "pid"), "w") as f:
    f.write(str(os.getpid()))
with open(os.path.join(rd, "env.json"), "w") as f:
    json.dump({k: v for k, v in os.environ.items()
               if k.startswith(("LAB_", "CONTAINER_", "RUNPOD_"))}, f)
print("entry starting", mode, flush=True)
if mode == "ok":
    os.makedirs(os.path.join(rd, "sub"), exist_ok=True)
    with open(os.path.join(rd, "sub", "out.txt"), "w") as f:
        f.write("hello seed " + os.environ["LAB_SEED"] + "\n")
    with open(os.path.join(rd, "metrics.jsonl"), "a") as f:
        f.write(json.dumps({"name": "cycles", "value": 5.0, "step": 1, "wall_time": 1000.0}) + "\n")
        f.write(json.dumps({"name": "other", "value": 99.0, "step": 1}) + "\n")
        f.write(json.dumps({"name": "cycles", "value": 10.0, "step": 2, "wall_time": 1002.5}) + "\n")
    with open(os.path.join(rd, "verification.json"), "w") as f:
        json.dump({"passed": True}, f)
    print("entry done", flush=True)
elif mode == "sleep":
    time.sleep(120)
elif mode == "fail":
    sys.exit(3)
"""

# A live task: notes its env and which LAB_LIVE_IN version it saw at its first line, appends the
# ``lines`` given (a JSON list of strings, ``gap`` s apart) to LAB_LIVE_OUT, copies LAB_LIVE_IN
# to its run dir each time the version changes, and -- given ``until`` -- runs until that version
# arrives (then ``linger`` s more).
LIVE_ENTRY = r"""
import json, os, sys, time
rd = os.environ["LAB_RUN_DIR"]
args = dict(a.split("=", 1) for a in sys.argv[1:])
lines = json.loads(args.get("lines", "[]"))
until, gap, linger = int(args.get("until", "-1")), float(args.get("gap", "0")), float(
    args.get("linger", "0"))
with open(os.path.join(rd, "env.json"), "w") as f:
    json.dump({k: v for k, v in os.environ.items() if k.startswith("LAB_")}, f)
live_in, live_out = os.environ.get("LAB_LIVE_IN"), os.environ.get("LAB_LIVE_OUT")
held = []


def look():
    if not live_in:
        return None
    try:
        with open(live_in, "rb") as f:
            data = f.read()
    except OSError:
        return None
    try:
        v = json.loads(data)["version"]
    except ValueError:
        open(os.path.join(rd, "torn"), "a").close()
        return None
    if not held or held[-1] != v:
        held.append(v)
        with open(os.path.join(rd, "copy-v%d.json" % v), "wb") as f:
            f.write(data)
        with open(os.path.join(rd, "versions.jsonl"), "a") as f:
            f.write(json.dumps({"version": v, "at": time.time()}) + "\n")
    return v


with open(os.path.join(rd, "first.json"), "w") as f:
    json.dump({"version": look(), "at": time.time()}, f)
for ln in lines:
    with open(live_out or os.path.join(rd, "no-live-out"), "a") as f:
        f.write(ln + "\n")
    time.sleep(gap)
end = time.time() + 30
while until >= 0 and time.time() < end:
    v = look()
    if v is not None and v >= until:
        time.sleep(linger)
        break
    time.sleep(0.05)
"""

FAKE_UV = """#!{python}
import os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_UV_LOG"], "a") as f:
    f.write(" ".join(args) + "\\n")
if args[0] == "sync":
    sys.exit(0)
if args[0] == "run":
    rest = args[1:]
    i = 0
    while i < len(rest) and rest[i].startswith("--"):
        i += 2 if rest[i] == "--project" else 1
    os.execvp(rest[i], rest[i:])
sys.exit(2)
"""


def _bundle_bytes() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, text in {"entry.py": ENTRY, "live_entry.py": LIVE_ENTRY,
                           "pyproject.toml": "[project]\nname='x'\n"}.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _assignment(
    srv: Server, seq: int, action: str = "run", *, task_id: str = "t001", attempt: int = 1,
    mode: str = "ok", hb: datetime | None = None, deadline: datetime | None = None,
    timeout_s: int | None = None, json_path: str | None = None, command: str | None = None,
    overrides: list[str] | None = None, live: dict[str, Any] | None = None,
) -> str:
    run = action == "run"
    a = Assignment(
        seq=seq, action=action,  # type: ignore[arg-type]
        task=FleetTask(task_id=task_id, overrides=overrides or [f"mode={mode}"], seed=7,
                       cycles=10.0)
        if run else None,
        attempt=attempt if run else None,
        result_tar_put_url=srv.url(f"/res/{task_id}/{attempt}.tar.gz") if run else None,
        result_json_put_url=srv.url(json_path or f"/res/{task_id}/{attempt}.json")
        if run else None,
        bundle_url=srv.url("/bundle.tar.gz"),
        command=command or f"{sys.executable} entry.py",
        uv_project=".",
        cycles_metric="cycles",
        task_timeout_s=timeout_s,
        loop_heartbeat_at=hb or _now(),
        deadline_at=deadline or _now() + timedelta(hours=1),
        **(live or {}),
    )
    return a.model_dump_json()


class Box:
    """One worker subprocess plus everything it touches."""

    def __init__(self, tmp: Path, srv: Server, proc: subprocess.Popen[bytes]) -> None:
        self.tmp, self.srv, self.proc = tmp, srv, proc
        self.marker = tmp / "rental-ended"

    @property
    def log(self) -> str:
        p = self.tmp / "worker.log"
        return p.read_text(errors="replace") if p.exists() else "(no worker.log)"

    def uv_calls(self) -> list[str]:
        p = self.tmp / "uv.log"
        return p.read_text().splitlines() if p.exists() else []


def _start(
    tmp: Path, srv: Server, *, deadline_s: float = 3600, deadman_s: float = 600,
    python: str = sys.executable, end_cmd: bool = True, extra_env: dict[str, str] | None = None,
    stdout: str | None = None, extra_args: list[str] | None = None,
) -> Box:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    uv = bindir / "uv"
    uv.write_text(FAKE_UV.format(python=sys.executable))
    uv.chmod(0o755)
    srv.blobs["/bundle.tar.gz"] = _bundle_bytes()
    # Nothing of the developer's own RunPod account or of the worker's test hooks gets in
    # unless a test puts it there.
    inherited = {k: v for k, v in os.environ.items()
                 if not k.startswith(("RUNPOD_", "LAB_FLEET_"))}
    env = {
        **inherited,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_UV_LOG": str(tmp / "uv.log"),
        "CONTAINER_ID": "4242",
        "CONTAINER_API_KEY": "per-instance-key-not-for-tasks",
        "JUPYTER_TOKEN": "jt-not-for-tasks",
    }
    if end_cmd:
        env["LAB_FLEET_END_CMD"] = f"touch {tmp / 'rental-ended'}"
    else:
        env.pop("LAB_FLEET_END_CMD", None)
    env.update(extra_env or {})
    # Without the test hook a worker with a key would DELETE against the real Vast API, and a
    # RunPod one against the real RunPod API unless its base URL is the local server.
    assert end_cmd or not env.get("CONTAINER_API_KEY"), "never let a test reach Vast"
    assert end_cmd or not env.get("RUNPOD_API_KEY") or (
        env.get("LAB_FLEET_RUNPOD_API", "").startswith("http://127.0.0.1:")
    ), "never let a test reach RunPod"
    args = worker_args(
        machine_key="m01", assign_url=srv.url("/assign/m01.json"),
        status_url=srv.url("/status/m01.json"), deadline_epoch=time.time() + deadline_s,
        deadman_s=deadman_s, run_id=RUN_ID,
    )
    args += ["--work-dir", str(tmp / "work"), "--poll-s", "0.2", "--heartbeat-s", "0.3"]
    args += extra_args or []  # argparse: a later flag wins
    log = open(stdout, "wb") if stdout else (tmp / "worker.log").open("wb")  # noqa: SIM115
    proc = subprocess.Popen([python, str(WORKER), *args], env=env, stdout=log,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    return Box(tmp, srv, proc)


def _wait(pred: Callable[[], object], timeout: float, box: Box | None = None) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.05)
    raise AssertionError("timed out" + (f"; worker log:\n{box.log}" if box else ""))


@pytest.fixture
def boxes() -> Iterator[list[Box]]:
    started: list[Box] = []
    yield started
    for b in started:
        if b.proc.poll() is None:
            b.proc.kill()
            b.proc.wait(5)
        # A task runs in its own session: a test that failed mid-task must not leave it behind.
        pgid_file = b.tmp / "work" / "task.pgid"
        if pgid_file.exists():
            try:
                os.killpg(int(pgid_file.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return False
    return "\nState:\tZ" not in state


PY310 = shutil.which("python3.10")


# -- tests ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "python",
    [sys.executable, pytest.param(PY310, marks=pytest.mark.skipif(PY310 is None,
                                                                  reason="no python3.10"))],
    ids=["py-current", "py3.10"],
)
def test_worker_runs_task_and_uploads_result(tmp_path, server, boxes, python):
    server.put_json("/assign/m01.json", _assignment(server, 1))
    box = _start(tmp_path, server, python=python)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)

    rec = ResultRecord.model_validate_json(server.blobs["/res/t001/1.json"])
    assert (rec.task_id, rec.attempt, rec.machine_key, rec.exit_code) == ("t001", 1, "m01", 0)
    assert rec.cycles == 10.0
    assert rec.self_check == "passed"
    assert rec.started_at <= rec.ended_at

    # The tar went up first: the result JSON's presence means the tar is complete.
    paths = [p for p, _ in server.puts if p.startswith("/res/")]
    assert paths == ["/res/t001/1.tar.gz", "/res/t001/1.json"]
    with tarfile.open(fileobj=io.BytesIO(server.blobs["/res/t001/1.tar.gz"])) as t:
        members = {m.name.removeprefix("./"): t.extractfile(m).read()  # type: ignore[union-attr]
                   for m in t.getmembers() if m.isfile()}
    assert members["sub/out.txt"] == b"hello seed 7\n"
    assert set(rec.files) == set(members)
    for name, digest in rec.files.items():
        assert digest.bytes == len(members[name])
        assert digest.sha256 == hashlib.sha256(members[name]).hexdigest()

    # The task's env: the lab's variables, and none of the box's secrets.
    env = json.loads(members["env.json"])
    assert env["LAB_RUN_ID"] == RUN_ID
    assert env["LAB_TASK_ID"] == "t001"
    assert env["LAB_SEED"] == "7"
    assert env["LAB_RUN_DIR"].endswith(os.path.join("tasks", "t001", "1"))
    assert "CONTAINER_API_KEY" not in env
    assert "LAB_FLEET_END_CMD" not in env
    assert "per-instance-key-not-for-tasks" not in json.dumps(env)

    calls = box.uv_calls()
    assert calls[0] == "sync --frozen --no-default-groups --project ."
    assert calls[1].startswith("run --frozen --no-default-groups --project . ")
    assert calls[1].endswith("entry.py mode=ok")

    # A release ends the rental, and the worker exits cleanly.
    server.put_json("/assign/m01.json", _assignment(server, 2, "release"))
    _wait(lambda: box.marker.exists(), 10, box)
    assert box.proc.wait(10) == 0
    assert "per-instance-key-not-for-tasks" not in box.log
    assert "ab" * 32 not in box.log, "pre-signed query strings never reach the log"


def test_worker_polls_fast_when_idle(tmp_path, server, boxes):
    """R38 hand-off, the worker's half. With no task (idle, or a result just delivered) the
    assignment is read every ``--idle-poll-s`` (default 2 s); while a task runs, every
    ``--poll-s`` (default 10 s). Going idle wakes the poll at once and a new assignment wakes
    the main thread at once, so a next task written right after a delivery starts within about
    one idle poll -- not a busy poll (here 30 s) later, as before."""
    ns = worker_mod.parse_args(["--machine-key", "m01", "--assign-url", "u", "--status-url", "s",
                                "--deadline-epoch", "1"])
    assert (ns.poll_s, ns.idle_poll_s) == (10.0, 2.0)

    server.put_json("/assign/m01.json", _assignment(server, 1))
    box = _start(tmp_path, server, extra_args=["--poll-s", "30", "--idle-poll-s", "0.2"])
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)
    _wait(lambda: server.statuses()[-1].phase == "idle", 5, box)

    def assign_gets(t0: float, t1: float) -> int:
        with server.lock:
            return sum(1 for t, p in server.gets if p == "/assign/m01.json" and t0 <= t < t1)

    # idle (a result just delivered): about five reads a second
    t0 = time.monotonic()
    time.sleep(1.0)
    assert assign_gets(t0, time.monotonic()) >= 3, box.log

    # the next task starts within about one idle poll of being written
    written = time.monotonic()
    server.put_json("/assign/m01.json", _assignment(server, 2, task_id="t002", mode="sleep"))
    _wait(lambda: any(s.phase == "running" and s.task_id == "t002"
                      for s in server.statuses()), 10, box)
    latency = time.monotonic() - written
    assert latency < 3.0, (latency, box.log)

    # while it runs: the busy interval (30 s here), so at most one read in two seconds
    time.sleep(0.5)
    t0 = time.monotonic()
    time.sleep(2.0)
    assert assign_gets(t0, time.monotonic()) <= 1, box.log


@pytest.mark.parametrize("flag", ["--poll-s", "--idle-poll-s", "--heartbeat-s", "--deadman-s"])
@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_worker_poll_intervals_must_be_positive(flag, value, capsys):
    """A poll or heartbeat interval of 0 would spin on R2, a negative or NaN one breaks the
    waits, an infinite one never reads an assignment or publishes; a dead-man of 0 or less ends
    the rental at once, an infinite one never: the worker refuses them at the command line."""
    args = ["--machine-key", "m01", "--assign-url", "u", "--status-url", "s",
            "--deadline-epoch", "1", flag, value]
    with pytest.raises(SystemExit) as e:
        worker_mod.parse_args(args)
    assert e.value.code == 2
    assert flag in capsys.readouterr().err


def test_worker_status_parses_as_machinestatus(tmp_path, server, boxes):
    server.put_json("/assign/m01.json", _assignment(server, 1))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)
    _wait(lambda: server.statuses()[-1].phase == "idle", 5, box)
    server.put_json("/assign/m01.json", _assignment(server, 2, "release"))
    _wait(lambda: box.marker.exists(), 10, box)
    box.proc.wait(10)

    statuses = server.statuses()  # every body validates as the laptop's model
    assert all(s.machine_key == "m01" for s in statuses)
    phases: list[str] = []
    for s in statuses:
        if not phases or phases[-1] != s.phase:
            phases.append(s.phase)
    assert phases == ["booting", "syncing", "idle", "running", "uploading", "idle", "ending"]
    running = [s for s in statuses if s.phase == "running"]
    assert all((s.task_id, s.attempt) == ("t001", 1) for s in running)
    uploading = [s for s in statuses if s.phase == "uploading"]
    assert uploading[-1].cycles_done == 10.0
    assert uploading[-1].rate_cps == pytest.approx(5.0 / 2.5)
    assert statuses[0].seq_seen in (-1, 1)
    assert statuses[-1].seq_seen == 2


@pytest.mark.parametrize("action", ["idle", "run"])
def test_worker_deadman_ends_rental(tmp_path, server, boxes, action):
    frozen = _now()  # the loop wrote this once and then died
    server.put_json("/assign/m01.json", _assignment(server, 1, action, mode="sleep", hb=frozen))
    box = _start(tmp_path, server, deadman_s=2)
    boxes.append(box)
    _wait(lambda: box.marker.exists(), 2 + 15, box)
    assert box.proc.wait(10) == 0
    last = server.statuses()[-1]
    assert last.phase == "ending"
    assert last.error and "dead-man" in last.error
    if action == "run":  # it fired mid-task, and the task did not outlive it
        pid = int((tmp_path / "work" / "tasks" / "t001" / "1" / "pid").read_text())
        _wait(lambda: not _alive(pid), 5, box)


def test_worker_deadman_without_any_assignment(tmp_path, server, boxes):
    box = _start(tmp_path, server, deadman_s=2)  # the loop never writes an assignment
    boxes.append(box)
    _wait(lambda: box.marker.exists(), 2 + 15, box)
    assert box.proc.wait(10) == 0


def test_worker_deadline_ends_rental_mid_task(tmp_path, server, boxes):
    deadline = _now() + timedelta(seconds=4)
    server.put_json("/assign/m01.json",
                    _assignment(server, 1, mode="sleep", deadline=deadline))
    box = _start(tmp_path, server, deadline_s=4)
    boxes.append(box)
    pidfile = tmp_path / "work" / "tasks" / "t001" / "1" / "pid"
    _wait(pidfile.exists, 10, box)
    pid = int(pidfile.read_text())
    assert _alive(pid)
    _wait(lambda: box.marker.exists(), 4 + 10, box)
    assert box.proc.wait(10) == 0
    _wait(lambda: not _alive(pid), 5, box)
    assert "/res/t001/1.json" not in server.blobs
    last = server.statuses()[-1]
    assert last.phase == "ending" and last.error and "deadline" in last.error


def test_worker_honours_a_deadline_moved_by_a_later_assignment(tmp_path, server, boxes):
    # Extended: the CLI deadline is 2 s away, the assignment moves it an hour out.
    server.put_json("/assign/m01.json", _assignment(server, 1, "idle"))
    box = _start(tmp_path, server, deadline_s=2)
    boxes.append(box)
    time.sleep(4)
    assert not box.marker.exists(), box.log
    # Shortened (e.g. the billed price came in above the offer's): it ends at the new one.
    server.put_json("/assign/m01.json", _assignment(server, 2, "idle",
                                                    deadline=_now() + timedelta(seconds=1)))
    _wait(lambda: box.marker.exists(), 10, box)


def test_worker_task_timeout_fails_attempt(tmp_path, server, boxes):
    server.put_json("/assign/m01.json", _assignment(server, 1, mode="sleep", timeout_s=1))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)
    rec = ResultRecord.model_validate_json(server.blobs["/res/t001/1.json"])
    assert rec.exit_code == 124
    assert rec.self_check == "none"
    pid = int((tmp_path / "work" / "tasks" / "t001" / "1" / "pid").read_text())
    _wait(lambda: not _alive(pid), 5, box)
    assert any(s.error and "timed out after 1s" in s.error for s in server.statuses())
    # The machine is still usable: it goes idle and takes the next task.
    server.put_json("/assign/m01.json", _assignment(server, 2, task_id="t002"))
    _wait(lambda: "/res/t002/1.json" in server.blobs, 20, box)
    assert ResultRecord.model_validate_json(server.blobs["/res/t002/1.json"]).exit_code == 0


def test_worker_failing_task_and_preemption(tmp_path, server, boxes):
    server.put_json("/assign/m01.json", _assignment(server, 1, mode="fail"))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)
    assert ResultRecord.model_validate_json(server.blobs["/res/t001/1.json"]).exit_code == 3
    # A running task the loop takes away (a newer seq that is not this run) is killed, not
    # uploaded.
    server.put_json("/assign/m01.json", _assignment(server, 2, task_id="t002", mode="sleep"))
    pidfile = tmp_path / "work" / "tasks" / "t002" / "1" / "pid"
    _wait(pidfile.exists, 10, box)
    pid = int(pidfile.read_text())
    server.put_json("/assign/m01.json", _assignment(server, 3, "idle"))
    _wait(lambda: not _alive(pid), 10, box)
    _wait(lambda: server.statuses()[-1].phase == "idle", 5, box)
    assert "/res/t002/1.json" not in server.blobs


def test_restarted_worker_kills_the_orphan_and_skips_done_tasks(tmp_path, server, boxes):
    # The onstart restarts a crashed worker. Its task runs in its own session, so it survives
    # the crash; the new worker must kill it, and must not redo a task it already uploaded.
    server.put_json("/assign/m01.json", _assignment(server, 1))
    first = _start(tmp_path, server)
    boxes.append(first)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, first)
    server.put_json("/assign/m01.json", _assignment(server, 2, task_id="t002", mode="sleep"))
    pidfile = tmp_path / "work" / "tasks" / "t002" / "1" / "pid"
    _wait(pidfile.exists, 10, first)
    orphan = int(pidfile.read_text())
    first.proc.kill()
    first.proc.wait(5)
    assert _alive(orphan)

    server.put_json("/assign/m01.json", _assignment(server, 3))  # t001/1 again: already done
    second = _start(tmp_path, server)
    boxes.append(second)
    _wait(lambda: not _alive(orphan), 10, second)
    _wait(lambda: server.statuses()[-1].phase == "idle" and server.statuses()[-1].seq_seen == 3,
          10, second)
    time.sleep(1)
    runs = [c for c in second.uv_calls() if c.startswith("run ")]  # one log for both workers
    assert len(runs) == 2, runs  # t001 and t002 by the first worker; none by the second
    assert sum(1 for p, _ in server.puts if p == "/res/t001/1.json") == 1


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
@pytest.mark.parametrize("deadline_s", [-10, 2], ids=["already-passed", "passes-later"])
def test_worker_ends_rental_with_stdout_on_a_full_disk(tmp_path, server, boxes, deadline_s):
    # Every log line raises ENOSPC. Already passed: the deadline fires before the first log line
    # could; passes later: it fires from the running watchdog, through end()'s own log lines.
    deadline = _now() + timedelta(seconds=deadline_s)  # the assignment agrees: no extension
    server.put_json("/assign/m01.json", _assignment(server, 1, "idle", deadline=deadline))
    box = _start(tmp_path, server, deadline_s=deadline_s, stdout="/dev/full")
    boxes.append(box)
    _wait(lambda: box.marker.exists(), max(deadline_s, 0) + 10, box)
    assert box.proc.wait(10) == 0


def _inproc_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *more: str) -> Any:
    """A Worker built in this process, never run: no threads, an unreachable status URL, no
    credentials and no end hook, and a deadline and dead-man nothing in a test session reaches."""
    for k in ("CONTAINER_ID", "CONTAINER_API_KEY", "LAB_FLEET_END_CMD"):
        monkeypatch.delenv(k, raising=False)
    ns = worker_mod.parse_args([
        "--machine-key", "m01", "--assign-url", "http://127.0.0.1:9/a",
        "--status-url", "http://127.0.0.1:9/s", "--deadline-epoch", "1e12",
        "--deadman-s", "1e9", "--work-dir", str(tmp_path / "work"), *more,
    ])
    return worker_mod.Worker(ns)


class _Stop(BaseException):
    pass


def _raise_enospc(*a: object, **k: object) -> None:
    raise OSError(28, "No space left on device")


def test_end_survives_failing_steps_and_never_returns_to_its_latcher(tmp_path, monkeypatch):
    w = _inproc_worker(tmp_path, monkeypatch)
    outcomes: list[Any] = [RuntimeError("boom"), (False, "DELETE HTTP 500"), (True, None)]
    calls: list[str] = []

    def fake_end_rental(*a: object, **k: object) -> Any:
        calls.append("end_rental")
        r = outcomes.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    def fake_exit() -> None:
        calls.append("exit")
        raise _Stop  # stands in for os._exit: nothing after it may run

    monkeypatch.setattr(worker_mod, "log", _raise_enospc)  # every log line fails
    monkeypatch.setattr(w, "publish", _raise_enospc)  # and so does every status PUT
    monkeypatch.setattr(worker_mod, "end_rental", fake_end_rental)
    monkeypatch.setattr(worker_mod, "exit_process", fake_exit)
    monkeypatch.setattr(worker_mod, "END_RETRY_S", 0.01)
    with pytest.raises(_Stop):
        w.end("deadline reached")
    assert calls == ["end_rental", "end_rental", "end_rental", "exit"]
    assert w.end("again") is None  # a later caller returns at once
    assert calls[-1] == "exit"


def test_watchdog_outlives_exceptions(tmp_path, monkeypatch):
    w = _inproc_worker(tmp_path, monkeypatch)
    results: list[Any] = [OSError("expired broke"), "deadline reached", "deadline reached"]
    ends: list[str] = []
    ticks: list[float] = []

    def fake_expired() -> Any:
        r = results.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    def fake_end(reason: str) -> None:
        ends.append(reason)
        if len(ends) == 1:
            _raise_enospc()

    def fake_sleep(s: float) -> None:
        ticks.append(s)
        if len(ticks) == 3:
            raise _Stop

    monkeypatch.setattr(worker_mod, "log", _raise_enospc)
    monkeypatch.setattr(w, "expired", fake_expired)
    monkeypatch.setattr(w, "end", fake_end)
    monkeypatch.setattr(worker_mod.time, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        w._watchdog()
    assert ends == ["deadline reached", "deadline reached"]


@pytest.mark.parametrize("deadline", ["nan", "inf", "-1e300", "1e300", "-5"])
def test_expired_never_raises_and_a_non_finite_deadline_has_passed(tmp_path, monkeypatch,
                                                                   deadline):
    w = _inproc_worker(tmp_path, monkeypatch)
    w.deadline = worker_mod._finite_deadline(float(deadline))
    reason = w.expired()
    if deadline == "1e300":
        assert reason is None
    else:
        assert reason and reason.startswith("deadline reached")


def test_worker_retries_delivery_until_the_result_lands(tmp_path, server, boxes):
    server.put_fail = {"/res/t001/1.tar.gz": 1, "/res/t001/1.json": 1}
    server.put_json("/assign/m01.json", _assignment(server, 1))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)
    rec = ResultRecord.model_validate_json(server.blobs["/res/t001/1.json"])
    assert rec.exit_code == 0 and rec.self_check == "passed"
    assert [p for p, _ in server.puts if p.startswith("/res/")] == [
        "/res/t001/1.tar.gz", "/res/t001/1.json"]
    retrying = [s for s in server.statuses() if s.phase == "uploading" and s.error]
    assert retrying and all("retrying" in (s.error or "") for s in retrying)
    _wait(lambda: server.statuses()[-1].phase == "idle", 5, box)
    assert server.statuses()[-1].error is None
    done = json.loads((tmp_path / "work" / "done.json").read_text())
    assert done == ["t001/1"]
    assert sum(1 for c in box.uv_calls() if c.startswith("run ")) == 1


def test_worker_delivery_takes_fresh_urls_and_stops_when_taken_away(tmp_path, server, boxes):
    # The first JSON URL never works (say it expired); re-issuing the same run with a fresh one
    # rescues the delivery without running the task again.
    server.put_fail = {"/res/t001/1.json": 10**6, "/res/t002/1.json": 10**6}
    server.put_json("/assign/m01.json", _assignment(server, 1))
    box = _start(tmp_path, server)
    boxes.append(box)

    def uploading_with_error() -> bool:
        st = server.statuses()
        return bool(st) and st[-1].phase == "uploading" and bool(st[-1].error)

    _wait(uploading_with_error, 20, box)
    server.put_json("/assign/m01.json", _assignment(server, 2, json_path="/res/t001/1-fresh.json"))
    _wait(lambda: "/res/t001/1-fresh.json" in server.blobs, 20, box)
    ResultRecord.model_validate_json(server.blobs["/res/t001/1-fresh.json"])
    _wait(lambda: (tmp_path / "work" / "done.json").exists(), 5, box)
    # A delivery the loop takes away is abandoned and never recorded as done.
    server.put_json("/assign/m01.json", _assignment(server, 3, task_id="t002"))
    _wait(lambda: any(s.task_id == "t002" and s.phase == "uploading" and s.error
                      for s in server.statuses()), 20, box)
    server.put_json("/assign/m01.json", _assignment(server, 4, "idle"))
    _wait(lambda: server.statuses()[-1].phase == "idle" and server.statuses()[-1].seq_seen == 4,
          10, box)
    assert json.loads((tmp_path / "work" / "done.json").read_text()) == ["t001/1"]
    assert sum(1 for c in box.uv_calls() if c.startswith("run ")) == 2


def test_worker_reports_ending_when_it_cannot_end_its_rental(tmp_path, server, boxes):
    server.put_json("/assign/m01.json", _assignment(server, 1, "release"))
    box = _start(tmp_path, server, end_cmd=False, extra_env={"CONTAINER_API_KEY": ""})
    boxes.append(box)

    def ending_with_error() -> bool:
        s = server.statuses()
        return bool(s) and s[-1].phase == "ending" and "CONTAINER_API_KEY" in (s[-1].error or "")

    _wait(ending_with_error, 10, box)
    assert "released by the loop" in (server.statuses()[-1].error or "")
    assert box.proc.poll() is None, "it keeps trying (and heartbeating) rather than exiting"


def test_end_rental_deletes_own_instance_via_api(server):
    server.delete_responses = [(200, {"success": True})]
    ok, err = worker_mod.end_rental("4242", "k3y", base_url=server.base, delays=())
    assert ok and err is None
    [d] = server.deletes
    assert d["path"] == "/instances/4242/"
    assert d["auth"] == "Bearer k3y"
    assert json.loads(d["body"]) == {}


def test_end_rental_treats_no_such_instance_as_done(server):
    server.delete_responses = [(404, {"success": False, "error": "no_such_instance"})]
    assert worker_mod.end_rental("4242", "k3y", base_url=server.base, delays=()) == (True, None)


def test_end_rental_retries_then_reports_failure(server):
    server.delete_responses = [(429, {"success": False}), (500, {}), (200, {"success": True})]
    ok, _ = worker_mod.end_rental("4242", "k3y", base_url=server.base, delays=(0.01, 0.01))
    assert ok and len(server.deletes) == 3
    server.deletes.clear()
    server.delete_responses = [(404, {"success": False, "error": "not_found_elsewhere"})] * 3
    ok, err = worker_mod.end_rental("4242", "k3y", base_url=server.base, delays=(0.01, 0.01))
    assert not ok and err and "404" in err
    assert "k3y" not in err
    assert len(server.deletes) == 3


def test_end_rental_without_credentials_does_not_call_out():
    ok, err = worker_mod.end_rental(None, None, delays=())
    assert not ok and err and "CONTAINER_ID" in err


# -- RunPod and Salad (multi-provider fleet, Task 4) ----------------------------------------------

POD_KEY = "rpa_POD-SCOPED-KEY-not-for-tasks"


def _runpod_env(srv: Server) -> dict[str, str]:
    """A RunPod pod's environment: its id and its pod-scoped key (RunPod injects both), no Vast
    credentials, and the API pointed at the local server."""
    return {"CONTAINER_ID": "", "CONTAINER_API_KEY": "", "RUNPOD_POD_ID": "pod-7x3k",
            "RUNPOD_API_KEY": POD_KEY, "LAB_FLEET_RUNPOD_API": f"{srv.base}/v2"}


def test_runpod_end_deletes_own_pod(tmp_path, server, boxes):
    """A RunPod worker ends its own pod: one ``DELETE /v2/pods/<RUNPOD_POD_ID>`` with the
    pod-scoped ``RUNPOD_API_KEY`` as its Bearer (204 = deleted), then it exits 0."""
    server.delete_responses = [(204, {})]
    server.put_json("/assign/m01.json", _assignment(server, 1, "release"))
    box = _start(tmp_path, server, end_cmd=False, extra_env=_runpod_env(server),
                 extra_args=["--provider", "runpod"])
    boxes.append(box)
    assert box.proc.wait(20) == 0, box.log
    [d] = server.deletes
    assert d["path"] == "/v2/pods/pod-7x3k"
    assert d["auth"] == f"Bearer {POD_KEY}"
    assert server.statuses()[-1].phase == "ending"
    assert POD_KEY not in box.log


def test_end_rental_runpod_404_is_gone_and_errors_never_carry_the_key(server):
    server.delete_responses = [(404, {"error": "pod not found"})]
    assert worker_mod.end_rental("pod-1", POD_KEY, base_url=server.base, delays=(),
                                 provider="runpod") == (True, None)
    assert [d["path"] for d in server.deletes] == ["/pods/pod-1"]
    server.delete_responses = [(401, {"error": f"bad key {POD_KEY}"})] * 2
    ok, err = worker_mod.end_rental("pod-1", POD_KEY, base_url=server.base, delays=(0.01,),
                                    provider="runpod")
    assert not ok and err and "401" in err and POD_KEY not in err
    ok, err = worker_mod.end_rental(None, None, delays=(), provider="runpod")
    assert not ok and err and "RUNPOD_POD_ID" in err


def test_runpod_key_scrubbed_from_task_env(tmp_path, server, boxes):
    """The pod-scoped key, and the worker's test hooks, never reach a task's environment."""
    server.put_json("/assign/m01.json", _assignment(server, 1))
    hooks = {"LAB_FLEET_GPU_NAME_CMD": "echo NVIDIA L4",
             "LAB_FLEET_WORKER_LOCK": str(tmp_path / "lock")}
    box = _start(tmp_path, server, extra_env={**_runpod_env(server), **hooks},
                 extra_args=["--provider", "runpod"])
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 20, box)
    with tarfile.open(fileobj=io.BytesIO(server.blobs["/res/t001/1.tar.gz"])) as t:
        member = t.extractfile("env.json")
        assert member is not None
        env = json.loads(member.read())
    assert env["LAB_RUN_ID"] == RUN_ID
    assert env.get("RUNPOD_POD_ID") == "pod-7x3k"  # an id, not a credential
    for name in ("RUNPOD_API_KEY", "LAB_FLEET_RUNPOD_API", "LAB_FLEET_GPU_NAME_CMD",
                 "LAB_FLEET_WORKER_LOCK", "LAB_FLEET_END_CMD"):
        assert name not in env
    assert POD_KEY not in json.dumps(env)
    assert set(worker_mod.SCRUBBED_ENV) >= {"RUNPOD_API_KEY", "LAB_FLEET_RUNPOD_API",
                                            "LAB_FLEET_GPU_NAME_CMD", "LAB_FLEET_WORKER_LOCK"}


def test_status_reports_its_boot_timeline(tmp_path, server, boxes):
    """Where a box's boot goes (the vendor-salad workstream): every status carries ``boot``,
    the worker's start (Unix time) and the seconds from it to the end of each boot stage --
    the GPU read, the first assignment, the bundle, uv, ``uv sync`` -- each stage once, in
    order; and the container's own start (its PID 1's) when ``/proc`` can say it."""
    t0 = time.time()
    server.put_json("/assign/m01.json", _assignment(server, 1, "idle"))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: any(s.phase == "idle" for s in server.statuses()), 20, box)
    first = server.statuses()[0]
    assert first.boot is not None and set(first.boot) <= {"worker_start", "container_start",
                                                          "gpu"}
    boot = server.statuses()[-1].boot
    assert boot is not None
    assert t0 - 1 <= boot["worker_start"] <= time.time()
    stages = [boot[k] for k in ("gpu", "assignment", "bundle", "uv", "synced")]
    assert stages == sorted(stages) and stages[0] >= 0 and stages[-1] < 20
    if "container_start" in boot:
        assert boot["container_start"] <= boot["worker_start"]


def test_container_start_is_pid_1s_start_or_nothing(tmp_path):
    """PID 1's start time (clock ticks since the host booted, field 22 of ``/proc/1/stat``)
    against the host's uptime: the container's start as a Unix time. Unreadable, unparseable
    or implausible (in the future -- an ``/proc/uptime`` namespaced to the container -- or over
    a week old: not a container's PID 1) reads as ``None``."""
    hz = os.sysconf("SC_CLK_TCK")
    (tmp_path / "1").mkdir()

    def at(uptime: float, start_s: float, comm: str = "bash") -> float | None:
        (tmp_path / "uptime").write_text(f"{uptime} 1234.5\n")
        fields = ["S"] + ["0"] * 18 + [str(int(start_s * hz))] + ["0"] * 30
        (tmp_path / "1" / "stat").write_text(f"1 ({comm}) " + " ".join(fields) + "\n")
        return worker_mod.container_start_epoch(tmp_path, now=1_000_000.0)

    assert at(5000.0, 4900.0) == pytest.approx(1_000_000.0 - 100.0)
    assert at(5000.0, 4900.0, comm="a) b c") == pytest.approx(1_000_000.0 - 100.0)
    assert at(100.0, 4900.0) is None  # 4,800 s in the future
    assert at(9e6, 10.0) is None  # PID 1 of a host up for months
    (tmp_path / "uptime").write_text("garbage")
    assert worker_mod.container_start_epoch(tmp_path, now=1_000_000.0) is None
    assert worker_mod.container_start_epoch(tmp_path / "missing", now=1.0) is None


@pytest.mark.parametrize("cmd, want", [
    ("printf 'NVIDIA GeForce RTX 4090\\nNVIDIA GeForce RTX 4090\\n'", "NVIDIA GeForce RTX 4090"),
    ("exit 9", None),
    ("/nonexistent/nvidia-smi", None),
], ids=["two-gpus-first-line", "fails", "missing"])
def test_status_reports_gpu_name(tmp_path, server, boxes, cmd, want):
    """The status names the GPU the worker runs on, as ``nvidia-smi`` reads it (the first line:
    the first GPU) -- here through the test hook ``LAB_FLEET_GPU_NAME_CMD``. A read that fails
    leaves it unnamed, never a crash."""
    server.put_json("/assign/m01.json", _assignment(server, 1, "idle"))
    box = _start(tmp_path, server, extra_env={"LAB_FLEET_GPU_NAME_CMD": cmd})
    boxes.append(box)
    _wait(lambda: any(s.phase == "idle" for s in server.statuses()), 20, box)
    named = [s.gpu_name for s in server.statuses() if s.gpu_name is not None]
    assert set(named) == ({want} if want else set())
    assert server.statuses()[-1].gpu_name == want
    assert box.proc.poll() is None, box.log


def test_salad_end_exits_nonzero_without_a_call(tmp_path, server, boxes):
    """Nothing on a Salad box can end its billing: an ending worker publishes ``ending`` with
    its reason and exits non-zero (``NO_SELF_STOP_EXIT``, which its boot supervisor reads as
    "ended, do not restart"), calling nothing -- not even the test's end hook."""
    server.put_json("/assign/m01.json", _assignment(server, 1, "release"))
    box = _start(tmp_path, server, extra_args=["--provider", "salad"])
    boxes.append(box)
    assert box.proc.wait(20) == worker_mod.NO_SELF_STOP_EXIT != 0, box.log
    assert not server.deletes and not box.marker.exists()
    last = server.statuses()[-1]
    assert last.phase == "ending" and "released by the loop" in (last.error or "")


def test_runpod_without_its_key_exits_at_once(tmp_path, server, boxes):
    """No pod-scoped ``RUNPOD_API_KEY`` injected: nothing on the box can DELETE the pod, so the
    worker sends no DELETE and does not loop on it: it publishes ``ending`` with why and exits
    ``END_FAILED_EXIT`` (its supervisor then exits, and RunPod removes the pod)."""
    server.put_json("/assign/m01.json", _assignment(server, 1, "release"))
    box = _start(tmp_path, server, end_cmd=False,
                 extra_env={**_runpod_env(server), "RUNPOD_API_KEY": ""},
                 extra_args=["--provider", "runpod"])
    boxes.append(box)
    assert box.proc.wait(20) == worker_mod.END_FAILED_EXIT, box.log
    assert not server.deletes
    last = server.statuses()[-1]
    assert last.phase == "ending" and "RUNPOD_API_KEY" in (last.error or "")


def test_runpod_failed_delete_round_exits_for_runpod_to_remove_the_pod(
        tmp_path, server, monkeypatch):
    """Spec 7.5's second layer: a RunPod worker whose DELETE round fails (500 on every attempt
    of the retry schedule, ``END_DELAYS``) does not loop on it as Vast's does. It publishes
    ``ending`` with the error and exits ``END_FAILED_EXIT`` -- not 0 (a restart policy must
    never read it as success), not a crash code its supervisor would restart."""
    for k, v in _runpod_env(server).items():
        monkeypatch.setenv(k, v)
    w = _inproc_worker(tmp_path, monkeypatch, "--provider", "runpod")
    monkeypatch.setattr(worker_mod, "END_DELAYS", (0.01,) * len(worker_mod.END_DELAYS))
    monkeypatch.setattr(worker_mod, "END_RETRY_S", 3600.0)  # a second round would stall here
    published: list[tuple[str, str | None]] = []
    monkeypatch.setattr(w, "publish", lambda: published.append((w.phase, w.error)))
    codes: list[int] = []

    def fake_exit(code: int = 0) -> None:
        codes.append(code)
        raise _Stop  # stands in for os._exit: nothing after it may run

    monkeypatch.setattr(worker_mod, "exit_process", fake_exit)
    ended: list[BaseException] = []

    def run() -> None:
        try:
            w.end("deadline reached")
        except BaseException as e:  # noqa: BLE001
            ended.append(e)

    t = threading.Thread(target=run, daemon=True)  # a worker that loops must fail, not hang
    t.start()
    t.join(20)
    assert ended and isinstance(ended[0], _Stop), "the worker exits after one failed round"
    assert codes == [worker_mod.END_FAILED_EXIT]
    assert worker_mod.END_FAILED_EXIT not in (0, 1, worker_mod.NO_SELF_STOP_EXIT)
    assert len(server.deletes) == len(worker_mod.END_DELAYS) + 1
    assert {d["path"] for d in server.deletes} == {"/v2/pods/pod-7x3k"}
    phase, error = published[-1]
    assert phase == "ending" and "HTTP 500" in (error or "") and POD_KEY not in (error or "")


def test_worker_installs_uv_when_missing(tmp_path, monkeypatch):
    # A fake `curl` serves an "installer" that drops a uv into ~/.local/bin; no real network.
    home, fakebin = tmp_path / "home", tmp_path / "fakebin"
    home.mkdir()
    fakebin.mkdir()
    installer = '#!/bin/sh\nmkdir -p "$HOME/.local/bin"\nprintf "#!/bin/sh\\n" > "$HOME/.local/bin/uv"\nchmod +x "$HOME/.local/bin/uv"\n'  # noqa: E501
    (fakebin / "curl").write_text(f"#!/bin/sh\ncat <<'EOF'\n{installer}EOF\n")
    (fakebin / "curl").chmod(0o755)
    for tool in ("sh", "mkdir", "chmod", "cat"):
        real = shutil.which(tool)
        assert real
        (fakebin / tool).symlink_to(real)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fakebin))
    uv = worker_mod.ensure_uv(tmp_path / "work")
    assert uv == str(home / ".local" / "bin" / "uv")
    assert str(home / ".local" / "bin") in os.environ["PATH"].split(os.pathsep)


def _uv_tarball(path: Path, members: list[tuple[str, str, bytes]]) -> None:
    """members: (name, kind, data) where kind is "file" or "symlink" (data = link target)."""
    with tarfile.open(path, "w:gz") as tf:
        for name, kind, data in members:
            ti = tarfile.TarInfo(name)
            if kind == "symlink":
                ti.type = tarfile.SYMTYPE
                ti.linkname = data.decode()
                tf.addfile(ti)
            else:
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))


def _no_installer(monkeypatch, tmp_path, machine, members, *, pinned: bool = True):
    """No uv anywhere, installer runs are no-ops, the installer URL fails, the release URL
    serves a tarball built from ``members`` -- whose digest is the pinned one for every triple
    (``pinned``) or not. Returns the list of requested URLs."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(worker_mod.shutil, "which", lambda *_a, **_k: None)
    monkeypatch.setattr(worker_mod.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(worker_mod.platform, "machine", lambda: machine)
    monkeypatch.setenv("PATH", "/usr/bin")
    urls: list[str] = []
    built = tmp_path / "served-uv.tar.gz"
    _uv_tarball(built, members)
    body = built.read_bytes()
    if pinned:
        digest = hashlib.sha256(body).hexdigest()
        monkeypatch.setattr(worker_mod, "UV_RELEASE_SHA256",
                            {t: digest for t in set(worker_mod.UV_RELEASE_TRIPLES.values())})

    def fake_get(url, dest, delays=()):
        urls.append(url)
        if url == worker_mod.UV_INSTALLER:
            return "HTTP 404"
        Path(dest).write_bytes(body)
        return None

    monkeypatch.setattr(worker_mod, "get_to_file", fake_get)
    return urls


@pytest.mark.parametrize(
    ("machine", "triple"),
    [("x86_64", "x86_64-unknown-linux-gnu"), ("amd64", "x86_64-unknown-linux-gnu"),
     ("aarch64", "aarch64-unknown-linux-gnu"), ("arm64", "aarch64-unknown-linux-gnu")],
)
def test_ensure_uv_falls_back_to_release_tarball(tmp_path, monkeypatch, machine, triple):
    urls = _no_installer(monkeypatch, tmp_path, machine, [
        (f"uv-{triple}/uv", "file", b"#!/bin/sh\necho uv\n"),
        (f"uv-{triple}/uvx", "file", b"#!/bin/sh\necho uvx\n"),
    ])
    work = tmp_path / "work"
    uv = worker_mod.ensure_uv(work)
    assert uv == str(work / "uv-bin" / "uv")
    assert os.access(uv, os.X_OK)
    assert (work / "uv-bin" / "uv").read_text() == "#!/bin/sh\necho uv\n"
    assert not (work / "uv-bin" / "uvx").exists()
    assert os.environ["PATH"].split(os.pathsep)[0] == str(work / "uv-bin")
    assert urls[-1].endswith(f"uv-{triple}.tar.gz")
    assert urls[-1].startswith(
        f"https://github.com/astral-sh/uv/releases/download/{worker_mod.UV_VERSION}/")


def test_uv_is_pinned_and_its_tarball_checked(tmp_path, monkeypatch, capsys):
    """Review M-4: both ways to install uv name one version -- the installer's URL and the
    release tarball's (never ``latest``) -- and the tarball must hash to astral's published
    sha256 for that version, pinned in the worker (read from the ``.sha256`` beside each file
    and checked against the file when the pin was taken). One that does not is never extracted:
    no uv, a log line."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", worker_mod.UV_VERSION)
    assert worker_mod.UV_INSTALLER == f"https://astral.sh/uv/{worker_mod.UV_VERSION}/install.sh"
    assert "latest" not in worker_mod.UV_RELEASE_BASE
    assert worker_mod.UV_RELEASE_BASE.endswith(f"/releases/download/{worker_mod.UV_VERSION}")
    assert set(worker_mod.UV_RELEASE_SHA256) == set(worker_mod.UV_RELEASE_TRIPLES.values())
    assert all(re.fullmatch(r"[0-9a-f]{64}", d) for d in worker_mod.UV_RELEASE_SHA256.values())
    _no_installer(monkeypatch, tmp_path, "x86_64", [
        ("uv-x86_64-unknown-linux-gnu/uv", "file", b"#!/bin/sh\necho not astral's\n")],
        pinned=False)
    work = tmp_path / "work"
    assert worker_mod.ensure_uv(work) is None
    assert not (work / "uv-bin" / "uv").exists()
    assert "sha256" in capsys.readouterr().out  # the worker logs to stdout (its log file)


@pytest.mark.parametrize(
    "members",
    [
        [("uv-x86_64-unknown-linux-gnu/uv", "symlink", b"/bin/sh")],
        [("../uv", "file", b"#!/bin/sh\n")],
        [("/abs/uv", "file", b"#!/bin/sh\n")],
        [("uv-x86_64-unknown-linux-gnu/uvx", "file", b"#!/bin/sh\n")],
    ],
)
def test_ensure_uv_release_tarball_refuses_unsafe_members(tmp_path, monkeypatch, members):
    _no_installer(monkeypatch, tmp_path, "x86_64", members)
    work = tmp_path / "work"
    assert worker_mod.ensure_uv(work) is None
    assert not (work / "uv-bin" / "uv").exists()
    assert not (tmp_path / "uv").exists() and not Path("/abs/uv").exists()
    assert not (work / "uv").exists()


@pytest.mark.parametrize("fetchers", [(), ("wget",), ("curl",)], ids=["none", "wget", "curl"])
def test_ensure_uv_runs_the_installer_only_with_curl_or_wget(tmp_path, monkeypatch, fetchers):
    """The official installer downloads uv with curl or wget, so on a box with neither (the
    CUDA base images, once apt has given them python3) fetching and running it only costs time
    -- measured 9.5-10.3 s against 2.4-2.7 s for the release tarball alone, in docker -- and
    the worker goes straight to the tarball. With either one it is tried first, as before."""
    urls = _no_installer(monkeypatch, tmp_path, "x86_64", [
        ("uv-x86_64-unknown-linux-gnu/uv", "file", b"#!/bin/sh\necho uv\n")])
    monkeypatch.setattr(worker_mod.shutil, "which",
                        lambda name, *_a, **_k: f"/usr/bin/{name}" if name in fetchers else None)
    ran: list[list[str]] = []
    monkeypatch.setattr(worker_mod.subprocess, "run", lambda args, **_k: ran.append(list(args)))
    work = tmp_path / "work"
    assert worker_mod.ensure_uv(work) == str(work / "uv-bin" / "uv")
    assert urls[-1].endswith("uv-x86_64-unknown-linux-gnu.tar.gz")
    curl_piped = any("curl" in " ".join(a) for a in ran)
    if not fetchers:
        assert ran == [] and worker_mod.UV_INSTALLER not in urls
    else:  # tried: piped from curl, then (no uv yet) fetched by urllib (here a 404)
        assert curl_piped == ("curl" in fetchers)
        assert worker_mod.UV_INSTALLER in urls


def test_ensure_uv_unknown_arch_skips_release(tmp_path, monkeypatch):
    urls = _no_installer(monkeypatch, tmp_path, "riscv64", [])
    assert worker_mod.ensure_uv(tmp_path / "work") is None
    assert all("releases" not in u for u in urls)


def test_parse_time_accepts_the_wire_format_on_python310_rules():
    # Pydantic writes "Z" and up to 6 fraction digits; 3.10's fromisoformat takes neither.
    t = datetime(2026, 12, 17, 12, 0, 0, 120000, tzinfo=timezone.utc)
    assert worker_mod.parse_time("2026-12-17T12:00:00.12Z") == t.timestamp()
    assert worker_mod.parse_time("2026-12-17T12:00:00Z") == t.replace(microsecond=0).timestamp()
    assert worker_mod.parse_time("2026-12-17T13:00:00+01:00") == (
        t.replace(microsecond=0).timestamp()
    )


# Names that exist only from Python 3.11 on; the devel image runs the worker on 3.10.
_PY311_ONLY = {"tomllib", "UTC", "StrEnum", "Self", "TaskGroup", "ExceptionGroup", "file_digest",
               "LiteralString", "Never", "NotRequired", "Required", "assert_never", "TypeVarTuple",
               "reveal_type", "Unpack"}


def test_worker_is_stdlib_only():
    src = WORKER.read_text()
    tree = ast.parse(src, feature_version=(3, 10))  # 3.10 syntax: the cuda devel image's python
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports: worker.py runs as a lone file"
            imported.add((node.module or "").split(".")[0])
    assert imported, "the scan found the imports"
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported - set(
        sys.stdlib_module_names)
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert not (names & _PY311_ONLY), names & _PY311_ONLY
    assert "asyncio" not in imported


def _presigned(key: str) -> str:
    return (
        f"https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com/lab-artifacts/{key}"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=0123456789abcdef0123456789abcdef%2F20261217%2Fauto%2Fs3%2Faws4_request"
        "&X-Amz-Date=20261217T120000Z&X-Amz-Expires=604800&X-Amz-SignedHeaders=host"
        "&X-Amz-Signature=" + "9f" * 32
    )


def test_onstart_under_size_limit_and_has_no_secret_shapes():
    urls = [_presigned(f"fleet/{RUN_ID}/{k}") for k in ("worker.py", "assign/m01.json",
                                                        "status/m01.json")]
    args = worker_args(machine_key="m01", assign_url=urls[1], status_url=urls[2],
                       deadline_epoch=1797000000.0, deadman_s=600, run_id=RUN_ID)
    script = build_onstart(urls[0], args)
    assert len(script.encode()) <= MAX_ONSTART_CHARS, len(script)
    # final review: the budget stays well inside Vast's 16 KB onstart limit
    assert 3500 < MAX_ONSTART_CHARS <= 0.75 * 16 * 1024
    assert script.startswith("#!/bin/sh\n")
    for needle in ("curl", "wget", "python3", "nohup", "/var/log/lab-worker.log"):
        assert needle in script
    # Nothing secret-shaped outside the pre-signed URLs themselves (scoped, short-lived).
    rest = script
    for u in urls:
        assert u in script
        rest = rest.replace(u, "")
    assert "X-Amz" not in rest
    # The last resort *names* the per-instance key; no key value is ever in the script. (The
    # ledger's `mask_text` is a name/entropy deny-list and masks the references themselves, so
    # the check is on values.)
    assert re.findall(r"\$?CONTAINER_API_KEY\S*", rest) == ['$CONTAINER_API_KEY"']
    assert re.findall(r"Bearer \S+", rest) == ['Bearer $CONTAINER_API_KEY"']
    assert set(re.findall(r"https?://[^\s\"']+", rest)) == {
        "https://console.vast.ai/api/v0/instances/$CONTAINER_ID/"}
    assert not re.search(r"(?:AKIA|ASIA)[0-9A-Z]{16}", rest)
    assert not re.search(r"[A-Za-z0-9+/=]{32,}", rest), "no long credential-like runs"
    for shape in ("aws_secret", "VAST_API_KEY", "vast_api_key", "AWS_", "vast_api"):
        assert shape not in rest
    # A real POSIX sh parses it.
    assert subprocess.run(["sh", "-n"], input=script.encode()).returncode == 0
    with pytest.raises(ValueError):
        build_onstart("ftp://nope", args)
    with pytest.raises(ValueError, match="over the 12,000 budget"):
        build_onstart(urls[0], args + ["--pad", "x" * MAX_ONSTART_CHARS])


def test_worker_args_round_trip_through_the_workers_parser():
    args = worker_args(machine_key="m07", assign_url="https://a.test/x?q=1&r=2",
                       status_url="https://s.test/y?q=1", deadline_epoch=1797000000.5,
                       deadman_s=600, run_id=RUN_ID)
    ns = worker_mod.parse_args(args)
    assert ns.machine_key == "m07"
    assert ns.assign_url == "https://a.test/x?q=1&r=2"
    assert ns.status_url == "https://s.test/y?q=1"
    assert ns.deadline_epoch == 1797000000.5
    assert ns.deadman_s == 600
    assert ns.run_id == RUN_ID


def test_onstart_fetches_and_starts_the_worker(tmp_path, server):
    # Run the generated script for real under sh with fake curl/python3 that record their argv;
    # the fetch goes through the local server via the python3 fallback.
    server.blobs["/worker.py"] = b"import sys; open(sys.argv[1], 'w').write(' '.join(sys.argv))\n"
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "curl").write_text("#!/bin/sh\nexit 7\n")
    (fakebin / "wget").write_text("#!/bin/sh\nexit 8\n")
    (fakebin / "python3").write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")
    for f in ("curl", "wget", "python3"):
        (fakebin / f).chmod(0o755)
    out = tmp_path / "ran.txt"
    script = build_onstart(server.url("/worker.py"), [str(out), "--x", "a&b"],
                           deadline_epoch=time.time() + 3600,
                           worker_path=str(tmp_path / "w.py"), log_path=str(tmp_path / "w.log"))
    env = {"PATH": f"{fakebin}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(tmp_path)}
    subprocess.run(["sh", "-c", script], env=env, check=True, timeout=30)
    _wait(out.exists, 10)
    assert out.read_text().split()[2:] == ["--x", "a&b"]
    assert re.search(r"lab-fleet", (tmp_path / "w.log").read_text())


def test_onstart_refuses_without_a_deadline():
    with pytest.raises(ValueError, match="deadline"):
        build_onstart("https://x.test/w?s=1", ["--machine-key", "m01"])
    with pytest.raises(ValueError, match="deadline"):
        build_onstart("https://x.test/w?s=1", [], deadline_epoch=float("nan"))


FAKE_CURL = """#!/bin/sh
printf '%s\\n' --CALL-- "$@" >> "$REC"
o=""; del=""; prev=""
for a in "$@"; do
  [ "$prev" = -o ] && o=$a
  [ "$a" = DELETE ] && del=1
  prev=$a
done
if [ -n "$del" ]; then
  cat >> "$REC.stdin"
  n=$(cat "$REC.n" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$REC.n"
  if [ "$n" -le "${FAIL_FIRST:-0}" ]; then
    printf '{"success": false, "error": "rate_limited"}' > "$o"
  else
    printf '{"success": true}' > "$o"
  fi
  printf 200; exit 0
fi
[ -n "$FETCH_OK" ] || exit 22
[ -n "$o" ] && { echo 'import sys; sys.exit(3)' > "$o"; exit 0; }
exit 22
"""
FAKE_WGET = """#!/bin/sh
printf '%s\\n' --CALL-- "$@" >> "$WREC"
exit 8
"""


def _calls(rec: Path) -> list[list[str]]:
    """The argv of each recorded invocation."""
    if not rec.exists():
        return []
    out: list[list[str]] = []
    for line in rec.read_text().split("\n"):
        if line == "--CALL--":
            out.append([])
        elif out:
            out[-1].append(line)
    return [c[:-1] if c and c[-1] == "" else c for c in out]


def _running(needle: str) -> list[int]:
    """Live processes whose command line mentions ``needle`` (a zombie's cmdline is empty)."""
    pids = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if needle.encode() in (d / "cmdline").read_bytes():
                    pids.append(int(d.name))
            except OSError:
                continue
    return pids


@pytest.mark.parametrize("case", ["fetch-never-succeeds", "no-python3",
                                  "fetch-fails-until-deadline", "first-delete-not-success"])
def test_onstart_last_resort_ends_the_rental_past_the_deadline(tmp_path, case):
    """Past the boot deadline with no worker running, the shell ends the rental itself — and
    only a 200 that says ``success: true`` (or a 404 ``no_such_instance``) counts as ended."""
    fakebin, rec, wrec = tmp_path / "bin", tmp_path / "curl.rec", tmp_path / "wget.rec"
    fakebin.mkdir()
    # Only fakes and plain tools on PATH: the DELETE below must never reach a real curl/Vast.
    for tool in ("sh", "date", "sleep", "nohup", "cat", "grep"):
        real = shutil.which(tool)
        assert real
        if not (tool == "sleep" and case == "first-delete-not-success"):
            (fakebin / tool).symlink_to(real)
    if case == "first-delete-not-success":  # skip the 30 s between DELETE rounds
        (fakebin / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (fakebin / "curl").write_text(FAKE_CURL)
    (fakebin / "wget").write_text(FAKE_WGET)
    if case != "no-python3":  # python3 present but its urllib fetch fails too
        (fakebin / "python3").write_text("#!/bin/sh\nexit 1\n")
    for f in fakebin.iterdir():
        if not f.is_symlink():
            f.chmod(0o755)
    path = str(fakebin)
    assert shutil.which("curl", path=path) == str(fakebin / "curl")
    deadline = time.time() + (2 if case == "fetch-fails-until-deadline" else -10)
    script = build_onstart("https://worker.fake.test/w.py?sig=1", ["--x"],
                           deadline_epoch=deadline, worker_path=str(tmp_path / "w.py"),
                           log_path=str(tmp_path / "w.log"))
    env = {"PATH": path, "HOME": str(tmp_path), "REC": str(rec), "WREC": str(wrec),
           "CONTAINER_ID": "4242", "CONTAINER_API_KEY": "instance-key-from-env"}
    if case == "no-python3":
        env["FETCH_OK"] = "1"
    if case == "first-delete-not-success":
        env["FAIL_FIRST"] = "1"
    supervisor = str(tmp_path / "w-supervisor.sh")
    try:
        subprocess.run(["sh", "-c", script], env=env, check=True, timeout=30)

        def deletes() -> list[list[str]]:
            return [c for c in _calls(rec) if "DELETE" in c]

        if case == "fetch-fails-until-deadline":
            time.sleep(1)
            assert not deletes(), "nothing is ended before the deadline"
        _wait(lambda: deletes() and not _running(supervisor), 15)  # it ended, then it exited
    finally:
        for pid in _running(supervisor):
            os.kill(pid, signal.SIGKILL)

    want = 2 if case == "first-delete-not-success" else 1  # a 200 with success:false retries
    assert len(deletes()) == want
    for argv in deletes():
        assert argv[argv.index("DELETE") - 1] == "-X"
        assert argv[argv.index("-H") + 1] == "@-"  # the header comes from stdin...
        assert not any("instance-key-from-env" in a for a in argv)  # ...so the key is off argv
        assert argv[argv.index("-m") + 1] == "120"
        assert "https://console.vast.ai/api/v0/instances/4242/" in argv
        assert argv[argv.index("-d") + 1] == "{}"
    # The key reached curl on stdin, expanded from the env at run time.
    assert (rec.parent / "curl.rec.stdin").read_text() == (
        "Authorization: Bearer instance-key-from-env\n" * want)
    for argv in [c for c in _calls(rec) if "DELETE" not in c]:  # the worker fetch is bounded
        assert argv[argv.index("-m") + 1] == "120"
    wget_calls = _calls(wrec)
    if case != "no-python3":  # there the curl fetch succeeds, so wget never runs
        assert wget_calls, "wget was tried as the fallback"
    for argv in wget_calls:
        assert argv[argv.index("-T") + 1] == "60" and argv[argv.index("-t") + 1] == "1"
    if case == "first-delete-not-success":
        assert any("--method=DELETE" in c for c in wget_calls)
    assert "ending the rental" in (tmp_path / "w.log").read_text()


# ------------------------------------------- RunPod's and Salad's boot (multi-provider Task 4)

FAKE_WORKER = """import os, sys, time
with open(os.environ["STARTS"], "a") as f:
    f.write(f"{os.getpid()}\\n")
while not os.path.exists(os.environ["STOP"]):
    time.sleep(0.05)
"""


# Records each wait instead of waiting ($SLEEPS). A boot script that loops where it must not
# is killed at its 50th wait (its parent: the supervisor) rather than spinning to the timeout.
FAKE_SLEEP = """#!/bin/sh
echo "$1" >> "$SLEEPS"
[ "$(grep -c . "$SLEEPS")" -lt 50 ] || kill -9 "$PPID"
"""


def _boot_bin(tmp: Path, *, curl: str = "#!/bin/sh\nexit 7\n",
              python3: str | None = None, sleep: str | None = None) -> Path:
    """A PATH of fakes and plain tools only: curl and wget fail (a fetch goes through python3's
    urllib to the local server), so nothing a boot script runs can reach a real API. ``sleep``:
    a fake ``sleep`` (:data:`FAKE_SLEEP`) instead of the real one."""
    fakebin = tmp / "bin"
    fakebin.mkdir()
    for tool in ("sh", "bash", "date", "cat", "grep", "flock", "mkdir", "rm",
                 *(() if sleep else ("sleep",))):
        real = shutil.which(tool)
        assert real, tool
        (fakebin / tool).symlink_to(real)
    if sleep:
        (fakebin / "sleep").write_text(sleep)
    (fakebin / "curl").write_text(curl)
    (fakebin / "wget").write_text("#!/bin/sh\nexit 8\n")
    (fakebin / "python3").write_text(python3 or f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")
    for f in fakebin.iterdir():
        if not f.is_symlink():
            f.chmod(0o755)
    return fakebin


def _count(p: Path) -> int:
    return p.read_text().count("\n") if p.exists() else 0


@pytest.mark.skipif(not (shutil.which("flock") and shutil.which("bash")),
                    reason="needs flock and bash")
@pytest.mark.parametrize("provider", ["runpod", "salad"])
def test_boot_rerun_starts_no_second_worker(tmp_path, server, provider):
    """Spec 7.5: a re-run bootstrap double-runs nothing. RunPod's and Salad's boot script is
    the container's main process: it takes ``flock`` on the worker lock and runs its supervisor
    in the foreground. Run again while that worker lives, it waits on it instead of starting
    another, then exits 1 -- it has started nothing."""
    server.blobs["/worker.py"] = FAKE_WORKER.encode()
    fakebin = _boot_bin(tmp_path)
    starts, stop, lock = tmp_path / "starts", tmp_path / "stop", tmp_path / "worker.lock"
    args = worker_args(machine_key="m01", assign_url=server.url("/a"),
                       status_url=server.url("/s"), deadline_epoch=time.time() + 3600,
                       deadman_s=600, run_id=RUN_ID)
    boot = boot_mod.payload_for(
        provider, worker_url=server.url("/worker.py"), worker_args=args,
        fetch_url=server.url("/boot.sh") if provider == "salad" else None,
        worker_path=str(tmp_path / "w.py"), log_path=str(tmp_path / "w.log"))
    env = {"PATH": str(fakebin), "HOME": str(tmp_path), "STARTS": str(starts),
           "STOP": str(stop), "LAB_FLEET_WORKER_LOCK": str(lock)}
    procs: list[subprocess.Popen[bytes]] = []
    try:
        first = subprocess.Popen([str(fakebin / "bash"), "-c", boot.script], env=env,
                                 stdin=subprocess.DEVNULL)
        procs.append(first)
        _wait(lambda: _count(starts) == 1, 20)
        second = subprocess.Popen([str(fakebin / "bash"), "-c", boot.script], env=env,
                                  stdin=subprocess.DEVNULL)
        procs.append(second)
        _wait(lambda: "waiting" in (tmp_path / "w.log").read_text(), 10)
        time.sleep(0.5)
        assert second.poll() is None, "the second run waits on the first worker"
        assert first.poll() is None, "the first runs in the foreground, for the worker's life"
        assert _count(starts) == 1
        stop.touch()  # the first worker ends
        first_rc = first.wait(20)
        assert second.wait(20) == 1
    finally:
        stop.touch()
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait(5)
    assert _count(starts) == 1, "the second run never started a worker"
    # RunPod's worker exits 0 once its pod is ended; on Salad the box always ends non-zero
    assert first_rc == (0 if provider == "runpod" else 1)


FAKE_RUNPOD_CURL = """#!/bin/sh
printf '%s\\n' --CALL-- "$@" >> "$REC"
for a in "$@"; do
  if [ "$a" = DELETE ]; then cat >> "$REC.stdin"; printf '%s' "${DELETE_CODE:-204}"; exit 0; fi
done
exit 22
"""


@pytest.mark.parametrize("provider", ["runpod", "salad"])
def test_boot_last_resort_per_provider(tmp_path, provider):
    """Past the deadline with no worker running (the fetch never succeeds): RunPod's supervisor
    DELETEs its own pod with the pod-scoped key -- read from stdin, never on argv -- and stops
    at 204; Salad's has nothing to call and exits non-zero."""
    rec = tmp_path / "curl.rec"
    fakebin = _boot_bin(tmp_path, curl=FAKE_RUNPOD_CURL, python3="#!/bin/sh\nexit 1\n")
    boot = boot_mod.payload_for(
        provider, worker_url="https://worker.fake.test/w.py?sig=1",
        worker_args=["--deadline-epoch", repr(time.time() - 10)],
        fetch_url="https://r2.fake.test/boot.sh?sig=1" if provider == "salad" else None,
        worker_path=str(tmp_path / "w.py"), log_path=str(tmp_path / "w.log"))
    env = {"PATH": str(fakebin), "HOME": str(tmp_path), "REC": str(rec),
           "RUNPOD_POD_ID": "pod-7x3k", "RUNPOD_API_KEY": POD_KEY,
           "LAB_FLEET_RUNPOD_API": "https://runpod.fake.test/v2",
           "LAB_FLEET_WORKER_LOCK": str(tmp_path / "lock")}
    rc = subprocess.run([str(fakebin / "bash"), "-c", boot.script], env=env,
                        stdin=subprocess.DEVNULL, timeout=60).returncode
    deletes = [c for c in _calls(rec) if "DELETE" in c]
    if provider == "runpod":
        assert rc == 0
        [argv] = deletes
        assert argv[argv.index("DELETE") - 1] == "-X"
        assert "https://runpod.fake.test/v2/pods/pod-7x3k" in argv
        assert argv[argv.index("-H") + 1] == "@-"
        assert not any(POD_KEY in a for a in argv)
        assert (tmp_path / "curl.rec.stdin").read_text() == f"Authorization: Bearer {POD_KEY}\n"
        assert "ending the pod" in (tmp_path / "w.log").read_text()
    else:
        assert rc == 1 and not deletes
        assert "Salad cannot end its own billing" in (tmp_path / "w.log").read_text()


@pytest.mark.parametrize("case", ["delete-fails", "no-key", "no-pod-id"])
def test_runpod_last_resort_gives_up_and_exits_nonzero(tmp_path, case):
    """RunPod's ``bye`` is bounded (spec 7.5: exit is a layer of its own -- RunPod removes a pod
    whose main process exits): DELETE answering 500 every time, it tries six times on a 2-30 s
    backoff and exits 1. Without the pod-scoped key or the pod id nothing can DELETE the pod --
    and ``DELETE .../pods/`` must never read a 404 as "ended" -- so it exits 1 at once."""
    rec, sleeps = tmp_path / "curl.rec", tmp_path / "sleeps"
    fakebin = _boot_bin(tmp_path, curl=FAKE_RUNPOD_CURL, python3="#!/bin/sh\nexit 1\n",
                        sleep=FAKE_SLEEP)
    boot = boot_mod.payload_for(
        "runpod", worker_url="https://worker.fake.test/w.py?sig=1",
        worker_args=["--deadline-epoch", repr(time.time() - 10)], fetch_url=None,
        worker_path=str(tmp_path / "w.py"), log_path=str(tmp_path / "w.log"))
    env = {"PATH": str(fakebin), "HOME": str(tmp_path), "REC": str(rec), "SLEEPS": str(sleeps),
           "DELETE_CODE": "404" if case == "no-pod-id" else "500",
           "RUNPOD_POD_ID": "" if case == "no-pod-id" else "pod-7x3k",
           "RUNPOD_API_KEY": "" if case == "no-key" else POD_KEY,
           "LAB_FLEET_RUNPOD_API": "https://runpod.fake.test/v2",
           "LAB_FLEET_WORKER_LOCK": str(tmp_path / "lock")}
    rc = subprocess.run([str(fakebin / "bash"), "-c", boot.script], env=env,
                        stdin=subprocess.DEVNULL, timeout=60).returncode
    deletes = [c for c in _calls(rec) if "DELETE" in c]
    log = (tmp_path / "w.log").read_text()
    assert rc == 1, log
    if case == "delete-fails":
        assert len(deletes) == 6
        assert all("https://runpod.fake.test/v2/pods/pod-7x3k" in c for c in deletes)
        assert sleeps.read_text().split() == ["2", "4", "8", "16", "30"]
        assert "could not delete the pod" in log
    else:
        assert not deletes and not sleeps.exists()
        assert "not in the environment" in log


FAKE_EXITING_WORKER = """import os, sys
with open(os.environ["STARTS"], "a") as f:
    f.write(f"{os.getpid()}\\n")
n = open(os.environ["STARTS"]).read().count("\\n")
codes = os.environ["CODES"].split(",")
sys.exit(int(codes[min(n, len(codes)) - 1]))
"""


@pytest.mark.parametrize("first_exit, want_rc, want_starts", [
    ("END_FAILED_EXIT", 1, 1),
    ("1", 0, 2),
], ids=["delete-failed-exits", "crash-restarts"])
def test_runpod_supervisor_exits_when_the_worker_could_not_delete_its_pod(
        tmp_path, server, first_exit, want_rc, want_starts):
    """A RunPod worker whose DELETE round failed exits ``END_FAILED_EXIT``; its supervisor then
    exits non-zero at once -- no restart, no DELETE of its own -- so the pod's main process ends
    and RunPod removes the pod. Any other non-zero exit is still a crash it restarts, and the
    worker's 0 (its pod deleted) still ends the box cleanly."""
    code = worker_mod.END_FAILED_EXIT if first_exit == "END_FAILED_EXIT" else int(first_exit)
    server.blobs["/worker.py"] = FAKE_EXITING_WORKER.encode()
    rec, sleeps, starts = tmp_path / "curl.rec", tmp_path / "sleeps", tmp_path / "starts"
    fakebin = _boot_bin(tmp_path, curl=FAKE_RUNPOD_CURL, sleep=FAKE_SLEEP)
    args = worker_args(machine_key="m01", assign_url=server.url("/a"),
                       status_url=server.url("/s"), deadline_epoch=time.time() + 3600,
                       deadman_s=600, run_id=RUN_ID)
    boot = boot_mod.payload_for(
        "runpod", worker_url=server.url("/worker.py"), worker_args=args, fetch_url=None,
        worker_path=str(tmp_path / "w.py"), log_path=str(tmp_path / "w.log"))
    env = {"PATH": str(fakebin), "HOME": str(tmp_path), "REC": str(rec), "SLEEPS": str(sleeps),
           "STARTS": str(starts), "CODES": f"{code},0",
           "RUNPOD_POD_ID": "pod-7x3k", "RUNPOD_API_KEY": POD_KEY,
           "LAB_FLEET_RUNPOD_API": "https://runpod.fake.test/v2",
           "LAB_FLEET_WORKER_LOCK": str(tmp_path / "lock")}
    rc = subprocess.run([str(fakebin / "bash"), "-c", boot.script], env=env,
                        stdin=subprocess.DEVNULL, timeout=60).returncode
    log = (tmp_path / "w.log").read_text()
    assert rc == want_rc, log
    assert _count(starts) == want_starts, log
    assert not [c for c in _calls(rec) if "DELETE" in c]
    if want_starts == 1:
        assert "could not delete its pod" in log


def test_salad_command_fetches_and_runs_the_boot_script(tmp_path, server):
    """Salad's command fetches the full boot script through its pre-signed GET (here by the
    python3 fallback: curl and wget fail) and runs it; every element fits Salad's 1,000."""
    out = tmp_path / "ran"
    server.blobs["/boot.sh"] = f'echo "booted $0" > {out}\n'.encode()
    fakebin = _boot_bin(tmp_path)
    cmd = boot_mod.salad_command(server.url("/boot.sh"))
    assert cmd[:2] == ["bash", "-c"] and cmd[3:] == [boot_mod.SALAD_ARGV0, server.url("/boot.sh")]
    assert all(len(e.encode()) <= boot_mod.MAX_BOOT_BYTES["salad"] for e in cmd)
    subprocess.run([str(fakebin / "bash"), *cmd[1:]],
                   env={"PATH": str(fakebin), "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
                   stdin=subprocess.DEVNULL, check=True, timeout=30)
    assert out.read_text().startswith(f"booted {tmp_path}/lab-fleet-boot.")
    with pytest.raises(ValueError):
        boot_mod.salad_command("ftp://nope")
    with pytest.raises(ValueError, match="1,000"):
        boot_mod.salad_command("https://r2.fake.test/b?" + "x" * 1000)


# ------------------------------------------- the in-task rate (Task 9 live finding)


def _metric_line(f: Any, value: float, step: int, wall_time: float | None = None) -> None:
    row: dict[str, Any] = {"name": "modmults", "value": value, "step": step}
    if wall_time is not None:
        row["wall_time"] = wall_time
    f.write(json.dumps(row) + "\n")
    f.flush()


def test_metric_tail_rate_from_undated_lines_read_in_batches(tmp_path, monkeypatch):
    """An entrypoint that logs no ``wall_time`` (modmult writes a line every 5 s) is read every
    heartbeat (15 s), several lines at a time. The rate must be the true one: the first point is
    the value *at* the first read (its latest line), not its earliest line dated at the read --
    which counted the lines read with it as work done in no time and read 1.67x high here
    (live, Task 9: a Q RTX 6000's provisional rate 1.56x its kernel's, which ranked it over a
    faster RTX 4070 at a quarter of the price)."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(worker_mod.time, "time", lambda: clock["t"])
    path = tmp_path / "metrics.jsonl"
    tail = worker_mod.MetricTail(path, "modmults")
    rate = 1e8  # modmults/s, steady
    with path.open("a") as f:
        step = 0
        for read_at in (1015.0, 1030.0, 1045.0):
            # the lines written since the last read, every 5 s, then the heartbeat reads them
            while 1000.0 + 5.0 * (step + 1) <= read_at:
                step += 1
                _metric_line(f, rate * 5.0 * step, step)
            clock["t"] = read_at
            value, got = tail.poll()
            assert value == rate * (read_at - 1000.0)
            if read_at == 1015.0:
                assert got is None  # one read: no interval yet
            else:
                assert got == pytest.approx(rate), (read_at, got / rate)


def test_metric_tail_dated_lines_keep_their_own_times(tmp_path, monkeypatch):
    """Lines carrying ``wall_time`` (``lab.experiment.log_metric`` writes it) are rated by their
    own times, however late they are read: the first point is the first line."""
    monkeypatch.setattr(worker_mod.time, "time", lambda: 5000.0)  # never used for dated lines
    path = tmp_path / "metrics.jsonl"
    tail = worker_mod.MetricTail(path, "modmults")
    with path.open("a") as f:
        for i in range(1, 4):
            _metric_line(f, 2e8 * 5.0 * i, i, wall_time=1000.0 + 5.0 * i)
    value, got = tail.poll()
    assert value == 3e9 and got == pytest.approx(2e8)


# -- live runs (spec 3.3-3.5): LAB_LIVE_IN down, LAB_LIVE_OUT up ---------------------------------

STATE = "/live/state.json"
LIVE_POLL_S = 1.0  # the spec's minimum: the file check runs every 0.5 s, the state GET every 1 s


def _outbox_path(task_id: str = "t001", attempt: int = 1) -> str:
    return f"/live/out/{task_id}/{attempt}.json"


def _state(version: int) -> str:
    """``fleet/<run>/live/state.json`` as the loop writes it (``FleetStore.write_live_state``)."""
    return json.dumps({"version": version, "public": {"swaps": version, "v": f"{version + 2:x}"},
                       "published_at": _now().isoformat(timespec="milliseconds")},
                      sort_keys=True)


def _live(srv: Server, seq: int, *, lines: list[str] | None = None, until: int = -1,
          gap: float = 0.0, linger: float = 0.0, poll_s: float = LIVE_POLL_S,
          task_id: str = "t001", attempt: int = 1) -> str:
    """A live run assignment for the fake live task (``LIVE_ENTRY``)."""
    return _assignment(
        srv, seq, task_id=task_id, attempt=attempt,
        command=f"{sys.executable} live_entry.py",
        overrides=[f"lines={json.dumps(lines or [])}", f"until={until}", f"gap={gap}",
                   f"linger={linger}"],
        live={"live_state_url": srv.url(STATE),
              "live_outbox_put_url": srv.url(_outbox_path(task_id, attempt)),
              "live_poll_s": poll_s},
    )


def _outbox(srv: Server, task_id: str = "t001", attempt: int = 1) -> live_mod.Outbox:
    """The attempt's outbox as the loop reads it."""
    return live_mod.parse_outbox(srv.blobs[_outbox_path(task_id, attempt)], task_id=task_id,
                                 attempt=attempt, machine="m01", received_at=_now())


def _outbox_puts(srv: Server, task_id: str = "t001", attempt: int = 1) -> list[dict[str, Any]]:
    with srv.lock:
        return [json.loads(b) for p, b in srv.puts if p == _outbox_path(task_id, attempt)]


def _run_dir(tmp: Path, task_id: str = "t001", attempt: int = 1) -> Path:
    return tmp / "work" / "tasks" / task_id / str(attempt)


def _archive(srv: Server, task_id: str = "t001", attempt: int = 1) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(srv.blobs[f"/res/{task_id}/{attempt}.tar.gz"])) as t:
        return {m.name.removeprefix("./"): t.extractfile(m).read()  # type: ignore[union-attr]
                for m in t.getmembers() if m.isfile()}


def test_worker_live_constants_match_the_lab():
    """The worker re-declares the limits and file names (it imports nothing of the lab)."""
    assert worker_mod.LIVE_LINE_MAX_BYTES == live_mod.LIVE_LINE_MAX_BYTES == 4096
    assert worker_mod.LIVE_MAX_MESSAGES == live_mod.LIVE_MAX_MESSAGES == 1000
    assert worker_mod.LIVE_IN_NAME == live_mod.LIVE_IN_NAME == "live_in.json"
    assert worker_mod.LIVE_OUT_NAME == live_mod.LIVE_OUT_NAME == "live_out.jsonl"
    assert worker_mod.CLOCK_SAMPLES == live_mod.CLOCK_SAMPLES
    assert worker_mod.LIVE_SEEN_MAX == live_mod.LIVE_SEEN_MAX


def test_assign_parses_the_live_fields():
    srv = Server()  # never started: only its URL shapes are used
    live = worker_mod.Assign(json.loads(_live(srv, 1, poll_s=3.0)))
    assert live.live
    assert live.live_state_url == srv.url(STATE)
    assert live.live_outbox_put_url == srv.url(_outbox_path())
    assert live.live_poll_s == 3.0
    static = worker_mod.Assign(json.loads(_assignment(srv, 1)))
    assert not static.live
    assert static.live_state_url is static.live_outbox_put_url is None
    # The poll interval defaults to the spec's 2 s.
    d = json.loads(_live(srv, 1))
    del d["live_poll_s"]
    assert worker_mod.Assign(d).live_poll_s == 2.0
    # A run with one live URL but not the other is a malformed assignment, never a half-live run.
    for name in ("live_state_url", "live_outbox_put_url"):
        half = json.loads(_live(srv, 1))
        del half[name]
        with pytest.raises(ValueError):
            worker_mod.Assign(half)
    for bad in (0, -1, "2", True, float("nan"), float("inf")):
        d = json.loads(_live(srv, 1))
        d["live_poll_s"] = bad
        with pytest.raises((ValueError, TypeError)):
            worker_mod.Assign(d)
    # Only a run is live: an idle assignment carrying the run's state URL runs nothing.
    idle = json.loads(_assignment(srv, 2, "idle"))
    idle["live_state_url"] = srv.url(STATE)
    assert not worker_mod.Assign(idle).live


@pytest.mark.parametrize(("version", "python"), [
    pytest.param(0, sys.executable, id="v0"),
    pytest.param(4, sys.executable, id="after-swaps"),
    pytest.param(0, PY310, id="py3.10",
                 marks=pytest.mark.skipif(PY310 is None, reason="no python3.10")),
])
def test_live_task_gets_live_in_before_start_and_outbox_is_uploaded(tmp_path, server, boxes,
                                                                     version, python):
    """The task's first line already sees LAB_LIVE_IN at the current version -- v_0, or a later
    one for a task started after swaps (Review Focus 5) -- and its LAB_LIVE_OUT lines reach the
    outbox as they appear, numbered from 1, with ``read_at`` on R2's clock."""
    server.skew_s = 3600.0  # R2's clock an hour ahead of this box's
    server.put_json(STATE, _state(version))
    server.put_json("/assign/m01.json",
                    _live(server, 1, lines=[json.dumps({"n": n}) for n in (1, 2, 3)], gap=0.4))
    t0 = time.time()
    box = _start(tmp_path, server, python=python)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 30, box)
    t1 = time.time()

    run_dir = _run_dir(tmp_path)
    assert json.loads((run_dir / "first.json").read_text())["version"] == version
    assert (run_dir / f"copy-v{version}.json").read_bytes() == server.blobs[STATE]  # same JSON
    assert not (run_dir / "torn").exists()
    env = json.loads((run_dir / "env.json").read_text())
    assert env["LAB_LIVE_IN"] == str(run_dir / live_mod.LIVE_IN_NAME)
    assert env["LAB_LIVE_OUT"] == str(run_dir / live_mod.LIVE_OUT_NAME)
    assert Path(env["LAB_LIVE_IN"]).is_absolute() and Path(env["LAB_LIVE_OUT"]).is_absolute()

    ob = _outbox(server)
    assert ob.cause is None and ob.dropped == 0
    # The version read before the start is no sighting: a sighting is a publish reaching a
    # running task, and this one may have waited out a boot or an idle spell (the loop's
    # LiveRun.note_seen takes every first sighting as down latency).
    assert ob.seen == []
    assert [(m.seq, m.payload) for m in ob.messages] == [(1, {"n": 1}), (2, {"n": 2}),
                                                         (3, {"n": 3})]
    assert ob.clock_offset_s == pytest.approx(3600.0, abs=1.5)
    for m in ob.messages:
        assert m.read_at is not None
        assert t0 + 3600 - 1.5 <= m.read_at.timestamp() <= t1 + 3600 + 1.5
    puts = _outbox_puts(server)
    assert puts[-1]["final"] is True and puts[-1]["machine"] == "m01"
    assert any(not p["final"] and p["messages"] for p in puts), "uploaded while the task ran"
    assert ResultRecord.model_validate_json(server.blobs["/res/t001/1.json"]).exit_code == 0
    # The archive carries LAB_LIVE_OUT, read with the same numbering.
    msgs, dropped = live_mod.parse_live_lines(
        _archive(server)[live_mod.LIVE_OUT_NAME], task_id="t001", attempt=1, machine="m01",
        received_at=_now())
    assert ([m.seq for m in msgs], dropped) == ([1, 2, 3], 0)
    assert "ab" * 32 not in box.log, "pre-signed query strings never reach the log"


def test_new_version_reaches_the_running_task(tmp_path, server, boxes):
    server.put_json(STATE, _state(0))
    server.put_json("/assign/m01.json", _live(server, 1, until=1, linger=1.5))
    box = _start(tmp_path, server)
    boxes.append(box)
    run_dir = _run_dir(tmp_path)
    _wait(lambda: (run_dir / "first.json").exists(), 20, box)
    time.sleep(0.3)
    swapped = time.time()
    server.put_json(STATE, _state(1))
    _wait(lambda: (run_dir / "copy-v1.json").exists(), 10, box)
    rows = [json.loads(ln) for ln in (run_dir / "versions.jsonl").read_text().splitlines()]
    assert [r["version"] for r in rows] == [0, 1]
    assert rows[1]["at"] - swapped <= 2 * LIVE_POLL_S, rows
    assert (run_dir / "copy-v1.json").read_bytes() == server.blobs[STATE]
    assert not (run_dir / "torn").exists()

    _wait(lambda: "/res/t001/1.json" in server.blobs, 30, box)
    ob = _outbox(server)
    # The swap is recorded with when it was written (R2's clock: no skew here); the version the
    # task started on is not a swap.
    assert [v for v, _ in ob.seen] == [1]
    assert swapped - 1.5 <= ob.seen[0][1].timestamp() <= swapped + 2 * LIVE_POLL_S + 1.5
    # ... and went up while the task ran, not only with the final outbox.
    assert any(not p["final"] and [s["version"] for s in p["seen"]] == [1]
               for p in _outbox_puts(server))


def test_live_limits_drop_and_count(tmp_path, server, boxes):
    """A line over 4 KB and a line that is not a JSON object are dropped and counted; they still
    take their line numbers, and the task is not killed."""
    server.put_json(STATE, _state(0))
    lines = [json.dumps({"n": 1}), json.dumps({"pad": "x" * 5000}), "[1, 2]",
             json.dumps({"n": 4})]
    server.put_json("/assign/m01.json", _live(server, 1, lines=lines))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 30, box)
    ob = _outbox(server)
    assert [(m.seq, m.payload) for m in ob.messages] == [(1, {"n": 1}), (4, {"n": 4})]
    assert ob.dropped == 2 and _outbox_puts(server)[-1]["dropped"] == 2
    assert ResultRecord.model_validate_json(server.blobs["/res/t001/1.json"]).exit_code == 0
    msgs, dropped = live_mod.parse_live_lines(
        _archive(server)[live_mod.LIVE_OUT_NAME], task_id="t001", attempt=1, machine="m01",
        received_at=_now())
    assert ([m.seq for m in msgs], dropped) == ([1, 4], 2)


def test_final_outbox_is_uploaded_before_the_result(tmp_path, server, boxes):
    """Lines written just before the task exits still go up, in a last outbox marked final, and
    that PUT comes before the result's."""
    server.put_json(STATE, _state(0))
    server.put_json("/assign/m01.json",
                    _live(server, 1, lines=[json.dumps({"n": n}) for n in range(1, 6)]))
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 30, box)
    with server.lock:
        order = [p for _, m, p in server.requests
                 if m == "PUT" and (p == _outbox_path() or p.startswith("/res/"))]
    last = max(i for i, p in enumerate(order) if p == _outbox_path())
    assert order[last + 1:] == ["/res/t001/1.tar.gz", "/res/t001/1.json"]
    puts = _outbox_puts(server)
    assert puts[-1]["final"] is True and not any(p["final"] for p in puts[:-1])
    assert [m["seq"] for m in puts[-1]["messages"]] == [1, 2, 3, 4, 5]


def test_static_task_sees_no_live_env(tmp_path, server, boxes):
    """A static run (3.8): no LAB_LIVE_* in the task's env, no live file, no live request."""
    server.put_json(STATE, _state(0))  # there to be read, were anything to read it
    static = _assignment(server, 1, command=f"{sys.executable} live_entry.py",
                         overrides=[f"lines={json.dumps([json.dumps({'n': 1})])}"])
    assert not [k for k in json.loads(static) if k.startswith("live_")]
    server.put_json("/assign/m01.json", static)
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: "/res/t001/1.json" in server.blobs, 30, box)
    _wait(lambda: server.statuses()[-1].phase == "idle", 5, box)
    env = json.loads((_run_dir(tmp_path) / "env.json").read_text())
    assert not [k for k in env if k.startswith("LAB_LIVE")]
    assert json.loads((_run_dir(tmp_path) / "first.json").read_text())["version"] is None
    members = _archive(server)
    assert live_mod.LIVE_IN_NAME not in members and live_mod.LIVE_OUT_NAME not in members
    with server.lock:
        assert not [p for _, _, p in server.requests if p.startswith("/live/")]


def test_task_waits_for_the_first_live_state(tmp_path, server, boxes):
    """R-P7: a live task does not start until the live state has been read once."""
    server.put_json("/assign/m01.json", _live(server, 1))  # state.json not written yet: 404
    box = _start(tmp_path, server)
    boxes.append(box)

    def state_gets() -> int:
        with server.lock:
            return sum(1 for _, p in server.gets if p == STATE)

    _wait(lambda: state_gets() >= 1, 20, box)
    time.sleep(2.0)
    assert state_gets() >= 2, "it keeps asking"
    assert not [c for c in box.uv_calls() if c.startswith("run ")], "not started"
    assert any("live state" in (s.error or "") for s in server.statuses())
    served = time.time()
    server.put_json(STATE, _state(0))
    _wait(lambda: "/res/t001/1.json" in server.blobs, 30, box)
    first = json.loads((_run_dir(tmp_path) / "first.json").read_text())
    assert first["version"] == 0 and first["at"] >= served
    assert server.statuses()[-1].error is None


def test_preempted_live_task_stops_its_live_paths(tmp_path, server, boxes):
    """A live task the loop takes away is killed like any other; its live paths stop with it
    (no more state reads) and no final outbox goes up for a run that is no longer this
    machine's."""
    server.put_json(STATE, _state(0))
    server.put_json("/assign/m01.json",
                    _live(server, 1, lines=[json.dumps({"n": 1})], until=99))  # runs ~30 s
    box = _start(tmp_path, server)
    boxes.append(box)
    _wait(lambda: _outbox_path() in server.blobs, 20, box)  # running, its line uploaded
    server.put_json("/assign/m01.json", _assignment(server, 2, "idle"))
    _wait(lambda: server.statuses()[-1].phase == "idle" and server.statuses()[-1].seq_seen == 2,
          10, box)

    def live_requests() -> int:
        with server.lock:
            return sum(1 for _, _, p in server.requests if p.startswith("/live/"))

    n = live_requests()
    time.sleep(2.5)
    assert live_requests() == n, "its live paths stopped"
    assert not any(p["final"] for p in _outbox_puts(server))
    assert "/res/t001/1.json" not in server.blobs


def test_live_task_never_starts_once_the_run_is_taken_away(tmp_path, server, boxes):
    """Waiting for the first live state stops when the newest assignment no longer names the
    run: the task never starts, and the machine goes idle."""
    server.put_json("/assign/m01.json", _live(server, 1))  # the state never comes
    box = _start(tmp_path, server)
    boxes.append(box)

    def state_gets() -> int:
        with server.lock:
            return sum(1 for _, p in server.gets if p == STATE)

    _wait(lambda: state_gets() >= 1, 20, box)
    server.put_json("/assign/m01.json", _assignment(server, 2, "idle"))
    _wait(lambda: server.statuses()[-1].phase == "idle" and server.statuses()[-1].seq_seen == 2,
          10, box)
    n = state_gets()
    time.sleep(2.5)
    assert state_gets() == n, "it stopped asking"
    assert not [c for c in box.uv_calls() if c.startswith("run ")]
    assert "/res/t001/1.json" not in server.blobs and _outbox_path() not in server.blobs
    assert server.statuses()[-1].error is None


def _channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A LiveChannel on an in-process worker, never started: no thread, no request."""
    w = _inproc_worker(tmp_path, monkeypatch)
    a = worker_mod.Assign(json.loads(_live(Server(), 1)))
    run_dir = tmp_path / "rd"
    run_dir.mkdir()
    return worker_mod.LiveChannel(w, a, run_dir)


def _read_like_the_lab(ch: Any) -> tuple[live_mod.Outbox, list[live_mod.Message], int]:
    """What the worker would upload now, and what the loop reads from the archive."""
    ob = live_mod.parse_outbox(ch._body(final=False), task_id="t001", attempt=1, machine="m01",
                               received_at=_now())
    data = (ch.run_dir / worker_mod.LIVE_OUT_NAME).read_bytes()
    msgs, dropped = live_mod.parse_live_lines(data, task_id="t001", attempt=1, machine="m01",
                                              received_at=_now())
    return ob, msgs, dropped


def test_live_lines_are_numbered_and_judged_as_the_archive_is(tmp_path, monkeypatch):
    """The worker's reading of LAB_LIVE_OUT, a few bytes at a time, gives the same messages,
    sequence numbers and dropped count as the loop's reading of the archived file."""
    ch = _channel(tmp_path, monkeypatch)
    out = ch.run_dir / worker_mod.LIVE_OUT_NAME
    limit = worker_mod.LIVE_LINE_MAX_BYTES
    at_limit = b'{"p":"' + b"x" * (limit - 8) + b'"}'
    assert len(at_limit) == limit
    writes = [
        b'{"n":1}\n',  # 1
        b"\n",  # 2: blank -- numbered, dropped
        at_limit + b"\n",  # 3: exactly the limit (its newline not counted)
        b'{"p":"' + b"x" * (limit - 7) + b'"}\n',  # 4: one byte over
        b'{"x": NaN}\n',  # 5: not JSON the lab takes
        b'{"x": 1e999}\n',  # 6: infinite
        b'\xff{"n": 7}\n',  # 7: not UTF-8
        b'"a string"\n',  # 8: not an object
        b'{"split": ', b'"in two writes"}\n',  # 9: one line, two writes
        b'{"pad": "' + b"x" * 3000, b"x" * 3000 + b'"}\n',  # 10: over the limit across reads
        b'{"y": 1}\r\n',  # 11: the \r is the line's
        b'{"partial": 1}',  # not a line yet
    ]
    for chunk in writes:
        with out.open("ab") as f:
            f.write(chunk)
        ch._scan()
    ob, msgs, dropped = _read_like_the_lab(ch)
    assert [m.seq for m in msgs] == [1, 3, 9, 11]
    assert [(m.seq, m.payload) for m in ob.messages] == [(m.seq, m.payload) for m in msgs]
    assert ob.dropped == dropped == 7
    # The partial line becomes line 12 once its newline arrives.
    with out.open("ab") as f:
        f.write(b"\n")
    ch._scan()
    ob, msgs, dropped = _read_like_the_lab(ch)
    assert [m.seq for m in ob.messages] == [m.seq for m in msgs] == [1, 3, 9, 11, 12]


def test_live_lines_past_the_message_limit_are_dropped_and_counted(tmp_path, monkeypatch):
    ch = _channel(tmp_path, monkeypatch)
    out = ch.run_dir / worker_mod.LIVE_OUT_NAME
    n = worker_mod.LIVE_MAX_MESSAGES
    with out.open("ab") as f:
        f.write(b"".join(json.dumps({"i": i}).encode() + b"\n" for i in range(n - 2)))
    ch._scan()
    with out.open("ab") as f:
        f.write(b"".join(json.dumps({"i": i}).encode() + b"\n" for i in range(n - 2, n + 3)))
        f.write(b'{"i": "partial"')
    ch._scan()
    ob, msgs, dropped = _read_like_the_lab(ch)
    assert [m.seq for m in ob.messages] == [m.seq for m in msgs] == list(range(1, n + 1))
    assert ob.dropped == dropped == 3
    raw = json.loads(ch._body(final=False))  # the worker's own count, not the reader's cut
    assert (len(raw["messages"]), raw["dropped"]) == (n, 3)
    with out.open("ab") as f:
        f.write(b"}\n" + b'{"i": 0}\n' * 2)
    ch._scan()
    ob, _, dropped = _read_like_the_lab(ch)
    assert ob.dropped == dropped == 6
    assert len(ch._body(final=True)) < 6 << 20  # under the loop's LIVE_OUTBOX_MAX_BYTES


def test_live_clock_offset_is_the_median_of_the_last_samples(tmp_path, monkeypatch):
    """Offset = R2's ``Date`` - the midpoint of send and receive, median of the last 15."""
    ch = _channel(tmp_path, monkeypatch)
    assert ch.offset_s is None
    base = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    date = "Mon, 21 Dec 2026 12:00:00 GMT"
    ch._observe(date, base - 11.0, base - 9.0)  # midpoint 10 s behind R2: +10
    ch._observe(None, base, base)  # no Date: no sample
    ch._observe("not a date", base, base)
    assert ch.offset_s == pytest.approx(10.0)
    for _ in range(worker_mod.CLOCK_SAMPLES):
        ch._observe(date, base + 4.0, base + 6.0)  # -5, fifteen times
    assert ch.offset_s == pytest.approx(-5.0)  # the +10 sample has aged out
    assert ch._r2_iso(base) == "2026-12-21T11:59:55.000+00:00"


def test_live_final_outbox_failure_is_not_fatal(tmp_path, monkeypatch):
    ch = _channel(tmp_path, monkeypatch)
    calls: list[str] = []
    logged: list[str] = []

    def refuse(method: str, url: str, **_k: object) -> tuple[int, bytes, str | None]:
        calls.append(method)
        return 503, b"", None

    monkeypatch.setattr(worker_mod, "http_call_dated", refuse)
    monkeypatch.setattr(worker_mod, "IO_DELAYS", (0.01, 0.01))
    monkeypatch.setattr(worker_mod, "log", logged.append)
    ch.start()
    ch.stop()  # returns: the archive carries the lines
    assert calls.count("PUT") == 3
    assert any("final outbox" in m and "HTTP 503" in m for m in logged), logged
