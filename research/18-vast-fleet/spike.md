# Spike: a direct Vast rental's lifecycle (Task 1 of the Vast-fleet plan)

Date: 2026-12-17. Script: `scripts/fleet_spike.py` (operator script, paid). The runs used
it as committed in `411bd66`. A later fix changed only its teardown and exit path (it now
claims and destroys anything under the run's label, ignores signals while tearing down,
and always writes its results), not what it measures. Evidence:
- `spike-runs.json`: per-run timelines, box reports and API responses, as the script recorded
  them.
- `spike-charges.json`: Vast's own charges and contract records for the three rentals, fetched
  read-only after the runs and projected to ids, labels, timestamps, billed hours and amounts.

Neither file holds secrets or pre-signed URLs. A figure in neither file is marked
*operator-read*: it was read by hand from a read-only query and not recorded.

Spend: **$0.017 actual**, as Vast's own charges API reports it (see *Cost*). The cap was $2.
There were three rentals, never more than one alive at a time. All three were destroyed and
checked gone. The four `lab-break-hashes-*` rentals were listed and running, and still carried
their labels, before and after every run (read-only checks).

## Answers

| # | Question | Answer |
|---|---|---|
| 1 | How a box ends its own rental | **`DELETE https://console.vast.ai/api/v0/instances/$CONTAINER_ID/` with `Authorization: Bearer $CONTAINER_API_KEY`**: HTTP 200 `{"success": true}` in ~1.2 s. The rental left `show_instances` within one poll (≤ 13 s), and the contract's `deleted_at` is the moment of the call. It worked on 2 hosts and 2 images. **`poweroff` / `shutdown` did nothing in the one configuration tested**: run 2, `runtype="ssh"`, `nvidia/cuda:12.8.1-devel-ubuntu22.04`, machine 42769, a single run (see below; not a general Vast result). |
| 2 | `create_instance` kwargs | `create_instance(id=<offer id>, image=..., disk=<GB>, label=..., onstart_cmd=<script text>, env={"K": "v"}, runtype="ssh", cancel_unavail=True)`. onstart limit: 16 KB (Vast docs). Our 1,923-char onstart worked. |
| 3 | Pre-signed R2 GET/PUT from inside | **Both work** with curl and with python3 `urllib`, on all 3 boxes. The GET payload's sha256 matched. A PUT with no Content-Type is fine. |
| 4 | Boot time (created → onstart's first line) | Warm host: **36 s** (`vastai/base-image:cuda-12.8.1-auto`) and **42 s** (`nvidia/cuda:12.8.1-devel-ubuntu22.04`). Cold host, devel image: **302 s** (pull ~170 s + Vast's own ssh-layer `docker build` ~130 s). Recommended default: `vastai/base-image:cuda-12.8.1-auto` (reasons below). |
| 5 | Billed `dph_total` vs offer | **Identical** in all 3 runs: $0.051111/h on the instance and on the offer ($0.040 GPU + 40 GB at $0.20/GB-month = $0.01111). **But the billed *hours* ran 1.1–4.3 min past deletion** (see *Billing tail*), so budget a tail. |
| 6 | `create_instance` speed and shapes; booting status | HTTP 0.85–1.05 s. Success: `{"success": true, "new_contract": <instance id>, "instance_api_key": <secret>}`. Errors: `HTTPError` (shapes below). While booting: `actual_status` None → `loading` (with pull/build progress in `status_msg`) → `running`. |

## 1. Ending the rental from inside the box

**Env injection.** The env Vast gives the onstart process (and PID 1) contains `CONTAINER_ID`,
`CONTAINER_API_KEY`, `CONTAINER_LABEL`, `VAST_CONTAINERLABEL`, `CONTAINER_RUNTIME`,
`VAST_CONTAINER_USER`, `VAST_DEVICE_IDXS`, `PUBLIC_IPADDR`, `GPU_COUNT`, `NV_GPU`,
`JUPYTER_TOKEN`, `OPEN_BUTTON_TOKEN` and `SSH_PUBLIC_KEY`, plus whatever we pass in `env`. The
base image also sets `DATA_DIRECTORY` and `WORKSPACE`. We recorded names and presence only.
`CONTAINER_API_KEY` is **not** written to `/etc/environment`, so only processes that inherit it
from the onstart see it. Processes started from the onstart do inherit it.

**Self-destroy (runs 1 and 3, both `--end-method api`).** The box ran, with curl:

```sh
curl -X DELETE -H "Authorization: Bearer $CONTAINER_API_KEY" -H 'Content-Type: application/json' \
  -d '{}' "https://console.vast.ai/api/v0/instances/$CONTAINER_ID/"
```

| run | image / host | DELETE sent → 200 | last listed | first absent | contract `deleted_at` |
|---|---|---|---|---|---|
| 1 | base-image / machine 42769 | +112.1 → +113.2 s | +105.6 s | +123.5 s | +112.9 s |
| 3 | cuda devel / machine 45110 | +377.4 → +378.6 s | +373.3 s | +391.2 s | +378.3 s |

The response body was `{"success": true}`. Afterwards the laptop's own `destroy_instance(id)`
got HTTP 404 `{"success": false, "error": "no_such_instance", ...}`, and the label filter in
`show_instances` / `show_instances_v1` found nothing.

**Scope of the per-instance key** (read-only probes, status codes and counts only). It can read
its own instance (`GET /api/v0/instances/$CONTAINER_ID/` → 200). It **cannot** list the account
(`GET /api/v1/instances/` → 401). We did not test acting on another instance: the rules forbid it.

**poweroff and friends (run 2 only: `--end-method poweroff`, `runtype="ssh"`,
`nvidia/cuda:12.8.1-devel-ubuntu22.04`, machine 42769, one run).** Each command was reported to
R2 before it ran and again 10 s after:

| command | rc | output |
|---|---|---|
| `poweroff` | 1 | `System has not been booted with systemd as init system (PID 1). Can't operate.` |
| `poweroff -f` | 1 | `Powering off. Failed to reboot: Operation not permitted` |
| `poweroff -ff` | 1 | same (no `CAP_SYS_BOOT`: `CapEff=00000000a80405fb`) |
| `shutdown -h now` | 1 | same as `poweroff` |
| `kill -TERM 1` | 0 | no effect: PID 1 (`/bin/sh -c ... bash /.launch`) ignores TERM |

The box was still alive afterwards. The instance stayed `actual_status=running` (and billing) for
five more minutes, until the laptop destroyed it (`{"success": True}` in 1.1 s; contract
`deleted_at` +418 s). Nothing ever went to `exited`/`stopped`, so the "does storage keep billing
after poweroff" question never came up: in this configuration poweroff did not even stop the
container. Per Vast's docs, a *stopped* instance keeps billing storage.

**What this shows, and what it does not.** It is one run on one host, with one image and one
runtype. Under `runtype="ssh"`, Vast's `/.launch` was PID 1 and the container had no
`CAP_SYS_BOOT`, so no poweroff variant could act. We did not test:
- other runtypes (with `args`, the image's own entrypoint is PID 1);
- other images;
- other hosts.

The result is at odds with CLAUDE.md and `lab.backends.skypilot`'s docstring table ("Vast:
`poweroff` ends the rental"). But those describe **SkyPilot-launched** boxes, and this spike did
not exercise SkyPilot's launch path (its runtype, image and onstart). So correcting CLAUDE.md and
the docstring needs a check on the SkyPilot launch path first. A separate task (B1) is doing that
check now. The same docstring's other line ("a no-op inside an unprivileged container") is the
one that matches what we measured here.

**For Task 4 (`end_rental()` in the stdlib worker):**
- Primary method: the same DELETE via `urllib.request` (method `DELETE`, Bearer header, body `{}`),
  retried with backoff. Treat HTTP 200 with `success: true` as done; also treat 404
  `no_such_instance` as done (already gone).
- Do **not** count on `poweroff -f` as a fallback. In the one configuration tested (run 2,
  `runtype="ssh"`, as in all three spike rentals) it could not work. If the worker's boxes are
  created the same way, expect the same until a test shows otherwise. If the DELETE keeps failing, the laptop's destroy (by id)
  plus reconcile are the only mechanisms left.
  Untested alternative: `PUT .../instances/$CONTAINER_ID/ {"state": "stopped"}` with the same
  key. It would stop GPU billing but keep the disk.
- Hygiene: the worker should **remove `CONTAINER_API_KEY` from the task's environment** before
  running experiment code. The key can only touch its own instance, but a task has no reason to
  destroy its own machine.

## 2. `create_instance`: exact kwargs (vastai-sdk 1.0.13)

`VastAI.create_instance(id, image=None, disk=10, **kwargs)` calls
`vastai.api.instances.create_instance`, which sends `PUT /api/v0/asks/<id>/` with this JSON:

| kwarg | JSON field | what we used / notes |
|---|---|---|
| `id` | URL path | the offer's `id` from `search_offers` (each offer rents once) |
| `image` | `image` | `vastai/base-image:cuda-12.8.1-auto`, `nvidia/cuda:12.8.1-devel-ubuntu22.04` |
| `disk` | `disk` | 40 (GB, float). Price the offer search with the same `storage=40` |
| `label` | `label` | `lab-laboratory-<job_id>-m01`. Comes back as `label` in `show_instances` |
| `onstart_cmd` | `onstart` | script text, run by bash as root after Vast's `/.launch` init. **≤ 16 KB** per Vast's CLI docs ("`--onstart-cmd` is limited to 16KB"). The plan's ≤ 3,500 chars is well inside that. Its stdout goes to the container log (`VastAI.logs`); our `echo` lines showed up there |
| `env` | `env` | a **dict** `{"NAME": "value"}` (SDK ≥ 1.0; the old `-e K=V` string is legacy). Present in the onstart env and in PID 1's. It is visible to anyone with the account key via `show_instances[].extra_env`, so never put secrets in it |
| `runtype` | `runtype` | `"ssh"` (the CLI's default). Also accepted: `"ssh_proxy"`, `"ssh_direc ssh_proxy"`, `"jupyter_…"`, `"args"`. With ssh/jupyter, Vast replaces the image entrypoint with `/.launch`, and the onstart runs after it. With `args`, the image runs as-is and `onstart` becomes the entrypoint |
| `cancel_unavail` | `cancel_unavail` | `True`: fail instead of creating a stopped instance |
| `price` | `price` | omitted (on-demand). A value makes it an interruptible bid |
| `login`, `extra`, `args`, `template_hash`, `user`, `volume_info`, `python_utf8`, `lang_utf8`, `jupyter_lab`, `jupyter_dir`, `force` | same / similar | not used |

Under `runtype="ssh"`, **Vast builds its own layer on top of the image** the first time a host
sees it. The cold run's `status_msg` showed `#4 [1/6] FROM docker.io/nvidia/cuda:…` and then an
`apt-get` install. That layer installs ssh, rsync, curl, wget and **python3**. So even
`nvidia/cuda:*-devel`, which ships neither curl nor python3, had both by the time the onstart ran
(python 3.10 from Ubuntu 22.04). Our onstart's apt bootstrap (`apt-get install curl python3` if
missing) never had to run. Keep it as a fallback, e.g. for `runtype="args"`.

## 3. Pre-signed R2 URLs from inside the box

The URLs came from `R2Store.from_env()._s3.generate_presigned_url(...)`: SigV4
(`X-Amz-Algorithm=AWS4-HMAC-SHA256`), 1 h expiry, about 390–400 characters, keys under
`fleet-spike/<job_id>/`. The onstart fetched stage 2 (14 KB of bash) through a pre-signed GET and
ran it. Stage 2 then ran these tests:

| test | run 1 | run 2 | run 3 |
|---|---|---|---|
| curl GET `input.txt` (code, s) | 200, 0.83 | 200, 0.82 | 200, 1.56 |
| sha256 of the GET payload matches | yes | yes | yes |
| python3 urllib GET + PUT | 200 / 200 (3.1 s) | 200 / 200 (3.0 s) | 200 / 200 (2.8 s) |
| curl PUT status reports | 200 (all) | 200 (all 12) | 200 (all) |

All hosts were in South Korea, with R2 auto-region. The PUTs used curl `--upload-file` with no
Content-Type, and urllib with its default Content-Type. Both worked, because only `host` is
signed. After each run the script deleted every key under its prefix: 7, 15 and 7 objects, 0
left each time. The laptop saw each report within one 5 s R2 poll. R2's `LastModified` trailed
the box's own timestamp by 1–2 s, which bounds clock skew plus upload time.

## 4. Boot time and image choice

All times are measured from the rental's `start_date` (≈ the `create_instance` call, +0.6 s).

| run | image | host state | `running` first seen | onstart first line | first report in R2 |
|---|---|---|---|---|---|
| 1 | `vastai/base-image:cuda-12.8.1-auto` (7.8 GB compressed) | warm, machine 42769 | ≤ +33 s | **+36.1 s** | +43.7 s |
| 2 | `nvidia/cuda:12.8.1-devel-ubuntu22.04` (4.9 GB) | warm, machine 42769 | ≤ +34 s | **+42.2 s** | +48.9 s |
| 3 | `nvidia/cuda:12.8.1-devel-ubuntu22.04` | **cold**, machine 45110 | +306 s | **+301.6 s** | +309.3 s |

The cold run's `status_msg` timeline: layer download from +34 s, `Downloaded newer image` at
+169 s, Vast's build (`#4 [1/6] FROM …`, then `apt-get update` / installs) from +187 s,
`success, running …/ssh` at +306 s. That makes the cold path about 2.8 min of pull plus 2.2 min
of Vast's ssh-layer build. We did not measure a cold boot of `vastai/base-image`. Note that runs
1 and 2 landed on the same machine, so the two warm numbers are one host's.

Both images had, at onstart time: `nvcc` 12.8 (`cuda_12.8.r12.8`), NVRTC
(`/usr/local/cuda/lib64/libnvrtc.so`), `nvidia-smi`, curl, wget and python3. The base image is
Ubuntu 24.04 with python 3.12. The devel image is Ubuntu 22.04 with python 3.10, added by Vast's
layer.

**Recommended default: `vastai/base-image:cuda-12.8.1-auto`**, with host filter
`cuda_max_good >= 12.8`. Reasons:
- It is built FROM `nvidia/cuda:12.8.1-cudnn-devel-ubuntu24.04`, so it has **both** paths the
  plan needs: NVRTC for CuPy, and `nvcc` for CGBN.
- It has curl and python3, and per its Dockerfile it **ships uv** (the `UV_*` env vars are set;
  we did not probe the binary on the box). That saves the worker its uv install.
- It is Vast's own base image. Vast's docs say these are pre-cached on many hosts, and it booted
  to the onstart in 36 s on a warm host.
- It is designed for Vast's `/.launch`, so Vast's ssh-layer build should have little left to
  install. This was not measured cold.
- CUDA 12.8 is the first release that targets Blackwell (RTX 5090, sm_120) natively.

The cost of that choice: on a host that has never seen it, the pull is about 1.6× the plain
devel image's. Fall back to `nvidia/cuda:12.8.1-devel-ubuntu22.04` (smaller and standard) if
measured boots disagree. Either way the fleet should measure boot per machine, not assume it.

## 5. Billed price vs offer

| run | offer `dph_total` | instance `dph_total` | `dph_base` | `storage_cost` ($/GB-month) |
|---|---|---|---|---|
| 1 | 0.051111 | 0.051111 | 0.040 | 0.20 |
| 2 | 0.051111 | 0.051111 | 0.040 | 0.20 |
| 3 | 0.051111 | 0.051111 | 0.040 | 0.20 |

The rate matched exactly. The search was priced with `storage=40`, and that equals `disk=40`.
All three were the cheapest tier, from the same provider pool (GTX 1080s in South Korea). This
does not prove the rate never differs from the offer, so Review Focus 4 (use the instance's
billed `dph_total`) stays right.

Vast's own per-instance charges (`VastAI.show_invoices_v1(charges=True, …)`) split each rental
into `gpu` ($0.040/h), `disk` ($0.011/h) and bandwidth ($0 here) lines.

### Billing tail: hours are billed past deletion

Disk bills from creation, so the disk line gives the cleanest measure of the tail. Source:
`spike-charges.json`, which holds the settled billed hours and the contracts' `start_date` /
`deleted_at`. Vast rounds billed hours to 0.001 h, i.e. ±1.8 s.

| run | ended by | lifetime (start → `deleted_at`) | billed disk h | billed GPU h | tail (disk) |
|---|---|---|---|---|---|
| 1 | self-DELETE | 113 s (0.031 h) | 0.088 (317 s) | 0.088 | **+204 s** |
| 2 | laptop `destroy_instance` | 418 s (0.116 h) | 0.134 (482 s) | 0.128 | **+64 s** |
| 3 | self-DELETE | 378 s (0.105 h) | 0.176 (634 s) | 0.101 | **+256 s** |

The charges did not jump straight to their final value; they **kept growing after the rental
had left every listing**. The intermediate readings below are *operator-read*: hand-run
read-only charges queries, not in the recorded evidence. Only the settled values are in
`spike-charges.json`. Run 1 read 0.032 h right after deletion and 0.088 h minutes later. Run 3's
GPU-hours, read at intervals after its 14:57:34 deletion:

| UTC | 14:58:09 | 14:59:47 | 15:00:01 | 15:01:33 | 15:03:04 | 15:04:35 → 15:07:37 |
|---|---|---|---|---|---|---|
| GPU h | 0.033 | 0.055 | 0.067 | 0.089 | 0.101 | 0.101 (settled) |
| disk h | 0.108 | 0.130 | 0.141 | 0.164 | 0.176 | 0.176 (settled) |

**Was the box still running during the tail? Not determined.** After its DELETE, stage 2 sleeps
90 s and then PUTs `status-afterdelete.json`. The script never looked for that object. Its
observe loop ended as soon as the rental left the listing, 10–13 s after the DELETE. Teardown and
the R2 cleanup ran straight after, well before the 90 s were up.

A later listing of `fleet-spike/` was empty (*operator-read*), but that does not settle it
either. A missing PUT fits a dead container, but it also fits a container whose network was cut,
or an upload that failed. Nothing recorded whether, or when, the box tried.

So the tail may be purely on the billing side, or the container may have lived through part of
it. Its mechanism is unknown. In this sample of 3, a self-DELETE left a longer tail (3.4 and
4.3 min) than a destroy from the laptop (1.1 min).

What this means for the fleet:
- A machine's `spent` is **not final** at `dph_total × (deleted_at − start)`. The committed-budget
  invariant should hold each ended machine's slice open for a **billing tail** before releasing
  it. Use **≥ 5 min × billed `dph_total`**: the worst observed tail was 4.3 min (run 3, 255 s,
  from `spike-charges.json`). Read the real
  figure afterwards from the charges API (`show_invoices_v1(charges=True)`, source
  `instance-<id>`).
- At $0.70/h (an RTX 5090) a 5-minute tail is about $0.06 per machine. That is small, but a run
  that churns machines pays it every time. This argues for letting the laptop destroy idle
  machines it can reach, and keeping the box's self-DELETE as the dead-man path. With n = 3 that
  difference is not proven.
- On the cold host (run 3) the settled GPU hours (0.101) are below the disk hours (0.176), by
  about the ~300 s the pull and build took. That *suggests* the load was not billed as GPU time;
  it is an inference from one cold run.
- Task 7's live smoke should re-measure the tail at a realistic price, with more than one
  sample. To settle whether the box lives through the tail, it should keep polling R2 for the
  after-delete report for ≥ 2 min after the rental leaves the listing, before it cleans up.

## 6. `create_instance` / listing behaviour

- **`create_instance`:** HTTP round trip 0.85 s, 0.92 s and 1.05 s.
  - Success (dict): `{"success": true, "new_contract": <instance id>, "instance_api_key": "<64
    hex>"}`. **`instance_api_key` is a secret.** It is that instance's own key (the same thing the
    box gets as `CONTAINER_API_KEY`). Log redaction must mask it by field name, because a bare
    64-hex value has no recognisable shape. The first version of this script leaked it into its
    results file this way. It is fixed, and the key belonged to an instance that is now destroyed.
  - Error: the SDK calls `raise_for_status()`, so errors arrive as `requests.HTTPError`. Its
    message **contains the full URL including `?api_key=<account key>`**, so always pass it
    through `lab.redact` before logging. Example (create on a dead ask id): HTTP 400, body
    `{"success":false,"error":"invalid_args","msg":"error 404/3603: no_such_ask  Instance type by
    id 1 is not available.","ask_id":1}`.
- **`destroy_instance`:** success `{"success": True}` in 1.1 s. An already-gone id gives HTTP 404
  `{"success": false, "error": "no_such_instance", "msg": "Instance N not found."}` (raised).
- **`show_instances()` while booting.** The row is listed immediately (+0 s) with
  `actual_status=None`, `cur_state="running"`, `intended_status="running"`, `dph_total` already
  final and `start_date` set. Next comes `actual_status="loading"`, where `status_msg` carries
  docker pull progress (`<layer>: Verifying Checksum`, `Pull complete`, `Status: Downloaded newer
  image for …`) and then Vast's build log (`#6 8.271 Get:9 http://archive.ubuntu.com …`). Then
  `actual_status="running"` with `status_msg="success, running <image, ':'→'_'>/ssh"`.
  `uptime_mins` fills in about a minute after `running`. `inet_down_billed`/`inet_up_billed`
  appear after about a minute; their units are unclear, and bandwidth was billed $0.
  `show_instances()` is deprecated in the SDK (`DeprecationWarning`). It returns **every** rental
  on the account with `onstart`, `extra_env` and `jupyter_token`. SkyPilot's Vast onstart embeds
  the account API key, so never log raw rows; project to a field whitelist.
- **`show_instances_v1(params)`** with `select_filters={"label": {"in": [label]}}` (JSON-encoded),
  `order_by`, `limit<=25` and `select_cols` filters on the server side. Response keys:
  `instances`, `instances_found`, `label_counts`, `next_token`, `success`, `total_instances`.
  It returned 1 row while ours was alive and 0 after. Still apply the anchored label regex
  locally (Global Constraints).
- **Gone means gone from listings within one poll:** a destroyed or self-deleted rental left
  `show_instances` within ≤ 13 s of the delete (10 s, 6 s and 13 s measured). Billing did not stop then (see above).
- **Contract records** (`VastAI.fetch_contracts(contract_ids=[…])`) keep `start_date` and
  `deleted_at` after deletion. That is the authoritative lifetime for reconciling spend.
- Politeness: every Vast call in a run was ≥ 2 s after the previous one (checked from the
  recorded call log). There were 18, 34 and 33 calls per run.

## Cost

Vast charges API (`show_invoices_v1(charges=True)`, per `instance-<id>`), recorded in
`spike-charges.json` (read at 15:23 UTC). These are the settled figures. Three hand reads at
15:04–15:08 UTC (*operator-read*) gave the same values:

| run | instance | GPU | disk | bandwidth | total |
|---|---|---|---|---|---|
| 1 | 66434015 | 0.088 h × $0.040 | 0.088 h × $0.011 | $0 | $0.005 |
| 2 | 66434507 | 0.128 h × $0.040 | 0.134 h × $0.011 | $0 | $0.006 |
| 3 | 66435758 | 0.101 h × $0.040 | 0.176 h × $0.011 | $0 | $0.006 |
| | | | | **total** | **$0.017** |

R2: a few dozen requests, negligible. Cap: $2.

## Other notes for later tasks

- Every SkyPilot-launched Vast box (the current `lab-break-hashes-*` rentals included) holds the
  **account** API key: `sky/provision/vast/utils.py` writes it to `~/.vast_api_key` from the
  onstart. The direct-rental path avoids this entirely; nothing but pre-signed URLs reached our
  boxes.
- The box's `nproc` / `/proc/meminfo` `MemTotal` showed 24 cores and ~31 GiB on machine 42769
  (runs 1 and 2), and 4 cores and ~16 GiB on machine 45110 (run 3). The offers listed
  `cpu_cores_effective` 6 and 2. So `nproc` exceeded the rental's listed share on both hosts.
  Don't size worker parallelism from `nproc` alone.
- `search_offers(query, order="dph_total", limit, storage=<disk GB>)` with
  `num_gpus=1 reliability>=0.95 rentable=true rented=false cuda_vers>=12.8 disk_space>=40
  inet_down>=200 dph_total<=0.2` returned in 0.7–2.9 s. The cheapest qualifying offers
  ($0.051/h) were all Pascal GTX 1070/1080/Titan Xp in South Korea. Those are fine for
  lifecycle tests, but CUDA 12.8 still compiles for sm_61; CUDA 13 drops Pascal.
- Onstart pattern that worked, and that Task 4 can copy: a short stage 1 (bootstrap curl/python3
  only if missing, then fetch stage 2 via one pre-signed GET with
  `curl --retry 8 --retry-all-errors` and a python3 fallback), then `exec` stage 2. The worker
  script never lives in the instance record, only a URL that expires.
