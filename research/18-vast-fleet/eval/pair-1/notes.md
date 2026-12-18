# Pair 1: `--optimize` against the fixed cheapest-card fleet, B = $8

Task 11, Part A, pair 1, run 2026-12-18 at commit 0c14bbc (Task 14 merged). The protocol is
[`eval-protocol.md`](../../eval-protocol.md); the workload is its final one, verbatim:
`seeds=0-94;work=137438953472;batch=65536;timeout=120m` (95 tasks of 2^37 modmults,
1.306 x 10^13 in all).

```
uv run python scripts/fleet_eval.py pair --budget 8 --spent-so-far 5.43 \
    --tasks 'seeds=0-94;work=137438953472;batch=65536;timeout=120m' \
    --out research/18-vast-fleet/eval/pair-1
```

- Ledger in: **$5.43** (the conservative total before this pair).
- The harness exited 5 at 18:05 UTC: the baseline's `lab wait --timeout 8h` gave up while
  the run was live. The same command was run again at 18:05, as the protocol allows. Nothing
  was resubmitted, and the resume exited **0, `complete`** at 22:25:07. Both events are in
  `pair.json` `events`.

## Result

| | optimised | baseline |
|---|---|---|
| run id | `20261218-093056-67a054` | `20261218-100457-23c636` |
| status | succeeded, all 95 tasks verified | succeeded, all 95 tasks verified |
| tasks verified | 95 / 95, every self-check passed, 0 wrong results | 95 / 95, every self-check passed, 0 wrong results |
| **T to the last verified task** | **1,969 s (32.8 min)** | **44,330 s (12.31 h)** |
| wall time (start to end, teardown included) | 2,020 s (33.7 min) | 44,388 s (12.33 h) |
| **spent, recorded** (manifest = state) | **$2.6260** | **$2.3654** |
| **Vast-billed, settled** | **$1.886** | **$2.334** |
| $ per Gmodmult (recorded) | 0.000201 | 0.000181 |
| average Gmodmult/s (verified / T) | 6.63 | 0.295 |
| machines | 21 created, cap 20 | 4 created, all at once from 10:28 |
| dead launches | 0 | 0 |
| teardown | succeeded (`fleet loop teardown`) | succeeded (`fleet loop teardown`) |

Outcome, from `fleet_eval.py report --format json`, run without `--write` (writing is Part B's
job):

- **Winner: optimised.** Both arms verified every task.
- `time_ratio` **22.51**, `throughput_ratio` 22.51.
- `usd_per_gmodmult_ratio` **0.901** and `spend_ratio` 0.901: the baseline was about 10 %
  cheaper per unit of work and in total.
- `verified_fraction_ratio` 1.0.

**Pair total recorded: $4.9913.** The ledger after this pair is $5.43 + $4.9913 = $10.4213, so
the next pair's `--spent-so-far` is **10.43**.

## The baseline rule

Take 1 at 10:04:56: **20 x Titan Xp @ $0.0456/h**, raw N 321, capped. `T_opt` was 32.8 min
(time to the last verified task; the optimised run was complete). One take only.

- `offers_of_model`: **3**. The next cheapest models were:
  - GTX 1070 Ti and GTX 1080, both $0.0483 (4 and 6 offers);
  - GTX 1070, $0.055 (5 offers);
  - RTX 3060, $0.0617 (26 offers).

**What the fixed fleet actually got (the protocol's "Supply" bias, reported, not corrected):**

- **The $0.0456 offer is a ghost.** Offer 65800998 (host 140196) was refused by Vast with
  **410 Gone**:
  - at 10:05 by the baseline, and at 09:31 by the optimised run;
  - in T9 run 2 (01:14) and T13-live run 2 (06:04, 06:17).

  It stayed listed from 01:14 to 10:05 at least, nearly 9 h. Both pair-1 runs recorded the
  refusal and never chose it again (Task 14's refused-offer rule). T13-live, before that rule,
  tried it twice.
  So the rule's `dph_cheapest` is a price nobody could rent at. The machines billed $0.0483/h.
- **It ran 2-4 machines against N = 20.**
  - 2 Titan Xps at 10:05;
  - a third at 10:08, on host 140314, which the optimised run's m05 had released at 10:03;
  - a fourth at 10:28, on host 140184.

  From 21:02 the loop logged `no rentable offer matches Titan Xp … waiting for one`. All
  four hosts (140182, 140184, 140185, 140314) are in one provider's id range.
- **Three of the four "Titan Xp" rentals were TITAN X (Pascal) cards** (28 SMs), by the
  driver's device name. Only m04 was a TITAN Xp (30 SMs), and it was the slowest. Median
  task rates:
  - m05 0.0810, m02 0.0760 and m03 0.0749 Gmodmult/s (the TITAN X cards);
  - m04 0.0727 Gmodmult/s.
- Without the ghost, the Titan Xp's cheapest would have been $0.0483, equal at the rule's four
  decimals to the GTX 1070 Ti and the GTX 1080. Any of those three would have been
  supply-bound too, at 6 offers or fewer against N = 20. The rule's offer search cannot know
  what Vast refuses: the refused-offer memo is per run, and the rule is not a run.

So the 22.5x time ratio is mostly **4 Pascal cards against up to 20 newer ones**, not the
cheapest card's speed at N = 20. A 20 x Titan Xp fleet at 0.0758 Gmodmult/s would have needed
about 2.5 h: 5 rounds of a 30-min task, plus boot.

## The optimised run

From `fleet_eval.py summarize research/18-vast-fleet/eval/pair-1/optimised` and its decision
log.

**Models used.**

| model | machines | tasks verified | median task / kernel Gmodmult/s | lab $ | Vast $ | lab $ per Gmodmult |
|---|---|---|---|---|---|---|
| RTX 4080 (sm_89) | 10 | 65 | 0.701 / 0.704 | 1.5985 | 1.146 | 0.000179 |
| RTX 5070 Ti (sm_120) | 6 | 20 | 0.312 / 0.313 (bimodal, see Odd) | 0.6162 | 0.455 | 0.000224 |
| RTX 3070 Ti (sm_86) | 3 | 10 | 0.321 / 0.324 | 0.3532 | 0.249 | 0.000257 |
| Titan Xp (sm_61) | 2 | 0 (one superseded attempt) | -- | 0.0580 | 0.036 | -- |

Every verified task ran the `gpu-cgbn` kernel.

**Churn.**

- **Rents: 22.** One was refused (the 410 ghost), so 21 machines were created.
  - **Opening, 09:31:02 (budget-bound).** The baseline-floor rent was the ghost Titan Xp
    (refused). The spread rented an RTX 3070 Ti at $0.106, an RTX 5070 Ti at $0.168 and an
    RTX 4080 at $0.225. The warm start added 1 Titan Xp at $0.048.
  - **09:33-09:34 (cap-bound, fastest predicted).** 16 rents to the 20-machine cap: 8 RTX
    4080s, 2 RTX 3070 Tis, 1 Titan Xp (m16) and 5 RTX 5070 Tis.
  - **09:53:30.** One more RTX 4080 ($0.182) after m16's hold release.
- **Releases: 20.**
  - 2 hold releases: m16 (Titan Xp) at 09:52:26, with 23 tasks held for faster machines; m03
    (5070 Ti) at 09:56:30, with 5 held.
  - 18 end-of-work releases ("idle and no task is pending").
- **Upgrades: 0.** Destroys: 21, each confirmed. Extends: 19.
- **Holds:** 2 held releases, at most 23 tasks held at once.
- **Backups: 1. Superseded: 1.** At 09:58:50, task s2's attempt 1 on Titan Xp m05 was predicted
  to end at +769 s. Its backup on RTX 4080 m06 (predicted +212 s) verified first, and m05's
  attempt was superseded at 10:02:22.
- **Dead launches: 0.**
- **The tail: 387 s** from queue empty to the run's end (336 s to the last verified task). T9's
  runs had 639 and 761 s, and T13-live's 184 and 644 s.
- Median boot 150 s; median machine life 28.1 min.
- Exploration $0.3275 (4.1 % of B); blind-rent spend $2.574 (20 machines).

**Throughput in 5-min bins:** 1.85, 7.39, 8.31, 9.05, 8.71, 7.73 and 0.49 (the tail)
Gmodmult/s. Each bin had 20 machines live (21 in one, where a hold-released machine counts
until it is destroyed) until the tail bin (13).

**Predictions (17 of each):**

- Finish:
  - first, at +2.0 min, said 183.6 min (+9,050 s): unmeasured models at the opening;
  - last, at +22.5 min, said 30.2 min against 32.8 actual (-158 s).
- Projected spend:
  - first $1.667 (-$0.959);
  - last $2.630 (+$0.004 against $2.626).

**The Task 14 rules, from the decision log:**

- **Price guard skip lines (`model_price_skipped`): 15.** Each kept out 34-44 offers. The
  worst outliers were 20-27x their model's reference: an RTX 3060 Ti at $1.875/h against
  $0.070-$0.075, a GTX 1660 S at $1.478/h against $0.062, RTX 5060 Tis at $2.272/h against
  $0.102, and an RTX 5070 at $2.683/h against $0.128.
- **Value ceiling skip lines (`cap_value_skipped`): 0.** Every cap-bound rent was within 3x
  the planned fleet's $ per cycle.
- **No rent was priced above 3x its model's cheapest listed offer.** The worst was RTX 3070 Ti
  m15 at $0.254 against $0.106, 2.40x. The other models' worst were:
  - RTX 4080: m13, $0.342 against $0.225, 1.52x;
  - RTX 5070 Ti: m21, $0.171 against $0.155, 1.10x;
  - Titan Xp: $0.048 against $0.046, 1.06x.

  The listing itself is not logged. The reference here is each model's cheapest price the log
  names: the opening spread's "best-priced" offers and the rents themselves.
- **Regimes:** **1 budget-bound tick** (the opening: 5 rents) and **17 cap-bound ticks**
  (17 rents, 20 releases). These count ticks with a regime-tagged decision; ticks with only
  assigns or extends carry no regime.
- **Refused offers:** 1 (65800998, 410), never retried. The same held in the baseline.

## Spend: recorded against Vast-billed

The lab's figure is the decision core's `spent_usd` (`spent_source`: the manifest, equal to
the state). Vast's figures come from its charges API, read-only (`show_invoices_v1`,
`charges=True`, `format=tree`), filtered to each run's instance ids. Each row has GPU, disk
and bandwidth lines.

| | optimised | baseline |
|---|---|---|
| lab `spent_usd` (= `committed_usd` at the end) | $2.6260 | $2.3654 |
| **Vast, settled** | **$1.886** | **$2.334** |
| Vast: GPU / disk / bandwidth down / up | $1.741 / $0.114 / $0.031 / $0.000 | $1.928 / $0.402 / $0.004 / $0.000 |
| lab / Vast | 1.39 | 1.01 |
| billing tail, Vast (disk hours - lab life), per machine | -46 to +225 s | -160 to +103 s |

- **Settling.**
  - Optimised: $1.886 at 10:08, 11:08 and 14:06 UTC, unchanged from 4 min to 2 h after its end.
  - Baseline: $2.331 at 22:25:42, $2.333 at 22:27:06, then **$2.334 at 22:43, 22:58 and
    23:13** UTC (48 min after its end).
- **Every machine stayed inside the lab's 600 s billing-tail reserve.**
- **Why the optimised run's ratio is 1.39.** Vast bills a loading instance as disk only.
  Warm-start Titan Xp m16 billed 0.066 GPU hours against 0.362 disk hours: it was still
  booting when it was hold-released. Every one of its 21 machines carries the full 600 s
  reserve against a real tail of -46 to +225 s.
- **Why the baseline's ratio is near 1.** Four machines ran 12 h each, so boot and the tail
  reserve are a small share.
- **Bandwidth** is outside `spent_usd`, as the protocol says. Upload (`bwu`) billed $0.000 in
  both arms; download was $0.031 and $0.004.
- **The budget was never at risk.** The optimised run's highest committed figure in its
  decisions was $3.74 of $8. The baseline's highest in my status reads was $2.39.

## Teardown and the account

- **Teardown.** Both runs: `teardown_status: "succeeded"`. Both `lab wait`s exited 0, the
  baseline's on the resume, with `teardown_leaks` and `teardown_unknown` empty. Every machine
  was ended by a by-id destroy, recorded `destroy confirmed`.
- **Survivor checks, all clean:**
  - the harness's gate before the optimised run (09:30:56; no evaluation run existed yet);
  - its gate before the baseline;
  - its final check at 22:25:07 (both runs, no survivors, no errors);
  - **`fleet_eval.py survivors` at 22:25:20: `ok: true`, `survivors: {}`**.
- **Account listing (ids and labels only, read-only).** Before, at 09:30:48, and after, at
  22:25:30: only the four `lab-break-hashes-*` rentals (66245048, 66245156, 66245271,
  66245402), each `running` and unchanged.
  - No `lab-vast-fleet-*` rental was listed after the pair.
  - The controller's supplementary run (a fixed RTX 4080 fleet under `eval-extra/`, ours but
    not part of pair 1) appeared in neither read. Nothing here acted on it.
- **What this task did not do:** no `lab reconcile --apply`, no SkyPilot server action, no queue
  write.
- **This task's own Vast calls**, read-only and at least 2.5 s apart:
  - 2 account listings;
  - 8 charges reads (3 for the optimised run, 5 for the baseline), one or two pages each.

## Odd

1. **The baseline was supply-bound,** as above: 4 machines against N = 20, one ghost offer, and
   TITAN X (Pascal) cards listed as Titan Xp. The protocol's "Supply" bias covers it, so it is
   reported, not corrected. But it is why the pair took 12.9 h, not 2-3 h. The harness's
   8 h `lab wait` expired once, and the pair was resumed as the protocol allows.
2. **RTX 5070 Ti speed is bimodal by host, not by tune.** Four hosts ran at 0.277-0.313
   Gmodmult/s (block 256/tpi 4) and two at 0.635-0.644 (block 64/tpi 4). All six have 70 SMs.
   Every config in a slow host's own tune table is slow (0.18-0.31) and every one in a fast
   host's is fast (0.42-0.67), so the cause is the host (clocks, power or sharing), not the
   autotune. The optimiser predicts rates per model, so it blends a 2.3x spread inside one
   model.
3. **Two Vast 429s** hit the baseline loop's own listing at 10:16:35 and 10:17:05. No call
   from this task was near them: the last before was at 10:08. They coincide with the
   controller's supplementary run starting on the same account. The loop carried on without
   effect.
4. **One R2 read timeout** (the status of m11) at 10:00:35 in the optimised run, without effect.
5. **`git_dirty: true` in both manifests** comes only from the harness's own untracked
   `eval/pair-1/` files, captured into each run's diff bundle (`pair.json`, plus the optimised
   snapshot for the baseline). The tracked patch is empty: both runs ran 0c14bbc exactly.
6. Nothing in this pair is a lab or harness bug that invalidates it. The pair is complete and
   not void.
