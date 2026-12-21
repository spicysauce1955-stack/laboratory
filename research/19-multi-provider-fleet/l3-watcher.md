# L3: the fleet watcher, live (G2, 2026-12-20)

What was tested: the remote fleet watcher, deployed for real, against a real Vast + RunPod
fleet run whose laptop-side loop was killed with SIGKILL. Code: branch `feat/multi-provider-fleet`
at `a7df034` (lab 0.15.1 by its static version). SaladCloud was **not** part of it: the account
has no credit, so its leg of the plan's G2 is deferred with the rest of Salad's live
verification.

## Deploy

`deploy/fleet-watcher/deploy.sh` (no flags), from the branch checkout, with the official doctl
1.186.0 binary (the snap doctl cannot resolve DNS from this environment).

| Step | Result |
|---|---|
| Keys found | Vast, RunPod (no Salad key set, so Salad is left out; `EXPECTED=vast,runpod`) |
| Wheel | `laboratory-0.15.1-py3-none-any.whl`, uploaded to `fleet/_watcher/wheels/`, pre-signed URL never printed |
| Droplet | `lab-fleet-watcher-20261220T192525Z`, s-1vcpu-1gb, nyc3, ubuntu-24-04-x64 |
| Heartbeat | confirmed about 2 min after the create: `watcher_id` = the droplet's name, `lab_version` 0.15.1, `providers` exactly `vast,runpod` |
| Old droplets | none to delete (first deploy) |

`lab doctor --cloud fleet --providers vast,runpod` right after: every check `ok`, including
`fleet_watcher: heartbeat 20 s old from lab-fleet-watcher-20261220T192525Z (lab 0.15.1): watches
bucket lab-artifacts, providers vast, runpod`, and `runpod_key: the key has pods:read,
catalog:read, billing:read`.

## The run

`20261220-192759-4880f1`: fixed mode, `--providers vast,runpod --accelerators RTX4090 --machines 2`,
`--budget 2`, the sha1pow workload with long tasks (`zero_bytes=8 work=2^44`, seeds 0-3, about
13.5 min each on a 4090).

| | Vast | RunPod |
|---|---|---|
| Instance | 67001589 (machine 152108) | `pnbss7x5jkku0n` (Community) |
| Price | $0.3817/h billed | $0.34/h |
| Created | 19:28:16Z | 19:28:15Z |
| Ready (worker's first status) | 19:29:37Z (1.4 min) | 19:34:37Z (6.4 min) |

RunPod facts read live from this pod:
- `createdAt` comes as `2026-12-20T19:28:15.33Z` and parses (`Instance.created_at`), which is
  what the watcher's too-young guard (R20) reads.
- The `stopAt` lease moves: the listing showed `stopAt` 19:47:37Z at about 19:32:40Z, i.e. the
  loop's PATCH renewed it about 15 min ahead.
- The create body's `restarts {NEVER, terminateOnExit}` is kept: the next pod's listing (the
  diagnostic run below) shows `restarts: {policy: NEVER, terminateOnExit: true}` and
  `cudaVersion: 13.4`.

## The kill

The loop (pid 173784) was SIGKILLed at **19:38:22Z**, with both machines working (tasks s0 and
s1 assigned). Its last heartbeat in R2 was **19:38:07Z**. Nothing called `lab status`, `lab
wait` or `lab cancel` on the run afterwards: any of them would have run the backend's own
destroy round and hidden what the watcher does.

| Time (UTC) | What happened |
|---|---|
| 19:42:23 | Vast finished s0 and uploaded its result (nobody to verify it) |
| 19:48:11 | RunPod worker: `dead-man: no fresh loop heartbeat for 600s`, phase `ending` |
| by 19:48:31 | **RunPod pod gone** from the listing: the worker deleted its own pod with the pod-scoped key, the first live run of that path. The lease (19:53) had not run out yet, so the delete was the worker's. |
| ~19:48 | Vast worker: dead-man fired, but its self-delete failed: `end rental failed: DELETE failed: URLError`, retried; it kept heartbeating `ending` until 19:53:51 |
| **19:53:40** | **The watcher destroyed Vast 67001589** (`outcome: confirmed`), 933 s after the last loop heartbeat: silent > 900 s, inside 15 min + 60 s |
| 19:54:44 | Neither provider lists any machine of the run |

`fleet/<run>/watcher_log.jsonl` has exactly one line, naming the one machine the watcher ended:

```json
{"at": "2026-12-20T19:53:40.404318+00:00", "instance_id": 67001589, "provider": "vast",
 "label": "lab-multi-p-226c-20261220-192759-4880f1-m02", "outcome": "confirmed"}
```

The watcher ran a pass every minute from 19:28 on, while the run was live (19:28-19:38) and
while it was silent but under 15 min (19:38-19:53), and ended nothing in either. Its heartbeat
was rewritten 1.4 s after the destroy (19:53:41.8Z), so a pass with a destroy in it finishes well
inside the unit's `TimeoutStartSec=50`.

## The restarted loop

At 19:56:18Z the `fleet_stop` marker was written (the same JSON `lab cancel` writes) and the loop
was started again by hand (`python -m lab.fleet.loop <run_id>`). It:
- folded the watcher's line in: `m02 was destroyed by the fleet watcher (instance 67001589 on
  Vast, at 2026-12-20T19:53:40Z): its loop was silent; ended at its first listing without it`;
- honoured the stop: `cancelled by user: 0/4 tasks verified; teardown succeeded` (19:56:56Z),
  `teardown_detail.via` `fleet loop teardown`, `remaining: []`;
- closed the money at `spent_usd` $0.3727 of the $2 budget, `machines_live` 0.

## What this shows, and what it does not

- **The watcher does its job.** A self-delete *did* fail, and the watcher ended that machine on
  time; its log named it; the loop folded the log in and closed the run with a confirmed teardown.
- **A Vast self-delete can fail.** This is the first such failure seen (the per-instance API
  DELETE answered nothing usable for about 5 min, `URLError`, while the laptop reached Vast's API
  throughout). The box is gone, so the cause is not known. It is the case the watcher exists
  for; without the watcher, the box would have billed until someone noticed.
- The worker's own 10 min dead-man runs out before the watcher's 15 min silence, so the watcher
  only ever acts on what a self-delete left behind (ruling R25). Its destroy was exercised here
  only because one self-delete failed.
- **Not covered:** Salad (deferred); a RunPod pod stopped by its lease rather than deleted
  (`EXITED`, which the watcher ignores while its disk may still bill: it did not happen here);
  RunPod's own billing record for the pod (`/v2/billing/pods` had no row for it yet when asked
  minutes later).

Spend: the run $0.37 by its own accounting; the watcher droplet ~$6/month while it is kept.

## After G2: RunPod and the image (diagnostic runs)

G2's RunPod worker hashed at `rate_cps` 7.8 x 10^6: the sha1pow workload's `backend=auto` had
fallen back to the CPU on that RTX 4090 (a 4090's GPU rate is ~2.2 x 10^10). Two RunPod-only
diagnostic runs followed, both with `backend=gpu` so an unusable GPU fails the task instead of
crawling:

| Run | Image | What happened | Spend (run's accounting) |
|---|---|---|---|
| `20261220-195838-614e43` | `vastai/base-image:cuda-12.8.1-auto` (the default) | 3 Community 4090 pods; two sent no status within the 900 s boot allowance (dead launches), the third was cancelled while booting; no worker ever started | $0.27 |
| `20261220-203108-d948b5` | `nvidia/cuda:12.8.1-base-ubuntu24.04` | the worker wrote its first status **~30 s** after the create, then ended: `uv is missing and could not be installed` | $0.19 (Community out of stock: Secure at $0.89/h) |

Why: the default image is **8.22 GB compressed** (Docker Hub; the `-auto` tag was last pushed
2026-12-18). Vast hosts keep it cached, which is why the Vast spike chose it, but a RunPod
Community host pulls it cold, often past the 15 min boot allowance (G2's one pod happened to make
it in 6.4 min). The 0.10 GB `nvidia/cuda` base image boots in seconds, but it has neither curl
nor wget, and astral's uv installer needs one of them even when the worker fetches the installer
itself. The worker now falls back to uv's release tarball through Python's own `urllib`
(ruling R27), so the small image works on both providers. With that image, the onstart
supervisor's backstop DELETE (curl or wget only) cannot run, so a box whose worker cannot end it
is ended only by the watcher (and, on RunPod, by the pod's lease).
