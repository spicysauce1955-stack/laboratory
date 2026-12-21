"""What a rented machine boots with, per provider: a :class:`BootPayload`.

* **Vast:** the onstart (:func:`lab.fleet.onstart.build_onstart`), byte for byte as it always
  was, inside Vast's 16 KB onstart limit (our budget: 12,000 bytes).
* **RunPod:** the same supervisor as the pod's command (``["bash", "-c", <script>]``), run as
  the container's main process, locked and in the foreground. The create body may be 100 KB;
  the script's budget is 90,000 bytes.
* **Salad:** each container command argument is capped at 1,000 characters, so the full script
  lives in R2 (``FleetStore.boot_key(m)`` = ``fleet/<run>/machines/<m>/boot.sh``, uploaded by
  the loop before the create) and the command (:func:`salad_command`) only fetches it through a
  pre-signed GET (the URL an element of its own; on an image with no fetcher and no python3
  it apt-gets python3 first) and runs it. Salad may restart a container: the command fetches again, and
  the script's worker lock keeps a re-run from starting a second worker.

RunPod's and Salad's workers are told their provider (``--provider``), which is how each ends
its own rental (:mod:`lab.fleet.worker`); Vast's argv is as it always was (the worker's default).
Pure: no I/O. The URLs are pre-signed and scoped; nothing here may be logged whole.
"""

from __future__ import annotations

from lab.fleet.onstart import LOG_PATH, MAX_ONSTART_CHARS, WORKER_PATH, build_onstart
from lab.fleet.providers.base import BootPayload

#: Each provider's limit: Vast's onstart, RunPod's script (its create body may be 100 KB), and
#: each element of Salad's container command (its full script lives in R2, with no limit).
MAX_BOOT_BYTES = {"vast": MAX_ONSTART_CHARS, "runpod": 90000, "salad": 1000}

#: Providers whose command cannot carry the script: it is fetched from R2.
_FETCHES = frozenset({"salad"})

#: The ``$0`` of Salad's command (``bash -c <script> $0 $1``): a name, so that the URL is only
#: ever ``$1`` -- bash prefixes its own error messages with ``$0``, and the container log keeps
#: them.
SALAD_ARGV0 = "lab-fleet-boot"

# Salad's command script, run as ``bash -c <script> lab-fleet-boot <url>`` (the pre-signed URL is
# ``$1``, an element of its own: the script's element is the same whatever the URL's length).
# It fetches the boot script with curl, then wget, then python3's urllib, to a file of its own
# run (``$$``: a re-run never overwrites a script another run is still reading), then runs it.
# An image may ship none of the three -- nvidia/cuda's base images have no curl, no wget and no
# python3, which is how the first live Salad run (2026-12-21) retried its fetch for 16 minutes
# and never started a worker -- so when curl and wget fail and **python3 is missing** (the boot
# path needs it next anyway) and apt-get is there, it installs python3 and ca-certificates
# (non-interactively; https to R2 needs the CA bundle) and fetches with python3 at once. An
# image that has python3 never installs anything: a fetch that fails there (a 403, an expired
# URL, R2 down) is only retried. It installs once; an install that failed -- not root, no
# network, or a hung mirror or held dpkg lock, which ``timeout 300`` ends (bare where the image
# has no ``timeout``) -- is logged as such and tried again the next round. With nothing to fetch
# or install with, it logs and retries, with backoff capped at 60 s (a blip must not end the
# box). Salad's security filter rejects a command where curl, wget or perl comes right after
# ``;``, ``|`` or ``||`` ("Specifying a Command"), so each fetcher starts a line of its own
# inside a function, and a fetch that worked returns through ``&&`` (Task 8 part B; the
# predicate is :func:`lab.fleet.providers.salad.filter_hazard`).
_SALAD_FETCH = (
    'u=$1 f=${TMPDIR:-/tmp}/lab-fleet-boot.$$.sh t=5 a=\n'
    "p(){ python3 -c 'import sys,urllib.request as r;"
    'open(sys.argv[2],"wb").write(r.urlopen(sys.argv[1],timeout=60).read())'
    "' \"$u\" \"$f\";}\n"
    "i(){ w=;command -v timeout >/dev/null&&w='timeout 300'\n"
    'echo "lab-fleet: no python3: apt-get install python3 ca-certificates"\n'
    'export DEBIAN_FRONTEND=noninteractive\n'
    '$w apt-get update -qq&&$w apt-get install -y -qq --no-install-recommends python3 '
    'ca-certificates&&a=1&&return\n'
    'echo "lab-fleet: apt-get failed (not root? no network? hung or locked: timeout 300 s)"'
    ';return 1;}\n'
    'g(){\n'
    'curl -fsS -m 120 -o "$f" "$u"&&return\n'
    'wget -q -T 60 -t 1 -O "$f" "$u"&&return\n'
    '[ -z "$a" ]&&command -v apt-get >/dev/null&&! command -v python3 >/dev/null&&{ i||return;}\n'
    'p\n'
    '}\n'
    'until g;do '
    'echo "lab-fleet: boot fetch failed, retry in $t s";sleep $t;t=$((t*2));[ $t -le 60 ]||t=60;'
    'done;exec bash "$f"'
)


def fetches(provider: str) -> bool:
    """Whether ``provider``'s machines fetch their boot script from R2 (Salad's do)."""
    return provider in _FETCHES


def salad_command(fetch_url: str) -> list[str]:
    """Salad's container command: ``["bash", "-c", <fetch-and-exec>, SALAD_ARGV0, fetch_url]``,
    fetching the boot script through ``fetch_url`` (a pre-signed GET, the script's ``$1``).
    :class:`ValueError` when an element is over Salad's per-argument limit
    (``MAX_BOOT_BYTES["salad"]``)."""
    if not fetch_url.startswith(("https://", "http://")):
        raise ValueError("fetch_url must be an http(s) pre-signed URL")
    cmd = ["bash", "-c", _SALAD_FETCH, SALAD_ARGV0, fetch_url]
    size, limit = max(len(e.encode()) for e in cmd), MAX_BOOT_BYTES["salad"]
    if size > limit:
        raise ValueError(f"Salad's command has an argument of {size:,} bytes, over its "
                         f"{limit:,} per argument")
    return cmd


def payload_for(
    provider: str,
    *,
    worker_url: str,
    worker_args: list[str],
    fetch_url: str | None,
    worker_path: str = WORKER_PATH,
    log_path: str = LOG_PATH,
) -> BootPayload:
    """What a machine on ``provider`` boots with: the script (``worker_args`` must carry the
    boot ``--deadline-epoch``) and, for a provider that fetches it (:func:`fetches`),
    ``fetch_url``, the pre-signed GET of where the loop uploads that script. Refused
    (:class:`ValueError`) over the provider's limit (:data:`MAX_BOOT_BYTES`), for a provider
    with no boot script, and when ``fetch_url`` is given to a provider that never fetches or
    missing for one that does. ``worker_path``/``log_path``: where the box keeps the worker and
    its log (tests)."""
    if provider not in MAX_BOOT_BYTES:
        raise ValueError(f"no boot script for provider {provider!r}")
    if fetches(provider) and fetch_url is None:
        raise ValueError(f"{provider} boots from a fetched script: it needs a fetch URL")
    if not fetches(provider) and fetch_url is not None:
        raise ValueError(f"{provider} carries its boot script inline: no fetch URL")
    if provider == "vast":  # its argv as it always was: the worker's default provider
        args, limit = worker_args, MAX_BOOT_BYTES["vast"]
    elif fetch_url is None:  # RunPod: the script is the command
        args, limit = [*worker_args, "--provider", provider], MAX_BOOT_BYTES[provider]
    else:  # Salad: the script lives in R2; the command that fetches it must fit
        salad_command(fetch_url)
        args, limit = [*worker_args, "--provider", provider], None
    script = build_onstart(worker_url, args, worker_path=worker_path, log_path=log_path,
                           provider=provider, max_bytes=limit)
    return BootPayload(script=script, fetch_url=fetch_url)
