# Pair 2: `--optimize` against the fixed cheapest-card fleet, B = $8

Task 11, Part A, pair 2, run 2026-12-18/19. The protocol is
[`eval-protocol.md`](../../eval-protocol.md); the workload is its final one, verbatim:
`seeds=0-94;work=137438953472;batch=65536;timeout=120m` (95 tasks of 2^37 modmults,
1.306 x 10^13 in all).

**Code.** Both runs ran HEAD 5f80112, whose code is 0c14bbc (Task 14 merged), the same as
pair 1's.
- `git diff --stat 0c14bbc..HEAD -- src scripts tests pyproject.toml uv.lock` was empty before
  the pair started. The two commits since 0c14bbc (31afe97, 5f80112) are research files only.
- Both manifests say `git_dirty: true`, as in pair 1. Each run's diff bundle holds an empty
  `tracked.patch`. Its only untracked files are the harness's own `eval/pair-2/` files:
  `pair.json`, plus the optimised snapshot in the baseline's bundle.

```
uv run python scripts/fleet_eval.py pair --budget 8 --spent-so-far 12.33 \
    --tasks 'seeds=0-94;work=137438953472;batch=65536;timeout=120m' \
    --out research/18-vast-fleet/eval/pair-2
```

- Ledger in: **$12.33**. That is $5.43 before pair 1, + pair 1's $4.9913, + the $1.9065
  supplementary run outside the protocol (`eval-extra/informed-fixed-1/`).
- The harness started at 23:15:47 UTC. It exited **5** at 07:48:59: the baseline's
  `lab wait --timeout 8h` gave up (exit 1) while the run was live, as in pair 1.
- The same command was run again at 07:49:09, as the protocol allows. It resubmitted
  nothing: it re-waited both recorded runs, and exited **0, `complete`** at 08:47:30.
- Both events are in `pair.json` `events`.

## Result

| | optimised | baseline |
|---|---|---|
| run id | `20261218-231551-0cebbf` | `20261218-234850-a65748` |
| status | succeeded, all 95 tasks verified | succeeded, all 95 tasks verified |
| tasks verified | 95 / 95, every self-check passed, 0 wrong results | 95 / 95, every self-check passed, 0 wrong results |
| **T to the last verified task** | **1,892 s (31.5 min)** | **32,229 s (8.95 h)** |
| wall time (start to end, teardown included) | 1,949 s (32.5 min) | 32,292 s (8.97 h) |
| **spent, recorded** (manifest = state) | **$2.3108** | **$2.4065** |
| **Vast-billed, settled** | **$1.720** | **$2.336** |
| $ per Gmodmult (recorded) | 0.000177 | 0.000184 |
| average Gmodmult/s (verified / T) | 6.90 | 0.405 |
| machines | 21 created (23 rents, 2 refused), cap 20 | 7 created (10 rents, 3 refused), from 23:49 to 06:51 |
| dead launches | 0 | 0 |
| teardown | succeeded (`fleet loop teardown`) | succeeded (`fleet loop teardown`) |

Outcome, from `fleet_eval.py report --format json`, run without `--write` (writing is Part B's
job):

- **Winner: optimised.** Both arms verified every task.
- `time_ratio` **17.04**, `throughput_ratio` 17.04.
- `usd_per_gmodmult_ratio` **1.041** and `spend_ratio` 1.041. This time the optimised run was
  also about 4 % cheaper, per unit of work and in total. In pair 1 the baseline was 10 %
  cheaper.
- `verified_fraction_ratio` 1.0.
- Across the 2 pairs so far, `time_ratio` is 17.04-22.51 and `usd_per_gmodmult_ratio` is
  0.901-1.041. The optimised arm has won both.

**Pair total recorded: $4.7174** ($2.3108 + $2.4065). The ledger after this pair is $12.33 +
$4.7174 = $17.0474, so the next pair's `--spent-so-far` is **17.05**.

## The baseline rule

Take 1 at 23:48:50: **20 x Titan Xp @ $0.0456/h**, raw N 334, capped. `T_opt` was 31.5 min
(time to the last verified task; the optimised run was complete). One take only.

- `offers_of_model`: **3**, out of 300 offers considered. The next cheapest models were:
  - GTX 1070 Ti and GTX 1080, both $0.0483 (2 and 5 offers);
  - GTX 1070, $0.055 (5 offers);
  - GTX 1660 S, $0.0617 (4 offers);
  - RTX 3060, $0.0644 (27 offers).

**What the fixed fleet actually got (the protocol's "Supply" bias, reported, not corrected):**

- **The $0.0456 offer is the same ghost as in pair 1.** Offer 65800998 (host 140196) was
  refused with **410 Gone**:
  - at 23:16:00 by the optimised run;
  - at 23:48:59 by the baseline.

  It stayed in the baseline loop's own offer search in 198 of 208 searches, the last at
  08:17:38 on 12-19. It has been listed, and unrentable, from 01:14 on 12-18 at least: over
  31 h. Both runs recorded the refusal and never chose it again. Every baseline machine billed
  **$0.0483/h**.
- **It ran 2-7 machines against N = 20:**
  - 2 at 23:49 (hosts 140184, 140185);
  - a third at 23:52 (140182);
  - a fourth at 23:57 (140183);
  - a fifth at 00:07 (140314);
  - a sixth at 05:08 (137219);
  - a seventh at 06:51 (140316).

  Five were live for most of the run, from 00:13 to 05:08. Two more offers, both on host
  137223 (66746403 at 07:06 and 66746401 at 07:23), were refused with **400 Bad Request**.
  Each was recorded and not retried. Between rents, the loop's search mostly listed only the
  ghost.
  - Hosts 140182-140185 and 140314 are in the same provider's id range as pair 1's four.
    Hosts 140184 and 140185 are the ones the optimised run's two warm-start Titan Xps had
    used (released at 23:47-23:48).
- **Four of the seven "Titan Xp" rentals were TITAN X (Pascal) cards** (28 SMs, by the
  driver's device name): m02-m05, on hosts 140182-140185. The other three were TITAN Xp
  (30 SMs): m06 (140314), m07 (137219) and m08 (140316). Median task rates:
  - TITAN X (Pascal): m02 0.0811, m04 0.0760, m03 0.0746, m05 0.0745 Gmodmult/s;
  - TITAN Xp: m08 0.0831, m07 0.0819, m06 0.0730 Gmodmult/s.

  Host 140314 was again the slowest, as in pair 1. The two new TITAN Xp hosts were the
  fastest, so the TITAN X / TITAN Xp naming does not order these hosts by speed.
- Boots: 90-960 s, median 210 s. m05 took 16 min and m04 12.5 min.

So the 17.0x time ratio is again mostly **5-7 Pascal cards against up to 20 newer ones**, not
the cheapest card's speed at N = 20. At about 0.077 Gmodmult/s a task takes about 30 min, so
20 Titan Xps would have needed 5 rounds, about 2.5 h plus boot.

## The optimised run

From `fleet_eval.py summarize research/18-vast-fleet/eval/pair-2/optimised` and its decision
log.

**Models used.**

| model | machines | tasks verified | median task / kernel Gmodmult/s | lab $ | Vast $ | lab $ per Gmodmult |
|---|---|---|---|---|---|---|
| RTX 4080S (sm_89, RTX 4080 SUPER) | 16 | 88 | 0.708 / 0.713 | 1.9528 | 1.495 | 0.000161 |
| Q RTX 5000 (sm_75) | 2 | 4 | 0.288 / 0.289 | 0.1327 | 0.079 | 0.000241 |
| RTX A5000 (sm_86) | 1 | 3 | 0.347 / 0.347 | 0.1569 | 0.096 | 0.000381 |
| Titan Xp | 2 | 0 (two superseded attempts) | -- | 0.0684 | 0.050 | -- |

Every verified task ran the `gpu-cgbn` kernel, on a device whose driver name matches its listed
model. The Titan Xps produced no accepted result, so their device names were not recorded.

**Churn.**

- **Rents: 23.** Two were refused, so 21 machines were created.
  - **Opening, 23:16:00 (budget-bound, 6 rents).**
    - The baseline-floor rent was the ghost Titan Xp (refused, 410).
    - The spread rented a Q RTX 5000 at $0.104, an RTX 4080S at $0.158 and an RTX A5000 at
      $0.222.
    - The warm start added 2 Titan Xps at $0.048, on hosts 140184 and 140185.
  - **23:18:30-23:20:04 (cap-bound, fastest predicted, provisional n = 1).**
    - 8 RTX 4080S rents. One, offer 65490615 on host 137067, was refused with **400 Bad
      Request**, recorded, and never chosen again.
    - 1 Q RTX 5000 at $0.174.
    - These rents ran under R36's "at most 7 of the free slots per model until two models
      are verified".
  - **23:27:06 (cap-bound, measured n = 6).** 7 RTX 4080S at $0.222-$0.248, to the 20-machine
    cap.
  - **23:32:36.** 1 RTX 4080S (m23, $0.248): the upgrade's replacement.
- **Releases: 20.**
  - 1 upgrade (below).
  - 19 end-of-work releases ("idle and no task is pending"), from 23:44:03 to 23:47:27.
  - 0 hold releases.
- **Upgrades: 1.** At 23:31:52, m15 (Q RTX 5000, 2.83e8 cycles/s measured) was the slowest
  idle machine at the cap. It was released for an RTX 4080S offer predicted 2.38x faster, at
  $0.0001025 per 10^9 cycles, within the value ceiling. The replacement, m23, turned out to be
  the slowest RTX 4080S end to end (see "Throughput per host"). It was still 1.5x m15's rate.
  Pair 1 had no upgrade.
- **Destroys: 21**, each confirmed. **Extends: 19.**
- **Holds: 0** held releases, at most 0 tasks held at once.
- **Backups: 3. Superseded: 3.**
  - s9: attempt 1 on Titan Xp m06 (started 23:23:34) was predicted to end at +1,043 s. Its
    backup on RTX 4080S m18 (23:43:55, predicted +197 s) verified at 23:47:05, and m06's
    attempt was superseded at 23:47:11.
  - s10: attempt 1 on Titan Xp m05 (23:24:04) was predicted at +910 s. Its backup on m08
    (23:43:55, +211 s) verified at 23:47:13, and m05's attempt was superseded at 23:47:21.
  - s65: attempt 1 on RTX 4080S m23 (23:37:10) was 152 s past its predicted end at 23:43:41,
    so it got a backup on m14 (+231 s). m23 verified first at 23:44:02, and the backup was
    superseded at 23:44:11.
- **Dead launches: 0.**
- **The tail: 335 s** from queue empty to the run's end (277 s to the last verified task).
  Pair 1 had 387 s, T9's runs 639 and 761 s, and T13-live's 184 and 644 s.
- Median boot 184 s; median machine life 26.2 min.
- Exploration $0.3300 (4.1 % of B); blind-rent spend $1.396 (13 machines).
- The cap filled more slowly than in pair 1. Pair 1 reached 20 at +3 min; this run held 13
  machines from 23:20 to 23:27 and reached 20 at +11 min.
  - The R36 diversification half was still on. Fewer than two models had a verified rate,
    and an opening machine, the RTX A5000 m04, was still booting: it took 666 s to become
    ready, at 23:27:06.
  - The rule lapsed on that tick, and the 7 RTX 4080S rents came in the same tick.
  - This is R36 working as written ("lasts at most one boot window"), not a bug. It cost
    about 7 min at 13 machines instead of 20.

**Throughput in 5-min bins:** 0.88, 4.22, 7.75, 10.34, 10.90, 8.97 and 0.46 (the tail)
Gmodmult/s. Machines live per bin: 13, 13, 20, 21 (the upgrade's swap), 20, 20 and 11.

**Predictions (18 of each):**

- Finish:
  - first, at +2.5 min, said 210.3 min (+10,723 s): unmeasured models at the opening;
  - middle, at +15.9 min, said 30.5 min (-63 s);
  - last, at +16.6 min, said 30.2 min against 31.5 actual (-80 s).
- Projected spend:
  - first $1.537 (-$0.774);
  - last $2.318 (+$0.008 against $2.311).

**The Task 14 rules, and the counts asked for:**

- **Price guard skip lines (`model_price_skipped`): 48.** Pair 1 had 15.
  - Each line kept out 40-56 offers, and its worst outlier was 22.3-27.0x its model's
    reference. The outliers were:
    - an RTX 5060 Ti at $2.272/h against $0.084-$0.102;
    - a GB10 at $6.686/h against $0.315-$0.353;
    - an RTX 5070 at $2.683/h against $0.128;
    - an RTX 3060 Ti at $1.742/h, 19.7x.
  - The lines are spread over the whole run (10, 10, 3, 3, 14 and 8 per 5-min bin), 21 of
    them on hand-off ticks. Pair 1's clustered at the opening and the tail.
  - The guard logs a line whenever a rent path weighs offers and it keeps some out. Here
    more ticks weighed offers: the slow fill before 23:27, then the upgrade and the backups.
- **Value ceiling skip lines (`cap_value_skipped`): 0.** Every cap-bound rent was within 3x
  the planned fleet's $ per cycle.
- **No rent was priced above 3x its model's cheapest listed offer.** The worst was Q RTX
  5000 m15 at $0.174 against $0.104, **1.67x**. The other models' worst were:
  - RTX 4080S: m23, $0.248 against $0.158, 1.57x;
  - Titan Xp: $0.048 against $0.046, 1.06x;
  - RTX A5000: its only rent, 1.00x.

  The listing itself is not logged, so the reference is the cheapest price of each model the
  log names up to that rent, as in pair 1: the opening spread's "best-priced" offers, the
  guard lines' references and the rents themselves.
- **Regimes:** **1 budget-bound tick** (the opening: 6 rents) and **17 cap-bound ticks**
  (17 rents, 20 releases). As in pair 1, these count ticks with a regime-tagged decision;
  ticks with only assigns or extends carry no regime.
- **Refused offers:** 2, each never retried:
  - 65800998, 410, the ghost;
  - 65490615, an RTX 4080S on host 137067, 400.
- **A-I1 (released as "no task is pending" while a task it had tried was still pending):
  none.**
  - Each of the 19 end-of-work releases was checked against every task's attempts in
    `fleet_state.json`. No released machine had tried a task that was still unverified at
    its release.
  - The three superseded machines (m05, m06, m14) were released only after their task had
    verified on the backup.
- **Machines rented that completed 0 tasks: 2, both Titan Xp warm starts at $0.0483/h,** as
  in pair 1.
  - m05 (host 140184): held 32.5 min, booted in 484 s, then ran s10 for 23 min until a
    backup superseded it.
  - m06 (host 140185): held 32.5 min, booted in 454 s, then ran s9 for 24 min until a
    backup superseded it.
  - Together they cost $0.0684 recorded and $0.050 at Vast.
  - Both were idle-released at 23:47 and destroyed at the run's end.
- **Throughput per host (median end-to-end task rate, Gmodmult/s):**
  - **RTX 4080S, 16 hosts: 0.436-0.754 (1.73x).**
    - The low end is m23 alone (host 55630): one task, with 127 s outside the kernel. Its
      end-to-end time was 315 s against a kernel time of 189 s. The other hosts lost 3-10 s.
    - Its kernel ran at 0.728, as fast as the rest.
    - Without m23 the spread is **0.637-0.754 (1.18x)**. By kernel rate all 16 are
      0.640-0.759 (1.19x), with m14 (host 157688) the slowest.
    - There is no bimodal split like pair 1's RTX 5070 Ti (0.28-0.31 against 0.64). The
      autotune picked block 256 / tpi 4 on 10 hosts, 64/4 on 4, 64/8 on 1 and 128/4 on 1,
      all inside that 1.19x kernel band.
  - Q RTX 5000, 2 hosts: 0.286-0.289.
  - RTX A5000, 1 host: 0.347.

## Spend: recorded against Vast-billed

The lab's figure is the decision core's `spent_usd` (`spent_source`: the manifest, equal to
the state). Vast's figures come from its charges API, read-only (`show_invoices_v1`,
`charges=True`, `format=tree`), filtered to each run's instance ids. Each row has GPU, disk
and bandwidth lines. The baseline's instances span two UTC days; Vast returns one
"2 days" row per instance, which was read whole.

| | optimised | baseline |
|---|---|---|
| lab `spent_usd` (= `committed_usd` at the end) | $2.3108 | $2.4065 |
| **Vast, settled** | **$1.720** | **$2.336** |
| Vast: GPU / disk / bandwidth down / up | $1.580 / $0.102 / $0.038 / $0.000 | $1.923 / $0.406 / $0.007 / $0.000 |
| lab / Vast | 1.34 | 1.03 |
| billing tail, Vast (disk hours - lab life), per machine | -58 to +354 s | -97 to +196 s |

The pair at Vast: **$4.056** ($1.720 + $2.336), against **$4.717** recorded (1.16).

- **Settling.**
  - Optimised: $1.581 at 23:49 UTC, 1 min after its end. Then **$1.720 at 00:05, 00:20 and
    01:01**, unchanged from 17 min to 73 min after its end.
  - Baseline: **$2.336 at 08:48, 09:03, 09:18 and 09:43** UTC, unchanged from 1 min to
    56 min after its end (08:47:11). Its machines had ended 6-24 min before the first
    read, except m08, destroyed at the stop.
- **Every machine stayed inside the lab's 600 s billing-tail reserve.** The optimised run's
  worst was +354 s (m16), above pair 1's worst (+225 s). By end time:
  - the 5 machines that ended first (23:32:36-23:45:11) billed -30 to -58 s, i.e. less disk
    time than the lab's life for them;
  - the 11 that ended at 23:45:41-23:47:11 billed +179 to +354 s;
  - the 5 that ended last, at 23:48:28, billed +165 to +186 s.
- **Why the optimised run's ratio is 1.34.**
  - The 600 s reserve alone is $0.696 of its $2.311 (21 machines), against real tails of
    -58 to +354 s.
  - Vast bills a loading instance as disk only, and the lab prices the whole boot at the full
    $/h. The slow boots were:
    - RTX A5000 m04, 666 s: 0.428 GPU hours against 0.587 disk hours;
    - the Titan Xps, 454 and 484 s;
    - RTX 4080S m08 and m09, 456 s each.
  - One machine (m21) billed $0.2544/h against its $0.2467 offer; the lab used the billed
    price.
- **Why the baseline's ratio is near 1.** Seven machines ran 2-9 h each, so boot and the tail
  reserve ($0.056) are a small share.
- **Bandwidth** is outside `spent_usd`, as the protocol says. Upload (`bwu`) billed $0.000 in
  both arms; download was $0.038 and $0.007.
- **The budget was never at risk.**
  - The optimised run's highest committed figure in its decisions was $2.95 of $8, at 23:32:36.
  - The baseline's rent decisions never had less than $5.87 of $8 uncommitted, and it ended
    at $2.41.

## Teardown and the account

- **Teardown.** Both runs: `teardown_status: "succeeded"`, `teardown_detail.via` `fleet loop
  teardown`, rounds 0, nothing remaining.
  - Both `lab wait`s exited 0, the baseline's on the resume, with `teardown_leaks` and
    `teardown_unknown` empty.
  - Every machine was ended by a by-id destroy recorded `destroy confirmed`: 21 and 7.
- **Survivor checks, all clean:**
  - the harness's gate before the optimised run (23:15:47, over pair 1's two runs);
  - its gate before the baseline (23:48:46, 3 runs, no survivors, no errors);
  - its final check at 08:47:30 (all 4 evaluation runs, no survivors, no errors);
  - **`fleet_eval.py survivors` at 08:47:37: `ok: true`, `survivors: {}`**, over the same 4 runs.
- **Account listing (ids and labels only, read-only).** Before, at 23:15:38, and after, at
  08:47:54: only the four `lab-break-hashes-*` rentals (66245048, 66245156, 66245271,
  66245402), each `running` and unchanged.
  - No `lab-vast-fleet-*` rental was listed after the pair.
  - No fleet loop process was running after the pair.
- **What this task did not do:** no `lab reconcile --apply`, no SkyPilot server action, no queue
  write, no source change.
- **This task's own Vast calls**, read-only and at least 2.5 s apart:
  - 2 account listings;
  - 1 charges read of pair 1's baseline (one page), to check the reader against its recorded
    $2.334 (it matched);
  - 8 charges reads of this pair, 4 for each run, two pages each.

## Odd

1. **The baseline was supply-bound again,** as in pair 1: 2-7 machines against N = 20, the same
   ghost offer, and TITAN X (Pascal) cards listed as Titan Xp. The protocol's "Supply" bias
   covers it, so it is reported, not corrected. The harness's 8 h `lab wait` expired once, and
   the pair was resumed as the protocol allows.
2. **Three create refusals with 400 Bad Request**, new in this pair:
   - one in the optimised run (offer 65490615, host 137067);
   - two in the baseline, on two offers of the same host (137223), 17 min apart.

   The refused-offer memo is per offer id, so the second offer on that host was tried. Each
   refusal created nothing, cost nothing, and was never retried.
3. **The optimised fleet filled the cap 8 min later than pair 1's** because an opening RTX
   A5000 took 11 min to boot and R36 waited on it (see "Churn"). The run still finished in
   31.5 min against pair 1's 32.8.
4. **The one upgrade landed on the slowest RTX 4080S end to end** (m23, 0.436). Its kernel was
   normal (0.728); the task lost about 2 min outside the kernel, cause not examined.
5. **No Vast 429s, R2 timeouts or loop errors** appear in either run's loop log.
6. Nothing in this pair is a lab or harness bug that invalidates it. The pair is complete and
   not void.
