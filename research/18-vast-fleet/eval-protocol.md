# Evaluation protocol: `--optimize` against the fixed baseline

**Status.** Fixed before the first pair, except for one number: the workload size is
**provisional** until the live optimise smoke (Task 9) has measured the run's all-in cost. That
number is then recomputed with the formula below, written into [Final workload](#final-workload)
and committed **before pair 1 starts**. Nothing in this document changes after pair 1 starts. A
deviation is recorded in the report as a deviation, not edited in here.

**Harness.** `scripts/fleet_eval.py` (`pair`, `report`, `survivors`, `summarize`, `size`). The
spec's method is in `docs/superpowers/specs/2026-12-17-vast-adaptive-parallel-design.md`
("Evaluation" and "Test experiment").

## Question

How much does live optimisation (`lab sweep --embarrassingly-parallel --optimize`) improve the
time and the cost of a fixed set of independent tasks? The comparison is against choosing machines
by hourly price, which is what the lab does today. Both runs get the same tasks and the same budget.

## The two arms

| | optimised | baseline (user decision) |
|---|---|---|
| flags | `--optimize --budget B --max-machines 20` | `--budget B --accelerators <model> --machines N --max-machines 20` |
| machines | the optimiser chooses models and counts, and rents/releases live | N machines of one model, fixed |
| model | its choice (no `--accelerators`) | the **cheapest-per-hour single-GPU model** among the filtered offers at that moment |
| N | its choice, at most 20 | `max(1, floor(B / (dph_cheapest x T_opt_hours)))`, capped at 20 |
| tasks | the same `--seeds`/`--grid` | identical |

The baseline's terms:

- `T_opt` is the paired optimised run's **wall-clock**, from the manifest's `started_at` (else
  `created_at`) to its `ended_at`. If those times are unreadable, `T_opt` falls back to the
  first rental to the last machine end in `fleet_state.json`; `pair.json` names the source used.
- `dph_cheapest` is that model's cheapest offer, as `dph_total` (compute plus storage for the
  requested disk).
- The filters are those of `VastFleet.search`, which are also the fleet's own:
  - `num_gpus=1`;
  - `reliability>=0.95`;
  - rentable and not rented;
  - disk at least the run's `disk_gb` (30 GB);
  - `inet_down_cost<=0.02 $/GB`;
  - `cuda_max_good>=12.8`, which the default image needs.
- A multi-GPU offer never counts, even when it is cheaper per hour: every fleet machine is a
  single-GPU rental.
- The cap is `min(20, --max-machines)`, which is 20 in this protocol.

**What the cap does in practice.** With B = $8 and `T_opt` near 0.75 h, `floor(8 /
(dph x 0.75))` reaches 20 for any `dph` below about $0.53/h, so the cap binds for every plausible
cheapest card. In practice the baseline is therefore **20 x the cheapest-per-hour card**. Both arms
then have the same machine ceiling and differ in how they choose machines: by hourly price
(baseline) or by measured $ per modmult and time to finish (optimised). The binding cap also means
the baseline does not spend B within `T_opt`. It spends `20 x dph` per hour until the work or the
budget runs out.

## Pair procedure

There are **three pairs** at **B = $8**. Each pair runs the optimised run first, then the baseline
immediately after, because the baseline's size depends on the optimised run (user decision). Every
step is `fleet_eval.py pair` and is recorded in `research/18-vast-fleet/eval/pair-<n>/pair.json`:

1. **Money check.** It refuses (exit 4) if `--spent-so-far` (the money ledger's total) + B >
   `--money-cap` ($100). The check counts nothing else, so the ledger figure passed must already
   include every earlier pair's actual spend.
2. **Survivor check.** It refuses (exit 3) if any rental of **any evaluation run** (every run id
   recorded under `eval/`, plus `--also-check`) is still listed on the account:
   - The check uses `VastFleet.instances_for_run`, which is the anchored label match and nothing
     broader. Another project's `lab-break-hashes-…` rentals never match.
   - A run still listed is re-checked after 30, 60 and 90 s, because Vast keeps listing a destroyed
     instance for a while.
   - An unreadable listing counts as a failure (fail closed).
   - The harness **never destroys anything**. A survivor is the run's own teardown problem; the
     remedy is the run's teardown, then a `lab reconcile` dry run, applied only to what is ours.
3. **Optimised run.** `uv run lab sweep --embarrassingly-parallel --optimize --budget 8
   --max-machines 20 <workload> --yes`. The run id is recorded at once. Then `uv run lab wait
   <run_id> --timeout 8h`.
4. **Snapshot.** The run's record is copied into `pair-<n>/optimised/`:
   - copied: the manifest, `fleet_spec.json`, `fleet_state.json`, `fleet_decisions.jsonl`, and
     per task `metrics.jsonl`, `verification.json`, `gpu.json` and `effective_config.json`;
   - not copied: `result.json` (about 19 MB gzipped per task) and logs;
   - URL query strings are stripped.
5. **Baseline rule.** The money check runs again, now counting the optimised run's recorded
   `spent_usd` (the whole B if that is unreadable). One offer search is made; `N` and the model
   are computed and recorded with the 12 cheapest models seen. The rule is taken once: a resumed
   pair reuses the recorded rule.
6. **Baseline run.** The survivor check runs again. Then `uv run lab sweep --embarrassingly-parallel
   --budget 8 --accelerators <Model_Name> --machines N --max-machines 20 <same workload> --yes`,
   `lab wait`, snapshot into `pair-<n>/baseline/`.
7. **Final survivor check.** Exit 0 only when every evaluation run's rentals are gone.

**Resume and failure rules:**

- Re-running the same `pair` command resumes. A recorded run id is never resubmitted.
- A submit that began but never recorded its id refuses to continue (exit 5) until the run is
  adopted with `--optimised-run-id` or `--baseline-run-id`. Such a submit may have created a paid
  run.
- `lab wait` exits 1 (gave up) or 2: stop (exit 5). The run stays bounded by its own budget.
- `lab wait` exits 3 or 6 (teardown leaked or unknown): this is recorded, and the survivor check
  decides. The provider's listing is the authority.

**Pairs are never dropped.**

- A pair whose arm failed, ran out of budget or was refused is reported as it is, incomplete arm
  included. Cherry-picking good pairs is not allowed.
- A pair may be re-run only when a **harness or lab bug** (not the market) invalidated it. The
  re-run goes into a new `pair-<n>` directory, the invalid pair is kept, and the bug is named in
  the report.

Command per pair (the workload string is the [final one](#final-workload)):

    uv run python scripts/fleet_eval.py pair --budget 8 --spent-so-far <ledger total> \
        --tasks '<workload>' --out research/18-vast-fleet/eval/pair-<n>

## Workload

The workload is the 2048-bit modmult fixture (`experiments/modmult`):

- `command`: `python experiments/modmult/modmult.py`
- `--uv-project`: `experiments/modmult`
- `--verifier`: `experiments/modmult/verify.py:check`
- `--work-key`: `work`
- `--cycles-metric`: `modmults`
- `backend=auto`, which resolves to gpu-cgbn after the kernel race.

A task is `batch = 65536` chains of `x` steps, so `work = 65536 x x` modmults. `work` must be a
multiple of the batch, and the harness refuses anything else before paying for a boot.

**Sizing formula** (`fleet_eval.py size`, pure arithmetic):

- `x = 2^round(log2(r_mid x t_task / batch))`. This is a power of two, so `work` is an exact
  multiple of the batch.
  - `r_mid`: one task's end-to-end modmults/s on a mid card (RTX 3090 class).
  - `t_task = 5 min`. The 2-10 min band keeps tasks short enough to spread over many machines.
- `n = round(f x B / (c_eff x work))` tasks, seeds `0..n-1`.
  - `f = 0.60`: the optimised run should need about 60 % of B.
  - `c_eff`: the **all-in** $ per modmult of an optimise run, i.e. `spent_usd /
    cycles_verified`. It includes billed boot, exploration, dead launches and the tail.
- Check: `T_est = t_boot + n x work / (M_eff x r_avg)` must land in **30-60 min**.
  - `M_eff = 15`, about 75 % of the 20-machine ceiling, which allows for ramp-up.
  - If `T_est > 60 min`, lower `f` until `T_est <= 55 min`. B is never raised.
  - If `T_est < 30 min`, raise `f` to at most 0.75. If it is still under 30 min, accept that and
    record it. Money outranks the time window.
- Per-task timeout `120m`. It covers cards down to about 1/24 of an RTX 3090's rate (a task on a
  T4 at 1.5e8/s takes about 15 min). A tighter timeout would make the baseline's result about our
  timeout rather than its card.

**Provisional inputs**, from `research/18-vast-fleet/kernel-race.md` (CGBN, batch 65536,
kernel-only rates, which are within 1 % of end-to-end):

| input | provisional value | source |
|---|---|---|
| `r_mid` | 4.5e8 modmults/s | RTX 3090: 4.22e8 (1x box), 4.79e8 (2x box) |
| `r_avg` | 6e8 modmults/s | a mix of 3090s (4.5e8) and 4090s (9.9e8) |
| `c_eff` | **$0.25 per 10^12** | best per-card $/10^12: 3090 1x 0.137, 4090 0.173, 5090 0.180, T4 0.213 (billed $/h 0.208, 0.616, 0.776, 0.116); about 1.4x for billed boot (5-14 min per machine; 14 of 25 billed min on the T4 race box), exploration (at most 10 % of B by `explore_frac`), dead launches and the tail |
| `t_boot` | 10 min | the race boxes: 731-1562 s wall, boot included |

The formula's output, `fleet_eval.py size --usd-per-gmodmult 0.00025 --rate-mid 4.5e8 --rate-avg 6e8`:

| | value |
|---|---|
| `x` | 2^21 = 2,097,152 |
| `work` per task | 2^37 = 137,438,953,472 modmults |
| task time at the measured rates | T4 15.3 min, RTX 3090 5.1 min, RTX 4090 2.3 min, RTX 5090 1.9 min |
| tasks | 140 (seeds 0-139), 1.92e13 modmults |
| expected optimised spend | $4.81 (60 % of B) |
| `T_est` | about 46 min |

**Provisional workload:** `seeds=0-139;work=137438953472;batch=65536;timeout=120m`

### Final workload

After Task 9, before pair 1:

1. `uv run python scripts/fleet_eval.py summarize runs/<task-9 run id>`. Read these figures:
   - `usd_per_gmodmult`, which gives `c_eff`;
   - the RTX 3090-class `median_task_gmodmults_per_s` (or the closest mid card measured), which
     gives `r_mid`;
   - the mean per-task rate, which gives `r_avg`;
   - `optimiser.median_boot_s`, which gives `t_boot`.
2. `uv run python scripts/fleet_eval.py size --usd-per-gmodmult <c_eff> --rate-mid <r_mid>
   --rate-avg <r_avg> --boot-min <t_boot/60>`, then apply the time check above.
3. Write the output's `tasks` string here, with the inputs used, and commit it.

**Final workload:** _(set after Task 9)_

## Money

- At most **6 runs x $8 = $48**, the plan's Task 11 cap. Each run's budget is its own hard cap.
- The harness refuses a run unless `ledger total + (this pair's optimised spend) + $8 <= $100`.
- Between pairs, add each run's spend to the money ledger (both runs' `spent_usd` are in
  `pair.json`) before passing `--spent-so-far` for the next pair.
- Resuming a pair after the ledger already counts its optimised run double-counts that run. That
  is conservative, and the $24 reserve absorbs it.
- `spent_usd` is the lab's figure: billed $/h x rental time. It does **not** include:
  - Vast's billing tail (1-4.3 min after deletion, spike);
  - bandwidth. Each task uploads its result (about 19 MB gzipped, about 2.7 GB per run at 140
    tasks) at the host's `inet_up_cost`, which no filter bounds.

  Task 11 compares the ledger with Vast's own billing.

## Measurements

These are computed by `fleet_eval.py report` from the snapshots alone; it never calls Vast. Per run:

- **Time to the last verified task.** The latest `ended_at` among verified tasks' accepted
  attempts, minus the run's start. Comparable between arms only when both verified every task.
  Otherwise the pair's time ratio is left empty, with the reason.
- **Wall-clock.** From the run's start to its end, teardown included.
- **Dollars spent.** `manifest.fleet.spent_usd`. A state-derived figure (each machine's billed or
  offer $/h x rented time) is shown next to it.
- **Achieved $ per Gmodmult.** Spend / verified modmults x 1e9; $/10^12 is shown too, the unit of
  the kernel race. This is comparable even when a run is incomplete.
- **Modmults/s over time.** In 5-min bins, each verified task's modmults are spread evenly over its
  accepted attempt. Each bin is shown with the machines live, $/h live, and the rents, releases
  and destroys from the decision log in that bin. Also the average: verified modmults / time to
  the last verified task.
- **Dead launches.** Machines that were rented and ended without ever becoming ready, and what they
  cost. Destroy decisions whose reason names a dead launch are counted alongside.
- **GPU models used.** Per model:
  - machines and dead launches;
  - verified tasks;
  - median end-to-end task rate (the fixture's final `modmults_per_s`) and median kernel-only rate
    (`gpu.json`);
  - kernel (`gpu-cgbn`, `gpu-own` or `cpu`, from `gpu.json`);
  - spend, and $ per Gmodmult.
- **Every answer checked.** A verifier is configured, every verified task's on-box self-check is
  present and passed, and wrong results (attempts the loop's verifier rejected) are counted.
- **Optimiser signals** (meaningful for the optimised arm; shown for both):
  - *Exploration spend:* spend on machines whose rent decision's reason names exploration
    (`explor|opening|spread|unmeasured`), as $ and as % of B.
  - *Blind-rent spend:* spend on machines rented before their model had any verified result. This
    is a definition that needs no wording from the decision log.
  - *Churn:* rents, releases, destroys and extends, plus median machine lifetime and median boot.
  - *Predicted vs actual finish:* every `Decision.numbers` key matching
    `eta|finish|remaining_work_time|remaining_time` is read as seconds from the decision (or an
    epoch time for `*_at`). The first, middle and last predictions are compared with the actual
    last verified task.
  - *Projected vs actual spend:* keys matching `projected_total`, compared with the run's spend.

Per pair:

- `time_ratio` = baseline / optimised time to the last verified task (only if both are complete);
- `usd_per_gmodmult_ratio` = baseline / optimised;
- `throughput_ratio` = optimised / baseline average modmults/s;
- `spend_ratio` = baseline / optimised.

For every ratio, > 1 means the optimiser did better (for spend, that it spent less). Across pairs,
every ratio is reported per pair with its n, min, median and max. **No mean alone:** one pair
mostly measures the market's luck.

## Known biases and limits (stated before the data)

- **Order.** The optimised run always goes first, so the baseline meets a market 1-2 h later. It
  is the same order in every pair, so this is a bias and not noise. Its direction is unknown.
- **Supply.** The baseline model's offer count is recorded (`offers_of_model`). If fewer than N are
  on offer, the fixed fleet gets fewer machines than the rule asked for; this is reported, not
  corrected.
- **Bandwidth and the billing tail** are outside `spent_usd` (see [Money](#money)).
- **Three pairs** show the spread. They are not enough for a significance claim, and the report
  will not make one.
- The report depends on the run files Task 6 writes. If those differ, the report names what is
  missing instead of guessing. The `Decision` reason wording and `numbers` keys for exploration and
  predictions belong to Task 8; if they differ, only those two signals are affected (blind-rent
  spend and churn need no wording).
