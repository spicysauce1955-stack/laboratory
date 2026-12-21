# Task 9: live optimise smoke (`lab sweep --embarrassingly-parallel --optimize`)

Date: 2026-12-18. The first paid runs of optimise mode. Cap for the task: $8, re-run included.

**Result.** Run 1, `20261217-235956-38ed59`, used the brief's workload. It `succeeded`: 40/40
tasks verified, teardown `succeeded`, nothing of ours left on the account, and the other
experiments' rentals untouched. The lab recorded **$0.9758** against a $6 budget, and Vast billed
**$0.842** (settled: unchanged over four reads from 01:23 to 02:07 UTC). The run found two bugs,
both fixed with regression tests:
- `23d12a7`: every R2 call of a tick went one after another. A tick took ~21 s of its 30 s, so
  the hand-off idle gap stayed at ~25 s.
- `cf84b62`: a hand-off tick never weighed the upgrade of the machine it freed.

Run 2, `20261218-011408-ad7ccc`, was the one allowed re-run, made with both fixes in place to
verify them live. Its workload was 2^36 tasks and its budget $5. It `succeeded`: 40/40
verified, teardown `succeeded`, nothing left. The lab recorded $0.8335 and Vast billed $0.590.
- The idle gap fell from 24.6 s to **17.0 s** mean (median 20.9 -> 15.0 s), with 30 of 32
  hand-outs now made by hand-off ticks.
- No upgrade window arose in run 2, so fix 2 was exercised only by its test.
- Run 2 found a third bug, also fixed (`ebbc5aa`). A provisional (in-task) rate read up to 1.6x
  high, and one cap-bound rent took a $0.479/h card over a $0.110/h one that was faster.

**T9 total: $1.81 recorded, $1.43 Vast-billed**, against the $8 cap. Money for the plan so far is
about $1.26 before T9, so about **$2.69** Vast-billed now.

Evidence: `smoke-optimize-evidence.json`. It holds:
- both runs' files, projected to ids, labels, times, prices and amounts;
- each loop's log, as the loop redacted it, with URLs cut to `<url>`;
- the four account listings;
- Vast's own charges and contract times for our instances, read 7 times;
- the per-attempt worker-clock gaps;
- `fleet_eval summarize` for each run.

It holds no secrets and no URLs: the builder refuses any URL- or key-shaped text.

## What ran

```bash
uv run lab sweep --embarrassingly-parallel --optimize --budget 6 --max-machines 8 \
  --seeds 0-39 --grid work=137438953472 --grid batch=65536 --grid backend=auto \
  --work-key work --cycles-metric modmults --uv-project experiments/modmult \
  --command "python experiments/modmult/modmult.py" \
  --verifier experiments/modmult/verify.py:check --timeout 120m --yes
uv run lab wait 20261217-235956-38ed59 --timeout 4h          # one call; exit 0
```

- Run 1 ran code `a4238c3` (clean tree), lab 0.15.1, image
  `vastai/base-image:cuda-12.8.1-auto`, disk 30 GB. Each task was 2^37 modmults (65,536 chains of
  x = 2^21 steps). There was no `--accelerators`: optimise mode picked the models.
- The knobs were the defaults: `explore_models` 4, `explore_frac` 0.10, `reserve_frac` 0.10,
  slice 1,200 s, billing tail 600 s (R37), tick 30 s, boot allowance 1,200 s.

## The offer search: 79 models seen, and Vast honours the floor

The first search, at 00:00:15 UTC, ran three price bands. Each line below is the loop's own
(`fleet_loop.log`):

| band | floor | rows | models | price range ($/h) |
|---|---|---|---|---|
| 1 (cheapest) | none | 300 | 42 | 0.0483-0.2323 |
| 2 | >= 0.2323 | 300 | 45 | 0.2406-0.9417 |
| 3 | >= 0.9416 | 134 (a short page: everything above the floor) | 30 | 0.9550-9.7620 |

After the filters (single GPU, reliability, disk, CUDA, bandwidth, dead-host memo) it kept **734
offers of 79 distinct GPU models**. A single 300-row page would have shown 42 models.

**Vast honours `dph_total >= X`.** In each band, the cheapest row was at or above that band's
floor. This held for all 50 floored bands of run 1's 25 searches, and no line ever reported a
row below its floor (the log line added in `a4238c3` names any such row). Each floor sits just under the band below's
dearest row (`$0.9416` against `$0.9417`), so a tie is fetched twice and deduplicated, not lost.
The rows between a band's dearest and the next band's cheapest were simply not on the market.
Every search ended on a short page, so the market above the floor was read whole, in 3 bands.
The kept set held 78-85 models from one search to the next.

## The opening (R31, R33, R34): visible in the decision log

Seven came from the first tick, at 00:00:03. The eighth came at 00:04:46, once the first rates
were in:

| machine | decision | model, $/h | slice | why (reason text, shortened) |
|---|---|---|---|---|
| m01 | baseline | GTX 1080 Ti, 0.048 | $0.0275 | the cheapest model per hour: what a fixed fleet would rent, outside the exploration allowance |
| m02 | opening spread | RTX 4060, 0.090 | $0.0512 | model 2 of 4 spread over $0.048-$0.174/h; models whose first slice fits the **$0.1000 share = 10 % of $6 over 4+2** |
| m03 | opening spread | RTX 5070, 0.128 | $0.0729 | model 3 of 4 |
| m04 | opening spread | Q RTX 5000, 0.174 | $0.0988 | model 4 of 4 |
| m05-m07 | warm start | GTX 1080 Ti, 0.068 | $0.0388 each | machines 2-4 of **4 = min(8 slots // 2, 25 % of $6 / $0.0275)** |
| m08 (00:04:46) | cap-bound, fastest predicted | GTX 1080 Ti, 0.068 | $0.0388 | 7.59e7 cycles/s, provisional (R35, n=2); projected $1.507 <= $5.40 |

- R33's share is what bounded the spread. At B = $6 the share is $0.10, so only models up to
  about $0.176/h could be tried. No RTX 3090/4090/5090 was in reach. The spread reached three
  models, 4060, 5070 and Q RTX 5000, for `explore_usd` $0.2229 against a cap of $0.60.
- Each rent carries its `numbers` (`regime_code`, `basis_code`, `budget_usd`, `limit_usd`,
  `committed_usd`, `p_dead` 0.42 prior, `spread_share_usd`, `warm_start_n`, …), so
  `fleet_eval` read all of them: `exploration_rents_unmatched` 0.
- Every opening rent was budget-bound (`regime_code` 0). That is the no-headroom-shown default
  before any rate exists. From the first rate on, every decision was **cap-bound**
  (`regime_code` 1): the projection never came near the limit ($1.51 at most against $5.40).

## Every rent, release and swap

| time | decision | numbers |
|---|---|---|
| 00:00:03 | rent m01-m07 (above) | regime 0; committed $0.0275 -> $0.3669 |
| 00:04:46 | rent m08, GTX 1080 Ti, cap-bound | predicted_cps 7.59e7 (provisional, n=2), projected_total $1.507, remaining_work_time 9,140 s, median_boot 253 s, p_dead 0.14 |
| **00:35:51** | **release m05 (upgrade, cap-bound)** | GTX 1080 Ti measured 6.77e7 cycles/s, the slowest of 8 at the cap; candidate RTX 5070 offer at 4.13e8 (**6.10x** >= 1.5x), p_dead 0.28; projected $1.058 -> $1.033 with the swap; work left 2,616 s > 2 x 223 s boot + 333 s task |
| 00:36:21 | destroy m05 by id | confirmed (it was still listed) |
| 00:36:51 | rent m09, RTX 5070, cap-bound | measured n=1, 4.13e8 cycles/s at $8.63e-5 per 1e9 cycles; projected $1.044 |
| 01:03:22-01:11:38 | release m06, m08, m03, m04, m09, m02, m01 | "idle and no task is pending" (5 of them on hand-off ticks), each followed by a by-id destroy, confirmed |
| 01:12:26 | stop_all, destroy m07 | all 40 tasks terminal |

There were 24 extends, all of the form "N s of slice left (< 600 s) and work to do: +$x = 1,200 s".
Committed money peaked at **$1.1815**, against $6.

**The upgrade (R30) worked live, once.** m05 was the slowest measured machine when its first
task landed (34 min for one task, 0.068 Gmodmult/s). It went idle on a scheduled tick, which
weighed the swap and released it. Its replacement, an RTX 5070, was ready 3.5 min later and did
5 tasks, against the 1 task m05 had done in 34 min.

**It was the only swap, and that was the second bug** (`cf84b62`, below). The other four
1080 Tis went idle 6 more times while tasks were pending, with a 5070 measured at 4.4x their
rate.
- Five of those hand-outs were by a hand-off tick. A hand-off tick decided with
  `offers=None`, so it could never weigh an upgrade. The first, m01 at 00:24:15, came when m01
  was the slowest *measured* machine: m05-m08 had no verified task yet. By the logged state,
  every R30 condition held then: at the cap, nothing booting, 26 tasks pending, and 5070 offers
  4.4x faster.
- The sixth was a scheduled tick at 00:47:52, which assigned m01. By then m01 was not the
  slowest: m06 and m08 (0.079-0.080) were, and they were busy. R30 swaps only the slowest, and
  never mid-task.
So the run spent its last 10 min (01:03-01:13) waiting on 1080 Ti tasks handed out at
00:47-00:50, while the two 5070s sat released.

## Measured rates and $ per Gmodmult (run 1)

Every task built **CGBN on the box** (`gpu-cgbn`). Each machine's first task compiled with the
image's `nvcc` in 2.8-4.0 s, and later tasks reused the on-box tune cache. `auto` never fell back
to gpu-own. Every result passed its own 16-chain self-check and the laptop's verifier: 40/40, 0
wrong.

| model | machines | tasks | kernel Gmodmult/s (median, range) | end to end Gmodmult/s | task wall (median) | billed $/h | $ per Gmodmult end to end, at billed $/h |
|---|---|---|---|---|---|---|---|
| RTX 5070 (sm_120) | 2 | 16 | 0.446 (0.435-0.447) | 0.445 | 5.2 min | 0.1283 | **80-81 x 10^-6** |
| Q RTX 5000 (sm_75) | 1 | 7 | 0.272 | 0.270 | 8.6 min | 0.1739 | 179 x 10^-6 |
| RTX 4060 (sm_89) | 1 | 6 | 0.222 | 0.222 | 10.4 min | 0.0900 | 113 x 10^-6 |
| GTX 1080 Ti (sm_61) | 5 | 11 | 0.097 (0.068-0.103) | 0.097 | 23-34 min | 0.0483 / 0.0683 | 138-279 x 10^-6 |

- The 5070 was both the fastest card and the cheapest per unit of work, by 1.4x to 3.5x.
- The five 1080 Tis split into two speeds. m01 and m07 ran at 0.10 Gmodmult/s; m06, m08 and
  m05 ran at 0.079, 0.080 and 0.068. Same model and price, up to 1.5x apart (host clocks and
  power limits).
- All in, by the run's own figures (`fleet_eval summarize`): **$0.000178 per Gmodmult**
  ($0.9758 over 5,498 Gmodmult). The per-model figures, all in, are: 5070 $0.000115, 4060
  $0.000147, Q RTX 5000 $0.000232, 1080 Ti $0.000250.

## Dead launches

**Run 1: none.** 9 rentals, 9 ready, 0 strikes. Boot (rental to first ready status seen by a
tick) was 60-283 s, median 210 s. As launches resolved, the dead-launch prior of 0.42 fell to
p=0.14 for the 1080 Ti and 0.28 for the 5070.

**Run 2: one, an RTX 4070.**
- m09 (instance 66524128, host 161034) sent no ready status in 1,200 s. It was destroyed at
  its allowance with a strike on the host, and the model's p rose to 0.46.
- It cost $0.0559 by the lab's figure and $0.006 by Vast's (disk only, see the spend section).
- Its replacement, another 4070 on another host, booted in 211 s.
- Run 2's other boots ranged from 60 s to 20 min. The two Titan Xps were seen ready at 1,052
  and 1,202 s. The second was seen on the very tick its allowance ran out, and it survived
  because the tick reads statuses before it judges dead launches.
- Vast refused one create, with 410 Gone; nothing was created.

## Idle gap: result to next task

Two clocks are measured here, read from the R2 result records (`worker_gaps.py`, in the
evidence):
- the **worker gap**: on the worker's own clock, from a result's end to the next task's start;
- **result -> assign**: on the loop's clock, from that result's end to the assignment.

| | n | mean | median | range |
|---|---|---|---|---|
| Task 7 (fixed fleet, before hand-off) | 6 | 21 s (loop) | | 9-33 s |
| run 1, worker gap | 31 | **24.6 s** | 20.9 s | 11.5-47.0 s |
| run 1, result -> assign | 31 | 19.1 s | 17.3 s | 3.6-38.1 s |
| run 1, assign -> task start (worker's poll) | 31 | 5.6 s | 4.3 s | 2.0-9.6 s |
| run 1, hand-off ticks only (worker gap) | 19 | 24.8 s | | |
| run 2 (both fixes), worker gap | 32 | **17.0 s** | 15.0 s | 9.8-34.0 s |
| run 2, result -> assign | 32 | 13.4 s | 11.8 s | 5.4-28.7 s |
| run 2, assign -> task start | 32 | 3.6 s | 3.4 s | 2.3-6.9 s |

Task 12's hand-off was meant to bring this down to a few seconds. In run 1 it did nothing: a
hand-off tick's gap (24.8 s) was no better than a scheduled one's (24.5 s). The cause is fix 1
below. Each scheduled tick did its R2 work one call at a time, and R2's own `LastModified` times
show what that cost at 8 machines:
- about 8 s of status and result reads;
- then one assignment PUT every ~1.5 s.

That came to ~21 s of every 30 s interval, and ~30 s on the ticks that searched offers. The
result poll, and with it every hand-off, only had the few seconds left over. At the
evaluation's 20 machines a tick would have taken ~55 s. The loop was I/O-bound: 0.17 s of CPU a
minute.

With both fixes (run 2), the loop's share fell from 12.9 s to 7.6 s. What remains of the 17 s
was timed with R2's `LastModified` on each `result.json` (`decompose.py`, read-only):

| part of the gap (mean / median) | run 1 | run 2 |
|---|---|---|
| worker: task end -> its `result.json` lands (its own uploads) | 6.2 / 6.0 s | 5.8 / 6.0 s |
| loop: `result.json` lands -> assignment decided (poll <= 5 s, check, status read, decide) | 12.9 / 11.1 s | **7.6 / 6.3 s** |
| loop + worker: assignment -> next task starts (write, 2 s idle poll) | 5.6 / 4.3 s | 3.6 / 3.4 s |

"A few seconds" is not reached. The largest part left is the worker's own upload, about 6 s
from a task's end until its result record lands, which nothing on the laptop can shorten. The
loop's share is now the 5 s poll plus about 3 s of checking, deciding and writing. What would
bring the gap down further is a design change, not a fix:
- the worker writes its result record first and its other outputs after it;
- or the loop hands a machine its next task before checking the result.

## Spend: recorded against Vast-billed

The lab's figure is the decision core's `spent_usd`: the billed $/h x the loop's life of each
machine (from just before its create to the tick that confirms it gone), plus the **600 s
billing tail** (R37) for each machine. Vast's own figures come from the charges API
(`show_invoices_v1`, charges tree), filtered to this run's instance ids. Each row has a GPU
line, a disk line and bandwidth.

| | run 1 | run 2 |
|---|---|---|
| **lab `spent_usd`** (= `committed_usd` at the end) | **$0.9758** | **$0.8335** |
| lab: of which the 600 s tails (9 machines in each run) | $0.1404 | $0.2019 |
| **Vast, settled** | **$0.842** | **$0.590** |
| Vast: GPU + disk | $0.828 | $0.576 |
| Vast: bandwidth (0.3 GB down per machine; $0.006 at the $0.02/GB cap on run 1's m04) | $0.014 | $0.014 |
| lab / Vast | 1.16 | 1.41 |
| billing tail, Vast (disk hours - contract life), per machine | 3-278 s | 12-269 s |

- **Every machine stayed inside its 600 s tail.** The worst was 278 s, so R37's 600 s
  held with more than 2x to spare on all 18 rentals.
- **Vast bills no GPU time while an instance is still loading; only its disk.** On each GPU line
  the hours start when the container runs:
  - run 2's dead launch m09 billed $0.006, disk only, against $0.0559 recorded;
  - the two Titan Xps, which took 17.5 and 20 min to boot, billed 0.275 and 0.504 GPU hours
    against 0.589 and 0.776 disk hours.

  The lab prices every second of a rental at the full $/h, boot included. That is safe for the
  cap and the reason the lab ran 16-41 % above Vast. It also makes the lab's `c_eff`, and with
  it the sizing below, conservative, and R32 prices a dead launch at about 9x what Vast
  charged for this one.
- Settling: run 1's bill grew by $0.004 between 01:13 and 01:23. The GPU and disk lines of the
  three machines that ended last (m01, m02, m07) each moved by 0.022 h. It has not moved since.
  Run 2's bill was unchanged across three reads, at 02:01, 02:07 and 02:18, the last 17 min
  after it ended.

Both runs' figures, all bandwidth included, sit below what the lab recorded, so the cap was
never at risk.

## Teardown and the account

- Both runs ended with `teardown_status: "succeeded"`, `teardown_detail: {via: "fleet loop
  teardown", rounds: 0, outcomes: {}, remaining: []}`. Each `lab wait` exited 0, with
  `teardown_leaks`, `teardown_unknown` and `teardown_unconfirmed` all empty.
- Each of the 18 machines (9 per run) was ended by exactly one by-id destroy, recorded
  `confirmed`. Vast's contract records hold a `deleted_at` for all 18 (in the evidence).
- **The account, before (23:59:47 UTC) and after (01:13:24 UTC), was identical**: only the four
  `lab-break-hashes-*` rentals (66245048, 66245156, 66245271, 66245402). Our 9 rentals,
  `lab-vast-fleet-20261217-235956-38ed59-m01`…`m09`, existed only between the two reads.
  Run 2: the account before (01:13:59) and after (02:01:35) was again identical to these four.
  Our 9 rentals, `lab-vast-fleet-20261218-011408-ad7ccc-m02`…`m10`, existed only between the
  two reads. Its `m01` was never created: Vast refused it with 410 Gone.
- Nothing here acted on any instance this task did not create. There was no
  `lab reconcile --apply`, no SkyPilot server action and no queue write. Every Vast call from
  this task's own scripts was read-only and at least 2 s apart: 4 account listings and
  7 billing reads in all.
- **Vast rate-limited the shared account 3 times** (HTTP 429 on the run listing at 00:32:21,
  00:44:52 and 00:45:22, redacted correctly in `fleet_loop.log`). As designed, an unreadable
  listing meant nothing was rented or destroyed on its say-so, and the run lost nothing.

## `loop_failure()` and the budget

`scripts/fleet_eval.py summarize runs/20261217-235956-38ed59`:
- `loop_failure` is **None**, and there were no `problems` and nothing `missing`;
- `complete: true`, `over_budget: false`;
- `spent_usd` = `spent_manifest_usd` = `spent_state_usd` = $0.9758 (one definition, R13).

**The budget was never exceeded**, nor nearly reached. Spend peaked at $0.9758 and committed
money at $1.18, against $6; the projection's first figure was $1.507. Run 2: spend $0.8335
and committed money at most $1.15, against $5; `loop_failure` None, `over_budget` false,
`problems` empty.

`summarize`'s `optimiser` block:
- `exploration_usd` $0.508 (8.5 % of B: the spread machines' whole lives, not only their first
  slices);
- `median_boot_s` 210 and `median_machine_life_min` 66.4;
- the finish prediction: first 157 min at minute 4.7, which counted only the provisional 1080
  Ti rates; then 71.3 min at minute 36.8, against an actual 72.3 min;
- the projected total: first $1.507, last $1.044, against a final $0.976.

One cosmetic oddity: `dead_launches.destroy_decisions_naming_dead` reads 1 because m05's destroy
quotes the upgrade's text, which names a "dead launches p=0.28". There were no dead launches.

## Run 2: both fixes, live

```bash
uv run lab sweep --embarrassingly-parallel --optimize --budget 5 --max-machines 8 \
  --seeds 0-39 --grid work=68719476736 --grid batch=65536 --grid backend=auto \
  --work-key work --cycles-metric modmults --uv-project experiments/modmult \
  --command "python experiments/modmult/modmult.py" \
  --verifier experiments/modmult/verify.py:check --timeout 120m --yes
uv run lab wait 20261218-011408-ad7ccc --timeout 3h          # one call; exit 0
```

Run 2 used code `cf84b62` (clean), with both fixes. Its tasks were half size (2^36), so there
were more results, and so more hand-off gaps, per dollar. The budget was $5, which bounded T9's
worst case at about $6 (run 1's ~$1 plus $5). It `succeeded` in 47 min: 40/40 verified, teardown `succeeded`
(`rounds: 0`, `remaining: []`), $0.8335 recorded, $0.590 Vast-billed.

**Opening.** 14 searches, 28 floored bands, no row below a floor (77-85 models kept).
- Baseline: the cheapest Titan Xp, $0.046/h. **Vast refused it with 410 Gone** (the offer
  was taken), so nothing was created and nothing was charged, as designed.
- Spread: the $0.0833 share is 10 % of $5 over 6. It took an RTX 3060 laptop at $0.075, an
  RTX 4070 at $0.110 and a Q RTX 6000 at $0.142.
- Warm start: two more Titan Xps at $0.048.
- Then cap-bound rents on provisional rates:
  - m07, RTX 3060 laptop, 1.77e8;
  - m08, a **Q RTX 6000 at $0.479/h**, 4.36e8 provisional;
  - m09, RTX 4070, 3.83e8: a **dead launch**, destroyed at its 1,200 s boot allowance with a
    strike;
  - m10, RTX 4070, measured.

**The third bug (fixed, `ebbc5aa`).** m08's provisional rate was 0.8 x an in-task reading of
5.45e8. That is 1.56x the Q RTX 6000's kernel rate (0.35), and it ranked m08 over the RTX 4070
(3.83e8 provisional). The 4070 was in fact faster, 0.415 against 0.339 Gmodmult/s, at a quarter
of the price. In the end m08 did 8 of the 40 tasks at $415 x 10^-6 per Gmodmult, about 5x the
4070's cost per unit of work, and alone cost $0.343 of the run's $0.834.

The cause was in the worker's `MetricTail`. modmult logs its count every 5 s with no
`wall_time`. The worker reads the file every 15 s heartbeat, and it dated the *earliest* line
of each read at the read, so the lines read with it counted as work done in no time: up to
(15 + 10) / 15 high on a task's first statuses. The first point is now the latest line of the
first read, the value at that moment. With the 1.6x error gone, R35's 0.8x discount does what
it was sized for.

**Rates (CGBN on every task, built on the box in 2.9-4.7 s).**

| model | machines | tasks | kernel Gmodmult/s (median) | end to end Gmodmult/s | billed $/h | $ per Gmodmult end to end |
|---|---|---|---|---|---|---|
| RTX 4070 (sm_89) | 2 (+1 dead) | 10 | 0.418 | 0.415 | 0.110-0.123 | 74-88 x 10^-6 |
| Q RTX 6000 (sm_75) | 2 | 17 | 0.350 | 0.339 | 0.142 / **0.479** | 113 / 415 x 10^-6 |
| RTX 3060 laptop (sm_86) | 2 | 10 | 0.172 | 0.171 | 0.075-0.076 | 109-144 x 10^-6 |
| Titan Xp (sm_61) | 2 | 3 | 0.081 | 0.081 | 0.048 | 165-171 x 10^-6 |

**No upgrade window arose.** R30 swaps only while nothing in the fleet is booting, and from
01:14 to 01:46 something always was:
- the two Titan Xps took 17.5 and 20 min to become ready;
- m09 booted from 01:22 until it was declared dead at 01:42;
- m10 booted from 01:42 to 01:46.

By 01:46 the work left (about 700 s at the fleet's rate at 01:42) was under R30's "2 x median
boot + one task on the candidate". So fix 2 was not exercised live. Its regression test covers
it, and run 1 shows the scheduled-tick swap it extends working.

**An R2 outage, handled.** At 01:48:24 R2 returned `InternalError` on PutObject for six
assignment rewrites (the scheduled tick's heartbeat, written at once) and the state mirror. Each was logged. The hand-off tick at
01:48:33 skipped its write ("retried next tick"), and the next scheduled tick wrote them all.
Nothing was lost. This is the path the new concurrent-write test covers.

**The end.** The last task went to the slow Titan Xp m06 at 01:46:09. From 01:49 to 02:00 the
run waited on one or two slow machines, with the rest released: the same straggler pattern as
run 1 (finding 5).

## The evaluation workload

Recorded in [eval-protocol.md, Final workload](eval-protocol.md#final-workload):
**`seeds=0-94;work=137438953472;batch=65536;timeout=120m`**. That is 95 tasks of 2^37
modmults, $2.32 expected (29 % of B = $8), `T_est` 54.8 min.

The inputs come from run 1, as the protocol says, and are the figures `summarize` printed:

| input | value |
|---|---|
| `c_eff` | $0.000177504 per Gmodmult |
| `r_mid` | 0.445 Gmodmult/s (RTX 5070, the closest mid card) |
| `r_avg` | 0.2827 Gmodmult/s |
| `t_boot` | 210 s |

At `f = 0.60` the time check gives `T_est` = 109.9 min, so `f` was lowered to 0.29 for
`T_est` <= 55 min. Time binds, not money, because run 1's mean task rate is low (11 of 40 tasks
on 1080 Tis).

Sized from run 2's figures instead, the same rule gives 96 tasks at `f = 0.50` ($4.00
expected). So the task count holds whichever run is used.

The expected spend is uncertain by about 2x, $2.3-4.0, both well inside B. It is also
conservative: the lab prices boot that Vast does not bill (above).

## Findings and fixes

1. **Fixed (`23d12a7`): a tick's R2 calls go several at once.** These are the scheduled tick's
   status and result reads, its heartbeat rewrite of every assignment, the persist's two
   mirror writes and the poll's reads. An Assign's own write stays one at a time: it is
   applied only once written (fix round 1 corrected this wording, which had said "its
   assignment writes"). Up to `R2_IO_WORKERS` (8) run at once (`FleetLoop._gather`), and what they
   return is folded in on the loop's thread in the old order, so a run decides exactly as a
   serial one; a test checks this end to end. The poll starts no read after one fails or once
   a scheduled tick is due, and a hand-off tick's own I/O stays serial. Regression tests, under
   real latency:
   - calls overlap (and stay serial at `io_workers=1`);
   - a concurrent run's decisions equal a serial run's;
   - a failed poll read starts no further read;
   - a failed concurrent assignment write is retried the next tick.
2. **Fixed (`cf84b62`): a hand-off tick weighs the upgrade of the machine it frees.** It now
   decides with the offers the last scheduled tick holds. It does no search and makes no Vast
   call, and it still carries out only assignments, extends and releases, so the faster offer
   is rented by a scheduled tick once the released machine is gone. Regression test: the slow
   machine is released at its first idle moment. On the old code it ran a second 400 s task
   first. The never-rents test now also checks that a hand-off tick makes no Vast call.
3. **Fixed (`ebbc5aa`), found by run 2: the in-task rate read up to 1.6x high.** The worker's
   `MetricTail` now takes, as its first point, the latest line of its first read; before, it
   dated the earliest line at the read. Lines that carry a `wall_time` are unchanged.
   Regression tests:
   - undated lines read in batches every 15 s give the true rate (1.67x on the old code);
   - dated lines keep their own times.
4. **For a ruling: Vast bills no GPU time while an instance loads, only its disk.** The lab
   prices every second at the full $/h, which is safe for the cap. But it put the lab 16-41 %
   above Vast's bill here, it makes `c_eff` and the sizing conservative, and it makes R32's
   price for a dead launch about 9x what Vast charged for one ($0.0559 against $0.006).
   **Not changed**, because it is one definition of money (R13) feeding decide's projection.
   The billing tail stayed within 600 s on all 18 rentals (worst 278 s), so R37 holds.
5. *Design, not changed, for a ruling: the end of a run waits on its slowest machines.* R30
   swaps only the **single slowest** machine, and only when it is idle. When that one is busy,
   an idle machine 4x slower than the candidate takes a long task instead. And with no
   straggler rule, the last tasks go to whichever machine is idle, however slow. Run 1's last
   10 min ran on two 1080 Tis while 5070s sat released; run 2's last 11 min ran on a Titan Xp
   and a 3060 laptop. Possible rules:
   - weigh the slowest *idle* machine;
   - keep the last tasks off a machine far slower than the fastest;
   - re-run a straggler's task on an idle fast machine.
6. *Design, not changed: the idle gap's floor is about 17 s.* About 6 s of it is the worker's
   own uploads before its result record lands, and up to 5 s is the result poll. "A few
   seconds" needs one of two changes:
   - the worker writes its result record first;
   - or the loop assigns the next task before checking the result.
7. *Handled as designed:*
   - Vast rate-limited the shared account's listing 3 times (HTTP 429, run 1);
   - R2 failed 7 PUTs at once (`InternalError`, run 2);
   - Vast refused one create with 410 Gone (run 2).

   None of them cost a task or a cent.
8. *Minor, not fixed:* `fleet_eval`'s `destroy_decisions_naming_dead` matches the text "dead
   launches" quoted from an upgrade's reason (run 1's m05).
