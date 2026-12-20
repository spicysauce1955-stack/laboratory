# RunPod L1 spike — 2026-12-20 (live, user-approved, total spend $0.015)

There were five throwaway Community pods, all `NVIDIA RTX A4000` at a `cost` of $0.17/h, image
`python:3.12-slim`, with `restarts {policy: NEVER, terminateOnExit: true}` and a `stopAt` backstop
on each. The scripts are throwaway and live outside the repo. Every pod was deleted, and the
account was empty afterwards. The balance went from $25.00 to $24.985.

| Question | Result |
|---|---|
| Out-of-stock wording | HTTP 400, `detail`: "There are no longer any instances available with the requested specifications. Please refresh and try again." Seen for A5000 Community (really out of stock) and for an impossible `allowedCudaVersions: ["9.0"]`. |
| Unknown GPU id | HTTP 422, `detail`: "Unknown GPU type: NVIDIA GeForce RTX 9999" |
| Create → RUNNING | The create response already said `RUNNING`; `startedAt` came about 1 s after create (small cached image). |
| `Idempotency-Key` | The same key and body returned 201 with the **same pod id**; no second pod. |
| `PATCH stopAt` | 200. Moving it earlier or later both work: this is the lease renewal. |
| Lease stop | The pod went `EXITED` **42 s after `stopAt`** (5 s polling). `stopAt` was cleared on stop, and `DELETE` of the EXITED pod returned 204. |
| `terminateOnExit` on exit 0 | The pod was removed entirely: `GET` returned 404 about 60 s after start. No `TERMINATED` status was ever observed. |
| Injected `RUNPOD_API_KEY` (pod D probing pod E) | Present. Own pod: `GET` 200. Another pod: `GET` and `PATCH` both 404 (its existence isn't revealed). `GET /pods` (list) 403. Create 403. Clearing its own `stopAt` 403. Balance 403. Catalog 403. |
| Self-delete with the injected key (pod C) | It works: the pod was gone (404) right after its `DELETE`. |
| Logs | `GET /v2/pods/{id}/logs?source=container` is SSE and works while the pod runs (read timeout ≥ 30 s). It returns 404 after the pod is deleted. |
| Rate limits (headers) | 180/min, 7,200/h, 86,400/day per user. |
| User's controller key scopes | `pods:read`/`pods:write` and `billing:read` work. `catalog:read` and `account:read` were **refused (403)**. |
| Billing API | `GET /v2/billing/pods?bucketSize=hour&lastN=2` returned 200 but no records about 6 min after the pods ended. Hour buckets probably appear after the hour closes; re-read later. |

**What this means for the design:**
- RunPod gets the same self-stop as Vast: delete its own rental with a key scoped to that rental.
  On top of that come `terminateOnExit` and the `stopAt` lease.
- The out-of-stock wording is now known, so other 400s can be treated as request bugs.
- The controller's key must gain `catalog:read`, or the fleet cannot list RunPod offers.

## Catalog read with the user's second key (2026-12-20, ~11:50 UTC, read-only, free)

The new key works for `catalog:read` and `account:read`. `GET /v2/account/limits` returns
`spendRate {limit: 80, current: 0}` and `serverlessWorkers {limit: 10}`. It has **no
concurrent-GPU field**, so the 8-GPU tier cap can only be learned from a 409.

Prices are list $/h per GPU. µ$ per Gmodmult uses the Vast-measured speeds:

| GPU | Community $/h | Stock | Secure $/h | Stock | µ$/Gmodmult (Community) |
|---|---|---|---|---|---|
| RTX 4090 | 0.34 | LOW | 0.89 | HIGH | 95 |
| RTX 5090 | 0.69 | NONE | 1.39 | LOW | 160 |
| RTX 4080 / 4080 SUPER | 0.27 / 0.28 | NONE | 0.50 | NONE | 107 / 111 |
| RTX 3090 | 0.22 | NONE | 0.50 | NONE | 142 |
| RTX 5080 | 0.39 | LOW | 0.59 | NONE | (unmeasured) |
| RTX 4070 Ti | 0.19 | NONE | 0.50 | NONE | (unmeasured) |
| L4 | 0.44 | NONE | 0.69 | MEDIUM | 789 |
| RTX A4000 | 0.17 | LOW | 0.25 | LOW | (unmeasured) |

**Gotcha:** a tier a GPU type is not sold in shows a **price of 0** (e.g. RTX 3070 Secure,
RTX 3080 Secure, A100-SXM4-40GB Secure). The adapter must read 0 as "not offered", never as
free. Community stock was thin at this hour. Most consumer cards read NONE, and the Community 4090
read LOW. At $0.34 that 4090 matches Vast's best (about 95 µ$/Gmodmult, against Vast's 132 average).
