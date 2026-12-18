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

- `T_opt` is the paired optimised run's **time to its last verified task** (the same measure the
  comparison uses; see [Measurements](#measurements)). Its wall-clock (manifest `started_at`, else
  `created_at`, to `ended_at`) is recorded beside it. `T_opt` falls back to the wall-clock only
  when no task was verified, and `pair.json`'s `t_opt_source` then says `FALLBACK wall-clock`. If
  the optimised run was incomplete, `t_opt_note` says so: `T_opt` is then the time to its last
  verified task, not to the end of the work.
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
- The cap is `min(20, --max-machines)` (R22), which is 20 in this protocol. It is derived, not a
  separate flag, so a resume cannot change it except through `--max-machines`, which is refused.

**What the cap does in practice.** With B = $8 and `T_opt` near 0.75 h, `floor(8 /
(dph x 0.75))` is at least 20 for any `dph` up to 8 / (20 x 0.75) = $0.53/h, so the cap binds for
every plausible cheapest card (a shorter `T_opt` only raises the raw N). The report prints the
rule as, for example, "20 x Tesla T4 @ $0.1160/h; raw 275, capped". In practice the baseline is therefore **20 x the cheapest-per-hour card**. Both arms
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
   --max-machines 20 <workload> --yes`. The run id is read from the output whatever the exit code
   and recorded at once. Then `uv run lab wait <run_id> --timeout 8h`.
4. **Snapshot.** The run's record is copied into `pair-<n>/optimised/`:
   - copied: the manifest, `fleet_spec.json`, `fleet_state.json`, `fleet_decisions.jsonl`, and
     per task `metrics.jsonl`, `verification.json`, `gpu.json` and `effective_config.json`;
   - not copied: `result.json` (about 19 MB gzipped per task) and logs;
   - URL query strings are stripped.

   The run's spend is recorded as `optimised.spent_usd`, conservatively: the largest of the
   manifest's `spent_usd` and `committed_usd` and the spend derived from `fleet_state.json`. It is
   the whole B when none of them is readable, when the only evidence is a manifest $0 with no
   `fleet_state.json` (`FleetRuntime.spent_usd` defaults to 0.0 and is written at submit), or when
   only the state is readable and some of its machines have no price. It is `max(evidence, B)`
   when the run's **loop died**: `end_reason` "fleet loop died", or a teardown done by the
   backend's dead-loop cleanup (`teardown_detail.via` "fleet destroy round …" or "none"). A loop
   that saved its state, rented and died before the next save leaves files that undercount by
   any amount, an empty `machines: {}` included. `spent_source` names which rule applied.

   **A void pair stops here (R25).** If the optimised run's loop died, or the run ended before
   any loop ran, it measured nothing: the pair is void, recorded as `void` in `pair.json`, and
   the harness exits 5 **without starting the baseline**. Spending up to B on a baseline would buy
   nothing. The pair is kept and re-run in a new `pair-<n>` (see "Pairs are never dropped").
5. **Baseline gates.** The money check runs again, now counting the optimised run's
   `spent_usd`. Then the survivor check runs again.
6. **Baseline rule, then baseline run.** Only after both gates pass, and with nothing between it
   and the submit, one offer search is made and `N` and the model are computed (with the 12
   cheapest models seen). The rule is never older than the submit it sizes. Then `uv run lab sweep
   --embarrassingly-parallel --budget 8 --accelerators <Model_Name> --machines N --max-machines 20
   <same workload> --yes`, `lab wait`, a snapshot into `pair-<n>/baseline/`, and
   `baseline.spent_usd` by the same rule as step 4. `pair.json` gets `total_spent_usd`, the sum of
   the two.
   - Every take of the rule is appended to `baseline_rule_history`, failed takes included, and
     `baseline.rule_take` names the one the baseline ran with.
   - A resumed pair whose baseline was never submitted takes the rule **again** (a stale rule
     must not size a later launch). The history keeps the earlier takes, and the report shows the
     number of takes, so a re-take cannot quietly pick a better market.
7. **Final survivor check.** Exit 0 only when every evaluation run's rentals are gone and
   neither run is void. A baseline whose loop died voids the pair too: the harness exits 5 after
   this check.

**Resume and failure rules:**

- Re-running the same `pair` command resumes. A recorded run id is never resubmitted.
- A resume must be the same pair. It refuses (exit 2, `pair.json` untouched) when `--budget`,
  `--tasks` or `--max-machines` differs from the recorded value or, for `--max-machines`, from
  the optimised run's own `fleet_spec.json`.
- An `--optimised-run-id`/`--baseline-run-id` is refused the same way when it differs from a
  recorded run id, names the other arm's run or another pair's run, or when its
  `fleet_spec.json` cannot be read or does not match the pair: the mode (`optimize` for the
  optimised arm, `fixed` for the baseline), the budget, and the tasks (one per grid cell and
  seed, compared as overrides, seed and work).
- A run id in a sweep's output is tracked whatever the exit code. With no readable id:
  - exit 0: lab created a run. The pair stops (exit 5) with the submit still marked as begun;
  - killed by a signal (negative exit): the detached loop may already have started. The same;
  - any other non-zero exit: the submit **rents nothing** (only the loop rents, and a failed
    submit never starts one), so the mark is cleared and a re-run retries.
- A submit that began but never recorded its id refuses to continue (exit 5) until the run is
  adopted with `--optimised-run-id` or `--baseline-run-id` (find it with `uv run lab list`). Such
  a submit may have created a paid run.
- `lab wait` exits 1 (gave up) or 2: stop (exit 5). The run stays bounded by its own budget.
- `lab wait` exits 3 or 6 (teardown leaked or unknown): this is recorded, and the survivor check
  decides. The provider's listing is the authority.

**Pairs are never dropped.**

- A pair whose arm failed, ran out of budget or was refused is reported as it is, incomplete arm
  included. Cherry-picking good pairs is not allowed.
- A pair may be re-run only when a **harness or lab bug** (not the market) invalidated it. The
  re-run goes into a new `pair-<n>` directory, the invalid pair is kept, and the bug is named in
  the report.
- A run whose loop died, or that ended before any loop ran, is such a case: the pair is void
  (R25). The report marks it `VOID` with the reason, and it is never counted as a win for
  either arm.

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

**Units.** One unit throughout, the one `summarize` prints: rates in **Gmodmult/s** (10^9
modmults/s) and cost in **$ per Gmodmult**. `$ per 10^12` (the kernel race's unit) is $ per
Gmodmult x 1000 and appears only as a second column in the report.

**Sizing formula** (`fleet_eval.py size`, pure arithmetic):

- `x = 2^round(log2(r_mid x 10^9 x t_task / batch))`. This is a power of two, so `work` is an
  exact multiple of the batch.
  - `r_mid`: one task's end-to-end Gmodmult/s on a mid card (RTX 3090 class).
  - `t_task = 5 min`. The 2-10 min band keeps tasks short enough to spread over many machines.
- `n = round(f x B / (c_eff x work / 10^9))` tasks, seeds `0..n-1`.
  - `f = 0.60`: the optimised run should need about 60 % of B.
  - `c_eff`: the **all-in** $ per Gmodmult of an optimise run, i.e. `spent_usd /
    (cycles_verified / 10^9)`. It includes billed boot, exploration, dead launches and the tail.
- Check: `T_est = t_boot + n x work / (M_eff x r_avg x 10^9)` must land in **30-60 min**.
  - `M_eff = 15`, about 75 % of the 20-machine ceiling, which allows for ramp-up.
  - If `T_est > 60 min`, lower `f` until `T_est <= 55 min`. B is never raised.
  - If `T_est < 30 min`, raise `f` to at most 0.75. If it is still under 30 min, accept that and
    record it. Money outranks the time window.
- Per-task timeout `120m`. A task takes about 5.1 min on an RTX 3090, so the timeout covers cards
  down to 5.1 / 120, about 1/24 of its rate (a task on a T4 at 0.15 Gmodmult/s takes about
  15 min). A tighter timeout would make the baseline's result about our timeout rather than its
  card.
- `size` **refuses** (exit 2) a rate outside 0.01-100 Gmodmult/s, a cost outside 10^-6 to 0.1 $ per
  Gmodmult, a task that takes less than 2 or more than 10 min at `r_mid`, and a task count outside
  20-2000. These bounds exist to catch a units slip (modmults/s where Gmodmult/s is meant, or $
  per 10^12 where $ per Gmodmult is meant), which would otherwise size a run of one task or of
  hundreds of thousands.

**Provisional inputs**, from `research/18-vast-fleet/kernel-race.md` (CGBN, batch 65536,
kernel-only rates, which are within 1 % of end-to-end):

| input | provisional value | source |
|---|---|---|
| `r_mid` | 0.45 Gmodmult/s | RTX 3090: 0.422 (1x box), 0.479 (2x box) |
| `r_avg` | 0.6 Gmodmult/s | a mix of 3090s (0.45) and 4090s (0.99) |
| `c_eff` | **$0.00025 per Gmodmult** ($0.25 per 10^12) | best per-card $/10^12: 3090 1x 0.137, 4090 0.173, 5090 0.180, T4 0.213 (billed $/h 0.208, 0.616, 0.776, 0.116); about 1.4x for billed boot (5-14 min per machine; 14 of 25 billed min on the T4 race box), exploration (at most 10 % of B by `explore_frac`), dead launches and the tail |
| `t_boot` | 10 min | the race boxes: 731-1562 s wall, boot included |

The formula's output, `fleet_eval.py size --usd-per-gmodmult 0.00025
--rate-mid-gmodmults-per-s 0.45 --rate-avg-gmodmults-per-s 0.6`:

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

1. `uv run python scripts/fleet_eval.py summarize runs/<task-9 run id>`. Read these figures,
   all already in the units `size` takes:
   - `usd_per_gmodmult` ($ per Gmodmult), which gives `c_eff`;
   - `gpu_models["RTX 3090"].median_task_gmodmults_per_s` (Gmodmult/s; or the closest mid card
     measured), which gives `r_mid`;
   - `task_rate_mean_gmodmults_per_s` (Gmodmult/s, the mean end-to-end rate over every verified
     task, i.e. per machine), which gives `r_avg`;
   - `optimiser.median_boot_s`, which gives `t_boot`.
2. `uv run python scripts/fleet_eval.py size --usd-per-gmodmult <c_eff>
   --rate-mid-gmodmults-per-s <r_mid> --rate-avg-gmodmults-per-s <r_avg> --boot-min
   <t_boot/60>`, then apply the time check above. Copy the figures as printed: `size` refuses
   values in other units.
3. Write the output's `tasks` string here, with the inputs used, and commit it.

**Final workload:** `seeds=0-94;work=137438953472;batch=65536;timeout=120m` (95 tasks,
x = 2^21, 1.31 x 10^13 modmults). Set 2026-12-18 from the Task 9 run `20261217-235956-38ed59`
(the brief's workload, `--optimize --budget 6 --max-machines 8`; see
[smoke-optimize.md](smoke-optimize.md)).

| input | value | from `summarize` |
|---|---|---|
| `c_eff` | $0.000177504 per Gmodmult | `usd_per_gmodmult` ($0.9758 recorded over 5,498 Gmodmult) |
| `r_mid` | 0.445 Gmodmult/s | `gpu_models["RTX 5070"].median_task_gmodmults_per_s`; no RTX 3090 was rented, and the 5070 is the closest mid card measured (the race's 3090: 0.42-0.48) |
| `r_avg` | 0.2827 Gmodmult/s | `task_rate_mean_gmodmults_per_s` |
| `t_boot` | 3.50 min | `optimiser.median_boot_s` 210 s |

1. `size` at `f = 0.60` gives 197 tasks, $4.81, and **`T_est` = 109.9 min**, over 60 min.
2. Lowered, as the rule says, until `T_est <= 55 min`:
   - `f = 0.30`: 98 tasks, 56.4 min;
   - **`f = 0.29`: 95 tasks, $2.32 expected (29 % of B), `T_est` 54.8 min**.

   The command:

   ```
   fleet_eval.py size --usd-per-gmodmult 0.00017750352046157135
     --rate-mid-gmodmults-per-s 0.44500262627630555
     --rate-avg-gmodmults-per-s 0.2826500579217327 --boot-min 3.5019 --frac 0.29
   ```

   A task takes 5.15 min at `r_mid`.
3. **Time, not money, binds.** Run 1's mean rate per task is low because 11 of its 40 tasks
   ran on GTX 1080 Tis (about 0.1 Gmodmult/s). So at about 60 % of B the optimised run would
   need about 110 min, and the expected spend lands at 29 % of B, not about 60 %. B stays $8,
   a cap and not a target, and is never raised.
4. **Cross-check against the second Task 9 run** (`20261218-011408-ad7ccc`, with the fixes,
   2^36 tasks, `--budget 5`):
   - its inputs: `c_eff` $0.000303 per Gmodmult (half-size tasks carry the same boot and
     tail; a $0.479/h card picked on an inflated provisional rate, since fixed; one dead
     launch), `r_mid` 0.415 (RTX 4070) and `r_avg` 0.294;
   - its sizing: `T_est` <= 55 min at 96 tasks (`f = 0.50`, $4.00 expected).

   The two runs agree on the task count to within 1 %. They disagree on the expected spend,
   $2.32 against $4.00, and both are inside B. A baseline fleet of the cheapest cards
   (Pascal, about 0.08-0.10 Gmodmult/s) needs about 27 min a task, which the 120 min timeout
   covers.

## Money

- At most **6 runs x $8 = $48**, the plan's Task 11 cap. Each run's budget is its own hard cap.
- The harness refuses a run unless `ledger total + (this pair's optimised spend) + $8 <= $100`.
- Between pairs, add the pair's spend to the money ledger (`optimised.spent_usd`,
  `baseline.spent_usd` and their sum `total_spent_usd` are in `pair.json`, each by the
  conservative rule of step 4) before passing `--spent-so-far` for the next pair.
- Resuming a pair after the ledger already counts its optimised run double-counts that run. That
  is conservative, and the $24 reserve absorbs it.
- `spent_usd` is the lab's figure, with one definition (R13): the decision core's
  `MachineRecord.spent_usd`, summed over the run's machines. It is the billed $/h x rental time,
  at the offer's $/h x 1.10 for a machine no listing priced (R39), plus the **reserved** billing
  tail for each ended machine: 10 min since R37. Vast's measured tails were 1-4.3 min in the
  spike and 6.1 min in the first live run, so the reserve is usually more than Vast bills. It
  does **not** include bandwidth. Each task uploads its result (about 19 MB gzipped, about
  2.7 GB per run at 140 tasks) at the host's `inet_up_cost`, which no filter bounds.

  Task 11 compares the ledger with Vast's own billing.

## Measurements

These are computed by `fleet_eval.py report` from the snapshots alone; it never calls Vast. Per run:

- **Time to the last verified task.** The latest `ended_at` among verified tasks' accepted
  attempts, minus the run's start. Comparable between arms only when both verified every task.
  Otherwise the pair's time ratio is left empty, with the reason.
- **Wall-clock.** From the run's start to its end, teardown included.
- **Dollars spent.** The larger of `manifest.fleet.spent_usd` and the state-derived figure.
  `fleet_eval` computes the state figure by calling the same function the loop uses
  (`MachineRecord.spent_usd` over `fleet_state.json`'s machines, with the run spec's
  `billing_tail_s`; a machine still live counts to the run's end), and never re-derives it.
  Both figures are shown next to the headline as "headline (manifest / state)". A difference
  over max($0.01, 2 %) is listed as a problem ("spend disagrees"). A finished run's figures
  agree, so a gap means a real disagreement: a stale or defaulted manifest, or a state the
  manifest was not written from. A machine record the core cannot read has no spend and is
  named as a problem.
- **Achieved $ per Gmodmult.** Spend / (verified modmults / 10^9); $/10^12 (= $ per Gmodmult x
  1000) is shown too, the unit of the kernel race. This is comparable even when a run is
  incomplete.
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
    (`explor|opening|spread|unmeasured`), as $ and as % of B. This counts each such machine's
    **whole-life** spend, extensions and billing tail included, while `explore_frac` bounds
    only their **first slices** (`MachineRecord.explore_usd`): a spread machine that turns out good keeps working
    and keeps billing under the same reason. So `exploration_frac_of_budget > 0.10` is expected
    by construction and is not, on its own, a breach of the exploration allowance.
  - *Blind-rent spend:* spend on machines rented before their model had any verified result. This
    is a definition that needs no wording from the decision log.
  - *Churn:* rents, releases, destroys and extends, plus median machine lifetime and median boot.
  - *Predicted vs actual finish:* every `Decision.numbers` key matching
    `eta|finish|remaining_work_time|remaining_time` is read as seconds from the decision (or an
    epoch time for `*_at`). The first, middle and last predictions are compared with the actual
    last verified task.
  - *Projected vs actual spend:* keys matching `projected_total`, compared with the run's spend.

Per pair, an **outcome** with a winner, decided in this order:

- both arms verified every task: the faster by time to the last verified task (`time_ratio`);
- exactly one arm verified every task: that arm wins, whatever its ratios;
- neither did: the larger verified fraction, compared directly (the ratio is only displayed, and
  it is empty when the baseline verified nothing);
- a void pair (a run whose loop died or never ran) has no winner and is shown as `VOID`.

And the ratios:

- `time_ratio` = baseline / optimised time to the last verified task (only if both are complete);
- `usd_per_gmodmult_ratio` = baseline / optimised $ per Gmodmult;
- `throughput_ratio` = optimised / baseline average Gmodmult/s;
- `spend_ratio` = baseline / optimised spend;
- `verified_fraction_ratio` = optimised / baseline fraction of tasks verified.

For every ratio, > 1 means the optimiser did better (for spend, that it spent less). Across pairs,
every ratio is reported per pair with its n, min, median and max, and the winners are counted
(void and undecided pairs separately). **No mean alone:** one pair mostly measures the market's
luck.

## Known biases and limits (stated before the data)

- **Order.** The optimised run always goes first, so the baseline meets a market 1-2 h later. It
  is the same order in every pair, so this is a bias and not noise. Its direction is unknown.
- **Dead-host memory carries over (order effect, known direction).** `DeadHostMemo` is
  home-wide, not per run (`dead_host_memo.json`, 6 h TTL, a host is dead after 2 strikes), and
  `VastFleet.search` takes it. If the fleet consults it, hosts that failed to boot in the
  optimised run are skipped by the baseline that follows, and by later pairs within 6 h. That
  favours the baseline (and later pairs) on dead launches, and it is the same in every pair.
  Dead launches are reported per arm and per pair, so the effect is visible but not removed. The
  harness's own rule search does not pass the memo, so the rule sees the whole filtered market.
- **`T_opt` from an incomplete optimised run.** The time to its last verified task is then shorter
  than the time to finish the work, which raises the raw N. With the cap binding this rarely
  changes N, and `t_opt_note` records it.
- **Supply.** The baseline model's offer count is recorded (`offers_of_model`). If fewer than N are
  on offer, the fixed fleet gets fewer machines than the rule asked for; this is reported, not
  corrected.
- **Bandwidth** is outside `spent_usd`. The billing tail is inside it as the reserved 10 min,
  which can differ from what Vast bills (see [Money](#money)).
- **Three pairs** show the spread. They are not enough for a significance claim, and the report
  will not make one.
- The report depends on the run files Task 6 writes. If those differ, the report names what is
  missing instead of guessing. The `Decision` reason wording and `numbers` keys for exploration and
  predictions belong to Task 8; if they differ, only those two signals are affected (blind-rent
  spend and churn need no wording).
