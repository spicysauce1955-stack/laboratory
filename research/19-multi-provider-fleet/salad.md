# SaladCloud (Salad Container Engine, "SCE") as a fleet provider -- research notes
Researched 2026-12-20 from public docs only (no account, no authenticated calls). Raw copies of the pages are in
/tmp/claude-1000/s/351547249423/scratchpad/providers/raw/. Every docs page has a `.md` twin (append `.md`); the index is
https://docs.salad.com/llms.txt and there is a public search endpoint https://docs.salad.com/.well-known/search?q=...
(Docs pages carry an "Agent Instructions" banner; it is generic docs boilerplate and was ignored.)
Legend: VERIFIED = read in official docs/OpenAPI/PyPI. INFERRED = my deduction.

## 1. Auth, base URL, rate limit, SDK
- Base URL `https://api.salad.com/api/public` (servers block of the OpenAPI spec, version 0.9.0-alpha.17). VERIFIED
  https://docs.salad.com/reference/saladcloud-api/organizations/list-gpu-classes.md
- Auth: header `Salad-Api-Key: <key>`. One key PER USER, grants access to every org/project/group that user can reach; can be
  refreshed in the portal (Account menu > API Access). No scoped/sub keys documented. VERIFIED https://docs.salad.com/reference/api-usage.md
- Paths use names, not ids: `/organizations/{organization_name}/projects/{project_name}/containers/{container_group_name}`.
  Names match `^[a-z][a-z0-9-]{0,61}[a-z0-9]$`. No endpoint enumerates orgs/projects; you must be told them.
  VERIFIED https://docs.salad.com/agents/container-engine/discover-scope-and-preflight.md
- Rate limit: 240 requests/minute per API key (higher on request); log queries also have daily org/account limits -> 429.
  VERIFIED https://docs.salad.com/reference/api-usage.md (via search endpoint snippet "Rate Limits")
  Per-org quota also caps reallocations/recreates/restarts per minute (`max_container_group_{reallocations,recreates,restarts}_per_minute`).
  VERIFIED https://docs.salad.com/reference/saladcloud-api/organizations/get-quotas.md
- Python SDK: PyPI `salad-cloud-sdk` 0.9.0a17 (alpha; Python >=3.9), repo github.com/saladtechnologies/salad-cloud-sdk-python.
  VERIFIED https://pypi.org/pypi/salad-cloud-sdk/json . Separate on-box `salad-cloud-imds-sdk` 0.9.0a6 on PyPI.
  INFERRED: plain httpx against the OpenAPI is lower risk than an alpha SDK.
- OpenAPI specs: https://github.com/SaladTechnologies/salad-cloud-docs/tree/main/api-specs (linked from api-usage page).

## 2. Supply and price
- `GET /organizations/{org}/gpu-classes` (op `list_gpu_classes`). Response `{items:[GpuClass]}`; GpuClass fields: `id` (uuid),
  `name`, `prices:[{priority, price(string)}]`, `gpu_class_type` (community|secure), `gpu_count`, `is_high_demand`,
  `min/max_vcpu`, `min/max_ram` (MB), `min/max_storage` (bytes). NO VRAM field (preflight doc says so explicitly).
  VERIFIED https://docs.salad.com/reference/saladcloud-api/organizations/list-gpu-classes.md ;
  VRAM caveat https://docs.salad.com/agents/container-engine/discover-scope-and-preflight.md
  Priority enum values: `high`, `medium`, `low`, `batch` ("Lowest" in UI). VERIFIED (same).
- Availability: `POST /organizations/{org}/availability/sce-gpu-availability`, body `{gpu_classes:[uuid] (required, >=1),
  cpu?, memory? (MB), storage_amount? (bytes), country_codes?}`. Response: `available_gpu_high`, `available_gpu_medium`,
  `available_gpu_low`, `available_gpu_batch`, `on_call_gpu` (all optional ints; absent = unknown not zero).
  VERIFIED https://docs.salad.com/reference/saladcloud-api/organizations/get-gpu-availability.md ;
  https://docs.salad.com/container-engine/explanation/infrastructure-platform/availability.md
  Semantics: count of currently ONLINE nodes, "estimate, not a reservation"; includes nodes where your workload previously
  exited non-zero (they will not be reassigned to you); nodes may not be reassigned immediately; docs say don't poll continuously.
  It is per-request over a SET of classes (one number per tier for the whole set) -> to rank per class, call once per class.
  CPU twin: `get_cpu_availability` -> `available_cpu_batch`, `on_call_cpu`.
- This is only a coarse stock signal; there is no "offer" object, no per-host price, no host id before allocation. INFERRED.
- Public (unauthenticated) price page https://salad.com/pricing is static HTML; its "Live availability" widget loads client-side
  from an endpoint I could not identify. Not needed.

## 3. Container groups
- Create: `POST .../projects/{p}/containers`. Required: `name`, `container{image, resources{cpu, memory}}`, `replicas`,
  `restart_policy`, `autostart_policy`. VERIFIED https://docs.salad.com/reference/saladcloud-api/container-groups/create-container-group.md
  - `container.image` any registry string (public ok, `registry_authentication` for private). `container.command` = array of
    strings (<=100 items, each <=1000 chars) that overrides ENTRYPOINT+CMD. `container.environment_variables` map,
    each value <=1000 chars on create (!). `container.priority` high|medium|low|batch. `container.image_caching`, `logging`.
  - `container.resources`: `cpu` 1..1024 (docs prose says 1-16), `memory` MB 1024.., `gpu_classes` [uuid] (0..100 ids),
    `storage_amount` bytes (>=1 GB), `shm_size` MB (default 64).
  - top level: `country_codes` [..], `networking`, `startup_probe`, `readiness_probe`, `liveness_probe` (exec/grpc/http/tcp),
    `queue_connection`, `queue_autoscaler`, `scaling-actions`, `replicas` 0..500, `restart_policy` always|on_failure|never.
- Several GPU classes per group: YES. "If you select multiple GPU classes, the system will assign the first available GPU class to
  new container instances"; "Each instance can run on any of the classes you select". VERIFIED
  https://docs.salad.com/container-engine/explanation/container-groups/container-groups.md , availability.md above.
  WHICH class each replica got: NOT in the API. The instance object (below) has no gpu_class field; docs advise checking with
  `nvidia-smi` in the container. So the worker must report its GPU name to the controller itself. VERIFIED (schema read) / INFERRED (workaround).
  Because billing is per class and classes in one group differ in price, you cannot know the billed rate of a replica from the API. INFERRED.
  Safer for cost control: one group per GPU class (one group = one price). INFERRED.
- Env-var/command size: arbitrary bootstrap script must fit in 1000 chars per env var or 100x1000 in command; practical: command
  `["bash","-c","curl -fsSL <url> | bash"]` or put the script in a pre-signed object and have the command fetch it. INFERRED.
- 5090/5080 need CUDA >= 12.8 images (not backwards compatible with older GPUs). Mixed 5090 + 40xx groups need an image/torch that
  works on both. VERIFIED https://docs.salad.com/container-engine/explanation/core-concepts/faqs.md
- Runs under Windows hosts (WSL-style); "a small part of each GPU's VRAM is reserved for the Windows host". VERIFIED availability.md.
- Lifecycle ops (all VERIFIED in the llms.txt API list, https://docs.salad.com/llms.txt):
  - start `POST .../containers/{g}/start` (202); stop `POST .../stop` (202); delete `DELETE .../containers/{g}` (202, async);
    update `PATCH .../containers/{g}` with `application/merge-patch+json` (200), e.g. `{"replicas":3}`.
  - The patch schema does NOT include `restart_policy`, `autostart_policy`, `queue_connection`, or networking auth/protocol. VERIFIED
    https://docs.salad.com/agents/container-engine/deploy-or-update-container-group.md
  - Names are never reusable, even after delete (`name_conflict`). Use unique names. VERIFIED
    https://docs.salad.com/container-engine/how-to-guides/troubleshooting.md
  - Editing image/command/env/probes/CPU/RAM/disk creates a new version and RESTARTS EVERY REPLICA at once (no rolling).
    Replica-count and priority changes do not restart. VERIFIED https://docs.salad.com/container-engine/how-to-guides/managing-deployments.md
    -> never change env to "update a deadline"; create new groups instead.
  - Priority can be raised any time; LOWERED only >=1h after last start/scale-up/edit. 400 `container_group_update_exception`. VERIFIED
    https://docs.salad.com/container-engine/explanation/billing-pricing/priority-pricing.md
- Removing ONE specific replica: there is NO "delete instance" endpoint. Instance endpoints are: list, get, PATCH (only
  `deletion_cost` 0..100000), reallocate, recreate, restart (POST .../instances/{id}/reallocate|recreate|restart). VERIFIED
  https://docs.salad.com/reference/saladcloud-api/container-groups/update-container-group-instance.md , llms.txt list.
  Scale-in picks the instances with the LOWEST `deletion_cost` first ("applies when intentional scaling events occur, e.g. setting
  replica count"). So: PATCH instance deletion_cost to 100000 on every one you want to keep (or set the victim 0 and others high),
  then PATCH replicas = n-1. Ties/ordering among equal costs unspecified. VERIFIED mechanism
  https://docs.salad.com/container-engine/explanation/infrastructure-platform/instance-deletion-cost.md ; "removes exactly the
  victim" is INFERRED, must be live-tested (read-after-write via list instances; the docs' own advice is verify every write).
  Caveat: scale-down is itself a billing-ending action only for the removed one; a later scale-UP (e.g. controller or restart
  policy) would allocate a new instance. Lowering `replicas` never restarts others. VERIFIED managing-deployments.md.
- Quota: org-wide replica quota across all groups (running or not; autoscaler counts its max); each group max 500. Stopped/deleted
  groups don't count. Raise via portal quotas page or cloud@salad.com. VERIFIED https://docs.salad.com/container-engine/reference/quotas.md
  `GET /organizations/{org}/quotas` -> `container_groups_quotas.container_replicas_quota / container_replicas_used`.
  Default quota for a NEW org: not documented (the 500 in the schema is only an example value). UNVERIFIED.

## 4. Instances
- `GET .../containers/{g}/instances` (no pagination params) and `GET .../instances/{id}`. Instance fields: `id` (uuid),
  `machine_id` (uuid), `state` (allocating|downloading|creating|running|stopping), `ready`, `started`, `version`, `update_time`,
  `deletion_cost`, `pulling_progress` (while downloading), `cpu_percent`, `cpu_usage`, `cpu_usage_total`, `memory_usage_mb`,
  `memory_usage_percent` (updated every minute), ssh_ip/ssh_port/ssh_host_key_fingerprint. NO gpu class, NO price, NO start-of-billing
  timestamp (only `update_time` of the last state change). VERIFIED
  https://docs.salad.com/reference/saladcloud-api/container-groups/list-container-group-instances.md
  The group object has `current_state.status` (pending|running|stopped|succeeded|failed|deploying) and
  `current_state.instance_status_counts`. VERIFIED create-container-group.md schema.
- A replacement instance after interruption gets a NEW instance id and typically a different machine_id. INFERRED.
- System events/logs API exists (`get_container_group_logs`) with events like `Instance Interrupted (Node Offline)`,
  `Instance Exited:0`, `Instance Reallocated by Platform`. VERIFIED https://docs.salad.com/container-engine/explanation/container-groups/system-events.md

## 5. Billing
- Per-second, only while instance `state=running`. Allocating, downloading (and creating/cold start) are NOT billed. VERIFIED
  https://docs.salad.com/container-engine/explanation/billing-pricing/billing.md ,
  https://docs.salad.com/container-engine/explanation/core-concepts/faqs.md , https://salad.com/pricing ("stops the moment the
  instance stops, is reallocated, or is preempted"), deployment-lifecycle.md ("only charged once it reaches Running").
- GPU rates INCLUDE vCPU+RAM (no add-on). CPU-only: $0.005/vCPU-h + $0.001/GB-h, always Lowest priority. VERIFIED billing.md, pricing page.
  No stale storage charges. Very high network usage may need a bandwidth agreement.
- Priority change on a running group bills the new rate from that moment. VERIFIED billing.md.
- Reading actual spend: portal "Billing & Usage" page. I found NO public API endpoint for usage/spend in the llms.txt API list
  (only container groups, instances, queues, jobs, logs, quotas, availability, gpu/cpu classes, inference endpoints). So spend must
  be computed by the controller: sum over instances of (time in running x group price). The instance `update_time` is the only
  timestamp, so the controller must record running-since itself from polling (30 s tick granularity). INFERRED.
- Stop: "individual instances can still be running even after the group is stopped while the stop message propagates"; Stopping state
  "can take up to several minutes". Delete is async (202). So billing may continue for minutes after stop/delete. No documented bound
  or SLA; the spec says nothing about the billing end timestamp. VERIFIED (lifecycle doc) / bound UNVERIFIED.
- Account model: prepaid credits. Manual recharge $5..$10,000 (card, or USDC/USDT/RENDER on Solana); auto-recharge optional; credits
  expire in 12 months, non-refundable. "If your balance reaches $0.00, usage will be shut down as soon as possible", overage invoiced
  next month. Org must have a billing method before deploying. No free trial, no minimum commitment. VERIFIED
  https://docs.salad.com/general/explanation/billing.md , https://docs.salad.com/general/tutorials/account-setup.md , pricing FAQ.
  => The prepaid balance is a PROVIDER-SIDE hard cap on worst-case spend that needs no call from us (with manual recharge only,
  auto-recharge OFF). Shutdown is "as soon as possible", not instant. INFERRED usage as dead-man backstop.

## 6. Container exit behaviour
- Docs (older how-to, "Failures" section): "If container images exit with a 0 exit code, they may be restarted on the same node.
  If ... non-0, they will be blocked from the current node and reallocated to another node. Customization of this behavior is coming
  soon." VERIFIED https://docs.salad.com/container-engine/how-to-guides/managing-deployments.md (page updated 2026-10-19, text unchanged)
- High-priority doc: instances "will still be reallocated if your container exits, you request a reallocation, or the node
  disconnects". VERIFIED priority-pricing.md.
- The API DOES have `restart_policy` (always|on_failure|never, required on create, not patchable) and a group status `succeeded`,
  which hints at run-to-completion semantics, BUT no page I found documents what each value does on the platform, and the
  managing-deployments text contradicts a "never" mode. Troubleshooting runbook: "Exit 0 and group restarts unexpectedly ->
  application lifecycle; add an intended long-running process". UNVERIFIED whether `restart_policy=never` stops the replica
  (and ends billing) after exit; MUST be tested with a tiny live job before relying on it. If it does not, exit 0 = the container
  restarts (billing continues, new run of bootstrap) and exit != 0 = reallocate to another node (billing pauses during allocate/
  download, resumes on run). Either way "just exit" is NOT a termination mechanism. INFERRED from VERIFIED text.
- No separate "job" mode in SCE other than Job Queues (HTTP push model, below) and the open-source Kelpie.

## 7. Self-termination / dead-man switch
- IMDS: `http://169.254.169.254` port 80, only inside the instance, need header `Metadata: true`, no proxies, no X-Forwarded-*
  (403). VERIFIED https://docs.salad.com/container-engine/explanation/infrastructure-platform/imds.md
  Endpoints (all VERIFIED from https://docs.salad.com/reference/imds/*.md):
    GET  /v1/status            -> {"started":bool,"ready":bool}
    GET  /v1/token             -> {"jwt": "..."}  ES256 JWT, 5-min life (exp-iat=300 in the sample); claims: sub, jti,
                                  salad_machine_id, salad_workload_id, salad_workload_name, salad_organization_id,
                                  salad_organization_name, aud (=org id), iss, iat, nbf, exp. Verify against
                                  https://matrix-rest-api.salad.com/.well-known/workload-jwks.json . Meant for authenticating to
                                  YOUR OWN services (and to Salad's S4 storage). It is NOT accepted by api.salad.com as far as docs say.
    GET/PUT /v1/deletion-cost  -> {"deletion_cost": int}
    POST /v1/reallocate        body {"reason": "..."} -> moves the instance to another node (node excluded for a while)
    POST /v1/recreate, POST /v1/restart   (same node)
- There is NO IMDS (or any instance-scoped) call to stop/delete the instance, its replica count, or its group. The only credential
  that can stop billing is the account-wide `Salad-Api-Key`. Reallocate does NOT end billing: it re-queues the instance
  (billing pauses while allocating/downloading, resumes on the new node). Setting `deletion_cost` to 0 only matters on a later scale-in.
  VERIFIED (complete IMDS endpoint list) ; conclusion INFERRED.
- Provider-side timer: none found (no max-lifetime / TTL / auto-stop field on create or patch; the group has `finish_time` in
  `current_state` described "finished or is expected to finish" but there is no input to set it). Autoscaling by queue depth and
  `scaling-actions` (cron-style scheduled replica counts, up to 100) are the only automatic replica changes. VERIFIED from schema
  https://docs.salad.com/reference/saladcloud-api/container-groups/create-container-group.md
  Scheduled scaling: `scaling-actions:[{schedule: cron, replicas: n}]` + `scheduled-scaling-enabled`. A cron "scale to 0 at HH:MM" is a
  provider-side timer of sorts; schedule semantics (timezone, one-shot vs recurring, patchable) not documented in what I read. UNVERIFIED.
- Dead-man options (INFERRED, ranked):
  (a) Prepaid-balance cap: fund the org with only what the budget allows, auto-recharge off. Provider shuts down at $0 (as soon as
      possible). Crude, org-wide, shared with every other use of that org; but needs no key and no controller.
  (b) Relay: a tiny service YOU run (not on the laptop; e.g. a Cloudflare Worker/small VM) holding the Salad key. The worker
      presents its IMDS JWT; relay verifies via the JWKS, checks workload/machine id belongs to our group, and executes "lower
      replicas by 1 with that instance deleted" (via deletion_cost) or "stop group". Worker calls it on lost contact. Key never on a
      host. But the relay then is the dead-man executor and must be always-on; and if the controller (laptop) is dead the relay needs
      its own deadline logic: e.g. relay keeps `last_controller_heartbeat` and stops the group itself when stale. This is the
      cleanest real equivalent of Vast's per-instance key.
  (c) Group-level scheduled scale-to-zero via `scaling-actions` as a wall-clock ceiling (if semantics permit) -- test.
  (d) Worker "retire itself" without ending billing: not possible; exiting loops/restarts (see 6). A worker that merely idles
      still bills. A hung worker that exits non-zero gets blocked on that node and reallocated -> still billing elsewhere.
  (e) Controller-side only: reconcile pass that stops/deletes groups with our label prefix (cf. `lab reconcile`). Needed anyway.
- Never put Salad-Api-Key on a host; the IMDS JWT is the only per-instance identity available.

## 8. Interruptions
- Nodes are consumer PCs; "can disconnect at any time"; "some nodes remain connected for days"; "the majority of nodes are capable of
  running continuously for over 10 hours" (docs link a 48-hour benchmark in github.com/SaladTechnologies/mds/tree/main/demo-app3 --
  not read). Single-replica long-job test: interruptions "<4% of the time over a few-day period". Medium/Low: "minimum run before
  reallocation is roughly 30 minutes" (pricing page). VERIFIED statements; no hard interruption-rate number.
  https://docs.salad.com/container-engine/explanation/job-processing/long-running-tasks.md ; priority-pricing.md ; salad.com/pricing
- Signalling: NO warning to the container is documented (no SIGTERM/notice window found; the troubleshooting page only says 137 means
  SIGKILL from something other than Salad). Platform records System Events `Instance Interrupted (Node Offline | Priority |
  Liveness/Startup Probe Failure | Requested Disk Space Exceeded)`, `Instance Reallocated by Platform|by User`. UNVERIFIED that no
  SIGTERM is sent; treat as none. VERIFIED event names (system-events.md).
- Automatic reallocation: YES ("we automatically reallocate these instances to a new node as quickly as possible"; high priority
  too). Instance goes back to allocating -> not billed until running again (FAQ: group "running" with 0 running instances is not charged).
  VERIFIED priority-pricing.md, deployment-lifecycle.md, faqs.md.
  => A fleet controller cannot pre-empt this: replicas keep coming back until the group is stopped/scaled down. A replica a
  controller "destroys" must be removed by lowering `replicas`, otherwise it is replaced. INFERRED.
- Local state is ephemeral; a replacement instance starts the entrypoint from scratch (so it re-runs bootstrap and re-claims tasks).

## 9. Job Queues / batch products
- Salad Job Queues: HTTP push model. You create a queue (`/queues`), connect it to a group ONLY at group creation (immutable),
  a Go "Job Queue Worker" binary in the container forwards each job to a local HTTP server; 200=ok, 500=fail; max 3 retries (4
  attempts); interruption detected only when lease runs out (several minutes); response body <=10 MB; FIFO; not for very long tasks;
  stopping a group doesn't stop its worker immediately. VERIFIED https://docs.salad.com/container-engine/explanation/job-processing/job-queues.md
  Queue-depth autoscaler can scale the group (settings: https://docs.salad.com/container-engine/reference/autoscaling/settings.md);
  note the replica quota counts the autoscaler MAX.
- Fit: poor. Task hand-out via our S3 bucket is pull-based and already designed for interruption; Job Queues would add a
  second queue, impose HTTP-server workers and 4-attempt limit, and would NOT change termination: autoscaling to zero when the queue
  is empty is the only "idle -> stop billing" path and it is run by Salad with no key on the box (a genuine plus: an idle
  group with `queue_autoscaler.min_replicas=0` stops billing by itself). But autoscaler is queue-depth driven, not budget driven;
  hard $ budget would still need the controller. INFERRED.
- Salad Kelpie (open source, github.com/SaladTechnologies/kelpie): queue + checkpoint sync to S3/R2 + autoscaling, runs scripts in
  the container. VERIFIED https://docs.salad.com/container-engine/how-to-guides/job-processing/kelpie.md ; not evaluated deeply.
- Transcription API / AI Gateway / Gateway Service are separate managed products (transcription jobs under `inference_endpoints`);
  irrelevant to arbitrary GPU compute. VERIFIED https://docs.salad.com/container-engine/explanation/core-concepts/faqs.md ,
  https://docs.salad.com/llms.txt

## 10. Prices (https://salad.com/pricing, fetched 2026-12-20; USD per GPU-hour, vCPU+RAM included)
| GPU | VRAM | High | Medium | Low | Lowest(batch) |
| RTX 5090 | 32 | 0.600 | 0.483 | 0.367 | 0.250 |
| RTX 4090 | 24 | 0.440 | 0.347 | 0.253 | 0.160 |
| RTX 5080 | 16 | 0.320 | 0.263 | 0.207 | 0.150 |
| RTX 5070 Ti | 16 | 0.270 | 0.213 | 0.157 | 0.100 |
| RTX 4080 | 16 | 0.270 | 0.217 | 0.163 | 0.110 |
| RTX 4070 Ti Super | 16 | 0.240 | 0.190 | 0.140 | 0.090 |
| RTX 5090 Laptop | 24 | 0.235 | 0.190 | 0.145 | 0.100 |
| RTX 3090 Ti | 24 | 0.220 | 0.180 | 0.140 | 0.100 |
| RTX 3090 | 24 | 0.200 | 0.163 | 0.127 | 0.090 |
| RTX 5070 | 12 | 0.200 | 0.160 | 0.120 | 0.080 |
| RTX 4070 Ti | 12 | 0.200 | 0.160 | 0.120 | 0.080 |
| RTX 3080 Ti | 12 | 0.195 | 0.157 | 0.118 | 0.080 |
| RTX 4070 | 12 | 0.165 | 0.133 | 0.102 | 0.070 |
| RTX 5060 Ti | 16 | 0.155 | 0.127 | 0.098 | 0.070 |
| RTX 3080 | 10 | 0.155 | 0.123 | 0.092 | 0.060 |
| RTX 4060 Ti | 16 | 0.140 | 0.120 | 0.100 | 0.080 |
| RTX 5060 | 8 | 0.115 | 0.098 | 0.082 | 0.065 |
VERIFIED (page text). Other classes from $0.015/h at Lowest, only in portal/API. Page says "Medium and Low ... minimum run before
reallocation roughly 30 minutes". vCPU/RAM add-on for GPU groups: none. CPU-only: $0.005/vCPU-h + $0.001/GB-h (Lowest only).
Docs example "RTX 5060 8GB Low = $0.082" matches the table (billing.md updated 2026-11-02), so the table is current as of Dec 2026.
Prices in the API are strings in `prices[].price` per priority; use the API as the authority, this page only as a cross-check.
For comparison: the table has no "4090 on-demand" vs Vast parity; Lowest-priority 4090 at $0.16/h is a large saving but the tier is the most interruptible.

## 11. Account gotchas
- Sign up in the portal (https://portal.salad.com), create Organization + Project, add a billing method before deploying anything.
  Manual top-up $5..$10,000; no minimum commitment, no free trial. VERIFIED (billing.md, account-setup.md, pricing FAQ).
- KYC / identity verification / approval step: none documented in what I read. UNVERIFIED (could exist at card/crypto level).
- New-org replica quota and group limits: not documented beyond "500 per group" and an org-wide quota you can raise by request. UNVERIFIED default.
- API key is per user, not per org; org/project names must be supplied by config.
- Hosts are consumer PCs; Salad claims intrusion detection that "implodes" an environment if the host opens a shell and blacklists
  the machine; SOC 2 Type 1. Containers are isolated but hosts are untrusted for secrets as in our Vast model. VERIFIED faqs.md.
- Windows hosts, CUDA/driver compat, 5090 needs CUDA 12.8+, "stuck at 99% creating" (auto-reallocated), no inbound networking
  unless the Container Gateway is enabled (not needed for outbound-only workers). Outbound to R2/S3 works (pre-signed URLs). INFERRED for R2.
- Images are pulled by Salad into its own registry first ("pending" state while pulling/compressing/storing; can be long for large
  images). A stock nvidia/cuda runtime image is fine; first group creation with a new image has a pending phase. VERIFIED
  https://docs.salad.com/container-engine/explanation/container-groups/deployment-lifecycle.md
- `disk` : `storage_amount` min 1 GB; exceeding it causes `Interrupted (Requested Disk Space Exceeded)`.
- Group names unique forever in a project (`name_conflict` even after delete).

## Mapping to the Vast fleet controller (design implications)
1. Unit of rental becomes (group, replicas). Safest mapping: 1 group per (GPU class, priority), replicas = machines wanted; the
   controller adds/removes machines by patching `replicas` (cheap, no restart of the others).
2. "Destroy this one machine" = set its `deletion_cost` high on all keepers/0 on victim, then replicas-1; verify via instance list.
3. Per-instance dead-man switch cannot be reproduced with a key on the box. Needs relay (7b) and/or prepaid cap (7a).
4. Spend must be self-metered (no usage API found); budget guard should count running-state time x tier price, and treat
   stop/delete latency (minutes) as extra tail.
5. Worker must self-report GPU name + IMDS machine id (+ JWT) because the API does not return GPU class per instance.
6. Workers must treat exit as non-terminal and be crash/restart-safe (restart re-runs bootstrap); idempotent task claiming from S3 already is.
7. Blockers/complications: no instance-scoped stop; no per-instance delete; no spend API; unknown restart_policy semantics;
   alpha SDK; 240 req/min shared per key; 1000-char env/command-arg limit; 5090 CUDA 12.8 image split.
