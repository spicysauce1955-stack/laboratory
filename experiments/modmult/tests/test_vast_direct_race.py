"""The direct-rental harness's onstart bounds the box's own lifetime (fix round 1, F3).

The script is rendered with fake pre-signed URLs and run for real under bash with a fake ``curl``
first on PATH that records its argv and stdin, so nothing here reaches Vast or R2. Pinned:
the watchdog starts before the re-run guard and fires while the payload hangs; a re-run ends the
rental at once; every payload step runs under ``timeout``; the per-instance key reaches curl on
stdin only and no secret value is in the script; ending retries until Vast confirms.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Callable

import pytest

import vast_direct_race as vdr

KEY = "instance-key-from-env-0123456789"
SIG = "a" * 64
WATCHDOG_S = vdr.SYNC_TIMEOUT_S + vdr.PYTEST_TIMEOUT_S + vdr.RACE_TIMEOUT_S + 300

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
    printf '{"success": false, "error": "rate_limited"}' > "$o"; printf 200
  elif [ -n "$GONE" ]; then
    printf '{"success": false, "error": "no_such_instance"}' > "$o"; printf 404
  else
    printf '{"success": true}' > "$o"; printf 200
  fi
  exit 0
fi
[ -n "$HANG" ] && exec sleep 60
exit 22
"""
# Only the retry pause is skipped; the watchdog's own sleep stays real.
FAKE_SLEEP = '#!/bin/sh\n[ "$1" = 20 ] && exit 0\nexec /bin/sleep "$@"\n'


def urls() -> dict[str, str]:
    base = "https://acct.r2.cloudflarestorage.com/bucket/f3-race/20261217-000000-abcdef/"
    q = ("?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIDEXAMPLE%2F20261217"
         f"&X-Amz-Expires=7200&X-Amz-Signature={SIG}")
    return {k: f"{base}{k}{q}" for k in vdr.URL_KEYS}


def render(**kw: object) -> str:
    return vdr.render_onstart("20261217-000000-abcdef", urls(), watchdog_s=WATCHDOG_S, **kw)


def line_of(script: str, needle: str) -> int:
    return next(i for i, line in enumerate(script.splitlines()) if needle in line)


def calls(rec: Path) -> list[list[str]]:
    out: list[list[str]] = []
    if rec.exists():
        for line in rec.read_text().split("\n"):
            if line == "--CALL--":
                out.append([])
            elif out:
                out[-1].append(line)
    return [c[:-1] if c and c[-1] == "" else c for c in out]


def deletes(rec: Path) -> list[list[str]]:
    return [c for c in calls(rec) if "DELETE" in c]


def running(needle: str) -> list[int]:
    pids = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if needle.encode() in (d / "cmdline").read_bytes():
                    pids.append(int(d.name))
            except OSError:
                continue
    return pids


def wait_for(cond: Callable[[], object], timeout: float) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("condition not met in time")
        time.sleep(0.1)


@pytest.fixture
def box(tmp_path: Path) -> dict[str, str]:
    """F3_HOME, a fake curl first on PATH, and the env Vast gives the onstart."""
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "curl").write_text(FAKE_CURL)
    (fakebin / "sleep").write_text(FAKE_SLEEP)
    for f in fakebin.iterdir():
        f.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    return {"PATH": f"{fakebin}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(home),
            "F3_HOME": str(home), "REC": str(tmp_path / "curl.rec"),
            "CONTAINER_ID": "4242", "CONTAINER_API_KEY": KEY}


def check_delete_calls(rec: Path, n: int) -> None:
    got = deletes(rec)
    assert len(got) == n
    for argv in got:
        assert argv[0] == "-q"  # no ~/.curlrc
        assert argv[argv.index("-X") + 1] == "DELETE"
        assert argv[argv.index("-H") + 1] == "@-"  # the header comes from stdin...
        assert not any(KEY in a for a in argv)  # ...so the key is never on argv
        assert argv[argv.index("-m") + 1] == "60"
        assert argv[-1] == "https://console.vast.ai/api/v0/instances/4242/"
    assert Path(f"{rec}.stdin").read_text() == f"Authorization: Bearer {KEY}\n" * n


def test_onstart_bounds_the_box_and_holds_no_secret() -> None:
    script = render()
    # The watchdog is armed before the re-run guard, which comes before any payload step.
    watchdog = line_of(script, "f3-watchdog")
    guard = line_of(script, '[ -e "$F3/.f3-ran" ]')
    assert watchdog < guard < line_of(script, "ping '")
    assert f"f3-watchdog {WATCHDOG_S} " in script and script.count("setsid") == 2
    # Every payload step has its own bound.
    assert f"timeout -k 30 {vdr.SYNC_TIMEOUT_S} uv sync --frozen" in script
    assert f"timeout -k 30 {vdr.PYTEST_TIMEOUT_S} uv run pytest tests" in script
    assert f"timeout -k 30 {vdr.RACE_TIMEOUT_S} uv run python race.py" in script
    assert script.rstrip().endswith('exec bash "$F3/f3-end.sh" done')
    assert "poweroff" not in script
    # Nothing secret outside the pre-signed URLs themselves (scoped, short-lived).
    rest = script
    for u in urls().values():
        assert u in script
        rest = rest.replace(u, "")
    assert "X-Amz" not in rest and SIG not in rest
    assert not re.search(r"[0-9a-f]{40,}|[A-Za-z0-9+/=]{32,}", rest)
    assert re.findall(r"Bearer \S+", rest) == ['Bearer $K"']
    assert re.findall(r"Authorization[^\n]*", rest) == [
        "Authorization: Bearer $K\" | curl -q -s -m 60 -o \"$B\" -w '%{http_code}' \\"]
    assert not re.search(r"(?i)instance_api_key|vast_api_key|aws_secret|\bAKIA", rest)
    assert subprocess.run(["bash", "-n"], input=script.encode()).returncode == 0
    tests_only = render(no_race=True)
    assert "race.py" not in tests_only.split("cd experiments/modmult")[1] and "X=0" in tests_only


def test_onstart_refuses_a_watchdog_shorter_than_its_own_steps() -> None:
    with pytest.raises(ValueError, match="hard-cap"):
        vdr.render_onstart("j", urls(), watchdog_s=WATCHDOG_S - 1)
    bad = {**urls(), "bundle": "https://x.test/b?q='; rm -rf /"}
    with pytest.raises(ValueError, match="unembeddable"):
        vdr.render_onstart("j", bad, watchdog_s=WATCHDOG_S)


@pytest.mark.parametrize("case", ["first-delete-not-success", "already-gone"])
def test_end_script_retries_until_vast_confirms(tmp_path: Path, box: dict[str, str],
                                                case: str) -> None:
    script = render()
    end = script.split("<<'EOS'\n", 1)[1].split("\nEOS\n", 1)[0]
    (tmp_path / "end.sh").write_text(end)
    env = {**box, "FAIL_FIRST": "1"} if case == "first-delete-not-success" else {**box, "GONE": "1"}
    proc = subprocess.run(["bash", str(tmp_path / "end.sh"), "test"], env=env,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    want = 2 if case == "first-delete-not-success" else 1  # a 200 with success:false retries
    check_delete_calls(tmp_path / "curl.rec", want)
    assert ("rental ended" if want == 2 else "already gone") in proc.stdout
    assert KEY not in proc.stdout + proc.stderr


def test_rerun_ends_the_rental_at_once(tmp_path: Path, box: dict[str, str]) -> None:
    Path(box["F3_HOME"], ".f3-ran").touch()  # the onstart already ran once: a restart
    try:
        subprocess.run(["bash", "-c", render()], env=box, check=True, timeout=30)
        check_delete_calls(tmp_path / "curl.rec", 1)
        assert [c for c in calls(tmp_path / "curl.rec") if "DELETE" not in c] == []
        log = Path(box["F3_HOME"], "f3.log").read_text()
        assert "re-run" in log and "rental ended" in log and KEY not in log
    finally:
        for pid in running(str(tmp_path)):  # the watchdog, still sleeping its real 3,300 s
            os.kill(pid, signal.SIGKILL)


def test_watchdog_ends_the_rental_while_the_payload_hangs(tmp_path: Path,
                                                         box: dict[str, str]) -> None:
    script = render().replace(f"f3-watchdog {WATCHDOG_S} ", "f3-watchdog 1 ")
    proc = subprocess.Popen(["bash", "-c", script], env={**box, "HANG": "1"},
                            start_new_session=True)
    try:
        wait_for(lambda: deletes(tmp_path / "curl.rec"), 20)
        assert proc.poll() is None, "the payload is still hung: the watchdog acted on its own"
        check_delete_calls(tmp_path / "curl.rec", 1)
        puts = [c for c in calls(tmp_path / "curl.rec") if "PUT" in c]
        assert puts and all(a[a.index("-m") + 1] == "120" for a in puts)  # bounded too
        wait_for(lambda: "watchdog): rental ended" in
                 Path(box["F3_HOME"], "f3.log").read_text(), 10)
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        for pid in running(str(tmp_path)):
            os.kill(pid, signal.SIGKILL)
