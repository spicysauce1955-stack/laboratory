# RunPod as a second fleet provider -- research notes (read 2026-12-20)
Legend: VERIFIED = read in official docs / OpenAPI spec / SDK source. INFERRED = my reading, not stated.
Raw artifacts saved in ./raw/ (openapi.json for v2 fetched unauthenticated from https://api.runpod.io/v2/openapi.json).
No account created, no authenticated call made, no money spent.

## 1. Auth, base URL, version, limits, SDK
- VERIFIED: Current API is REST **v2**, base `https://api.runpod.io/v2`. Bearer auth `Authorization: Bearer <key>`; everything except sign-up and the openapi download needs a key. https://docs.runpod.io/api-reference-v2/overview.md , spec https://api.runpod.io/v2/openapi.json (title "Runpod REST API", version 2.0.0, server https://api.runpod.io)
- VERIFIED: REST **v1** (`https://rest.runpod.io/v1`) "will be retired on November 15, 2026" (already past today; rest.runpod.io did not answer my curl). https://docs.runpod.io/api-reference-v2/migrate-from-v1.md . GraphQL: guide says it applies to GraphQL users too but gives NO retirement date. Do not build on GraphQL or v1.
- VERIFIED: Errors are RFC 9457 problem+json (title/status/detail). Unknown body fields -> 422. Same migrate page.
- VERIFIED: Rate limits are per user (shared across processes using the key), three windows (minute/hour/day), values NOT published; read headers `RateLimit-Policy` (q,w) and `RateLimit` (r,t); 429 carries `Retry-After`. https://docs.runpod.io/api-reference-v2/rate-limits.md
- VERIFIED: Key types in console: All / Restricted (per-Serverless-endpoint access) / Read Only. https://docs.runpod.io/get-started/credentials.md . The v2 spec tags operations with scopes (`x-runpod-scope: pods:write`, `pods:read`), and "Keys are scoped to the permissions granted when created" (spec securityScheme description). INFERRED: you can mint a key with only pods:* scope for the controller; the docs pages I read do not show the console UI for choosing pods scopes.
- VERIFIED: Official Python SDK `runpod` on PyPI, v2.5.0 (2026-12-11), Python >=3.11; its `runpod/api/ctl_commands.py` `create_pod/get_pods/terminate_pod/get_gpus` now call REST v2 (`POST /v2/pods`, `GET /v2/catalog/gpus`, ...). https://pypi.org/project/runpod/ , https://github.com/runpod/runpod-python/blob/v2.5.0/runpod/api/ctl_commands.py , rest.py. README is now about `App/@app.task` and `rp` CLI. INFERRED: for a controller, plain httpx against v2 is simpler than the SDK (SDK has a lot of unrelated surface; also its `cloud_type="ALL"` simply omits `cloud`, which the spec says defaults to SECURE -- so "ALL" is probably not really "any cloud").
- `GET /v2/account/limits` (needs `account:read`): `spendRate.limit/current` (USD/h), `serverlessWorkers.limit`; no concurrent-GPU field. https://docs.runpod.io/api-reference-v2/account/get-account-limits.md
- `GET /v2/billing/balance` exists (balance + billing mode). https://docs.runpod.io/api-reference-v2/billing/get-the-account-balance.md

## 2. Listing supply
Endpoint: `GET /v2/catalog/gpus?include=AVAILABILITY&product=POD[&cloud=SECURE|COMMUNITY][&count=N][&countryCodes=FR,DE][&cudaVersions=12.8 | &minCudaVersion=12.4][&minVcpuCountPerGpu=][&minRamPerGpu=]` (OpenAPI https://api.runpod.io/v2/openapi.json ; docs https://docs.runpod.io/api-reference-v2/catalog/list-gpu-types). All VERIFIED (spec).
- `include=AVAILABILITY` REQUIRES `product` (POD|CLUSTER|SERVERLESS) and vice versa (400 otherwise). `cloud` default SECURE -- you must query twice (SECURE, COMMUNITY) to see both.
- GpuType fields: `id` (use for pod create; e.g. "NVIDIA GeForce RTX 4090"), `name`, `pool`, `manufacturer`, `memory` (VRAM GB), `secure` (bool), `community` (bool), `price{secure,community,serverless}` = list USD/h for ONE GPU, `maxCount{secure,community}`, and with availability: `availability` NONE|LOW|MEDIUM|HIGH, `minVcpuCount`, `minRam`, `dataCenters[{id,name,availability}]`, `cudaVersions[{version,available}]`.
- Price is **fixed per GPU type per cloud**, not per host (VERIFIED: "List price ... for a single GPU of this type"; actual billed = pod `cost`). Stock is a 4-level bucket (NONE/LOW/MEDIUM/HIGH), NOT a count and NOT per host. Vast migration page: "no per-machine reliability score, bandwidth price, or host choice." https://docs.runpod.io/migrate/vast-ai.md
- Filters available: datacenter (via `dataCenterIds` on create; `GET /v2/catalog/datacenters?include=GPU_AVAILABILITY&regions=EUROPE`), country (`countryCodes` on catalog read; **create has no country field** -- v1's country placement was removed, migrate-from-v1), CUDA (exact set or min). No reliability, no bandwidth, no host id.
- Consequence: ranking "price per unit of work" is per-GPU-type with a flat list price; there are no per-host offers, no dead-host memo key (no machine id exposed -- pod has `dataCenterId`, `cudaVersion` only).

## 3. Create a pod  (`POST /v2/pods`, scope pods:write)
Source: spec CreatePodRequest + https://docs.runpod.io/api-reference-v2/pods/create-a-pod (all VERIFIED unless marked).
- Required: `name`; exactly one of `gpu` {id*, count=1, allowedCudaVersions[] | minCudaVersion, minRamPerGpu, minVcpuCountPerGpu} or `cpu`; `image` unless `templateId`.
- Other fields: `cloud` SECURE(default)|COMMUNITY, `dataCenterIds[]`, `disk` (container disk GB), `env` (object), `ports` ("port/proto"), `args` (raw string) / `cmd[]` / `entrypoint[]`, `registry`, `mounts{persistent{size,path}|network[]|global[]|external[]}`, `startSsh`, `startJupyter`, `globalNetworking`, `templateId`, `queue{startsAt,expiresAt,allowedHours,notifyEmail}`, `stopAt` (RFC3339), `restarts{policy ALWAYS|ON_FAILURE|NEVER, max, terminateOnExit}`.
- Arbitrary public image: yes; `image` is a Docker reference. Vast page: "Runpod runs the image's own ENTRYPOINT with `cmd` as arguments" and start script = `cmd: ["bash","-c","..."]`. nvidia/cuda images have no ENTRYPOINT worth mentioning, so `cmd:["bash","-c",...]` works (INFERRED for nvidia/cuda specifically; not tested).
- Env vars: `env` object. Create body limit 102,400 bytes (413) incl. template.
- Name/label: `name` is REQUIRED, free text; list has NO server-side name filter (filters = tags only, `?filters=` URL-encoded JSON `{"tags":[{"key":..,"values":[..]}]}`); tags exist (`/v2/tags`, `/v2/tags/{id}/resources`) but CreatePodRequest has NO tags field, so tagging is a second call. Docs page on tags is under Organizations (https://docs.runpod.io/organizations/orgs-resource-tagging.md) -- INFERRED that tags need no org plan; UNVERIFIED. Practical: encode `lab-<project>-<jobid>` in `name` and filter client-side (list is paginated, up to 1000/page, `pagination.nextCursor`).
- Idempotency: header `Idempotency-Key` (<=128 chars), same key+same body within 24h returns the first create's 201; different body = 409; key is not consumed by a failed create; cannot be combined with `queue` (400).
- No stock: **HTTP 400** with only a human-readable `detail` -- "capacity exhaustion currently carries no machine-readable code" and is indistinguishable from other cross-field 400s (all candidates 400 => probably your request). 422 = body invalid (never retry); 402 = insufficient balance (stop); 403 = pool not accessible (skip candidate); 409 = usage tier limit on concurrent GPUs/vCPUs reached; 429 rate limit; 5xx retry. Quoted from spec description of POST /v2/pods.
- "Any of these GPU types": **No.** "This endpoint places one specific GPU type. It does not search for capacity, and it does not fall back"; v1's multi-type `gpuTypeIds` was removed (migrate-from-v1). The controller must loop candidates itself (the spec ships a sample doing exactly this). `dataCenterIds` is a list (preferred DCs) though.
- `queue` option: deploy-when-available, SECURE GPU pods only, plan-gated (403 if plan lacks it), scheduler retries ~5 min. Not suited to a 30 s controller.
- Async: 201 returns pod in PROVISIONING -> STARTING -> RUNNING.

## 4. Listing pods, states, billed $/h
- `GET /v2/pods` (pods:read): paginated newest-first, `limit` 1..1000 (default 1000), `cursor`. `runtime` metrics are null in list; fetch by id. VERIFIED (spec).
- States (`status`): PROVISIONING, STARTING, RUNNING, EXITED, ERROR, TERMINATED. Map: PAUSED->EXITED, DEAD->ERROR (migrate-from-v1). "RUNNING doesn't guarantee the container has started" (same page) while spec says RUNNING = container healthy -- treat as ambiguous.
- Pod fields: `id,name,status,actions[],cloud,dataCenterId,cudaVersion,cost,gpu{id,count,vcpuCount,memory},mounts,stopAt,restarts{policy,max,terminateOnExit,count,lastExitCode},startedAt,createdAt,locked,tags,ssh,runtime`.
- Billed $/h: `cost` = "pod's hourly compute rate in USD", returned in every status including EXITED (so not what you pay now). Compute-only? The text says compute rate; storage is separate. `GET /v2/billing/pods` gives actual billed history. Mark the exact relation of `cost` to list price (community discounts, spot) UNVERIFIED -- needs a live pod.

## 5. Terminate vs stop
- Stop (`POST /v2/pods/{id}/action {"action":"stop"}`, 200 -> EXITED): releases GPU/CPU, **keeps volume disk** (`mounts.persistent`, billed $0.20/GB-mo while stopped), wipes container disk (container disk not billed when stopped). Network volume billed $0.09/GB-mo regardless. https://docs.runpod.io/pods/pricing , https://docs.runpod.io/pods/pod-lifecycle.md
- Terminate (`DELETE /v2/pods/{id}` -> 204, or action `terminate`): irreversible; persistent host-local volume destroyed; network volume only detached. https://docs.runpod.io/api-reference-v2/pods/terminate-a-pod.md
- If we create with no `mounts`, "Pods without `mounts` have no persistent storage" (migrate-from-v1), so a STOPPED pod bills ~nothing -- but leaves an EXITED record in the account, and can be restarted onto the same host. Use terminate for the controller; stop is acceptable as dead-man fallback.
- How quickly billing ends: NOT stated anywhere I found (terminate page: "not covered"; manage-pods: "not stated"). `stopAt` fires "usually within about 90 seconds" of the time. Billing is per second but "Billing runs every 5 minutes" (https://docs.runpod.io/accounts-billing/billing.md) -- this is the settlement cadence, not clearly the metering granularity. INFERRED: compute meter stops at release; verify live.
- Zero balance: all running pods stopped; those without network volume are TERMINATED (data lost). Billing page.

## 6. Billing granularity
- VERIFIED: "All compute and storage charges are billed per second"; network volumes hourly, global volumes daily; no ingress/egress fees. https://docs.runpod.io/accounts-billing/billing.md , https://docs.runpod.io/pods/pricing
- Image pull / boot: NOT stated. "You are not charged if the host machine is unavailable" (pricing page). INFERRED: billing is from RUNNING-ish start, but whether PROVISIONING/STARTING (image pull) is billed is undocumented -- measure with `GET /v2/billing/pods` on a first live pod.

## 7. Self-termination without the account key
- VERIFIED env vars (12): RUNPOD_POD_ID, RUNPOD_DC_ID, RUNPOD_POD_HOSTNAME, RUNPOD_GPU_COUNT, RUNPOD_CPU_COUNT, RUNPOD_PUBLIC_IP, RUNPOD_TCP_PORT_22, RUNPOD_VOLUME_ID, **RUNPOD_API_KEY ("Pod-scoped API key")**, PUBLIC_KEY, CUDA_VERSION, PYTORCH_VERSION. https://docs.runpod.io/pods/references/environment-variables
- The only official statement on scope is the two words "Pod-scoped". "The page doesn't say which operations or resources this key can access." The Vast migration page says it maps to Vast's CONTAINER_API_KEY, "is also scoped to the Pod", and advises: "test that it can stop its own Pod" (https://docs.runpod.io/migrate/vast-ai.md, which says self-stop works via `POST /v2/pods/$RUNPOD_POD_ID/action` with it). **Terminate (DELETE) with it is NOT documented**; account-wide key vs pod-only is NOT proven from docs. Forum hearsay only (unverified): a limited-scope key is auto-injected. => Must be tested on a throwaway pod: (a) is it present in a pod created via REST with plain image + cmd (it is documented as set "on every Pod", but with `startSsh` etc. unknown), (b) can it DELETE its own pod, (c) can it list/stop OTHER pods (if yes it is effectively an account key and untrusted hosts are a problem).
- Key-free dead-man mechanisms, all VERIFIED (pod-lifecycle page + spec):
  1. `stopAt` (RFC3339) at create: provider stops the pod ("stop, not termination"; releases GPU, ends compute billing; container disk wiped; "usually within about 90 seconds"). `PATCH /v2/pods/{id}` extends it: "works as a lease: renew it periodically, and if your controller dies, the Pod stops on its own." Also `POST action start` accepts `stopAt`. Any stop clears it. A **locked** pod will not be stopped by it. This is exactly the controller-side lease -- needs no key on the box. It STOPS, never terminates (the stopped husk stays in the account; the controller/reconcile should terminate EXITED pods).
  2. `restarts: {policy: NEVER, terminateOnExit: true}` at create: when PID 1 exits the pod is TERMINATED (not stopped). Caveat: on most *templates* PID 1 is a start script that stays alive; with our own `cmd`/`args` as container command on a stock CUDA image, the job process is PID 1, so exit = pod end (INFERRED for stock image; docs say "set your job as the container command using args"). Default policy is ALWAYS = restart loop after any exit (pod stays billed) -- must override.
  3. Worker-side `DELETE /v2/pods/$RUNPOD_POD_ID` with RUNPOD_API_KEY (see scope caveat).
- Not available: a "terminate-after" field. Only stopAt (stop).
- Wall cap on the box: our existing GNU `timeout` + exit => with (2) gives terminate.

## 8. Interruptible / spot
- VERIFIED: v2 has NO interruptible/bid field; v1's `interruptible`, `podRentInterruptable`, `podBidResume` were removed, no v2 equivalent. "Pod creation in runpodctl and REST API v2 has no bid or interruptible field." https://docs.runpod.io/api-reference-v2/migrate-from-v1.md , https://docs.runpod.io/migrate/vast-ai.md . My own grep of the full v2 spec for interruptible/spot/preempt: zero hits.
- So there is no preemption signal documented. Community vs Secure is the cheap tier (host reliability), not a spot tier. A host failure is billed 0 ("not charged if the host machine is unavailable") and presumably shows as ERROR/EXITED (INFERRED).

## 9. Prices (USD per GPU-hour)
Only SECURE prices obtainable without credentials. Community prices are not on any public page I could read; the catalog endpoint with `price.community` needs a key (I got 401 unauthenticated -- confirmed).
- https://www.runpod.io/pricing, page says "Updated December 15, 2026" (fetched 2026-12-20): Secure Cloud on-demand: RTX 4090 $0.89; RTX 5090 $1.39; RTX 3090 $0.50; L4 $0.69; RTX A5000 $0.27. (Also L40S 1.09, L40 0.82.) RTX 4080, 4080 SUPER, 4070 Ti/SUPER, 5080 are NOT listed on the page.
- Community: **unknown**. The RTX 4090 page (https://www.runpod.io/gpu-models/rtx-4090) has structured data "low price $0.34/hr" (unlabelled, might be community; INFERRED, unverifiable). Real numbers need one authenticated `GET /v2/catalog/gpus?...` (read-only, free) -> `price.community`.
- GPU ids (docs, https://docs.runpod.io/references/gpu-types.md): "NVIDIA GeForce RTX 4090", "... RTX 5090", "... RTX 4080", "... RTX 4080 SUPER", "... RTX 3090", "... RTX 4070 Ti", "... RTX 5080", "NVIDIA L4", "NVIDIA RTX A5000". (4070 SUPER / 4070 Ti SUPER not in that table.)
- Storage: container disk $0.10/GB-mo running; volume disk $0.10 running / $0.20 stopped; network volume $0.09. https://docs.runpod.io/pods/pricing

## 10. Account gotchas
- Deposit: start with as little as $10; prepaid cards must deposit >= $100 per transaction; card (Stripe), crypto, invoicing >$5,000. https://docs.runpod.io/accounts-billing/billing.md
- Hourly spend limit: $80/h on new ($0) tier, $100 ($250/mo tier), $200 ($750/mo). A start is refused if running cost + new cost > limit. Not self-service adjustable except by tier or support. https://docs.runpod.io/accounts-billing/manage-accounts.md , usage-tiers.md , get-account-limits.md
- Concurrency (new $0 tier): **8 GPUs** concurrently, 8 "high-performance" (B300/B200/H200), 64 vCPUs; 16 GPUs at $250/mo, 48 at $750/mo. Create returns 409 when at the cap. https://docs.runpod.io/accounts-billing/usage-tiers.md . This caps a fleet at 8 GPUs (count counts GPUs, not pods) until paying a monthly tier.
- KYC: docs mention verification only for crypto payments; nothing for cards.
- Auto-pay attempts limited to once per hour; zero balance terminates pods without network volume.
- Savings plans deprecated.

## Integration blockers / complications (summary)
1. No per-host offers: no machine_id, no reliability score, stock only NONE/LOW/MEDIUM/HIGH; offers = (gpu type, cloud, [dc]) with flat list price.
2. No multi-type create and no machine-readable out-of-stock error (400 + prose). Capacity failure must be detected heuristically; cannot distinguish from request bug.
3. No spot; no preemption semantics.
4. Pod-scoped RUNPOD_API_KEY scope is undocumented; terminate-by-key unproven. Prefer lease (`stopAt` + PATCH) and `restarts.NEVER+terminateOnExit`, which need no key on the host.
5. Hard 8-GPU concurrency + $80/h on a fresh account.
6. `name` required and the only handle (no label on create, no name filter).
7. v1 REST is retired; most blog posts/SDK memory (GraphQL, gpuTypeIds, podFindAndDeployOnDemand) are stale.
