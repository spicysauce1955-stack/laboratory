# Priors run 1: `--optimize` with cross-run rate priors (supplementary, outside the protocol, n = 1)

> **Supplementary.** This run is **not** one of the evaluation protocol's pairs and does not count
> toward its verdict. It answers one question about Task 15 (`lab.fleet.priors`): with priors
> seeded from the evaluation's own seven runs, does the optimise opening pick the fast models,
> and what does the run achieve? It is n = 1, run on 2026-12-19 at 18:00 UTC in that evening's
> market, 7.5 h after pair 3's optimised run. It is reported on its own, never mixed into the
> pair statistics.

## What ran

- **Run:** `20261219-180052-d995f2` (sweep id the same). `lab sweep` exited 0 at 18:01:01.8Z.
- **Code:** branch `feat/vast-fleet` at 145c465 (Task 15 merged, with its fix round 2). The
  manifest says `git_dirty: true`; its diff bundle holds an empty `tracked.patch` and, untracked,
  only this directory's four input files (`backfill.json`, `preview.json`, `rates-seed.jsonl`,
  `rates.jsonl`).
- **Command:** the pairs' optimised arm, verbatim (`pair-3/pair.json` `optimised.command`, as
  `scripts/fleet_eval.py`'s `sweep_cmd(..., optimize=True)` builds it):

  ```
  LAB_FLEET_PRIORS_FILE=<this dir>/rates.jsonl \
  uv run lab sweep --embarrassingly-parallel --optimize --budget 8 --max-machines 20 \
    --seeds 0-94 --grid work=137438953472 --grid batch=65536 --work-key work \
    --cycles-metric modmults --uv-project experiments/modmult \
    --command "python experiments/modmult/modmult.py" \
    --verifier experiments/modmult/verify.py:check --timeout 120m --yes
  ```

  Workload: `seeds=0-94;work=137438953472;batch=65536;timeout=120m` (95 tasks, 13,056.7
  Gmodmult).
- **Workload key.** The run's `fleet_spec.json` differs from pair 3's optimised spec in `run_id`
  only. Its workload key is `b1a32fb0…e0d8e9`, the key of all seven seeded runs.
- **Wait:** `uv run lab wait 20261219-180052-d995f2 --timeout 3h` exited 0 at 18:29:46Z.

## The priors

`python -m lab.fleet.priors backfill` over the evaluation's seven runs (all on 0c14bbc, same
workload) recorded **all seven**, none skipped (`backfill.json`). The seeded file is
`rates-seed.jsonl`. The loop read it at its start and logged, at 18:01:02:

> fleet priors (this workload's earlier runs, used only to choose which models to try first):
> rtx_4080s 0.661 Gmodmult/s (1 run), rtx_4080 0.648 Gmodmult/s (2 runs), rtx_pro_4000 0.443
> Gmodmult/s (1 run), rtx_3090 0.422 Gmodmult/s (1 run), rtx_a5000 0.337 Gmodmult/s (1 run),
> rtx_3070_ti 0.31 Gmodmult/s (1 run), rtx_5070_ti 0.302 Gmodmult/s (1 run), q_rtx_5000 0.27
> Gmodmult/s (2 runs), titan_xp 0.076 Gmodmult/s (4 runs)

| model | prior Gmodmult/s | runs | from |
|---|---|---|---|
| RTX 4080S | 0.661 | 1 | pair 2 optimised (16 machines) |
| RTX 4080 | 0.648 | 2 | pair 1 optimised (10), informed fixed (10) |
| RTX PRO 4000 | 0.443 | 1 | pair 3 optimised (17) |
| RTX 3090 | 0.422 | 1 | pair 3 optimised (1) |
| RTX A5000 | 0.337 | 1 | pair 2 optimised (1) |
| RTX 3070 Ti | 0.310 | 1 | pair 1 optimised (3) |
| RTX 5070 Ti | 0.302 | 1 | pair 1 optimised (6) |
| Q RTX 5000 | 0.270 | 2 | pairs 2 and 3 optimised (2, 1) |
| Titan Xp | 0.076 | 4 | the three baselines, pair 3 optimised |

A prior is the median *machine* rate (`machine_rate_cps`: verified cycles over the machine's
working time), so it reads 5-8 % below the end-to-end task medians in the pair notes (RTX 4080:
0.646 in the memo against 0.701 per task in pair 1).

## The opening

**Preview (read-only, no money; `preview.json`).** One offer search at 18:00:27 with the loop's
own optimise filters (`VastFleet.search`, all models, `disk_gb` 30, `min_cuda` 12.8, 8 price
bands, no dead-host memo): 752 offers of 88 models. `decide` on an empty state, with
`load_priors(...)`, picked exactly what the live opening picked 35 s later (same five offer ids).
The same call with `priors=None`, on the same offers at the same instant, is the counterfactual
below.

**Live opening, 18:01:02 (budget-bound, 5 rents, `fleet_decisions.jsonl`):**

| machine | reason | model | $/h | prior | outcome |
|---|---|---|---|---|---|
| m01 | `baseline:` the cheapest model per hour | GTX 1070 Ti (host 45109) | 0.0483 | none | ready in 183 s; its one task superseded by a backup |
| m02 | `opening spread (prior):` pick 1 of at most 2 | RTX 4080S (host 129132) | 0.170 | 0.661 (1 run), $7.15e-05 per 10^9 cycles at this price | ready in 393 s; 6 tasks |
| m03 | `opening spread (prior):` pick 2 of at most 2 | RTX 4080 (host 159071) | 0.210 | 0.648 (2 runs), $9.01e-05 per 10^9 cycles | ready in 90 s; first task verified 18:05:53; 7 tasks |
| m04 | `opening spread:` "model 2 of 2 spread over $0.048-$0.220/h" (no prior names it) | L4 (host 144040) | 0.220 | none | ready in 60 s; 1 task at 0.155 Gmodmult/s; upgraded away at 18:17 |
| m05 | `warm start:` the cheapest model, "machine 2 of 10" | GTX 1070 Ti (host 57961) | 0.0483 | none | ready in 423 s; its one task superseded by a backup |

- **Yes, a 4080-class card was tried at the opening, two of them:** the two prior slots
  (`explore_models - 2` = 2) went to the RTX 4080S and the RTX 4080, best prior $ per cycle
  first. The price spread kept its one slot for a model no prior names and took the L4, the
  dearest such model whose first slice fits the $0.1333 share.
- The next prior models by value, which got no slot: Q RTX 5000 ($1.07e-04 per 10^9 cycles at
  $0.104), RTX 3090 ($1.18e-04 at $0.179), RTX PRO 4000 ($1.38e-04 at $0.220), RTX 5070 Ti
  ($1.43e-04 at $0.155).
- The warm start rented only one more GTX 1070 Ti: the search listed 2.
- Unlike pairs 1-3, the floor was not the $0.0456 Titan Xp ghost: the cheapest row at the
  opening was $0.0483. A $0.0456 row was back in the loop's searches from 18:09 on; nothing
  was rented from it.

**Counterfactual: the same offers with no priors** (`preview.json`
`opening_without_priors`): GTX 1070 Ti floor; spread Q RTX 5000 $0.104, **RTX 4080S $0.170**,
RTX A5000 $0.222; one GTX 1070 Ti warm start. So in this market the price spread would itself
have sampled a 4080-class card, by position, as in pair 2. What the priors changed: the Q RTX
5000 and the RTX A5000 (measured at 0.27 and 0.34 in earlier runs) gave way to the **RTX 4080**
and the **L4**, a model no earlier run had measured.

**Against pairs 1-3's openings** (report section 3):

| | pair 1 | pair 2 | pair 3 | **this run** |
|---|---|---|---|---|
| floor | Titan Xp ghost, refused 410 | the same | the same | GTX 1070 Ti $0.048, rented |
| spread | RTX 3070 Ti $0.106, RTX 5070 Ti $0.168, RTX 4080 $0.225 | Q RTX 5000 $0.104, RTX 4080S $0.158, RTX A5000 $0.222 | Q RTX 5000 $0.104, RTX 3090 $0.169, RTX PRO 4000 $0.222 | **RTX 4080S $0.170 (prior), RTX 4080 $0.210 (prior)**, L4 $0.220 |
| 4080 class in the opening | 1 (by price position) | 1 (by price position) | none | **2 (by prior)** |
| warm start | 1 Titan Xp | 2 Titan Xp | 3 + 4 Titan Xp | 1 GTX 1070 Ti |
| 20-machine cap reached | +3 min | +11 min | +12.1 min | **+8.1 min** |
| model(s) that carried the run | RTX 4080, 65/95 | RTX 4080S, 88/95 | RTX PRO 4000, 81/95 | **RTX 4080 50 + RTX 4080S 44 of 95** |
| exploration spend | $0.328 (4.1 % of B) | $0.330 (4.1 %) | $0.413 (5.2 %) | $0.336 (4.2 %) |

## The run

| | |
|---|---|
| status | **succeeded**: `all 95 tasks verified` |
| tasks verified | **95 / 95**: 0 failed, 95 self-checks passed, 0 wrong results |
| T to the last verified task | **1,650.8 s (27.51 min)** |
| wall (manifest `started_at` → `ended_at`) | 1,721.9 s (28.70 min): 18:01:02.2Z → 18:29:44.0Z |
| spend recorded (`spent_usd` = `committed_usd`) | **$2.3935** (of $8; `over_budget` false) |
| spend, Vast-billed (settled) | **$1.729** (see "Money") |
| µ$ per Gmodmult, recorded / billed | **183.3 / 132** |
| fleet rate (Gmodmult / T) | **7.91 Gmodmult/s**; median task 0.707 |
| machines | 21 created (24 rents, 3 refused with 400), cap 20, peak live 20 (21 in one 5-min bin, across the upgrade) |
| median boot / median machine life | 96 s / 22.8 min |
| dead launches | 0 |
| loop | `loop_failure` null, `problems` and `missing` empty; no 429, R2 timeout or error in the loop log |

Tasks verified over time: 0 (18:01), 1 (18:06, 12 live), 10 (18:11, 20 live), 31 (18:16), 54
(18:21), 83 (18:26), 95 at 18:28:33.

**Models used** (from `summarize.json`; Vast-billed from the settled read, by instance):

| model | machines | tasks verified | median task / kernel Gmodmult/s | lab $ | Vast $ | lab µ$ per Gmodmult |
|---|---|---|---|---|---|---|
| RTX 4080 (sm_89) | 8 | 50 | 0.707 / 0.714 | 1.1562 | 0.874 | 168 |
| RTX 4080S (sm_89) | 10 | 44 | 0.703 / 0.714 | 1.0772 | 0.735 | 178 |
| L4 | 1 | 1 | 0.155 / 0.156 | 0.0978 | 0.074 | 712 |
| GTX 1070 Ti | 2 | 0 (both superseded) | -- | 0.0623 | 0.046 | -- |

Every verified task ran the `gpu-cgbn` kernel. Per host, the 4080-class median task rates spanned
0.653-0.719 (RTX 4080) and 0.657-0.763 (RTX 4080S), by start-to-end attempt time.

**Regimes.** 1 budget-bound tick (the opening: 5 rents) and 22 cap-bound ticks (19 rents, 18
releases), counted as in the pairs (ticks with a regime-tagged decision). The highest committed
money was $3.30 of $8 (18:17:42).

**Rents, releases, upgrades.**
- **Rents: 24; 21 created, 3 refused** with a bare `400 Bad Request` (offers 65721653, RTX 4080
  $0.355, at 18:08:04; 61708608 and 50544235, RTX 4080S $0.242 and $0.248, at 18:08:34), each
  memoised and never retried. None of the three offers appears in any earlier run's files.
- **18:03:32 (cap-bound, provisional n = 1 from m03's in-task rate): 7 RTX 4080s** at
  $0.235-$0.290, "at most 7 of the free slots per model until two models are verified (R36)".
  R36 keeps any one model to half the free slots (7 of 15) while fewer than two models have a
  verified rate and a machine of the opening is still booting. Until it lapsed at 18:08:04, when
  the last opening machine (m05, the warm-start GTX 1070 Ti, 423 s boot) became ready, the
  fleet sat at 12 live with 8 free slots: the 4080S (m02) had no rate yet, and the L4 offers left
  were over the value ceiling (10 skip lines, $0.339-0.342 at 5.2-6.1x the planned fleet's $ per
  cycle).
- **18:08:04-18:09:10: 1 RTX 4080 rent (measured n = 4; refused) and 10 RTX 4080S rents**
  (provisional n = 1; 2 refused, 8 created) at $0.207-$0.248, to the 20-machine cap at
  **+8.1 min**.
- **Upgrades: 1.** 18:17:02, m04 (L4, 1.55e8 cycles/s measured) for an RTX 4080S at $0.188
  predicted 4.37x faster. Its replacement m24 booted in 30 s and verified 3 tasks.
- **Releases: 18:** the upgrade, and 17 end-of-work releases ("idle and no task is pending"),
  18:25:20-18:28:35. **Destroys: 21**, each `destroy confirmed`. **Extends: 20.**
- **Holds: 0** (at most 0 tasks held). **Backups: 2, superseded 2, and here both backups won.**
  At 18:25:12 and 18:25:20, with the queue empty, the two GTX 1070 Ti tasks (s66 on m05, started
  18:08:04; s2 on m01, started 18:04:04) got backups on idle 4080-class machines (m02, m09),
  predicted +206 s and +205 s against +1,252 s and +879 s. The backups verified at 18:28:23 and
  18:28:32, so the GTX 1070 Tis verified nothing.
- **The tail:** `tail_s` 280 s from the last first assignment (s94 at +1,442 s) to the run's
  end; 209 s to the last verified task (s2's backup on m09).
- **Exploration:** $0.336 (4.2 % of B), the three spread machines' whole lives. Blind-rent
  spend (rents before their model was measured) $2.327 over 20 machines. **No in-run
  exploration rent**: it waits while a spread model is unmeasured (the 4080S until 18:10:50, the
  L4 until 18:16:50), and from 18:09:10 the fleet was at the cap, with the one freed slot going
  to the upgrade. Task 15's in-run exploration order was therefore not exercised here.
- **Price guard:** 55 `model price guard` skip lines. No rent was priced above 1.69x its model's
  cheapest rented price (the refused RTX 4080 at $0.355 against m03's $0.210); of the created
  machines, the worst was 1.46x (RTX 4080S $0.248 against m02's $0.170).
- **Predictions (20 of each).** Finish: first at +2.5 min said 185.3 min; middle at +16.0 min
  said 27.1 (-23 s); last at +16.7 min said 27.6 against 27.5 actual (+7 s). Projected spend:
  first $2.348 (-$0.045), last $2.449 (+$0.056).

**Throughput in 5-min bins:** 1.58, 5.90, 10.65, 11.59, 11.22 and 2.59 (the tail) Gmodmult/s,
with 12, 20, 20, 21, 20 and 20 machines live. The plateau is about 11 Gmodmult/s: pairs 1-2's
was 7-11, pair 3's about 6.

## Money

- **Recorded: $2.3935** (`spent_usd`, manifest = state): machine lives x billed $/h plus the
  600 s tail per machine: $1.6381 of machine lives and $0.7554 of tails (21 x 600 s at each
  machine's rate).
- **Vast, settled: $1.729.** The charges API (`show_invoices_v1`, `charges=True`,
  `format=tree`, `charge_type=['instance']`), filtered to this run's 21 instance ids; every row's
  `metadata.label` was checked against the run id from the third read on (all 21 read
  `lab-vast-fleet-20261219-180052-d995f2-mNN`).
  Reads, one page each:

  | read (UTC) | 18:30:02 | 18:31:36 | 18:32:05 | 18:47:21 | 19:02:05 | 19:17:27 |
  |---|---|---|---|---|---|---|
  | total | $1.622 | $1.700 | $1.700 | **$1.729** | **$1.729** | **$1.729** |

  The last destroy was at 18:28:50. The figure moved once more between the 18:32 and 18:47
  reads (see "Odd things"), then held for 30 min across three reads, every instance's row
  identical.

- GPU / disk / bandwidth down / up: $1.626 / $0.077 / $0.026 / $0.000.
- lab / Vast = **1.38** (pairs' optimised runs: 1.39, 1.34, 1.38).
- **Every machine stayed inside the 600 s tail:** Vast's disk hours minus the lab's machine life
  ran from **-49 s to +248 s** per machine (m18 and m08). The reserve alone is $0.755 of the
  recorded $2.394.
- **µ$ per Gmodmult: 183.3 recorded, 132 billed.**
- The budget was never at risk: the highest committed figure was $3.30 of $8.

## Teardown and the account

- `teardown_status: "succeeded"`, `teardown_detail: {via: "fleet loop teardown", rounds: 0,
  outcomes: {}, remaining: []}`. All 21 machines ended by a by-id destroy recorded `confirmed`.
- `lab wait` exited 0, with `teardown_leaks`, `teardown_unknown` and `teardown_unconfirmed` all
  empty.
- **Account listing** (read-only, ids and labels only):
  - before the run, at 18:00:47: **no instances at all**;
  - after, at 18:29:54: **no instances at all**. The anchored
    `lab-vast-fleet-20261219-180052-d995f2-mNN` match, `VastFleet.instances_for_run` and a plain
    substring match on the run id were all empty.
  - a third read at 18:47:35, made when the billing figure moved late, also listed **no
    instances**.
- No fleet loop process was left running.

## The comparison

T is the time to the last verified task. "Recorded" is the lab's `spent_usd`, which includes the
600 s reserve per machine. All runs did the same 95 tasks (13,056.7 Gmodmult) on the same $8
budget. Pairs' figures are from `report.md` section 1; the informed fixed run from
`eval-extra/informed-fixed-1/notes.md`.

| run | T | $ recorded / billed | µ$ per Gmodmult recorded / billed | fleet Gmodmult/s | carried by |
|---|---|---|---|---|---|
| **this run (priors)** `…180052-d995f2` | **1,651 s (27.5 min)** | **$2.3935 / $1.729** | **183 / 132** | **7.91** | RTX 4080 50 + 4080S 44 of 95 |
| pair 1 optimised `…093056-67a054` | 1,969 s (32.8 min) | $2.6260 / $1.886 | 201 / 144 | 6.63 | RTX 4080, 65/95 |
| pair 2 optimised `…231551-0cebbf` | 1,892 s (31.5 min) | $2.3108 / $1.720 | 177 / 132 | 6.90 | RTX 4080S, 88/95 |
| pair 3 optimised `…094536-6648cb` | 2,763 s (46.0 min) | $3.4078 / $2.464 | 261 / 189 | 4.73 | RTX PRO 4000, 81/95 |
| pair 1 baseline `…100457-23c636` | 44,330 s (12.31 h) | $2.3654 / $2.334 | 181 / 179 | 0.295 | Titan Xp |
| pair 2 baseline `…234850-a65748` | 32,229 s (8.95 h) | $2.4065 / $2.336 | 184 / 179 | 0.405 | Titan Xp |
| pair 3 baseline `…103300-804bc6` | 18,585 s (5.16 h) | $2.3906 / $2.308 | 183 / 177 | 0.703 | Titan Xp |
| informed fixed `…101530-149b98` | 2,518 s (42.0 min) | $1.9065 / $1.486 | 146 / 114 | 5.19 | RTX 4080, 95/95 |

- **Against pairs 1-3's optimised runs:** the shortest T of the four, 0.84x pair 1's, 0.87x
  pair 2's and 0.60x pair 3's. Recorded µ$ per Gmodmult 183, between pair 2's 177 and pair 1's
  201, and 0.70x pair 3's 261. Billed 132 against 132-189.
- **Against the three baselines** (not a protocol pair: a different hour's market, and no
  baseline was run): 11-27x shorter T; recorded µ$ per Gmodmult level with them (181-184);
  billed 132 against 177-179 µ$ per Gmodmult, 0.74-0.75x.
- **Against the informed fixed RTX 4080 fleet:** 1.53x faster; it was cheaper per unit
  (146 / 114 µ$), as it was against pair 1.
- **Why faster than pairs 1-2, which also ran on the 4080 class:** 94 of 95 tasks ran on
  4080-class cards, and 17 of the 20 slots held one from +8.1 min (18 after the upgrade at
  +16.7 min). Pair 1 filled its cap at +3 min with a mix (4080, 5070 Ti, 3070 Ti, Titan Xp);
  pair 2 reached it at +11 min.

## The memo

- **Recorded at the run's end:** the loop logged, at 18:29:45, "fleet priors: recorded 3 model(s)
  (l4 x1, rtx_4080 x8, rtx_4080s x10)" in this directory's `rates.jsonl`. The file now has 8
  lines; its first 7 are byte-identical to `rates-seed.jsonl`.
- **What it added** (machine-rate medians): RTX 4080 0.663 (8 machines), RTX 4080S 0.652 (10),
  and a **new model, the L4, 0.155** (1). The GTX 1070 Ti is not in it: neither machine verified
  a task.
- **The priors the next run would read:** RTX 4080S 0.656 (2 runs), RTX 4080 0.650 (3 runs),
  RTX PRO 4000 0.443 (1), RTX 3090 0.422 (1), RTX A5000 0.337 (1), RTX 3070 Ti 0.310 (1),
  RTX 5070 Ti 0.302 (1), Q RTX 5000 0.270 (2), L4 0.155 (1), Titan Xp 0.076 (4). The L4 now
  carries its measured rate, so the next run's price spread would not spend its slot on it.

## Odd things

1. **The counterfactual opening also had a 4080S.** In this evening's market, the price spread
   with no priors would have sampled the RTX 4080S at $0.170 by position (as in pair 2). So this
   run shows the priors picking the fast models, but not that the run would have been slow
   without them. What the priors did change: the RTX 4080 and the L4 in place of the Q RTX 5000
   and the RTX A5000. The 4080 (m03) booted in 90 s, while the 4080S took 393 s, so the 4080's
   provisional rate drove the first cap-bound fill at +2.5 min. Which model would have been read
   first without priors cannot be known from this run.
2. **The fleet idled at 12 of 20 machines for 5 minutes** (18:03:32-18:08:34), with 4080-class
   offers listed. R36 kept the 4080 to half the free slots while an opening machine was still
   booting, and the last one to come up was the warm-start GTX 1070 Ti (m05, 423 s), a card that
   then verified nothing. The 4080S had no rate yet and the L4's offers were over the value
   ceiling. This is the design, not a bug, but it cost roughly 5 min x 8 slots of 4080-class
   time.
3. **Three create refusals, a bare 400 each,** on offers no earlier run had used. Pairs 1-3's
   optimised runs had 1, 2 and 1 (the Titan Xp ghost in each), the informed fixed run 4 (400s).
   Each was memoised and not retried.
4. **Both backups won.** In pairs 2 and 3 the original beat its backup. Here the originals were
   GTX 1070 Tis; at the model's ~0.082 Gmodmult/s (T13-live) a task takes about 28 min, so they
   would have ended near 18:32 and 18:36, and the backups (verified 18:28:23 and 18:28:32) saved
   roughly 4-8 min of tail. The loop predicted more (+879 s and +1,252 s at 18:25).
5. **The L4 spread pick was a poor card for this work** (0.155 Gmodmult/s, 712 µ$ per Gmodmult
   recorded). It is what the price spread's one remaining slot is for: a model no run had
   measured. The upgrade replaced it after its first task.
6. **Vast's figure moved 3-18 min after the last destroy.** It read $1.700 at 18:31-18:32,
   then $1.729 at 18:47: 11 instances each gained about 0.011 h (40 s) of GPU and disk time. The
   account listing at 18:47:35 was empty, and the figure then held for 30 min. It reads as a
   late posting of a last billing slice, not a machine still running. Every machine still ended
   inside the lab's 600 s reserve.
7. **The prior rates read 5-8 % below the task medians** (machine rate vs task rate). Both are
   used consistently, so the ranking is unaffected.
8. Nothing here is a lab bug.

## Files

- `manifest.json`, `fleet_spec.json`, `fleet_state.json`, `fleet_decisions.jsonl` and
  `tasks/*/{metrics.jsonl,verification.json,gpu.json,effective_config.json}`: copied by the
  harness's own `fleet_eval.snapshot_run` (384 files, URL query strings replaced by
  `<query-redacted>`, no `result.json`, no logs).
- `summarize.json`: `uv run python scripts/fleet_eval.py summarize
  research/18-vast-fleet/eval-extra/priors-1`.
- `backfill.json`: the backfill's JSON output (7 of 7 recorded).
- `rates-seed.jsonl`: the memo as seeded, before the run. `rates.jsonl`: the memo after it
  (the file `LAB_FLEET_PRIORS_FILE` named).
- `preview.json`: the read-only search summary (per model: offers, cheapest and median price,
  prior), the priors as loaded, and `decide`'s opening with and without them.
- `evidence.json`: the submit and wait outputs, the loop's two priors log lines, the three
  account listings (ids and labels) and the six billing reads, per instance.

Vast calls made by this task's own scripts: 1 offer search (3 price-band queries), 3 account
listings (5 listing calls: the after and final reads also ran `instances_for_run`), and 6
charges reads of one page each, all read-only and at least 2 s apart. There was no
`lab reconcile`, no SkyPilot action, no queue write, no source change, and nothing touched
any rental this run did not create.

## For the report

Draft for `report.md`, where it would sit as a `##` section beside "Against a fixed fleet
chosen with hindsight". Figures as above.

### After the evaluation: cross-run priors (Task 15)

**Answer: with priors seeded from the evaluation's own runs, the opening tried both fast models,
and the run was the quickest optimised run measured: 27.5 minutes, at pairs 1-2's cost per
unit.** It is one run, outside the protocol, in a different hour's market. That market would
have put an RTX 4080S in the opening even without priors, so the run shows that the priors pick
the right models; it does not measure how much time they save. Detail:
[`eval-extra/priors-1/notes.md`](eval-extra/priors-1/notes.md).

- **What Task 15 does.** Each run's measured per-model rates are remembered per workload. An
  optimise run uses them for one thing: which unmeasured models its opening and its in-run
  exploration try first. Money, rankings and every other rule ignore them.
- **The seed.** All seven evaluation runs were backfilled: nine models, from the RTX 4080S
  (0.661 Gmodmult/s) and RTX 4080 (0.648) down to the Titan Xp (0.076).
- **The opening** (2026-12-19, 18:01 UTC). The floor and warm start took the cheapest model, a
  GTX 1070 Ti at $0.048/h. The two prior slots went to the RTX 4080S ($0.170) and the RTX 4080
  ($0.210), best prior $ per modmult first. The one price slot went to an L4 ($0.220), a model
  no earlier run had measured. A read-only preview 35 s earlier picked the same five offers.

| | priors run | pair 1 opt | pair 2 opt | pair 3 opt |
|---|---|---|---|---|
| 4080 class in the opening | 2, by prior | 1, by price | 1, by price | none |
| 20-machine cap reached | +8.1 min | +3 min | +11 min | +12.1 min |
| model(s) that carried the run | RTX 4080 50 + 4080S 44 of 95 | RTX 4080, 65 | RTX 4080S, 88 | RTX PRO 4000, 81 |
| T | **27.5 min** | 32.8 min | 31.5 min | 46.0 min |
| µ$ per Gmodmult, recorded / billed | 183 / 132 | 201 / 144 | 177 / 132 | 261 / 189 |

- **The run.** 95 of 95 tasks verified, $2.39 recorded ($1.729 at Vast), teardown
  confirmed, no dead launch. The plateau was about 11 Gmodmult/s, against 7-11 in pairs 1-2 and
  6 in pair 3. Its recorded cost per unit is level with the three fixed baselines (181-184).
- **What the priors changed.** On the same offers with no priors, the spread would have taken a
  Q RTX 5000, the RTX 4080S and an RTX A5000. The priors swapped the two slow ones (0.27 and
  0.34 in earlier runs) for the RTX 4080 and the L4. The 4080 booted in 90 s; its first rate
  drove the fleet's first fill at +2.5 min, seven 4080s. The 4080S took 6.5 min to boot.
- **What it did not test.** In-run exploration never ran: it waits while a spread model is
  unmeasured, and from +8.1 min the fleet was at the cap. The L4 was slow (0.155 Gmodmult/s);
  the upgrade rule replaced it after one task, and the memo now holds its rate.
- **One cost the run made visible.** From +2.5 to +7.5 min the fleet sat at 12 of 20 machines
  with 4080-class offers listed. R36 keeps any one model to half the free slots while a machine
  of the opening is still booting; the last one up was the warm-start GTX 1070 Ti, after 7 min.
  That is the design, but it cost about 5 minutes of 8 machines.
- **Limits.** n = 1; no baseline was run beside it; the market differed (the floor was a real
  GTX 1070 Ti, not the ghost, and a 4080S sat in the price spread's range). The test the
  priors were built for is a market like pair 3's, where the price spread misses the fast
  class. That has not been run.
