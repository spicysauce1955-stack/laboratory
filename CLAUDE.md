# CLAUDE.md — Laboratory

A **Remote Experiment Runner**: turns "run this experiment" into a reproducible remote job with an
agent-usable **MCP** interface + a CLI, live observability, and cost-bounded auto-teardown.

## Read first
- `LAB-REQUIREMENTS.md` — the spec (RFC-2119, phased). The source of truth.
- `research/16-decisions.md` — chosen design + **P0 build order**.
- `research/10-architecture.md` — architecture + FR→component traceability.

## Key facts
- **Released as a package (v0.5.0+):** researchers install a pinned tag into their **own** project
  (`uv add "laboratory[...] @ git+https://github.com/spicysauce1955-stack/laboratory@vX.Y.Z"`) and
  run `lab init`, which scaffolds `.mcp.json`, the skill, `.env.example`, ignores and an example
  entrypoint from `src/lab/_scaffold/`. **This repo is the tool's source, not a workspace.** What
  a release freezes: `docs/COMPATIBILITY.md`. How to cut one: `scripts/release.sh vX.Y.Z` (CI
  publishes on the tag). The guard against re-coupling is `uv run pytest -m packaging`, which
  installs the built wheel into a clean venv and runs a job with no checkout on `sys.path` —
  everything `lab` needs to work when installed must be a real dependency or an extra, never a
  dependency group.
- **Env is fixed:** Python via **uv** (`uv.lock` committed; **NumPy `<2`** pin), config via
  **Hydra+Pydantic**, metrics to `$LAB_RUN_DIR/metrics.jsonl`, outputs to git-ignored `runs/`.
- **Reference workload:** tempotron-capacity — CPU-bound, embarrassingly parallel (seeds/α/K).
  It now lives in **its own repo** that installs the lab as a dependency; this repo keeps only
  `experiments/example_capacity.py` as the contract fixture its tests run against.
- **Stack (shipped):** provisioner = **SkyPilot** + a **`local`** subprocess backend (NFR-4);
  metrics = a **`metrics.jsonl` file convention** read incrementally by `lab metrics` — there is
  **no tracker server**, and no MLflow anywhere in `src/lab` (`mlflow` is an unused opt-in
  `tracking` extra; `lab.metrics`' read interface is where one could slot in later); interface =
  **FastMCP**; artifacts = object store (Cloudflare R2/S3) → `runs/<job_id>/`.
- **Experiment Contract (§7):** any committed `uv run` entrypoint, determined by config+seed,
  writes to `$LAB_RUN_DIR`, logs metrics via `log_metric(name, value, step)`, exits non-zero on fail.
- **Teardown is cost-critical (FR-C2):** every skypilot job runs through `robust_teardown`
  (sky.down retries → vastai-sdk/gcp/DO-direct fallback). A definitive failure flips
  `teardown_status="failed"` and makes `lab wait` exit 3; an **unreadable** outcome flips it to
  `"unknown"` and exits **6** — the machine may be gone or may be billing, so verify against the
  provider itself. `failed` is kept rare on purpose: an alarm that is usually wrong gets ignored
  (R10). Treat an unrecognised value as `unknown`, never as success.
  **The box bounds its own lifetime from boot (v0.12.0), not from entrypoint start.** A detached
  watchdog arms in `build_setup_script` — the earliest thing on the instance that is ours, since
  the workdir rsync is SkyPilot's own and has no hook — carrying a boot allowance
  (`max(45min, 2x the supervisor's provision budget)`, cleared when the run phase begins) and a
  total of `wall + margin + boot`. A healthy job cannot hit it *by construction*: the run phase can
  only begin inside the boot allowance, so `timeout` ends the entrypoint a full margin inside the
  total. Sized to the slowest legitimate boot and deliberately **not** fitted to the one incident,
  whose mechanism is unproven — `actual_usd` is `hourly x supervisor wall`, i.e. the lab's estimate
  of its own blindness, not a Vast invoice. Remember what the on-box backstop is worth per cloud:
  on **Vast, `poweroff` is not relied on** — it was measured to fail in one configuration (a direct
  rental, runtype ssh, the nvidia/cuda devel image, one host: no systemd, no `CAP_SYS_BOOT`, every
  link exited 1 and the rental kept billing; 2026-12-17, `research/18-vast-fleet/`) and has not
  been observed on a SkyPilot-launched box — so `SELF_DESTRUCT_CMD` first DELETEs the instance
  through Vast's per-instance API (`CONTAINER_ID` + `CONTAINER_API_KEY`, read from
  `/proc/1/environ` when the ssh/Ray session lacks them; live-verified on a SkyPilot box), and
  that is what ends a Vast rental; on GCP `poweroff` turns a compute leak into a disk leak; and it
  **does nothing on DO** — so
  `--backend cpu --cloud do` gains nothing from any on-box backstop, and teardown + reconcile stay
  its only mechanisms. Mid-run rows are mirrored to `<job_id>/_partial/` (whole lines only, marked
  with the producing job's own `_shard_status`, sentinels never eligible so a dead job can't be
  salvaged back into looking green) so a job that dies at its cap still yields what it computed.
  **Recovery: `uv run lab reconcile [--apply]`**
  finds orphaned rentals/instances not tied to a running job and destroys them. `--apply` lists
  what it will destroy and **asks**; add `--yes` for unattended use (with no tty it refuses and
  exits 4 rather than prompting). Only the approved set is destroyed.
  **Ownership is proved, never assumed (incident 2026-08-20).** "Not in this repo's `runs/`" is
  *not* evidence of a leak: the cloud account is machine-global while the job store is
  per-project, and that asymmetry let a `reconcile --apply --yes` run from this repo destroy
  seven *running* `tempotron-capacity` jobs. A `lab-*` resource is destroyable only when it is
  provably **this job store's**: its job is in this `runs/`, or the user-global job index
  `~/.lab/jobs/index.jsonl` (written by `JobStore.create`) names *this* runs_dir. The slug stamped
  into the cluster name (`lab-<slug>-<job_id>`, `parse_cluster_name`) proves only the project
  *name* — two clones, or the scheduler host and the laptop, share it — so a slug match alone
  lands in `unattributed`, and a mismatch in `other_projects` (ledger fallback only for legacy
  unstamped names).
  Anything owned elsewhere lands in `other_projects`, anything unprovable in `unattributed`;
  both are reported and **never destroyed** (the treatment `gcp_unmatched` already had). Clean up
  another project's leak by running reconcile *from that project*. Every destroy now records its
  outcome in `destroy_outcomes` (`failed` / `unknown` / `undecodable_response`) and the CLI exits
  **5** when any destroy did not confirm success — a destroy whose result can't be read must
  never read as "nothing happened". The GCP passes claim only SkyPilot's real node shape
  `lab-…-<head|worker>-<uuid8>-<compute|tpu|mig>` — anything else named `lab-*` is listed under
  `gcp_unmatched`, warned about on stderr, and never destroyed. GCP truncates the cluster name to
  35 chars on the cloud, so name matching there goes through `gcp_name_matches`, not a raw
  substring test (the project slug pushed the name past that limit).
- **SkyPilot client/server skew is a hard block on destruction (`lab._skycompat`):** the API
  server is long-lived and outlives the venv that started it, so upgrading skypilot in one project
  skews every other project's client. Under skew `sky.get()` cannot unpickle a *successful*
  reply (it unpickles the server-side entrypoint first), so a completed teardown surfaces as an
  exception — which is how seven destroys were reported as failures while all seven droplets were
  really gone. `reconcile(apply=True)` refuses up front (exit 4, structured JSON, remedy named);
  the dry run and `robust_teardown` still run, since refusing to *look* would hide real leaks.
- **Deferred scheduling:** `lab register` + `lab queue …` queue jobs (night window / price /
  dependency triggers); an always-on host runs `lab scheduler tick` every 60s (systemd timer,
  `deploy/scheduler/`). Spec: `docs/superpowers/specs/2026-06-10-deferred-scheduling-design.md`.
  **The queue is R2, so every read is a network round trip and listing it is where the cost hides:**
  `list_entries`/`list_mirrored` fetch concurrently (8, `LAB_R2_LIST_CONCURRENCY`) in sorted-key
  order, and `queue list` reads the hold/cancel markers via `held_ids()`/`cancel_requested_ids()` —
  one listing each, never a round trip per row. Measured on the 2026-09 campaign before this:
  2,419 `queue list` calls at a **33.6s median = 23.3 hours** of wall-clock, ~65s of a ~70s call
  being 163-326 sequential marker HEADs. Keep the single-id `held()`/`cancel_requested()` for
  single checks, and keep `tick.py`'s pre-submit `cancel_requested` re-check a **fresh** read (spec
  §5 cancel race) — the bulk sets are a snapshot. Tests monkeypatch the per-id predicates to raise
  so a regression to per-row reads fails loudly instead of just getting slow again. `tick.py` reads
  the same two sets once per tick (`MarkerSnapshot`) instead of 2N.
  **Version skew is the deferred path's silent failure mode (`lab.scheduler.skew`).** The host
  outlives any project's venv and deserialises registrations with *its* models, so an older host
  drops fields it doesn't know — that is how `--price-cap` was lost, and it was then misdiagnosed
  as `lab register` lacking the flag. The heartbeat now carries `lab_version`; `skew_from_heartbeat`
  classifies `same`/`host_older`/`host_newer`/`unknown` (a heartbeat with no version *is* evidence
  of an old host; `0.0.0+unknown` is read as unparseable, never as 0.0.0, or every source-tree
  client would report "host newer"). `lab queue list` emits `scheduler_skew` and warns on stderr.
  **Diagnostic only — never a gate**, because a false block on the deferred path is worse than the
  skew. Parsing goes to *patch* granularity: this project ships field-bearing changes in patch
  releases (v0.7.1), so major.minor would miss the exact class that bit us.
- **Scheduler redeploy:** `deploy/scheduler/deploy.sh vX.Y.Z` — an immutable blue-green droplet
  swap (build new, verify with a real smoke job, retire old), replacing playground's Ansible role
  (which drifted for 2.5 months undetected — see `docs/superpowers/specs/
  2026-08-27-scheduler-deploy-cutover-design.md`). No SSH involved. `lab queue wait-drain` is the
  safety gate it waits on before pausing the queue — drain **before** pause, never the reverse
  (pausing stops the sync that would let a drain-wait ever observe real progress).
- **Fail-closed provenance (FR-B1):** `JobStore.create` rejects any manifest whose `code` can't
  reproduce the run (null SHA, or `git_dirty` without a `diff_ref`) — enforced on create only, so
  legacy manifests still read. A dirty `submit` auto-snapshots the diff+untracked into
  `code_diff.tar.gz` (`capture_diff`/`apply_diff`), mirrored to R2; `--no-dirty`/`allow_dirty=false`
  refuses instead. Deferred paths set `diff_ref` to the bundle key. A SkyPilot job uploads a copy
  made at submit with SkyPilot's own rsync filter into `~/.lab/workdirs/<runs-dir key>/<job_id>/`
  (`LAB_WORKDIRS_DIR`; **never inside the work tree**, where capture_diff/bundles/pytest would see
  it; path recorded in `_runtime.json`, cleanup reads it from there) and checked against
  commit+diff (mismatch = submit refused, job `failed`), never the live tree at launch
  (`lab.backends.sky_workdir`; bundle trees are not copied). Timeout `end_reason` carries the
  wall ("timed out after Ns wall-clock cap"). Guide: `docs/guides/provenance-and-timeouts.md`.
- **CPU backend (FR P1-1):** `lab submit --backend cpu` provisions a cheap multi-core **DigitalOcean**
  droplet (default **4 vCPU + 50 GB volume**, up to 48; on-demand) via SkyPilot — sugar over skypilot +
  `cloud="do"`, resolved in `resolve_backend_profile`. Defaults stay inside a **fresh DO account tier**:
  8-vCPU sizes AND SkyPilot's default 256 GB volume both `422` on an untouched account (size
  restricted / "invalid size specified") — bigger needs a DO tier-increase ticket. `disk_size` lives on
  `ResourceRequest` → `sky.Resources`. The cloud is selectable via `--cloud vast|do|gcp` on
  submit/sweep/register (validated in `validate_cloud`); `--backend cpu --cloud gcp` runs the cpu
  profile on GCP (spot allowed there — only DO forces spot off). `lab reconcile` runs a
  cloud-agnostic `sky.status` orphan pass (Vast-direct pass skipped without vastai-sdk), a GCP
  compute-API pass (`lab-*` instances + unattached `lab-*` disks), and flags `unsupervised`
  running jobs whose supervisor pid is dead, and a DO detached-volume pass (`do_volume_orphans`).
  `robust_teardown` has a
  gcp-direct fallback mirroring the vastai one. Price/offer triggers
  (`--max-hourly`/`--offer-query`) are Vast-only and rejected for other clouds. Guides:
  `docs/guides/cpu-backend.md`, `docs/guides/gcp-backend.md`.
- **Placement & pricing (`lab.placement`):** the only module that talks to `sky.catalog` (a local
  CSV; no credentials, no cloud calls). It resolves the instance type a spec lands on, prices every
  region, and remembers zones that just returned `ZONE_RESOURCE_POOL_EXHAUSTED` (30 min TTL,
  advisory — a broken memo is ignored, never fatal) so a sweep's later shards skip them.
  **SkyPilot does NOT pick the Vast host from the stale catalog** — `sky/provision/vast/utils.py`
  runs a live `search_offers` at launch and takes `instance_list[0]`; the catalog only fixes
  instance type and region. The widely-repeated "it re-draws the same dead catalog row" story is
  false, and a region-level denylist built on it would hurt: measured over the 2026-09 campaign
  (571 Vast launches, 240 dead = 42%), region+type blacklisting after 3 strikes/30min gives 48% vs
  the 42% base, and the placement with the *most* failures (Maryland/RTX_4090, 160) is the
  *healthiest* supply at 37% vs Romania 55% and CA/5090 75% — excluding the loudest offender steers
  you into the worst pool. So `DeadHostMemo` keys on the Vast **`machine_id`** (the physical box;
  the rental id changes on every re-rent, so only `machine_id` can recur), read live at the failure
  *before* teardown because it stops existing after. Coarse region/accelerator keys are recorded as
  **evidence only and never exclude**. Like `CapacityMemo` it is advisory: it may spend an attempt,
  it may never refuse a launch. `--accelerator-pool`/`--max-launch-attempts` promote the campaign's
  hand-rotation to a flag, **off by default** — rotating away measured *worse* than staying (69% vs
  51%, n=16, confounded), so it is an operator lever, not a default, and it never raises a price cap.
  `--region`/`--zone` pin; `--price-cap` maps to `sky.Resources(max_hourly_cost=)`, a ceiling the
  optimizer enforces. **Estimates are bands and guardrails check the top** — `get_cost()` on an
  unpinned `Resources` returns the cheapest region's price, which made admission control
  systematically permissive; the ceiling is priced on-demand whenever `spot_fallback` could land
  there. **`--price-cap` is checked in three places since v0.8.0**, because SkyPilot alone does not hold
  it: the cheapest *live* Vast offer gates admission before anything is rented (`lab.core.
  _check_price_cap_admission`, Vast-only — a feed that cannot answer never blocks), the *billed*
  `dph_total` is compared after boot and recorded as `CostInfo.over_cap`/`cap_hourly_usd`
  (three-state: `None` = not checked), and `--price-cap-strict` opts in to destroying a box that
  bills over. The pure predicates live in **`lab.pricing`** (no sky, no vastai). Sky's own
  enforcement is against its catalog, which under-reports Vast ~4x — three of nine jobs billed
  over cap on 2026-08-23, two at 2.61x.
  `CostInfo.hourly_usd` is **compute + storage**; no gcp/do job may inherit SkyPilot's
  256 GB disk (50 GB cpu, 100 GB GPU — `placement.effective_disk_gb`, applied in **`build_task`**
  because the scheduler launches registrations without calling `resolve_backend_profile`).
  Provision timeouts are per-cloud (gcp 20m) and **larger when a region/zone is pinned** (15m):
  pinning narrows the offer pool, and the one pinned launch measured took 526s against a 480s
  unpinned budget. An explicit `--provision-timeout` at 2x+ the calibrated budget warns — it is
  what every dead offer costs, not a margin. Diagnostics from these paths go to **stderr**:
  stdout carries only JSON, which callers parse.
- **Preflight (`lab doctor`, `lab.doctor`):** checks credentials (incl. SkyPilot's daemon, which
  does not inherit `.env`), project, billing, APIs, IAM permissions and quota before a launch
  costs a provision; the cheap subset runs automatically on submit (`--no-preflight` opts out).
  **Only definitive negatives block** — a check that cannot answer is `skip` and never blocks.
  GCP GPU quota is checked at both levels Google enforces: a project can hold regional
  `NVIDIA_*_GPUS` and still be blocked by a global `GPUS_ALL_REGIONS` of 0. `PREEMPTIBLE_CPUS=0`
  is *not* a blocker (spot falls back to standard `CPUS` quota).
- **OpenShift GPU-window backend (v0.14.0, `--backend openshift`, `openshift` extra):** jobs run
  only in daily windows on a cluster, checkpoint and go `paused` (non-terminal) at the close, resume
  at the next. An in-cluster **controller** (`lab openshift controller`, deployed by `lab openshift
  setup`) owns the schedule (`lab-schedule` ConfigMap), per-model GPU caps (strict oldest-first, no
  backfill) and segment Jobs on one RWX volume; the laptop's `lab.openshift.client` reaches it over a
  **`pods/portforward` tunnel** (the service proxy cannot reach pod IPs on hosted control planes;
  `LAB_OCP_TRANSPORT=proxy` opts back). Layout: `src/lab/openshift/` (pure `schedule`/`decide`/
  `objects`/`state`, `kube` + `client` import `kubernetes` only inside function bodies so everything
  imports without the extra — `-m packaging` pins it), `src/lab/backends/openshift.py`. **A window
  close is enforced in layers, not all of them by the close:** the wrapper (stop file/SIGTERM/
  SIGKILL) and the Job's `activeDeadlineSeconds` stop a running segment by the close; the
  controller's delete at close-grace may come a tick (30 s) late -- plus up to 20 s of a tick's
  shared release waits when many segments end at once, but not the queue's reads while a tick
  fits its 30 s interval: a close tick stops the live segments before it reads the other jobs
  (S-3); ticks run at a fixed rate, so past ~3,000 unsettled jobs (fewer when the tick before
  spends its workspace/release-wait budgets) the tick before the close overruns and the close
  tick starts late by that much -- and the pod then gets its grace; the pod's own deadline
  counts from pod start; a scheduled-but-not-running pod has only the controller and the Job
  deadline. Live-verified with the controller at 0 replicas. `lab openshift
  gc` deletes only this project's (runs-dir hash) fetched jobs; a job's commands go to the
  context/API host recorded at submit. `gpu_release` is per segment (`in_progress` while a
  cancelled pod is in its grace, or when a terminal read finds the controller's record still
  holding its segment) and an unrecognised outcome reads `unknown`; `has_paid_teardown`/
  `is_unbilled` keep these jobs out of paid-machine logic. A segment the cluster can never run
  (labels/taints, a quota's hard limit, a LimitRange) fails after four ticks. **Everything setup is
  given (image, index, proxy, lab spec, `LAB_OCP_POD_OVERRIDES`, `LAB_OCP_CA_BUNDLE_CONFIGMAP`) is
  carried into the controller's env and from there into every job pod** -- the sandbox's open
  internet hid that it once wasn't; live-test GPU, proxy and mirror paths explicitly. The dev lock
  pins kubernetes-client 37 (pydantic-validated: quantities must be strings) and the extra is
  bounded `<38`, because the controller's own install is unlocked. **Pin `LAB_OCP_CONTEXT`**
  (kubeconfig current-context is machine-global; operator commands print their target, R29). The
  controller must match the laptop's lab version (an older one silently drops `OcpJobSpec.env`,
  i.e. `LAB_SEED`). `lab reconcile`'s OpenShift pass proves ownership (`lab-runs-dir` label +
  store/index) like every other. Tests use `tests/fakes/fake_kube.py`; conftest refuses real kube
  clients except for `live_cloud`-marked tests (`tests/live/`, `LAB_TEST_LIVE=1`). Guide:
  `docs/guides/openshift-backend.md`; spec: `docs/superpowers/specs/2026-12-02-openshift-gpu-
  windows-design.md`.
- **Sharded sweeps (FR P1-2):** `lab sweep --seeds 0-31 --shard-size 8` splits each grid cell's
  seeds into independently-bounded shard jobs (own timeout + teardown), then `lab sweep-aggregate`
  row-concatenates the succeeded shards into one per-cell `results.csv` (seed column overridable),
  reporting `seeds_present` vs expected and naming missing seeds on partial failure;
  `lab sweep-retry` resubmits only the missing shards. A `SweepPlan` under the `sweep_id` is the
  cell→shards map. Guide: `docs/guides/sharded-sweeps.md`.
- **Fleets -- Vast, RunPod, SaladCloud (`lab sweep --embarrassingly-parallel`, `fleet` extra):** the whole grid x seeds
  is ONE run whose tasks a detached laptop-side loop (`python -m lab.fleet.loop <run_id>`,
  spawned by `FleetBackend`) hands to machines it rents **directly** (no SkyPilot) from Vast and, with
  `--providers vast,runpod,salad` (default `vast`), RunPod and SaladCloud (the facts up to
  "Multi-provider + watcher" were measured on Vast), through
  R2 (`fleet/<run_id>/`), under a hard `--budget`. Pure decisions live in `lab.fleet.decide`; the
  loop only reads the world, applies actions and persists. **Money has one source of truth,
  `FleetState.spent_usd/committed_usd`** (billed `dph_total` -- the offer's x 1.10 until a
  listing shows it, R39 -- x time + a 10 min billing tail per machine, R37), mirrored to
  `manifest.fleet.spent_usd` for `lab list` and `lab status`'s `fleet` block. **Bandwidth is not
  in it**, so `VastFleet.search` caps offers at $0.02/GB up and down instead. The loop sees **only**
  `instances_for_run` (anchored on this run's label), and a listing that is not whole raises
  (`VastListingError`, R24) rather than returning a shorter list: a partial listing once read as
  "the machine is gone". It pages with **`after_token`**, because Vast ignores any other name and
  serves page one again. A create is "nothing rented" only on Vast's explicit refusal; an unknown
  outcome keeps its slice and is adopted by label later (the loop's Vast client makes **one
  attempt per request**, because an SDK retry of a create that succeeded can come back as "offer
  gone"). Workers bound their own lives (deadline + dead-man on the loop's heartbeat, deleting the
  rental through Vast's per-instance API), so the loop rewrites every assignment every scheduled
  tick; a *hand-off tick* between two (R38: a result landed, or a booting machine's status now
  reads ready) writes only the assignments of the
  machines it assigned, extended or released, never calls Vast, never starts (or keeps reading)
  once a scheduled tick is due, and is no observation for loop-gap credit. A tick's R2 calls
  (status/result reads, the scheduled tick's heartbeat rewrite of every assignment, mirrors,
  poll reads) go **8 at once** (`R2_IO_WORKERS`, passed by `main`; `io_workers=1` is the tests'
  serial default, since the simulation advances one shared clock inside each call): one after
  another, at the ~0.4 s read / ~1.5 s PUT measured live, a tick took ~21 s of 30 s at 8
  machines. An **Assign's** own write stays one at a time, because it is applied only after it
  is written (an Assign the worker cannot see is never applied), and so do a hand-off tick's. Its time is
  wall-at-start + `CLOCK_BOOTTIME` elapsed, so a wall-clock jump moves no deadline. Ends:
  `succeeded` iff every task verified, else `failed` (`budget exhausted: k/n tasks verified (…)`)
  or `cancelled` (`fleet_stop`). `teardown_status` is written **in the same update**
  (`only_if_active`), after up to 5 confirm rounds 30 s apart that a signal cannot shorten. The
  loop's `teardown_detail.via` is `fleet loop teardown`; **never** reuse the backend's dead-loop
  markers (`fleet loop died`, `via` `fleet destroy round …`/`none`), which `scripts/fleet_eval.py`
  reads as "measured nothing". A loop that *refuses* to start (nothing rented) does lead with the
  backend's `fleet loop never started` prefix (R27), and is read as VOID too, as is a loop
  that ends unable to name what it may have rented (`LOOP_UNNAMED_VIA`, mirrored in
  `fleet_eval`). **Every log line
  and error text is redacted** (`_log`/`_err`). vastai-sdk sends `api_key` in the query string,
  and requests quotes the URL without its scheme, so a URL-query scrub alone leaked the key into
  `fleet_loop.log`. Results are checked in threads that live across ticks: one download each,
  streamed and capped at what the record lists. A verifier that raises **or returns anything but
  a bool** (`None` from a missing `return`) is a local fault: no strike, and the run stops. A
  run that can rent nothing ends after 30 min (R26). **Priors (`lab.fleet.priors`)**: every run
  appends its measured per-model rates to `~/.lab/fleet/rates.jsonl` (`LAB_FLEET_PRIORS_FILE`,
  `LAB_FLEET_PRIORS=0` off; keyed by a hash of project/command/uv_project/cycles_metric/image),
  and an optimise run reads, per model, the newest 5 runs in the last 30 days that measured it
  (per model, not per run: single-model fixed runs must not evict the others) to choose **only
  which unmeasured models the opening spread and exploration try first** -- never money,
  projections, rankings or fixed mode; no priors = decisions byte-identical (pinned), advisory
  like the other memos.
  **Multi-provider + watcher (`--providers`, `--salad-priority batch|low|medium|high`):** submit
  refuses a provider whose key is missing (names the variable), an empty/missing `*_API_KEY_FILE`
  and salad without `SALAD_ORG`/`SALAD_PROJECT`; a salad run PINS org/project at submit and the
  loop refuses to run if the environment later names others. RunPod: pods carry a lease
  (`stopAt`, renewed every tick) and delete themselves through the API when the worker ends; two
  distinct pools answering 403 on create stop RunPod for the run (the key may lack pods write).
  R24 is judged **per provider**: one whose search or listing fails is left out while it does
  (its machines no news, never gone; nothing rented there) and the others keep renting; at the
  end it keeps the verdict `unknown` only if the run ever rented there.
  **Vast opt-ins (`--vast-interruptible`, `--vast-unverified`; off by default, vast only):**
  interruptible = bid rentals (`create_instance(price=min_bid x 1.10)`, `cancel_unavail=True`)
  only where bid + storage <= 0.85 x the machine's on-demand price (else the model's cheapest);
  the on-demand offer stays as the fallback. A listing with `cur_state == "stopped"` (Vast
  stopped the contract: outbid) preempts it -- destroyed with no strike, attempts `preempted`,
  not counted towards `max_attempts`; `actual_status` exited on a running contract is a crash
  and takes the normal path. Money unchanged (bid + storage is the offer's `dph_total`).
  Live 2026-12-21: billed exactly bid + storage, 18-34 % under the cheapest on-demand; 4 of 13
  bid creates refused (410/400). Unverified = `verified=any` in every query (+62 % single-GPU
  offers; rows carry `verification`, logged as `UNVERIFIED host`). **Host memo
  (`lab.fleet.hostmemo`)**: user-global `~/.lab/fleet/host_memo.json` (a `DeadHostMemo` with a
  TTL per key kind; the job store's dead-host memo is per `runs/`, not shared across
  worktrees): a boot *provably* >= 500 s (a status read that late showed it not ready -- never a
  late `ready_at` alone) or a dead launch whose status reads worked marks the host 24 h, a
  `410 Gone` the offer 30 min; fixed mode sorts marked offers last, optimise mode only among
  equal prices (its paths take a model's first offer as its cheapest); ordered, never dropped;
  none marked = byte-identical. A dead launch with a failed status read strikes nothing.
  The SDK's `show_instances`/`show_instance` raise on a stopped rental (`start_date` null):
  list through the paged v1 listing (`lab.fleet.vast.all_instance_rows`), never those.
  **SaladCloud is live-verified** for small runs and at `batch` up to 32 machines (2026-12-21,
  `20261221-180908-dacfb4`, `-190516-18c2fe`), first in `20261221-162131-84dc16`
  (1 x RTX 4080 at low priority, `nvidia/cuda:12.8.1-base-ubuntu24.04`, a live powchain run to its
  goal in 759 s): create -> instance `running` in 15 s, worker status in R2 <=26 s later, live
  up/down medians 1.5 s/2.9 s, no container restart, and the goal's stop+delete confirmed in the
  loop's first round (the group gone from Salad's listing within seconds). Its command is `bash -c
  <script> lab-fleet-boot <url>` (the pre-signed URL an element of its own; each <=1,000 bytes);
  when curl and wget fail and there is no python3 it apt-gets `python3 ca-certificates` (once,
  each apt-get under `timeout 300`, a failure logged and retried next round; an image with python3
  never installs) -- the CUDA base images have none of the three, and the first live Salad run
  retried its fetch for 16 min with no worker. A search offers half a class's availability
  estimate, up to 32 (so a fixed fleet rents in its first tick: 8 of 8 live), and a group this
  loop created, never seen placed, with every instance still `allocating` 180 s after its create
  -- Salad answers a create 201 whatever the supply -- holds its class (no offer, no create, no
  boot upload: `precheck`) while such a group is listed and for 600 s after; a reallocated, a
  preparing (`pending`, no instance), an ended or another loop's group never does. Calls are
  spaced 0.30 s; `image_caching` is on.
  **Still provisional:** the restart policy (`never`: a container that exits on its
  own was not seen live -- the worker's exit 3 -> `bye` exit 1 path was run only in docker), the
  billing tail (900 s + 960 s: Salad has no spend API, so when billing stops after the delete is
  unmeasured; it is 70 % of that run's $0.12), a class hold on a real stall, the $0 balance
  stop, and the watcher ending Salad machines. Salad has no on-box self-delete and no lease,
  so a run uses it only while a fresh (<300 s) watcher heartbeat covers this bucket and the run's
  org/project; a small prepaid Salad balance is advised as a money hint, not a proven hard cap (its $0 stop is unverified). **The watcher**
  (`deploy/fleet-watcher/deploy.sh`, ~$6/month DO droplet) runs `lab fleet watch --once
  --providers vast,runpod,salad` every 60 s, heartbeat `fleet/_watcher/heartbeat.json`; it ends
  the billing machines of a run whose loop has been silent >15 min, never one created in the last
  15 min, only ones whose label proves a fleet run with a `spec.json` in this bucket, and writes
  `fleet/<run>/watcher_log.jsonl`, which the loop folds in. Laptop sleep: Vast/RunPod workers end
  themselves, the watcher ends what is left. `lab reconcile` has `runpod_pass`/`salad_pass` (same
  ownership proof; a blind dry run exits 2). A spec/state from this version carries fields
  (`providers`, `salad_*`, `host_id`) an older lab cannot read: upgrade laptop and watcher together.
  **Boot:** the 5 s result poll also reads booting machines' statuses, so a machine gets its
  first task within a poll of booting (it waited for a 30 s tick), and workers report a boot
  timeline the loop logs once (`boot of m04 on Salad: seen ready 78 s after its rent: container
  start +32 s, ...`); the provider's part (place + pull) is the largest share. A box installs
  uv 0.11.8 (`UV_VERSION`; the tarball fallback must match astral's pinned sha256), and with no
  curl or wget goes straight to the tarball. A status that does not parse is logged once.
  Guide: `docs/guides/fleet.md` (`vast-fleet.md` is a pointer).
  **Live runs (`--referee file.py:func`, `lab.fleet.live`):** tasks append messages to
  `LAB_LIVE_OUT`, a pure stdlib referee in the laptop's loop judges them exactly once (restarts
  included) and publishes a versioned `public` value tasks poll via `LAB_LIVE_IN`; `done` ends the run
  `goal reached` (succeeded), all-verified-without-done is `goal not reached` (failed). Static runs
  stay byte-identical. Readers of `live/log.jsonl` filter `kind == "call"`. Upgrade laptop and watcher
  together. A message is `(task_id, attempt, seq)` **plus its payload's digest** (`payload_sha256`
  in each call line): a worker restarted before its result re-runs the attempt from seq 1, and
  those lines were once silently shadowed (58 hits lost over four runs); now they are delivered
  and counted (`rerun_messages`), so a referee must never dedupe on `(task_id, attempt, seq)`
  alone (dedupe on claim content, as powchain does). A log line without digests keeps its
  idents delivered as before. First user: `experiments/powchain`; report tool `scripts/powchain_report.py`.

- **Agent-UX hardening (field report 2026-08-05):** entrypoints report consumed config via
  `$LAB_RUN_DIR/effective_config.json` (helper: `lab.experiment.get_overrides`); a succeeded job
  with argv overrides it never consumed **flips to failed** (`--allow-unknown-config` opts out;
  `lab lint` pre-checks legacy scripts). `sweep-aggregate` includes partial rows from terminal
  non-succeeded shards by default (`_shard_status` column, `seeds_partial` in the view,
  `--strict` opts out) and `sweep-retry` resubmits only missing seeds. `lab wait` gains
  `--fail-fast` (exit 4), an incrementally-rewritten `--done-file` (with `pending`), and
  duration-string `--timeout`. **`lab wait` also watches scheduler-launched jobs** — it resolves
  each id local-`runs/`-first, then the queue mirror (`Lab._resolve_manifest`), so the event-driven
  `--done-file` watch finally covers deferred jobs; the ids read from the mirror are named in the
  summary's `mirrored`, and an all-mirrored wait floors its poll interval at 30s because the mirror
  is only as fresh as the 60s tick. The local read stays **first** on purpose (never ask a live
  backend about a job this machine didn't supervise) and `backend.status` stays inside the resolve
  — it's what finalizes a job whose supervisor died silently, and it is dispatched per job through
  `Lab._backend_for(<that manifest>.backend.provisioner)`, never through `ids[0]`'s backend (a
  mixed `wait <deferred_skypilot> <local>` would otherwise tear down a cluster that never existed
  and raise a false exit 3). A backend that reads in bulk (`BulkStatus`: OpenShift's one
  `list_jobs?records=1` per cluster a refresh, S-4 -- 300 per-job reads took 252 s) hands
  `Lab._bulk_records` each job's record up front; the resolve still refreshes each job in its
  turn, applying that record through `status_from` (the same code as `status`, minus its read). A
  job missing from the listing, a failed listing, an older controller or a cluster with a single
  job to read falls back to `status`.
  Three cost-of-being-wrong rules follow from the mirror being a
  network read on a 60s tick: a mirror read that **fails mid-poll is "no news yet"**, never an
  exception (the caller's `--timeout` is the only bound — an exception here surfaces as exit 1,
  i.e. indistinguishable from a real timeout, after hours of waiting); the teardown settle spans
  **`_MIRROR_SETTLE_S` = 75s** for a mirrored job, because `tick.py` mirrors terminal status one
  tick before `teardown_status` and the local 15s window would have fired "teardown not confirmed"
  on *every* clean deferred run (R10); and the queue store is built **once per `Lab`**
  (`Lab._queue`), not once per poll — `default_queue()` builds a fresh boto3 client each call.
  `lab cancel` still refuses a mirror-only job by design — `lab queue cancel` is the path. Until this landed, watching a
  deferred job meant a hand-rolled `lab status` loop, which is exactly how the 98,654-poll storm
  happened. `--sweep` over deferred jobs is still a gap (`jobs_in_sweep` walks local `runs/`). Transient local-API launch errors retry with backoff
  (`LAB_LAUNCH_RETRIES`, `end_reason` prefix `transient:`); remote sweep submits stagger
  (`LAB_SUBMIT_STAGGER_S`, default 1.5s). `lab export <job|sweep> --to DIR` writes the
  committable provenance bundle (manifests + tables + diffs + index.json). `lab status` shows
  `estimated_running_usd` + `last_log_line`. Grid is optional when `--seeds` is given.
  **Derived fields exist so nobody re-derives them (all three were found hand-rolled inside a live
  watcher).** `lab status` carries `age_s` — counting up while running, **frozen at the final
  lifetime** once terminal, so a job that *ended* 25h ago never reads as a 25h runaway (that
  subtraction, done by hand against a wrong date belief, got two healthy jobs cancelled) — plus
  `is_failed_launch`/`failed_launch_reason`. A failed launch keys on the **absence of the whole
  `CostInfo`**, never on a null price: `cost: null` = not known, `cost.hourly_usd: null` = it ran
  and the price was unreadable (a real failure with a real bill), `0.0` = the local backend's true
  zero; local jobs are excluded entirely. `lab list` carries a derived `spend` block (+
  `--spend-alert`), summed from manifests with **no new meter** (a second source of truth for money
  is a bug generator), counting live jobs at rate x elapsed so it moves *before* a landing, and
  naming `unknown_cost_jobs` rather than counting them as free. Durations accept compounds
  (`3h30m`; `3h30` still refused as ambiguous — this caps billing) and `--since` accepts an
  absolute **UTC** date. `sanitize.ObjectKey` lets an internal note carry a vetted object key
  without opening the deny-list: it is a Python type, so nothing crossing a trust boundary
  (argv, JSON, YAML) can *be* one, and the value must still pass path-shape + secret checks.
- **Parameter search (`lab.search`, v0.13.0):** an experiment-side helper (like `lab.experiment`,
  nothing from `lab.store`/`lab.core`): the entrypoint supplies `evaluate(**params) -> bool`, the
  lab walks the grid and appends passes to `$LAB_RUN_DIR/hits.jsonl` as found. Hits are deliberately
  **not** `results.csv` rows — `sweep-aggregate` reads any row there as "this seed is present". In a
  sharded sweep pass `summary_axis="seed"` (seed as a grid key), which writes one `seed,tested,hits`
  row per seed, zero-hit seeds included; without it every seed reads missing and `sweep-retry`
  re-buys them all. `sweep-aggregate` also concatenates shard hits into a per-cell `hits.jsonl`
  (`lab.aggregate.merge_hits`, pure; presence is still judged by the CSV only). Fixture:
  `experiments/example_search.py`.
- **User notes (`lab.notes`):** the channel back from whoever ran the job. `lab note [<job>]
  -m "..."` writes to `runs/<job_id>/notes.jsonl` (beside `logs.txt`, copied into `lab export`
  bundles) **and** a user-global `~/.lab/notes/index.jsonl` (`LAB_NOTES_DIR`, `LAB_NOTES=0`);
  global because the consuming project runs `lab` from one checkout and writes up results in
  another. Text goes through `lab.events.sanitize` (FR-J1). Retrieval is by what **recurs**, not
  by job id — the next run has a different one: an error **signature** (`events.stats.signature`,
  the same key the digest groups by) or the job's facets (entrypoint/cloud/accelerators; a match
  on cloud alone is refused as noise). A signature **cannot be typed by hand** — the ledger masks
  the message before signing it — so `--last` reads it off the ledger; without that the push
  never fires in practice. A matching note is printed to **stderr** when a call fails (stdout
  stays JSON), never for an unsigned error (`signature(None) == "unknown"` would match
  everything). **`lab notes --retire <id> --reason ...` is load-bearing:** a channel that never
  retires becomes a folklore distributor, which is the failure it exists to stop — every note
  carries its `lab_version` and the push dates a stale one inline. `lab status` shows a `notes`
  count; `lab notes --format md` emits the consumer's own `TEAM-LOG` row, which is what makes
  adopting this subtraction rather than one more habit.
- **Delivery is the other half of a fix.** `lab init` now names the version delta and warns when
  the **skill** changed, pointing at its `Corrections — things that are no longer true` section.
  `--row-key seed,alpha` shipped 2026-08-06 and the consumer recorded it as impossible on
  08-14 with the refreshed skill already on disk; and it still guards a wall-clock cap that has
  been enforced on the instance (GNU `timeout` + an on-box backstop at wall+margin, independent
  of the local supervisor) since v0.1.0 -- a backstop that on Vast is a `DELETE` of the instance
  through Vast's per-instance API, not a `poweroff`, which was measured to do nothing there.
  Retiring folklore is a release task, and notes are where the next batch comes from.
- **Event ledger (`lab.events`):** every CLI/MCP call writes an open/close pair to
  `~/.lab/events/YYYY-MM-DD.jsonl` (user-global, project-tagged; `LAB_EVENTS_DIR` overrides,
  `LAB_EVENTS=0` disables). Internals call `events.note(...)`, buffered in memory and flushed
  into the record **only when the call fails** — successes stay tiny, failures carry the trace.
  **The one exception to "every call" is a repeated successful poll**: for the read-only actions
  (`status`/`list`/`logs`/`metrics`/`queue list`/`queue show` — *not* `history`/`report`, which are
  the ledger's own forensic surface) a success is recorded only if the last one for that
  (action, project) is more than `LAB_EVENTS_READ_MIN_INTERVAL_S` (60s) old, claimed through an
  `flock`ed stamp under `.reads/` so a poll costs nothing. Failures are never rate-limited. The
  trade: a read-only action's `open` is buffered and written at close (the decision needs the
  outcome), so a SIGKILLed `lab status` leaves no trace, while every action that *does* something
  still writes its `open` immediately and a dangling open stays a finding. This exists because
  98,654 successful `lab status` calls in five days (a runaway watch loop, 1,050/h) filled the byte
  cap and cost the ledger a real forensic day — see the retention note below.
  The SkyPilot supervisor gets its own `surface: "supervisor"` record (it's a detached process,
  so notes there would otherwise be dead), joined to its submitter's session via
  `LAB_SESSION_ID` passthrough. Read it with **`lab history`**
  (`--job/--session/--since/--failures/--full/--stats`) and **`lab report`** (markdown digest);
  both default to the current project and exclude their own in-flight call; `lab logs` is
  unrelated — that tails one job's stdout. Retention: successes compacted after 14d, files
  deleted past 90d or 50 MB (`LAB_EVENTS_SUCCESS_TTL_DAYS`/`LAB_EVENTS_MAX_AGE_DAYS`/
  `LAB_EVENTS_MAX_MB`), guarded by a per-day lock file (`<day>.jsonl.lock`) shared with
  `append()`. **Over the byte cap, compaction runs before any deletion** (TTL ignored, today
  excluded) and **today's file is never deleted** — the byte cap's only lever used to be dropping a
  whole day oldest-first, and since `compact()` was age-gated at 14d it could not touch a *fresh*
  burst, so on 2026-09-08 it deleted day one of the live campaign being investigated. Stale
  `.jsonl.lock` files (no day file, >1d old, and we can take the flock) are reaped by the same
  once-per-day `maybe_prune`; unlink removes the name and not the inode, so that race is narrowed,
  not closed — the docstring says so. `params` passes through `lab.events.sanitize` first — a **deny-list**, not an
  allow-list: mask by key name/value shape/entropy, default pass — never raw (FR-J1). The
  console entry point moved to `lab.cli:main`, which runs typer in standalone mode and records
  usage errors/crashes via a `_fail()` helper — `standalone_mode=False` was tried and abandoned
  (typer 0.26 swallows `Exit.__cause__` regardless); exit codes are unchanged and `lab wait`'s
  3/4 remain contract. Guide: `docs/guides/event-logging.md`.

## Conventions
- `ruff check` (line length 100) and `mypy --strict` on `src/lab` are the authoritative gates.
  **`ruff format` is deliberately NOT used** — it would reformat 73 of 129 existing files and CI has
  never run it. Do not run it, and do not treat a `ruff format --check` failure as a real one.
- CLI and MCP server are thin shells over the `lab.core.Lab` library — never duplicate logic
  between them. `tests/test_cli_mcp_parity.py` fails on any flag/parameter drift; an intentional
  difference goes on its commented allow-list.
- **The test suite never touches real infrastructure (incident 2026-11-19).** `lab.cli`'s callback
  loads `<repo>/.env`, so in-process CLI tests used to pull the developer's real R2 settings into the
  pytest process and later tests uploaded 1,028 objects (job bundles carrying the checkout's
  untracked files) to the real bucket; three tests listed the live Vast account. CI never saw it —
  it has no `.env`. `tests/conftest.py` now scrubs `LAB_R2_*`/DO/`GOOGLE_*` settings, sets
  `LAB_DOTENV=0` (the loader's off switch, inherited by subprocess CLI tests) and refuses to build
  real R2, DigitalOcean or Vast clients. A test that must talk to a real service is marked
  `live_cloud` and skipped unless `LAB_TEST_LIVE=1`. Use real-shaped job ids
  (`YYYYMMDD-HHMMSS-xxxxxx`) in tests: a fake id can't be parsed out of a cluster name, which made
  results depend on the checkout directory's name.
- **`deploy/scheduler/deploy.sh`'s `lab` calls are pinned** by `tests/test_deploy_cli_contract.py`:
  the deploy harness simulates `uv run lab`, so it cannot notice a lab change that breaks a command
  line the deploy runs (a zero-duration refusal would have aborted every real deploy).
- **Secrets** never in repo/manifest/logs (FR-J1); manifests record URIs, not keys. Machine-local
  settings (GCP project + service-account key **path**, R2 endpoint/bucket) go in a git-ignored
  `.env` at the repo root, loaded by `lab.env.load_lab_env` at CLI/MCP startup; the committed
  `.env.example` is placeholders-only. Real env wins over the file; blank means unset.
