"""The on-box backstop must actually end a Vast rental (Task B1, research/18-vast-fleet).

Measured on 2026-12-17 (``research/18-vast-fleet/spike.md`` §1) in one configuration -- a direct
rental, runtype ssh, the nvidia/cuda devel image, one host: ``poweroff``, ``poweroff -f`` and
``shutdown -h now`` all exited 1 (no systemd as PID 1, no ``CAP_SYS_BOOT``) and the instance kept
running, and billing, until the laptop destroyed it. It has not been observed on a
SkyPilot-launched box. Either way ``SELF_DESTRUCT_CMD``, which both the boot watchdog and the run
script's wall + margin backstop end in, could not be counted on to end a Vast rental, so it no
longer relies on ``poweroff`` there. What does work, measured on two hosts and two images (and
live on a SkyPilot-launched box in this task), is the instance deleting itself:
``DELETE https://console.vast.ai/api/v0/instances/$CONTAINER_ID/`` with
``Authorization: Bearer $CONTAINER_API_KEY`` (200 ``success: true``; 404 ``no_such_instance`` =
already gone).

Vast puts those two variables in the environment of the onstart and of PID 1 only. SkyPilot runs
setup and run through ssh sessions and a Ray worker, which need not inherit them, so the command
reads them from ``/proc/1/environ`` when its own environment lacks them. ``LAB_PID1_ENVIRON``
points that read somewhere else, which is how these tests run the real generated shell against a
fake environ file.

Every test here executes the real command under ``bash`` with ``curl``, ``sudo``, ``poweroff``,
``shutdown`` and ``sleep`` replaced by recording fakes that come first on ``PATH``: nothing here
reaches the network, and nothing here can power off the machine running the tests.
"""

from __future__ import annotations

import http.server
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest
from helpers import make_manifest

import lab.backends.skypilot as skypilot_mod
from lab.backends.skypilot import (
    SELF_DESTRUCT_CMD,
    build_boot_watchdog,
    build_run_script,
    build_setup_script,
)
from lab.models import ResourceRequest

KEY = "0123456789abcdef" * 4  # shaped like a Vast per-instance key; fake
CID = "31415926"
URL = f"https://console.vast.ai/api/v0/instances/{CID}/"
BASH = shutil.which("bash") or "/bin/bash"

# A recording fake for each binary the command may reach. `curl` prints the next scripted reply
# the way `-w " %{http_code}"` makes the real one print it -- the body, a space, the status -- and
# keeps its argv and its stdin apart, so a test can tell "the key was in the header config" from
# "the key was on the command line". A scripted line is `<status>` (Vast's own body for a 200 or
# 404, none otherwise) or `<status>|<body>`.
_CURL = r"""#!/bin/bash
n=$(( $(cat "$FAKE_DIR/curl.n" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$FAKE_DIR/curl.n"
printf '%s\n' "$@" > "$FAKE_DIR/curl.$n.argv"
cat > "$FAKE_DIR/curl.$n.stdin"
echo curl >> "$FAKE_DIR/calls.log"
line=$(sed -n "${n}p" "$FAKE_DIR/curl.codes")
[ -n "$line" ] || line=$(tail -n 1 "$FAKE_DIR/curl.codes")
code=${line%%|*}
case "$line" in
  *"|"*) body=${line#*|} ;;
  200*) body='{"success": true}' ;;
  404*) body='{"success": false, "error": "no_such_instance", "msg": "Instance not found."}' ;;
  *) body= ;;
esac
printf '%s %s' "$body" "$code"
"""
_RECORDER = r"""#!/bin/bash
echo "$(basename "$0") $*" >> "$FAKE_DIR/calls.log"
exit "${FAKE_RC:-0}"
"""
_SLEEP = r"""#!/bin/bash
echo "$*" >> "$FAKE_DIR/sleeps.log"
/bin/sleep 0.05
"""


def _fakes(
    tmp_path: Path, *, codes: tuple[str, ...] = ("200",), rc: int = 0, real_curl: bool = False
) -> dict[str, str]:
    """Install the fakes; return the environment to run the command under."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in [
        *([] if real_curl else [("curl", _CURL)]),
        ("sudo", _RECORDER),
        ("poweroff", _RECORDER),
        ("shutdown", _RECORDER),
        ("sleep", _SLEEP),
    ]:
        p = bin_dir / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "curl.codes").write_text("\n".join(codes) + "\n")
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "FAKE_DIR": str(tmp_path),
        "FAKE_RC": str(rc),
        # Never the real PID 1: unreadable for a normal user, and not ours to read in a test.
        "LAB_PID1_ENVIRON": str(tmp_path / "no-such-environ"),
    }


def _environ_file(tmp_path: Path, **vars: str) -> Path:
    """A ``/proc/<pid>/environ`` lookalike: NUL-separated, with decoys around the real entries."""
    entries = ["PATH=/usr/bin", "VAST_CONTAINER_ID=999", *(f"{k}={v}" for k, v in vars.items())]
    entries.append("VAST_CONTAINERLABEL=C.31415926")
    p = tmp_path / "pid1.environ"
    p.write_bytes(b"\0".join(e.encode() for e in entries) + b"\0")
    return p


def _run(env: dict[str, str], cmd: str = SELF_DESTRUCT_CMD) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, "-c", cmd],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def _curl(tmp_path: Path, n: int = 1) -> tuple[list[str], str]:
    argv = (tmp_path / f"curl.{n}.argv").read_text().splitlines()
    stdin = (tmp_path / f"curl.{n}.stdin").read_text()
    return argv, stdin


def _assert_is_the_vast_delete(argv: list[str], stdin: str, *, cid: str, key: str) -> None:
    assert "-X" in argv and argv[argv.index("-X") + 1] == "DELETE", argv
    assert f"https://console.vast.ai/api/v0/instances/{cid}/" in argv, argv
    # The key travels only in the header, fed to curl on stdin as config: never on a command
    # line (where `ps` and /proc/<pid>/cmdline would show it), never on stdout/stderr.
    assert not any(key in a for a in argv), "the key is on curl's command line"
    assert f'header = "Authorization: Bearer {key}"' in stdin.splitlines()


# ---------------------------------------------------------------------------------------------
# (a) On Vast: the per-instance DELETE, first
# ---------------------------------------------------------------------------------------------


class TestOnVastItDeletesItsOwnInstance:
    def test_reads_the_ids_from_pid1_when_its_own_env_lacks_them(self, tmp_path: Path) -> None:
        """The real shape on a SkyPilot box: the Ray worker running the run script never
        inherited the onstart's env, so the variables come from PID 1."""
        env = _fakes(tmp_path)
        env["LAB_PID1_ENVIRON"] = str(
            _environ_file(tmp_path, CONTAINER_ID=CID, CONTAINER_API_KEY=KEY)
        )

        _run(env)

        argv, stdin = _curl(tmp_path)
        _assert_is_the_vast_delete(argv, stdin, cid=CID, key=KEY)

    def test_uses_its_own_env_first(self, tmp_path: Path) -> None:
        """A process that did inherit them (the onstart's children) needs no /proc read, and
        its own values win over PID 1's."""
        env = _fakes(tmp_path)
        env["LAB_PID1_ENVIRON"] = str(
            _environ_file(tmp_path, CONTAINER_ID="222", CONTAINER_API_KEY="b" * 64)
        )
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        argv, stdin = _curl(tmp_path)
        _assert_is_the_vast_delete(argv, stdin, cid=CID, key=KEY)

    def test_the_delete_comes_before_the_poweroff_chain(self, tmp_path: Path) -> None:
        env = _fakes(tmp_path)
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        assert _calls(tmp_path) == ["curl", "sudo poweroff -f"]

    def test_the_key_is_never_printed(self, tmp_path: Path) -> None:
        env = _fakes(tmp_path)
        env["LAB_PID1_ENVIRON"] = str(
            _environ_file(tmp_path, CONTAINER_ID=CID, CONTAINER_API_KEY=KEY)
        )

        r = _run(env)

        assert KEY not in r.stdout and KEY not in r.stderr
        assert "set -x" not in SELF_DESTRUCT_CMD and "xtrace" not in SELF_DESTRUCT_CMD

    @pytest.mark.skipif(shutil.which("curl") is None, reason="needs a real curl")
    def test_real_curl_sends_the_request_vast_answered(self, tmp_path: Path) -> None:
        """The fakes above cannot check curl's own parsing of the header config, so this runs
        the real curl against a loopback server standing in for console.vast.ai (the URL is the
        one substitution). It must receive the request the spike measured working: DELETE, the
        Bearer header, a JSON ``{}`` body."""
        seen: dict[str, object] = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_DELETE(self) -> None:  # noqa: N802 — the stdlib's naming
                n = int(self.headers.get("Content-Length") or 0)
                seen.update(
                    path=self.path,
                    auth=self.headers.get("Authorization"),
                    ctype=self.headers.get("Content-Type"),
                    body=self.rfile.read(n).decode(),
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"success": true}')

            def log_message(self, *_a: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.handle_request, daemon=True).start()
        try:
            local = f"http://127.0.0.1:{server.server_address[1]}/api/v0/instances"
            cmd = SELF_DESTRUCT_CMD.replace(skypilot_mod.VAST_INSTANCES_URL, local)
            assert cmd != SELF_DESTRUCT_CMD
            env = _fakes(tmp_path, real_curl=True)
            env["LAB_PID1_ENVIRON"] = str(
                _environ_file(tmp_path, CONTAINER_ID=CID, CONTAINER_API_KEY=KEY)
            )

            r = _run(env, cmd)
        finally:
            server.server_close()

        assert seen == {
            "path": f"/api/v0/instances/{CID}/",
            "auth": f"Bearer {KEY}",
            "ctype": "application/json",
            "body": "{}",
        }
        assert _calls(tmp_path) == ["sudo poweroff -f"]  # one try: 200 is definitive
        assert KEY not in r.stdout and KEY not in r.stderr

    @pytest.mark.parametrize("code", ["200", "404"])
    def test_a_definitive_answer_is_not_retried(self, tmp_path: Path, code: str) -> None:
        """200 ``success: true`` = deleted; 404 ``no_such_instance`` = already gone."""
        env = _fakes(tmp_path, codes=(code,))
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        assert _calls(tmp_path).count("curl") == 1

    def test_a_transient_failure_is_retried_then_it_still_falls_back(
        self, tmp_path: Path
    ) -> None:
        """5xx or no answer at all (curl prints 000): a few tries, spaced, then poweroff."""
        env = _fakes(tmp_path, codes=("503", "000", "502"))
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        calls = _calls(tmp_path)
        assert calls.count("curl") == 3
        assert calls[-1] == "sudo poweroff -f", calls
        assert (tmp_path / "sleeps.log").exists(), "retries must be spaced, not a tight loop"

    def test_a_retry_that_succeeds_stops_retrying(self, tmp_path: Path) -> None:
        env = _fakes(tmp_path, codes=("503", "200", "500"))
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        assert _calls(tmp_path).count("curl") == 2

    @pytest.mark.parametrize("reply", [
        '200|{"success": false, "error": "rate_limited"}',
        "200|<html>a proxy page</html>",
        "200|",
        '404|{"detail": "Not Found"}',
    ])
    def test_a_status_alone_is_not_an_answer(self, tmp_path: Path, reply: str) -> None:
        """Final review minor 16: as the fleet worker does, 200 counts only with ``success:
        true`` and 404 only with ``no_such_instance``. A 200 from a proxy or a refusal, or a 404
        from the wrong path, deleted nothing: it is retried like a 5xx."""
        env = _fakes(tmp_path, codes=(reply,))
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        calls = _calls(tmp_path)
        assert calls.count("curl") == 3, calls
        assert calls[-1] == "sudo poweroff -f", calls

    @pytest.mark.parametrize("reply", ['200|{"success":true}', '200|{"msg": "x", "success": true}',
                                       '404|{"error":"no_such_instance"}'])
    def test_vasts_answer_is_read_whatever_its_spacing(self, tmp_path: Path, reply: str) -> None:
        env = _fakes(tmp_path, codes=(reply,))
        env |= {"CONTAINER_ID": CID, "CONTAINER_API_KEY": KEY}

        _run(env)

        assert _calls(tmp_path).count("curl") == 1


# ---------------------------------------------------------------------------------------------
# (b) + (d) Everywhere else: the poweroff chain, exactly as before, and nothing louder
# ---------------------------------------------------------------------------------------------


class TestOffVastItIsThePoweroffChainUnchanged:
    """GCP and DO boxes have neither variable. There the command must behave exactly as the old
    one did -- no request, no noise, the same exit status -- because on GCP ``poweroff`` is what
    TERMINATEs the VM."""

    def test_no_vars_anywhere_means_no_request(self, tmp_path: Path) -> None:
        env = _fakes(tmp_path)

        r = _run(env)

        assert _calls(tmp_path) == ["sudo poweroff -f"]
        assert r.returncode == 0
        assert r.stderr == "" and r.stdout == ""

    @pytest.mark.parametrize("environ", ["missing", "unreadable"])
    def test_an_absent_pid1_environ_is_silent(self, tmp_path: Path, environ: str) -> None:
        """A non-root ssh user cannot read PID 1's environ. (Run as root, the mode is ignored and
        the read simply succeeds -- the assertions below hold either way.)"""
        env = _fakes(tmp_path)
        if environ == "unreadable":
            p = _environ_file(tmp_path, CONTAINER_ID=CID, CONTAINER_API_KEY=KEY)
            p.chmod(0)
            env["LAB_PID1_ENVIRON"] = str(p)

        r = _run(env)

        assert r.stderr == "" and r.stdout == ""
        assert _calls(tmp_path)[-1] == "sudo poweroff -f"

    @pytest.mark.parametrize("present", ["CONTAINER_ID", "CONTAINER_API_KEY"])
    def test_one_variable_alone_is_not_vast(self, tmp_path: Path, present: str) -> None:
        env = _fakes(tmp_path)
        env["LAB_PID1_ENVIRON"] = str(_environ_file(tmp_path, **{present: "x1"}))

        _run(env)

        assert "curl" not in _calls(tmp_path)

    def test_the_whole_chain_still_runs_when_each_step_fails(self, tmp_path: Path) -> None:
        """A non-privileged box: every link fails in turn, and the command's status is the
        chain's, exactly as before."""
        env = _fakes(tmp_path, rc=1)

        r = _run(env)

        assert _calls(tmp_path) == [
            "sudo poweroff -f",
            "poweroff -f",
            "sudo shutdown -h now",
            "shutdown -h now",
        ]
        assert r.returncode == 1

    def test_defaults_to_pid1(self) -> None:
        assert "/proc/1/environ" in SELF_DESTRUCT_CMD


# ---------------------------------------------------------------------------------------------
# Where it is embedded: both callers single-quote it inside `bash -c '...'`
# ---------------------------------------------------------------------------------------------


def _manifest(timeout: str = "30m"):
    return make_manifest(
        "20261217-120000-b1b1b1", "python x.py", timeout=timeout,
        resources=ResourceRequest(cloud="vast"),
    )


def _wait_for_poweroff(tmp_path: Path, seconds: float = 15.0) -> list[str]:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if "sudo poweroff -f" in _calls(tmp_path):
            break
        time.sleep(0.1)
    return _calls(tmp_path)


class TestItSurvivesBeingEmbedded:
    def test_it_holds_no_single_quote(self) -> None:
        """Both callers wrap it in ``bash -c '...'``; one quote would split the script."""
        assert "'" not in SELF_DESTRUCT_CMD

    def test_the_generated_scripts_still_parse(self, tmp_path: Path) -> None:
        for script in (build_setup_script(_manifest()), build_run_script(_manifest())):
            r = subprocess.run([BASH, "-n", "-c", script], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr

    def test_the_run_scripts_backstop_deletes_the_instance(self, tmp_path: Path) -> None:
        """The wall + margin backstop line, byte for byte, detached as on the box (the fake
        ``sleep`` makes its wait instant)."""
        env = _fakes(tmp_path)
        env["LAB_PID1_ENVIRON"] = str(
            _environ_file(tmp_path, CONTAINER_ID=CID, CONTAINER_API_KEY=KEY)
        )
        (line,) = [
            ln for ln in build_run_script(_manifest()).splitlines()
            if ln.startswith("nohup setsid bash -c 'sleep")
        ]

        _run(env, line)

        assert _wait_for_poweroff(tmp_path) == ["curl", "sudo poweroff -f"]
        _assert_is_the_vast_delete(*_curl(tmp_path), cid=CID, key=KEY)

    def test_the_boot_watchdog_deletes_the_instance(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The detached two-deadline watchdog, with its boot deadline at 1 s and the real
        self-destruct command at the end of it."""
        monkeypatch.setattr(skypilot_mod, "BOOT_WATCHDOG_DIR", str(tmp_path / "wd"))
        monkeypatch.setattr(skypilot_mod, "BOOT_WATCHDOG_POLL_S", 1)
        monkeypatch.setattr(skypilot_mod, "boot_allowance_s", lambda _m: 1)
        monkeypatch.setattr(skypilot_mod, "lifetime_bound_s", lambda _m: 600)
        env = _fakes(tmp_path)
        env["LAB_PID1_ENVIRON"] = str(
            _environ_file(tmp_path, CONTAINER_ID=CID, CONTAINER_API_KEY=KEY)
        )

        _run(env, "\n".join(build_boot_watchdog(_manifest())) + "\n")

        assert _wait_for_poweroff(tmp_path) == ["curl", "sudo poweroff -f"]
        _assert_is_the_vast_delete(*_curl(tmp_path), cid=CID, key=KEY)
