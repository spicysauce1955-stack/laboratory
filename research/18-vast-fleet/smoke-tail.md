# Task 13-live: the tail rules on real Vast (`--optimize`)

Date: 2026-12-18. Cap for the task: $4, re-run included. Code: `162d13a` (Task 13 merged, clean
tree), lab 0.15.1.

**Result.** Both runs `succeeded` with every task verified and teardown `succeeded`. Nothing of
ours was left on the account, and the other experiments' rentals were untouched. **No bug was
found, and no code was changed.**

| | run 1 `20261218-052616-bfe953` | run 2 `20261218-060441-a55409` |
|---|---|---|
| workload, budget, cap | 32 x 2^36, $4, 8 machines (the brief's command) | 32 x 2^36, $3, 16 machines (the one re-run) |
| tasks verified | 32/32 | 32/32 |
| spend recorded / Vast-billed | **$0.6307 / $0.444** (settled) | **$1.4091 / $0.679** (settled, see below) |
| holds | 2 held releases, 7 held tasks | none |
| backups / superseded | 0 / 0 | **1 / 1** |
| R30 upgrade (slowest idle) | 1 | 0 |
| `fleet_eval` tail | **184 s (3.1 min)** | 644 s (10.7 min) |
| fastest / slowest machine | 6.96x (4070S / 1080 Ti) | 2.42x (3060 laptop / Titan Xp) |

**Task total: $2.04 recorded, $1.12 Vast-billed.**

Every Task 13 rule that came up behaved as specified on real Vast:
- the hand-out by predicted end: 16 assigns carried the "sooner by less than the hold margin"
  note;
- two held releases. Each of the 7 held tasks ended within -39 s to +10 s of the end its hold
  predicted;
- an R30 upgrade of the slowest idle machine;
- a backup that won. It was predicted to end at +1964 s and ended at +1961 s;
- a supersede that left no strike, no failure, no rate sample and no late result read.

Run 1's tail was 3.1 min, against 10.7 and 12.7 min in Task 9. Run 2's tail was 10.7 min, but
it was mostly the fleet's last wave of tasks rather than a wait on one straggler (see "The
tail").

Not exercised live:
- the worker killing a running superseded attempt. The loser had finished its task on its own
  and was uploading when its box was destroyed;
- a backup's extend coming last;
- a backup refused for money;
- a backup of an overdue attempt;
- a hold counting an extend against the headroom.

These stay covered by the simulation and unit tests only.

Two design findings are for a ruling, not fixes (findings 1 and 2):
- In a cap-bound tick, run 2 rented a **GTX 1660 S at $1.478/h**, 23x that model's cheapest
  offer. The lab recorded $0.739 for it, 52 % of the run's spend, and Vast billed $0.238. It
  never ran a task.
- A task's one backup goes to the first idle machine that qualifies, even when a much faster
  one frees up a minute later.

Evidence: `smoke-tail-evidence.json`. It holds:
- both runs' files, projected to ids, labels, times, prices and amounts;
- each loop's log, as the loop redacted it, with URLs cut to `<url>`;
- the four account listings;
- Vast's charges and contract times for our instances, read 3 times per run;
- the worker-clock gaps;
- `fleet_eval summarize` for each run, and the tail analysis;
- the R2 reads of the superseded attempt's machine (status, plus the seq, action and task of
  its assignment, never its URLs) and its result objects;
- the tail measures of these two runs and of Task 9's two.

It holds no secrets and no URLs: the builder refuses any URL- or key-shaped text.

## What ran

```bash
uv run lab sweep --embarrassingly-parallel --optimize --budget 4 --max-machines 8 \
  --seeds 0-31 --grid work=68719476736 --grid batch=65536 --grid backend=auto \
  --work-key work --cycles-metric modmults --uv-project experiments/modmult \
  --command "python experiments/modmult/modmult.py" \
  --verifier experiments/modmult/verify.py:check --timeout 120m --yes
uv run lab wait 20261218-052616-bfe953 --timeout 3h          # one call; exit 0

# the one re-run (see "Why a re-run"): a smaller budget and more machines
uv run lab sweep ... --budget 3 --max-machines 16 ...         # otherwise identical
uv run lab wait 20261218-060441-a55409 --timeout 3h          # one call; exit 0
```

- The knobs were the defaults: `explore_models` 4, `explore_frac` 0.10, `reserve_frac` 0.10,
  slice 1,200 s, billing tail 600 s, tick 30 s, boot allowance 1,200 s, `max_attempts` 3. The
  hold margin is `max(0.25 x the idle machine's task time, 2 x tick)`.
- Each run had one `lab wait`. Progress was read from the run's **local** files only:
  `fleet_decisions.jsonl` and `manifest.json`, through a file tail that makes no network call.
  There was no `lab status` loop.
- One small read-only watcher (`supersede_watch.py`) also tailed the local decision file. On a
  supersede `skip`, it read the losing machine's R2 status object every 4 s for 150 s, plus the
  seq, action and task of its assignment, and kept only the changes.
- The runs had no `--accelerators`, so optimise mode picked the models. Every verified task built
  CGBN on the box (`gpu-cgbn`, nvcc 2.0-4.7 s), with no fallback. All 64 verified results passed
  the on-box self-check and the laptop's verifier: 0 wrong.

## Run 1: the hand-out by predicted end, holds, and the upgrade

**Opening (05:26:21 UTC).** The first search read 3 bands and kept 773 offers of 85 models.
Across the run's 14 searches, no row came back below its floor in 28 floored bands.

| machine | decision | model, $/h | boot s | tasks |
|---|---|---|---|---|
| m01 | baseline | GTX 1070 Ti, 0.048 | 150 | 2 |
| m02 | opening spread ($0.0667 share) | GTX 1080 Ti, 0.068 | 90 | 2 |
| m03 | opening spread | RTX 5060 Ti, 0.092 | 510 | 7 |
| m04 | opening spread | RTX 4070S, 0.117 | 540 | 11 |
| m05 | warm start (2 of 4) | GTX 1070 Ti, 0.048 | 330 | 2 |
| m06 | warm start (3 of 4) | **GTX 1070 Ti, 0.301** | 510 | 2 |
| m07 | 05:28:51, cap-bound, provisional | GTX 1080 Ti, 0.068 | 60 | 1 |
| m08 | 05:35:21, cap-bound, provisional | GTX 1080 Ti, 0.068 | 300 | 1 |
| m09 | 05:42:21, the upgrade's replacement | RTX 4070S, 0.110 | 480 | 4 |

m06 shows that the warm start takes the cheapest model's offers in price order, as fixed mode
does, so a third GTX 1070 Ti came at 6x the first's price (finding 3).

**The hand-out by predicted end.** Eight assigns carried the note "`mXX` would end it at +a s
against its +b s, sooner by less than the hold margin". Five of them went to a 1070 Ti or
1080 Ti, three to the 5060 Ti. For example,
at +1038 s m01 (GTX 1070 Ti) took s18 at +878 s, because the RTX 4070S m04 would have ended it
at +690 s, which is not sooner by the 219 s margin. So the slow machines' last tasks were handed
out at +840 to +1332 s, when the fast machines' queues were long enough that those tasks would
end on a slow machine about when they would end on a fast one.

**Holds: two held releases.** Each released machine's reason names the held tasks and the
machine each waits for. Every held task was then run by a fast machine. The prediction in the
table is the decision time plus the `+N s` the reason gives for that task.

| release | held task | held for | predicted end | taken by | actual end | actual - predicted |
|---|---|---|---|---|---|---|
| m08 (GTX 1080 Ti) at +1710 s, scheduled tick; it would have ended s26 at +861 s (margin 215 s) | s26 | m04 | +1871 | m04 | +1860 | -11 s |
| | s27 | m09 | +1906 | m09 | +1904 | -2 s |
| | s28 | m04 | +2018 | m03 | +2028 | +10 s |
| | s29 | m03 | +2044 | m04 | +2005 | -39 s |
| | s30 | m09 | +2058 | m09 | +2057 | -1 s |
| | (6th held, unnamed: "and 1 more") | | | | | |
| m01 (GTX 1070 Ti) at +1919 s, hand-off tick; it would have ended s31 at +879 s (margin 220 s) | s31 | m04 | +2161 | m04 | +2154 | -6 s |

- `numbers`: `held_tasks` 6 and 1, `held_end_s` 161 and 242, `own_end_s` 861 and 879,
  `hold_margin_s` 215 and 220.
- No hold counted on an extend, so `held_extend_usd` is absent.
- s28 and s29 swapped targets between the two fast machines, because the hand-out is
  re-simulated every tick. The released machine would have ended each held task 10-12 min
  later than the fast machine did.

**R30 on the slowest idle machine.** At +900 s (05:41:21) m07 (GTX 1080 Ti, 1.005e8
cycles/s measured) was released, with this reason: "the slowest idle one of 8 machines at the
max_machines cap". Its numbers:
- offer RTX 4070S at $0.117/h, predicted 4.667e8: 4.64x;
- projection $0.683 -> $0.663 <= $3.60;
- 1590 s of work left against 2 x 315 s boot plus a 147 s task.

Its replacement m09 was ready 8 min later and did 4 tasks. **It does not single out the Task 13
change:** at that moment m07 was also the slowest *measured* machine of the whole fleet. The
three 1070 Tis, slower but busy, had no verified task yet. So the pre-Task-13 rule would have
made the same swap.

**Why no backup.** Nothing was pending from +2017 s, when s31 went to m04. The attempts still
running were:
- s22 on m02 (GTX 1080 Ti), due at +2137 s;
- s24 on m06 (GTX 1070 Ti), due at +2150 s;
- s31 on m04.

The idle machines (m03, 5060 Ti; m09, 4070S) would take 208 s and 137 s for a task, plus the
60 s margin. That beats neither slow attempt, with about 100-130 s left on each. They were
released ("idle and no task is pending"), and no reason says "a backup of …", so no backup was
refused for money. By construction, the hold rule handed the slow machines only tasks they
would end about when a fast machine would. With predictions this good, no attempt ran late
enough to be worth backing up. The last three tasks (s22 on a 1080 Ti, s24 on a 1070 Ti, s31
on a 4070S) ended within 21 s of one another (+2133, +2145 and +2154 s).

## Why a re-run

Run 1 left backups and supersede, the riskiest of Task 13's new live paths, unexercised. Those
paths are two concurrent attempts of one task, a result read for each, a supersede, and the
loser's worker being told to stop. The evaluation spends up to $48 on this code next. The brief
allows one re-run with a smaller budget or more machines if the task total stays at or under
$4, and run 1 had recorded $0.63. Run 2 used `--budget 3 --max-machines 16`, so the worst
total was $3.63. More machines on the same 32 tasks let the fast machines drain the queue while
slow first tasks still have minutes left, which is the situation backups are for.

## Run 2: a backup, and its supersede

**Opening (06:04:46).** The cheapest model was now the Titan Xp:
- the baseline Titan Xp offer was **refused by Vast (410 Gone)**, and nothing was created;
- the spread rented a GTX 1660 S ($0.062), an RTX 3060 laptop ($0.075) and an RTX 5060 ($0.088);
- the warm start rented two Titan Xps ($0.048).

Cap-bound rents then followed, ranked by predicted speed:
- 06:07: five 3060 laptops;
- 06:09:46: three GTX 1660 S, at **$0.064, $0.175 and $1.478/h**. R36 allows at most 5 free
  slots per model until two models are verified, so the 3060 laptops were full, and the 1660 S
  was the next fastest model. See finding 1;
- 06:17:46: a Titan Xp, the same offer that had returned 410 Gone at 06:04 (it did so again),
  and another refused with 400;
- 06:18:16: three more 3060 laptops.

16 machines were created. m04, the RTX 5060, was a **dead launch**, destroyed at its 1,200 s
allowance with `dead_launch` 1. It cost $0.0445 by the lab's figure and $0.000 by Vast's (disk
only).

**The straggler.** At +1080 s (06:22:46) the Titan Xp m06 was idle. The hand-out gave it s31:
"m02 would end it at +774s against its +1007s, sooner by less than the 252s hold margin".
- s26-s30, earlier in spec order, were left for the busy 3060 laptops.
- m06 had no verified task. So its 1,007 s came from the Titan Xp's provisional in-task rate x
  0.8 (R35).
- Its real time was about 890-905 s.

**The backup.** It was made at +1419 s (06:28:25), on a hand-off tick, with nothing pending:

| | running attempt | backup |
|---|---|---|
| task, attempt | s31 #1 | s31 #2 (`backup`: true) |
| machine | m06, Titan Xp, $0.048/h | m12, GTX 1660 S, $0.064/h |
| started | +1080 s | +1419 s |
| predicted end | +2133 s (`running_end_s` 714) | **+1964 s** (`backup_end_s` 546) |
| actual | finished on its own between about +1972 and +1986 s (still `running` at 06:37:38.7, `uploading` at 06:37:52.3) | **ended +1961 s, verified: the winner** |
| outcome | `superseded` at +1970 s | `ok` |

- The assign's numbers were: `hold_margin_s` 136, `backup_usd` $0.0205,
  `projection_with_backup_usd` $1.582, `limit_usd` $2.70.
- The backup's own prediction was 3 s off. The running attempt's was about 150 s pessimistic
  (R35's 0.8 on a provisional rate), so the real gain was about 10-25 s, not the 169 s it was
  weighed at.
- The backup went to m12 because it was the only idle rated machine at that hand-off tick.
  Faster 3060 laptops (about 360 s a task) went idle from +1459 s, but a task gets one backup
  in its life. A 3060 laptop at +1459 s would have ended s31 at about +1820 s (finding 2).

**The supersede, and when the loser's worker stopped.**

| time (UTC) | since the win | what | source |
|---|---|---|---|
| 06:37:27.5 | -9 s | m12's attempt ends (worker clock); its `result.json` lands at 06:37:31.2 | result record, R2 |
| **06:37:36.8** | **0** | hand-off tick verifies m12's result: `skip` "s31 attempt 1 on m06 is superseded: attempt 2 on m12 verified first … any result it still uploads is ignored" (`superseded` 1, `attempt` 1) | decision log |
| 06:37:38.7 | +2 s | m06's status: `running` s31#1, `seq_seen` = its old assignment; the assignment still names s31#1 (a hand-off tick writes only Assign/Extend/Release, and the run was over) | R2 watch |
| 06:37:47.3 | +10 s | scheduled tick: "stopping: all 32 tasks terminal", release assignments written, **destroy m06 by id, confirmed** (`strike` 0, `dead_launch` 0) | decision log |
| 06:37:50.8 | +14 s | Vast's `deleted_at` for m06's contract | contract record |
| 06:37:54.9 | +18 s | m06's last status: `uploading` s31#1, `seq_seen` still the old one: it never read the release | R2 watch, LastModified 06:37:56 |
| 06:37:56.7 | +20 s | the last sign of m06's worker: `results/s31/1/result.tar.gz` (23,560 B) lands; **no `result.json` for attempt 1 was ever written** | R2 listing |

So the loser's worker stopped about 14-20 s after the win, when its box was destroyed. It had
finished computing by itself 2-16 s after the win, so **no running task was killed**, and the
path where a worker drops an attempt on a newer assignment ("preempted by a newer
assignment") did not run live.

**The superseded attempt is clean:**
- in `fleet_state.json` it reads `outcome: "superseded"`, `exit_code: null`, `cycles: null`,
  with `ended_at` at the supersede;
- m06 has `consecutive_task_failures` 0, `cycles_verified` 0, and no strike on its destroy;
- no attempt anywhere is `failed`, `lost` or `wrong`;
- **no late result read.** The loop's local `tasks/d5945daf-s31/` holds the winner's files
  (`gpu.json`: GTX 1660 SUPER, `verification.json`: passed). R2 has no record for attempt 1,
  and the loop logged nothing about attempt 1 after the skip.

`fleet_eval summarize` counts `backups` 1 and `superseded` 1, which agrees with the state.

**Releases.** 13 machines were released "idle and no task is pending", 9 of them on hand-off
ticks. None was a held release, and none was a backup refused for money. There was no
upgrade: R30 waits while anything boots, something was booting until +1440 s, and after that
the fleet was below its cap.

Three of those releases came at +1440 s: m13 and the two machines that only just became ready
then, m14 ($1.478/h) and m17. m14 had booted for 1,140 s and m17 for 630 s, while the rent
rule had assumed a 90 s median boot. That median is taken over finished boots only, so the
long boots still in progress were not counted (finding 4).

## The tail

`fleet_eval summarize`'s `tail` runs from the last task's first assignment, which is when the
queue empties, to the run's end. The same measures for Task 9's two runs, from their files:

| run | tasks | machines | wall | queue empty at | **tail** | queue empty -> last verified | 90 % verified -> last | last verified gap |
|---|---|---|---|---|---|---|---|---|
| T9 run 1 (2^37, $6, 8) | 40 | 9 | 73.0 min | +62.4 min | **10.7 min** | 594 s | 387 s | 48 s |
| T9 run 2 (2^36, $5, 8) | 40 | 9 | 47.2 min | +34.5 min | **12.7 min** | 702 s | 664 s | 225 s |
| T13 run 1 (2^36, $4, 8) | 32 | 9 | 36.7 min | +33.6 min | **3.1 min** | 137 s | 126 s | 10 s |
| T13 run 2 (2^36, $3, 16) | 32 | 16 | 33.7 min | +23.0 min | **10.7 min** | 584 s | 291 s | 105 s |

- **Run 1: 3.1 min, against Task 9's 10.7-12.7 min.** The fleet was very mixed: the RTX 4070S
  ran 6.96x faster than the slowest GTX 1080 Ti. The holds kept the last six tasks off the slow
  machines (two held releases), and the slow machines' last tasks, handed out by predicted end,
  ended with the fast ones. In Task 9, by contrast, the run spent its last 10 min on two 1080 Tis
  while the 5070s sat released.
- **Run 2: 10.7 min by the same measure, but not a straggler wait.** With 16 machines for 32
  tasks the queue emptied at +23 min, with 13 attempts in flight (6-15 min tasks) and two
  machines still booting. The
  fleet was busy for 82 % of its live machine-time after the queue emptied. Idle machines were
  released at once, so that 82 % counts their time only until their release. The one straggler
  (s31 on the Titan Xp) ended 105 s after the last other task, and its backup ended it about
  10-25 s sooner than it would have ended alone. Run 2's fleet was much less mixed: 2.42x
  between the fastest and the slowest model.
- Neither run is a controlled comparison with Task 9: the workloads, budgets, fleets and markets
  all differ, and n = 2. What the runs show is the mechanism working as specified: holds where
  the fleet was mixed, and a backup that won where a slow attempt outlived the queue. The
  simulation measured the effect, a median tail of 885 -> 765 s (Task 13 report).

## Rates per model

| run | model | machines | tasks | kernel Gmodmult/s (median) | end to end | task wall (median) | billed $/h |
|---|---|---|---|---|---|---|---|
| 1 | RTX 4070S | 2 | 15 | 0.524 | 0.519 | 137 s | 0.110-0.117 |
| 1 | RTX 5060 Ti | 1 | 7 | 0.339 | 0.338 | 208 s | 0.0915 |
| 1 | GTX 1070 Ti | 3 | 6 | 0.082 | 0.082 | 844 s | 0.048, **0.301** |
| 1 | GTX 1080 Ti | 3 | 4 | 0.074 (0.068-0.102) | 0.074 | 939 s | 0.068 |
| 2 | RTX 3060 laptop | 9 (m17: no task) | 25 | 0.187 | 0.187 | 371 s | 0.075-0.087 |
| 2 | GTX 1660 S | 4 (m14: no task) | 6 | 0.133 | 0.132 | 524 s | 0.062, 0.064, 0.175, **1.478** |
| 2 | Titan Xp | 2 (m06: superseded only) | 1 | 0.082 | 0.082 | 847 s | 0.048 |
| 2 | RTX 5060 | 1 dead | 0 | | | | 0.0875 |

Worker idle gap (result to next task, the worker's own clock):
- run 1: mean 12.5 s, median 11.8 s (n = 23, 21 of them on hand-off ticks);
- run 2: mean 11.5 s, median 10.8 s (n = 20);
- Task 9's run 2: 17.0 s.

Nothing in Task 13 targets this gap, so it is reported, not claimed.

## Spend: recorded against Vast-billed

The lab's figure is the decision core's `spent_usd`: the billed $/h x the loop's life of each
machine, plus the 600 s billing tail (R37). Vast's figures come from the charges API, filtered
to each run's instance ids.

| | run 1 | run 2 |
|---|---|---|
| **lab `spent_usd`** (= `committed_usd` at the end) | **$0.6307** | **$1.4091** |
| of which m06 / m14 (see finding 1 and 3) | m06 $0.2342 | m14 **$0.7390** |
| **Vast, settled** | **$0.444** | **$0.679** |
| Vast: GPU + disk / bandwidth | $0.436 / $0.008 | $0.640 / $0.039 |
| Vast: m06 / m14 | m06 $0.157 | m14 $0.238 (0.160 GPU h at $1.467) |
| lab / Vast | 1.42 | 2.08 |
| billing tail, Vast (disk hours - contract life), per machine | 42-261 s | -18 to 251 s |

- Settling: run 1 read $0.436 at 06:04, then **$0.444 at 06:43 and 06:49**. Run 2 read
  **$0.679 at 06:43, 06:49 and 06:55** (17 min after its end).
- Every machine stayed inside the lab's 600 s tail. The worst was 261 s.
- Run 2's lab/Vast ratio is high because Vast bills no GPU time while an instance loads, which
  was already known from Task 9. m14 spent 1,140 s booting: the lab priced all of it at
  $1.478/h, while Vast billed 9.6 min of GPU. The dead RTX 5060 was $0.0445 to the lab and
  $0.000 to Vast.
- The budget was never at risk. Run 1's committed money peaked at $0.92 against $4, and run 2's
  at $1.83 against $3.

## Teardown and the account

- Both runs: `teardown_status: "succeeded"`, `teardown_detail: {via: "fleet loop teardown",
  rounds: 0, outcomes: {}, remaining: []}`. Each `lab wait` exited 0, with `teardown_leaks`,
  `teardown_unknown` and `teardown_unconfirmed` all empty.
- Each of the 25 machines (9 + 16) was ended by one by-id destroy, recorded `confirmed`, and
  Vast's contract records hold a `deleted_at` for all 25.
- **The account listings matched before and after both runs**: only the four
  `lab-break-hashes-*` rentals (66245048, 66245156, 66245271, 66245402). The listings were taken
  at 05:26:11 and 06:03:28 for run 1, and at 06:04:34 and 06:41:39 for run 2. Our rentals were:
  - `lab-vast-fleet-20261218-052616-bfe953-m01`…`m09`;
  - `lab-vast-fleet-20261218-060441-a55409-m02`…`m19`, without m01, m15 and m16, which Vast
    refused.

  They existed only between those reads. The abort rule never came near: spend peaked at $1.41
  against $4.40, and no rental of ours was listed after either run.
- Nothing here acted on any instance this task did not create. There was no
  `lab reconcile --apply`, no SkyPilot server action and no queue write. Every Vast call from
  this task's own scripts was read-only and at least 2 s apart: 4 account listings and 6 billing
  reads (each one charges query and one contracts query). Neither loop log shows a 429 or any
  error line.
- `scripts/fleet_eval.py summarize`, for both runs:
  - `loop_failure` None, `problems` empty, `missing` empty;
  - `complete: true`, `over_budget: false`;
  - `spent_usd` = `spent_manifest_usd` = `spent_state_usd`.

## Findings

1. **For a ruling, not changed: a cap-bound rent ignores price.** Cap-bound ticks rank by
   predicted speed (R30), and every offer of one model predicts the same speed. So once the
   faster model's slots were full (R36: at most 5 per model until two models are verified), the
   tick took the 1660 S offers cheapest-first down to **$1.478/h**: 23x the model's best offer,
   at $3.89e-3 per 1e9 cycles against $1.69e-4.
   - Its slice was $0.84 (28 % of B). It raised the projection from $0.683 to $1.796 for 8 %
     more fleet speed.
   - It booted for 19 min, was released the tick it became ready, and did no task. That cost
     $0.739 recorded (52 % of the run) and $0.238 on Vast.
   - The only alternative at that tick was an empty slot: the Titan Xp and RTX 5060 had no
     prediction yet.

   This follows R30 as written, and the evaluation's winner is decided on time, so it is not a
   bug. But it inflates optimise mode's spend and $/Gmodmult in the pairs. It also uses up
   headroom that holds and backups are gated on. A guard such as "skip an offer whose predicted
   $/cycle is more than k x the best offer's" would bound it. Whether to add one before the
   evaluation is the controller's call.
2. **Design, not changed: a task's one backup goes to the first idle machine that qualifies.**
   - m12 (1660 S, 545 s a task) took s31's backup 40 s before the first faster 3060 laptop went
     idle. A 3060 laptop would have ended s31 about 140 s sooner.
   - "One backup per task, ever" then kept it there. Re-targeting a backup to a much faster
     machine would be a new rule.
   - Separately, R35's 0.8 discount on a provisional rate made the running attempt look 150 s
     slower than it was, so the backup's real gain was about 10-25 s.
3. *Observation: the warm start rents the cheapest model's dearer offers.* Run 1's third GTX
   1070 Ti cost $0.301/h, 6x the first. Fixed mode, the baseline, does the same (cheapest offers
   of its model, in price order), so the arms stay comparable. It cost $0.234 recorded and
   $0.157 on Vast for 2 tasks.
4. *Minor, not fixed:*
   - **The median boot counts finished boots only.** At run 2's 06:18:16 rents, it read 90 s
     while five machines had been booting for 8-14 min. In-progress boots are a lower bound on
     their own boot time, and counting them would have read about 270 s. The 2 x boot gate would
     still have passed (970 s of work left).
   - **A refused offer is retried.** The offer Vast refused with 410 Gone at 06:04 was chosen
     again at 06:17 and refused again. It costs no money, only a slot for one tick.
5. *Not exercised live:* see the list after the result table. The simulation and the Task 13
   tests are their only evidence. No bug turned up, so the evaluation's first pair is the next
   live exercise of these paths.

## Can the evaluation proceed?

**Yes, on this code.** Every tail path that ran live did what the spec says, money stayed
inside the cap, and teardown was clean. Two things are worth a ruling before the first pair:
- finding 1: a price guard on cap-bound rents. It changes spend, not correctness;
- whether to accept finding 2 as a known limit.
