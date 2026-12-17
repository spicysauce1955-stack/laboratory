# Vast fleets (`lab sweep --embarrassingly-parallel`)

Run every (grid cell, seed) of a sweep as an independent **task** of **one fleet run**. The lab
rents Vast machines directly (no SkyPilot), hands each machine one task at a time through R2,
checks every result, and stops everything at a hard **budget**. One run id holds the whole
sweep. Use it when the tasks are independent and the number of tasks dwarfs the number of
machines, so a few machines can work through thousands of tasks.

```bash
# a fixed fleet: 4 x RTX 4090, $12 hard cap, 30 min per task
uv run lab sweep -c "python experiments/capacity.py" \
  --grid alpha=0.5,1.0,2.0 --seeds 0-199 \
  --embarrassingly-parallel --accelerators RTX4090 --machines 4 \
  --budget 12 --timeout 30m --verifier checks/capacity.py:check

# the loop decides the fleet: rents/releases live to finish soonest within the budget
uv run lab sweep -c "python experiments/capacity.py" --seeds 0-999 \
  --embarrassingly-parallel --optimize --max-machines 20 --budget 40 --work-key K
```

The sweep prints the budget to stderr and asks. With no terminal it exits **4** unless you pass
`--yes`; the MCP `sweep` tool needs `yes=True`. Output: `{sweep_id, count: 1, job_ids: [run_id]}`,
and `sweep_id` equals the run id. Watch the run like any job: `lab status`, `lab wait` (and
`lab wait --sweep <id>`), `lab list`, `lab logs`, `lab cancel`, `lab fetch`. `lab status` carries
the run's `fleet` block (`tasks_verified`/`tasks_total`, `spent_usd`, `committed_usd`,
`machines_live`), and while the run is live its `estimated_running_usd` is `fleet.spent_usd`.

Prerequisites: the `fleet` extra, a Vast API key, and R2 configured, because every byte between
the laptop and the machines goes through the bucket. `lab doctor --cloud fleet` checks all three.

## Flags

| Flag | Meaning |
|------|---------|
| `--embarrassingly-parallel` | Run this sweep as one fleet run. |
| `--budget USD` | **Required.** Hard cap for the whole run. At the cap every machine is destroyed and unfinished tasks are reported. |
| `--accelerators M` | One GPU model, count 1 (fixed mode requires it). |
| `--machines N` | Fixed-fleet size (required without `--optimize`). |
| `--optimize` / `--max-machines N` | The decision core rents and releases live; at most N machines at once (default 20). |
| `--timeout` | **Per task.** |
| `--disk-size` | **Per machine**, in GB. |
| `--image` | Machines' container image (default `vastai/base-image:cuda-12.8.1-auto`). Its CUDA version also sets the minimum CUDA a host must offer. |
| `--uv-project DIR` | uv project (relative to the repo) each task runs in (default `.`). |
| `--work-key K` | Grid key whose value is a task's work in cycles, used to plan (default: 1 cycle per task). |
| `--cycles-metric NAME` | Metric the entrypoint logs as cycles done, for live per-machine rates. |
| `--verifier file.py:func` | `func(result_dir: Path) -> bool`, run **on the laptop** for every result. |
| `--yes` / `-y` | Accept the budget without a prompt. |

Flags that mean nothing here are **refused**, never dropped. That covers `--price-cap`,
`--region`, `--spot`, `--shard-size`, `--sweep-max-cost`, `--backend` and `--cloud` other than
`vast`, and a GPU count above 1. A silently dropped cap is the 2026-08 failure shape.

**GPU names.** Vast spells models with a space (`RTX 4090`, `H100 SXM`). `RTX4090`, `RTX_4090`,
`rtx_4090` and `"RTX 4090"` all reach Vast as `RTX 4090`: underscores become spaces, a missing
space after `RTX`/`GTX` is inserted, and a `:1` count is dropped. Any other model must be given
in Vast's own spelling. A name Vast does not know matches **no offer**. The run then rents
nothing, notes `no rentable offer` in its decision log (`lab logs`), and spends $0. After **30
minutes** with work pending and no machine alive or committed it ends `failed` / `no matching
offers for 30m (…)`, with the cause in the parentheses: nothing matched, every offer was
refused, or the offer search or listing kept failing.

## What a task is

Each task runs on a machine as

```
uv run --frozen --no-default-groups --project <uv_project> <command> <key=value overrides…>
```

from the root of the run's code bundle (the committed tree at submit, plus the dirty diff,
exactly as for other backends). It runs in its own process group with `LAB_RUN_DIR`,
`LAB_RUN_ID`, `LAB_TASK_ID`, `LAB_SEED` and `LAB_ATTEMPT` set; the seed travels as `LAB_SEED`,
not as an override. The Experiment Contract is unchanged: write outputs to `$LAB_RUN_DIR`, log
metrics through `log_metric`, and exit non-zero on failure. `--timeout` ends a task with exit 124.

- **Do not prefix the command with `uv run`.** The worker adds its own; one leading `uv run` is
  stripped if you write it anyway.
- `--frozen` means `uv.lock` must be committed and current. `--no-default-groups` means
  dependency groups (`dev`, …) are **not** installed; anything a task imports must be a real
  dependency.
- A task's whole `$LAB_RUN_DIR` comes back. Keep it small: every byte crosses Vast's network and
  R2.

## Results and verification

A machine uploads `result.tar.gz`, then `result.json`, which carries a sha256 for every file.
The JSON is written last, so its presence means the tar is complete. The loop checks each new
result once:

1. it accepts only exit code 0 from the run it assigned (same task, attempt and machine);
2. it streams the archive to disk, stopping at the size its record allows (the listed files plus
   tar and gzip overhead). An archive bigger than that is a wrong result;
3. it checks every listed file against its sha256 (always);
4. it runs `--verifier` when one is given. The verifier is loaded from the repo with
   `importlib`, must be stdlib-only, and gets the extracted result directory.

**Writing a verifier.** It must answer with an actual `True` or `False`. Return `False` for
output it cannot parse or does not like: that is how the result is judged wrong. Anything else
ends the run `failed` as a fault in the verifier, with no machine struck. That covers an
exception (`verifier raised: …`) and a value that is not a bool, such as `None` from a
forgotten `return` (`verifier returned NoneType, not a bool`). The distinction matters: a
verifier that said "no" for its own bug would destroy and strike every healthy machine in turn.

A check runs in its own thread, at most two at a time. A tick waits up to `min(60 s, lease/5)`
for the checks **it started**, and only polls checks started by earlier ticks, so one slow
result does not hold every tick. A check that takes longer is **not restarted**: it keeps
running and a later tick collects its verdict. A result JSON that cannot be read for a tick is
no news: the check in flight is kept. A result that cannot be decided on this side is retried
on a later tick, for example because R2 or the local disk keeps failing. If it is still undecided 30
minutes after its first check, the run ends `failed` / `result of <task> attempt <n> could not
be verified for 30m (…)`: that fault is on this side, so renting more machines would not fix it.
On a stop, no new check starts, so the destroys go out first.

A **wrong** result (an oversized archive, a checksum mismatch, or a verifier returning `False`)
is never kept. The machine that produced it is destroyed and **struck** in the dead-host memo,
keyed by Vast's physical `machine_id` so a re-rent of the same box is skipped. The task is
retried elsewhere, up to 3 attempts. A **verifier that raises or returns a non-bool** is a fault
in the verifier, not the machine: no machine is struck or destroyed for it, and the run ends
`failed`. A verified result is moved to `runs/<run_id>/tasks/<task_id>/`, which is what
`lab fetch` returns. A task id that is not a safe directory name gets a short hash suffix
(`a_b~1f2e…`). A move that fails is retried, and the output is never deleted until it has
arrived.

## Money

`--budget` is a **hard cap on what the run commits**. Each machine holds a *slice* of the budget
that pays for its time up to its deadline **plus Vast's billing tail** (Vast keeps billing 1-4.3
min after a delete; 5 min is reserved). Slices come only from the uncommitted budget, so no rent
or extension can take the committed total past the cap. A machine billing above its offer gets a
shorter deadline instead of overspending. The run stops when what it has spent (ended machines
with their tail, live ones up to now) reaches the budget, or when committed money exceeds it
(evidence that a machine outlived its slice).

**What `spent_usd` counts:** Vast's billed hourly price (`dph_total`, read from the live
instance) times each machine's time, plus the billing tail. It is the run's single money figure:
`manifest.fleet.spent_usd`, `lab status`'s `fleet` block, `lab list`'s spend block and the
decision log all read the same `FleetState`.

**What it does not count: bandwidth.** Vast bills internet transfer per GB separately, and the
lab does not meter it, so **bandwidth is excluded from `spent_usd`** and from the budget.
Instead, offers are filtered to at most **$0.02/GB upload and $0.02/GB download**
(`MAX_INET_COST_PER_GB`), which bounds it: per machine, roughly (bundle size + image layers it
pulls + everything it uploads) x $0.02. The cap is `VastFleet.search`'s default
(`max_inet_up_cost_per_gb`/`max_inet_down_cost_per_gb`), applied both in Vast's query and again
locally.

## How a run ends

| `status` | `end_reason` (examples) |
|----------|-------------------------|
| `succeeded` | `all 600 tasks verified`: only when **every** task verified |
| `failed` | `budget exhausted: 412/600 tasks verified (spent $40.0000 … reached the $40.00 budget)` |
| `failed` | `tasks failed: 598/600 tasks verified (all 600 tasks terminal: 598 verified, 2 failed)` |
| `failed` | `stopped to protect the budget: …` (committed money exceeded the cap) |
| `failed` | `fleet loop stopped by SIGTERM: 37/600 tasks verified` |
| `failed` | `no matching offers for 30m (…): 0/600 tasks verified` |
| `failed` | `verifier raised: ValueError: …: 37/600 tasks verified` |
| `failed` | `verifier returned NoneType, not a bool: 0/600 tasks verified` |
| `failed` | `fleet loop never started: could not record its pid (…)`: refused, nothing rented |
| `cancelled` | `cancelled by user: 37/600 tasks verified` |

A loop that refuses to start rents nothing. Its `end_reason` leads with the backend's
never-started marker, which the evaluation harness reads as "measured nothing". Refusal causes
include an unreadable spec, a pid that cannot be recorded, a verifier that cannot be loaded,
and clients that cannot be built. Another is an onstart script that cannot be built: the loop
builds the longest one the run can need before its first rent, and refuses one over the plan's
3,500-character budget (Vast's own limit is 16 KB).

Every end goes through the same teardown. The loop destroys every rental of the run, then
re-reads the run's own listing (up to 5 rounds, 30 s apart, re-destroying whatever is still
listed). The spacing holds even after a signal, because Vast's listing lags a destroy. A machine
whose destroy reply was lost is closed by a second empty listing, with its billing tail counted,
so the final `spent_usd` and `machines_live` are right.
`teardown_status` is written **in the same manifest update** as the terminal status:

- `succeeded`: a readable listing showed none of the run's rentals.
- `failed`: Vast definitively refused a destroy. Check Vast, then `lab reconcile`.
- `unknown`: the outcome could not be read (a destroy timed out, or the listing was unreadable
  or still showed a rental after 5 rounds). The machine may be gone or may be billing; verify on
  Vast. `lab wait` exits 6.

`teardown_detail.via` is `fleet loop teardown` (or `fleet loop: nothing was rented`) when the
loop ended the run itself. If the loop process **dies**, the next `lab status`/`lab wait`/
`lab cancel` runs the backend's own anchored destroy round and finalizes `failed` /
`fleet loop died` with `via` `fleet destroy round (…)`. These markers are distinct on purpose:
the evaluation harness reads the backend's as "this run measured nothing".

**Stopping.** `lab cancel <run_id>` writes `runs/<run_id>/fleet_stop`. The loop honours it on its
next tick (30 s), and also before its first rent, so a cancel right after submit rents nothing.
It then tears down as above and ends `cancelled`. A manifest made terminal elsewhere also stops
the loop.

## Machines bound their own lives

The laptop is not the only safeguard. Each machine's worker arms a watchdog before anything else
and **deletes its own rental**:

- at its `deadline_at`, which the loop rewrites every tick (extended as slices are extended,
  shortened when the billed price is above the offer), even mid-task; and
- when the loop looks dead: the loop's heartbeat in the assignment is older than `deadman_s`
  (600 s) by the box's clock, *or* the box has not seen it advance for that long.

So a laptop that sleeps, loses its network or crashes stops paying within about 10 minutes, at
the cost of the run. **Keep the laptop awake for the run's duration** (`caffeinate`,
`systemd-inhibit`).

The loop's clock is the wall time at start plus elapsed time (`CLOCK_BOOTTIME` on Linux, so a
suspend counts). A wall-clock jump (NTP, a manual change) is logged to the decision log and
stderr and moves no deadline. Every R2 call the loop makes is bounded (connect 10 s, read 30 s,
2 retries), so no single call hangs. One call can still take about 100 s, and a tick makes
several, so a slow or failing bucket can stretch a tick well past a machine's lease. A long R2
outage is covered by the workers' dead-man on the loop's heartbeat (above), at the cost of the
run. If the loop process itself crashes, the error is logged redacted to `fleet_loop.log`, and
the next `lab status`/`lab wait`/`lab cancel` cleans up as for a dead loop. Rentals are never
sent secrets: the create call's `env` is empty.
A machine gets pre-signed R2 URLs scoped to this run's keys, valid for `max_run_s + 1 h` and
capped at R2's 7-day maximum. A run therefore cannot outlive its URLs: every machine's deadline
is capped at its rent time plus `max_run_s` (default 7 days minus 1 hour).

## The run's own machines, and nothing else

The loop sees only instances labelled with **this run's** label (`VastFleet.instances_for_run`,
an anchored match). Other runs, other projects and anything else on the shared Vast account never
enter its state and are never destroyed by it. A listing that cannot be read whole (a failed page,
a repeated page token, the page cap) is an error, never a shorter list. In that case the loop
rents nothing that tick and destroys nothing on the listing's say-so. A rent whose outcome is
unknown (timeout, 5xx) keeps its slice committed and is **adopted** when the label sweep finds the
instance; only Vast's explicit refusal counts as "nothing was rented". An instance carrying this
run's label that no machine of the run holds is destroyed on sight.

`lab reconcile` protects a running fleet run's machines while its loop is alive. Once the loop is
dead they are this store's orphans, and `--apply` finalizes the run through the same anchored
destroy round.

## Files

Under `runs/<run_id>/`:

| File | What |
|------|------|
| `manifest.json` | `fleet` block: `loop_pid`, `tasks_total`/`tasks_verified`, `spent_usd`, `committed_usd`, `machines_live`, `stopped_reason` |
| `fleet_spec.json` | The run's spec (tasks, budget, mode, timings) |
| `fleet_state.json` | `FleetState`: every machine and task attempt; the source of truth for money |
| `fleet_decisions.jsonl` | Every rent/assign/extend/release/destroy/stop with its reason (`lab logs`) |
| `fleet_loop.log` | The loop process's stderr, redacted: credentials such as the `api_key` vastai-sdk puts in its URLs, and pre-signed query strings |
| `fleet_stop` | The cancel marker |
| `tasks/<task_id>/` | Verified outputs |

In R2, under `fleet/<run_id>/`: `spec.json`, `state.json`, `decisions.jsonl`, `bundle.tar.gz`,
`worker.py`, `machines/<mNN>/{assignment,status}.json` and
`results/<task_id>/<attempt>/result.{tar.gz,json}`.
