---
name: laboratory
description: "Run/execute a reproducible ML or compute experiment via the lab runner (MCP tools / `lab` CLI) — in this project this is the right way to actually launch a training/experiment job, not running the script directly. Use when the user wants the work done, not just discussed: run, submit, or kick off an experiment; sweep a grid over hyperparameters/seeds and report which config won; shard a large-seed sweep into independently-bounded per-seed sub-jobs and aggregate one per-cell result (sweep-aggregate / sweep-retry); put a job on a remote GPU (RTX 4090 on Vast.ai via SkyPilot; T4/L4 on GCP) or a cheap remote CPU box (DigitalOcean/GCP, --backend cpu), cap its cost or runtime; REGISTER/schedule an experiment for later — run tonight/off-hours, run when a GPU price drops, run after another job, queue/hold/cancel deferred runs while the laptop is closed; stream live metrics and kill a diverging run early; fetch results/artifacts; reproduce a prior run or verify a result still reproduces (lab confirm); export a committable provenance bundle for the paper (lab export); diagnose a billing/teardown leak ('am I still being charged?', stuck Vast rental, `lab wait` exit 3); check whether anything is actually running right now, machine-wide, before an action that could disturb a live job (lab ps); or read back the lab's own event ledger — what have I already tried this session, why did that submit/sweep actually fail, which failures keep recurring and what have they cost (lab history / lab report); or run a growing, tracked set of work items on OpenShift and fetch verified results (lab workload). Triggers: lab submit, lab sweep, lab sweep-aggregate, lab sweep-retry, lab wait, lab confirm, lab export, lab lint, lab register, lab queue, lab scheduler, lab reconcile, lab ps, lab history, lab report, lab workload. Skip for merely writing an experiment script or reading saved results."
metadata:
  version: "0.15.1"
  last_updated: "2026-08-19"
  status: active
---

# Laboratory — Remote Experiment Runner

This skill teaches you to drive the **lab** — an experiment-agnostic remote job
runner installed into this project as a dependency. The lab handles: submitting
a job without blocking, watching its metrics live, sweeping a grid, fetching
durable artifacts, and pinning everything to a reproducible manifest (commit +
uv.lock + config + seed). Provenance is pinned against **this project's** git
history, not the lab's.

You will normally use the **MCP tools** (`mcp__lab__*`) registered by this
project's `.mcp.json` (written by `lab init`). For push-notify (block-until-done as a background task), use the
**CLI** `uv run lab wait` — the MCP `wait` tool is deliberately bounded (default
600s) and is only for short waits.

## 1. When to use this skill

Invoke this skill when the user asks (in any phrasing):

- "Run / submit this experiment" (especially with a seed, grid, or GPU).
- "Sweep over K / alpha / seeds" (parameter grid).
- "Shard a big-seed sweep so each chunk has its own timeout" / "split the 32
  seeds into sub-jobs and stitch one result back together" (sharded sweep — §4
  `sweep(seeds=…, shard_size=…)` + `sweep-aggregate`).
- "Watch the run live and stop it if it's off-track" (live early-kill).
- "Fetch the results / artifacts of job `<id>`."
- "Reproduce job `<id>` / re-run with the same config" / "does this result
  still hold?" (`lab confirm`).
- "Export these results so they can be committed / cited" (`lab export`).
- Anything that wants a remote GPU (Vast.ai or GCP) or a cheap remote CPU box,
  or a cost-bounded job, or a manifest-tracked run.
- "Run this on the cluster's GPUs in the night/weekend windows" / "pause at the window close and
  resume" (OpenShift backend, §7b).
- "What have I already tried?" / "why did that submit fail?" / "what keeps
  breaking and what has it cost me?" — the event ledger (§4b, §6 I).

**Don't** invoke this skill for a one-off local sanity check that doesn't need
tracking — just running `uv run python experiments/foo.py` is fine.

## 2. Prerequisites (verify before first use)

Run from **this project's** root — the git repo whose commits the lab pins as
provenance and under whose `runs/` results land.

- **Sync deps.** `uv sync` installs what this project's `pyproject.toml` pins,
  including the `laboratory` version it depends on. Remote backends need the
  matching extras on that dependency; if a backend is missing, re-add it with
  the extras you need, e.g.
  `uv add "laboratory[skypilot,gcp,r2] @ git+https://github.com/spicysauce1955-stack/laboratory@vX.Y.Z"`
  (`skypilot` = Vast.ai, `do` = DigitalOcean, `gcp` = Google Cloud, `r2` =
  durable artifacts).
- **Remote creds (only for remote backends).** Machine-local, never committed —
  see `.env.example` in this project.
  - Vast API key in `~/.config/vastai/vast_api_key` (`--cloud vast`, the default).
  - GCP: gcloud ADC auth + project + GPU quota — see §7. Run `uv run lab doctor
    --cloud gcp` before spending money; it checks creds, project, billing, APIs,
    IAM and quota.
  - R2 (optional, for durable artifacts):
    - Creds in `~/.cloudflare/r2.credentials` (S3-compat: Access Key + Secret).
    - Env: `LAB_R2_ENDPOINT="https://<account>.r2.cloudflarestorage.com"` and
      `LAB_R2_BUCKET="lab-artifacts"`.
- **MCP server.** Registered by `.mcp.json` at this project's root, written by
  `uv run lab init`. Opening the project in Claude Code should offer the `lab`
  server; once enabled, the tools below appear as `mcp__lab__submit`, etc. If
  they are missing, run `uv run lab init --check`.
- **Git-ignored a secret? Re-run `uv run lab init`.** SkyPilot uploads the
  working tree minus `.skyignore` — and reads *only* that file once it exists,
  never `.gitignore`. A `.skyignore` that `lab init` created (first line
  `# lab-init: managed …`) is kept in step with the git-ignore each time
  `lab init` runs, and `lab init --check` fails until it is. A `.skyignore`
  without that line is the user's and is never edited; `lab init` then names
  the git-ignored paths it uploads (`skyignore_uploads`) — read that list before
  a remote run.
- **Dirty trees are captured, not lost (fail-closed provenance, FR-B1).**
  Manifests pin `HEAD`; if the tree is dirty the lab **auto-snapshots the
  uncommitted changes** (tracked diff + untracked files) and records a
  `diff_ref`, so the exact code is always reconstructable — it will never write
  `git_commit: null` or `git_dirty: true, diff_ref: null`. Pass `--no-dirty`
  (CLI) / `allow_dirty=false` (MCP) to refuse a dirty submit instead. Note the
  cache (`cache=true`) still only hits on a **clean** tree, and `lab confirm`
  still refuses a dirty producer — commit when you want cache reuse or
  confirmability. See the [provenance & timeouts guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/provenance-and-timeouts.md).

## 3. The Experiment Contract (spec §7)

If asked to *write* a new experiment, the entrypoint MUST:

| What the entrypoint does                          | How                                                |
|---------------------------------------------------|----------------------------------------------------|
| Read its run dir and seed from env                | `os.environ["LAB_RUN_DIR"]`, `LAB_RUN_ID`, `LAB_SEED` |
| Write outputs under `$LAB_RUN_DIR`                | All files (figures, checkpoints, tables) go here   |
| Log metrics incrementally                         | One JSON object per line into `$LAB_RUN_DIR/metrics.jsonl` (helper: `lab.metrics.log_metric(name, value, step)`) |
| Exit non-zero on failure                          | `sys.exit(1)` or raise                             |
| Accept grid overrides as `key=value` argv         | e.g. Hydra picks up `seed=3 K=200` from `sys.argv` |
| Report the config it actually consumed            | Write `$LAB_RUN_DIR/effective_config.json` (one call: `lab.experiment.get_overrides(known={...})`) |

**Optional: find which parameters pass a test.** `lab.search.grid_search(evaluate, {"name": [values]})`
runs your `evaluate` on every combination and writes each one that answered True to
`$LAB_RUN_DIR/hits.jsonl`, plus `search/tested` / `search/hits` progress to `metrics.jsonl`.
All model code stays in `evaluate`, so it works with any simulator. **In a sharded sweep, make the
seed the first grid key and summarise on it** — `hits.jsonl` alone leaves every seed looking
missing to `sweep-aggregate` (it reads only `results.csv`), so `sweep-retry` would re-buy them all:

```python
seeds = [int(s) for s in get_overrides(known={"seeds"})["seeds"].split(",")]  # "0,1,2,3"
grid_search(evaluate, {"seed": seeds, "gain": [0.5, 1.0, 2.0]}, summary_axis="seed")
```

`summary_axis="seed"` writes one `seed,tested,hits` row per seed to `results.csv`, zero-hit seeds
included, each as soon as that seed is done (so a shard killed at its cap keeps the seeds it
finished). Prefer this to calling `grid_search` once per seed; if you must loop, pass
`append=True`, or each call erases the previous seed's hits. An empty `hits.jsonl` means "nothing
passed" **only if the job succeeded** — a crashed or timed-out job leaves the same empty file.
`lab.search.find_boundary` narrows one numeric parameter to where the answer flips; it assumes a
**single** False→True transition (it cannot detect more) and writes nothing to `hits.jsonl` — its
return value is its only output. `lab.search.crosses_threshold(trace, threshold)` is a ready-made
True/False test for a trace.

**The config-consumption handshake (field-report #1).** A *succeeded* job whose argv
overrides were never consumed (no `effective_config.json`, or the file omits submitted keys)
is **flipped to `failed`** at the succeeded transition — a typo'd or stale key must not
silently run a different experiment than requested. `allow_unknown_config=true`
(CLI `--allow-unknown-config`) opts a legacy entrypoint out; better, pre-check it with
`uv run lab lint -c "<cmd>" --grid k=v [--seeds 0-31]` before a sweep. When the script declares
its keys with `get_overrides(known={...})`, lint checks the grid keys (and the `seeds=` key a
sharded sweep appends) against that declaration — exactly what the job will refuse at runtime
(`check: "declared"`); otherwise it greps for keys the source never mentions (`check:
"heuristic"`). Exits 1 on findings. A grid `seed` key is refused like any other by a script whose
`known` omits it.

A metric line is `{"name": "...", "value": <float>, "step": <int>, "wall_time": <float>}`.
The lab tolerates a half-written trailing line, so you can write line-by-line
and the metrics tool will still read cleanly.

**Reference template:** `experiments/example.py` (~40 lines, contract-compliant).

**For sharded sweeps (§4 `sweep` with `seeds`/`shard_size`)** the entrypoint additionally must:
read its assigned seed subset from a config key (default `seeds`, a comma list like `seeds=0,1,2,3`)
and emit **one row per seed** into a row-structured result file (default `results.csv`) that includes
a column identifying the seed (default `seed`). The lab row-concatenates those per-shard files into one
per-cell aggregate and uses the seed column to report present-vs-expected and name missing seeds. Both
the file and the column are overridable (`--results-file` / `--seed-column`). **Multiple rows per
seed** (an axis swept inside the job, e.g. one row per (seed, α)) are supported by declaring the
row identity at sweep time: `--row-key seed,alpha` — duplicates are then judged on the full key.
Guide: the [sharded sweeps guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/sharded-sweeps.md).

## 4. The MCP tool surface

All registered by the lab's MCP server (`lab mcp`). Each returns a
JSON-serializable dict.

### `mcp__lab__submit`
Submit one job. Non-blocking — returns immediately with the `job_id`.

| Input            | Type           | Notes |
|------------------|----------------|-------|
| `command`        | str (required) | e.g. `"python experiments/example.py"` |
| `backend`        | str            | `"local"` (default), `"skypilot"`, or `"cpu"` (cheap CPU box: 4 vCPU + 50 GB volume, DO by default) |
| `cloud`          | str            | SkyPilot cloud: `"vast"` (default) \| `"do"` \| `"gcp"`. `--backend cpu --cloud gcp` runs the cpu profile on GCP (spot allowed there; DO has none). GCP GPUs: `accelerators="T4:1"`/`"L4:1"`. |
| `disk_size`      | int            | Boot/attached volume GB (skypilot; sizes the DO volume) |
| `cache`          | bool           | If true and a prior identical-`(commit, command, config, seed)` succeeded job exists on a clean tree, reuse it |
| `seed`           | int            | Recorded + injected as `$LAB_SEED` |
| `code_ref`       | str            | Git ref to pin; default `"HEAD"` |
| `cpus` / `memory`/ `gpus` | int/str/int | Resource hints (memory like `"8"` GB) |
| `accelerators`   | str            | **Required for skypilot.** e.g. `"RTX4090:1"` |
| `timeout`        | str            | Wall-clock cap; `"30m"`, `"2h"`, `"45s"`. On overrun the job is killed, the machine torn down, and the manifest reads `status: timed_out`, `end_reason: "timed out after <N>s wall-clock cap"` |
| `with_pkg`       | list[str]      | Per-job extra runtime deps (e.g. `["scipy", "scikit-learn>=1.4"]`) — layered via `uv run --with` |
| `allow_dirty`    | bool           | Default `true` (dirty tree → snapshot the diff). Set `false` to **refuse** a dirty submit (FR-B1) |
| `allow_unknown_config` | bool     | Default `false`. `true` skips the config-consumption check (§3) for legacy entrypoints |

Returns: `{"job_id": "...", "cached": bool, "status": "queued"|"succeeded"|...}`.

### `mcp__lab__sweep`
Submit a Cartesian-product grid of jobs under one `sweep_id`. Same kwargs as
`submit`, plus:

| Input | Type | Notes |
|-------|------|-------|
| `grid` | dict[str, list] | e.g. `{"seed": [1,2,3], "K": [100, 200, 500]}` → 9 jobs |
| `seeds` | str \| list[int] | **Sharded sweep (P1-2).** A seed set as a range `"0-31"`, a comma list `"0,1,2"`, or `[0,1,2]`. Declares seeds as a first-class axis evaluated for **every** grid cell. |
| `shard_size` | int | Max seeds per sub-job. Each cell's `seeds` are split into shards of at most this size (`shard_size ≥ len(seeds)` ⇒ one shard per cell = today's behavior). `timeout`/`backend`/`accelerators` apply **per shard**. |
| `results_file` | str | Per-run row-structured result file to row-concatenate per cell (default `"results.csv"`). |
| `seed_column` | str | Column in `results_file` identifying each row's seed (default `"seed"`). |
| `row_key` | str \| list | Columns identifying a row when the job writes multiple rows per seed (e.g. `"seed,alpha"` for an inner α loop); duplicates judged on the full key. |

Grid values become `key=value` overrides on the experiment's argv (string-valued
— Hydra/typer coerce). If `seed` is a grid key, it sets each job's recorded seed.
It is an error to declare seeds in both `seeds` and a grid key (`seed`/the
seed-axis key). **`grid` is optional when `seeds` is given** — a pure seed sweep
needs no grid.

Returns (plain grid): `{"sweep_id": "...", "job_ids": [...]}`.
Returns (sharded, i.e. `seeds` given): `{"sweep_id": "...", "cells": [{coords,
cell_id, shard_job_ids, aggregate_ref, seeds_expected, seeds_present, status}, ...]}`.

### `mcp__lab__sweep_aggregate`
**Sharded sweeps only.** `{sweep_id, strict?, row_key?}` → row-concatenate each
cell's shards' `results_file` into one per-cell aggregate at `aggregate_ref`, and
return the cell view. **By default it also salvages partial rows** from terminal
*non-succeeded* shards (timed-out etc.) — those rows carry a `_shard_status`
column and the cell view lists them in `seeds_partial`; `strict=true` (CLI
`--strict`) aggregates succeeded shards only. **Idempotent** — safe to re-run as
shards finish; it is also the way to view current per-cell status (`status` is
`complete` iff every expected seed is present, else `incomplete` with
`missing_seeds` named — never reports a short aggregate as complete, never
discards recovered seeds). `row_key` (e.g. `"seed,alpha"`, CLI `--row-key`)
retrofits the row identity onto a plan created before `row_key` existed (pre-v0.2.1)
and persists it for future aggregates.

### `mcp__lab__sweep_retry`
**Sharded sweeps only.** `{sweep_id}` → resubmit **only** the missing seeds of
incomplete cells (skipping seeds already covered — including partial-salvaged
ones — or with an in-flight prior retry), then re-aggregate and return the
updated cell view.

> Note: `mcp__lab__sweep_status` remains the *outcome/cost* summary
> (states, preemptions, per-point spend) — it does **not** carry the per-cell
> seed view; use `sweep_aggregate` for that.

### `mcp__lab__status`
`{job_id}` → `{state, lab_version, started_at, ended_at, exit_code, end_reason,
cost, estimated_running_usd, last_log_line, teardown_status, sweep_id,
code: {git_commit, git_dirty, diff_ref}, mirrored, age_s, is_failed_launch,
failed_launch_reason}`. A running remote job shows
its spend-so-far (`estimated_running_usd`) and latest log line — enough to judge
"is it alive and worth its bill" from one cheap call. `lab_version` is the lab
release that produced the run (`null` on pre-0.5.0 manifests) — see §8.
States: `queued`, `running`, `succeeded`, `failed`, `cancelled`, `timed_out`,
`preempted`. Cheap to poll. **`teardown_status: "failed"` is the FR-C2 money
alarm** — call `mcp__lab__reconcile` immediately. Scheduler-launched (deferred)
jobs are read from the mirrored manifest (`mirrored: true`; may be a tick stale).

**Do not re-derive these two by hand — that is what the fields are for.**
`age_s` counts up while the job runs and then **freezes at its final lifetime**,
so "is this a runaway?" is `state == "running" and age_s > X`. Never compute a
job's age from `started_at` and your own idea of the current date: doing exactly
that, after an outage, once got two healthy jobs cancelled.
`is_failed_launch` means the job reached a terminal state *without ever really
running* (`failed_launch_reason`: `never_reached_up` / `transient_launch_error`
/ `price_cap_destroyed`) — it cost a slot and no money. It is **not** the same
question as `cost` being null. `cost: null` means *not known*; a job that ran at
a price we could not read is a real failure with a real bill, and the local
backend's `hourly_usd: 0.0` is a genuine zero. Treat an unfamiliar
`failed_launch_reason` as "some failed launch", never as `null`.

### `mcp__lab__wait`
`{job_ids?, sweep?, timeout?=600, interval?=10}` → `{all_terminal, teardown_leaks,
teardown_unconfirmed, jobs}`. Blocks up to `timeout` seconds. Non-empty
`teardown_leaks` = a paid machine may still be billing. For long runs prefer
`lab wait` as a background task (below); this tool is for bounded waits.

### `mcp__lab__confirm`
`{run_id, metric?, rtol?=1e-3, atol?, wait?}` → the **reproducibility gate (FR-B)**:
relaunch `run_id` fresh (no cache) from its pinned commit, compare the re-run's
final metrics against the original within tolerance → verdict
`"match" | "drift" | "rerun_failed"` with per-metric deltas. Refuses a
non-succeeded or **dirty** producer (no honest result to re-derive).
`wait=false` submits the re-run and returns `{confirm_id, verdict: "pending"}`.
CLI: `uv run lab confirm <run_id>`.

### `mcp__lab__export`
`{job_or_sweep_id, to, include_logs?}` → write the **committable provenance
bundle** to a directory: manifests + result tables + resolved configs + code
diffs (+ sweep plan/aggregates), tied together by an `index.json` with commits
and spend. The part of git-ignored `runs/` that belongs in version control next
to the paper; excluded blobs are listed under `skipped`, never silently dropped.
CLI: `uv run lab export <job|sweep_id> --to DIR [--logs]`.

### `mcp__lab__reconcile`
`{}` → the dry-run leak report. Multi-pass and cloud-aware: a Vast-direct pass
(`orphans`; skipped without vastai-sdk), a cloud-agnostic `sky.status` pass
covering DO/GCP clusters (`sky_orphans`), a DO detached-volume pass, a GCP
compute-API pass (`lab-*` instances + unattached `lab-*` disks), plus `ghosts`
and `unsupervised` (running jobs whose supervisor pid is dead — their clusters
are NOT counted as healthy). `ghosts` cross-checks every cloud's own SkyPilot
state, not just Vast rental labels (v0.10.0 — see Corrections below), and each
entry's cause is named in the additive `ghost_reasons: {cluster: reason}`.
Read-only: it never destroys anything — cleanup is
`lab reconcile --apply --yes` at the CLI (only `--apply` is CLI-only; the
dry-run report is right here).

### `mcp__lab__ps`
`{}` → `{"jobs": [{job_id, project, status, backend, cloud, supervised, started_at}, ...], "count"}`.
Every currently non-terminal job on this **machine**, across every project —
not just this one's `runs/`. `list` only sees this project's own jobs and
`reconcile` reports leaks, not a plain "what's running" list; neither answers
"is anything running right now, anywhere on this machine" (v0.10.0, closing a
real gap: both were checked during an incident and neither surfaced real
running jobs in a *different* project). `supervised` is `local` (a live local
supervisor), `starting` (just launched, not yet visible), `unsupervised` (the
local supervisor died — the job may still be billing with nobody watching it),
or `n/a` for any other backend. Local jobs are checked too: their runner is
their supervisor (`lab status <id>` then finalizes the job and stops its
experiment). Run this before anything that could
disturb a live job, not just `reconcile`/`queue list` — see §6.H.

### `mcp__lab__metrics`
`{job_id, names?, since_step?, max_points=200, downsample=false}` →
`{"series": {name: [{step, value, wall_time}, ...]}, "max_points": 200, "truncated": {...}}`.
Incremental — pass `since_step=<last_step_seen>` to fetch only new points.
Designed for live polling at ~5–15s cadence (the early-kill loop); the file is
read from the end, so a poll stays cheap however long the run gets.

**Bounded by default.** Each series returns its **newest 200 points**;
`truncated` names every series that had more, as `{name: {returned, omitted}}`
(`{}` when nothing was cut). Read it before concluding a run is short or a curve
starts where the payload does. `downsample=true` spreads the cap evenly over the
whole series (newest point always kept) — use it to see a run's shape;
`max_points=0` returns every point, which can be tens of MB on a long run. A
diverged value (NaN/±Infinity) comes back as `null`. CLI: `uv run lab metrics
<job> --max-points N --downsample --since-step S -n loss`.

### `mcp__lab__logs`
`{job_id, tail=100}` → `{"lines": [...]}`. The stdout/stderr of the job.

### `mcp__lab__history`
`{limit=50, since?, action?, job?, session?, failures?, full?, stats?}` →
(`since` takes a duration back from now — `2d`, `30m`, `3h30m` — **or** an
absolute UTC date/time: `2026-09-06`, `2026-09-06T14:30`.)
`{"events": [{id, ts, action, surface, status, duration_ms, refs, result,
error}, ...]}`. **The lab's record of its own calls** — every CLI invocation and
MCP tool call, with `status` one of `ok` / `error` / `usage_error` / `crash` /
`interrupted` / `running-or-died`. Use it to answer *what did I already try*
before repeating a submit, and *why did that fail* afterwards.

- `full=True` adds the params, the internal trace (provisioning attempts,
  zone skips, launch retries, teardown steps) and a cross-reference to the
  job's manifest state and `logs.txt` path.
- `stats=True` returns the aggregate instead of rows: failure rate per command,
  ranked error signatures, dollars burned on failed calls.
- `job=<id>` finds every call that touched a job — including the SkyPilot
  supervisor's own record, which is where a provisioning or teardown failure
  is explained.

**This is not `logs`.** `logs` tails one job's stdout; `history` reads the
tool's own ledger.

### `mcp__lab__report`
`{since="7d", all_projects?}` → `{"markdown": "..."}`. A digest of what failed
in the window and what it cost: a triage table ranked by frequency × dollars,
then per-finding attempted / observed / cost. Hand this to the user (or paste
into an issue) when they ask what keeps going wrong.

### `mcp__lab__fetch_artifacts`
`{job_id}` → `{"local_paths": [...], "artifacts": [...]}`. Pulls artifacts into
`runs/<job_id>/output/`. For skypilot jobs with R2 enabled, falls back to R2 if
the local output is empty (e.g. after a fresh clone).

### `mcp__lab__cancel`
`{job_id}` → `{"state": "cancelled"}`. Stops the job and tears the machine down.

### `mcp__lab__list`
`{spend_alert?, limit=100}` → `{"jobs": [{job_id, sweep_id, status, created_at}, ...],
"jobs_total", "jobs_omitted", "limit",
"spend": {realized_usd, jobs_counted, running_usd, running_jobs,
unknown_cost_jobs, unsupervised_suspect_jobs, scope, alert}}`. The **newest
`limit` jobs** in `runs/` (oldest-to-newest; `jobs_omitted` counts the older
ones left out, `limit=0` returns all — for one sweep use `sweep_status`
instead), plus **realized spend
so far** over *every* job, not just the page — derived from the manifests on every read, so there is no meter to
drift. `running_usd` counts live jobs at rate x elapsed, so the total moves
*before* a landing rather than after it — **bounded by each job's own
`--timeout`** (24h if it declares none), so a manifest a dead supervisor left at
`running` cannot keep adding money nobody spent. Jobs that hit that bound are
named in `unsupervised_suspect_jobs`: the total is a *lower* bound for them, and
`lab reconcile` is what confirms the supervisor is really gone. Jobs whose rate
was never readable are
named in `unknown_cost_jobs` and are **not** counted as free; `scope` states
what the number covers (this project's `runs/` only). Pass `spend_alert` (CLI:
`uv run lab list --spend-alert 45`) to get a verdict the moment a threshold is
crossed instead of discovering it in a post-hoc audit — which is how the two
most expensive losses of the 2026-09 campaign were found.

## 5. The CLI surface (and the CLI-only commands)

Every MCP tool has a matching CLI command (`uv run lab submit / confirm / sweep /
sweep-aggregate / sweep-retry / export / lint / status / logs / metrics / fetch /
cancel / list / ps / history / report`).
The `lab` CLI prints JSON mirroring the MCP returns. (`lab submit
--no-dirty` is the CLI form of `allow_dirty=false` — refuse a dirty tree instead
of snapshotting it.) Sharded-sweep CLI form:
`lab sweep -c "<cmd>" --grid N=1000,1500 --seeds 0-31 --shard-size 8`, then
`lab sweep-aggregate <sweep_id>` (idempotent; also the per-cell status view) and
`lab sweep-retry <sweep_id>` (resubmit only missing seeds).

Two commands have their full form on the CLI (MCP carries a bounded `wait` and
a read-only `reconcile`; `--apply` cleanup and unbounded waits stay CLI):

### `uv run lab wait` — the push-notify primitive

Block until one or more jobs reach a terminal state:

```bash
uv run lab wait <job_id_1> <job_id_2> --done-file done.json
# or:
uv run lab wait --sweep <sweep_id> --done-file done.json
# with a deadline (duration string or bare seconds):
uv run lab wait <job_id> --timeout 30m --done-file done.json
# stop waiting the moment any job fails (exit 4; survivors keep running/billing):
uv run lab wait --sweep <sweep_id> --fail-fast --done-file done.json
# a scheduler-launched (deferred) job id works too, from the laptop (v0.12.0):
uv run lab wait <deferred_job_id> --timeout 8h --done-file done.json
```

For long runs the right pattern is still to run `lab wait` as a **Claude Code
background task**, keep working in the foreground, and let the task's
process-exit notify the harness — at which point you read `done.json` and
proceed. Use `mcp__lab__wait` only for bounded waits (its `timeout` defaults
to 600s); it returns the same summary shape as `done.json`.

**Exit codes:**
- `0` — all jobs terminal AND all teardowns clean.
- `1` — gave up on `--timeout` (some jobs still not terminal).
- `2` — bad arguments (no job ids / unknown id / empty sweep).
- `3` — all terminal BUT at least one **teardown leaked** (`teardown_status: "failed"`).
  Treat as an urgent signal — a paid GPU rental may still be running. Run
  `lab reconcile` immediately (see §6.H below).
- `4` — `--fail-fast` tripped: a job hit `failed`/`timed_out` while others still run.
  The summary's `pending` lists the survivors (still billing); nothing was cancelled.
  **Exception:** if the dead job's teardown is already a confirmed leak, exit is `3`, not
  `4` — the money alarm always outranks the fail-fast signal.

`--done-file` is atomically rewritten after **each** job reaches a terminal state (with a
`pending` list), so a watcher can react mid-wait instead of waiting for process exit.
`--timeout` accepts durations (`"10m"`, `"2h"`), compounds (`"3h30m"`, `"1d2h"` — largest unit
first, each unit at most once) as well as bare seconds.

### `uv run lab reconcile [--apply]` — leak detection & cleanup (FR-C2)

Cross-checks live cloud resources against the local job DB, across all three
clouds (Vast-direct via vastai-sdk, a cloud-agnostic `sky.status` pass for
DO/GCP clusters, DO detached volumes, GCP `lab-*` instances + unattached disks).
**Always run this after seeing `teardown_status: "failed"` or `lab wait`
exiting 3.**

```bash
uv run lab reconcile               # dry-run: print orphans + ghosts
uv run lab reconcile --apply --yes # destroy the orphans, unattended
```

**`--apply` alone prompts.** It re-runs the dry sweep, lists every resource it is
about to destroy on stderr, and asks — then destroys *only* the approved set.
With **no tty (which is every agent invocation)** it refuses rather than
prompting: exit `4`, `{"aborted": true, "reason": "no tty", "would_destroy":
[...]}` on stdout, **nothing destroyed**. So from an agent always pass
`--apply --yes`; use bare `--apply` only when a human is at the terminal.

- **Orphans** = cloud resources labelled `lab-*` but not tied to any running
  lab job (probable leaks; bill until destroyed).
- **Ghosts** = lab jobs whose manifest still says `running` but the cloud has no
  matching rental (supervisor probably died; safe to investigate via
  `lab status <id>`).
- **Unsupervised** = non-terminal jobs whose supervisor pid is dead — their
  clusters do NOT count as healthy, so a frozen `running` manifest can't hide a
  still-billing box.

Exit codes: `0` nothing to do · `2` error · `3` orphans found in dry-run mode
(action required — re-run with `--apply --yes`) · `4` the confirmation was
declined **or** there was no tty to ask at (nothing was destroyed).

### `uv run lab dashboard` — live terminal view

Live table of the most recent jobs (`--limit 40` by default, `0` for all; a
caption says how many more exist) with state, cost, latest metric, and a
**`teardown`** column that flags `LEAK` rows loudly. Ctrl-C to exit.

### `uv run lab note` — tell us what went wrong (and tell the next run)

**When something surprises you, write it down here rather than only in your own
notes.** A note is filed next to the run's own logs and in a user-global index,
so it reaches two readers a private file cannot:

- **the next run**, which gets the note pushed at it when it hits the same
  failure — it will never think to go looking;
- **whoever maintains the lab**, who otherwise never learns that an error
  message misled you or that a cap did not hold.

```bash
# about a specific job
uv run lab note 20260825-163005-b037e0 --kind "BUDGET EVENT" --usd 11.88 \
    -m "three shards billed \$1.39-2.22/hr against --price-cap 0.85"

# about a submit that never became a job (these are often the best notes)
uv run lab note --kind GOTCHA \
    -m "the catalog error blamed price; the real cause was RTX_4090 vs RTX4090:1"

# read them back
uv run lab notes                        # this project, JSON
uv run lab notes --all-projects         # everywhere this machine has run jobs
uv run lab notes <job_id>               # just this job's
uv run lab notes --format md            # a TEAM-LOG-shaped table you can paste
```

`--kind` is free text; these are the ones already in use, so a reader can group
on them: `GOTCHA`, `BUDGET EVENT`, `ROOT CAUSE`, `INCIDENT`, `LESSON`,
`DEVIATION`, `FEATURE REQUEST`, `NOTE` (default). `--usd` records what it cost,
which is what makes a note rankable against the others. Add `--agent=` (or
`--agent=NAME` to name yourself) when an agent rather than a person is
writing — `--agent` always takes a value now (never a bare, value-less
trailing flag), so write the `=` even with nothing after it.

**Write one when:**
- a cost, duration or price differed from what you were told to expect;
- an error message pointed at the wrong cause;
- you worked around the lab rather than with it (a hand-rolled watchdog, a
  polling loop, manual aggregation) — say what pushed you there;
- something in *this skill* turned out to be wrong or stale;
- a result is untrustworthy for a reason the manifest cannot show (a host swap
  mid-run, a flipped near-threshold cell).

**Where notes go.** `runs/<job_id>/notes.jsonl` beside `logs.txt`, and
`~/.lab/notes/index.jsonl`. The per-job copy travels into `lab export` bundles,
so a note explaining a number stays with the number. The index is user-global on
purpose: notes written while running from one checkout are readable from the repo
where the write-up happens. Nothing is uploaded anywhere — these are local files.
Note text goes through the same secret masking as the event ledger (FR-J1), but
do not paste credentials into one on purpose.

**Retire a note when it stops being true — this matters more than it looks:**

```bash
uv run lab notes --retire n-19a3f2c1-4b7e --reason "enforced on-box since v0.1.0"
```

A channel that never retires anything becomes a machine for distributing
folklore, which is the exact failure it exists to prevent. Retired notes stay
readable (`--include-retired`) but are never pushed at anyone again. Every note
records the `lab_version` it was written at, so a note from six releases ago is
labelled as such when it is shown — treat that as a reason to check it, not to
obey it.

**When a note is pushed at you**, it appears on stderr under
`[lab] a previous run left a note on this:`. It is *evidence from a previous
run*, not doctrine — this skill outranks it, and a note contradicting this skill
is itself worth a note. If it is simply obsolete, retire it.

## 5b. Deferred scheduling — `lab register` / `lab queue` / `lab scheduler`

For "run this **tonight** / when a GPU is **cheap** / **after** that job — and let me close
the laptop." A *registration* = a normal job spec + triggers + guardrails, written to an R2
queue; an always-on host evaluates triggers every 60s and launches via skypilot. Spec:
the [deferred-scheduling design](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/superpowers/specs/2026-06-10-deferred-scheduling-design.md); host runbook:
the [scheduler deploy README](https://github.com/spicysauce1955-stack/laboratory/blob/main/deploy/scheduler/README.md).

**Prereq:** export `LAB_R2_ENDPOINT` (+ `LAB_R2_BUCKET=lab-artifacts`) — register/queue talk
to R2, not the local store. **And you need the scheduler host:** any always-on box running
`lab scheduler tick` on a 60s timer (the host runbook linked above ships the systemd unit +
timer; a small cloud VM costs a few $/mo). It is stateless — all state lives in R2, so it is recreate-safe
and can be destroyed when idle. Without a live host, registrations just sit in the queue
(`lab queue list` → `heartbeat_age_s` > 120s).

**The canonical "run tonight" command:**

```bash
uv run lab register -c "uv run experiments/example.py" \
    --gpu RTX4090:1 --timeout 2h \
    --window 23:00-07:00 --tz Europe/Berlin \
    --max-hourly 1.50 --max-cost 3 --expires +2d
# -> {reg_id, worst_case_cost_usd}; then just close the laptop.
```

| Trigger / guardrail | Flag | Notes |
|---|---|---|
| daily window | `--window HH:MM-HH:MM --tz <IANA>` | gates *start* only; may cross midnight |
| absolute earliest | `--not-before <ISO>` | |
| price gate | `--max-hourly <$/h>` (+ `--offer-query`) | **Vast-only** (queries the Vast offer feed; rejected for `--cloud do|gcp`); see headroom gotcha below |
| dependency | `--after <reg_id>` (repeatable) | dead/typo'd dep ⇒ auto-cancel, so get the id right |
| run-by deadline | `--expires +2d` / ISO | **required**; entry expires, never fires late |
| per-job cap | `--max-cost <$>` | vs best-offer×timeout |
| no triggers | (none) | = launch ASAP under scheduler-host supervision |

**Manage:** `lab queue list` (states, skip reasons, `heartbeat_age_s` — >120s means the
scheduler is down) · `queue show <reg_id>` · `queue cancel|hold|release <reg_id>` ·
`queue pause|resume` · `queue budget --per-day 5 --max-concurrent 4 [--clear-budget]`.
`lab register-sweep` registers a whole (optionally sharded) sweep the same way; both take
`--cloud vast|do|gcp`. MCP mirrors: `register`, `register_sweep`, `queue_list/show/cancel/pause`.

**Next morning:** `lab queue list` → `lab status <job_id>` (works from the laptop via the
R2-mirrored manifest, incl. cost) → `lab fetch <job_id>` (artifacts come from R2) →
`lab reconcile` if anything looks off.

**Live-learned gotchas (these cost real money to discover):**

- **GPU names: use the sky-catalog form `RTX4090:1`** (no underscore). Vast's own API says
  `RTX_4090` — the price feed translates automatically, but sky's launcher does NOT: an
  underscored name fails with "Catalog does not contain any instances".
- **`--price-cap` is checked against real offers now, but is still not a hard ceiling.** Sky
  picks hosts by its *stale catalog* price, which under-reports Vast ~4×, so on 2026-08-23
  three of nine jobs billed over a `$0.85` cap (two at 2.61×, `$2.22/hr`). Since v0.8.0 the
  cheapest **live** offer is checked before renting — an impossible cap now fails the submit
  for free — and the **billed** rate is compared after boot, printing `PRICE CAP EXCEEDED` and
  recording `over_cap` on the manifest. The optimizer can still land above the cheapest offer,
  so add `--price-cap-strict` if you need the box destroyed rather than reported. The real
  cost bound is `--timeout` × actual hourly, capped by `--max-cost`.
- **A generous `--provision-timeout` is not a safety margin — it is what every dead offer
  costs.** ~30% of Vast offers on 2026-08-23 never came up, and each burned the full 20m that
  had been passed by hand; a healthy unpinned host reaches UP in 66–209s. Leave it unset unless
  you pin a region (`--region` narrows the pool: the one pinned launch took 526s, and pinned
  jobs get a 15m default for that reason).
- **`lab wait` / `lab fetch` / `lab metrics` / `lab logs` work from the laptop for
  scheduler-launched jobs** (`lab wait` since v0.12.0, the other three since v0.11.0 — see
  Corrections below): they fall back to the mirrored manifest the same way `lab status` always
  did. So **never** hand-roll a `while ... lab status ... sleep` loop to watch a deferred job —
  background one `lab wait <job_id> --done-file done.json` instead. A wait whose every job is
  mirrored polls no faster than every 30s (the mirror cannot be fresher than the scheduler's
  tick) and names those ids in the summary's `mirrored` list, so you can tell which rows may be
  a tick stale. `lab cancel` deliberately still refuses a mirror-only job outright (see next
  bullet) rather than reaching cross-machine.
- **Cancel applies on the next tick** (≤60s), including killing an already-launched job.
- **Mirror lag:** `teardown_status` reaches the mirror one tick *after* terminal status, so
  `lab status` on a deferred job may read `null` for a tick or two after success; the scheduler
  host's manifest is authoritative, `lab reconcile` is ground truth. `lab wait` waits that lag out
  for you (75s, one tick plus slack) before it reports `teardown_unconfirmed` — so a
  "teardown not confirmed" warning from `lab wait` on a deferred job is a real finding to check,
  not routine mirror lag.

## 6. Canonical workflows

Pick the one that matches the user's intent. Each has a copy-pasteable
walkthrough under `examples/`.

### A. Submit one job, keep working, get notified
See **`examples/01-submit-and-watch.md`**. Pattern: `mcp__lab__submit` →
background `uv run lab wait <id> --done-file done.json` → keep working →
on wake, read `done.json`, `mcp__lab__fetch_artifacts`, `mcp__lab__metrics`.

### B. Sweep a grid and aggregate
See **`examples/02-sweep-and-wait.md`**. Pattern: `mcp__lab__sweep` over the
grid → background `lab wait --sweep <sweep_id>` → on wake, `mcp__lab__list`,
filter to `sweep_id`, fetch each, summarize succeeded vs failed.

### B′. Shard a large-seed sweep and aggregate per cell (P1-2)
When a cell has many seeds / long per-cell wall time (so one all-seeds job is too
long for a single timeout), declare the seed axis and a shard size instead of
chunking by hand. Pattern: `mcp__lab__sweep(grid=…, seeds="0-31", shard_size=8)`
→ background `lab wait --sweep <sweep_id>` → on wake, `mcp__lab__sweep_aggregate
(<sweep_id>)` to get one per-cell `results.csv` plus `seeds_present`/`status`
per cell → if a cell is `incomplete`, `mcp__lab__sweep_retry(<sweep_id>)` reruns
only the missing seeds, then aggregate again. Each shard is a normal job (own
timeout + teardown + manifest); the experiment must honor the sharded results
contract in §3. Guide: the [sharded sweeps guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/sharded-sweeps.md).

### C. Live early-kill (watch and stop if off-track)
See **`examples/03-live-early-kill.md`**. Pattern: submit → poll
`mcp__lab__metrics(job_id, since_step=last)` every ~10s → if the divergence
criterion fires, `mcp__lab__cancel(job_id)`. The returned points live under the
**`series`** key (`result["series"]["loss"]`), not at the top level — index
into `series` before reading values.

### D. Reuse cached results
Pass `cache=true` to `mcp__lab__submit`. The lab hashes
`(commit, command, normalized_config, seed)` (config leaves coerced to strings,
so CLI grids and API ints hit the same cache). On a hit, returns the existing
`job_id` with `cached: true` — no new job runs. **Cache only hits on a clean
tree** (commit your changes first).

### E. Per-job extra runtime dep
The remote env is **this project's locked env**: the box syncs your checkout and
runs `uv sync --frozen --no-default-groups`, so every runtime dependency in
`pyproject.toml`/`uv.lock` is installed (including the `laboratory` dependency's
own runtime deps) — only the dev/test groups (pytest, ruff, mypy) are skipped.
A dep that isn't in the lockfile is *not* there. For a one-off, don't edit the
project: `mcp__lab__submit(command="python experiments/needs_scipy.py",
with_pkg=["scipy"])` wraps the command as
`uv run --with scipy python experiments/needs_scipy.py`. Same on the CLI:
`lab submit -c "..." --with scipy` (repeatable). If the dep is permanent,
`uv add` it and commit instead — `--with` resolves on every launch.

### F. Verify a result still reproduces
`mcp__lab__confirm(run_id)` relaunches the run from its pinned commit and
compares final metrics → `match`/`drift`/`rerun_failed`. Producers must be
succeeded and clean (commit first). Use before building on a surprising result.

### G. Export results for the paper / repo
`mcp__lab__export(job_or_sweep_id, to="artifacts/<name>")` (CLI
`lab export <id> --to DIR`) writes the committable bundle — manifests, tables,
configs, diffs, `index.json`. This is how results leave git-ignored `runs/`.

### H. Recover from a teardown leak (FR-C2)
See **`examples/04-reconcile-leak.md`**. Pattern: `lab wait` exits 3 (or you
see `teardown_status: "failed"` in `lab status`) → `lab reconcile` (dry-run)
→ inspect the orphans → `lab reconcile --apply --yes` to destroy them. The lab
already retries `sky.down` and falls back to vastai-sdk directly on failure,
so leaks are rare — but `reconcile` is the operational safety net when even
that fails. Neither `reconcile` nor `queue list` answers "is anything actually
running, machine-wide, right now" — `lab ps` does; run it before anything
that could disturb a live job, especially in a different project's checkout.

### I. Work out what went wrong (and what keeps going wrong)
The lab records every call it runs. After a failure:
`mcp__lab__history(job=<id>, full=True)` — the failing call plus its internal
trace (which zones were skipped, which provision attempt timed out, how
teardown went) and the pointer to that job's manifest and `logs.txt`. Before
repeating an expensive submit: `mcp__lab__history(limit=20)` to see what this
session already attempted. For a pattern rather than an incident:
`mcp__lab__history(stats=True, since="30d")`, or `mcp__lab__report(since="7d")`
for a pasteable digest. Successful calls carry no trace — the detail appears
only where something failed.

## 7. Backend selection

| Backend | When to use | Required kwargs |
|---------|-------------|-----------------|
| `local` | Dev, smoke tests, CPU experiments on the local machine. Free. | none |
| `skypilot` | GPU work, parallel jobs, anything that shouldn't tie up the local machine. Costs money. | `accelerators` (e.g. `"RTX4090:1"` on Vast, `"T4:1"`/`"L4:1"` on GCP) AND `timeout` (e.g. `"30m"`) |
| `openshift` | Cluster GPUs usable only in daily windows; checkpoint/pause/resume (§7b). | window set + `setup` done once; `timeout` |
| `cpu` | Remote CPU work on a cheap on-demand box: **4 vCPU + 50 GB volume** default (DigitalOcean), up to 48 vCPU. | none (accelerators rejected) |

The **cloud** is orthogonal: `--cloud vast|do|gcp` (default `vast`) on
submit/sweep/register. `--backend cpu --cloud gcp` runs the cpu profile on GCP
— unlike DO, GCP allows spot there. GCP needs the `gcp` extra on the
`laboratory` dependency, gcloud ADC auth, and (for GPUs) per-family regional
quota; guide:
the [GCP backend guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/gcp-backend.md).

The cpu-profile defaults are deliberately inside a **fresh DO account's tier**:
8-vCPU sizes and SkyPilot's default 256 GB volume both `422` on an untouched
account — bigger needs a DO tier-increase ticket (`disk_size` overrides the
volume GB).

If `accelerators` is omitted on `skypilot`, SkyPilot may land you on a non-GPU
host — pass it explicitly. `timeout` is a hard wall-clock cap; the job is killed
and marked `timed_out` if it overruns, and the machine is torn down.

## 7b. OpenShift GPU windows (`--backend openshift`)

For a cluster whose GPUs you may use only in daily windows. Needs the `openshift` extra and a
one-time `uv run lab openshift setup` (operator task). Full guide:
[OpenShift backend](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/openshift-backend.md).

```bash
uv run lab openshift window set "sun,mon-fri 20:00-08:00, sat,sun 00:00-24:00" --tz Europe/Berlin --gpus H100=4
uv run lab doctor --cloud openshift --gpu H100:1
uv run lab submit --backend openshift --accelerators H100:2 --timeout 6h --expires 7d -c "uv run python experiments/train.py"
```

- **Pin `LAB_OCP_CONTEXT`**; kubeconfig's current-context is machine-global. Operator commands
  print `[lab] target: context ... namespace ...` — read it. A job's own commands (status, logs,
  metrics, fetch, cancel) go to the context/API host recorded at submit and refuse if the
  kubeconfig no longer reaches it.
- A day range belongs to the day it **starts** on. The GPU cap per model is required (no cap = 0).
  No `--accelerators` = a CPU-only job, still windowed. `lab register` refuses openshift (a plain
  submit already waits for the window).
- The entrypoint must be pausable: `from lab.experiment import checkpoint_dir, stop_requested,
  is_resume, exit_paused`; save to `checkpoint_dir()` **atomically** (temp file, then
  `os.replace`: a kill mid-write must not tear it), check `stop_requested()` at safe points,
  then `exit_paused()` (exit 75). Exit 0 after only the stop file = finished; exit 0 after the
  wrapper's SIGTERM = paused, not success. Two pauses without a save fail the job ("cannot resume").
  Fixture: `experiments/example_checkpoint.py` in the lab repo.
- `paused` is **non-terminal** (`lab wait` lists it under `pending`). `--timeout` counts running
  time only; `--expires` (default 7d) is the calendar limit. `lab status` has an `openshift` block:
  `segments`, `paused_reason`, `next_window_at`, `waiting_reason` (why no pod runs: quota, no free
  GPU, image pull), `gpu_release_problems` (non-empty = a GPU was not confirmed released; verify).
- A running segment is stopped by the close by the in-pod wrapper (stop file, SIGTERM, SIGKILL)
  and the Job's deadline, so a stuck entrypoint is gone by the close; the controller's delete (up
  to a tick and 20 s late, then the pod's grace) and the pod's own deadline are backstops. A pod
  not yet running has only the controller and the Job deadline. `lab fetch --include-checkpoints`
  copies checkpoints.
- A pod the cluster can never run fails its job, `can never start as specified -- <hint>`: a
  quota's hard limit or a LimitRange below it after ~2 min; no node with its GPU label, or an
  untolerated taint, after 15 min (a node may still be arriving: `waiting_reason` says when the
  lab gives up). Capacity in use just waits. Cluster-specific pod needs (a Kueue queue label,
  tolerations, `-SHARED` GPU labels) go in `LAB_OCP_POD_OVERRIDES` at setup (allow-listed).
- Keep the in-cluster controller at your lab version (re-run `lab openshift setup` after upgrading).
  `LAB_OCP_IMAGE` / `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` reach job pods only through setup:
  re-run it after changing one; neither may carry credentials (setup refuses `user:pw@`).
  `--lab-wheel` covers only the controller; without GitHub egress a job's `uv sync` of a
  `git+https` lab pin fails (serve the wheel from the index, or vendor it).
- A job's `uv sync --frozen` downloads from the URLs in `uv.lock`, **not** from
  `LAB_OCP_INDEX_URL`: on a cluster that reaches only a package mirror, lock the project against
  it (`[[tool.uv.index]] name = "mirror" url = "<mirror>/simple" default = true`, then `uv lock`).
  `ocp_egress` (`lab doctor --cloud openshift`, also on submit) probes every host in `uv.lock`
  from inside the cluster and fails naming the ones it definitively cannot reach (no such name,
  refused, the proxy's 403/407, a certificate that does not verify); a timeout or a 5xx only
  warns on submit (an explicit `lab doctor` fails one that repeated), and a `registry`-only host
  (pypi.org) never blocks.
- `lab openshift setup` exits **5** when it applied everything but the controller is not ready:
  `controller_problem` (`reason`, `message`, `log_tail`) says why -- image pull, crash loop (e.g.
  `cannot write to /lab-data`), scheduling, volume, quota -- often without waiting the 5 minutes.
  The objects stay applied; fix the cause and re-run it.
- `lab reconcile` only destroys what it can prove is this project's; the rest is reported. Its
  destroy (and `lab cancel`, even of a job already finished locally) also marks the job cancelled
  on the cluster, so the controller never restarts it next window.
- A submit bundles untracked (not ignored) files too, through a slow tunnel: over 50 MiB it warns
  on stderr with the largest files — git-ignore data or read it from a `--mount`.

### Workloads — a growing set of work items (`lab workload`, OpenShift only)

For thousands of small items that keep arriving (each a group × parameter set), create one
**workload** and append to it, instead of a job per item. Its worker jobs run your command, which
loops over `lab.workload.items()` (`with item:` … `item.complete()`); windows and GPU caps apply
as above. Full guide:
[Workloads](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/workloads.md).

```bash
uv run lab workload create -c "uv run python worker.py" --max-workers 4 [--accelerators L4:1]
uv run lab workload append <wid> --file batch.json   # {request_id, params, items}; a resend is a replay
uv run lab workload status|items|manifest <wid>      # lab workload list: every workload
uv run lab workload wait <wid> --until caught-up|finished [--timeout 6h]   # exit 4 = cancelled
uv run lab workload pause|resume|cancel|seal <wid>
uv run lab workload retry <wid> [--items g1/p1 --items g2/p1]   # default: every failed item
uv run lab workload results <wid> [--to DIR] [--limit N --cursor C]
```

MCP: `workload_create`, `_append`, `_status`, `_items`, `_manifest`, `_results`, `_pause`,
`_resume`, `_cancel`, `_retry`, `_seal`, `_list`, `_wait` (each `mcp__lab__workload_…`).

- **Never poll `status` in a loop** — `wait` is the primitive (30 s floor; outages are "no news").
- Every append carries a `request_id`: resending it after a lost reply returns the same receipt
  (`replayed: true`), never a duplicate. Every control is idempotent too (`already: true`).
- `results` lists each accepted result as `result_sha256` (the sha256 of its `result.json`) and a
  file count — the controller keeps no file lists. `results --to DIR` fetches `result.json`
  first (checked against `result_sha256`, kept in `DIR/<group>/<param_id>/`), then each file it
  lists (checked against it); it exits 1 naming a mismatch; re-running skips identical files
  already there. `manifest` is the provenance record (each item's params, attempts, accepted
  `result`).
- `progress: blocked` = workers keep dying before their first item; `waiting_reason` says why
  (`blocked: can never start as specified: …`). Fix the cause, then `resume` (paused or not)
  or a `retry` clears it; an item-adding `append` does not -- it only starts one probe worker at
  once. Other reasons: `paused`,
  `waiting_for_window`, `gpu_cap`, `over_cap`, `storage_full`, `worker_limit`, `group_busy`,
  `starting`.
- A result holds **at most 10,000 files, and the list of their names must fit in 4 MiB**
  (`complete()` refuses a bigger one): pack bulky outputs into one file, or write them to the
  group folder.
- **One job per group at a time**, and the lab never undoes a job's writes to its group folder:
  make group writes safe to repeat.
- Commands that change a workload refuse a controller older than this lab (or of another major
  version): re-run `lab openshift setup`. Reads never check.

## 7c. Fleets: Vast, RunPod, SaladCloud (`lab sweep --embarrassingly-parallel`)

For many independent tasks (grid x seeds, hundreds to thousands) on a few rented GPUs, under one
hard budget. The whole sweep is **one run id**. A detached loop on this machine rents Vast boxes
directly, hands each box one task at a time through R2, checks every result and destroys
everything at the end. Needs the `fleet` extra, a key per provider used and R2:
`uv run lab doctor --cloud fleet` (add `--providers vast,runpod,salad` for the others).
Full guide:
[Fleets](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/fleet.md).

```bash
uv run lab sweep -c "python experiments/capacity.py" --grid alpha=0.5,1.0 --seeds 0-199 \
  --embarrassingly-parallel --accelerators RTX4090 --machines 4 --budget 12 --timeout 30m \
  --verifier checks/capacity.py:check --yes
uv run lab wait <run_id>            # then: lab fetch <run_id>  -> runs/<run_id>/tasks/<task_id>/
```

- **`--budget` is required and hard.** At the cap every machine is destroyed and the run ends
  `failed` / `budget exhausted: k/n tasks verified (…)`. `succeeded` means **every** task verified.
  Without a terminal, `--yes` (MCP: `yes=True`) is required, or it exits 4 and rents nothing.
- **Bandwidth is not in `spent_usd`** (nor in the budget): Vast bills it per GB, and the lab only
  rents offers at ≤ $0.02/GB up and down. Keep bundles and task outputs small.
- Fixed mode: `--accelerators <one model>` + `--machines N`. `--optimize --max-machines N` lets
  the loop rent and release live. `--timeout` is **per task**, `--disk-size` **per machine**.
  `RTX4090`/`RTX_4090` reach Vast as `RTX 4090`; other models need Vast's own spelling. A name
  Vast doesn't know matches no offer: the run rents nothing ($0) and, after 30 min with no
  machine, ends `failed` / `no matching offers for 30m (…)`.
- A task runs as `uv run --frozen --no-default-groups --project <--uv-project> <command>
  <key=value…>` with the seed in `LAB_SEED`. **Don't prefix the command with `uv run`**,
  `uv.lock` must be current, and dependency groups are not installed.
- Every result is checked by sha256 and, with `--verifier file.py:func` (stdlib-only,
  `func(result_dir) -> bool`, runs **here**), by your check. A wrong result destroys and strikes
  the box, and the task is retried elsewhere (≤ 3 attempts). The verifier must return an actual
  `True`/`False` (`False` for output it can't parse). One that **raises or returns anything
  else** (`None` from a missing `return`) strikes nothing: the run ends `failed`, so test the
  verifier first. A run whose
  loop refuses to start ends `fleet loop never started: …` with nothing rented.
- Watch: `lab status`/`lab wait` (teardown exit codes as usual: 3 failed, 6 unknown; `lab status`
  has a `fleet` block with tasks verified and `spent_usd`), `lab list`
  (spend = `manifest.fleet.spent_usd`), and `lab logs <run_id>` (the decision log: every rent,
  assign, extend, release and destroy with its reason). `lab cancel` stops it at the next tick
  (≤ 30 s) and ends it `cancelled`.
- **Keep this machine awake.** The loop lives here. If it stops heartbeating (sleep, lost network,
  crash), Vast and RunPod boxes end themselves within ~10 min (dead-man; RunPod also by its
  lease); Salad boxes cannot -- only the fleet watcher ends them (after 15 min of silence). The
  work stops either way.
  A loop that died ends `failed` / `fleet loop died` at the next `lab status`/`lab wait`.

- **Providers:** `--providers vast,runpod,salad` (comma list, default `vast`; only with
  `--embarrassingly-parallel`) spreads the run over several clouds; `--salad-priority
  batch|low|medium|high` (default `batch`) applies only with salad. Submit refuses a provider
  whose key is missing, an empty/missing `*_API_KEY_FILE`, or salad without `SALAD_ORG` /
  `SALAD_PROJECT` (`RUNPOD_API_KEY[_FILE]`, `SALAD_API_KEY[_FILE]`).
  Two Vast opt-ins (off by default, only with vast in `--providers`): `--vast-interruptible`
  rents interruptible (bid) machines where bid + storage is at most 0.85x on-demand (bid =
  min bid x 1.10; live 2026-12-21: 18-34 % under the cheapest on-demand offer; how often one is
  outbid is not measured yet); an outbid machine is destroyed and its task handed out again,
  not counted as an attempt. `--vast-unverified` searches unverified hosts too (+62 %
  single-GPU offers; their dead-launch/boot rates are not measured yet; the rent log marks each
  `UNVERIFIED host`). Every fleet run also ranks last, for 24 h, a host provably still booting
  500 s after its rental (or a dead launch) in any run on this machine, and for 30 min an offer
  answered `410 Gone` (`~/.lab/fleet/host_memo.json`, `LAB_FLEET_HOST_MEMO=0` off); optimise
  mode only among equal prices: ordered, never refused.
  **Salad is live-verified for one small run only** (1 x RTX 4080, low priority, 2026-12-21; its
  boot now apt-gets python3 when an image like `nvidia/cuda:*-base` ships no curl/wget/python3);
  its restart policy and billing tail are still provisional. It is used only while the **fleet watcher** (`deploy/fleet-watcher/deploy.sh`, always-on DO droplet)
  has a fresh heartbeat covering this bucket. With no covering watcher at submit, a run naming
  salad is refused whole (the `fleet_watcher` preflight check fails); if the watcher goes stale
  mid-run, only Salad's offers are left out until it is back. The watcher ends the machines of a run whose loop
  has been silent >15 min, so a sleeping laptop no longer strands them. A small prepaid
  Salad balance is a hint, not a proven hard cap (Salad's $0 stop is unverified). Upgrade the laptop and the watcher together.

## 8. Reproducibility & manifests

Every job writes `runs/<job_id>/manifest.json` (schema: `lab.models.JobManifest`)
recording: created_at, git commit (+ dirty flag + `diff_ref`), uv.lock sha256,
command, resolved config, seed, backend + machine type + region, status
timeline, exit code + end reason, cost (estimated + actual), artifact URIs,
**`lab_version`**, and **`teardown_status`** (`"succeeded" | "failed" | null`) —
the FR-C2 leak signal. A `"failed"` value means a paid rental may still be
billing; the `end_reason` field is annotated with an actionable instruction in
that case.

**`lab_version`** is the lab release that produced the run (`null` on manifests
written before v0.5.0). It matters because the lab is a *dependency* upgraded on
its own schedule, independent of this project's commits: when `lab confirm`
reports `drift`, compare the two runs' `lab_version` first — a lab upgrade
between them explains a difference that the pinned commit + config + seed
cannot.

**Fail-closed provenance (FR-B1).** The store refuses to *create* a manifest
whose `code` can't reproduce the run: `git_commit` is always a real SHA, and a
dirty tree always carries a `diff_ref`. `diff_ref` points at the captured
uncommitted changes — a local `runs/<job_id>/code_diff.tar.gz`, its durable
`r2://…` mirror when R2 is enabled, or (for deferred `register`/`register-sweep`
jobs) the code bundle key. To reconstruct a dirty run's exact tree:
`git checkout <git_commit>` then `lab.manifest.apply_diff(<diff_ref blob>, ".")`.
The guard is on *create* only, so old manifests still read; you never migrate.

`runs/` is git-ignored. For artifacts that must survive a clean clone (and
for cross-machine `mcp__lab__fetch_artifacts`), enable R2 (see §2). Manifests
record artifact **URIs**, never credentials (spec FR-J1).

## 9. Common gotchas

- **Dirty tree disables cache.** Cache lookups skip when `git_dirty: true`.
- **A succeeded job can flip to `failed` on unconsumed overrides.** If you pass
  `k=v` overrides and the entrypoint never writes them into
  `effective_config.json`, the lab fails the job at the succeeded transition
  (§3). Pre-check legacy scripts with `lab lint`; opt out with
  `--allow-unknown-config`.
- **Vast marketplace flakiness.** A single failed launch (machine vanished
  mid-provision) is not "the pipeline is broken" — resubmit; SkyPilot will
  pick a different offer. Transient *local-API* launch errors are already
  retried with backoff (`LAB_LAUNCH_RETRIES`, default 3; a give-up marks the
  job `failed` with an `end_reason` prefixed `transient:` — safe to resubmit).
  Remote sweep submits stagger by `LAB_SUBMIT_STAGGER_S` (default 1.5s) to
  avoid racing the provisioner.
- **Provisioning watchdog → `failed` with "provisioning exceeded …".** A dead
  Vast host stuck in "loading" used to hang the job forever. The lab now aborts
  any host that doesn't reach UP within the provision timeout (**per-cloud
  default: vast 8m, do 12m, gcp 20m**; override with `--provision-timeout 10m` /
  `provision_timeout="10m"`), tears it
  down, and marks the job `failed` with `end_reason` `provisioning exceeded
  <N>s (… likely a dead Vast offer)`. **This is a dead-host signal, not a code
  failure — just resubmit** (a fresh offer usually comes up healthy). Distinct
  from a run-time `timed_out`, which means your experiment itself ran too long.
- **`lab wait` exit codes are meaningful.** `0` = clean; `1` = timed out;
  `3` = **a teardown leaked** (paid rental may still be running — run
  `lab reconcile` now); `2` = bad args. If a wrapper script swallows the
  exit code, you'll mistakenly see "ok" — check `teardown_status` via
  `mcp__lab__status` to be sure.
- **`teardown_status: "failed"` is a money alarm.** The lab already retries
  `sky.down` for ~3.5 min and falls back to a cloud-direct destroy (vastai-sdk
  on Vast, compute API on GCP); a `"failed"` value means even that failed. **Always follow up with
  `lab reconcile --apply --yes`** to stop the bleed.
- **MCP `wait` is bounded; MCP `reconcile` is read-only.** Don't block an MCP
  call for hours — use `lab wait` as a background task for long runs. The
  dry-run leak report *is* available over MCP; only destroying orphans
  (`--apply`) is CLI-only — and `--apply` without `--yes` refuses (exit 4,
  nothing destroyed) when no tty is there to confirm, which is always the case
  for an agent.
- **Skypilot jobs need explicit `accelerators` and `timeout`.** Missing
  either is the most common mistake.
- **Grid values are strings on the argv.** The experiment (Hydra/typer/argparse)
  coerces types — the lab doesn't guess.
- **`history` is the tool's ledger; `logs` is a job's stdout.** Reaching for
  `logs` to find out why a *submit* failed will not work — a submit that never
  became a job has no log. `history` covers it, including the calls that failed
  before a manifest existed.
- **A `running-or-died` row means the process never closed its call** — killed,
  OOMed, or still running. It is a finding, not a glitch: something ended
  without recording an outcome.

## 9b. Corrections — things that are no longer true

Operational folklore outlives the bug that justified it, and a workaround kept
past its cause costs real time. Each row below is a rule that was once right.
**If you are still doing the left-hand column, stop.** If you find another,
`lab note --kind LESSON` it and this table grows.

| No longer true | What is true now | Since |
|---|---|---|
| "Work out whether a job is a runaway by reading `started_at` and subtracting it from today's date." | `lab status` returns **`age_s`**, computed for you — counting up while running, frozen at the final lifetime once terminal. Doing the subtraction by hand, against a date belief that was one day off after an outage, once got two healthy jobs cancelled. A destructive action still needs a second witness (the queue's own launch row, or the provider balance). | v0.12.0 |
| "A terminal job with `cost: null` never really launched — treat null as $0." | Wrong in both directions, and `lab status` now answers it directly with **`is_failed_launch`** / `failed_launch_reason`. `cost: null` means *not known*: a job that ran at a price we could not read is a real failure with a real bill, and the local backend's `hourly_usd: 0.0` is a genuine zero. | v0.12.0 |
| "There is no way to see spend accumulating — sum the landings yourself at the end of a shift." | `lab list` carries a derived `spend` block (including live jobs at rate x elapsed, so it moves *before* a landing), and `--spend-alert <usd>` flags a crossing the moment it is read. Jobs with an unreadable rate are named, never counted as free. | v0.12.0 |
| "`--timeout` only takes one unit, and `--since` only takes a duration — write `210m` and `2d`." | `3h30m` and `1d2h` parse (largest unit first, each at most once; bare `3h30` is still refused as ambiguous), and `--since` also takes an absolute **UTC** date or ISO datetime, e.g. `--since 2026-09-06`. | v0.12.0 |
| "SkyPilot re-draws dead Vast hosts because it picks from a stale catalog, so rotate accelerator pools by hand during a dead-host storm." | It does **not**: Vast host selection is a *live* `search_offers` at launch, and the catalog only fixes instance type and region. The lab now remembers a Vast `machine_id` that failed to come up and spends one attempt rather than a whole provisioning budget re-drawing it. Measured on the campaign that prompted the folklore: region-level blacklisting is nearly signal-free (48% vs a 42% base) and the placement with the *most* failures was the healthiest supply, so hand-rotation could steer you into a worse pool. `--accelerator-pool` exists as an operator lever, off by default. | v0.12.0 |
| "If a deferred job misbehaves in a way the flags should have prevented, the flag must not exist on `lab register`." | Check for **version skew first**: `lab queue list` reports `scheduler_skew` and warns when the always-on host runs an older lab, which deserialises registrations with *its* models and silently drops fields it does not know. That — not a missing flag — is what once lost `--price-cap` on the deferred path. | v0.12.0 |
| "The wall-clock cap is unreliable — wrap the command in your own timer, or run an external instance-killer." | `--timeout` is enforced **on the instance** by GNU `timeout`, plus a backstop at wall+margin. It does **not** depend on the local supervisor surviving, so a dead supervisor or a killed watcher does not extend the cap. | v0.1.0 |
| "The on-box backstop at wall+margin is a `poweroff`, so on Vast it ends the rental." | On **Vast** it is a `DELETE` of the instance through Vast's per-instance API, with the key Vast gives the box itself: `poweroff` was measured to do nothing on a Vast box (no systemd, no `CAP_SYS_BOOT`; the rental kept billing). So it now really ends the rental — and with it the disk: a Vast job that reaches its cap has **600 s after the cap** for the lab to collect its outputs before the box deletes itself. GCP still powers off (a compute leak becomes a disk leak); DO gains nothing from any on-box backstop. | Unreleased |
| "Edits made after `lab submit` still reach a SkyPilot job that is still provisioning, so keep the tree still until it is up." | **No:** the code is frozen at submit. The lab copies what SkyPilot would upload into `~/.lab/workdirs/…/<job_id>/` before anything is launched, and every launch attempt uploads that copy; edit freely once `lab submit` returns. A tree that changes *during* the submit is refused (job `failed`, nothing rented), with one of two messages: `the tree changed while the job was being submitted … (changed)` (resubmit), or `not an edit during submit: this tree cannot be rebuilt from its own git record` (sparse checkout, skip-worktree, LFS pointers, line-ending filters: fix the tree first). | Unreleased |
| "Killing a backgrounded `lab wait` orphans the job and unsets its cap." | `lab wait` is a *poller*; the supervisor is detached (`start_new_session`) and the cap lives on the box. Killing a wait loses your notification, not your cost bound. A stale `running` manifest afterwards is a *reporting* gap — `lab status <job>` re-checks liveness and finalizes. | v0.1.0 |
| "`sweep-aggregate` cannot handle a grid with more than one row per seed (e.g. per-α rows)." | Declare the row identity: `--row-key seed,alpha`. Composite keys are supported, and `--row-key` also retrofits a plan made before the flag existed. | v0.2.1 |
| "`reconcile --apply` may destroy another project's machines, so run it only when nothing else is live." | Ownership must be **proved** before anything is destroyed; resources belonging to another project land in `other_projects` and unprovable ones in `unattributed`, and neither is ever destroyed. Its own `instances_total` counts *all* rentals on the account, so a non-zero value with empty orphan lists is normal when a sibling job is live. | v0.7.0 |
| "`teardown_status: failed` means a machine is definitely still billing." | There are three non-null values: `succeeded`, `failed` (a real leak, `wait` exits 3) and `unknown` (the destroy ran and its result could not be read, `wait` exits 6 — verify at the provider). Treat an unrecognised value as `unknown`, never as success. | v0.7.0 |
| "`lab <cmd> --help` exits non-deterministically, so `--help` rows in `lab history` are noise." | That was `rich` raising on a closed stdout pipe; `--help` exits 0. A `usage_error` row is now a real usage error. | v0.7.0 |
| "`--price-cap` is a hard ceiling." | **Still not true, and worth knowing exactly how.** SkyPilot applies it to its own catalog, which under-reports Vast ~4x. Since v0.8.0 the cheapest *live* Vast offer is checked before renting (an impossible cap fails the submit for free) and the *billed* rate is compared after boot and recorded as `cost.over_cap`. The optimizer can still land above the cheapest offer, so pass `--price-cap-strict` if the ceiling must hold, and bound real exposure with `--timeout`. | v0.8.0 |
| "`reconcile`'s `ghosts` list is Vast-only — a healthy DO/GCP job may show up there as a false positive, so don't trust it for those backends." | Ghost detection now cross-checks every cloud's own SkyPilot-tracked state, not just Vast rental labels; a healthy DO/GCP job is no longer misreported. Each entry's cause is named in the additive `ghost_reasons`. | v0.10.0 |
| "`lab lint` passing means the sweep's keys will be accepted." | It used to be a grep: `--grid gain=2` passed on a script that mentions `gain` everywhere (as a search axis) and the job then died with "unknown config override". Lint now reads `get_overrides(known={...})` and checks against it, and `--seeds` checks the `seeds=` key; only a script with no readable declaration still gets the grep (`check: "heuristic"`). | v0.13.0 |
| "`mcp__lab__list` / `lab list` return every job." | They return the **newest 100** (`limit`/`--limit`, `0` = all) and count the rest in `jobs_omitted`; `spend` still covers every job. 10k jobs measured 1.24 MB over MCP. | v0.13.0 |
| "`mcp__lab__metrics` / `lab metrics` return every point of every series." | They return the **newest 200 points per series** by default and name what they cut in `truncated` (`{name: {returned, omitted}}`). `max_points=0` (`--max-points 0`) returns everything; `downsample=true` (`--downsample`) spreads the cap over the whole run. One unbounded read measured 27.7 MB over MCP. | v0.13.0 |
| "There's no way to see what's actually running right now except `lab list` (this project only) or eyeballing `reconcile`'s rental counts." | `lab ps` / `mcp__lab__ps` gives a project-agnostic, machine-wide "what's running" view — closes a real gap found live, when both of the above were checked during an incident and neither surfaced jobs running in a *different* project. | v0.10.0 |
| "`lab fetch`/`lab metrics`/`lab logs` don't work from the laptop for scheduler-launched jobs — only `lab status` reads the mirror." | The three now fall back to the mirrored manifest too (built over an ephemeral job store, never the real local one, so `cancel`/`reconcile` still correctly treat the job as not locally supervised). | v0.11.0 |
| "`lab wait` can't watch a scheduler-launched job, so polling `lab status` in a shell loop is the only way to know when a deferred job finishes." | `lab wait <deferred_job_id>` (and `mcp__lab__wait`) now resolve the mirrored manifest, exactly like `lab status`. Hand-rolled poll loops were costing ~1,050 `lab status` calls/hour — 98,654 in one five-day campaign, which also blew the event ledger past its size cap and destroyed a day of forensic records. An all-mirrored wait polls at most every 30s and lists those ids under `mirrored` in the summary/`--done-file`. `lab cancel` is still deliberately local-only (`lab queue cancel <reg_id>` is the way). | v0.12.0 |
| "Keep `lab note` messages short — long or punctuation-heavy text fails or gets mangled." | Two real bugs, now fixed: the note sanitizer was silently truncating anything over 512 characters (an argv-length cap that should never have applied to note bodies), and a `shlex`-based masking pass was corrupting ordinary apostrophes/quotes in prose. A long, punctuation-rich note now round-trips exactly as written. | v0.11.0 |
| "`--agent` marks a note as agent-written; it takes no value." | `--agent` is now a real value-bearing option: `--agent=` for the old bare behavior, `--agent=NAME`/`--agent NAME` to name the author. A bare, value-less `--agent` (no `=`) is now a usage error — this is the one **breaking** change in v0.11.0. | v0.11.0 |

## 10. Pointers

In **this project**:

- **Example experiment:** `experiments/example.py` — the Experiment Contract, worked.
- **Machine-local settings:** `.env.example` → copy to `.env` (git-ignored).
- **Results:** `runs/<job_id>/` — manifest, logs, metrics, output.
- **Installed version:** `uv run lab --version`; refresh this skill and `.mcp.json`
  after upgrading with `uv run lab init`.

In the [laboratory repo](https://github.com/spicysauce1955-stack/laboratory)
(the lab's own source and docs):

- **Getting started:** [getting-started guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/getting-started.md).
- **What a release freezes:** [COMPATIBILITY.md](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/COMPATIBILITY.md).
- **Provenance & timeouts:** [guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/provenance-and-timeouts.md).
- **CPU backend:** [guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/cpu-backend.md).
- **GCP backend:** [guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/gcp-backend.md).
- **Sharded sweeps:** [guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/sharded-sweeps.md).
- **Workloads (OpenShift):** [guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/workloads.md).
- **Event ledger:** [guide](https://github.com/spicysauce1955-stack/laboratory/blob/main/docs/guides/event-logging.md).
- **Spec:** [LAB-REQUIREMENTS.md](https://github.com/spicysauce1955-stack/laboratory/blob/main/LAB-REQUIREMENTS.md) (RFC-2119, FR/AC/NFR).
