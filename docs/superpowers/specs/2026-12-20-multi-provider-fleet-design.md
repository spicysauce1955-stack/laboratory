# Multi-provider fleet (Vast + RunPod + SaladCloud) with a remote fleet watcher — design

- **Date:** 2026-12-20
- **Branch:** `feat/multi-provider-fleet`, forked from `feat/vast-fleet` at `eaea1e0`. `feat/vast-fleet`
  is not merged yet; this work builds on it either way.
- **Research it argues from:** `research/19-multi-provider-fleet/{runpod,salad,tensordock}.md`.
  These are provider notes with a URL for every claim, each marked VERIFIED or INFERRED. Read
  2026-12-20 with no authenticated calls.
- **Existing feature it extends:** `lab sweep --embarrassingly-parallel` (`src/lab/fleet/`, guide
  `docs/guides/vast-fleet.md`, report `research/18-vast-fleet/report.md`).

## 1. Intent and why

The user wants big, embarrassingly parallel jobs to finish **faster and cheaper** by renting from
more than one GPU marketplace. The motivating job is 2^54 2048-bit modmults (18.0M Gmodmult). On
Vast alone it would cost about $1,700–2,400 and take 16–19 days on 20 cards. Vast is the only
provider today.

What the other providers offer, using the card speeds measured on Vast (2048-bit modmult,
Gmodmult/s: 4090 0.99, 4080 0.70, 5090 1.20, 3090 0.43):

| Provider | Price for a 4090 | µ$ per Gmodmult | Notes |
|---|---|---|---|
| Vast, our optimised run (billed) | $0.36–0.49/h | 132 average | today |
| SaladCloud, `batch` (lowest) priority | $0.16/h | ~45 (4080: ~44, 5090: ~58) | consumer PCs, interruptible |
| RunPod Secure | $0.89/h | ~250 | Community prices need an authenticated read |

If Salad's cards run at Vast speeds (unverified), 2^54 would come to roughly $800–1,000. RunPod is
pricier, and a new account is capped at 8 GPUs. But it adds supply, and it has a provider-side
stop lease that makes it the safest of the three.

**Decisions the user made (2026-12-20):**
1. **Approach A:** one fleet run can rent on several providers at once, and the optimiser ranks
   every provider's offers together.
2. **RunPod is in**, even though it costs more.
3. **A remote watcher runs on its own small server** (a new DigitalOcean droplet, about $4–6/month).
   The existing scheduler host was not chosen.
4. **TensorDock is dropped.** Its API was shut down: every endpoint returns HTTP 410 "TensorDock is
   now Lightning AI", checked 2026-12-20. No replacement was asked for.

## 2. Goals

- **G1. Mixed fleets.** One `lab sweep --embarrassingly-parallel` run rents on any subset of
  {Vast, RunPod, Salad}. Every offer is ranked by expected cost per verified unit of work, under
  one hard `--budget`. Fixed mode and optimise mode both work.
- **G2. Opt-in selection.** `--providers vast,runpod,salad` on the CLI, with a matching
  `providers` parameter on MCP `sweep`. The default is `vast`, so existing commands behave exactly
  as today. Naming a provider whose credentials are missing refuses the run before anything is
  rented.
- **G3. Nothing bills unwatched.** Every machine on every provider stops billing in these cases:
  - when its run ends, through the loop's teardown, as today;
  - when its controller dies, through the machine's own mechanism where the provider has one, and
    through the watcher in every case;
  - always within the hard budget.
- **G4. Fleet watcher.** An always-on service on its own droplet. Once a minute it finds fleet
  machines on every provider whose run's controller has gone silent, and destroys them.
- **G5. Surrounding commands cover the new providers.** That means `lab status`, `lab doctor`,
  `lab reconcile`, `lab cancel`, the guide, the event ledger and the redaction rules.
- **G6. Per-provider measurements.** Rates and priors are kept per (provider, card), because the
  same card may run at a different speed on a Windows consumer PC (Salad) than on a Vast host.
- **G7. Verified live.** Live checks on each provider and the watcher, then a mixed-provider
  modmult evaluation with a written report of rates, costs and how the optimiser did.

## 3. Non-goals

- TensorDock, and Lightning AI as a substitute.
- `lab submit` (the SkyPilot path) on RunPod or Salad.
- Moving the fleet controller off the laptop. The laptop must still stay on for the whole run. The
  user was told and said nothing either way; it stays a possible later project.
- Watching non-fleet resources. SkyPilot jobs and the deferred queue keep `reconcile` and the
  scheduler.
- Fixing the stuck scheduler redeploy.
- Salad Job Queues and Kelpie. Task hand-out stays on our own R2 store.
- Account-level actions: RunPod usage-tier upgrades and Salad quota requests are the user's to do.

## 4. Anti-goals: failures even if everything "works"

- **A machine billing that nothing can stop.** This is the one that matters most. Salad machines
  cannot stop their own billing, so the design must never rent one without a live watcher.
- **An account-wide API key on a rented machine.** Vast, RunPod and Salad hosts are all untrusted.
  Machines get pre-signed URLs only, as today.
- **A change to Vast-only runs.** With `--providers vast`, decisions must be byte-identical to
  `feat/vast-fleet` (a pinned test, like the priors pin).
- **Spending past `--budget` summed across providers.**
- **The watcher destroying a live run's machines.** A false alarm here kills real work.
- **Secrets in the repo, manifests, logs, decisions or the watcher's records (FR-J1).**

## 5. Constraints (project rules this work inherits)

- Tests never touch real infrastructure. `tests/conftest.py` refuses real RunPod and Salad
  clients, as it does Vast, R2 and DO. Live tests are `live_cloud` and skip unless
  `LAB_TEST_LIVE=1`.
- `ruff check` (line length 100) and `mypy --strict` on `src/lab` must pass. **Never run
  `ruff format`.**
- CLI and MCP stay thin shells over `lab.core.Lab`; `tests/test_cli_mcp_parity.py` must pass.
- Packaging: new code imports without the `fleet` extra; network clients are imported inside
  functions. Anything needed at runtime goes in the `fleet` extra, and `pytest -m packaging` must
  pass.
- Vast calls stay ≥ 2 s apart. Never act on rentals this lab did not create (labels prove it).
  Never touch rentals labelled `lab-break-hashes-*`.
- Every log line and error text goes through the existing redaction (`_log`/`_err`). This is
  extended to the RunPod Bearer header and Salad's `Salad-Api-Key` header.
- **Spending real money needs the user's go-ahead.** This covers live checks, the droplet and the
  evaluation. No push, merge or release without asking.

## 6. Approaches considered

**How runs use providers (the user chose A):**
- **A. One optimiser across providers (chosen).** A provider interface with one adapter per
  provider. One run mixes machines, and offers compete on cost per unit of work. This is a bigger
  change: IDs become strings and the optimiser learns per-type offers. But it is the only version
  that makes one big job cheaper *and* faster.
- **B. One provider per run (rejected).** Less change, but the user would split big jobs by hand,
  and providers never compete.
- **Rejected before either:**
  - An aggregator such as Shadeform: it doesn't carry Salad or consumer cards.
  - The SkyPilot route: the fleet skips SkyPilot on purpose, and SkyPilot has no Salad.

**Where the watcher runs (the user chose 1):**
1. **A new small droplet of its own (chosen).** It is independent of the scheduler, which has been
   stuck on a pre-0.12 version since 2026-11.
2. **The existing scheduler host (rejected).** It is blocked until its redeploy is fixed, and that
   needs a project repo the user hasn't named.
3. **A Cloudflare Worker on a cron (my call: rejected).** It is nearly free and has no server, but
   it would add a second language and a second deploy surface for safety-critical code. It also
   couldn't reuse the Python provider adapters.

## 7. The design

### 7.1 Provider interface

A new package, `lab.fleet.providers`, holds one module per provider (`vast`, `runpod`, `salad`)
and a `base` module with the protocol. Everything in `loop.py`, `decide.py`, `predict.py`,
`priors.py` and `core.py` that names Vast today goes through it.

The `Provider` protocol (its shape is decided here; exact names are the builder's):
- `name: str` — `"vast"`, `"runpod"`, `"salad"`.
- `search(spec) -> list[Offer]` — that provider's live offers for the spec.
- `rent(offer, *, label, boot) -> RentResult` — three outcomes, as today: created (with an
  instance id), refused (nothing created, definitive), or unknown (may exist; adopted later by
  label).
- `destroy(instance_id) -> "confirmed" | "failed" | "unknown"`.
- `instances_for_run(run_id, project) -> list[Instance]`. This is anchored on the run's label and
  **raises** if the listing is not whole (the R24 rule, for every provider).
- `instances_with_fleet_labels() -> list[Instance]`, for the watcher and `reconcile`.
- `renew(instance_id, until)` — RunPod's lease; a no-op elsewhere.
- `traits` — per-provider constants that today are Vast's alone:
  - the billing tail after destroy;
  - the dead-launch prior;
  - the boot allowance;
  - the minimum call spacing and call timeouts;
  - the account cap on concurrent GPUs, read from the provider where it can be;
  - `self_stop`, one of `"own_delete"` (Vast and RunPod: the box deletes its own rental) or
    `"none"` (Salad).

**Vast adapter.** Today's `VastFleet` moves behind the interface with **no behaviour change**,
pinned by the byte-identical test in §4.

**A provider-neutral `Offer`:**
- `provider`
- `offer_id: str`
- `host_id: str | None` — None when the provider sells by type
- `gpu_name` — canonical
- `num_gpus`
- `dph` — expected billed $/h
- `capacity: int | None` — how many machines this offer can still give this tick: 1 for a Vast
  host offer; an estimate from stock for per-type offers
- `tier` — e.g. `community`/`secure` on RunPod, a Salad priority
- Vast's current optional fields stay, as optional fields.

**IDs become strings everywhere** (`offer_id`, `instance_id`, `host_id`). `MachineRecord` gains
`provider`, and `host_id: str | None` replaces `vast_machine_id`. State files written by
`feat/vast-fleet` must still load: int ids are coerced, and a missing `provider` means `vast`.

**Canonical GPU names are Vast's spelling** ("RTX 4090"), so `~/.lab/fleet/rates.jsonl` priors
written so far stay usable. Each adapter maps its own names: RunPod ids like
"NVIDIA GeForce RTX 4090", and Salad class names. A card no adapter can map is offered under its
provider's own name, never guessed into another card.

### 7.2 Optimiser changes (`decide.py`, `predict.py`, `priors.py`)

- **Ranking stays one ranking.** Every provider's offers are ranked together by expected cost per
  verified unit of work. That is billed $/h over the measured (or prior) rate, plus the
  provider's dead-launch risk and billing tail, as Vast's are folded in today.
- **Rates are per (provider, card).**
  - A measured rate for the same card on another provider is a *prior* for an unmeasured
    (provider, card), never a measurement. Priors choose only exploration order, as today.
  - Exploration and the opening spread treat each (provider, card) as its own model.
- **Per-type offers can be rented more than once per tick,** up to `capacity`. The
  "never rent the same host twice in a run" rule applies only where `host_id` is known (Vast).
- **Refusals are per provider:**
  - **Vast: exactly as today.** A 4xx other than 429 refuses that offer for the run. Nothing below
    applies to Vast.
  - **RunPod 400 on create.** Out of stock looks the same as a malformed request, so a 400 puts
    that (type, cloud) on a cool-down instead of refusing it for the run. The cool-down starts at
    2 ticks and doubles on each repeat, capped at 30 min (my call).
  - **L1 captured RunPod's out-of-stock wording** on 2026-12-20, and it is pinned in the adapter:
    HTTP 400 with `detail` "There are no longer any instances available with the requested
    specifications. Please refresh and try again." An unknown GPU id is a 422 ("Unknown GPU
    type: …"). Any other 400, or any 422, is a request bug: RunPod is stopped for this run, with
    a loud reason in the decisions log. There is no "every candidate 400'd" rule: a single-card
    run has only two RunPod candidates, and thin stock would trip it.
  - **RunPod 402 (no balance) or 409 (concurrency cap):** stop renting on RunPod for this run and
    say why in the decisions log.
- **Money keeps one source of truth, `FleetState`, across providers.**
  - Spend is billed $/h × time, plus each provider's own billing tail.
  - Vast and RunPod use the billed rate once a listing shows it (RunPod's pod `cost`), and list
    price × 1.10 before that (R39).
  - Salad has no spend API. Spend is the price-list rate for (class, priority) × time from
    *create* (conservative; Salad bills only while running).
  - The budget is one cap over the sum.
  - Salad's per-machine reserve covers the case where the controller dies. That reserve is the
    watcher's reaction time (15 min + one 60 s cycle) plus Salad's stop-to-billing-end latency
    (§7.4), so a dead controller cannot push spend past the budget (my call).
- **Account caps feed `capacity`:**
  - RunPod's concurrent-GPU cap, 8 on a new account;
  - Salad's replica quota (`GET /organizations/{org}/quotas`);
  - `--max-machines` (default 20), which stays one total across providers.

### 7.3 RunPod adapter

- **API:** REST v2 at `https://api.runpod.io/v2`. The Bearer key comes from `RUNPOD_API_KEY`, or from
  the file named by `RUNPOD_API_KEY_FILE` (env or `.env`). The user keeps theirs in a file, the way
  the Vast key lives in `~/.config/vastai/vast_api_key`; the file is expected to be mode 600, and
  `lab doctor` warns if it is readable by others (my call). The same `_FILE` form is accepted for
  `SALAD_API_KEY`. No
  SDK: plain HTTP with `requests`, declared in the `fleet` extra (it is already installed through
  vastai-sdk).
- **Search:**
  - `GET /v2/catalog/gpus?include=AVAILABILITY&product=POD`, once for `cloud=SECURE` and once for
    `COMMUNITY`, filtered by the spec's minimum CUDA version.
  - One offer per (GPU type, cloud) with stock above NONE. **A price of 0 means that type is not
    sold in that cloud** (seen live), so it is never ranked. `capacity` comes from the
    NONE/LOW/MEDIUM/HIGH bucket; the mapping is the builder's call.
- **Rent:** `POST /v2/pods` with:
  - `name` = the run's machine label;
  - the spec's `image`, `gpu {id, count: 1}`, `cloud` and container `disk`;
  - `env` carrying no secrets;
  - `cmd ["bash","-c", <bootstrap>]`;
  - `restarts {policy: NEVER, terminateOnExit: true}`;
  - `stopAt` = now + the lease;
  - an `Idempotency-Key` header derived from the label. A retried create whose first attempt
    succeeded then returns the same pod instead of a second one.
  - No `mounts`, so a stopped pod keeps nothing that bills.
- **Lease:**
  - Each scheduled tick, the loop `PATCH`es `stopAt` forward for every live pod. The lease length
    is the builder's call, in [10, 20] min.
  - If the controller dies, RunPod stops each pod about 90 s after its `stopAt`, with no key on
    the box.
  - A stop leaves an EXITED pod in the account. The loop's teardown, the watcher and `reconcile`
    terminate those.
- **Self-stop on the box has three layers, all live-verified in L1 (2026-12-20):**
  1. **Delete itself.** The worker `DELETE`s its own pod with the `RUNPOD_API_KEY` RunPod injects,
     the same as Vast's per-instance delete. L1 proved that key is **scoped to its own pod**:
     - it can read and delete its own pod;
     - it gets 404 for any other pod, read or write;
     - it gets 403 on listing pods, creating pods, the catalog, the balance, and on clearing its
       own `stopAt`.
     So a host that reads it can only end our pod early. `traits.self_stop` is `"own_delete"`.
  2. **Exit.** The worker runs as PID 1 (the bootstrap `exec`s it). With
     `restarts {policy: NEVER, terminateOnExit: true}`, exiting removes the pod entirely: a later
     `GET` answers 404.
  3. **The lease.** It is the backstop if the worker hangs (above).
- **Destroy:** `DELETE /v2/pods/{id}`. Both 204 and 404 count as confirmed. A pod that has ended
  reads as 404; L1 never saw a `TERMINATED` status.
- **Spend is readable.** `GET /v2/billing/pods?podId=…` (scope `billing:read`) gives real billed
  amounts. The report uses it; the loop may use it to correct its own meter.
- **Key scopes the controller's key needs:** `pods:read`, `pods:write`, `catalog:read` and
  `billing:read`, with `account:read` optional (for `lab doctor`'s limits read). The key used in
  L1 lacked `catalog:read` and `account:read`, so the user must add `catalog:read` before a fleet
  can search RunPod. `lab doctor` names any missing scope.
- **Listing:** `GET /v2/pods`, paginated with the cursor, filtered client-side by the label
  pattern; whole-or-raise.
- **No host IDs.** There is no dead-host memo on RunPod. Datacenter and type failures are
  recorded as evidence only, as coarse keys are for Vast today.

### 7.4 Salad adapter

- **API:** `https://api.salad.com/api/public`, header `Salad-Api-Key`. Settings are
  `SALAD_API_KEY`, `SALAD_ORG` and `SALAD_PROJECT` from env or `.env`. Plain HTTP; the official
  SDK is alpha.
- **Search:**
  - `GET .../gpu-classes` for prices by priority.
  - `POST .../availability/sce-gpu-availability`, one class per call and cached for a few minutes,
    staying inside 240 requests a minute.
  - One offer per GPU class at the run's priority. Priority comes from a new
    `--salad-priority batch|low|medium|high` flag, default `batch` (the cheapest). `capacity`
    comes from the availability count.
- **One container group per machine (my call).**
  - `replicas: 1` and a single GPU class, so the price is known and destroying one machine means
    deleting one group.
  - This avoids Salad's lack of a delete-one-replica call, and its not reporting which class a
    replica got.
  - The group `name` is the machine label. Names are unique forever; labels already are.
- **Rent:** create the group with:
  - the spec's image;
  - command `["bash","-c","<fetch bootstrap from a pre-signed R2 URL and run it>"]`. Each
    command argument and env value is capped at 1000 characters, so the full bootstrap lives in
    R2.
  - `autostart`;
  - the `restart_policy` the live check L2 settles: `never` if it really ends billing on exit,
    otherwise `always` with a restart-safe worker.
- **Destroy:** stop, then delete the group. Billing can run on for "several minutes" after a stop,
  so Salad's billing tail starts at 900 s until L2 measures it.
- **Listing:** list the project's container groups, filtered by the label pattern; instance state
  comes from the group's instances. Whole-or-raise.
- **No self-stop exists on Salad** (IMDS has no stop call). On its dead-man or deadline, the worker
  stops working and exits non-zero. The controller's teardown and the **watcher** end the billing.
- **Hard rule: Salad offers are ranked only while the watcher is confirmed alive.**
  - Its heartbeat in R2 must be fresher than 5 min at decision time.
  - If it isn't, Salad offers are left out that tick, with the reason in the decisions log.
  - Already-rented Salad machines are unaffected: their controller is alive.
- **Documented last resort (not code):** keep the Salad balance prepaid at about the run's budget,
  with auto-recharge off. The guide says so.

### 7.5 Boot and the worker

- **The bootstrap becomes provider-neutral,** wrapped per provider:
  - Vast: the onstart, ≤16 KB, as today.
  - RunPod: `cmd`; the create body may be ≤100 KB.
  - Salad: a short command that fetches the bootstrap from a pre-signed URL.
- **The worker gets `--provider`.** Its "end my rental" step is per provider:
  - Vast: DELETE through Vast's per-instance API, unchanged.
  - RunPod: DELETE its own pod with the injected pod-scoped key, then exit (which also removes
    the pod, through `terminateOnExit`).
  - Salad: exit non-zero and rely on the watcher.
- **Workers must be restart-safe** (Salad may restart a container). They already claim tasks
  idempotently through R2. The bootstrap must also not double-run anything when it is re-run.
- **Workers report what they run on:** a new optional `gpu_name` on the worker's status, read with
  `nvidia-smi`. The loop compares it with what was rented. There is no such check today, so this is
  new (correction to an earlier draft). A mismatch is logged everywhere, but it **ends the machine
  only on Salad**, where the platform picks the card. On Vast and RunPod, a spelling difference
  must never end a healthy machine.

### 7.6 The fleet watcher

**What it does, once a minute:**
1. Writes its own heartbeat, `fleet/_watcher/heartbeat.json`. It holds the time, the lab version
   and **what the watcher covers**: the bucket, the providers it holds keys for, and the Salad org
   and project. The Salad gate (§7.4) checks that this covers *this* run's bucket and Salad
   project, not merely that some watcher is alive.
2. On each configured provider, lists every instance whose label parses as a fleet label: one
   listing per provider per minute, not one per run.
3. Groups them by run id and, for each run with live instances, reads that run's controller
   heartbeat. The builder may choose the source:
   - a small `fleet/<run_id>/loop_heartbeat.json` the loop writes every scheduled tick (my
     recommendation: one cheap read), or
   - the state the loop already mirrors.
4. **Acts only when all of these hold:**
   - the label parses as a fleet label (`<cluster name>-mNN`);
   - `fleet/<run_id>/spec.json` exists in this bucket;
   - the controller heartbeat is older than **15 min**. That is more than the workers' 600 s
     dead-man plus slack, so on Vast and RunPod the machines should already have ended themselves.
   - **The loop writes its heartbeat before its first rent** (my call). So a run with listed
     machines, no heartbeat object, and a `spec.json` older than 15 min also counts as silent.
     Otherwise a loop that died before its first heartbeat would leave Salad machines unwatched.
5. When it acts, **it only destroys machines. It never ends the run** (my call):
   - It destroys every listed instance of that run that may bill, on every provider.
   - It also terminates RunPod's stopped (EXITED) pods. They have no storage and bill nothing, so
     they never count as "live" and never trigger the watcher on their own.
   - It appends each outcome to `fleet/<run_id>/watcher_log.jsonl`.
   - It repeats every minute until no listing shows anything that bills.
6. A fleet-shaped label with no run in this bucket is **reported, never destroyed**. That is the
   `reconcile` ownership rule.
7. **Scope (my call):** the watcher covers fleet runs from *any* project whose run lives in its
   bucket. Its action is the one that run's own Vast and RunPod workers take after 10 min anyway.
   Non-fleet rentals never carry a fleet label with a `spec.json` behind it, so they can never be
   touched. That includes other projects' SkyPilot jobs such as `lab-break-hashes-*`. A test pins
   that SkyPilot-shaped names never match.

**What the loop does about it.** Each scheduled tick, the loop reads `watcher_log.jsonl`. It
records the machines the watcher destroyed as ended ("destroyed by the fleet watcher") and **carries
on with the run**, just as it does today after a nap during which Vast machines deleted
themselves. So a Vast-only or Vast+RunPod run behaves after a nap exactly as it does today (§4).
The only difference is that a machine whose self-stop failed is now also gone.

**Where it runs:**
- A DigitalOcean droplet: the smallest size that installs the lab, Ubuntu 24.04, tag
  `lab-fleet-watcher`.
- A systemd timer every 60 s runs a new `lab fleet watch --once`. The CLI is the builder's call.
  The watcher's logic lives in `lab.fleet.watch` as pure decisions plus a thin I/O shell, like the
  loop.

**Deploy (`deploy/fleet-watcher/deploy.sh`), patterned on `deploy/scheduler/deploy.sh`:**
- Secrets go through cloud-init user-data from the operator's machine and are never written into
  the repo or printed. They are the Vast, RunPod and Salad keys, R2 credentials, and the Salad org
  and project.
- The lab is installed from a **wheel built locally and uploaded to R2**, fetched with a
  pre-signed URL. This needs no push and no release.
- Redeploy replaces the droplet: build new, check its heartbeat, retire the old.
- It has `--dry-run` and a template test like `test_cloud_init_template.sh`.

**Visibility:**
- `lab doctor` reports the watcher's heartbeat age.
- `lab sweep --embarrassingly-parallel` warns when the watcher is stale, and with `salad` in
  `--providers` it refuses Salad offers as in §7.4.

### 7.7 Surrounding commands

- **CLI and MCP:** `--providers` and `--salad-priority` on `lab sweep --embarrassingly-parallel`
  and MCP `sweep`; parity test updated. `--accelerators` keeps canonical names.
- **`lab doctor`:**
  - RunPod key works (`GET /v2/account/limits`).
  - The Salad key, org and project work, and the quota is readable.
  - The watcher heartbeat is fresh.
  - Only definitive negatives block.
- **`lab reconcile`:** RunPod and Salad fleet passes, by label, under the same ownership proof as
  the Vast fleet pass (`runs/` + `~/.lab/jobs/index.jsonl`). Destroy outcomes are recorded and
  exit 5 applies.
- **`lab status` / `lab list`:** the fleet block shows machines and spend per provider.
  `manifest.fleet` gains a per-provider breakdown; the existing fields keep their meaning.
- **`lab cancel`:** destroys the run's machines on every provider.
- **Guide:** `docs/guides/vast-fleet.md` becomes a fleet guide covering all three providers (the
  old path may redirect). CLAUDE.md's fleet paragraph is updated.

### 7.8 Testing

- **Fake HTTP layers for RunPod and Salad,** built from the official OpenAPI shapes: success,
  400/402/409/422/429/5xx, partial pages and listing failures.
- **A simulation test of a mixed three-provider run** in the existing fleet simulator, in fixed
  and optimise mode.
- **Watcher tests** with a fake clock, fake R2 and fake providers:
  - acts only past 15 min;
  - never touches unproven labels or SkyPilot-shaped names;
  - the loop folds `watcher_log.jsonl` in and carries on;
  - a Vast-only nap behaves as today;
  - the R2-unreadable and provider-unreadable paths, both "do nothing this minute".
- **A pinned test** that `--providers vast` decisions are byte-identical to `feat/vast-fleet`.
- **State-file back-compat:** a `feat/vast-fleet` state file still loads.

### 7.9 Live verification and evaluation (each step needs the user's go-ahead; est. $10–20 plus the droplet)

**Order (my call):** L1 and L2 run **early**, as small spikes, as soon as the accounts exist. The
plan orders its tasks so the provider-neutral work doesn't wait on them: the interface, moving
Vast behind it, the optimiser changes and the watcher's core. The spikes settle what the RunPod
and Salad adapters would otherwise guess:
- Salad's `restart_policy` and its billing tail;
- RunPod's out-of-stock wording;
- whether RunPod bills the image pull.

**Salad has no spend API**, so its billed figures (L2's billing-end time, and L4's billed cost) are
read by the user from Salad's billing page. The report says where each figure came from.

- **L1 RunPod, one pod:**
  - create, list and destroy;
  - `stopAt` lease stop timing;
  - `terminateOnExit`;
  - the pod `cost` field against list price;
  - whether image pull is billed;
  - the 409 cap;
  - the exact 400 text when out of stock.
- **L2 Salad, one group:**
  - create, list, stop and delete;
  - what `restart_policy: never` does on exit, and whether billing stops;
  - stop-to-billing-end latency, which sets Salad's billing tail;
  - availability count against real allocation time.
- **L3 Watcher:**
  - deploy the droplet;
  - start a small three-provider fleet and kill the laptop loop;
  - the watcher ends every machine on every provider within 15 min + 1 min;
  - the restarted loop honours the marker.
- **L4 Evaluation:**
  - the same modmult workload as the Vast evaluation (`work=2^37`, `batch=65536`);
  - a mixed-provider optimise run against a Vast-only baseline, within a budget the user approves;
  - report in `research/19-multi-provider-fleet/report.md`: rates per (provider, card), µ$ per
    Gmodmult billed, interruptions, launch failures, how the optimiser split work, and the
    watcher's record.

## 8. Left to the builder

- Module layout inside `lab.fleet.providers`, and exact names and signatures.
- RunPod's mapping from availability bucket to `capacity`, and the lease length (10–20 min).
- Salad availability caching cadence, and its exact use of the instances endpoint.
- The 400 cool-down length on RunPod.
- The controller heartbeat source for the watcher (§7.6 step 3).
- The `lab fleet watch` CLI shape and the droplet size.
- How the per-provider spend breakdown is laid out in `manifest.fleet`, as long as existing fields
  keep their meaning.

## 9. What the user has to do (not design questions)

- **Create RunPod and Salad accounts, early,** so L1 and L2 can run while the provider-neutral work
  is built. Add a small credit (RunPod's minimum is $10; Salad top-ups start at $5). Create API
  keys, and put `RUNPOD_API_KEY`, `SALAD_API_KEY`, `SALAD_ORG` and `SALAD_PROJECT` in the repo's
  `.env`. Claude never reads `.env`.
- **Give the go-ahead** for the live checks, the droplet and the evaluation budget.
- **Read Salad's billed figures off its billing page** when L2 and L4 ask for them.
