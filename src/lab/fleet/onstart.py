"""The script a fleet machine boots with, and the worker's command line.

Vast runs the onstart as root after its own ``/.launch`` init (spike §2). Ours writes a small
supervisor script and starts it detached under ``nohup``, logging to ``/var/log/lab-worker.log``.
The supervisor:

* fetches ``worker.py`` through its pre-signed GET — curl, then wget, then python3's urllib, since
  images differ in what they ship (spike §4) — retrying **forever** with backoff capped at 60 s,
  since an R2 or network blip must not leave the box unsupervised;
* runs the worker in a restart loop: the worker exits 0 only once its rental is ended, so any
  other exit is a crash, and a restarted worker re-arms its watchdog first thing;
* is the **last resort** once the boot deadline (``--deadline-epoch``) has passed and no worker is
  running — the fetch never succeeded, or the worker cannot start (no python3) or keeps crashing:
  it ends the rental itself with the same ``DELETE /api/v0/instances/$CONTAINER_ID/`` the worker
  uses (ruling R8), via curl then wget, until it lands. A worker whose slice was extended and that
  then crashes past the boot deadline is ended too: a crashing worker is not one to keep paying.

The script names ``$CONTAINER_ID``/``$CONTAINER_API_KEY`` (Vast puts them in the onstart's env)
and embeds no key: the instance record (onstart and env) is readable by anyone holding the
account key. The only credential in it is the worker's pre-signed URL (scoped, expiring), and the
worker's own URLs in its arguments.

**RunPod and Salad** (``provider=``; :mod:`lab.fleet.boot` wraps each) boot from the same
supervisor, with their own last resort (``bye``):

* the script is the **container's main process** (RunPod runs it with ``bash -c`` as PID 1, Salad
  through a short command that fetches it), so it runs the supervisor in the foreground with
  ``exec``: a detached one would end the container -- and with RunPod's ``terminateOnExit``,
  the pod -- the moment the script returned;
* it first takes ``flock`` on the worker lock (``$LAB_FLEET_WORKER_LOCK``, default
  :data:`WORKER_LOCK`), held for the supervisor's and the worker's lives. Run again while that
  worker lives (Salad may restart a container), it waits on it instead of starting another, and
  then exits 1: it has started nothing. An image without ``flock`` runs unlocked;
* RunPod's ``bye`` DELETEs its own pod with the pod-scoped key RunPod injects
  (``DELETE $LAB_FLEET_RUNPOD_API/pods/$RUNPOD_POD_ID``, default ``https://api.runpod.io/v2``;
  done on 204 or 404), the key read by curl from stdin, never on argv. It is bounded: six
  attempts of at most 30 s each on a 2-30 s backoff (the worker's ``END_DELAYS``), then it
  exits 1 -- and at once,
  sending nothing, without the key or the pod id. Exiting is the next layer (spec 7.5): RunPod
  removes a pod whose main process exits (``terminateOnExit``). For the same reason a worker
  whose own DELETE round failed (it exits ``worker.END_FAILED_EXIT``) is not restarted: the
  supervisor exits 1;
* Salad has no such call: its ``bye`` exits 1 (the loop's teardown and the watcher destroy the
  group), and so does its supervisor once the worker has ended
  (``worker.NO_SELF_STOP_EXIT``), instead of restarting it.
"""

from __future__ import annotations

import math
import os
import shlex

from lab.fleet.worker import END_FAILED_EXIT, NO_SELF_STOP_EXIT

#: The budget for the script. Vast's own limit is 16 KB: "``--onstart-cmd`` is limited to
#: 16KB" (https://docs.vast.ai/cli/commands, ``vastai create instance``; vastai-sdk 1.0.13 itself
#: states no limit), so 12,000 leaves a quarter of it spare. The plan's 3,500 left 258
#: characters at the first live run -- the three pre-signed URLs are most of the script and grow
#: with the R2 endpoint and bucket name (final review). Counted in bytes, as Vast's is.
MAX_ONSTART_CHARS = 12000
WORKER_PATH = "/root/lab-fleet-worker.py"
LOG_PATH = "/var/log/lab-worker.log"
#: RunPod's and Salad's worker lock (``$LAB_FLEET_WORKER_LOCK`` overrides it).
WORKER_LOCK = "/tmp/lab-fleet-worker.lock"

# The script is assembled from parts. Vast's (head, supervisor with its bye and run loop, the
# detached launch) are the onstart as it always was, byte for byte; ``test_boot_sizes`` pins it.
_VAST_HEAD = """#!/bin/sh
# lab fleet onstart: a detached supervisor fetches the worker (pre-signed GET) and keeps it
# running; past the deadline with no healthy worker it ends the rental itself.
L={log}
S={supervisor}
echo "lab-fleet onstart $(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"$L"
"""

_LOCKED_HEAD = """#!/bin/sh
# lab fleet boot ({title}): the container's main process. It takes the worker lock, then runs
# the supervisor in the foreground: it fetches the worker (pre-signed GET) and keeps it
# running; past the deadline with no healthy worker, {last_resort}.
L={log}
S={supervisor}
echo "lab-fleet boot $(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"$L"
K=${{LAB_FLEET_WORKER_LOCK:-{lock}}}
if command -v flock >/dev/null 2>&1; then
  exec 9>"$K"
  if ! flock -n 9; then
    echo "lab-fleet: a worker already runs on this box: waiting for it to end, starting none" >>"$L"
    flock 9
    exit 1
  fi
fi
"""

_SUPERVISOR = """cat >"$S" <<'EOS'
W=$1 U=$2 D=$3
shift 3
over() {{ [ "$(date +%s)" -ge "$D" ]; }}
{bye}command -v python3 >/dev/null 2>&1 || (export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq --no-install-recommends python3 ca-certificates)
t=5
until curl -fsS -m 120 -o "$W" "$U" || wget -q -T 60 -t 1 -O "$W" "$U" || python3 -c 'import sys
import urllib.request as r
u, w = sys.argv[1:3]
d = r.urlopen(u, timeout=60).read()
open(w, "wb").write(d)' "$U" "$W"; do
  over && bye
  echo "lab-fleet: worker fetch failed, retry in $t s"; sleep "$t"
  t=$((t * 2)); [ "$t" -le 60 ] || t=60
done
{run}EOS
"""

# bye(): what the supervisor does when no healthy worker is left (and, on Salad, when the worker
# has ended). Inserted verbatim (not formatted): single braces are the shell's.
_BYE = {
    "vast": """bye() {
  echo "lab-fleet: deadline passed, no healthy worker: ending the rental"
  A="https://console.vast.ai/api/v0/instances/$CONTAINER_ID/"
  H="Authorization: Bearer $CONTAINER_API_KEY" B="$W.end" Y='"success": *true'
  while :; do
    : >"$B"
    c=$(printf '%s\\n' "$H" | curl -sS -m 120 -o "$B" -w '%{http_code}' -X DELETE -H @- \\
      -H 'Content-Type: application/json' -d '{}' "$A")
    case "$c" in 200) grep -q "$Y" "$B" && exit 0;; 404) grep -q no_such_instance "$B" && exit 0;; esac
    # wget takes headers only on argv (curl reads the key from stdin)
    wget -q -T 60 -t 1 -O "$B" --method=DELETE --header="$H" --body-data='{}' "$A" &&
      grep -q "$Y" "$B" && exit 0
    echo "lab-fleet: end rental failed ($c)"; sleep 30
  done
}
""",
    "runpod": """bye() {
  echo "lab-fleet: deadline passed, no healthy worker: ending the pod"
  if [ -z "$RUNPOD_POD_ID" ] || [ -z "$RUNPOD_API_KEY" ]; then
    echo "lab-fleet: RUNPOD_POD_ID/RUNPOD_API_KEY not in the environment: exiting 1"
    exit 1
  fi
  A="${LAB_FLEET_RUNPOD_API:-https://api.runpod.io/v2}/pods/$RUNPOD_POD_ID"
  H="Authorization: Bearer $RUNPOD_API_KEY"
  # Bounded: 6 attempts, 30 s each per tool (a DELETE is idempotent: a later 404 is done), so
  # even a hanging API is given up on in ~7 min, well inside the pod's lease.
  for s in 2 4 8 16 30 -; do
    c=$(printf '%s\\n' "$H" | curl -sS -m 30 -o /dev/null -w '%{http_code}' -X DELETE -H @- "$A")
    case "$c" in 204|404) exit 0;; esac
    # wget takes headers only on argv (curl reads the key from stdin)
    wget -q -T 30 -t 1 -O /dev/null --method=DELETE --header="$H" "$A" && exit 0
    echo "lab-fleet: end pod failed ($c)"
    [ "$s" = - ] || sleep "$s"
  done
  echo "lab-fleet: could not delete the pod: exiting 1 (RunPod removes the pod once we exit)"
  exit 1
}
""",
    "salad": """bye() {
  echo "lab-fleet: no healthy worker will run here: exiting 1"
  echo "lab-fleet: Salad cannot end its own billing: the loop or the watcher destroys the group"
  exit 1
}
""",
}

# The worker's restart loop: its exit 0 means its rental is ended; anything else is a crash.
_RUN_RESTART = """until python3 "$W" "$@"; do
  echo "lab-fleet: worker exited $?"
  over && bye
  sleep 15
done
"""
# Salad's: a worker that has ended (it exits NO_SELF_STOP_EXIT) is not restarted, and the box
# always ends non-zero.
_RUN_SALAD = f"""until python3 "$W" "$@"; do
  c=$?
  echo "lab-fleet: worker exited $c"
  [ "$c" -eq {NO_SELF_STOP_EXIT} ] && bye
  over && bye
  sleep 15
done
bye
"""
# RunPod's: a worker whose round of DELETEs failed (it exits END_FAILED_EXIT) is not restarted:
# the box exits non-zero at once, and RunPod removes a pod whose main process exits.
_RUN_RUNPOD = f"""until python3 "$W" "$@"; do
  c=$?
  echo "lab-fleet: worker exited $c"
  if [ "$c" -eq {END_FAILED_EXIT} ]; then
    echo "lab-fleet: the worker could not delete its pod: exiting 1 for RunPod to remove it"
    exit 1
  fi
  over && bye
  sleep 15
done
"""
_RUN = {"vast": _RUN_RESTART, "runpod": _RUN_RUNPOD, "salad": _RUN_SALAD}

_VAST_LAUNCH = """nohup sh "$S" {worker} {url} {deadline} {args} >>"$L" 2>&1 </dev/null &
echo "lab-fleet: supervisor started" >>"$L"
"""
# ``exec``: the supervisor becomes the container's main process and holds the lock (fd 9).
_LOCKED_LAUNCH = """exec sh "$S" {worker} {url} {deadline} {args} >>"$L" 2>&1 </dev/null
"""

_TITLES = {"runpod": "RunPod", "salad": "Salad"}
_LAST_RESORT = {"runpod": "it ends its own pod", "salad": "it exits non-zero"}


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
    deadline_epoch: float | None = None,
    worker_path: str = WORKER_PATH,
    log_path: str = LOG_PATH,
    provider: str = "vast",
    max_bytes: int | None = MAX_ONSTART_CHARS,
) -> str:
    """A POSIX ``sh`` boot script (≤ ``max_bytes``; ``None``: no limit): a supervisor fetches
    ``worker_url``, runs ``python3 worker.py <args>`` with a restart-on-crash loop, and ends the
    rental itself (``provider``'s ``bye``) once ``deadline_epoch`` has passed with no worker
    running. On Vast it is the onstart, its supervisor ``nohup``ed and detached; on RunPod and
    Salad it is the container's main process, locked and in the foreground (module docstring).
    The deadline defaults to the ``--deadline-epoch`` in ``args``; without one there is no last
    resort, so it is refused."""
    if provider not in _BYE:
        raise ValueError(f"no boot script for provider {provider!r}")
    if not worker_url.startswith(("https://", "http://")):
        raise ValueError("worker_url must be an http(s) pre-signed URL")
    if deadline_epoch is None and "--deadline-epoch" in args[:-1]:
        deadline_epoch = float(args[args.index("--deadline-epoch") + 1])
    if deadline_epoch is None or not math.isfinite(deadline_epoch):
        raise ValueError("build_onstart needs a finite deadline (--deadline-epoch in args)")
    vast = provider == "vast"
    paths = {
        "log": shlex.quote(log_path),
        "supervisor": shlex.quote(os.path.splitext(worker_path)[0] + "-supervisor.sh"),
    }
    head = (_VAST_HEAD.format(**paths) if vast else _LOCKED_HEAD.format(
        title=_TITLES[provider], last_resort=_LAST_RESORT[provider], lock=WORKER_LOCK, **paths))
    supervisor = _SUPERVISOR.format(bye=_BYE[provider], run=_RUN[provider])
    launch = (_VAST_LAUNCH if vast else _LOCKED_LAUNCH).format(
        worker=shlex.quote(worker_path),
        url=shlex.quote(worker_url),
        deadline=int(deadline_epoch),
        args=" ".join(shlex.quote(a) for a in args),
    )
    script = head + supervisor + launch
    size = len(script.encode())
    if max_bytes is not None and size > max_bytes:
        what = "onstart" if vast else f"the {_TITLES[provider]} boot script"
        raise ValueError(f"{what} is {size:,} bytes, over the {max_bytes:,} budget")
    return script
