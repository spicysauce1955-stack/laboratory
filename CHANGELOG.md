# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning is 0.x — PATCH never
breaks the surface in [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md); MINOR may, and says so
with a **BREAKING** entry and an upgrade note.

## Unreleased

### Added

- **Fleet loop capacity: `LAB_FLEET_IO_WORKERS`, machine-wide Vast pacing, a load harness**
  (D=64 programme, Task 4). `LAB_FLEET_IO_WORKERS` (1-64; unset or blank: 8, `R2_IO_WORKERS`)
  sets how many R2 calls a loop makes at once -- the tick's reads and assignment rewrite, the
  live pass pool and the R2 clients' connection pools; a bad value ends the run `fleet loop
  never started` naming the variable. Vast calls are now 2 s apart across processes on this
  machine: the fleet loops, the backend's dead-loop cleanup rounds, `lab fleet watch` run here
  and `lab reconcile`'s Vast pass all take turns on `~/.lab/fleet/vast_pace.lock`
  (`LAB_FLEET_VAST_PACE_FILE`) -- an `fcntl.flock` held for the call and the last call's end
  time; a pace file that cannot be used never fails a call. The watcher on its droplet is
  another machine and is not paced against the laptop. New `scripts/fleet_load_harness.py`
  runs the real loop against real R2 (under `fleet/_harness/<id>/`, deleted after) with
  `fake_vast` and simulated workers, and prints tick, hand-off, live pass and up/down latency
  percentiles. Guide: `docs/guides/fleet.md` (Large fleets and loops side by side).

- **powchain: per-epoch stat lines, and the live log keeps payloads.** In rotate mode every
  task appends one `stat` line per epoch (exact tries, kernel rows, owners resolved/written,
  owners skipped as solved with `[b, i, j]` samples and an exact count) to `LAB_LIVE_OUT`;
  `stat_every` thins them; `result.json` gains `solved_matches` (checked by `verify.py`),
  `gpu.json` gains `rows_total`/`owners_total`/`owners_solved_total`. Chain mode and static
  runs are byte-identical. To make the lines readable after the run, `live/log.jsonl` call
  lines now carry `payloads` (aligned with `ids`, each <= 4,096 bytes); a line without the
  field (an older lab's) still reads, and no reader needs it. Guide: `docs/guides/fleet.md`. `scripts/powchain_report.py` leaves `stat` lines out of
  the verdict table and of messages per solution (it counts them on their own line), where a log
  has `payloads`. A task stops its per-epoch stat lines at 750 lines written (hits keep a
  250-line reserve) and sends the rest as one line, so stat lines cannot push hits past the
  1,000-line budget.
- **Vast unverified hosts: `lab sweep --embarrassingly-parallel --vast-unverified`** (CLI and MCP
  `vast_unverified`; off by default). Every Vast query names `verified=any`: +62 % single-GPU
  offers on our models (measured 2026-12-21). The rent log marks each `UNVERIFIED host` so
  their boot and dead-launch rates can be measured. Guide: `docs/guides/fleet.md`.
- **Fleet host memo (`lab.fleet.hostmemo`):** a host provably still booting >= 500 s after
  its rental (a status read that late; a late ready alone proves nothing), or a dead launch
  whose status reads worked, is remembered for 24 h, and an offer answered `410 Gone` for
  30 min, in a user-global memo (`~/.lab/fleet/host_memo.json`; `LAB_FLEET_HOST_MEMO_FILE`,
  `LAB_FLEET_HOST_MEMO=0`). Fixed mode ranks such offers after every unmarked one; optimise
  mode only among equal prices. Advisory: it orders and never removes. Nothing marked =
  decisions byte-identical. `DeadHostMemo` gained a TTL and a key cap per key kind.

- **Vast interruptible (bid) fleet rentals: `lab sweep --embarrassingly-parallel
  --vast-interruptible`** (CLI and MCP `vast_interruptible`; off by default). Bids `min_bid x
  1.10` where bid + storage is at most 0.85 x the on-demand price; an outbid machine (listed
  stopped) is destroyed with no strike and its task handed out again, not counted as an
  attempt. Vast offers now carry `inet_down`/`inet_up`/`disk_bw`, logged with every rent. New
  read-only `scripts/vast_supply_filters.py` (what each search filter costs in supply) and
  `scripts/vast_boot_join.py` (past boot times against host speeds). The spec and state carry
  new fields that only the run's own loop reads; the fleet watcher reads `spec.json`'s timestamp
  and the loop heartbeat, not their bodies, so it needs no upgrade for this. Guide:
  `docs/guides/fleet.md`.

- **Live fleet tasks: `lab sweep --referee FILE.py:FUNC [--live-poll-s N]`** (CLI and MCP).
  Running tasks send messages up (`LAB_LIVE_OUT`, an outbox per attempt in R2) to a pure referee
  function in the laptop's fleet loop, which publishes a shared `public` value back down
  (`LAB_LIVE_IN`, versioned, polled). New module `lab.fleet.live`; `lab status` / the manifest
  carry a `live` block with up/down/pass latencies on R2's clock; `live/state.json` and
  `live/log.jsonl` make a restart exact. A referee's `done` ends the run `succeeded` with
  `goal reached: ...` (every machine destroyed at once); every task verified without it ends
  `failed` with `goal not reached: ...`. Static runs are byte-identical. **Upgrade the laptop and
  the fleet watcher together** (the spec carries a new field). `scripts/fleet_eval.py` reads the
  two new end reasons; `scripts/powchain_report.py` turns a run's files into the report tables;
  `experiments/powchain` is the first user. Guide: `docs/guides/fleet.md`, Live tasks.
- **Vast fleets: `lab sweep --embarrassingly-parallel`** (new `fleet` extra: vastai-sdk + boto3).
  Every (grid cell, seed) of a sweep becomes a task of **one** run under a hard `--budget`
  (required). A detached laptop-side loop rents Vast machines **directly** (no SkyPilot), hands
  each one task at a time through R2, checks every result (`--verifier file.py:func`, run on the
  laptop) and destroys everything at the budget, the end or a `lab cancel`. Fixed fleets take
  `--accelerators M --machines N`; per-task `--timeout`, per-machine `--disk-size`, `--image`,
  `--uv-project`, `--work-key`, `--cycles-metric`. Flags that mean nothing here (`--price-cap`,
  `--region`, `--spot`, `--shard-size`, …) are refused, never dropped. The run is an ordinary
  job: `lab status` carries a `fleet` block (tasks verified/total, `spent_usd`,
  `committed_usd`, `machines_live`) and a live run's `estimated_running_usd` is its spend;
  `lab wait`, `lab list`, `lab logs` (the decision log), `lab cancel` and `lab fetch` work on it.
  Machines bound their own lives (a deadline the loop rewrites every tick, and a dead-man on the
  loop's heartbeat: about 10 minutes after the laptop stops), and only ever see and destroy this
  run's own rentals. `lab doctor --cloud fleet` checks the extra, the Vast key and R2. Guide:
  `docs/guides/vast-fleet.md`.
- **`--optimize` / `--max-machines N`**: the loop decides the fleet live -- it measures each
  model's $/cycle, rents by whichever of time or money binds, hands tasks out by predicted end,
  backs up the tail, and releases what no longer pays -- within the same budget. Every decision
  and the figures it used are in `fleet_decisions.jsonl`.
- **Fleet rate priors**: each fleet run records its measured per-model rates in
  `~/.lab/fleet/rates.jsonl` (`LAB_FLEET_PRIORS_FILE`; `LAB_FLEET_PRIORS=0` off), and an
  `--optimize` run of the same workload uses them only to choose which models its opening and
  exploration try first (seed it with `python -m lab.fleet.priors backfill RUN_DIR ...`).
- `lab reconcile` protects a running fleet run's machines while its loop is alive, finalizes a
  dead loop's run through the same anchored destroy round, and lists a run whose loop pid was
  never recorded under `fleet_unrecorded` (never destroyed).

### Fixed

- **A fleet loop that cannot build its clients ends its run `never started` again.** Its
  refusal built a `FleetLoop` with no store, which since the malformed-status hook crashed on
  `store.on_malformed_status`; the run then stayed active until the backend's cleanup read it
  as a dead loop.
- **Salad fleets rent their size in one search, and a machine's first task no longer waits for
  the next tick (all providers).** A Salad search offered at most 4 machines of a class, a
  search every 120 s at most, so live run `20261221-180908-dacfb4` (32 x RTX 5080 at batch,
  46-82 available) spent 14.5 of its 18 minutes renting. A class now offers half its
  availability estimate, rounded up, up to 32 a search (`ESTIMATE_SHARE`,
  `MAX_OFFERS_PER_CLASS`; estimate still read at most once per class per 300 s), and a group the
  loop created, never seen placed, with every instance still `allocating` 180 s after its create
  -- how a create fails for capacity on Salad, which answers 201 whatever the supply -- holds
  its class (no offer, no create, no boot upload) while such a group is listed and for 600 s
  after (`ALLOCATE_STALL_S`, `CLASS_HOLD_S`); a reallocated, preparing or ended group never
  does. A provider may refuse a rent before the loop uploads its boot script (`precheck`). Salad calls
  are spaced 0.30 s (was 0.25 s, exactly Salad's 240/min), and groups are created with
  `container.image_caching: true`. Between ticks the loop's 5 s result poll now also reads the
  status of each machine still booting and hands one that reads ready its first task at once (a
  hand-off tick): all 110 first assignments of the earlier live runs were made on a 30 s tick,
  half a tick late on average. Workers report their boot timeline (`MachineStatus.boot`:
  container start, worker start, GPU read, assignment, bundle, uv, `uv sync`), which the loop
  logs once per machine (`boot of m03 on Salad: seen ready ... s after its rent: ...`). A worker on
  a box with no curl or wget (the CUDA base images) fetches uv's release tarball at once instead
  of first running the official installer, which needs one of them (uv: 8-11 s -> about 3 s);
  both ways install uv 0.11.8 (`UV_VERSION`), and the tarball must match astral's sha256 for it,
  pinned in the worker. A machine status that does not parse is now logged once per machine.
  Live: 8 x RTX 5080 at Salad batch rented in the first tick (`20261221-190516-18c2fe`). The
  worker is uploaded from the laptop at submit, so loop and worker match; an older loop cannot
  read the new status field (do not downgrade the lab under a running fleet run).
- **A stopped Vast rental no longer blinds reconcile and SkyPilot teardown checks.**
  `list_vast_instances` used the SDK's `show_instances`, which computes `time.time() -
  start_date` per row and raises on any stopped rental (an outbid interruptible one has a null
  `start_date`): `lab reconcile`'s Vast pass went blind and every `confirm_no_rental` read
  false. It now pages the v1 listing (`lab.fleet.vast.all_instance_rows`, shared with the fleet
  loop). An interruptible machine is preempted only on `cur_state == "stopped"`; a container
  that exited on a running contract is a crash and takes the normal path. A taken bid keeps
  the machine's on-demand offer as the fallback. The two Vast scripts use the loop's
  one-attempt client and never print an error's text (it can carry the `api_key` URL), and
  reconcile's Vast pass and SkyPilot's Vast-direct teardown redact theirs; that listing's pages
  are 2 s apart. A dead launch whose status read failed strikes nothing (it may have come up
  unseen).
- **A fixed fleet larger than `--max-machines` now reaches `--machines`.** Fixed mode capped its
  live machines at `--max-machines` (default 20, an optimise-mode ceiling the confirm prompt
  never mentioned), so live run `20261221-172815-265d20` (`--machines 30` over Vast, RunPod and
  Salad) held 20 for good: Salad's 4 + Vast's 16 filled the cap on the first tick, RunPod's
  dearer card never came up, and later searches' fresh Salad copies were never rented. The cap is
  now `max(--max-machines, --machines)` in fixed mode: a fleet within it decides exactly as
  before (fixed-mode pins unchanged), and a bigger one tops up -- on Salad by up to 4 a search.
  RunPod's search line now names each card's stock and price.
- **Salad fleet machines boot on an image with no curl, wget or python3** (e.g.
  `nvidia/cuda:12.8.1-base-ubuntu24.04`). The container command fetched its boot script with
  curl, wget or python3 only, so on that image it retried for ever and no worker started (the
  first live Salad run, 2026-12-21). When curl and wget fail and the image has **no python3**,
  it now apt-gets `python3` and `ca-certificates` (once; each apt-get bounded by `timeout 300`,
  so a hung mirror or held dpkg lock cannot stall the box silently; a failed install is logged
  as `apt-get failed (not root? ...)` and retried the next round), then fetches with python3. An
  image that has python3 never installs anything: a failed fetch there (a 403, an expired URL, R2
  down) is only retried. The pre-signed URL is a command element of its own, so the script no
  longer shares Salad's 1,000-byte element limit with it. Verified with
  one small live Salad run (`20261221-162131-84dc16`, RTX 4080 at low priority: goal reached in
  759 s, $0.12 by the loop's accounting, destroy confirmed); the guide's Salad section now says
  what that run measured and what is still provisional (restart policy, billing tail).

- **The on-box backstop now really ends a Vast rental.** At wall + margin (and at the boot
  watchdog's deadline) a SkyPilot box ran `poweroff`, which was measured to do nothing on a Vast
  box (no systemd, no `CAP_SYS_BOOT`; the rental kept billing). It now first `DELETE`s its own
  instance through Vast's per-instance API with the key Vast gives the box, and counts that done
  only on Vast's own answer (200 `success: true`, or 404 `no_such_instance`); GCP and DO are
  unchanged. **A Vast job that reaches its cap now has 600 s after the cap** for its outputs to
  be collected before the box deletes itself.
- **A SkyPilot job uploads the code as it was at submit, not the live tree at launch.** SkyPilot
  syncs the workdir only once provisioning finishes, so edits made after `lab submit` used to
  reach a job still provisioning. The submit now freezes a copy outside the work tree
  (`~/.lab/workdirs/`, `LAB_WORKDIRS_DIR`) and checks it against the manifest's commit + diff; a
  tree that changes mid-submit, or cannot be rebuilt from its own git record, is refused with
  nothing rented. A relative `LAB_WORKDIRS_DIR` is resolved where the submit runs. See
  `docs/guides/provenance-and-timeouts.md`.
- A SkyPilot job that fails before its supervisor starts records teardown `succeeded` (nothing
  launched) with its `failed` status, so `lab wait` no longer exits 6 for a job that never
  rented anything.
- Skill: two new rows in `Corrections — things that are no longer true` (the Vast backstop, and
  code frozen at submit).

## v0.15.1 — 2026-12-08

### Fixed

- **OpenShift: git checkouts on a volume that shows one fixed owner.** On such a volume (an EFS
  access point: files read as uid 1076 while OpenShift runs the pod as its namespace's uid) git
  refused the checkouts uv keeps in its cache on the volume as "dubious ownership". The
  controller's default install -- the lab's own `git+https` tag -- crash-looped, and a job whose
  project pins a git dependency (every consumer pins the lab so) failed its setup `uv sync`. The
  controller's command and every job pod now write `$HOME/.gitconfig` trusting the volume's
  repositories (`safe.directory = *`) before uv runs. A file, since git drops `-c` and
  `GIT_CONFIG_COUNT` settings for the `git clone --local` uv runs; the global one, never
  `GIT_CONFIG_SYSTEM`, so an image's own `/etc/gitconfig` (a mirror, a proxy) still applies.
  **Re-run `lab openshift setup`** to pick it up: it renders both the controller's command and
  the job pods' wrapper. Found rolling the sandbox's controller forward to v0.15.0 (it stayed
  down until re-deployed with `--lab-wheel`). Checked there live (an EFS access point): a job
  with a git dependency no pod had fetched failed setup with git's `dubious ownership` before
  the fix and succeeded after it, and the controller installed from its GitHub tag.

## v0.15.0 — 2026-12-08

- **Workloads (OpenShift):** `lab workload create/append/status/items/manifest/seal/list/wait` — one
  ID for a growing set of work items, replay-safe appends, and worker jobs that run the items
  through the `lab.workload` SDK, inside the GPU windows and caps.
  - **Operator controls and results on the laptop:** `lab workload pause|resume|cancel WORKLOAD_ID`,
    `retry WORKLOAD_ID [--items KEY ...]` and `results WORKLOAD_ID [--to DIR] [--limit N]
    [--cursor C]`, with the matching MCP tools (`workload_pause`/`resume`/`cancel`/`retry`/
    `results`; `workload_results` pages 100 at a time). `results` lists each accepted result
    (key, group, params, accepted attempt, `result_sha256` -- the sha256 of its `result.json`
    -- and its file count); `--to` fetches `result.json` (checked against `result_sha256`, kept
    in `DIR/<group>/<param_id>/`), then each file it lists to `DIR/<group>/<param_id>/<name>`,
    checks its sha256 and exits 1 naming any that does not match (never kept under its name),
    skips identical files already there and never overwrites one that differs. The manifest's
    items gain `result` (`{attempt, result_sha256, files}` of the accepted attempt, else `null`).
    **The controller keeps one digest per result, never a file list** (`completion_claimed` and
    `accepted` carry `result_sha256` and `files`, a count): a file list per result made its
    memory grow with items x files. The 10,000-file limit holds on every path that accepts a
    result (a lease expiry, a late result), not only `complete`. The controller serves an
    accepted result's files (its `result.json` included) at
    `GET /v1/workloads/<wid>/files/items/<item>/attempts/<n>/committed/<name>` -- only when `n`
    is the item's accepted attempt and the resolved file stays inside that `committed/`; any
    other path is the same 404.
  - **`results --to` fetches 8 results at once** (`LAB_OCP_FETCH_CONCURRENCY`, 1 to 32; `1` is
    one at a time; anything else is refused before any fetch). One at a time ran at ~0.6
    results/s over the port-forward tunnel (a tunnel per request, ~0.8 s each, at least two
    requests a result): 2,314 results took ~62 minutes live, for a workload that computed in
    ~15. Every result's folder is still checked before any fetch, and each result still walks
    its chain of checks in order. Results whose folders differ only in case (`LR/p`, `lr/p`:
    one folder on macOS) are fetched one after the other, so the second is refused as before,
    never mixed with the first. The first failure, or a Ctrl-C, starts no further result and
    stops those under way before their next request; the error is the earliest failed
    result's, of its own kind, with a count of the others.
  - **A lease lasts 300 s, and so does the grace after a controller restart** (was 120 s):
    a controller outage of up to 5 minutes no longer ends every worker. The SDK retries for the
    same 300 s before a claim names the lease. A lease whose worker job is confirmed gone
    expires at the next tick instead (through the normal expiry: a committed result is still
    accepted), so recovery from a lost pod stays fast -- including in the first tick after a
    restart.
  - **A lost attempt's fence holds for the verification grace** (P2-R25): an item whose lease
    ran out with nothing accepted keeps its group fenced until 120 s after the loss (the
    ledger's time, so a controller restart or the worker dropped from the controller's view
    changes nothing), even when the worker job is gone sooner. A gone worker's commit that the
    volume showed up to a minute late used to be thrown away -- the fence cleared, its check
    found nothing and the item ran again (on its last attempt: `failed`, a valid result on
    disk). Now the check runs after the grace and accepts it as the attempt that made it.
  - **A paused or finished workload stops every worker holding no item at the next tick**,
    started or not (its claims already answer stop); a worker still running an item is told to
    stop on its heartbeat and is stopped once it has released. A caught-up open workload keeps
    its idle workers (an append reaches them), and a cancel keeps its own two-minute rule.
  - **An item-adding `append` no longer clears `blocked`** (P2-R22): it keeps the run of
    workers that failed before claiming and only makes the next probe due at once -- one worker,
    not one per free slot, so a stream of appends to a workload whose workers can never start
    no longer buys a doomed worker per slot each time. A worker's first claim, `resume` and
    `retry` still clear it.
  - **An accepted item's checkpoint is deleted** (`checkpoint/`, `checkpoint.prev/`,
    `checkpoint.staging/`), as the design says: by the controller's tick, outside the
    workload's lock, at most 5 s a tick (the rest next tick), and only once no worker of the
    item can still write there (no lease, no fence). A removal that fails is said in the tick's
    errors and retried. Before, they stayed on the volume for good.
  - **Result verification is bounded and done once per result**: `complete` and the tick
    share verdicts by `(workload, item, attempt, result_sha256)` -- a resent `complete`, or a
    tick while a `complete` is hashing, waits for or reuses that verdict instead of hashing
    again. **One verification deadline per controller tick** (P2-R26): the workload pass
    starts checks for at most 5 s in all (`VERIFY_BUDGET_S`), every workload's together, and
    none begins past it -- the budget no longer restarts per workload, nor runs a workload's
    first check uncut; the rest waits for the next tick, oldest first. **A result over 256 MiB
    is never hashed on an HTTP thread or the tick's** (a stat walk sizes it, nothing is read):
    `complete` answers `pending` at once and hands it to the controller's one background
    verifier thread (a bounded, deduplicated queue), and a later tick acts on its verdict -- so
    one large result can no longer stretch the tick before a window close, nor trip the
    liveness probe. A result whose check is queued or under way is never failed by the 120 s
    verification grace, which counts only a result that is not visible or does not match; one
    still unchecked 3600 s after its `complete` fails with that plain reason
    (`VERIFY_HARD_CAP_S`).
  - **`lab reconcile` attributes workload workers**: a worker Job whose `lab-workload` label
    names a workload this project created (the pointer `lab workload create` writes, or the
    user-global index entry for the workload id) is listed under the new
    `openshift_workload_workers` key and never destroyed (the controller stops workers), instead
    of `openshift_unattributed`. A worker of a workload not provably this project's is reported
    as before.
  - **SDK:** an end call (`complete`/`release`/`fail`) that went unanswered now ends the
    `items()` loop (raising `WorkloadUnavailable`) like a refused one, instead of claiming again
    -- which could hand the same open attempt back to run over its dirty `staging/`; a claim
    that records a checkpoint the volume does not show yet waits up to 60 s for it (one line
    on stderr if it never shows); and leaving `items()` with an unfinished item stops its end
    call's retries at the lease's end (the last renewal plus the lease), not a whole lease
    later, since the self-fence stops with the heartbeat.
  - **A nearly full volume stops claims**: below the free space a job needs to start (1 GiB
    plus its last checkpoint), a claim hands out no item (`reason: storage_full`; a held item
    is still handed back) and `status` says `storage_full`. **`progress` is no longer `blocked`
    while a worker still runs an item**: it stays `working`, with `waiting_reason`
    `blocked: <reason> (N workers still running)`.
  - **A lease whose result was handed in takes no more checkpoints and is told to stop**
    (P2-R24): a `checkpoint` on it is refused (409, "this item's result was already handed
    in") and its heartbeat answers `stop`, since the verification, not the worker, holds it
    from there. The SDK sends neither; a heartbeat that races a slow `complete()` is no longer
    logged as the workload asking the worker to stop.
  - **`resume` clears `blocked` whether or not the workload was paused** (it still answers
    `already: true` when it was not): pausing first to get that would stop running workers.
  - **The commands that change a workload check the controller's version** (`create`,
    `append`, `seal`, `pause`, `resume`, `cancel`, `retry`): a controller of another major
    version, or older than this client, is refused with both versions named and `lab openshift
    setup` as the fix; a newer one within the major is fine, and a version that cannot be read
    never blocks (one line on stderr). This is `append`'s only preflight: quota and schedule are
    checked at `create`. Read-only commands never check. `lab.scheduler.skew.parse_version` is
    now public, the one version parser both use.
  - New guide: [`docs/guides/workloads.md`](docs/guides/workloads.md), linked from the OpenShift
    guide. [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md) lists what a release freezes for
    workloads: the controller's `/v1/workloads` admin and worker routes, the `lab.workload` SDK's
    public names and its two result limits, and the ledger/snapshot `format`. `-m packaging`
    checks that `lab.workload` imports from the installed wheel with nothing heavy behind it.
  - **The team's acceptance test passes, in-process and live** (2,000 groups x 1,000 records,
    appends mid-run, a replayed and a lost-reply append, two planned crashes, a killed worker
    pod, a client restart from the ID alone, seal): no missing, duplicate or wrong results, no
    time over the worker cap, never two jobs in one group. `tests/test_workload_acceptance.py`
    runs it in the suite; `scripts/acceptance/workload_acceptance.py` runs it on a cluster.
    Results and findings: [`docs/superpowers/stress/2026-12-workloads-acceptance.md`](docs/superpowers/stress/2026-12-workloads-acceptance.md).

## v0.14.0 — 2026-12-07

### BREAKING (additive state) — read before upgrading

- **New job state `paused`** (OpenShift backend: outside a GPU window, checkpointed, waiting for
  the next one). It is **non-terminal**: `lab wait` lists it under `pending`. A caller that
  enumerates states must learn it; treat an unrecognised state as non-terminal.
- Additive models: `ResourceRequest.openshift`, `JobManifest.openshift` (runtime record with a
  per-segment `gpu_release` outcome; an unrecognised outcome reads as `unknown`, never
  `confirmed`) and an `openshift` block in the `lab status` view (`null` for other backends).
  Legacy manifests still load.
- Teardown and spend logic keys on `has_paid_teardown` / `is_unbilled`: an OpenShift job is never
  flagged `teardown_unconfirmed` and is not counted as a paid machine.

### Changed

- **OpenShift: a job's `uv run` agrees with the setup sync's dependency groups (S-8).** The
  segment's command now runs with `UV_NO_DEFAULT_GROUPS=true` (the job command can override it, see
  below), so it no longer uninstalls and reinstalls the dev group the setup sync excluded on every
  segment.
  Behaviour change: dev-group packages are not available to a job's `uv run`. The sharpest case:
  a project that has `laboratory` only in a dependency group used to get `lab.*` through that
  per-segment reinstall, and now hits `ImportError` inside a GPU window -- move it to the
  project's dependencies. For any other dev-group package, move it too, or ask for the groups in
  the job command (an OpenShift job's env carries only `LAB_SEED`/`LAB_RUN_ID`, and `lab submit`
  has no `--env`): `-c 'UV_NO_DEFAULT_GROUPS=false uv run ...'` (the values are `true`/`false`, the only ones every uv accepts)
  or `-c 'uv run --group dev ...'`.

### Added

- **OpenShift GPU-window backend** (`--backend openshift`, `pip install "laboratory[openshift]"`):
  jobs run only inside daily windows, checkpoint and `paused` at the close, resume at the next.
  New commands: `lab openshift setup | window set | window show | gc | controller`, `lab doctor
  --cloud openshift` (`ocp_*` checks); new flags on submit/sweep `--mount`, `--secret-env`,
  `--expires`, on `lab fetch` `--include-checkpoints`. Experiment helpers
  `lab.experiment.checkpoint_dir/stop_requested/is_resume/exit_paused`. `lab reconcile` gains an
  ownership-proved OpenShift pass (`openshift_*` keys). `lab wait` summaries carry
  `gpu_release_problems` for openshift jobs. Settings `LAB_OCP_*`. Guide:
  `docs/guides/openshift-backend.md`.
- `experiments/example_checkpoint.py` (contract fixture) and `tests/live/test_openshift_live.py`
  (`live_cloud`; the conftest opts only marked tests out of the real-Kubernetes-client refusal).
- **Upgrade note:** keep the in-cluster controller at the laptop's lab version (re-run `lab
  openshift setup`): an older one silently drops `OcpJobSpec.env` (`LAB_SEED`).
- **Controller tick telemetry** (for the stress runs): `/healthz` gains `last_tick_duration_s`
  (seconds the last tick took, a failed one included; `null` before the first),
  `max_tick_duration_s` (the most since the pod started) and `peak_rss_bytes` (the process's peak
  resident memory; absent where Python's `resource` module is not available). All three are in
  memory: a restarted controller starts again from none. The controller's pod log gains a
  `{"event": "slow_tick", "duration_s": ...}` line for a tick over half the 30 s interval (failed
  or not), and a `tick_failed` line now carries the failed tick's `duration_s`.
- **`/healthz` reports the bounded per-tick budgets (S-5):** `last_tick_workspace_s` (seconds the
  last tick spent removing finished jobs' workspaces, at most 10 s) and `last_tick_release_wait_s`
  (seconds slept waiting for first-released pods to go, at most 20 s shared; the DELETEs and pod
  listings are the tick's own work, not in it) -- additive, 3 decimals, `null` before the first
  tick -- and `max_tick_net_s`, the most a tick took net of both since the pod started
  (in memory, like `max_tick_duration_s`). The `slow_tick` log line carries the first two as
  `workspace_s` / `release_wait_s`. The stress runner's P5 judges the tick net of both (an older controller without the fields is
  judged gross) and reports gross and net.

### Fixed (final review, before release)

- **`lab openshift window set`, `window show` and `gc` report a refused API call, not a
  traceback.** A `KubeError` (RBAC, a quota, an admission hook) is the structured error `setup`
  already gives: `{"error": ...}` on stdout, one `error:` line on stderr, exit 2.
- **`lab openshift setup` re-run keeps an existing claim under a storage quota.** Quota admission
  runs before the AlreadyExists check, so creating the existing `lab-data` claim (or a token
  Secret under a `count/secrets` quota) answered 403, not 409, and setup died with a traceback
  unless `--size` matched the original. A refused create now looks the object up: if it exists it
  is kept (the size/class mismatch warning still applies); a 403 on an object that is absent still
  fails. A `KubeError` out of setup is now exit 2 with one `error:` line on stderr, not a traceback.
- **`lab openshift gc` deletes only what is provably this project's and already fetched.** It used
  to delete every finished job in the namespace, other projects' and unfetched results included.
  Now a job is deleted only when its spec's runs-dir hash is this `runs/`'s and its outputs were
  fetched here after it ended and its pods were confirmed gone (`OpenShiftRuntime.
  outputs_fetched_at`); the rest is reported under
  `other_projects` / `unattributed` / `unfetched`. `GET /v1/jobs` items gain `runs_dir_hash` and
  `project`; `DELETE /v1/jobs/{id}` is refused (409) while a finished job's GPU release is
  unconfirmed.
- **`ocp_quota` no longer refuses a submit because GPUs are in use right now.** Only a request over
  an applicable quota's hard limit fails; one over what is free now warns ("the job will wait").
  `ocp_gpu` skips when a matching node reports capacity 0 (a restarting device plugin).
- **The controller cannot stall silently.** Every Kubernetes call it makes carries a request
  timeout; `/healthz` turns 503 when no tick has completed for ten intervals and the Deployment
  gained a liveness probe (5 minutes of tolerance) plus a startup probe; `lab doctor` warns after
  three missed ticks (and, once `/healthz` is 503 and the pod NotReady, still says since when it
  has not ticked) and `lab status` shows `controller_last_tick_at`. A segment is started with
  the clock read again just before the create: a tick slowed past the minimum slice starts
  nothing, and the Job's deadline counts from that fresh time, never past `close - grace`.
- **A job's commands go to the cluster it was submitted to.** `submit` records the kubeconfig
  context and API host (`OpenShiftRuntime.context` / `api_host`); `status`, `logs`, `metrics`,
  `fetch` and `cancel` use them and refuse when the kubeconfig no longer reaches that cluster,
  instead of acting on whatever the machine-global current context points at (a cancel on the
  wrong cluster used to read "confirmed"). `LAB_OCP_CONTEXT` naming a context that points at the
  recorded host is accepted. Older manifests keep the old behaviour.
- **Cancelling a job that ignores SIGTERM no longer leaves a permanent `unknown` release.** A pod
  still inside its grace after the cancel's 60 s wait is recorded `in_progress` (new
  `GpuRelease` outcome, with `expected_by` = cancel + the schedule's grace + 60 s) and is no
  problem until then; status/wait reads of the cancelled job refresh it from the controller's
  record until it is confirmed (or the controller's own verdict stands), asking at most once a
  minute (once every ten after the allowance: `OpenShiftRuntime.releases_checked_at`).
- **A terminal read between the controller's two saves is repaired** (live: 1 job in a 12-job
  sweep kept `gpu_release: []` and an unmarked fetch forever). The controller saves a job's end
  before it deletes the segment Job and records the release; a read in between now records that
  segment's release `in_progress`, and later status/wait reads take the controller's verdict and,
  once released, download the outputs again and mark them fetched (also for any finished job
  left unmarked), at most once per quiet window. Such a re-fetch says first on stderr how many
  files it pulls, how big, and how many are new or changed since the first copy (above 200 MiB it
  only says to run `lab fetch`), and says so when it brings a `.lab_success` whose absence failed
  the job (the recorded state is not changed). `lab wait`'s closing read settles such a release
  too, so a multi-job wait never reports it "not confirmed" after the controller confirmed it.
- **A segment Job the cluster refuses to create is no longer retried silently.** The refusal is the
  job's `waiting_reason` at once; a definitive one (an admission webhook, RBAC, an invalid object)
  on four consecutive ticks fails the job with it; a 5xx, no answer, throttling or a full quota
  keeps retrying with the reason shown.
- **The controller serves a job's metrics in pages** (at most 5000 points by default, 20000 at
  most) streamed from the file, instead of the whole file in memory (a large `metrics.jsonl` could
  take the 512 MiB controller down). Pages follow a file offset, exact even when a resumed run logs
  steps again; the laptop pages transparently and `lab metrics` is unchanged.
- **GPU pods are sized for their GPUs.** With no `--cpus`/`--memory` a GPU segment pod asks for 4
  CPUs and 16 GiB per GPU (requests = limits; was 1 CPU / 2 GiB, which a CPU-only job keeps), and
  `submit` names the defaults once on stderr. `ocp_quota` checks the pod's real request and fails a
  CPU or memory request over a quota's hard limit (it would otherwise wait forever), and a
  `count/jobs.batch` / `count/pods` quota of 0 (every slot in use now only warns).
- `LAB_OCP_IMAGE` defaults to `ghcr.io/astral-sh/uv:python3.12-bookworm` **pinned to a digest**
  (the one the sandbox ran), so an upstream re-tag cannot change jobs' environment.
- **`lab reconcile` no longer alarms on finished segment Jobs.** A provably-ours, *finished* Job
  of a terminal job with no Pending/Running pod (awaiting its TTL) is listed under the new
  `openshift_leftovers`,
  cleaned by `--apply` (after the confirmation), and does not make a dry run exit 3.
- **An OOM-killed segment reads "out of memory", not "pod lost".** The controller reads the pod's
  terminated reason (`OOMKilled`: "out of memory: segment N was OOM-killed at its <limit> memory
  limit -- raise --memory", exit 137; any other reason is named in `pod lost: failed (<reason>,
  exit <code>)`), and where only the entrypoint is killed the wrapper's record carries
  `oom_killed` from the cgroup's own counter. A window close or cancel still pauses as before.
- **Windows too short to start anything are called out.** `lab openshift window set` warns (stderr
  and a `warnings` list) for every range shorter than the minimum slice (grace + 10 min), and
  `ocp_schedule` warns when no window in the next 7 days is long enough (live: a 7-minute window
  with a 60 s grace was accepted silently and never ran a job).
- **GPU jobs can start with kubernetes 37** (live, CRITICAL). The controller installs
  `laboratory[openshift]` unlocked, so it got `kubernetes` 37.0.3, which validates every call
  client-side and refused every GPU segment Job (`nvidia.com/gpu` was an int; quantities are now
  strings): GPU jobs sat `queued` with "cannot create the segment Job (retrying): no answer:
  ValidationError" until they expired, while the lock's 36 let every test pass. A request the
  client refuses to send is now definitive, not "no answer": "cannot create the segment Job: the
  request was invalid: <first problem>", and the job fails on the fourth consecutive tick (a 2xx
  reply the client cannot read is not that: it reads "the server's reply could not be read: ..."
  and stays "no answer", retried). The service-proxy transport (`LAB_OCP_TRANSPORT=proxy`) works
  on 37 too (it raised `TypeError`).
  The lock moves to kubernetes 37 (with pydantic 2.14) and a test sends every body the lab builds
  through the installed client's own validation.
- **The controller never sends its Kubernetes API calls to the egress proxy.** With
  `LAB_OCP_HTTPS_PROXY` set, the controller's pod has `HTTPS_PROXY`, which the `kubernetes` client
  (36 and 37) reads from the environment; in-cluster it dials the API server's service IP, which
  no `NO_PROXY` entry matched, so every call went to the proxy (which typically cannot reach it:
  every call "no answer", no job ever started). The in-cluster client now never uses a proxy; the
  controller's `uv tool install` and the laptop's own proxy settings (environment, a
  kubeconfig's `proxy-url`) are unchanged. The pods' `NO_PROXY` also names
  `kubernetes.default.svc` and `kubernetes.default`.
- **`--expires` also ends a job whose segment never got a running pod** (live). Expiry was
  checked only for a job with no segment, so a segment Job whose pod a quota refused (or that could
  not be scheduled, or whose image would not pull) stayed `running` past `--expires`, holding its
  GPU-cap slot until the Job's deadline (close - grace). Past the expiry such a segment -- no pod,
  or every pod still Pending -- is now stopped and the job failed "expired before finishing"; a
  segment that has run still finishes its slice. `gpu_seconds` counts from each segment's
  container start, so such a wait books no GPU time.
- **A controller whose every tick fails no longer looks healthy** (live). Behind an egress proxy
  that refused the API server every tick failed to read its schedule ("schedule unreadable:
  nothing started or stopped this tick: ... Unable to connect to proxy") and still completed, so
  `last_tick_at` stayed fresh, `/healthz` answered 200 and `ocp_controller` said ok. The controller
  now counts ticks in a row that hit a tick-wide failure (schedule or cancel list unreadable, its
  Jobs unlistable; never one job's error) and keeps the last one's error, masked and cut to 300
  characters: `/healthz` gains `consecutive_failed_ticks` and `last_tick_error` and stays 200 for
  them (a restart cannot fix an outside fault; only a stale tick is a 503), and a job's record
  carries them as `controller_consecutive_failed_ticks` / `controller_last_tick_error`. From three
  failed ticks `lab doctor`'s `ocp_controller` warns with the error and a hint (the egress proxy
  when the error is a failed proxy connection -- "Unable to connect to proxy", `ProxyError`,
  "Tunnel connection failed", not merely the word -- `lab openshift window show / window set`
  when the schedule could not be read or parsed, else `kubectl logs deploy/lab-controller`), and
  `lab status` of a live job adds `controller_problem` to its `openshift` block and says so once
  on stderr. The laptop masks the controller's error again (and cuts it to 300 characters) before
  it prints or stores it, whatever the controller did.
- **The `openshift` extra is bounded: `kubernetes>=29,<38`.** The controller's environment is
  resolved unlocked; an untested major must not arrive there silently. Lifting the bound is a
  release task (test the new major, then raise it). `LAB_OCP_LAB_SPEC` pins the controller's whole
  install when a cluster needs more than the bound (see the guide's Setup).
- **Job pods use the image, index and proxy given at setup** (live). The controller builds every
  segment Job from `LAB_OCP_IMAGE` / `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` as read in its
  own pod, and its Deployment set none of them (only the values for its own install): behind an
  image mirror, an internal index or an egress proxy the controller came up and every job pod got
  the public image, the public index and no proxy (a job printed `HTTPS_PROXY None`), and `lab
  doctor`'s `ocp_egress` probed public PyPI instead of the configured index. `setup` now writes
  every setting the controller reads into its Deployment (`LAB_OCP_IMAGE` always, the resolved
  one; `LAB_OCP_LAB_SPEC`, `LAB_OCP_STORAGE_CLASS`; `LAB_OCP_INDEX_URL`, `LAB_OCP_HTTPS_PROXY`,
  `LAB_OCP_CHECKPOINT_TTL_DAYS` when set); a re-run updates them and removes one no longer set.
  `LAB_OCP_CHECKPOINT_TTL_DAYS`, read only from the controller pod's env where nothing put it,
  now takes effect from the laptop's settings, and `setup` refuses one that is not a number of
  days from 0 to 3650 (ten years): a larger one (`1e9`, "keep forever") made `timedelta` overflow
  when the controller started, a crash loop for every project in the namespace. The controller
  itself logs a value it cannot use (a hand-edited Deployment) and keeps the default, 7. The
  guide also says that `--lab-wheel` covers only the controller: each job's `uv sync` of a
  project pinning the lab via `git+https` needs GitHub egress, an index serving the lab's wheel,
  or the wheel vendored in the project. **Upgrade note:** re-run `lab openshift
  setup` on a cluster set up with a mirror, index or proxy. A job that took `UV_DEFAULT_INDEX`,
  `HTTPS_PROXY` or `NO_PROXY` from its `--secret-env` Secret loses them once setup renders those
  names (a pod's `env` wins over its `envFrom`, silently): declare the private index by name in
  the project and give the Secret `UV_INDEX_<NAME>_USERNAME` / `UV_INDEX_<NAME>_PASSWORD`, names
  the lab never sets -- or set the cluster up without `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY`
  (the guide's *Quotas and egress* has both recipes).
- **`ocp_egress` checks what a job really downloads, and runs on submit** (E1, measured). Each
  segment runs `uv sync --frozen`, which fetches every package from the URL `uv.lock` recorded,
  not from `LAB_OCP_INDEX_URL`: a PyPI-locked project with an empty cache and `UV_DEFAULT_INDEX`
  set to a mirror sent 136 requests to `files.pythonhosted.org` and 12 to the mirror. On a cluster
  that reaches only a package mirror, every PyPI-locked job therefore failed its setup -- in a
  window, hours after submit -- while `ocp_egress` passed (it probed the index alone). It now also
  asks the controller to probe, from inside the cluster, every host the project's `uv.lock`
  downloads from (registries, `sdist`/`wheels` URLs, `url` and `git` sources; at most 10; one
  `HEAD` of each host's root, any answer counting as reached) and fails naming each host it
  cannot reach, with both ways out: lock the project against the mirror (`[[tool.uv.index]]` with
  `default = true`, then `uv lock`), or an egress proxy. It is part of the submit preflight now
  (a pass is cached per `uv.lock`). The controller's `GET /v1/probe/egress` takes an optional,
  repeatable `host` (`scheme://host[:port]`, at most 10; anything else is a 400) and then adds
  `hosts: [{host, reachable, detail}]`; without it the reply is unchanged, and an older controller
  ignores it (the check then judges the index alone and says the lock was not checked). The guide
  (*Quotas and egress*) says how to lock against a mirror.
- **`lab openshift setup` refuses credentials in `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` /
  `LAB_OCP_LAB_SPEC`.** All three are rendered as plain environment into the controller's
  Deployment and, the first two since setup carries them (above), into every segment Job and pod,
  where anyone who can read those objects in the namespace sees them. A URL with `user@` or
  `user:password@` (an unencoded `/` in the password included) or a token-like query parameter
  (`token=`, `access_token=`, `password=`) is now refused (exit 2, nothing applied, the value never
  repeated); in `LAB_OCP_LAB_SPEC` only a URL's authority counts (PEP 508's ` @ ` and a git `@ref`
  are fine), and a private lab repo goes through `--lab-wheel`; a job's credentials belong in a Secret passed with
  `--secret-env` (the guide's *Quotas and egress* has the recipe that works beside setup's index).
  **Upgrade note:** a namespace set up with such a value keeps it until setup is re-run, and the
  re-run refuses it: move the credential to a Secret first.
- **`lab openshift setup` says why the controller is not ready, and exits 5** (F18). It used to
  wait a silent 5 minutes, print `"controller": "not ready"` with one generic line, and exit 0. It
  now watches the controller's pod while it waits (read-only: the Deployment, its pods and their
  log, the `lab-data` claim and its Events) and stops at once when the cluster says waiting will
  not help -- an image that cannot be pulled or a container that cannot be created, a crash loop,
  an unschedulable pod, a claim whose provisioning failed, a pod the Deployment cannot create. Its
  JSON gains `controller_problem` (`reason`, `message`, `log_tail` -- the last 20 log lines,
  masked -- `pod_phase`, `container_state`, `exit_code`; `null` when ready), and a not-ready
  controller exits **5** with the diagnosis on stderr; the objects stay applied and setup is
  re-runnable. A pod that is merely starting is waited for to the deadline as before, and then
  reported with its phase, container state and log tail. Only the pod of the template just applied
  is judged: the controller's `laboratory/config-sha256` annotation now covers its whole pod
  template.
- **setup's early stop no longer cries wolf** (Task 27 follow-ups). Conditions that clear on
  their own -- `ErrImagePull`, `CreateContainerError`, a scheduler's `Insufficient <resource>` --
  end the wait only once seen on two reads 60 s apart, with no gap of a minute between sightings
  (a shorter break, e.g. the kubelet's retry showing `ContainerCreating`, does not restart the
  minute); the rest stay immediate. A Ready controller is never a `crash_loop`: its lifetime
  restart count made one tunnel blip on a long-lived pod read as a crash loop, exit 5, with a
  stale log. A
  `ReplicaFailure` set before this setup's apply (a quota fixed since, waiting for the
  ReplicaSet's next retry) is not judged; at the deadline it is named as possibly stale. New
  reason `volume_not_mounted`: a pod stuck in `ContainerCreating` whose own Events have said
  `FailedMount` / `FailedAttachVolume` for a minute (setup reads that pod's Events, read-only and
  bounded, only while it waits to start). Log lines are cut to a bound before they are masked
  (never a multi-MB line masked whole; the word the cut splits is dropped), and
  `container_state` is masked too.
- **A controller that cannot write its volume says so in one line.** A random OpenShift UID on
  an NFS export owned by someone else made the controller's first write fail inside `uv tool
  install` (uv's own words) or, past it, with a traceback on its first job. The container command
  now checks the volume before anything else, and the controller again at start: either prints
  `cannot write to /lab-data (<error>): the RWX volume must be writable by the pod's UID/GID 0 —
  see the guide's storage section (uid <n>, gid <g>)` as its last log line and exits non-zero
  (`lab openshift controller` exits 2 and repeats the line on stderr). Only a refusal
  (`EACCES`/`EPERM`, "Permission denied") gets that ownership advice; any other error (an NFS
  `EIO`/`ESTALE`, a read-only or full volume) reads `cannot write to /lab-data: the volume is not
  usable (<error>)`. **Upgrade note:** the controller's command changed, so re-running `setup`
  restarts the controller once.
- **An unreadable schedule no longer makes every job's record a 500** (live). With `lab-schedule`
  edited into something that does not parse (`windows: 25:99-nonsense`), the controller's
  `GET /v1/jobs/{id}` failed on computing `next_window_at`, so `lab status` of every job said "the
  OpenShift controller is unavailable ... HTTP 500" and never showed the failing ticks
  (`controller_problem`) that name the cause. A schedule that cannot be read or parsed is now
  "unknown": the record answers 200 with `next_window_at: null` and its usual fields, and
  `GET /v1/schedule` answers 200 with `schedule: null` plus an additive `schedule_error` (masked,
  at most 300 characters) instead of a 500 too. `lab openshift window show`, which reads the
  ConfigMap itself, now repeats that `schedule_error` (additive; `null` otherwise) and warns on
  stderr: a schedule the laptop reads fine is no use while the controller cannot.
- **`ocp_egress` refuses a submit only on a definitive negative** (second final review, I1). Since
  it joined the submit preflight, any failed probe -- one HEAD that took over 5 s through a
  corporate proxy, one 503 from PyPI -- refused the submit with "lock the project against the
  mirror", the only way past it being `--no-preflight`. The controller now classifies each probe
  (additive reply fields `definitive`, `kind`, `attempts`, on the index answer and on each
  `hosts` entry): definitive are a name that does not exist, a refused connection, a proxy that
  refused the tunnel (403/407), a certificate that does not verify, and, for the index only, an
  HTTP 401/403/404; everything else (a timeout, `EAI_AGAIN`, a reset, no route, a 5xx, a 429) is
  asked once more 2 s later inside a 25 s bound and, still indeterminate, only warns (not cached).
  An explicit `lab doctor` fails on one where nothing answered on both attempts -- a silent
  firewall drop -- and says so. The probe no longer follows redirects (a mirror redirecting to an
  unreachable login page used to read unreachable), a host `uv.lock` names only as a package
  `registry` (pypi.org) is reported and never blocks (a frozen sync does not download from it),
  and the remedy names the cause: a proxy's policy for a 403/407, a CA bundle for a certificate,
  a mirror readable without credentials for an index's 401/403. A newer laptop reads an older
  controller's unclassified negative as indeterminate.
- **Segment pods get a memory-backed `/dev/shm`** (second final review, I2). The container
  runtime's default is 64 MiB, on which `--accelerators H100:2` with torch DDP fails at NCCL init
  and a `DataLoader(num_workers>0)` dies with "bus error" -- and `--mount` takes only a claim, so
  a job could not fix it. Every segment pod now mounts an `emptyDir` (`medium: Memory`,
  `sizeLimit` = the pod's memory limit) at `/dev/shm`; its pages count against `--memory`.
  `--mount` refuses `/dev/shm`.
- **A segment the cluster can never run fails instead of holding its model's cap until
  `--expires`** (second final review, I4). A GPU product label no node carries (time-slicing's
  `-SHARED`, MIG, `H100-NVL`), a taint the pod does not tolerate, a LimitRange below the request,
  a quota whose hard limit is below it: the pod stayed Pending every window, counted toward its
  model's cap and, being oldest, held the head of that model's queue for up to seven days. These
  are now definitive under the existing rule (four consecutive ticks, `waiting_reason`
  meanwhile): a quota refusal whose request exceeds the quota's hard limit (on the pod or on the
  Job's own create), a quota that requires a limit the lab does not set, and a LimitRange
  refusal. The job fails with `can never start as specified -- <hint>: <the cluster's words>`.
  A scheduling refusal in which every node is rejected only for its labels or an untolerated
  taint (not a passing node condition) is held longer, because a node that fits can still
  arrive -- a pool scaled from zero growing for *another* pod's scale-up (the autoscaler gives a
  pod riding it no Event of its own), a node being replaced, a new node the GPU operator has not
  labelled yet: it must last **15 minutes of consecutive ticks**, with `waiting_reason` `no node
  can take it now; the lab gives up in N min unless one arrives -- <hint>: <the cluster's
  words>`, and any `TriggeredScaleUp` in the namespace's Events of the last 15 min (on any pod),
  an Event list that cannot be read, or a passing node condition (a joining node's not-ready
  taint) restarts the clock. It then fails with `can never start as specified (no node took it
  for 15 min) -- ...`. Capacity (`Insufficient ...`) and a quota full only now keep waiting
  (R36).
- **`LAB_OCP_POD_OVERRIDES`: what a cluster needs a pod to carry, without a code change** (second
  final review, risk list). A JSON object read by `lab openshift setup` (validated there, carried
  to the controller like the other settings) and merged into every segment Job and pod, from an
  allow-list only: `labels`/`annotations` on the Job and pod (the lab's own keys win; keys
  Kubernetes owns -- `job-name`, `controller-uid`, the `kubernetes.io/` and `k8s.io/` prefixes
  and their subdomains, except `app.kubernetes.io/` and `cluster-autoscaler.kubernetes.io/` --
  and `lab-*` are refused at setup: a pod template with another `job-name` makes the API server
  refuse every segment Job), `nodeSelector` (merged), `tolerations` and `imagePullSecrets` (appended), `priorityClassName`,
  `runtimeClassName`, `schedulerName`, and the GPU node affinity -- `gpuProductLabelValues` per
  model (time-slicing's `-SHARED` labels, MIG) or a raw `nodeAffinity`. Anything else is refused
  at setup, listing the allowed keys: the deadlines, grace, restart policy, backoff, containers,
  command, resources, env, volumes, security context and service account are never overridable.
  `ocp_gpu` reads the same mapping from the laptop's environment. Guide: *Pod overrides* (Kueue,
  time-sliced GPUs, a GPU pool's taint). A `priorityClassName`/`runtimeClassName` naming no
  class is refused at setup (a best-effort, read-only check, skipped when the cluster-scoped
  class cannot be read); a segment pod admission refuses for it (`no PriorityClass with name ...
  was found`, `RuntimeClass "..." not found`) fails its job after four ticks with a hint naming
  `LAB_OCP_POD_OVERRIDES`. A `schedulerName` nothing serves now shows `no scheduler has picked
  the pod up yet: ...` as `waiting_reason` (never failed).
- **A segment Job held by Kueue says so** (second final review, risk list). With Kueue (or
  another admission controller) managing the namespace, a segment Job is created `suspend: true`
  and has no pod: it read plain `running` with no `waiting_reason`. It now reads `the Job is
  suspended by the cluster's admission (Kueue?): set a queue label via LAB_OCP_POD_OVERRIDES` (or,
  with a `kueue.x-k8s.io/queue-name` label, that it waits for that queue) and keeps waiting like
  any waiting segment, never failed for it. The guide notes that resuming a suspended Job resets
  its deadline.
- **setup diagnoses a controller that runs, then crashes** (Task 28 review I2). `uv tool install`
  against an index it cannot reach runs tens of seconds before it exits non-zero, so most polls
  saw it running and setup waited to its deadline, then showed the log of the instance that had
  just started again. Running but not Ready after two or more non-zero exits is now a
  `crash_loop` once seen on two reads a minute apart, and its `log_tail` -- like the deadline's,
  when the container is running or restarting after a non-zero exit -- is the previous
  instance's log (the crash's), falling back to the current one's -- unless that crash ended
  (`finishedAt`) before this setup's apply: a long-lived controller with an old crash history
  that is merely not Ready now is not a `crash_loop`, and its week-old log is never shown as
  why (Task 29 re-review m-6). A hand-edited
  `LAB_OCP_CHECKPOINT_TTL_DAYS` over the 3650-day cap is now clamped to 3650 by the controller
  (it used to fall back to 7: deleting checkpoints sooner than asked).
- **Second final review, minors.** `window set`'s `segments_past_new_close` is `null` ("cannot
  say"), not `[]`, against a controller older than `active_close_at` (M1). `lab openshift gc`
  says why nothing is attributed when the controller sends no owner on any row: each
  `unattributed` entry gains a `reason`, "the controller predates ownership fields: re-run `lab
  openshift setup`" (M2). A job-scoped call refused because the kubeconfig no longer reaches the
  job's cluster raises `OcpContextError` (a `LabError`), which `lab wait` treats like an expired
  login -- no news, warned on stderr at most every 10 minutes -- instead of a traceback and exit 1,
  the "gave up on `--timeout`" code (M3). `ocp_quota` reads `limits.cpu` / `limits.memory`
  quotas too (a segment pod's requests equal its limits; a limits-only quota was never checked,
  M4). A submit resolves its kubeconfig context once and gives the same one to its preflight
  (`OpenShiftBackend.context_pin`; `lab.doctor.preflight`/`run_checks` gain `ocp_context`), so a
  machine-global context switch in between cannot check one cluster and submit to another (M9).
  `lab openshift setup` re-run without `--storage-class` takes the existing `lab-data` claim's
  class instead of refusing when the cluster default is not ReadWriteMany (M12).
  An adopted segment (its create reply lost; more reachable since every create carries a 30 s
  read timeout) takes its close and deadline from the Job it adopts -- its `LAB_WINDOW_CLOSE_AT`
  and its creation time plus `activeDeadlineSeconds` -- instead of none, so `window set` sees it,
  its release allowance is capped by the close and a TTL-deleted Job reads as its deadline, not a
  lost pod (M5). The controller's first-release waits share one budget per tick (20 s): at a
  close with many segments still saving, every delete is issued in the same tick instead of up to
  10 s apart, one after another (M6); a release cut short reads in progress and is retried.
  Documented, not changed (the guide's *Limitations*): setup is namespace-wide and the last
  writer wins (M8); a status read may download up to 200 MiB of late outputs (M7); a project
  pinning a Python other than the image's 3.12 downloads one from GitHub every segment (M11); the
  controller's `DELETE` trusts its caller about ownership (M10). The design spec gained an *As
  built* section where the build superseded it (one Job per segment, never suspended; no API
  access in the pod; the close as enforced; four-state GPU release).
- **`LAB_OCP_CA_BUNDLE_CONFIGMAP`: a TLS-intercepting proxy's CA** (second final review, risk
  list). Behind a proxy that re-signs certificates neither the controller's install nor any job's
  `uv sync` could verify one, and there was no way to give them a CA. Setup now takes the name of
  a ConfigMap whose `ca-bundle.crt` is the whole trust bundle (OpenShift's
  `inject-trusted-cabundle` label fills one in), refuses one that does not exist or is empty, and
  mounts it read-only at `/lab-ca` in the controller and every segment pod with `SSL_CERT_FILE`,
  `REQUESTS_CA_BUNDLE`, `GIT_SSL_CAINFO` and `UV_NATIVE_TLS=true`. `--mount` refuses `/lab-ca`.
  The volume is `optional`: a ConfigMap deleted after setup no longer leaves every new pod in
  `ContainerCreating` holding its GPUs with no reason. The controller reads it each tick; while
  it is missing a waiting segment's `waiting_reason`, the controller's log, `/healthz`'s additive
  `ca_bundle_missing` and `lab doctor`'s `ocp_controller` warning all say `LAB_OCP_CA_BUNDLE_CONFIGMAP
  <name> is missing`.
- **`lab wait` reads each cluster's OpenShift jobs in one request a refresh** (stress S-4). A
  refresh read every job's record over its own port-forward: 252 s for one refresh over 300 jobs,
  against the 60 s target. The controller's `GET /v1/jobs` gains `?records=1` (each row also
  carries exactly what `GET /v1/jobs/<id>` returns for that job; the default listing is
  unchanged), and each refresh makes one such listing per cluster the jobs were submitted to, then
  refreshes every job, in the same order as before, from its record through the same code as a
  status read: state, GPU releases, `waiting_reason`, the failing-ticks warning, and the finish
  (outputs first, then the terminal status). The summary, `--done-file` and manifests are what
  per-job reads give. Read job by job as before: a job missing from the listing; every job of a
  cluster whose listing fails (said once per 10 minutes; not listed again for a minute) or whose
  controller predates `records=1` (said, with the fix: re-run `lab openshift setup`); a cluster
  with a single job to read. An expired login is left to each job's read, as before. `lab status`
  is unchanged.

### Fixed (stress findings)

- **A refused delete no longer holds its model's GPU cap once nothing of it can hold a GPU**
  (S-1). A segment Job whose delete the cluster refuses (or that gets no answer for the whole
  release allowance) never confirms its release, and it kept its cap slot until the Job's TTL
  removed it -- an hour after it finished, for good if the TTL's delete was refused too -- which,
  strict oldest-first with no backfill, blocked the model's whole queue. Once that Job is
  finished (`Complete`/`Failed`) with no pod Pending or Running, the controller lets the segment
  go as after a confirmed release and the queue moves on that tick. The release stays
  `failed`/`unknown`, its detail ending `the Job is finished (<phase>) with no pod pending or
  running, so its GPUs are free`, and the `LabGpuReleaseUnconfirmed` Event still fires. A delete
  that gets no answer once (a 5xx, a timeout) -- every segment end deletes a Job -- is retried the
  next tick with no record and no alarm, as before, and now also on the release allowance's last
  tick (a single 503 there alarmed on a healthy stop) (R10); a later no-answer never downgrades a
  recorded `failed` (one Event per refusal). The controller retries every unconfirmed release
  each tick, whether its Job is still listed or gone, and a release confirms once nothing of the
  Job is left: a 404 with no pods, or -- since RBAC answers 403 even for a Job that is gone -- a
  tick whose listing succeeded without the Job and finds no pod of it, so a let-go segment's
  confirms once the TTL removes the Job. A job with one is never "settled" (read only hourly), and `lab openshift gc` is
  refused (409, naming the TTL and the remedy -- for RBAC, re-run `lab openshift setup`) until it
  confirms.
- **The controller's close deletes no longer wait behind the queue's reads** (S-3). A tick read
  every unsettled job's `state.json` and `spec.json` before its first close delete -- modelled at
  ~5 s for 500 jobs and ~19 s for 2000 on an EFS-like volume -- so the documented bound (a tick
  late, plus up to 20 s of shared release waits: 50 s) did not hold at scale. A tick at or after
  `close - grace` now reads only the jobs the segment-Job listing shows holding a live segment,
  sends their stops (the close, a cancel, an expiry, with the finishes that go with them), and
  only then reads the rest and decides over every job as before; no job is stopped twice. The
  bound stays 50 s and now holds whatever the queue's length, as long as a tick fits its 30 s
  interval: ticks run at a fixed rate and a longer one delays the next, so past ~3,000 unsettled
  jobs on the modelled volume (fewer when the preceding tick spends its workspace and
  release-wait budgets) the close tick itself starts late by the overrun. An open-window tick is
  unchanged.

## v0.13.0 — 2026-11-19

`lab.search` ships, and the whole lab went through a review, a fix round, a local stress run and a
capped cloud smoke run (DigitalOcean, GCP, Vast; $0.3 total) before this tag. Most of what follows
was found that way rather than reported from the field, and every fix carries a regression test.

### BREAKING — read before upgrading

- **`lab wait --fail-fast` exits 4 whenever any job failed or timed out**, including when every job
  had already finished by the time it looked. It used to exit 0 in that case, so a single failing
  job always read as success and multi-job exit codes depended on poll timing.
- **`lab wait` exit precedence is 3 > 6 > 4 > 1.** A confirmed leak (3) or unknown teardown (6) on a
  job that already finished now outranks giving up on `--timeout` (1); it used to be masked by it.
- **The config audit judges only the overrides the lab injects** (submit config, grid keys, sweep
  points). A `k=v` typed straight into the command is no longer audited: it cannot be told apart
  from `uv run --with scipy==1.11` or an `OMP_NUM_THREADS=1` prefix, which used to flip real
  successes to `failed` (and make `sweep-retry` re-buy them).
- **Durations must be positive and finite.** `inf`, `nan`, negatives and `0` are refused for
  `--timeout` and `--provision-timeout` on every surface, at submit, sweep and register time.
  `lab queue wait-drain --timeout 0s` still means "check once".
- **`lab logs --tail 0` prints no lines**, like `tail -n 0` (it used to print the whole log).
- **`.jsonl` artifacts are typed `table`** (was `other`), so `hits.jsonl` and `metrics.jsonl` now
  reach `lab export` bundles; the size cap still applies.
- **`lab queue list`'s `expires_at` uses ISO `T`**, as MCP always did.
- **`lab list` returns the newest 100 jobs by default** (`--limit`/`limit`, `0` for all), with
  `jobs_total`/`jobs_omitted`; `spend` still covers every job. **`lab metrics` returns the newest
  200 points per series** (`--max-points`/`max_points`, `0` for all; `--downsample` spreads them
  over the run) and names what it cut in `truncated`. At 10k jobs MCP `list` was 1.24 MB per call.
- **CLI JSON is strict and ISO-timestamped**: NaN/Infinity print as `null` (as MCP always did) and
  every timestamp uses `T`.
- **A cell's hits aggregate drops hits for seeds the cell does not count as present**, so the hits
  and the presence view agree.
- **`lab.search` refuses values JSON cannot hold** (a `Path`, an `Enum`) instead of logging their
  `str()`.

### Added

- **`lab.search`** — experiment-side `grid_search`, `find_boundary` and `crosses_threshold`: the
  experiment supplies `evaluate(**params) -> bool`, the lab walks the grid and writes passes to
  `$LAB_RUN_DIR/hits.jsonl` as they are found. `summary_axis="seed"` writes the per-seed
  `results.csv` rows `sweep-aggregate` counts as present (zero-hit seeds included), `append=True`
  keeps earlier hits, and `search/tested` / `search/hits` progress goes to `metrics.jsonl`.
  `experiments/example_search.py` is the contract fixture.
- **Per-cell hits aggregate.** `sweep-aggregate` concatenates shard `hits.jsonl` into the cell's
  `hits.jsonl` (stamped with `_shard_status`), reported as `hits` / `hits_ref`; exported with the
  sweep.
- **`--code-ref` works.** It was accepted and silently ignored; a commit other than HEAD now runs
  from that commit's tree (the mechanism `confirm` uses) and the manifest records it.
- **MCP reached CLI parity on the deferred path**: `register`/`register_sweep` gained `price_cap`,
  `price_cap_strict`, region/zone, spot, accelerator rotation and `hold`; `queue_list` returns
  `scheduler_skew` and `cancel_requested` from one shared view. `tests/test_cli_mcp_parity.py`
  fails CI on future drift.
- **Bounded, faster read paths** for agents and dashboards: `lab dashboard --limit` (40 rows),
  `lab lint` checks the keys the entrypoint actually declares (`--seeds` too), MCP `doctor`
  answers `cloud="local"`, MCP reports the lab's own version and starts with no banner and no
  network call.
- **Reconcile reports more**: `pass_errors` (a provider listing that failed under `--apply`; exit 5),
  `other_projects[].runs_dir`, and `unreadable_manifests` (their machines stay protected).

### Fixed — money and ownership

- **Reconcile took a matching project slug as proof of ownership.** Two job stores sharing a project
  name — two clones, or the scheduler host and a laptop checkout of the same project — could
  destroy each other's running clusters. A resource whose job is not in this `runs/` is now
  destroyable only when the job index names this `runs_dir`.
- **GCP fallbacks could delete a sibling job's VM** (a 2-hex name-fragment collision, p≈1/256 per
  pair in a month). Instances are matched by their `lab-job-id` label.
- **An uncapped job was killed after 65 minutes** whenever the API server restarted; capped jobs
  could be killed early as `failed` when provisioning ran long. A RUNNING remote job is never
  classified terminal, and the deadline is anchored at run start plus the boot allowance.
- **Reconcile built its protected set before listing the clouds**, so a shard submitted mid-reconcile
  could be destroyed. Listings now come first.
- **A DigitalOcean teardown could report `succeeded` while its 50 GB volume kept billing.**
  `sky.down` hands the volume to a background deletion it never checks, and the lab trusted one
  listing taken the instant it returned — a listing that lags. Found on the smoke run: a job read
  clean while its volume survived until `lab reconcile` caught it. Volumes are now remembered
  while the box runs and verified gone by id (a direct read must 404); anything unverifiable is
  `failed` or `unknown`, never `succeeded`. Every teardown records a `teardown_detail` on the
  manifest, so the next incident is explainable.
- **A `lab cancel`led DigitalOcean job leaked its volume.** DO now words its detach-race rejection
  "cannot delete attached volume" and answers it with more than one status, so the retry ladder
  never engaged; and `cancel` tore down from the CLI while the SIGTERMed supervisor tore down too,
  racing it. DO's wording now decides the race at any status, `cancel` lets a live supervisor
  finish its own teardown, and a volume counts as gone only after two `not_found` reads (DO's
  read-by-id flapped once, live). Verified on real DigitalOcean: cancel → volume deleted and
  verified gone, `lab wait` exit 0.
- **A cancelled remote job recorded no cost**, so spend missed real rentals, and a user cancel
  counted as a failure in the ledger.
- **False `teardown failed` / exit 3 from DigitalOcean's volume-detach race** on the fallback and
  reconcile paths, and from a GCE delete that was still running; those are retried or `unknown`.
- **`lab wait` printed "teardown not confirmed" on clean DigitalOcean runs**: teardown can take tens
  of seconds after terminal. The settle continues while the job's supervisor is still alive.
- **`sweep-retry` relaunched remote shards on the local backend**, and two concurrent retries could
  double-buy shards. **A sweep that failed partway** left its launched jobs with no plan and no
  ids; the error now carries `sweep_id` and `job_ids` and the partial plan is written.
- **Concurrent `sweep-retry` calls bought duplicate shards** and lost all but one from the plan (8
  concurrent retries bought 5, recorded 1); plan read-submit-write now holds a per-sweep lock.
- **A local job whose runner died kept its experiment running**, unbounded and uncancellable; it is
  now stopped (identity-checked) and `lab ps` reports it `unsupervised`.
- **A misspelled `--backend` silently ran the job on this machine**; unknown names are refused on
  every surface before anything runs.
- **Vast GPU jobs never got a price band** (SkyPilot's Vast catalog lacks the accelerator region
  lookup); placement now prices them through the instance type.
- **Spend under-reported scheduler-registered GCP/DO jobs** by pricing their disk at 0 GB.
- **An aborted supervisor left its queued launch request alive**, and recorded a user cancel as
  `failed`; teardown status is also reset between accelerator-rotation attempts.

### Fixed — the scheduler and its redeploy

- **A redeployed scheduler had no DigitalOcean credential**, so every `deploy.sh` would have rolled
  back at the smoke test, and DO registrations could not launch or tear down on that host.
- **Redeploy could orphan a billing job** (a launch between drain and pause; a rollback that deleted
  the droplet supervising new jobs), **could leave zero tickers**, and **un-paused a queue an
  operator had paused**. Each path now checks real droplet state, drains before pausing, holds
  instead of deleting when jobs are in flight, and refuses to touch a pre-paused queue.
  `tests/test_deploy_script.py` runs the real script against a simulated world (21 scenarios) and
  `tests/test_deploy_cli_contract.py` parses every `lab` command line it runs against the real CLI.
- **A killed reconcile tick repeated forever** without writing a heartbeat; the heartbeat is written
  first and reconcile runs on its own budget.
- **Cancel/hold re-checks failed open** on an R2 error; launch repair could bind a registration to a
  stale attempt; an unreadable entry irreversibly cancelled its dependents and let `queue gc` delete
  bundles; a preempt resubmit bypassed concurrency and budget caps; `register --hold` could launch
  before the hold landed; each waiting entry cost two R2 writes per tick.

### Fixed — secrets (FR-J1)

- **`lab init` made SkyPilot ignore `.gitignore`.** Creating a `.skyignore` switched SkyPilot to that
  file alone, so git-ignored secrets were rsynced to rented hosts. A created `.skyignore` now
  carries the project's git-ignore rules; `init --check` reports anything it would upload.
- **Symlinks from a rented box were followed** on the supervisor host (a hostile host could exfiltrate
  its keys into R2 and export bundles). Pulls use `--no-links`; uploads skip symlinks.
- **Sanitizing missed snake_case secrets** (`--wandb_key`, `DB_PASSWORD=`), `lab export --logs` was
  not actually redacted, and the exported manifest kept inline secrets.
- **Log redaction only knew cloud-provider shapes**: GitHub, OpenAI/Anthropic, Hugging Face, Stripe,
  Slack and DigitalOcean tokens, JWTs and PEM private-key blocks now mask in exported logs, and one
  credential-name test is shared by logs, the ledger and notes. The ledger stopped over-masking run
  paths, object URLs, digests and lab cluster names that forensics need.
- **Export bundles embedded absolute local paths** (home directory) and ignored the size cap for
  sweep aggregates; exported copies use bundle-relative paths and the same 32 MB cap.
- **Diagnostics leaked onto stdout**, corrupting CLI JSON and, under MCP, the JSON-RPC stream.

### Fixed — correctness and performance

- **A NaN/Inf final metric made the manifest unreadable**, breaking `list`, `status`, `wait` and
  reconcile for the whole project.
- **Manifest writes raced** (a fetch could erase `teardown_status="failed"`); writes are locked and a
  terminal job can no longer go back to running. Concurrent writers no longer tear memo files.
- **Truncated CSV rows from a timed-out shard were aggregated** with wrong values.
- **Local jobs ignoring SIGTERM survived** timeout and cancel, and cancel could kill a recycled PID.
- **doctor kept refusing after a fix** (cached `fail`), and blocked GPU/TPU launches on incomplete
  quota answers.
- **Concurrent read polls each claimed the ledger's rate-limit window**, writing duplicate pairs.
- **Error signatures kept job ids**, so every "unknown job id" failure was its own row in `lab
  report` and notes keyed on a signature never fired for the next job; ids, sweep/reg ids and
  cluster names now normalize (old notes still match).
- **Job ids could collide silently** (24-bit suffix, `mkdir(exist_ok=True)`); ids are claimed
  exclusively. `sweep-status` counts now cover every state.
- **Read paths scaled with history, not with the question.** Measured on a 10k-job project, a 33 MB
  ledger and a 2M-line metrics file: `lab metrics` 7.9 s / 2.0 GB to 0.68 s / 49 MB; `lab history`
  1.0 s to 0.19 s; a repeat `sweep-aggregate` of 866k hits 7.8 s to 0.27 s; `sweep-status` 0.58 s
  to 0.19 s; a dashboard frame 4.2 s to 0.07 s. `lab confirm` of a local job no longer idles 10 s.
- **`release.sh` did not stage the skill version it bumps.**

### Tests and CI

- **The suite no longer touches the developer's cloud.** In-process CLI tests loaded the checkout's
  `.env` and later tests uploaded to the real R2 bucket (1,028 objects on 2026-11-19, since
  removed); three tests listed the live Vast account. The suite now scrubs cloud settings, sets
  `LAB_DOTENV=0` (a new off switch for the `.env` loader) and refuses real R2/Vast/DO clients; the
  live R2 test needs `LAB_TEST_LIVE=1`.
- A test pinned to 2026-08-18 started failing when ledger retention deleted its fixture; two real
  sleeps (60 s, and 10 s per `confirm` test) are gone.
- CI actions moved to their Node 24 majors (`checkout@v5`, `setup-uv@v7`).

## v0.12.0 — 2026-09-08

A campaign retrospective (`2026-09-planted-teacher`: $136.70, five days) was checked against the
lab's own event ledger rather than taken at its word. The ledger disagreed with it in several
places, and most of this release comes from what the measurements actually said.

### Fixed

- **`lab wait` could not watch a scheduler-launched job**, so the only way to follow a deferred
  run was a hand-rolled `lab status` loop. The campaign ran **98,654 such calls in five days** — a
  flat 1,050/hour from ~40 loops that never exited when their jobs went terminal, still polling
  four days later. `wait` now resolves each id local-`runs/`-first then the queue mirror, so
  `--done-file` finally covers deferred jobs. Local stays first (never ask a live backend about a
  job this machine didn't supervise) and `backend.status` stays inside the resolve, because it is
  what finalizes a job whose supervisor died silently. An all-mirrored wait floors its poll at 30s
  (the mirror cannot be fresher than the 60s tick) and names those ids in `mirrored`.
- **A transient mirror read killed a long wait as exit 1** — the documented code for "gave up on
  `--timeout`" — so a boto 5xx six hours in was indistinguishable from a real timeout. A failed
  mirror read is now "still pending, retry"; the caller's `--timeout` remains the only bound.
- **A mirrored teardown could not settle**, so every clean deferred wait would have printed the
  "teardown not confirmed — run `lab reconcile`" money alarm. Mirrored settles now span one whole
  scheduler tick. An alarm that is usually wrong gets ignored (R10), and this is the alarm.
- **`lab queue list` cost 23.3 hours of wall-clock** over the campaign (2,419 calls, 33.6s median).
  `list_entries` was a serial N+1 and the CLI then did up to 2N more sequential `exists()` calls
  for hold/cancel markers. Listings now fetch concurrently and markers come from
  `held_ids()`/`cancel_requested_ids()` — **327-490 sequential round trips become 3**. The
  scheduler tick reads the same two sets once instead of 2N. Its pre-submit `cancel_requested`
  re-check stays a fresh read (spec §5 cancel race).
- **The event ledger deleted the evidence.** Those 98,654 successes pushed it past its 50 MB cap;
  `compact()` was age-gated at 14 days so it could not touch a fresh burst, and the only lever left
  was deleting a whole day. It deleted **day one of the campaign under investigation**. Successful
  reads of cheap commands are now rate-limited to one per 60s per (action, project); failures are
  never limited; over-cap relief escalates (poll noise, then all successes, then whole days) and
  today's file is never deleted. Stale `.jsonl.lock` files are reaped.

### Added

- **`lab status` carries `age_s`, `is_failed_launch` and `failed_launch_reason`; `lab list` carries
  a derived `spend` block and `--spend-alert`.** All were found hand-rolled inside a live shell
  watcher. `age_s` freezes at the final lifetime once terminal, so a job that *ended* 25 hours ago
  never reads as a runaway — that subtraction, done by hand against a wrong date belief, got two
  healthy jobs cancelled. `is_failed_launch` keys on the absence of the whole `CostInfo`, never on
  a null price: `cost: null` means *not known*, and a job that ran at an unreadable price is a real
  failure with a real bill. Spend is summed from manifests with no new meter, counts live jobs at
  rate x elapsed so it moves before a landing, and names `unknown_cost_jobs` instead of counting
  them as free.
- **Scheduler version skew is detectable** (`lab.scheduler.skew`). The always-on host outlives any
  project's venv and deserialises registrations with *its* models, silently dropping fields it does
  not know — which is how `--price-cap` was once lost on the deferred path, and then misdiagnosed
  as `lab register` lacking the flag. The heartbeat carries `lab_version` and `lab queue list`
  reports `scheduler_skew`, warning on stderr. Diagnostic only, never a gate.
- **A dead-host memo for Vast** (`DeadHostMemo`), keyed on the physical `machine_id` read live at
  the failure, so a re-draw of a box that just failed to boot costs one attempt instead of a whole
  provisioning budget. Advisory like `CapacityMemo`: it may spend an attempt, it may never refuse a
  launch. `--accelerator-pool` / `--max-launch-attempts` promote the campaign's hand-rotation to a
  flag, **off by default**, and never raise a price cap.
- **The box bounds its own lifetime from boot**, not from entrypoint start. The wall-clock cap was
  armed by GNU `timeout` *around the entrypoint*, so provisioning, workdir sync and `uv sync` were
  uncapped — one job billed 3h49m against a 3h cap and returned zero artifacts. A detached
  watchdog now arms in the setup script (the earliest thing on the instance that is ours), before
  `set -e` so a host without `setsid` loses the backstop rather than the job. It carries two
  deadlines: a boot allowance of `max(45min, 2x the supervisor's own provision budget)`, cleared
  when the entrypoint phase begins, and a total of `wall + margin + boot`. A healthy job cannot hit
  it by construction — the run phase can only begin inside the boot allowance, so `timeout` ends
  the entrypoint a full margin inside the total. **Caveat:** `poweroff` ends the rental on Vast,
  converts a compute leak into a disk leak on GCP, and stops nothing at all on DigitalOcean, so
  `--backend cpu --cloud do` gains nothing here; teardown and `lab reconcile` remain its only
  mechanisms.
- **A job that dies mid-run salvages its completed rows.** Artifacts synced to the object store only
  at teardown, so every zero-row timeout returned an empty folder despite hours of billed compute
  ($10.4 across three of them). The supervisor already rsyncs the remote run dir down every 60s, so
  the rows are on local disk already — they are now mirrored to `<job_id>/_partial/` at most every
  300s, adding zero traffic and zero CPU on the rented box. Only whole lines are mirrored, so a
  torn row is impossible; the copy is marked with the producing job's own `_shard_status`, reusing
  `sweep-aggregate`'s existing partiality convention rather than inventing a second one; sentinel
  files are never eligible, so a dead job can never be salvaged back into looking green. A failed
  mirror is recorded, never raised.
- **Compound durations** (`3h30m`, `1d2h`) anywhere durations are accepted, and `--since` on
  `lab history`/`lab report` now takes an absolute **UTC** date or ISO datetime. Both are
  transcribed from real `outcome != "ok"` ledger records. Bare `3h30` is still refused: it reads as
  either "3h30m" or "3h and 30s", and this value caps billing on a rented machine.

### Corrected in the record

The retrospective tagged several lab defects that do not exist. `--price-cap-strict` **is** on
`lab register` (it rides in `JobSpec`); `Registration.code` **does** pin the commit at
registration; the 2-3% over-cap cases were inside `pricing.OVER_CAP_TOLERANCE = 0.05`, which is
deliberate. Most consequentially: **SkyPilot does not pick the Vast host from a stale catalog** —
`sky/provision/vast/utils.py` runs a live `search_offers` at launch. Measured over the campaign
(571 Vast launches, 240 dead), region-level blacklisting is nearly signal-free (48% vs a 42% base)
and the placement with the *most* failures was the *healthiest* supply, so the folklore fix would
have steered a campaign into its worst pool. The scaffolded skill's Corrections table retires all
of these.

## v0.11.0 — 2026-09-06

A systematic audit of this machine's event ledger and notes store (60 days of `lab history`,
every job launched in the last 3 days, and the notes index itself) turned up a cluster of real
bugs, most surfaced only once the actual production data was read rather than guessed at.

### Fixed

- **`lab note` silently truncated or corrupted real notes.** Not a length limit, as first
  suspected: the note-text sanitizer reused the generic 512-char argv-truncation cap, which had
  silently cut **15 of 27 real production notes**, several mid-sentence, with no warning anywhere.
  A separate `shlex`-based secret-masking pass also corrupted ordinary apostrophes/quotes in prose
  (`"today's"` → `"todays"`). Both replaced with a purpose-built free-text masker (`mask_text`)
  that has no length cap and never quote-interprets prose.
- **The masker itself went through several rounds of hardening** once real adversarial input was
  tried against it: a bare secret with no `--flag=` prefix was going completely unmasked; ordinary
  hyphenated words (`pass-key`, `well-authenticated`) were getting corrupted by an over-eager
  flag-shaped match; a quoted multi-word flag value was only half-masked; a boolean flag
  immediately followed by another flag could swallow the second flag as if it were the first's
  value, leaving a real secret right after it completely unmasked; and an unmatched quote
  character could span the mask across unrelated later prose to the next apostrophe in the text.
  Single-quote value-quoting was dropped entirely (English prose uses apostrophes constantly and
  `"` almost never) in favor of a length-bounded double-quote match.
- **`usage_error` ledger events carried no error message**, even though click/typer had already
  printed a real message to stderr — the exception is discarded before `SystemExit` reaches the
  ledger writer. Now captured (and, since a rejected option value can itself be secret-shaped,
  masked the same way note text is) before being written.
- **A scheduler-launched job's manifest could crash `lab status`/`lab queue list`** instead of
  degrading gracefully. The scheduler only mirrored a launch on the *next* tick (up to 60s later),
  leaving a real window where the mirror read hit a partial record; fixed at the write site
  (mirror immediately after submit) plus broadened read-side guards (a schema-invalid manifest, or
  genuinely corrupt/undecodable bytes, degrade to "not found" instead of crashing). `R2Store`'s
  error-shape handling was similarly hardened against a `None`/non-dict `response` or `Error`
  field, several layers of the same crash class.
- **`fetch`/`metrics`/`logs` (CLI and MCP) now work on scheduler-launched jobs**, matching the
  documented workflow ("`lab status` → `lab fetch`, artifacts come from R2") — every one of these
  calls failed 100% of the time in production before this fix. Getting this right took two more
  passes: the first fix seeded the job's manifest into the *real* local job store to satisfy the
  backend's own internal bookkeeping, which silently defeated `cancel`'s deliberate refusal to act
  on a job this machine never supervised (and would have exposed it to `reconcile`'s unsupervised-
  job pass) — replaced with an ephemeral, throwaway job store that never touches `runs/<job_id>/`.
  The second pass found that fetched artifacts were being deleted (temp-directory cleanup) before
  the reported paths could ever be read — fixed by copying them into the real
  `runs/<job_id>/output/` (never the manifest) before cleanup. `cancel` deliberately does **not**
  get the mirror-fallback treatment — it redirects to `lab queue cancel <reg_id>` instead, since a
  direct cross-machine teardown is a correctness question (SkyPilot API-server version skew), not
  just a UX gap.
- **`parse_duration` leaked a bare `float()` parse error** (`could not convert string to float:
  '3h30'`) on any malformed duration string instead of a clear message.
- **`lab kill` is now recognized** as a typo for `cancel` (`abort`/`terminate`/`rm`/`delete` already
  were).

### BREAKING

- **`lab note --agent` is no longer a boolean flag.** A bare, value-less `--agent` is now a usage
  error; it takes a value (`--agent=` for the old behavior, `--agent=NAME` / `--agent NAME` to name
  the author). Three rounds of guessing whether a stray token after `--agent` was a name or the job
  id kept finding new misfiles, including silently discarding a real, non-standard-shaped job id —
  a value-bearing option removes the guessing entirely. **Upgrade:** any script passing bare
  `--agent` needs `--agent=` instead; anything using `--agent NAME`/`--agent=NAME` is unaffected.

## v0.10.0 — 2026-08-27

Two defects surfaced from the same instinct — trust but verify what "leak-free" and "deployed"
actually mean — plus the mechanism this project's own scheduler host needed to stop drifting.

### Fixed

- **`lab reconcile`'s `ghosts` pass falsely flagged every healthy DO/GCP job.** Ghost detection
  only ever checked Vast rental labels; a DO or GCP job running exactly as expected had no Vast
  label to match and was reported as an orphaned "ghost" regardless of its real state. Cross-checks
  now go through SkyPilot's own tracked cluster state for every cloud, fetched once per
  `reconcile()` call and shared across passes (an earlier draft fetched it per-branch, which would
  have doubled reconcile's real API-call cost on every run). Each entry's cause is now named in the
  additive `ghost_reasons` field; `ghosts` itself is unchanged — its shape is frozen.

### Added

- **`lab ps` / `mcp__lab__ps`** — every non-terminal job on this **machine**, across every
  project, not just this repo's `runs/`. Neither `lab reconcile` nor `lab queue list` answers "is
  anything actually running right now, anywhere on this machine": both were checked live on
  2026-08-27 and neither surfaced real running jobs in a different project's checkout. Walks the
  user-global job registry (`~/.lab/jobs/index.jsonl`) and reports each job's `supervised` state
  (`local` / `starting` / `unsupervised` / `n/a`) — the check to run before anything that could
  disturb a live job.
- **`deploy/scheduler/deploy.sh`** — an immutable blue-green cutover for the scheduler host,
  replacing the `playground` repo's Ansible role, which had drifted since it was last applied on
  2026-06-11 and would have deployed a pre-v0.5.0 layout on its next real run. Builds a new
  droplet from a pinned release tag via cloud-init (no SSH), proves it through a real registration
  on the actual scheduler, then retires the old droplet — never mutates a live host in place.
  `lab queue wait-drain` is the new safe drain gate it polls before pausing; `lab queue list`
  gains `host`, `heartbeat_paused`, and `tick_count` so a cutover (or anyone else) can tell which
  droplet is really ticking and whether a *completed* tick has actually observed a pause, not just
  that the write landed — closing a real TOCTOU gap between draining and pausing that a code
  review caught before this ever ran against production.

## v0.9.0 — 2026-08-26

A channel back from the people running the jobs, after a review of seven days of the event
ledger alongside the consuming project's own campaign logs. Three of the most expensive findings
in that project's history were written down as prose in *its* repo — a misleading error message,
a price cap that did not hold, an aggregator that crashed — and none of them ever reached this
one. The ledger cannot hold them: it records what was called and what came back, never what a
person concluded.

### Added

- **`lab note` — record what went wrong, where the machine's own record already is.** Files a
  note in `runs/<job_id>/notes.jsonl` beside `logs.txt` *and* in a user-global index
  (`~/.lab/notes/index.jsonl`, `LAB_NOTES_DIR` overrides, `LAB_NOTES=0` disables). A note with no
  job id is still recorded — a submit that dies before provisioning never gets one, and those are
  often the notes worth most. `--kind` uses the vocabulary already in use (`GOTCHA`,
  `BUDGET EVENT`, `ROOT CAUSE`, `INCIDENT`, `LESSON`, `DEVIATION`, `FEATURE REQUEST`), `--usd`
  records what it cost, `--agent` marks the author. Text passes through the ledger's secret
  masking (FR-J1).
- **`lab note --last` attaches the note to the most recent failure.** This is what makes the loop
  usable: the ledger masks an error message *before* signing it, so a signature typed from what
  the terminal printed is not the signature the digest groups by. Nobody could have written a
  matching one by hand.
- **A note is pushed back at the next run that hits the same failure.** Keyed on
  `lab.events.stats.signature`, the same normalisation `lab report` groups by, so it fires across
  differing job ids, zones and magnitudes — and on stderr, leaving stdout the JSON a caller
  parses. Silent unless a signed error matches; an unsigned failure signs as the literal
  `"unknown"` and is refused outright rather than matching every note.
- **`lab notes` to read them back, `--format md` to emit a `TEAM-LOG`-shaped table**, and
  **`lab notes --retire <id> --reason ...`** to mark one no longer true. Retirement is the
  operation without which this feature becomes the problem it exists to solve: the consuming
  project still runs a hand-written watchdog against a cap enforced on the box since v0.1.0, and
  a channel that never retires anything distributes that at scale. Every note records the
  `lab_version` it was written at and the push dates a note from another version inline, so
  staleness reads as staleness with nobody curating.
- **Notes surface where people already look**: a `notes` count on `lab status` (81% of real
  calls), and `notes.jsonl` inside `lab export` bundles — `runs/` is git-ignored, so the bundle
  is the only route a note has into the repo where the result gets written up.
- **`lab init` now says when the *skill* changed**, naming the version delta and pointing at the
  new "Corrections" section. `--row-key seed,alpha` shipped on 2026-08-06 and was recorded as
  impossible on 2026-08-14 with the refreshed skill already on disk; a file nobody re-reads is
  not delivery. The report gains `from_version`, `to_version` and `skill_changed`.
- **Skill: "Corrections — things that are no longer true."** Seven pieces of retired folklore with
  the version that retired each, starting with the wall-clock cap: it is enforced on the instance
  by GNU `timeout` plus a `poweroff` backstop and does **not** depend on the local supervisor
  surviving, so killing a `lab wait` loses a notification, not a cost bound.

## v0.8.0 — 2026-08-23

Cost-guardrail and teardown work, from a second read of the 2026-08-23 event ledger.

### BREAKING

- **`lab submit` can now refuse a launch it previously accepted.** With `--price-cap` on Vast, the
  cheapest matching live offer is checked *before* anything is rented; if even that offer is above
  the cap, the submit fails with a `LabError` naming the real price and nothing is provisioned.
  Previously the cap went only to SkyPilot's optimizer, which prices against a catalog that
  under-reports Vast ~4x — so a job whose cheapest possible host cost $1.10/hr would happily launch
  under a `--price-cap 0.85` and bill $1.10.
  **Upgrade note:** if a submit starts failing with "above --price-cap", the cap was never being
  honoured before — raise it above the quoted offer price, drop the flag, or use
  `lab register --max-hourly` to queue until prices fall. A feed that cannot answer (no vastai-sdk,
  API error, no matching offer) never blocks, so this cannot fail closed on an outage.

### Fixed

- **`--price-cap` did not cap anything on Vast.** Three of nine Vast jobs on 2026-08-23 billed over
  a `$0.85` cap, two at **2.61x** (`$2.220/hr`); the two that finished cost **$5.50 against an
  expected ~$1.03**. The cap reached exactly one place — `sky.Resources(max_hourly_cost=)` — and
  SkyPilot applies it to its own catalog, which this repo already documented as under-reporting
  Vast ~4x. The lab had been reading the true `dph_total` seconds after boot since v0.5 and never
  compared it. It does now: `CostInfo` gains `cap_hourly_usd` and `over_cap` (both optional; older
  manifests still read), an overrun prints once and notes the ledger, and the four `--price-cap`
  help strings no longer claim to be a ceiling they cannot hold.
- **A succeeded job was alarmed as a teardown leak.** DigitalOcean detaches a block volume from a
  destroyed droplet asynchronously, and the volume sweep deleted it immediately and exactly once —
  so "attached volume cannot be deleted" was recorded as a permanent failure. Job
  `20260823-093642-0fddf1` succeeded, recorded `teardown_status: "failed"`, and would have sent
  `lab wait` to exit 3; the volume was gone minutes later and nothing was ever billing. The delete
  now retries while DO reports the volume still attached (measured window: attached at +13s, gone
  by +34s), re-listing each pass so a volume that vanished counts as success. Only that message is
  retried — a permission error still alarms on the first attempt.
- **A pinned region provisioned slower than its timeout allowed.** Measured across every run on the
  machine: unpinned Vast reaches UP in 66-209s, but the one `--region`-pinned launch took **526s** —
  past the 480s default, surviving only because a 20m timeout had been passed by hand. Pinning
  narrows the optimizer to one region's offers, so pinned launches now get 15m. Unpinned defaults
  are unchanged; they measure out correctly. GCP is excluded, since its budget pays for a failover
  walk that pinning shortens.

### Added

- **`--price-cap-strict`** (submit/sweep, CLI + MCP): destroy the machine rather than let it bill
  above `--price-cap`. **Off by default** — "admission-control and stop-launching, never kill"
  remains the rule, and it never fires on a price that could not be read.
- **A warning for a wasteful `--provision-timeout`.** An override at or above 2x the cloud's
  calibrated budget now says so once: a generous timeout is not a safety margin, it is exactly what
  every dead offer costs. Three jobs spent 20 minutes each discovering dead Vast offers on
  2026-08-23. Advisory only — it never shortens what was asked for, and is silent when a region is
  pinned.

## v0.7.1 — 2026-08-23

Four defects found by reading the event ledger of the first day of real v0.7.0 use. None cost
money — every one of that day's fifteen terminal jobs recorded `teardown_status: "succeeded"` —
but between them they cost a user most of an afternoon, and two of them made the ledger itself
unable to explain what had gone wrong.

### Fixed

- **`lab --help` advertised a GPU name that cannot provision.** `lab register --help` and
  `lab register-sweep --help` said `e.g. RTX_4090:1`, `lab submit --help` said `e.g. RTX_3070:1`.
  Neither exists: sky's vast catalog carries 17 accelerator names and none contains an underscore,
  the only 4090 spelling being `RTX4090`. Three jobs died at launch with "Catalog does not contain
  any instances satisfying the request" before the user recovered by trial and error. The
  underscore *is* real — Vast's own API wants it and the price feed converts into it — but sky's
  launcher does not, which is what made the trap durable.
- **Teardown retried errors that retrying cannot fix.** A launch rejected before any cluster was
  registered left `sky.down` with nothing to find, and `robust_teardown` asked it six more times
  over four minutes anyway. Eight jobs spent 32 minutes of wall-clock between them being told
  `ClusterDoesNotExist` repeatedly. Retries now stop on a state a backoff cannot change; the
  provider-direct fallback still runs, because sky having nothing to destroy is not evidence that
  the provider has nothing to destroy. `attempts` now reports the attempts actually made instead
  of always claiming the full ladder.
- **Handled supervisor failures reached the ledger with `"error": null`.** Eleven of the day's
  fourteen supervisor runs closed `error: 1` with no reason attached, while the reason sat on the
  manifest all along. `run_job`'s failure branches catch their exception, write `end_reason` and
  return, so they never took the abort path that records it — leaving `lab history --failures`
  able to say only that eleven things failed. The user fell back to polling `lab status` by hand,
  one job at a time. The close record now carries the manifest's own wording.
- **Advice crowded out the provider's error.** `end_reason` is capped at 300 characters and the
  diagnosis leads so it survives — but DO's branch prepended a fixed 158-character string
  regardless of cause, spending half the budget saying nothing and truncating DigitalOcean's own
  message to fit. Five DO failures stored identical text, and whether it was an account limit, a
  size restriction or real capacity was unrecoverable afterwards. The provider's words are now
  guaranteed a floor of the budget, sky's invariant boilerplate is stripped to make room, and DO
  is diagnosed from its error text the way GCP already was. This also repairs GCP's fallback hint,
  which had the same defect at 219 characters.

## v0.7.0 — 2026-08-23

The 2026-08-20/21 reliability work. Two live incidents, 22 defects, and a code review that found
nine more — seven of which the fixes themselves had introduced.

### BREAKING

- **`lab reconcile` no longer destroys a resource it cannot prove it owns.** Its orphan test used
  to be "named `lab-*` and not in *this repo's* `runs/`", joining machine-global cloud state
  against a per-project job store. On 2026-08-20 that destroyed **seven running jobs belonging to
  another project on the same machine**, then reported nothing destroyed and exited 0. Ownership is
  now proved via a user-global job index (`~/.lab/jobs/index.jsonl`), the project-tagged event
  ledger, this project's own `runs/`, and the project slug now stamped into cluster names and GCP
  labels. Anything owned elsewhere is reported under `other_projects`, anything unprovable under
  `unattributed`; **neither is ever destroyed.**
  **Upgrade note:** a leak belonging to another project can no longer be cleaned from this one —
  run `lab reconcile` *from that project*, which is the only place that can tell leaked from live.
- **New exit codes.** `lab wait` gains **6** (teardown outcome unknown — verify against the
  provider); `lab reconcile` gains **5** (a destroy did not confirm success). On `lab wait`,
  3 outranks 6 outranks 4. A caller treating "non-zero" as failure is unaffected; one enumerating
  codes must learn them.
- **`teardown_status` gains a third non-null value, `"unknown"`.** Previously the field was chosen
  by `"succeeded" if succeeded else "failed"`, so an unreadable outcome had to be recorded as an
  alarm. On 2026-08-20 seven teardowns recorded `failed` while all seven machines had in fact been
  destroyed — a 100% false-alarm rate on the one signal FR-C2 exists to raise.
  **Upgrade note:** treat an unrecognised value as `unknown`, never as success.
- **Cluster names now carry the project:** `lab-<project-slug>-<job_id>`. Legacy `lab-<job_id>`
  names still parse and are still protected, so clusters launched by an older release are matched
  and never orphaned by the rename.

### Fixed

- **The supervisor ignored "cluster does not exist".** A job whose machine vanished polled a dead
  cluster for up to `timeout + 300s` — 65 consecutive definitive answers observed in one log. It
  now ends the wait on the first one, records `cluster disappeared mid-run`, and tears down.
  Confirmed live: 22 seconds from droplet destroyed to recorded.
- **Partial results were never fetched while a job was healthy.** `sky.tail_logs(follow=True)`
  blocks for the whole run, and the only caller of the heartbeat ran *after* it — so the fetch
  only ever fired when the box was finished (redundant) or unreachable (impossible). Four jobs
  finished with empty `output/` despite the experiment fsyncing every result row. The fetch now
  runs on its own thread started before streaming, and records what it actually transferred.
- **The local wall-clock cap was anchored to the wrong moment** — computed after `tail_logs`
  returned, so a 7h cap permitted 703 minutes. It is now anchored to the job's start.
- **`lab cancel` marked a job terminal before releasing its machine.** An interrupted cancel left
  `cancelled` with no teardown record — terminal, clean-looking, possibly still billing. Teardown
  now happens first and the terminal status is written last.
- **DigitalOcean gained the provider-direct teardown fallback** Vast and GCP already had, and a
  clean `sky.down` there no longer implies the block volume is gone (a launch that failed partway
  stranded a 50 GB volume that reported a successful teardown).
- **A SkyPilot client/server version skew** made a *successful* `sky.down` undecodable, inverting
  the money alarm in both directions. Detected now, and the sky pass stands down rather than
  destroying through a client that cannot read the result.
- **Liveness checks compare process identity, not just the PID** — a recycled PID reported a
  long-dead supervisor alive forever, silently disabling every self-heal that depends on it. A
  zombie is no longer read as alive either.
- **A signalled supervisor labels its own death and tears down its machine** instead of vanishing.
- **`lab <cmd> --help` exits 0 when its output is piped into a reader that closes early**, and
  `lab kill` now suggests `lab cancel` — 19 attempts across 13 jobs went unanswered on 2026-08-19.

### Added

- **Timestamps on every line of a job's log**, including third-party ssh and provisioning output.
  `LAB_LOG_TIMESTAMPS=0` restores the old format.
- **`lab status` reports `partials`** (whether partial results are actually being retrieved) and
  **`runner_exit`** (how the supervisor died, where that can be observed — and, where it cannot,
  that fact with its reason).
- `lab reconcile` reports `sky_pass`, `other_projects`, `unattributed` and `destroy_outcomes`.

## v0.6.2 — 2026-08-19

### Fixed
- **The skill never shipped in any released artifact.** `.claude/skills/laboratory` is a symlink
  into the scaffold, so this repo's own sessions read the file the package ships — but hatchling's
  sdist walker resolves that symlink and then skips the real directory, and `uv build` (what the
  release workflow runs) builds the wheel *from the sdist*. Every wheel since the symlink landed —
  **v0.5.1, v0.6.0 and v0.6.1** — carried no skill, so `lab init` scaffolded none: an installed lab
  gave the driving agent no documentation at all. The payload is now force-included into the sdist,
  and `test_built_artifacts_carry_the_skill_payload` builds the way the release does and fails if
  it ever goes missing again. **If you installed any of those versions, re-run `uv run lab init`
  after upgrading to pick the skill up.**

## v0.6.1 — 2026-08-19

### Changed
- **The packaged skill teaches the ledger.** `lab history` and `lab report` shipped in v0.6.0 but
  the scaffolded `laboratory` skill never mentioned them, so an agent driving the lab had no way
  to know it could ask what it had already tried or why a call failed. The skill now documents
  both MCP tools with their real return shapes, adds a workflow for diagnosing a failure, and
  spells out the two distinctions an agent gets wrong: `history` is the tool's own ledger while
  `logs` is one job's stdout (a submit that never became a job has no log), and a
  `running-or-died` row is a finding, not a glitch. Re-run `uv run lab init` to refresh it.

### Fixed
- **`lab report` printed ``(at `None`)`` under nearly every finding.** The location suffix
  guarded on key presence, but a chosen non-zero exit records `where: None` — the commonest
  failure shape there is. Guards on truthiness now.
- **A sweep-retry test raced the shard subprocess it was overriding.** `test_retry_sweep` drives a
  real `LocalBackend`, whose shards write their own terminal status asynchronously; when that
  write landed after the test's, the shard was left non-terminal, `retry_sweep` treated it as
  in-flight, and resubmitted nothing. Tests now wait for terminal before overriding. Test-only —
  no shipped behaviour changed.

## v0.6.0 — 2026-08-19

### Added
- **Event ledger.** The lab recorded jobs well and recorded itself not at all. Now every CLI
  invocation, MCP tool call and SkyPilot supervisor run writes an `open` line at entry and a
  `close` line at exit to `~/.lab/events/YYYY-MM-DD.jsonl` — so a `close` that never arrives is
  itself the finding, not a silence. Internals call `events.note(...)`, buffered in memory and
  flushed into the record **only when the call fails**: successes stay tiny, failures carry the
  provisioning attempts, zone skips, launch retries and teardown steps that explain them.
- **`lab history`** — the ledger's read surface: the recent narrative by default, `--job` /
  `--since` / `--action` / `--session` / `--failures` for forensics, `--full` for the failure
  trace plus a cross-reference to the job's manifest and `logs.txt`, and `--stats` for failure
  rates per command, ranked error signatures and dollars burned on failed calls.
- **`lab report`** — a markdown digest shaped like the hand-written field report it automates:
  a triage table ranked by frequency × cost, then per-finding attempted / observed / cost.
- **MCP `history` and `report` tools**, mirroring both commands so an agent can read back what it
  already tried without shelling out.
- Retention keeps the store bounded without maintenance: successes compacted after 14 days, files
  deleted past 90 days or 50 MB. `LAB_EVENTS=0` disables recording, `LAB_EVENTS_DEBUG=1` surfaces
  anything the ledger swallows, `LAB_SESSION_ID` groups a run's calls exactly.
  Guide: [`docs/guides/event-logging.md`](docs/guides/event-logging.md).

### Changed
- **BREAKING (import only).** The `lab` console entry point moved from `lab.cli:app` to
  `lab.cli:main`. Invoking `lab` on the command line is unaffected — same exit codes, same
  output; the wrapper exists to record usage errors and crashes. Only code importing
  `lab.cli:app` directly needs updating, and `app` itself is unchanged.
  See [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md).

## v0.5.1 — 2026-08-12

### Changed
- **`tempotron-capacity` extracted.** The experiment code, analysis scripts, sweep drivers and the
  `runs/` archive moved to their own repo, which installs the lab as a pinned dependency. This
  repo keeps `experiments/example_capacity.py` — the fixture its own tests run against — and is
  now purely the tool's source.
- Documentation swept against the shipped v0.5.0 behaviour: the packaged skill, the four backend
  guides, the scheduler runbook, `CLAUDE.md`, and `docs/COMPATIBILITY.md`.

### Fixed
- **The scaffolded `experiments/example.py` documented a command that fails.** Its docstring
  showed `lab submit -c "..." --seed 0 -- steps=5`; `submit` takes no positional arguments, so
  click rejects it. Overrides go inside the `-c` string. This was the first command a new user
  ran.
- **`docs/COMPATIBILITY.md` stated the wrong exit code** for `lab wait --timeout` (1, not 4) on
  the page people script against, and omitted `lab reconcile`'s codes entirely. Both commands now
  have a full table.
- **`CLAUDE.md` claimed metrics go via MLflow.** There is no MLflow in `src/lab` and never was —
  metrics are a `metrics.jsonl` file convention. It also claimed DO block volumes were uncovered
  by `reconcile`, which stopped being true when the detached-volume pass shipped.
- `lab submit` outside a git repository now explains itself instead of surfacing a raw
  `CalledProcessError` from `git status` — reachable now that an installed lab runs against
  whatever directory you stand in.
- The `.skyignore` that `lab init` scaffolds was missing four entries the lab's own has. That file
  is the mechanism keeping `.env` off remote boxes, so the copies must not drift.
- Getting-started and README now say `uv init --python 3.12`. Bare `uv init` writes
  `requires-python = ">=3.11"` — uv's default floor regardless of the interpreter present — so
  the very next `uv add "laboratory @ ..."` failed as unsatisfiable. Found by installing v0.5.0
  from its published tag exactly as the guide instructs.

## v0.5.0 — 2026-08-12

### Added
- **Packaged releases.** The lab installs into your own project instead of being the repo you
  work inside:
  `uv add "laboratory[skypilot,gcp,r2] @ git+https://github.com/spicysauce1955-stack/laboratory@v0.5.0"`.
  Your repo's commits become the provenance the manifest pins, and results land under your
  `runs/`.
- **`lab init`** scaffolds a project: `.mcp.json`, the `laboratory` skill under
  `.claude/skills/`, `.env.example`, `.gitignore`/`.skyignore` entries, and an example
  entrypoint. Re-runnable — it refreshes files you have not edited, merges rather than
  overwrites `.mcp.json` and the ignore files, and never clobbers your edits (it writes
  `<file>.new` and warns). `--check` exits non-zero when the scaffold is stale.
- **`lab mcp`** runs the MCP server, so scaffolded configs depend on the console script rather
  than the `lab.mcp_server` module path (`python -m lab.mcp_server` still works).
- **`lab --version`.**
- Manifests record **`lab_version`** — which lab produced the run — surfaced in `lab status`.
- [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md): what a release freezes and what churns freely.
- [`docs/guides/getting-started.md`](docs/guides/getting-started.md) for the packaged workflow.
- `scripts/release.sh` plus CI that verifies every push and publishes a GitHub Release on each
  tag.

### Fixed
- **The published wheel shipped a broken `lab` command.** `typer`, `fastmcp`, `rich` and
  `python-dotenv` sat in a `cli` *dependency group*, which `pip install` does not install, so
  the entry point died on `import typer`. Nothing caught it because in-repo `uv sync` installs
  that group. They are now real dependencies. Provisioned boxes gain them too, which the old
  split no longer prevented anyway: the remote syncs your project, and your project depends on
  `laboratory`.
- `lab submit` in a project with no `uv.lock` now fails with an actionable message instead of an
  unhandled `FileNotFoundError` — a reachable state now that the lab is pointed at whatever
  project you stand in.

### Changed
- The `laboratory` skill ships inside the wheel and is written for use from your project: it no
  longer claims to run "inside the `laboratory` repo", points at your `.mcp.json` and
  `experiments/example.py`, and links the lab's guides on GitHub rather than naming local paths
  that exist only in the lab's own checkout.

### Upgrade notes
- **BREAKING (contributors only): the `cli` dependency group is gone.** Its contents (typer,
  fastmcp, rich, python-dotenv) are real dependencies now, and `[dependency-groups]` holds only
  `dev`. Any script or CI job running `uv sync --group cli` / `--no-group cli` will error — drop
  the flag; plain `uv sync` installs everything, and the remote provisioner uses
  `uv sync --frozen --no-default-groups`. This does not affect anyone installing the package.
- Otherwise nothing is removed. Working inside the laboratory repo still functions; the packaged
  model is the new recommended path — see `docs/guides/getting-started.md`.
- Manifests written before v0.5.0 have no `lab_version` and read as `null`.

## v0.4.0 — 2026-08-12

- Closed all seven code-side records from the GCP stage-2 gap list, plus a `LAB_REPO_DIR`
  follow-up and the fixes from a high-effort code review.
- **Security:** `.env` was being rsynced to every remote box on every cloud — SkyPilot's
  exclusion uses `.skyignore` *instead of* `.gitignore`, so being git-ignored never protected it.
  Now excluded, asserted against SkyPilot's own exclusion logic.
- **Cost-safety:** `reconcile`'s GCP passes match SkyPilot's real node shape rather than a bare
  `lab-` prefix, so `--apply` cannot delete a shared project's unrelated `lab-*` resources.

## v0.3.0 — 2026-08-12

- GCP placement: `--region`/`--zone` pins validated pre-launch, `--price-cap` enforced by
  SkyPilot's optimizer, a capacity memo so a sweep's later shards skip just-exhausted zones, and
  per-cloud provision timeouts.
- Pricing turned honest: estimates are bands and guardrails read the ceiling. The unpinned
  catalog lookup returned the region *minimum*, which made admission control systematically
  permissive.
- `lab doctor` preflight: credentials, project, billing, APIs, IAM and quota checked before a
  launch costs a provision. Verified live — 6/6 integration, a real spot CPU job, zero leaks.

## v0.2.2 — 2026-08-06

- `sweep-aggregate --row-key` override; a real headline sweep verified aggregating mechanically.

## v0.2.1 — 2026-08-06

- Composite `--row-key` for one-row-per-(seed, α) result layouts, ending hand-aggregation of
  headline data.
- `fetch_artifacts` degrades gracefully when the `r2` extra is absent.

## v0.2.0 — 2026-08-05

- GCP as a third compute cloud (`--cloud vast|do|gcp`, CPU + GPU, dual teardown channels).
- Leak-signal chain closed end to end (MCP `status`/`wait`/`reconcile`, dead-supervisor blind
  spots).
- Config-consumption handshake: unconsumed overrides fail closed.
- Partial-shard aggregation, `wait --fail-fast`, transient launch retry, `lab export`.

## v0.1.0 — 2026-06-17

- First tagged release: `lab confirm` (reproducibility gate), fail-closed provenance and reliable
  timeouts (P0-1/P0-2), and the DigitalOcean CPU backend (`--backend cpu`, P1-1).
