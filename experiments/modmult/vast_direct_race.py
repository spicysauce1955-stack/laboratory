#!/usr/bin/env python3
"""Operator tool: run the modmult kernel race on ONE directly rented Vast GPU. **PAID.**

For cards SkyPilot's Vast catalog does not carry (the API server's catalog has no Turing GPU at
all, so ``lab submit --accelerators T4:1`` cannot be placed). Same payload as the ``lab submit``
race jobs: the modmult test suite, then ``race.py``.

1. Snapshot the account's rentals (read-only; ids/labels only) and remember every one not ours.
2. Search offers for ``--gpu`` (``num_gpus=1 rentable reliability>=0.95``, price cap).
3. ``git archive HEAD experiments/modmult`` -> R2 under ``f3-race/<job_id>/`` with one pre-signed
   GET (bundle) and pre-signed PUTs (status pings, results tarball); 2 h expiry. The box never
   sees an R2 key or the account's Vast key.
4. ``create_instance`` labelled ``lab-laboratory-<job_id>-m01`` (fresh, anchored) with an onstart
   that fetches the bundle, installs uv, runs the payload, PUTs the results, then ends its own
   rental (DELETE with the Vast-injected per-instance key, spike finding R8).
   **The box bounds its own lifetime** (``render_onstart``), independent of this process: first
   thing, before the re-run guard, the onstart starts a detached (``setsid``) watchdog that ends
   the rental ``--hard-cap`` + ``WATCHDOG_MARGIN_S`` after the onstart began; every payload step
   runs under ``timeout``; a re-run of the onstart (a restarted container) ends the rental at
   once instead of idling. Ending = ``DELETE /instances/$CONTAINER_ID/`` with the per-instance
   key fed to curl on stdin (never argv), retried until Vast confirms (200 ``"success": true``
   or 404 ``no_such_instance``). ``poweroff`` is not used: it does nothing in a Vast container.
5. Poll R2 every 15 s and Vast every 30 s (calls >= 2 s apart) until the results land, the
   rental vanishes, or ``--hard-cap``.
6. ``finally`` (signals ignored): destroy every rental this process created plus anything under
   the fresh label, by id, up to 3 attempts; verify by listing (twice if a create was unsettled);
   delete the R2 prefix; confirm every rental that was not ours is still listed. ``direct.json``
   records ``git_head`` and ``bundle_sha256`` (what the box ran) and the on-box bounds.

Secrets: whole instance rows are never printed (they carry ``onstart``); ``create_instance``'s
response is reduced to ``success``/``new_contract``; pre-signed URLs exist only in the onstart.
Not part of the fixture: it imports ``laboratory`` (``lab``) for the Vast client, R2 and label
rules, so run it from the repo root with the repo's venv, e.g.
``.venv/bin/python experiments/modmult/vast_direct_race.py --gpu Tesla_T4 --max-dph 0.15 --out x``
(``--dry-run`` stops before renting). Used for the T4 and 1x RTX 3090 rows of
``research/18-vast-fleet/kernel-race.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import signal
import subprocess
import sys
import tarfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path.cwd()
VAST_MIN_GAP_S = 2.0
VAST_POLL_S = 30.0
R2_POLL_S = 15.0
PRESIGN_TTL_S = 2 * 3600
OTHER_PREFIX = "lab-break-hashes-"
VAST_API = "https://console.vast.ai/api/v0/instances"
STATUS_KEYS = ("boot", "synced", "done")
URL_KEYS = ("bundle", "results", *STATUS_KEYS)
# On-box bounds. Observed: uv sync <= 4 min, the test suite <= 2.1 min, race.py <= 9.4 min.
SYNC_TIMEOUT_S = 900
PYTEST_TIMEOUT_S = 600
RACE_TIMEOUT_S = 1500
WATCHDOG_MARGIN_S = 600  # the on-box watchdog fires --hard-cap + this after the onstart starts
RACE_CMD = ('timeout -k 30 @@T_RACE@@ uv run python race.py > "$F3/out/race_stdout.json" '
            '2> "$F3/out/race_stderr.txt"; X=$?')

_URL_QUERY = re.compile(r"(https?://[^\s'\"?]+)\?[^\s'\"]*")


def safe(text: object, limit: int = 1500) -> str:
    from lab.redact import redact

    s = _URL_QUERY.sub(r"\1?<query-redacted>", redact(str(text)))
    return s if len(s) <= limit else s[:limit] + "..."


def say(msg: str) -> None:
    print(f"[direct {datetime.now(timezone.utc).strftime('%H:%M:%S')}] {safe(msg)}",
          file=sys.stderr, flush=True)


class PacedVast:
    def __init__(self, client: Any) -> None:
        self._c, self._last = client, 0.0

    def call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        wait = self._last + VAST_MIN_GAP_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            return getattr(self._c, name)(*args, **kwargs)
        finally:
            self._last = time.monotonic()


def rows_of(x: Any) -> list[dict[str, Any]]:
    if isinstance(x, dict):
        x = x.get("instances", x.get("offers", []))
    return [r for r in (x or []) if isinstance(r, dict)]


ONSTART = r"""#!/bin/bash
# lab modmult kernel race (job @@JOB@@): fetch bundle, run tests + race.py, upload, end rental.
# The box bounds its own life: a detached watchdog ends the rental @@WATCHDOG_S@@ s from now
# whatever the client or the payload do, and every payload step runs under `timeout`.
F3=${F3_HOME:-/root}
exec >>"$F3/f3.log" 2>&1
cat >"$F3/f3-end.sh" <<'EOS'
# End this rental through Vast's per-instance API; retry until Vast confirms it (200 with
# "success": true, or 404 no_such_instance). The key reaches curl on stdin, never on argv.
I=${CONTAINER_ID:-$(tr '\0' '\n' </proc/1/environ 2>/dev/null | sed -n 's/^CONTAINER_ID=//p')}
K=${CONTAINER_API_KEY:-$(tr '\0' '\n' </proc/1/environ 2>/dev/null |
  sed -n 's/^CONTAINER_API_KEY=//p')}
[ -n "$I" ] && [ -n "$K" ] || { echo "f3-end ($1): no CONTAINER_ID/CONTAINER_API_KEY"; exit 1; }
B=$(mktemp)
while :; do
  : >"$B"
  c=$(printf '%s\n' "Authorization: Bearer $K" | curl -q -s -m 60 -o "$B" -w '%{http_code}' \
    -X DELETE -H @- -H 'Content-Type: application/json' -d '{}' "@@VAST_API@@/$I/")
  case "$c" in
    200) grep -q '"success": *true' "$B" && { echo "f3-end ($1): rental ended"; exit 0; } ;;
    404) grep -q no_such_instance "$B" && { echo "f3-end ($1): already gone"; exit 0; } ;;
  esac
  echo "f3-end ($1): DELETE answered '${c:-nothing}', retrying in 20 s"; sleep 20
done
EOS
W=setsid; command -v setsid >/dev/null || W=nohup
$W bash -c 'sleep "$1"; exec bash "$2" watchdog' f3-watchdog @@WATCHDOG_S@@ "$F3/f3-end.sh" \
  </dev/null >>"$F3/f3.log" 2>&1 &
[ -e "$F3/.f3-ran" ] && { echo "onstart re-run (restart?): ending the rental";
  exec bash "$F3/f3-end.sh" rerun; }
touch "$F3/.f3-ran"
put() { curl -q -sS -m 120 -o /dev/null -w '%{http_code}' --retry 4 --retry-delay 3 -X PUT \
  --upload-file "$2" "$1"; }
ping() { printf '{"event":"%s","t":%s}\n' "$2" "$(date +%s)" >"$F3/p.json"; put "$1" "$F3/p.json"; }
export DEBIAN_FRONTEND=noninteractive
command -v curl >/dev/null || timeout 600 bash -c \
  'apt-get update -qq && apt-get install -y -qq curl ca-certificates'
ping '@@U_boot@@' boot
mkdir -p "$F3/w" && cd "$F3/w"
curl -q -fsS -m 300 --retry 8 --retry-all-errors --retry-delay 3 -o b.tgz '@@U_bundle@@' &&
  tar xzf b.tgz
command -v uv >/dev/null || curl -q -LsSf -m 300 https://astral.sh/uv/install.sh | sh
export PATH=$HOME/.local/bin:/root/.local/bin:$PATH
command -v g++ >/dev/null || timeout 600 bash -c \
  'apt-get update -qq && apt-get install -y -qq g++ >/dev/null'
mkdir -p "$F3/out"; export LAB_RUN_DIR="$F3/out" LAB_SEED=0 CUDA_VISIBLE_DEVICES=0
cd experiments/modmult && timeout -k 30 @@T_SYNC@@ uv sync --frozen > "$F3/out/sync.log" 2>&1
ping '@@U_synced@@' synced
{ nvidia-smi --query-gpu=index,name,driver_version,clocks.max.sm,power.limit --format=csv
  command -v nvcc; nvcc --version | tail -1; command -v g++; } > "$F3/out/env.txt" 2>&1
timeout -k 30 @@T_PYTEST@@ uv run pytest tests -q -rs --durations=8 > "$F3/out/pytest.txt" 2>&1
T=$?
@@RACE_CMD@@
echo "pytest=$T race=$X" > "$F3/out/exit.txt"
cp "$F3/f3.log" "$F3/out/onstart.log" 2>/dev/null
tar czf "$F3/results.tgz" -C "$F3/out" . && put '@@U_results@@' "$F3/results.tgz"
ping '@@U_done@@' done
exec bash "$F3/f3-end.sh" done
"""


def bundle_bytes() -> bytes:
    out = subprocess.run(["git", "archive", "--format=tar.gz", "HEAD", "experiments/modmult"],
                         cwd=REPO, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(out)) as tf:
        names = tf.getnames()
    assert any(n.endswith("race.py") for n in names) and not any(".env" in n for n in names)
    return out


def render_onstart(job_id: str, urls: dict[str, str], *, watchdog_s: float,
                   no_race: bool = False) -> str:
    """The onstart for one rental: ``urls`` holds the pre-signed URLs (``URL_KEYS``); the box
    ends its own rental ``watchdog_s`` after the onstart starts. Pure: no network, no lab."""
    steps = SYNC_TIMEOUT_S + PYTEST_TIMEOUT_S + RACE_TIMEOUT_S
    if not watchdog_s >= steps + 300:
        raise ValueError(f"watchdog_s={watchdog_s} leaves no time for the payload's own "
                         f"bounds ({steps} s) plus the upload; raise --hard-cap")
    if set(urls) != set(URL_KEYS):
        raise ValueError(f"need pre-signed URLs for {URL_KEYS}, got {sorted(urls)}")
    for u in urls.values():
        if not u.startswith("https://") or "'" in u or "\n" in u or "@@" in u:
            raise ValueError("unembeddable pre-signed URL")
    race = "X=0  # --no-race: tests only" if no_race else RACE_CMD
    out = ONSTART.replace("@@RACE_CMD@@", race)
    subs = {"JOB": job_id, "VAST_API": VAST_API, "WATCHDOG_S": str(int(watchdog_s)),
            "T_SYNC": str(SYNC_TIMEOUT_S), "T_PYTEST": str(PYTEST_TIMEOUT_S),
            "T_RACE": str(RACE_TIMEOUT_S)}
    subs.update({f"U_{k}": v for k, v in urls.items()})
    for k, v in subs.items():
        out = out.replace(f"@@{k}@@", v)
    if "@@" in out or len(out.encode()) >= 15_000:
        raise ValueError("onstart has an unfilled placeholder or is over 15 KB")
    return out


def git_head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True,
                          text=True, check=True).stdout.strip()


def run(args: argparse.Namespace) -> int:  # noqa: C901 - linear operator script
    from lab.backends.skypilot import _get_vast_client, cluster_name_for
    from lab.env import load_lab_env
    from lab.storage import R2Store

    load_lab_env(REPO)
    store = R2Store.from_env()
    if store is None:
        raise SystemExit("R2 is not configured")
    s3, bucket = store._s3, store.bucket
    vast = PacedVast(_get_vast_client())
    job_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    label = f"{cluster_name_for(job_id, project='laboratory')}-m01"
    if not re.fullmatch(r"lab-laboratory-\d{8}-\d{6}-[0-9a-f]{6}-m01", label):
        raise SystemExit(f"refusing label {label!r}")
    prefix = f"f3-race/{job_id}/"
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    res: dict[str, Any] = {"job_id": job_id, "label": label, "gpu": args.gpu,
                           "image": args.image, "t_start": time.time(), "events": {},
                           "destroy": [], "verify": [], "errors": []}
    created: list[int] = []
    others_before: dict[int, str] = {}
    unsettled = False

    def stop(signum: int, _f: Any) -> None:
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    say(f"job {job_id} label {label} gpu {args.gpu} image {args.image}")
    try:
        others_before = {int(r["id"]): str(r.get("label")) for r in
                         rows_of(vast.call("show_instances"))}
        if label in others_before.values():
            raise SystemExit("refusing: fresh label already listed")
        say(f"before: {len(others_before)} rentals not ours: {sorted(others_before.values())}")
        q = (f"gpu_name={args.gpu} num_gpus=1 rentable=true rented=false "
             f"reliability>={args.min_reliability} cuda_max_good>={args.cuda} "
             f"disk_space>={args.disk} inet_down>=100 dph_total<={args.max_dph}")
        offers = rows_of(vast.call("search_offers", query=q, order="dph_total", limit=30,
                                   storage=args.disk))
        excl = {c.strip().upper() for c in args.exclude_geo.split(",") if c.strip()}
        offers = [o for o in offers if float(o.get("dph_total") or 9e9) <= args.max_dph
                  and str(o.get("geolocation") or "").rsplit(",", 1)[-1].strip().upper()
                  not in excl and str(o.get("machine_id")) not in args.exclude_machine]
        say(f"{len(offers)} offers for {q!r}: " + "; ".join(
            f"{o.get('id')} ${float(o.get('dph_total') or 0):.3f} {o.get('geolocation')} "
            f"m{o.get('machine_id')}" for o in offers[:5]))
        if not offers:
            raise SystemExit("no offer under the price cap")

        body = bundle_bytes()
        res["git_head"] = git_head()
        res["bundle_sha256"] = hashlib.sha256(body).hexdigest()
        res["bundle_bytes"] = len(body)
        s3.put_object(Bucket=bucket, Key=prefix + "bundle.tgz", Body=body)

        def presign(op: str, key: str) -> str:
            u = str(s3.generate_presigned_url(
                op, Params={"Bucket": bucket, "Key": prefix + key}, ExpiresIn=PRESIGN_TTL_S))
            if "'" in u or "\n" in u:
                raise ValueError("unembeddable pre-signed URL")
            return u

        urls = {"bundle": presign("get_object", "bundle.tgz"),
                "results": presign("put_object", "results.tgz")}
        urls.update({k: presign("put_object", f"status-{k}.json") for k in STATUS_KEYS})
        watchdog_s = args.hard_cap + WATCHDOG_MARGIN_S
        onstart = render_onstart(job_id, urls, watchdog_s=watchdog_s, no_race=args.no_race)
        res["on_box"] = {"watchdog_s": watchdog_s, "sync_timeout_s": SYNC_TIMEOUT_S,
                         "pytest_timeout_s": PYTEST_TIMEOUT_S, "race_timeout_s": RACE_TIMEOUT_S,
                         "no_race": args.no_race}
        say(f"bundle {len(body)} bytes sha256 {res['bundle_sha256'][:12]} (HEAD "
            f"{res['git_head'][:12]}), onstart {len(onstart)} chars, on-box watchdog "
            f"{watchdog_s:.0f} s")
        if args.dry_run:
            return 0

        iid: int | None = None
        for offer in offers[: args.max_create_attempts]:
            say(f"renting offer {offer['id']} {offer.get('gpu_name')} "
                f"${float(offer.get('dph_total') or 0):.4f}/h m{offer.get('machine_id')} "
                f"{offer.get('geolocation')}")
            res["offer"] = {k: offer.get(k) for k in (
                "id", "machine_id", "gpu_name", "dph_total", "geolocation", "cuda_max_good",
                "driver_version", "reliability2", "cpu_cores_effective")}
            unsettled = True
            try:
                resp = vast.call("create_instance", id=int(offer["id"]), image=args.image,
                                 disk=args.disk, label=label, onstart_cmd=onstart,
                                 runtype="ssh", cancel_unavail=True)
                unsettled = False
                ok = isinstance(resp, dict) and resp.get("success")
                nc = resp.get("new_contract") if isinstance(resp, dict) else None
                say(f"create_instance: success={ok} new_contract={nc}")
                if nc:
                    iid = int(nc)
                    created.append(iid)
                    res["t_created"] = time.time()
                    break
            except Exception as e:  # noqa: BLE001
                say(f"create_instance raised: {type(e).__name__}: {safe(e, 300)}")
            mine = [int(r["id"]) for r in rows_of(vast.call("show_instances"))
                    if r.get("label") == label]
            if mine:
                created.extend(i for i in mine if i not in created)
                iid = mine[0]
                break
        (outdir / "state.json").write_text(json.dumps({"label": label, "created": created}))
        if iid is None:
            raise SystemExit("no rental created")

        t_created = res["t_created"] if "t_created" in res else time.time()
        last_vast = 0.0
        daemon_errors = 0
        while True:
            now = time.time()
            try:
                listing = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
                keys = {o["Key"][len(prefix):] for o in listing.get("Contents", []) or []}
                for k in sorted(keys):
                    if k.startswith("status-") and k not in res["events"]:
                        res["events"][k] = round(now - t_created, 1)
                        say(f"box: {k} (+{now - t_created:.0f}s)")
                if "results.tgz" in keys:
                    data = s3.get_object(Bucket=bucket, Key=prefix + "results.tgz")["Body"].read()
                    (outdir / "results.tgz").write_bytes(data)
                    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
                        tf.extractall(outdir / "results", filter="data")
                    res["t_results"] = round(now - t_created, 1)
                    say(f"results downloaded (+{now - t_created:.0f}s, {len(data)} bytes)")
                    break
            except Exception as e:  # noqa: BLE001
                res["errors"].append({"r2_poll": safe(e, 300)})
            if now - last_vast >= VAST_POLL_S:
                last_vast = time.time()
                try:
                    mine = [r for r in rows_of(vast.call("show_instances"))
                            if int(r["id"]) == iid]
                    if mine:
                        m = mine[0]
                        if "Error response from daemon" in str(m.get("status_msg")) and \
                                m.get("actual_status") != "running":
                            daemon_errors += 1
                            if daemon_errors >= 2:
                                res["end"] = "container_error"
                                say("container cannot start on this host (daemon error twice)")
                                break
                        res["dph_total"] = m.get("dph_total")
                        res["machine_id"] = m.get("machine_id")
                        say(f"rental {iid}: {m.get('actual_status')} "
                            f"dph={float(m.get('dph_total') or 0):.4f} "
                            f"msg={safe(m.get('status_msg'), 120)!r}")
                    elif now - t_created > 90:
                        say(f"rental {iid} no longer listed")
                        res["end"] = "vanished_before_results"
                        break
                except Exception as e:  # noqa: BLE001
                    res["errors"].append({"vast_poll": safe(e, 300)})
            if "status-boot.json" not in res["events"] and now - t_created > args.boot_timeout:
                res["end"] = "boot_timeout"
                say("no boot ping within the boot timeout")
                break
            if now - t_created > args.hard_cap:
                res["end"] = "hard_cap"
                break
            time.sleep(R2_POLL_S)
        return 0
    except KeyboardInterrupt as e:
        say(f"interrupted: {e}")
        return 130
    except SystemExit as e:
        say(f"stopping: {e}")
        return 2
    except Exception as e:  # noqa: BLE001
        say(f"crash: {type(e).__name__}: {safe(e, 400)}")
        return 1
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        verified = False
        try:
            verified = teardown(vast, created, label, others_before, res, unsettled)
        except BaseException as e:  # noqa: BLE001
            say(f"teardown crashed: {type(e).__name__}: {safe(e, 300)}")
        res["teardown_verified"] = verified
        res["created"] = created
        res["t_end"] = time.time()
        if res.get("t_created"):
            res["rental_wall_s"] = round(res["t_end"] - res["t_created"], 1)
        try:
            keys = [o["Key"] for o in s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
                    .get("Contents", []) or []]
            for k in keys:
                s3.delete_object(Bucket=bucket, Key=k)
            res["r2_deleted"] = len(keys)
        except Exception as e:  # noqa: BLE001
            res["errors"].append({"r2_cleanup": safe(e, 300)})
        (outdir / "direct.json").write_text(json.dumps(res, indent=1, default=str))
        say(f"wrote {outdir / 'direct.json'}; teardown verified={verified}")
        if created and not verified:
            say(f"BLOCKED: teardown not verified for {label}: {created}")
            sys.exit(3)


def teardown(vast: PacedVast, created: list[int], label: str, others: dict[int, str],
             res: dict[str, Any], unsettled: bool) -> bool:
    def claim(rows: list[dict[str, Any]]) -> None:
        for r in rows:
            i = int(r["id"])
            if r.get("label") == label and i not in created and i not in others:
                created.append(i)
                say(f"claimed {i} under our label")

    try:
        claim(rows_of(vast.call("show_instances")))
    except Exception as e:  # noqa: BLE001
        say(f"label sweep failed: {safe(e, 200)}")
    if not created:
        return True
    destroyed: set[int] = set()
    clean, need = 0, (2 if unsettled else 1)
    for check in range(10):
        for iid in [i for i in created if i not in destroyed]:
            destroyed.add(iid)
            if iid in others:
                say(f"REFUSING to destroy {iid}: listed before this run")
                continue
            for attempt in range(1, 4):
                try:
                    r = vast.call("destroy_instance", id=iid)
                    ok = isinstance(r, dict) and r.get("success")
                    res["destroy"].append({"id": iid, "attempt": attempt, "success": ok,
                                           "t": time.time()})
                    say(f"destroy {iid} attempt {attempt}: success={ok}")
                    if ok:
                        break
                except Exception as e:  # noqa: BLE001
                    code = getattr(getattr(e, "response", None), "status_code", None)
                    res["destroy"].append({"id": iid, "attempt": attempt, "raised": code})
                    say(f"destroy {iid} attempt {attempt} raised {code}")
                    if code == 404:
                        break
        try:
            rows = rows_of(vast.call("show_instances"))
            claim(rows)
            still = [int(r["id"]) for r in rows if int(r["id"]) in created]
            under_label = [int(r["id"]) for r in rows if r.get("label") == label]
            res["verify"].append({"t": time.time(), "still": still, "label": under_label})
            say(f"verify {check + 1}: ours listed={still} under label={under_label}")
            if not still and not under_label:
                clean += 1
                if clean >= need:
                    after = {int(r["id"]): str(r.get("label")) for r in rows}
                    missing = [i for i, lab in others.items()
                               if lab.startswith(OTHER_PREFIX) and i not in after]
                    res["others_missing_after"] = missing
                    say(f"others before={len(others)} after={len(after)} "
                        f"break-hashes missing={missing}")
                    return True
            else:
                clean = 0
        except Exception as e:  # noqa: BLE001
            say(f"verify listing failed: {safe(e, 200)}")
            clean = 0
        time.sleep(VAST_POLL_S / 2)
    return False


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--gpu", default="Tesla_T4")
    p.add_argument("--image", default="vastai/base-image:cuda-12.8.1-auto")
    p.add_argument("--disk", type=int, default=40)
    p.add_argument("--cuda", default="12.8")
    p.add_argument("--min-reliability", default="0.95")
    p.add_argument("--max-dph", type=float, default=0.20)
    p.add_argument("--max-create-attempts", type=int, default=2)
    p.add_argument("--exclude-geo", default="CN,HK", help="country codes to skip")
    p.add_argument("--exclude-machine", action="append", default=[], help="Vast machine_id")
    p.add_argument("--no-race", action="store_true", help="run the tests only")
    p.add_argument("--boot-timeout", type=float, default=15 * 60)
    p.add_argument("--hard-cap", type=float, default=45 * 60)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--out", required=True)
    return run(p.parse_args())


if __name__ == "__main__":
    sys.exit(main())
