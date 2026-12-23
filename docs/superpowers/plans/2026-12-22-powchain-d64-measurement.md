# Powchain D=64 Measurement Programme: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development
> (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build block 1 of the approved D=64 programme. That is:
- a measuring mode for powchain, with GPU telemetry;
- large key tables;
- loop capacity for about 160-256 machines;
- the analysis and orchestration scripts that run blocks 2-5 inside $500 and 16 h.

**Architecture:** Three tracks touch disjoint files and can be built in parallel worktrees, then
merged into `feat/powchain-measure`:
- **Track A**, `experiments/powchain/`: Tasks 1-3.
- **Track B**, `src/lab/fleet/` and a harness script: Task 4.
- **Track C**, `scripts/`: Tasks 5-6. These are built against the stat-line schema fixed below.

**Tech stack:** Python 3.12 (uv), numpy <2, CuPy kernels (unchanged), matplotlib for figures, the
lab's fleet loop.

**Spec:** `docs/superpowers/specs/2026-12-22-powchain-d64-measurement-design.md` (approved
2026-12-22).

## Global Constraints

**Units:** powers of 2 for work in every label and report: tries as 2^x, $ per 2^40 tries, rates
as 2^x tries/s.

**Staying byte-identical:**
- Rotate and chain search mode (`mode=search`, the default) must stay byte-identical to e79e2de
  behaviour (existing tests stay green).
- Static fleet runs must stay byte-identical (existing pin).

**Gates:**
- `uv run ruff check src tests experiments scripts` and `uv run mypy --strict src/lab` must pass.
  Never run `ruff format`.
- Powchain tests run as their README says. The full lab suite `uv run pytest` runs alone.

**Infrastructure and safety:**
- Tests never touch real infrastructure.
- Only the Task 4 harness script touches real R2. It runs manually, under a dedicated
  `fleet/_harness/` prefix that it deletes afterwards.
- No secrets in the repo, logs or manifests. Keys are read only via `*_API_KEY_FILE`.
- Never use `pkill`/`killall` or pattern kills; kill only PIDs you started.

**Limits that hold everywhere:**
- Vast API calls at least 2 s apart **across processes** (Task 4).
- At most 1,000 live lines per attempt (`LIVE_MAX_MESSAGES`); a line is at most 4,096 bytes.

**Git:** commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No push.

### Measure-mode stat line (the schema Tasks 2, 5 and 6 share)

`{"type": "stat", "mode": "measure", "epoch": e, ["epochs": n,] "tries": T, "rows": R,
"owners": O, "matches": [[b, i, j], ...], "matches_n": O, "gpu": {...} | null, "t": unix}`

- `matches`:
  - at most `MATCH_LIST_CAP` = 40 entries, while `matches_n` stays exact;
  - entries are `[e, b, i, j]` when the line spans more than one epoch.
- `gpu` = `{"sm_mhz", "mem_mhz", "temp_c", "power_w", "throttle"}`, any of them null.
- Search-mode lines keep today's schema. Every field above that is not in today's schema is
  absent in search mode.

### Measure-mode config keys

- `mode`: `search` | `measure`, default `search`.
- `measure_target_matches`: int ≥ 1, default 1,537 (= ±5% at 95%).
- `measure_max_s`: int ≥ 60, default 1,200.
- `measure_max_tries`: int ≥ 0, default 0 (0 = no cap).

Every task consumes all four keys, so `effective_config` is complete. The referee reads them from
its params.

## Review Focus

1. A stat line with a forged or out-of-range match, or a negative or huge `tries`, must be judged
   `invalid` and must not count toward the stop rule.
   Test: `test_measure_referee_rejects_forged_match_and_bad_tries` (Task 2).
2. A run with no stat lines for longer than `measure_max_s` must not end before its first stat
   line arrives. Elapsed time counts from the first stat line received.
   Test: `test_measure_elapsed_counts_from_first_stat` (Task 2).
3. Key tables: duplicate low-D-bit values across keys must resolve to every owner, exactly as the
   dict index did.
   Test: `test_fast_table_matches_dict_index_with_collisions` (Task 1, using small D so
   collisions occur).
4. The orchestrator must refuse a launch that would take programme spend past the cap, counting
   running runs at their full budget.
   Test: `test_ledger_counts_running_runs_at_budget` (Task 6).
5. `nvidia-smi` missing, hanging or printing `[N/A]` must never stop or slow the search beyond its
   2 s timeout once per epoch.
   Test: `test_gpu_telemetry_missing_hang_and_na` (Task 3).

---

### Task 1: Large key tables without the dict index (Track A)

**Files:**
- Modify: `experiments/powchain/derive.py` (`Run.index` lazy)
- Modify: `experiments/powchain/keytable.py` (`build_fast`)
- Modify: `experiments/powchain/gpu_powchain.py` (`scan_gpu` uses `build_fast`)
- Test: `experiments/powchain/tests/test_keytable.py`
- Create: `scripts/powchain_keytable_bench.py`

**Interfaces:**
- Produces: `keytable.build_fast(prime_seed: int, key_seed: int, groups: int, group_size: str,
  difficulty: int, density_shift: int = 5) -> KeyTable`. Its arrays are equal to
  `build(derive.run(...), density_shift)`.
- Produces: `derive.Run.index` computed only on first access. The GPU path never touches it.

- [ ] **Step 1: Write the failing tests.**
  - `test_fast_table_matches_dict_index(groups=8, group_size="16-32", difficulty=20)`:
    `lows`, `owners`, `bitmap`, `fence` and `f_bits` are array-equal to `build`.
  - `test_fast_table_matches_dict_index_with_collisions(difficulty=8)`: owners are ordered as the
    dict index orders them.
  - `test_run_index_is_lazy`: constructing `derive.Run` with groups=1024 does not call `key` more
    than for v0 and p; patch `derive.key` and count calls.
- [ ] **Step 2: Run them and see them fail.**
  `cd experiments/powchain && uv run pytest tests/test_keytable.py -q`
- [ ] **Step 3: Implement.**
  - Make `Run.index` a cached property.
  - `build_fast` fills preallocated `np.uint64` lows and `np.uint32` (i, j) arrays with one
    `key()` per key, then a stable `argsort`, so equal lows keep (i, j) order.
  - The bitmap and fence code is shared with `build`.
  - `scan_gpu` calls `build_fast`.
- [ ] **Step 4: Write `scripts/powchain_keytable_bench.py --k 18,20,22,24,26`.**
  - For each K, print build seconds and peak RSS.
  - Run it locally up to 2^24, and to 2^26 if the laptop's RAM allows.
  - Record the results in the task report.
  - If 2^26 needs more than 5 min or more than 6 GB, say so in the report: block 3 then stops at
    2^24.
- [ ] **Step 5: Run the powchain tests, then commit.**

### Task 2: Measuring mode, worker and referee (Track A, after Task 1)

**Files:**
- Modify: `experiments/powchain/powchain.py` (config keys, `EpochStats` measure fields,
  `scan_cpu`)
- Modify: `experiments/powchain/gpu_powchain.py` (`run_launches`)
- Modify: `experiments/powchain/referee.py` (`_referee_measure`)
- Modify: `experiments/powchain/verify.py` (accept measure results)
- Modify: `experiments/powchain/README.md`
- Test: `experiments/powchain/tests/test_powchain_cpu.py`
- Test: `experiments/powchain/tests/test_gpu_source.py`
- Test: `experiments/powchain/tests/test_referee.py`
- Test: `experiments/powchain/tests/test_verify.py`

**Interfaces:**
- Consumes: the stat-line schema and config keys above, and Task 1's `build_fast`.
- Produces: `referee.referee(state, messages, params)`, which dispatches to the measure mode when
  `params["mode"] == "measure"`.
  - Its state is `{"mode": "measure", "tries", "matches", "lines", "checked", "bad", "first_at",
    "last_at"}`.
  - `public` is `{"mode": "measure", "tries", "matches", "lines"}`.
  - `done` is true when matches ≥ `measure_target_matches`, or (now − first_at) ≥
    `measure_max_s`, or `measure_max_tries` > 0 and tries ≥ it.
  - `reason` names which rule ended the run.
- In measure mode:
  - The worker writes no hit lines and reads no solved mask.
  - Every owner goes into the stat line (`matches`) and into result.json's `matches`.
  - The referee re-checks the first `MEASURE_CHECKS` = 2 entries of each line's `matches`, under
    `derive_v(key_seed, epoch)`. A failed check judges the whole line `invalid`, and the line adds
    nothing.

- [ ] **Step 1: Write the failing tests.**
  - `test_measure_stat_lines_cpu_gpu_same_fields`.
  - `test_measure_mode_writes_no_hit_lines`.
  - `test_measure_matches_cap_keeps_exact_count` (cap 40).
  - `test_measure_referee_counts_and_stops_on_target`.
  - `test_measure_elapsed_counts_from_first_stat`.
  - `test_measure_referee_rejects_forged_match_and_bad_tries`.
  - `test_measure_referee_is_pure_and_restartable`: same input, same reply; the state survives a
    JSON round trip.
  - `test_verify_accepts_measure_result_and_rejects_forged_match`.
  - `test_search_mode_unchanged`: the existing golden outputs.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Reuse `check_rotate_claim`'s recomputation for the match checks.
  Times come from each message's `received_at`.
- [ ] **Step 4: Run the powchain tests until green, then commit.**

### Task 3: GPU telemetry in stat lines (Track A, after Task 2)

**Files:**
- Modify: `experiments/powchain/gpu_powchain.py`
- Modify: `experiments/powchain/powchain.py`
- Test: `experiments/powchain/tests/test_gpu_source.py`

**Interfaces:**
- Produces: `gpu_powchain.read_gpu_telemetry(run: Callable[..., Any] = subprocess.run,
  timeout_s: float = 2.0) -> dict[str, Any] | None`.
  - It calls `nvidia-smi --query-gpu=clocks.sm,clocks.mem,temperature.gpu,power.draw,
    clocks_throttle_reasons.active --format=csv,noheader,nounits` and parses the first GPU.
  - `[N/A]` or a bad field gives null for that field. A missing binary, a timeout or a non-zero
    exit gives None.
- At most one call per epoch boundary, made only in measure mode. The value goes into the stat
  line's `gpu`. Search mode makes no call and its schema stays unchanged.

- [ ] **Step 1: Write the failing tests.**
  - `test_gpu_telemetry_parses_csv`.
  - `test_gpu_telemetry_missing_hang_and_na` (FileNotFoundError, TimeoutExpired, `[N/A]`
    fields, exit 9).
  - `test_measure_stat_line_carries_gpu`.
  - `test_search_stat_line_has_no_gpu_key`.
- [ ] **Step 2: Run them and see them fail.** Then implement, run them until green, and commit.

### Task 4: Loop capacity and cross-process Vast pacing (Track B)

**Files:**
- Modify: `src/lab/fleet/loop.py` (`main` reads `LAB_FLEET_IO_WORKERS`)
- Modify: `src/lab/fleet/vast.py` (file-lock pacing)
- Modify: `docs/guides/fleet.md`
- Modify: `CHANGELOG.md`
- Create: `scripts/fleet_load_harness.py`
- Test: `tests/test_fleet_loop.py`
- Test: `tests/test_fleet_vast.py` (or the existing Vast test file)

**Interfaces:**
- Produces: the `LAB_FLEET_IO_WORKERS` env var.
  - Integer from 1 to 64, default 8 (`R2_IO_WORKERS`).
  - A bad value is a startup error that names the variable.
  - It sets the loop's `io_workers` and the live pass pool.
- Produces: Vast pacing that holds across processes.
  - Every Vast API call made by a loop waits on `~/.lab/fleet/vast_pace.lock`: an `fcntl.flock`,
    then the last-call time is read from the file and rewritten.
  - The gap is at least `min_interval_s`, 2.0 s.
  - `LAB_FLEET_VAST_PACE_FILE` overrides the file path.
  - In-process locking stays.
- Produces: `scripts/fleet_load_harness.py --machines N --minutes M --io-workers W`.
  - It runs the real `FleetLoop` with the `tests/fakes/fake_vast.py` provider (machines boot at
    once) and simulated workers: threads that behave like `lab.fleet.worker`, writing
    status/outbox/result objects.
  - It uses **real R2**, under `fleet/_harness/<id>/`, deleted at the end in a `finally`.
  - It measures scheduled-tick duration, hand-off tick duration, live pass duration and up/down
    latency, and prints p50/p95/max as JSON.
  - It is not a pytest test.
  - Fallback: if driving the real loop with fakes proves infeasible, the harness may instead
    measure R2 GET/PUT latency at concurrency W and predict tick time from the loop's per-tick op
    counts (count them in the code, and cite the lines). The report must then say it is a model.

- [ ] **Step 1: Write the failing tests.**
  - `test_io_workers_env_parsed_and_bounded`.
  - `test_vast_pacing_spans_processes`: two `multiprocessing` processes, each making 3 paced calls
    against a temp pace file; all 6 call times are at least 2.0 s apart.
- [ ] **Step 2: Run them and see them fail.** Then implement, run them until green, and commit.
- [ ] **Step 3: Write the harness.** Run it at N = 64, 160 and 256 with W = 8, 16 and 32, for
  5 min each.
  - Record a table in the report.
  - Recommend the W that keeps the scheduled tick's p95 under 20 s at 256 machines and the live
    pass p95 under 10 s.
  - Commit the harness.

### Task 5: Analysis tooling (Track C)

**Files:**
- Create: `scripts/powchain_measure.py`
- Test: `tests/test_powchain_measure.py`
- Fixture: a synthetic run directory built in the test (manifest, fleet_state, fleet_decisions,
  live/log.jsonl with `payloads`)

**Interfaces:**
- Consumes: the measure-mode stat line, and run files as written by the lab (`manifest.json`,
  `fleet_state.json`, `fleet_decisions.jsonl`, `live/log.jsonl` call lines with `ids`,
  `payloads`, `machines`, `received_at`).
- Produces: `python scripts/powchain_measure.py RUN_DIR [RUN_DIR ...] --out DIR [--label NAME]`.
  It writes these tidy CSVs:
  - `stat_lines.csv`: one row per stat line, with machine, card, vendor, $/h, epoch, tries, owners
    and gpu fields;
  - `machines.csv`: per machine, the sustained tries/s (median over epochs after the first two),
    boot s, life s, end reason and $;
  - `setups.csv`: per run, by card × vendor × K × D. It holds tries/s as median and 95% bootstrap
    CI over machines; matches observed and expected (tries × K / 2^D) with their ratio and exact
    Poisson 95% CI; and $ per 2^40 tries on the cost bases (in-task, all-rented, + k × tail for
    k = 0, 1, 2);
  - `matches_t.csv`: cumulative observed and expected matches against minutes;
  - `scaling.csv`: aggregate tries/s and efficiency against machines; up/down latency p50/p95;
    tick and pass p50/p95 from `fleet_loop.log`;
  - `summary.json`.
  It also writes PNG figures following the dataviz rules: matches(t) with the expected curve;
  tries/s per setup; matches per $ against K; scaling efficiency.
- Every number carries its kind (measured, derived, estimated or assumed) in a column or key.

- [ ] **Step 1: Write the failing tests.**
  - `test_setups_expected_matches_and_ratio_ci`, on a synthetic run with known tries and matches.
  - `test_cost_bases_and_tail_k`.
  - `test_scaling_efficiency`.
  - `test_units_are_powers_of_two_in_labels`.
- [ ] **Step 2: Run them and see them fail.** Then implement, run them until green, and commit.

### Task 6: Programme orchestration (Track C, after Task 5)

**Files:**
- Create: `scripts/powchain_programme.py`
- Create: `scripts/powchain_programme_d64.json` (the block definitions below)
- Test: `tests/test_powchain_programme.py`

**Interfaces:**
- Produces: `python scripts/powchain_programme.py PLAN.json --block N|all --run-dir DIR
  [--dry-run] [--cap-usd 500] [--deadline ISO] [--max-salad 45] [--max-vast 90]
  [--k-override 2^24]`.
- Each plan entry gives `name`, `providers`, `accelerator`, `machines`, `difficulty`, `groups`,
  `group_size`, `work`, `key_seed` (unique per run), `measure_target_matches`, `measure_max_s`,
  `budget_usd`, `timeout`, and `vast_interruptible`.
- The script builds the `lab sweep` command. The template is
  `.superpowers/handoff-2026-12-22/item2/d5-launch.template.sh` plus `--grid mode=measure` and
  the measure keys, with fixed fleets (`--machines N --accelerators MODEL:1`).
- **Before each launch** it checks the ledger:
  - spent = the sum of the programme's run manifests' accounted `spent_usd`;
  - committed = the full `budget_usd` of runs still active;
  - it refuses a launch unless spent + committed + new budget ≤ cap.
- **Running:**
  - It respects the per-provider machine ceilings (queues runs) and staggers Vast-using launches
    by 60 s.
  - It cancels a run (`lab cancel`) that has rented nothing after 10 min.
  - It stops launching at `--deadline` and cancels anything still running there.
  - It waits with `lab wait --done-file`, never a tight status loop.
- It appends every action to `programme.jsonl` in the run dir.
- `--dry-run` prints the commands and the ledger arithmetic without running anything.

**Block definitions** (`scripts/powchain_programme_d64.json`):
- **Block 2.**
  - For each of RTX3090, RTX4090, RTX5080 and RTX5090, on salad (batch) and vast (on-demand, no
    bids): 3 machines.
  - Each gets one D=64 run (work 2^40, max_s 1,200, target matches 1,537, budget $2.5) and one
    D=52 run (work 2^38, max_s 1,200, target 1,537, budget $2.5).
  - groups 1,024, group_size 3072-5120.
- **Block 3.** Salad only, D=52, work 2^38, max_s 1,200, budget $2.5 each, 3 machines:
  - RTX5080 and RTX3090 at K = 2^18, 2^20, 2^22, 2^24 and 2^26 (groups 1,024, group_size M-M with
    M = K/1,024);
  - RTX5090 at K = 2^22 and 2^24;
  - splits on RTX5080 at K = 2^22: (64, 65536-65536) and (16384, 256-256).
- **Block 4.** RTX5080, D=52, K = 2^22, max_s 1,500, target matches 10^9 (time-stopped):
  - 1 machine (salad), 4 (salad), 16 (salad), 64 (salad 45 + vast) and max (salad 45 + vast up
    to 120);
  - budgets $2, $3, $6, $15 and $25;
  - vast_interruptible on.
- **Block 5.** RTX5080, salad + vast, machines 165 (the most supply gives), D=64, work 2^40,
  target matches 1,537, max_s 39,600 (11 h), budget $360, timeout 11h30m, vast_interruptible on.
  K comes from `--k-override`, default 2^22.

- [ ] **Step 1: Write the failing tests.**
  - `test_command_matches_template_and_measure_keys`.
  - `test_ledger_counts_running_runs_at_budget`.
  - `test_refuses_over_cap`.
  - `test_provider_ceiling_queues_runs`.
  - `test_deadline_stops_launching_and_cancels`.
  - `test_dry_run_runs_nothing`. Everything goes through an injected `runner`, with no subprocess
    in tests.
- [ ] **Step 2: Run them and see them fail.** Then implement, run them until green, and commit.
- [ ] **Step 3: Dry-run every block and check its arithmetic.** The worst case for blocks 2-5
  (all budgets) must not exceed $500. Put the ledger table in the report. Expected: block 2 is
  16 x $2.5 = $40; block 3 is 14 x $2.5 = $35; block 4 is $51; block 5 is $360. Total $486.

### Task 7: Merge, final review, gates (controller)

- [ ] Merge tracks A, B and C into `feat/powchain-measure`.
- [ ] Run the full gates.
- [ ] Get a whole-branch review on the most capable model, then do one fix wave.
- [ ] Run the harness's recommended `LAB_FLEET_IO_WORKERS` in block 4 and block 5.
