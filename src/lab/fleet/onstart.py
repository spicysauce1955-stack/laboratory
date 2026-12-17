"""The onstart script a fleet machine boots with, and the worker's command line.

Vast runs the onstart as root after its own ``/.launch`` init (spike §2). Ours only fetches
``worker.py`` through one pre-signed GET — curl, then wget, then python3's urllib, since images
differ in what they ship (spike §4) — and starts it detached under ``nohup``, logging to
``/var/log/lab-worker.log``. The worker itself never lives in the instance record, only a URL that
expires, and nothing else secret-shaped does either: the instance record (onstart and env) is
readable by anyone holding the account key.

A restart loop wraps the worker: it exits 0 only once its rental is ended, so any other exit is a
crash, and a restarted worker re-arms its deadline watchdog first thing — once ``deadline_at`` has
passed, the next start ends the rental at once.
"""

from __future__ import annotations

import shlex

#: The plan's budget for the script (Vast's own limit is 16 KB).
MAX_ONSTART_CHARS = 3500
WORKER_PATH = "/root/lab-fleet-worker.py"
LOG_PATH = "/var/log/lab-worker.log"

_TEMPLATE = """#!/bin/sh
# lab fleet onstart: fetch the worker (one pre-signed GET) and start it detached.
L={log}
W={worker}
U={url}
echo "lab-fleet onstart $(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"$L"
if ! command -v python3 >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  (apt-get update -qq && apt-get install -y -qq --no-install-recommends \\
    python3 ca-certificates) >>"$L" 2>&1
fi
get() {{
  curl -fsS --retry 3 --retry-delay 3 -o "$W" "$U" && return 0
  wget -q -O "$W" "$U" && return 0
  python3 -c 'import sys, urllib.request as r
u, w = sys.argv[1:3]
d = r.urlopen(u, timeout=60).read()
open(w, "wb").write(d)' "$U" "$W"
}}
n=0
until get; do
  n=$((n+1)); [ "$n" -ge 6 ] && {{ echo "lab-fleet: worker fetch failed" >>"$L"; exit 1; }}
  sleep 10
done
R='until python3 "$0" "$@"; do echo "lab-fleet: worker exit $?, restart" >&2; sleep 15; done'
nohup sh -c "$R" "$W" {args} >>"$L" 2>&1 </dev/null &
echo "lab-fleet: worker started" >>"$L"
"""


def worker_args(
    *,
    machine_key: str,
    assign_url: str,
    status_url: str,
    deadline_epoch: float,
    deadman_s: float,
    run_id: str,
) -> list[str]:
    """The worker's argv (after ``worker.py``): one place that pins the laptop/worker contract."""
    return [
        "--machine-key", machine_key,
        "--assign-url", assign_url,
        "--status-url", status_url,
        "--deadline-epoch", repr(float(deadline_epoch)),
        "--deadman-s", repr(float(deadman_s)),
        "--run-id", run_id,
    ]


def build_onstart(
    worker_url: str,
    args: list[str],
    *,
    worker_path: str = WORKER_PATH,
    log_path: str = LOG_PATH,
) -> str:
    """A POSIX ``sh`` onstart (≤ 3,500 chars) that fetches ``worker_url`` and runs
    ``python3 worker.py <args>`` under ``nohup`` with a restart-on-crash loop."""
    if not worker_url.startswith(("https://", "http://")):
        raise ValueError("worker_url must be an http(s) pre-signed URL")
    script = _TEMPLATE.format(
        log=shlex.quote(log_path),
        worker=shlex.quote(worker_path),
        url=shlex.quote(worker_url),
        args=" ".join(shlex.quote(a) for a in args),
    )
    if len(script) > MAX_ONSTART_CHARS:
        raise ValueError(
            f"onstart is {len(script)} chars, over the {MAX_ONSTART_CHARS:,} budget"
        )
    return script
