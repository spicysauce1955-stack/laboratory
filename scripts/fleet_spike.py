#!/usr/bin/env python3
"""Operator spike (Task 1 of the Vast-fleet plan): one direct Vast rental's lifecycle, measured.

NOT part of the ``lab`` package. **PAID** — every invocation rents one real Vast machine.

What one invocation does:

1. Snapshot the account's rentals (read-only) and remember every id that is not ours.
2. Search the cheapest single-GPU offer (``reliability>=0.95``, CUDA >= ``--cuda``, price cap).
3. Put a stage-2 script and an input object in R2 under ``fleet-spike/<job_id>/`` and pre-sign
   one GET per object and one PUT per status report (1 h expiry). Nothing else is shipped: the
   box never sees an R2 key or the account's Vast key.
4. ``create_instance`` with label ``lab-laboratory-<job_id>-m01`` and an onstart (stage 1) that
   bootstraps curl/python3 if absent, fetches stage 2 via its pre-signed GET and runs it. Stage 2
   reports env-var *names* and tool presence, tests pre-signed GET/PUT with curl and python3,
   waits 60 s, then ends the rental by ``--end-method``: ``api`` (DELETE on itself with the
   Vast-injected per-instance ``CONTAINER_API_KEY``) or ``poweroff`` (the poweroff/shutdown
   chain). Each step reports to R2 *before* it runs, so a step that kills the box is still timed.
5. Poll the account's rentals (the paged v1 listing) every 15 s (all Vast calls >= 2 s apart) and R2 every 5 s, recording
   timestamps, until the rental vanishes or the observation window ends.
6. ``finally`` (SIGINT/SIGTERM/SIGHUP ignored from here on): destroy every rental this process
   created *plus any listed under the run's fresh label* (an interrupted create can commit with
   its id never recorded), by id, up to 3 attempts >= 2 s apart; verify by listing that no rental
   with our label remains (twice, a poll apart, if a create never returned); delete the R2
   prefix; re-check that every rental that was not ours is still listed (read-only); always
   write the results file; exit 3 if teardown was not verified.

Secrets: nothing secret is printed or written. Every string that leaves this process goes through
:func:`safe` (``lab.redact`` + query strings stripped from URLs); pre-signed URLs only ever exist
inside the stage-1/stage-2 texts handed to Vast/R2. The box reports env-var *names*, never values.

Usage (from the repo root)::

    .venv/bin/python scripts/fleet_spike.py --dry-run
    .venv/bin/python scripts/fleet_spike.py --image vastai/base-image:cuda-12.8.1-auto \\
        --end-method api --out /path/run1.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import signal
import sys
import time
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
PROJECT = "laboratory"
VAST_MIN_GAP_S = 2.0  # shared account: our Vast API calls stay >= 2 s apart
VAST_POLL_S = 15.0  # and we never poll it faster than this
R2_POLL_S = 5.0
PRESIGN_TTL_S = 3600
OTHER_PROJECT_PREFIX = "lab-break-hashes-"
VAST_API = "https://console.vast.ai/api/v0/instances"

# Fields of an instance/offer row that are safe to record. Never dump a whole row: rows carry
# ``onstart`` (SkyPilot writes the account API key into it), ``extra_env`` and ``jupyter_token``.
INSTANCE_FIELDS = (
    "id", "label", "actual_status", "cur_state", "intended_status", "next_state", "status_msg",
    "dph_total", "dph_base", "storage_cost", "storage_total_cost", "disk_space", "start_date",
    "end_date", "uptime_mins", "machine_id", "host_id", "gpu_name", "image_uuid", "image_runtype",
    "inet_down_billed", "inet_up_billed", "inet_down_cost", "inet_up_cost", "geolocation",
    "cuda_max_good", "driver_version", "reliability2", "is_bid", "time_remaining",
)
OFFER_FIELDS = (
    "id", "ask_contract_id", "machine_id", "host_id", "gpu_name", "dph_total", "dph_base",
    "storage_cost", "reliability", "reliability2", "cuda_max_good", "driver_version", "inet_down",
    "inet_down_cost", "inet_up_cost", "geolocation", "disk_space", "compute_cap", "min_bid",
    "verification", "hosting_type", "static_ip", "cpu_cores_effective", "cpu_ram",
)

_URL_QUERY = re.compile(r"(https?://[^\s'\"?]+)\?[^\s'\"]*")


def safe(text: object, limit: int = 2000) -> str:
    """Printable, secret-free rendering of anything (exception, response body, box report)."""
    from lab.redact import redact

    s = _URL_QUERY.sub(r"\1?<query-redacted>", redact(str(text)))
    return s if len(s) <= limit else s[:limit] + "…"


def scrub(obj: Any) -> Any:
    """Recursively pass every string of a JSON-able object through :func:`safe`, and mask every
    value whose *key* names a credential.

    The second half is load-bearing: ``create_instance`` answers with ``instance_api_key`` (the
    new box's own key), and a bare 64-hex value carries no shape :func:`safe` could recognise —
    only its key says what it is. The first version of this script masked it in the log line
    (whole-dict repr) but wrote it into the results JSON.
    """
    from lab.redact import sensitive_name

    if isinstance(obj, str):
        return safe(obj)
    if isinstance(obj, dict):
        return {str(k): ("…REDACTED…" if sensitive_name(str(k)) and v not in (None, "")
                         else scrub(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub(v) for v in obj]
    return obj


def project(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    out = {k: row.get(k) for k in fields if k in row}
    if "status_msg" in out and out["status_msg"] is not None:
        out["status_msg"] = safe(out["status_msg"], 240)
    return out


def new_job_id() -> str:
    """Real-shaped lab job id (``YYYYMMDD-HHMMSS-xxxxxx``, UTC)."""
    return f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, msg: str) -> None:
        line = f"[spike {datetime.now(timezone.utc).strftime('%H:%M:%S')}] {safe(msg)}"
        self.lines.append(line)
        print(line, file=sys.stderr, flush=True)


say = Log()


class PacedVast:
    """The vastai-sdk client with every call >= VAST_MIN_GAP_S apart and timed."""

    def __init__(self, client: Any) -> None:
        self._c = client
        self._last = 0.0
        self.calls: list[dict[str, Any]] = []

    def call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        wait = self._last + VAST_MIN_GAP_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        t0 = time.time()
        ok = False
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                out = getattr(self._c, name)(*args, **kwargs)
            ok = True
            return out
        finally:
            self._last = time.monotonic()
            self.calls.append({"call": name, "t": round(t0, 3), "s": round(time.time() - t0, 3),
                               "ok": ok})


def http_error_detail(e: BaseException) -> dict[str, Any]:
    """Status code and body of a requests HTTPError (the SDK raise_for_status()es), secret-free."""
    resp = getattr(e, "response", None)
    out: dict[str, Any] = {"type": type(e).__name__, "error": safe(e, 400)}
    if resp is not None:
        out["status_code"] = getattr(resp, "status_code", None)
        try:
            out["body"] = safe(resp.text, 600)
        except Exception:  # noqa: BLE001 — best-effort diagnostics only
            pass
    return out


# --------------------------------------------------------------------------------------------
# What runs on the box
# --------------------------------------------------------------------------------------------

STAGE1 = r"""#!/bin/bash
# lab fleet spike, stage 1 (job @@JOB@@): bootstrap curl+python3 if absent, fetch stage 2.
T0=$(date +%s.%N)
echo "lab-spike stage1 start t=$T0"
HAD=""; for t in curl wget python3 nvcc nvidia-smi apt-get; do
  command -v $t >/dev/null 2>&1 && HAD="$HAD $t"; done
NEED=""; command -v curl >/dev/null 2>&1 || NEED="$NEED curl"
command -v python3 >/dev/null 2>&1 || NEED="$NEED python3"
B0=$(date +%s.%N); BR=skip
if [ -n "$NEED" ]; then export DEBIAN_FRONTEND=noninteractive
  (apt-get -o DPkg::Lock::Timeout=180 update -qq && apt-get -o DPkg::Lock::Timeout=180 install \
    -y -qq --no-install-recommends ca-certificates$NEED) >/var/log/lab-spike-apt.log 2>&1; BR=$?
fi
B1=$(date +%s.%N)
echo "lab-spike stage1 had=[$HAD] installed=[$NEED] rc=$BR"
S2=/root/lab-spike-stage2.sh
curl -fsS --retry 8 --retry-all-errors --retry-delay 3 -o $S2 '@@STAGE2_URL@@' || python3 -c \
 'import sys,urllib.request as u;open(sys.argv[2],"wb").write(u.urlopen(sys.argv[1],timeout=60).read())' \
 '@@STAGE2_URL@@' $S2 || { echo "lab-spike stage2 fetch failed"; exit 1; }
T0="$T0" B0="$B0" B1="$B1" BR="$BR" HAD="$HAD" NEED="$NEED" exec bash $S2
"""

STAGE2 = r"""#!/bin/bash
# lab fleet spike, stage 2 (job @@JOB@@, end method @@MODE@@). Reports names, never values.
L=/var/log/lab-spike.log
now() { date +%s.%N; }
log() { echo "lab-spike $*"; echo "$(now) $*" >>"$L"; }
clean() { tr -d '"\\' | tr '\n\r\t' '   ' | tr -cd '[:print:]' | cut -c1-"${1:-200}"; }
declare -A U
@@URLS@@
put() { curl -sS -o /dev/null -w '%{http_code}' --retry 3 --retry-delay 2 -X PUT \
  --upload-file "$2" "${U[$1]}" 2>/dev/null; true; }
status() { printf '%s\n' "$2" >"/tmp/ls-$1.json"; put "$1" "/tmp/ls-$1.json"; }
if [ -e /root/.lab-spike-ran ]; then
  status rerun "{\"event\":\"rerun\",\"t\":$(now)}" >/dev/null; log "rerun"; exit 0
fi
touch /root/.lab-spike-ran
T1=$(now); log "stage2 start"
ENVN=$(python3 -c 'import os; print(" ".join(sorted(os.environ)))' 2>/dev/null | clean 3000)
[ -n "$ENVN" ] || ENVN=$(compgen -e | sort | tr '\n' ' ' | clean 3000)
P1N=$(python3 -c '
d=open("/proc/1/environ","rb").read().split(b"\0")
print(" ".join(sorted(x.split(b"=",1)[0].decode("ascii","replace") for x in d if b"=" in x)))' \
  2>/dev/null | clean 3000)
ETCN=$(grep -c -E '^(export )?CONTAINER_API_KEY=' /etc/environment 2>/dev/null)
[ -n "$CONTAINER_ID" ] && HID=1 || HID=0
[ -n "$CONTAINER_API_KEY" ] && HKEY=1 || HKEY=0
[ "$LAB_SPIKE_JOB" = "@@JOB@@" ] && ENVOK=1 || ENVOK=0
PID1=$(tr '\0' ' ' </proc/1/cmdline 2>/dev/null | clean 120)
GPU=$(nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader 2>&1 \
  | head -1 | clean 120)
NVCC=$(nvcc --version 2>/dev/null | tail -1 | clean 100)
NVRTC=$( (ls /usr/local/cuda/lib64/libnvrtc.so* 2>/dev/null; ldconfig -p 2>/dev/null \
  | grep -o '/[^ ]*libnvrtc.so[^ ]*') | head -1 | clean 160)
PYV=$( (python3 -V 2>&1; command -v python3) | tr '\n' ' ' | clean 120)
OSV=$( (. /etc/os-release 2>/dev/null; echo "$PRETTY_NAME") | clean 80)
CAPS=$(grep CapEff /proc/self/status 2>/dev/null | awk '{print $2}' | clean 20)
CORES=$(nproc 2>/dev/null); MEMK=$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null)
G=$(curl -sS -o /tmp/ls-in.txt -w '%{http_code} %{time_total}' "${U[get_input]}" 2>/dev/null)
GSHA=$(sha256sum /tmp/ls-in.txt 2>/dev/null | cut -c1-64)
[ "$GSHA" = "@@INPUT_SHA@@" ] && GOK=1 || GOK=0
cat >/tmp/ls-py.py <<'PY'
import hashlib, sys, time, urllib.request
g, p, want = sys.argv[1:4]
out, t = [], time.time()
try:
    with urllib.request.urlopen(g, timeout=30) as r:
        b = r.read()
        out += ["get=%s" % r.status, "sha_ok=%d" % (hashlib.sha256(b).hexdigest() == want)]
except Exception as e:
    out.append("get_err=%s:%s" % (type(e).__name__, str(e)[:80]))
try:
    rq = urllib.request.Request(p, data=b'{"event":"python_put"}', method="PUT")
    with urllib.request.urlopen(rq, timeout=30) as r:
        out.append("put=%s" % r.status)
except Exception as e:
    out.append("put_err=%s:%s" % (type(e).__name__, str(e)[:80]))
out += ["s=%.2f" % (time.time() - t), "v=%d.%d" % sys.version_info[:2]]
print(" ".join(out))
PY
PYR=$(python3 /tmp/ls-py.py "${U[get_input]}" "${U[py]}" "@@INPUT_SHA@@" 2>&1 | tail -1 | clean 240)
BOOT="{\"event\":\"boot\",\"job\":\"@@JOB@@\",\"mode\":\"@@MODE@@\",\"t0_stage1\":${T0:-null},\
\"t_bootstrap_start\":${B0:-null},\"t_bootstrap_end\":${B1:-null},\"bootstrap_rc\":\"$BR\",\
\"tools_before\":\"$HAD\",\"installed\":\"$NEED\",\"t_stage2\":$T1,\"env_names\":\"$ENVN\",\
\"pid1_env_names\":\"$P1N\",\"etc_environment_has_container_api_key\":\"$ETCN\",\
\"has_container_id\":$HID,\"has_container_api_key\":$HKEY,\"lab_env_ok\":$ENVOK,\
\"pid1_cmdline\":\"$PID1\",\"uid\":\"$(id -u)\",\"cap_eff\":\"$CAPS\",\"cores\":\"$CORES\",\
\"mem_kb\":\"$MEMK\",\"gpu\":\"$GPU\",\"nvcc\":\"$NVCC\",\"nvrtc\":\"$NVRTC\",\"python\":\"$PYV\",\
\"os\":\"$OSV\",\"curl_get\":\"$G\",\"curl_get_sha_ok\":$GOK,\"python_test\":\"$PYR\",\
\"onstart_shell\":\"$0\",\"t_put\":$(now)}"
PC=$(status boot "$BOOT"); log "boot reported put=$PC"
sleep 60
end_poweroff() {
  i=0
  for c in "poweroff" "poweroff -f" "poweroff -ff" "shutdown -h now" "kill -TERM 1"; do
    i=$((i+1))
    status "po${i}i" "{\"event\":\"intent\",\"cmd\":\"$c\",\"t\":$(now)}" >/dev/null
    log "running: $c"; o=$($c 2>&1); rc=$?; o=$(printf '%s' "$o" | head -c 400 | clean 200)
    sleep 10
    status "po${i}r" "{\"event\":\"result\",\"cmd\":\"$c\",\"rc\":$rc,\"out\":\"$o\",\"t\":$(now)}" \
      >/dev/null
  done
}
if [ "@@MODE@@" = api ] && [ "$HKEY$HID" = 11 ]; then
  status intent "{\"event\":\"end_intent\",\"method\":\"api_delete\",\"t\":$(now),\
\"boot_put\":\"$PC\"}" >/dev/null
  A="Authorization: Bearer $CONTAINER_API_KEY"
  S1=$(curl -sS -o /dev/null -w '%{http_code}' -H "$A" "@@VAST_API@@/$CONTAINER_ID/" 2>/dev/null)
  S2=$(curl -sS -G -w '\n%{http_code}' -H "$A" --data-urlencode 'select_cols=["id"]' \
    --data-urlencode 'limit=25' "https://console.vast.ai/api/v1/instances/" 2>/dev/null \
    | python3 -c '
import json, sys
raw = sys.stdin.read().rsplit("\n", 1)
code = raw[-1].strip() if len(raw) > 1 else "?"
try:
    d = json.loads(raw[0]); x = d.get("instances") if isinstance(d, dict) else None
    print(code, len(x) if isinstance(x, list) else type(x).__name__, d.get("total_instances", "-"))
except Exception:
    print(code, "unparsed", "-")' 2>/dev/null | clean 60)
  status scope "{\"event\":\"scope\",\"t\":$(now),\"get_self\":\"$S1\",\"list_v1\":\"$S2\"}" \
    >/dev/null
  D0=$(now)
  DC=$(curl -sS -o /tmp/ls-del -w '%{http_code}' -X DELETE -H "$A" \
    -H 'Content-Type: application/json' -d '{}' "@@VAST_API@@/$CONTAINER_ID/" 2>/dev/null)
  D1=$(now)
  DB=$(python3 -c '
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    print(json.dumps({k: d.get(k) for k in ("success", "msg", "error") if k in d}))
except Exception as e:
    print("unparsed:" + type(e).__name__)' /tmp/ls-del 2>/dev/null | clean 200)
  status delete "{\"event\":\"delete_result\",\"code\":\"$DC\",\"body\":\"$DB\",\"t0\":$D0,\
\"t1\":$D1}" >/dev/null
  log "self-delete code=$DC"
  sleep 90
  status afterdelete "{\"event\":\"alive_90s_after_delete\",\"t\":$(now)}" >/dev/null
  end_poweroff
elif [ "@@MODE@@" = api ]; then
  status intent "{\"event\":\"end_intent\",\"method\":\"api_unavailable_fallback_poweroff\",\
\"t\":$(now)}" >/dev/null
  end_poweroff
else
  end_poweroff
fi
status done "{\"event\":\"done_still_alive\",\"t\":$(now)}" >/dev/null
log "stage2 done (still alive)"
"""

STATUS_KEYS = (
    "boot", "py", "intent", "scope", "delete", "afterdelete", "rerun", "done",
    *(f"po{i}{s}" for i in range(1, 6) for s in ("i", "r")),
)


def build_box_scripts(job_id: str, mode: str, urls: dict[str, str], input_sha: str,
                      stage2_url: str) -> tuple[str, str]:
    for u in (*urls.values(), stage2_url):
        if "'" in u or "\n" in u:
            raise ValueError("pre-signed URL with a quote/newline cannot be embedded")
    url_lines = "\n".join(f"U[{k}]='{v}'" for k, v in urls.items())
    stage2 = (STAGE2.replace("@@URLS@@", url_lines).replace("@@JOB@@", job_id)
              .replace("@@MODE@@", mode).replace("@@INPUT_SHA@@", input_sha)
              .replace("@@VAST_API@@", VAST_API))
    stage1 = STAGE1.replace("@@JOB@@", job_id).replace("@@STAGE2_URL@@", stage2_url)
    assert "@@" not in stage1 and "@@" not in stage2
    return stage1, stage2


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def label_for(job_id: str) -> str:
    from lab.backends.skypilot import cluster_name_for

    label = f"{cluster_name_for(job_id, project=PROJECT)}-m01"
    if not re.fullmatch(r"lab-laboratory-\d{8}-\d{6}-[0-9a-f]{6}-m01", label):
        raise SystemExit(f"refusing: label {label!r} is not the anchored spike shape")
    return label


def list_all(vast: PacedVast) -> list[dict[str, Any]]:
    """Every rental on the account through the paged v1 listing (``all_instance_rows``), never
    the SDK's ``show_instances``, which raises on a stopped rental (``start_date`` null)."""
    from lab.fleet.vast import all_instance_rows

    return all_instance_rows(vast.call, v1=hasattr(vast._c, "show_instances_v1"))


def snapshot_others(vast: PacedVast, ours: set[int]) -> dict[int, dict[str, Any]]:
    rows = list_all(vast)
    return {int(r["id"]): project(r, ("label", "actual_status", "intended_status", "gpu_name"))
            for r in rows if int(r["id"]) not in ours}


def check_others(before: dict[int, dict[str, Any]], after: dict[int, dict[str, Any]],
                 ) -> dict[str, Any]:
    bh_before = {i: r for i, r in before.items()
                 if str(r.get("label", "")).startswith(OTHER_PROJECT_PREFIX)}
    missing = [i for i in bh_before if i not in after]
    relabelled = [i for i in bh_before if i in after and after[i].get("label") != bh_before[i]
                  .get("label")]
    return {
        "break_hashes_before": len(bh_before),
        "break_hashes_after": sum(1 for r in after.values()
                                  if str(r.get("label", "")).startswith(OTHER_PROJECT_PREFIX)),
        "break_hashes_missing_after": missing,
        "break_hashes_relabelled": relabelled,
        "break_hashes_status_after": {i: after[i].get("actual_status") for i in bh_before
                                      if i in after},
        "other_ids_before": sorted(before),
        "other_ids_after": sorted(after),
    }


def search_offer(vast: PacedVast, args: argparse.Namespace) -> list[dict[str, Any]]:
    q = (f"num_gpus=1 reliability>={args.min_reliability} rentable=true rented=false "
         f"cuda_vers>={args.cuda} disk_space>={args.disk} inet_down>={args.min_inet_down} "
         f"dph_total<={args.max_dph}")
    t0 = time.time()
    offers = vast.call("search_offers", query=q, order="dph_total", limit=20, storage=args.disk)
    say(f"search_offers: {len(offers)} offers in {time.time() - t0:.2f}s for query {q!r}")
    excluded = {int(m) for m in args.exclude_machine}
    return [o for o in offers if isinstance(o, dict) and float(o.get("dph_total") or 9e9)
            <= args.max_dph and int(o.get("machine_id") or -1) not in excluded]


def find_ours(vast: PacedVast, label: str) -> list[dict[str, Any]]:
    return [r for r in list_all(vast) if r.get("label") == label]


def v1_by_label(vast: PacedVast, label: str) -> dict[str, Any]:
    cols = ["id", "actual_status", "cur_state", "intended_status", "label", "status_msg",
            "dph_total", "start_date", "image_uuid", "machine_id"]
    params = {
        "select_filters": json.dumps({"label": {"in": [label]}}),
        "order_by": json.dumps([{"col": "id", "dir": "asc"}]),
        "limit": 25,
        "select_cols": json.dumps(cols),
    }
    d = vast.call("show_instances_v1", params)
    return {
        "response_keys": sorted(d) if isinstance(d, dict) else type(d).__name__,
        "total_instances": d.get("total_instances") if isinstance(d, dict) else None,
        "rows": [project(r, INSTANCE_FIELDS) for r in (d.get("instances") or [])]
        if isinstance(d, dict) else [],
    }


def run(args: argparse.Namespace) -> int:  # noqa: C901 — a linear operator script
    from lab.backends.skypilot import _get_vast_client
    from lab.env import load_lab_env
    from lab.storage import R2Store

    load_lab_env(REPO)
    store = R2Store.from_env()
    if store is None:
        raise SystemExit("R2 is not configured (LAB_R2_ENDPOINT unset)")
    s3, bucket = store._s3, store.bucket
    vast = PacedVast(_get_vast_client())

    job_id = new_job_id()
    label = label_for(job_id)
    prefix = f"fleet-spike/{job_id}/"
    res: dict[str, Any] = {"job_id": job_id, "label": label, "image": args.image,
                           "end_method": args.end_method, "disk_gb": args.disk,
                           "runtype": args.runtype, "dry_run": args.dry_run,
                           "t_script_start": time.time(), "polls": [], "r2_seen": {},
                           "destroy": [], "verify": [], "errors": []}
    created: list[int] = []
    others_before: dict[int, dict[str, Any]] = {}
    state_path = Path(args.out).with_suffix(".state.json")

    def stop(signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)

    say(f"job {job_id} label {label} image {args.image} end={args.end_method}")
    try:
        others_before = snapshot_others(vast, set())
        if any(r.get("label") == label for r in others_before.values()):
            raise SystemExit("refusing: a rental with our fresh label already exists")
        res["others_before"] = others_before
        bh = [i for i, r in others_before.items()
              if str(r.get("label", "")).startswith(OTHER_PROJECT_PREFIX)]
        say(f"before: {len(others_before)} rentals not ours, {len(bh)} lab-break-hashes-*")

        offers = search_offer(vast, args)
        res["offers_considered"] = [project(o, OFFER_FIELDS) for o in offers]
        if not offers:
            raise SystemExit("no offer under the price cap")

        # R2: the input object, then one pre-signed GET/PUT per use (1 h expiry).
        input_body = f"lab fleet spike input {job_id} {secrets.token_hex(16)}\n".encode()
        input_sha = hashlib.sha256(input_body).hexdigest()
        s3.put_object(Bucket=bucket, Key=prefix + "input.txt", Body=input_body)

        def presign(op: str, key: str) -> str:
            return str(s3.generate_presigned_url(
                op, Params={"Bucket": bucket, "Key": prefix + key}, ExpiresIn=PRESIGN_TTL_S))

        urls = {k: presign("put_object", f"status-{k}.json") for k in STATUS_KEYS}
        urls["get_input"] = presign("get_object", "input.txt")
        stage2_url = presign("get_object", "stage2.sh")
        stage1, stage2 = build_box_scripts(job_id, args.end_method, urls, input_sha, stage2_url)
        s3.put_object(Bucket=bucket, Key=prefix + "stage2.sh", Body=stage2.encode())
        res["onstart_chars"] = len(stage1)
        res["stage2_chars"] = len(stage2)
        res["presigned_url_chars"] = len(stage2_url)
        say(f"onstart {len(stage1)} chars, stage2 {len(stage2)} chars (in R2), "
            f"pre-signed URL ~{len(stage2_url)} chars")

        if args.dry_run:
            say("dry run: not renting")
            return 0

        if args.probe_error:
            # A create on a long-dead ask id: shows the error shape without renting anything.
            t0 = time.time()
            res["create_unsettled"] = True
            try:
                r = vast.call("create_instance", id=1, image=args.image, disk=args.disk,
                              label=label, onstart_cmd="true", runtype=args.runtype,
                              cancel_unavail=True)
                res["create_unsettled"] = False
                res["probe_error"] = {"returned": scrub(r), "s": time.time() - t0}
                if isinstance(r, dict) and r.get("new_contract"):
                    created.append(int(r["new_contract"]))  # destroyed in finally
            except Exception as e:  # noqa: BLE001
                res["probe_error"] = {"raised": http_error_detail(e), "s": time.time() - t0}
            say(f"probe create(id=1): {res['probe_error']}")

        iid: int | None = None
        for offer in offers[: args.max_create_attempts]:
            res["offer"] = project(offer, OFFER_FIELDS)
            say(f"renting offer {offer['id']} {offer.get('gpu_name')} "
                f"dph_total={offer.get('dph_total'):.4f} machine={offer.get('machine_id')} "
                f"{offer.get('geolocation')}")
            res["t_create_call"] = t0 = time.time()
            # Cleared only by a normal return: a create that raised or was interrupted may
            # still be committed server-side after we stopped listening (teardown re-checks).
            res["create_unsettled"] = True
            try:
                resp = vast.call("create_instance", id=int(offer["id"]), image=args.image,
                                 disk=args.disk, label=label, onstart_cmd=stage1,
                                 env={"LAB_SPIKE_JOB": job_id}, runtype=args.runtype,
                                 cancel_unavail=True)
                res["create_unsettled"] = False
                res["t_create_return"] = time.time()
                res["create_s"] = res["t_create_return"] - t0
                res["create_response"] = scrub(resp)
                # scrub() before safe(): the response carries the box's own key under a
                # key name, as a bare 64-hex value safe() alone has no shape to catch.
                say(f"create_instance returned in {res['create_s']:.2f}s: "
                    f"{safe(scrub(resp))}")
                if isinstance(resp, dict) and resp.get("new_contract"):
                    iid = int(resp["new_contract"])
                    created.append(iid)
                    break
                res["errors"].append({"create_unexpected": scrub(resp)})
            except Exception as e:  # noqa: BLE001
                res["t_create_return"] = time.time()
                det = http_error_detail(e)
                res.setdefault("create_errors", []).append(det)
                say(f"create_instance raised after {time.time() - t0:.2f}s: {det}")
            # A raised/odd create may still have rented: adopt anything under our label.
            adopted = [int(r["id"]) for r in find_ours(vast, label)]
            if adopted:
                created.extend(i for i in adopted if i not in created)
                iid = adopted[0]
                say(f"adopted rental(s) under our label after a failed create: {adopted}")
                break
        state_path.write_text(json.dumps({"label": label, "created": created}))
        if iid is None:
            raise SystemExit("no rental created")
        say(f"rental {iid} created; state in {state_path}")

        # ---- observe ------------------------------------------------------------------------
        t_create = res["t_create_return"]
        boot_seen_at: float | None = None
        gone_at: float | None = None
        last_vast = 0.0
        logs_fetched = False
        v1_running_done = False
        seen_present = False
        while True:
            now = time.time()
            # R2 every R2_POLL_S
            try:
                listing = s3.list_objects_v2(Bucket=bucket, Prefix=prefix + "status-")
                for obj in listing.get("Contents", []) or []:
                    k = obj["Key"][len(prefix):]
                    if k not in res["r2_seen"]:
                        body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
                        try:
                            parsed: Any = json.loads(body.decode("utf-8", "replace"))
                        except ValueError:
                            parsed = {"unparsed": body[:300].decode("utf-8", "replace")}
                        res["r2_seen"][k] = {
                            "seen_at": now,
                            "last_modified": obj["LastModified"].timestamp(),
                            "body": scrub(parsed),
                        }
                        say(f"R2 {k} (+{now - t_create:.0f}s): {safe(json.dumps(parsed), 600)}")
                        if k == "status-boot.json":
                            boot_seen_at = now
            except Exception as e:  # noqa: BLE001
                res["errors"].append({"r2_poll": safe(e)})

            if now - last_vast >= VAST_POLL_S:
                last_vast = time.time()
                try:
                    rows = list_all(vast)
                    mine = [r for r in rows if int(r["id"]) == iid or r.get("label") == label]
                    rec = {"t": last_vast, "since_create": round(last_vast - t_create, 1),
                           "rows": [project(r, INSTANCE_FIELDS) for r in mine]}
                    res["polls"].append(rec)
                    if mine:
                        seen_present = True
                        m = rec["rows"][0]
                        say(f"poll +{rec['since_create']:.0f}s: actual={m.get('actual_status')} "
                            f"cur={m.get('cur_state')} intended={m.get('intended_status')} "
                            f"dph={m.get('dph_total')} msg={m.get('status_msg')!r}")
                        if m.get("actual_status") == "running" and not v1_running_done:
                            v1_running_done = True
                            res["v1_while_running"] = v1_by_label(vast, label)
                    elif seen_present or last_vast - t_create > 60:
                        gone_at = last_vast
                        say(f"rental {iid} no longer listed (+{last_vast - t_create:.0f}s)")
                    else:
                        say(f"poll +{rec['since_create']:.0f}s: not listed yet")
                    if len(res["polls"]) == 1:
                        res["v1_first_poll"] = v1_by_label(vast, label)
                except Exception as e:  # noqa: BLE001
                    res["errors"].append({"vast_poll": http_error_detail(e)})
                    say(f"instance listing failed: {http_error_detail(e)}")

            if boot_seen_at and not logs_fetched and gone_at is None:
                logs_fetched = True
                try:
                    text = vast.call("logs", instance_id=iid, tail="400")
                    lines = str(text).splitlines()
                    ours = [safe(ln, 300) for ln in lines if "lab-spike" in ln]
                    res["container_logs"] = {"lines": len(lines), "lab_spike_lines": ours}
                    say(f"container logs: {len(lines)} lines, {len(ours)} lab-spike lines")
                except Exception as e:  # noqa: BLE001
                    res["container_logs"] = {"error": http_error_detail(e)}

            if gone_at is not None:
                res["end"] = "vanished"
                break
            if boot_seen_at is None and now - t_create > args.boot_timeout:
                res["end"] = "boot_timeout"
                say("no boot report within the boot timeout; destroying")
                break
            if boot_seen_at is not None and now - boot_seen_at > args.observe:
                res["end"] = "observe_window_over"
                break
            if now - t_create > args.hard_cap:
                res["end"] = "hard_cap"
                break
            time.sleep(R2_POLL_S)
        res["t_gone_observed"] = gone_at
        res["t_boot_seen"] = boot_seen_at
        return 0
    except KeyboardInterrupt as e:
        res["errors"].append({"interrupted": safe(e)})
        say(f"interrupted: {e}")
        return 130
    except SystemExit as e:
        res["errors"].append({"exit": safe(e)})
        say(f"stopping: {e}")
        return 2
    except Exception as e:  # noqa: BLE001
        res["errors"].append({"crash": http_error_detail(e)})
        say(f"crash: {http_error_detail(e)}")
        return 1
    finally:
        # A second Ctrl-C (or a SIGTERM/SIGHUP) must not abort the teardown half-way: from here
        # on every signal that could interrupt it is ignored. SIGKILL cannot be, which is what
        # the state file and the label are for.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        still: list[int] = []
        verified = False
        try:
            still, verified = _teardown(vast, created, label, others_before, res)
        except BaseException as e:  # noqa: BLE001 — the results file must still be written
            still = list(created)
            res["errors"].append({"teardown_crash": http_error_detail(e)})
            say(f"teardown crashed: {http_error_detail(e)}")
        res["teardown_verified"] = verified
        try:
            _r2_cleanup(s3, bucket, prefix, res)
        except BaseException as e:  # noqa: BLE001
            res["errors"].append({"r2_cleanup_crash": safe(e)})
            say(f"R2 cleanup crashed: {safe(e)}")
        res["vast_calls"] = vast.calls
        res["log"] = say.lines
        # Belt and braces: a bare 64-hex run is what a Vast key looks like with its name lost.
        out = re.sub(r"\b[0-9a-f]{64}\b", "…REDACTED…",
                     json.dumps(scrub(res), indent=1, default=str,
                                ensure_ascii=False))
        if "X-Amz-Signature=" in out or re.search(r"api_key=(?!…REDACTED…)", out):
            out = json.dumps({"error": "results withheld: a secret-shaped string survived"})
        Path(args.out).write_text(out, encoding="utf-8")
        say(f"results written to {args.out}")
        if still or not verified:
            say(f"BLOCKED: teardown not verified for label {label}; "
                f"still listed: {still}, created: {created}")
            sys.exit(3)


def _destroy(vast: PacedVast, iid: int, res: dict[str, Any]) -> None:
    """Destroy one rental by id: up to 3 attempts, >= 2 s apart (the pacing enforces the gap)."""
    for attempt in range(1, 4):
        t0 = time.time()
        try:
            r = vast.call("destroy_instance", id=iid)
            res["destroy"].append({"id": iid, "attempt": attempt, "t": t0,
                                   "s": time.time() - t0, "response": scrub(r)})
            say(f"destroy {iid} attempt {attempt}: {safe(scrub(r))}")
            if isinstance(r, dict) and r.get("success"):
                return
        except Exception as e:  # noqa: BLE001
            det = http_error_detail(e)
            res["destroy"].append({"id": iid, "attempt": attempt, "t": t0,
                                   "s": time.time() - t0, "raised": det})
            say(f"destroy {iid} attempt {attempt} raised: {det}")
            if det.get("status_code") == 404:
                return  # nothing by that id — the listing confirms
        time.sleep(VAST_MIN_GAP_S)


def _teardown(vast: PacedVast, created: list[int], label: str,
              others_before: dict[int, dict[str, Any]],
              res: dict[str, Any]) -> tuple[list[int], bool]:
    """Destroy every rental of this run (by id), verify by listing.

    Returns ``(ids still listed, verified)``; ``verified`` is True only when a listing that
    answered showed nothing of ours.

    "Every rental of this run" is ``created`` plus anything listed under the run's label. The
    label is fresh (timestamp + random job id, refused at start if already listed), so an exact
    match is provably ours. That is what catches a create interrupted after the server committed
    it but before ``created.append`` ran: the finally would otherwise destroy nothing. A create
    that never returned normally (``create_unsettled``) may commit *after* the first listing, so
    it needs a second clean listing one poll later before the run counts as clean.
    """
    def claim(rows: list[dict[str, Any]]) -> list[int]:
        new = [int(r["id"]) for r in rows
               if r.get("label") == label and r.get("id") is not None
               and int(r["id"]) not in created and int(r["id"]) not in others_before]
        new = sorted(set(new))
        if new:
            created.extend(new)
            res.setdefault("claimed_by_label", []).extend(new)
            say(f"teardown: listed under our label but never recorded as created: {new}")
        return new

    try:
        claim(list_all(vast))
    except Exception as e:  # noqa: BLE001
        res["verify"].append({"t": time.time(), "label_sweep_raised": http_error_detail(e)})
        say(f"teardown label sweep failed: {http_error_detail(e)}")

    destroyed: set[int] = set()
    clean_needed = 2 if res.get("create_unsettled") else 1
    clean = 0
    still: list[int] = []
    for check in range(8):
        for iid in [i for i in created if i not in destroyed]:
            destroyed.add(iid)
            if iid in others_before:  # cannot happen (fresh label); never act on another's
                say(f"REFUSING to destroy {iid}: it was listed before this run")
                continue
            _destroy(vast, iid, res)
        try:
            rows = list_all(vast)
            v1 = v1_by_label(vast, label)
            if claim(rows) or claim(v1["rows"]):
                clean = 0
                continue  # a late arrival: destroy it at the top of the next round
            still = [int(r["id"]) for r in rows if int(r["id"]) in created]
            res["verify"].append({"t": time.time(), "listed": still,
                                  "v1_rows": len(v1["rows"]), "v1_total": v1["total_instances"]})
            say(f"verify {check + 1}: ours still listed={still} v1 label rows={len(v1['rows'])}")
            if still or v1["rows"]:
                clean = 0
            else:
                clean += 1
                if clean >= clean_needed:
                    res["t_verified_gone"] = time.time()
                    after = {int(r["id"]): project(r, ("label", "actual_status",
                                                       "intended_status", "gpu_name"))
                             for r in rows if int(r["id"]) not in created}
                    res["others_after"] = after
                    res["others_check"] = check_others(others_before, after)
                    say(f"others: {res['others_check']}")
                    return [], True
        except Exception as e:  # noqa: BLE001
            res["verify"].append({"t": time.time(), "raised": http_error_detail(e)})
            clean = 0
        time.sleep(VAST_POLL_S)
    return still or list(created), False


def _r2_cleanup(s3: Any, bucket: str, prefix: str, res: dict[str, Any]) -> None:
    try:
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
                .get("Contents", []) or []]
        for k in keys:
            s3.delete_object(Bucket=bucket, Key=k)
        left = s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("KeyCount")
        res["r2_cleanup"] = {"deleted": len(keys), "left": left}
        say(f"R2 cleanup: deleted {len(keys)} objects, {left} left under {prefix}")
    except Exception as e:  # noqa: BLE001
        res["r2_cleanup"] = {"error": safe(e)}
        say(f"R2 cleanup failed: {safe(e)}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--image", default="vastai/base-image:cuda-12.8.1-auto")
    p.add_argument("--end-method", choices=("api", "poweroff"), default="api")
    p.add_argument("--runtype", default="ssh")
    p.add_argument("--disk", type=int, default=40)
    p.add_argument("--cuda", default="12.8", help="minimum cuda_max_good of the host")
    p.add_argument("--min-reliability", default="0.95")
    p.add_argument("--min-inet-down", type=int, default=200)
    p.add_argument("--max-dph", type=float, default=0.20, help="refuse offers above this $/h")
    p.add_argument("--max-create-attempts", type=int, default=3)
    p.add_argument("--exclude-machine", action="append", default=[],
                   help="skip offers on this Vast machine_id (repeatable), to sample another host")
    p.add_argument("--boot-timeout", type=float, default=20 * 60)
    p.add_argument("--observe", type=float, default=6 * 60,
                   help="seconds to watch after the boot report")
    p.add_argument("--hard-cap", type=float, default=40 * 60)
    p.add_argument("--probe-error", action="store_true",
                   help="first call create_instance on a dead ask id to record the error shape")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--out", required=True)
    return run(p.parse_args())


if __name__ == "__main__":
    sys.exit(main())
