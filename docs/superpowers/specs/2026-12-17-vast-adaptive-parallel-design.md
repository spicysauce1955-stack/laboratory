# Embarrassingly parallel runs on Vast, with live cost/time optimisation — design

Status: draft, 2026-12-17. Approach B chosen by the user (rent Vast offers directly).

Lines marked **(call)** are decisions made while writing this document, not ones the user made.
They are proposals for the user to check.

## Intent

The user runs experiments with a **budget per experiment**. How long an experiment takes is set
mostly by **how much hardware runs it and how fast that hardware does the experiment's tasks**.
Today the hardware is guessed by hand or chosen by hourly price, and the lab only knows prices
(SkyPilot's catalog, live Vast offers), never how fast a machine does *this* experiment's work.
Cheapest per hour is not cheapest per result: a GPU at twice the price that runs three times as
fast wins.

The feature: for work that splits into independent tasks, the lab **measures dollars per unit of
work ("$ per cycle") on every machine it rents**, and **rents and releases Vast machines in real
time** — adding more of the best value while the run is going — so that a **fixed set of tasks
finishes as soon as possible without ever exceeding the budget**.

The motivating workloads are the user's SNN experiments. The feature must stay general: it never
knows what a task computes. The development and evaluation workload is a synthetic, checkable
**2048-bit modular-multiplication** experiment (see *Test experiment*).

When it is built, its benefit is **measured**: the same tasks and budget run with and without the
live optimisation, and the difference in time and money is reported (see *Evaluation*).

## Goals

1. **`--embarrassingly-parallel`**: one run = a fixed set of independent tasks executed by a fleet
   of Vast machines that each take the next task when free (no up-front split). With this flag
   alone the fleet is fixed: the user names the GPU model and the machine count. A **hard budget
   cap** applies.
2. **`--optimize`** (name is a proposal, **(call)**; requires `--embarrassingly-parallel` and
   `--budget`): the live loop. It measures $ per cycle per machine, rents the Vast offers with the
   best predicted $ per cycle while the projected total fits the budget, releases poor value, stops
   renting when a new machine can no longer pay off, and releases machines the moment no task is
   left for them.
3. **Objective, v1: fixed work, earliest finish within budget.** Stop when every task has a
   verified result.
4. **Hard cap (user decision).** Spend never exceeds `--budget`. If estimates prove wrong and the
   budget runs out with tasks left, everything stops and the run reports which tasks finished and
   which did not. It never overshoots to finish.
5. **No approval per rental.** The user approves the budget once when starting the run; after that
   the lab rents and releases on its own within it.
6. **The trial is the start of the run.** There is no separate benchmarking phase: the first
   machines get real tasks immediately, and their first minutes are both the measurement and
   useful work.
7. **A test experiment** (modmult, 2048-bit) with a CPU path and a GPU path, where the GPU path is
   chosen by a measured race between our own kernel and NVIDIA's CGBN library.
8. **An evaluation** that measures how much `--optimize` improves time and cost over the fixed
   baseline, with honest error bars.

## Non-goals (v1)

- **Open-ended work** ("as many tasks as the budget buys, by a deadline"). The user wants it later.
  v1 is built so it is an *additional stop rule and objective*, not a rebuild: the measurement, the
  predictor, the hand-out and the cap are shared; only "stop when the list is done" becomes "stop at
  budget or deadline" and the objective becomes "most verified cycles".
- **Clouds other than Vast.** The optimiser talks to an *offer source* interface so GCP/DO could be
  added, but only Vast is implemented.
- **Multi-GPU machines.** v1 rents single-GPU offers only (`num_gpus=1`) **(call)**: a task
  contract that must use N GPUs is a different problem, and single-GPU offers are the bulk of Vast's
  supply.
- **Vast interruptible (bid) instances.** v1 rents on-demand only **(call)**. Interruptible
  machines change the cost model (paused by a higher bidder) and are a later extension.
- **Running the loop on the always-on scheduler host.** Its redeploy is currently blocked. v1 runs
  the loop on the laptop; the design keeps the loop's state in R2 so it can move later.
- **Replacing SkyPilot elsewhere.** Ordinary `lab submit`/`lab sweep` on Vast are unchanged.

## Anti-goals (a failure even if it "works")

- Spending more than the budget, by any path — including the loop dying, the laptop sleeping, or
  the Vast API being unreadable.
- A machine left billing after the run (a leak), or a cleanup that destroys another project's
  machine (the 2026-08-20 incident class).
- Any long-lived credential (R2 keys, Vast API key) placed on a rented third-party host.
- A wrong answer counted as progress.
- An optimiser that silently does worse than the fixed baseline. The evaluation must be able to
  say so if that is what it finds.

## What exists today that this builds on (verified 2026-12-17)

- **How Vast rentals happen now:** SkyPilot's Vast adapter runs a live `search_offers` at launch
  with GPU name, count, RAM, disk and region, and rents `instance_list[0]` — Vast's default
  ordering (`order='score-'`), with **no price ordering and no reliability filter**
  (`sky/provision/vast/utils.py`). The lab's own price feed uses `reliability>0.95`
  (`lab.scheduler.price`), the launch does not.
- **The Vast SDK is already a lab dependency** (teardown fallback, price feed, `vast_balance`):
  `search_offers(query, type, order, limit, storage)`, `create_instance(id, image, disk, **kw)`,
  `destroy_instance(id)`, `show_instances()`.
- **Vast cleanup is by name:** the rental `label` carries the cluster name `lab-<slug>-<job_id>`;
  `lab reconcile`'s Vast pass and `_vast_destroy_matching` find rentals by it; ownership is
  proved via this `runs/` or `~/.lab/jobs/index.jsonl`, never by slug alone.
- **On-box lifetime bound:** `build_boot_watchdog`/`build_setup_script` arm a detached watchdog
  that ends the machine (`poweroff`) at a total lifetime; CLAUDE.md records that `poweroff` ends a
  Vast rental. This is SkyPilot-path code and needs adapting (see *Hard cap*).
- **Pull-based hand-out exists only on OpenShift** (`lab.workload` worker SDK + the in-cluster
  controller: items, leases, heartbeats, whole-or-absent results). Its *ideas* carry over; its
  transport (an HTTP controller the workers can reach) does not, because nothing on Vast can reach
  the laptop.
- **History that bears on the optimiser:** in the 2026-09 campaign 42% of 571 Vast launches died
  before running, and the rate depended on the GPU pool (RTX 4090 37%, 3090 55%, 5090 75%). A dead
  launch bills ~$0 but costs time. `DeadHostMemo` keys on Vast `machine_id`.
- **R2 is configured on the laptop only.** Today's machines never hold R2 credentials.

## Approaches considered

**A. Build on the existing SkyPilot path.** Each machine is an ordinary lab job; the optimiser
chooses GPU model and count. Reuses teardown, the on-box watchdog, reconcile and provenance as
they are. *Rejected:* the optimiser cannot choose the machine (SkyPilot rents Vast's first listed
offer), so per-machine $ per cycle can only steer by GPU model; each launch takes minutes through
the SkyPilot API server, so reacting mid-run is slow.

**B. Rent Vast offers directly in this mode — chosen.** The optimiser reads live offers and rents
the exact offer with the best predicted $ per cycle via the Vast SDK. Rentals return in seconds,
and the choice is real. The cost: this mode needs its own boot path for machines (image, code,
lifetime bound) and the safety nets must be proven to cover these rentals.

**C. Mixed (SkyPilot for the first machines, direct for the rest).** *Rejected:* two rental paths
in one run doubles the failure modes for no gain over B.

## Design

### The unit of work: a cycle

A **cycle** is the experiment's own unit of work (one 2048-bit modmult; for SNN, e.g., one
simulation step). The run needs, per task, how many cycles it is:

- `--work-key KEY` names the task parameter that holds its size in cycles (modmult: `x`, times the
  task's chain count — see *Test experiment*). Without it, all tasks are taken to be equal and the
  unit is "one task" **(call)**.
- While running, the entrypoint logs cumulative cycles done with the existing
  `log_metric(name, value, step)`; `--cycles-metric NAME` names that metric **(call)**. This is
  the in-task progress signal and the early speed estimate before the first task finishes. An
  entrypoint that never logs it still works: speed is then known only from finished tasks.

**$ per cycle, per machine** = dollars billed for that machine so far ÷ **verified** cycles it has
delivered. The billed side counts the whole rental, including boot, per-task start-up and idle
time, because that is what is paid for. Before a machine has finished a task, its in-task rate
(`cycles-metric` over time) and its hourly price give a provisional figure.

### Tasks and the experiment contract

Tasks come from the same syntax as sweeps: `--seeds` and/or `--grid`; each point is one task. The
**Experiment Contract is unchanged**: the machine runs the committed `uv run` entrypoint once per
task with the task's overrides and `$LAB_SEED`, it writes into `$LAB_RUN_DIR`, logs metrics, exits
non-zero on failure **(call)**. This keeps the feature general — an SNN entrypoint that already
works with `lab sweep` works here — at the cost of one process start per task, which is measured
inside $ per cycle rather than hidden. (A persistent-process SDK like `lab.workload.items()` would
remove that cost; it is a later option, not v1.)

`--embarrassingly-parallel` lives on **`lab sweep`** (and the MCP `sweep` tool), since a sweep is
already "many points of one entrypoint" **(call)**. Parity is enforced by
`tests/test_cli_mcp_parity.py`.

### The worker on each machine

A small program shipped with lab (`lab` package, standard library plus what the job's locked env
provides) runs on each rented machine **(call)**:

1. **Boot:** arm the lifetime bound first (see *Hard cap*), then install uv, fetch the code bundle,
   `uv sync` the locked env.
2. **Loop:** read its assignment; run the entrypoint for the assigned task; while it runs, publish
   progress (cycles done, last log line) as a heartbeat every ~15 s; on exit, upload the task's
   outputs and a result record (exit code, cycles, file checksums); read the next assignment.
3. **End:** on "release" in its assignment, or no assignment update from the loop for the
   dead-man period, or its budget slice running out: stop the entrypoint and destroy its own rental.

### Coordination through R2, one writer per key

Nothing on a Vast machine can reach the laptop, so all coordination goes through R2 objects under
`runs/<run_id>/` **(call: layout details left to the builder)**:

- `assign/<machine>.json` — written **only by the loop**: the current task (or "release"), and a
  loop heartbeat timestamp the worker's dead-man switch watches.
- `status/<machine>.json` — written **only by that machine**: heartbeat, progress, current task.
- `results/<task>/<attempt>/…` — written **only by the machine that ran that attempt**.

One writer per key means no conditional writes or locks are needed.

**No credentials on the host.** Machines get **pre-signed URLs** only: GET for their assignment
key and the code bundle, PUT for their status key and for each assigned task's result keys (handed
out in the assignment). Pre-signed S3 URLs live at most 7 days, so **a v1 run is capped at 7 days**
**(call)**. The Vast API key never leaves the laptop; self-destruction uses whatever per-instance
mechanism Vast provides (see *Hard cap*).

### The live loop

A detached background process on the laptop (like today's SkyPilot job supervisors), one per run,
ticking every ~30–60 s **(call: interval left to the builder)**. Each tick:

1. **Read** every machine's status; fold in billed cost (the rental's `dph_total` × time, plus
   storage; use Vast's per-instance billed figure if the API exposes one).
2. **Verify** newly uploaded results (checksums; for modmult also the `pow()` check — see
   *Wrong answers*). Only verified cycles count.
3. **Hand out**: give each idle machine the next task. A machine silent past the lease period loses
   its task back to the queue.
4. **Predict** $ per cycle for offers not yet rented, from machines already measured — same GPU
   model first; host features (CPU cores, reliability) as secondary factors **(call: model form
   left to the builder, but it must be simple and explainable in the decision log)**.
5. **Decide** rentals and releases (below), and **record every decision with its reason** in the
   run's decision log.

#### Decision rule (fixed work)

- **Projected total** = spent so far + what the current fleet will cost to finish the remaining
  cycles at its measured rates + boot cost of any machine being added.
- **Rent** the offer with the best predicted $ per cycle when all hold: projected total with it
  stays within `budget × (1 − reserve)` (reserve 10% **(call)**); the remaining work is long
  enough for a new machine to pay back its boot time; the run is under `--max-machines`
  (a safety ceiling, default 20 **(call)**).
- **Release** a machine (after its current task) when no unassigned task remains, or when the
  projected total would exceed the budget and dropping the worst-value machine fixes it.
- **Exploration:** the run starts with a small spread — one machine each of the K GPU models with
  the best predicted value (K≈4, **(call)**) — and afterwards rents unmeasured models only within
  an exploration allowance (≈10% of the budget, **(call)**). Without a measurement a GPU model is
  only a guess, and Vast's own speed score (DLPerf) is a deep-learning benchmark, not this work.
- **Offer filters, always on:** single GPU, `reliability ≥ 0.95` (as the price feed), rentable,
  enough disk, a CUDA version the image needs, and not struck out in `DeadHostMemo`.
- **Near the end:** stop renting when the remaining time is under a multiple of the measured boot
  time; machines without a task are released immediately.

### Hard cap, in layers

The cap must hold even if the loop, the laptop or the Vast API fails:

1. **The loop's projection** keeps the reserve and never rents past it.
2. **Each machine's budget slice.** At rental the loop allots the machine a slice of the
   uncommitted budget; slices never sum past the budget. The worker knows its slice and its hourly
   price and **ends its own rental when the slice is spent** — no loop needed. The loop can extend
   a slice through the assignment when the budget allows.
3. **Dead-man switch.** A worker that sees no loop heartbeat in its assignment for N minutes
   (≈10, **(call)**) ends its own rental.
4. **At the cap**, the loop destroys every machine and marks unfinished tasks.

**How a machine ends its own rental must be verified before anything else is built on it.**
CLAUDE.md says `poweroff` ends a Vast rental; inside a Vast container that needs proving with a
real rental (does billing stop? does storage keep billing?). If Vast provides a per-instance key
for an instance to destroy itself, prefer it. This is the first spike (see *Build order*).

### Ownership and cleanup

- The run is a job in this project's `runs/` (and `~/.lab/jobs/index.jsonl`) with a normal job id.
- Each rental's Vast `label` is `lab-<slug>-<run_id>-m<NN>` **(call)**. `parse_cluster_name` and
  the Vast reconcile pass must accept the machine suffix and prove ownership through the run id
  exactly as today; a test pins that another project's run is never destroyed.
- `lab reconcile` finds orphaned machines of a dead run like any other leak.
- `teardown_status`, `lab wait` exit codes (3 failed / 6 unknown) and the spend block of
  `lab list` apply to the run as a whole: a run's teardown is `ok` only when every rental is
  confirmed destroyed.

### Provenance and reporting

The run manifest records the code ref (FR-B1, same fail-closed rules), the task set, the budget
and flags, and the **fleet history**: every rental (offer id, `machine_id`, GPU, CUDA, price,
start/stop, cycles delivered, $ per cycle, how it ended) and the decision log. `lab status` shows
progress (tasks verified / total, cycles), spend vs budget, the fleet and projected finish. Results
land in `runs/<run_id>/` like a sharded sweep's, so `sweep-aggregate` style collection applies.

### Failures

- **Dead launch** (no heartbeat within the boot allowance): destroy, strike its `machine_id` in
  `DeadHostMemo`, count the lost time against that GPU model's prediction.
- **Machine dies mid-task:** the task returns to the queue after the lease; at most 3 attempts per
  task, then the task is marked failed **(call)**.
- **Wrong answers:** a machine with a result that fails verification is destroyed, never rented
  again (`machine_id`), and all its unverified results are redone.
- **Vast API unreadable:** no new rentals until it answers; it never blocks destruction attempts;
  an unconfirmed destroy is `unknown`, never success (as today).
- **Laptop asleep or loop dead:** layers 2 and 3 of the hard cap end every machine; on restart the
  loop resumes from R2 state.

## Test experiment: 2048-bit modmult

A fixture in this repo, in **its own small uv project** (`experiments/modmult/`) so the GPU
stack never enters the lab's own lock (NumPy `<2` pin, packaging guard) **(call)**.

- **A task:** a seeded 2048-bit odd modulus `m` and multiplier `a` (fixed per run), and a batch of
  `B` independent chains each starting from a seeded value `r0`; each chain computes
  `r ← r·a mod m`, `x` times. Task size in cycles = `B·x`. `x` varies per task when the test needs
  uneven tasks.
- **Speed is reported as modmults per second** (the user's metric): cumulative modmults logged via
  `log_metric`, which is also the run's `--cycles-metric`.
- **Checkable:** the result of each chain equals `r0·pow(a, x, m) mod m`, which Python computes in
  milliseconds. Each task self-checks a sample of chains before reporting; the loop re-checks a
  sample independently (it can, because the check is cheap) **(call)**.
- **CPU path:** GMP via `gmpy2`, one process per core.
- **GPU path:** both of these are built, raced, and the faster kept (user decision):
  - **Our own kernel**, compiled on the machine at start for its exact GPU generation (CuPy /
    NVRTC), Montgomery multiplication on 32-bit limbs (64 limbs for 2048 bits) with explicit carry
    chains in PTX, no division in the loop, and a **start-up autotune** over threads per number
    (1, 4, 8, 16, 32) and block size that keeps the fastest configuration for that card, cached on
    disk. This is how it stays fast across generations without hand-tuning each one (user
    requirement: optimised for various NVIDIA hardware).
  - **NVIDIA CGBN** (archived; may need small fixes for current CUDA); needs `nvcc`, so a CUDA
    *devel* image.
  - **The race:** both on at least four generations — Turing (T4), Ampere (RTX 3090), Ada
    (RTX 4090), Blackwell (RTX 5090) — every result checked against `pow()`. One winner everywhere
    → keep only it. Split by generation → keep both and choose by compute capability at start.
    Estimated ~$5 of Vast time; **asked before renting**.
- The task uses the GPU when present, otherwise the CPU path **(call)**.

## Evaluation

Measures how much `--optimize` improves time and cost.

- **Same tasks, same budget**, two runs:
  - **Optimised:** `--embarrassingly-parallel --optimize --budget B`.
  - **Baseline (fixed rule, user decision):** `--embarrassingly-parallel` with the cheapest GPU
    model per hour on Vast at launch time, and as many machines as `B` pays for over the time the
    paired optimised run took. This measures the optimiser against choosing by hourly price, which
    is what the lab does today.
- Because the baseline's size depends on the optimised run, **each pair runs optimised first,
  baseline immediately after** **(call)**.
- **Three pairs**, reporting each pair and the spread, not only the mean: Vast's market moves and
  dead launches are random, so one pair mostly measures luck **(call)**.
- **Measured:** time to the last verified task, dollars spent, achieved $ per cycle, cycles per
  second over time, dead launches, every answer checked.
- The workload is sized so an optimised run takes roughly 30–60 minutes at the chosen budget
  **(call)**.
- The evaluation harness is a script plus a written report under `research/`, not a product flag.
- **Total cost (6 runs × B + the kernel race + development runs) is shown to the user and
  approved before anything is rented.**

## Constraints

- **Cost safety first** (FR-C2): every rental is bounded on the box itself; teardown and
  reconcile cover these rentals; `failed` stays rare and `unknown` is never read as success.
- **Secrets** never in repo, manifests, logs (FR-J1) — and never on a rented host (pre-signed URLs
  only).
- **Tests never touch real infrastructure**: Vast and R2 are faked (the conftest already refuses
  real clients); anything live is `live_cloud` and `LAB_TEST_LIVE=1`.
- CLI and MCP stay thin shells over `lab.core.Lab`; parity test covers the new flags.
- `ruff check` (100 cols) and `mypy --strict` on `src/lab`; **no `ruff format`**.
- Unattended use never waits on a prompt; `--yes`-style flags where a confirmation exists.
- Anything `lab` needs on the machine must be a real dependency or extra of the package
  (`-m packaging` guard); fixture dependencies live in the fixture's own project.
- Diagnostics to stderr; stdout carries JSON.

## Build order (proposal)

1. **Spike: a direct Vast rental ending itself.** One cheap rental, prove how it destroys itself
   and that billing stops; confirm pre-signed R2 URLs work from inside it. (Paid, ~cents; asked
   first.)
2. Modmult fixture, CPU path, with the `pow()` check — fully local.
3. Worker + R2 coordination + loop with a **fixed fleet** (`--embarrassingly-parallel`), all against
   fakes, then one small live run.
4. The optimiser (`--optimize`): predictor, decision rule, exploration, decision log — against a
   simulated market in tests, then live.
5. GPU kernels and the race (paid, asked first).
6. Evaluation (paid, asked first) and its report.

## Left to the builder

Tick interval and lease period; R2 key layout details; the Vast image(s); the predictor's exact
form (simple and explainable); how slices are extended; CLI help text; kernel internals beyond the
requirements above; how the worker is shipped to the machine (as long as no credential goes with
it).
