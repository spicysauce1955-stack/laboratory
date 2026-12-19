# Pair 3: `--optimize` against the fixed cheapest-card fleet, B = $8

Task 11, Part A, pair 3 (the last), run 2026-12-19 (09:45-15:44 UTC). The protocol is
[`eval-protocol.md`](../../eval-protocol.md); the workload is its final one, verbatim:
`seeds=0-94;work=137438953472;batch=65536;timeout=120m` (95 tasks of 2^37 modmults,
1.306 x 10^13 in all).

**Code.** Both runs ran HEAD 1d3f872, whose code is 0c14bbc (Task 14 merged), the same as
pairs 1 and 2.
- `git diff --stat 0c14bbc..HEAD -- src scripts tests pyproject.toml uv.lock` was empty before
  the pair started (09:44 UTC). The three commits since 0c14bbc (31afe97, 5f80112, 1d3f872)
  are research files only.
- Both manifests say `git_dirty: true`, as in pairs 1 and 2. Each run's diff bundle holds an
  empty `tracked.patch`. Its only untracked files are the harness's own `eval/pair-3/` files:
  `pair.json`, plus the optimised snapshot in the baseline's bundle.

```
uv run python scripts/fleet_eval.py pair --budget 8 --spent-so-far 17.05 \
    --tasks 'seeds=0-94;work=137438953472;batch=65536;timeout=120m' \
    --out research/18-vast-fleet/eval/pair-3
```

- Ledger in: **$17.05**. That is $5.43 before pair 1, + pair 1's $4.9913, + the $1.9065
  supplementary run outside the protocol (`eval-extra/informed-fixed-1/`), + pair 2's $4.7174.
- The harness started at 09:45:26 UTC and exited **0, `complete`** at 15:44:25, in one pass.
  The baseline ended inside its 8 h `lab wait` this time, so no resume was needed (pairs 1 and
  2 each needed one). `pair.json` `events` holds the one `complete`.

## Result

| | optimised | baseline |
|---|---|---|
| run id | `20261219-094536-6648cb` | `20261219-103300-804bc6` |
| status | succeeded, all 95 tasks verified | succeeded, all 95 tasks verified |
| tasks verified | 95 / 95, every self-check passed, 0 wrong results | 95 / 95, every self-check passed, 0 wrong results |
| **T to the last verified task** | **2,763 s (46.0 min)** | **18,585 s (5.16 h)** |
| wall time (start to end, teardown included) | 2,818 s (47.0 min) | 18,650 s (5.18 h) |
| **spent, recorded** (manifest = state) | **$3.4078** | **$2.3906** |
| **Vast-billed, settled** | **$2.464** | **$2.308** |
| $ per Gmodmult (recorded) | 0.000261 | 0.000183 |
| average Gmodmult/s (verified / T) | 4.73 | 0.703 |
| machines | 27 created (28 rents, 1 refused), cap 20 | 11 created (13 rents, 2 refused), 3-11 live from 10:33 to 15:43 |
| dead launches | 0 | 0 |
| teardown | succeeded (`fleet loop teardown`) | succeeded (`fleet loop teardown`) |

Outcome, from `fleet_eval.py report --format json`, run without `--write` (writing is Part B's
job):

- **Winner: optimised.** Both arms verified every task.
- `time_ratio` **6.73**, `throughput_ratio` 6.73. Pairs 1 and 2 had 22.51 and 17.04.
- `usd_per_gmodmult_ratio` **0.701** and `spend_ratio` 0.701: **the baseline was about 30 %
  cheaper** per unit of work and in total. In pair 1 the baseline was 10 % cheaper; in pair 2
  the optimised run was 4 % cheaper.
- `verified_fraction_ratio` 1.0.
- **Across the 3 pairs** (n = 3, all complete, none void):
  - `time_ratio` 6.73-22.51, median 17.04;
  - `usd_per_gmodmult_ratio` 0.701-1.041, median 0.901;
  - winners: optimised 3, baseline 0.
- Two things narrowed this pair's time ratio, the market and the run order rather than the
  code: the optimised fleet ran on a slower card than in pairs 1-2 (see "The market moved"
  below), and the baseline got up to 11 machines instead of 4 or 7 (see "What the fixed fleet
  actually got").

**Pair total recorded: $5.7984** ($3.4078 + $2.3906). The ledger after this pair is $17.05 +
$5.7984 = **$22.8484** (or $22.8458 from the unrounded $17.0474).

## The baseline rule

Take 1 at 10:33:00: **20 x Titan Xp @ $0.0456/h**, raw N 228, capped. `T_opt` was 46.0 min
(time to the last verified task; the optimised run was complete). One take only. The raw N is
lower than pairs 1-2's (321, 334) because this pair's `T_opt` was longer; the cap binds all the
same.

- `offers_of_model`: **4**, out of 300 offers considered. The next cheapest models were:
  - GTX 1070 Ti and GTX 1080, both $0.0483 (2 and 7 offers);
  - GTX 1070, $0.055 (6 offers);
  - GTX 1650, $0.0551 (1 offer);
  - GTX 1660 S, $0.0617 (5 offers);
  - RTX 3060, $0.0644 (24 offers).

**What the fixed fleet actually got (the protocol's "Supply" bias, reported, not corrected):**

- **The $0.0456 offer is the same ghost as in pairs 1 and 2.** Offer 65800998 (host 140196)
  was refused with **410 Gone**:
  - at 09:45:45 by the optimised run;
  - at 10:33:09 by the baseline.

  It stayed in the baseline loop's own offer search in 94 of 114 searches, the last at
  15:11:57. It has been listed, and unrentable, from 01:14 on 12-18 at least: over 38 h. Both
  runs recorded the refusal and never chose it again. Every baseline machine billed
  **$0.0483/h**.
- **It ran 3-11 machines against N = 20,** more than pairs 1 (4) and 2 (7). Every one of its
  searches listed only 2-6 Titan Xp offers, the ghost included in most.
  - 3 at 10:33 (hosts 140182, 140185, 137223);
  - a fourth at 10:35 (140184), a fifth and sixth at 10:38 (140314, 137219), a seventh at
    10:40 (140183);
  - an eighth at 10:57 (137451), a ninth at 11:07 (140316), a tenth at 11:59 (137452);
  - an eleventh at 13:47 (137628).

  Eleven were live from 13:47 to 15:14; the end-of-work releases ran 15:14-15:43.
- **7 of the 11 hosts are the 7 Titan Xps the optimised run had just released** (10:16-10:30,
  3-17 min before the baseline began). This is the protocol's "Order" bias made visible: here
  the optimised run's warm start and early cap-bound rents held the thin Titan Xp supply, then
  handed it on. Host 140182 also served pair 2's baseline; 137451, 137452 and 137628 are new.
- **One 400 refusal:** offer 66777934 on host 137452 at 11:57:12, recorded and never retried.
  Another offer on the same host was rented 2.5 min later (m12) and worked. And offer 66746401
  on host 137223, refused with 400 twice in pair 2, was rented normally here (m04). These 400s
  look per offer and passing, not per host.
- **Four of the eleven "Titan Xp" rentals were TITAN X (Pascal) cards** (28 SMs, by the
  driver's device name): m02, m03, m05 and m08, on hosts 140182-140185, as in pairs 1 and 2.
  The other seven were TITAN Xp (30 SMs). Median task rates:
  - TITAN X (Pascal): m05 0.0809, m08 0.0771, m02 0.0759, m03 0.0746 Gmodmult/s;
  - TITAN Xp: m10 0.0831, m04 0.0821, m07 0.0820, m12 0.0776, m13 0.0768, m09 0.0745,
    m06 0.0731 Gmodmult/s.

  The spread is 0.073-0.083 (1.14x). Host 140314 (m06) was the slowest again, as in pairs 1
  and 2; host 140316 (m10) the fastest, as in pair 2.
- Boots: 60-541 s, median 90 s.
- **The tail: 1,852 s** from queue empty to the run's end (1,787 s to the last verified task,
  s94 on m08 at 15:42:55): one Titan Xp task, since a fixed fleet has no backups.

So the 6.7x time ratio is mostly **9-11 Pascal cards against up to 20 newer ones**. At about
0.077 Gmodmult/s a task takes about 29 min, so 20 Titan Xps would have needed 5 rounds, about
2.5 h plus boot.

## The optimised run

From `fleet_eval.py summarize research/18-vast-fleet/eval/pair-3/optimised` and its decision
log.

**Models used.**

| model | machines | tasks verified | median task / kernel Gmodmult/s | lab $ | Vast $ | lab $ per Gmodmult |
|---|---|---|---|---|---|---|
| RTX PRO 4000 (sm_120, RTX PRO 4000 Blackwell, 70 SMs) | 18 | 81 | 0.459 / 0.461 | 2.9602 | 2.129 | 0.000266 |
| Titan Xp (sm_61) | 7 | 7 | 0.081 / 0.082 | 0.2409 | 0.196 | 0.000250 |
| RTX 3090 (sm_86) | 1 | 5 | 0.444 / 0.447 | 0.1543 | 0.104 | 0.000224 |
| Q RTX 5000 (sm_75) | 1 | 2 | 0.266 / 0.268 | 0.0525 | 0.035 | 0.000191 |

Every verified task ran the `gpu-cgbn` kernel, on a device whose driver name matches its listed
model. Of the 7 "Titan Xp" rentals, 3 were TITAN X (Pascal) cards (28 SMs: m05, m08, m09 on
hosts 140185, 140183, 140184) and 4 were TITAN Xp (30 SMs: m06, m07, m10, m11 on hosts 140314,
137219, 140316, 137223). Six of these hosts are ones the pair-2 baseline ran on; the
seventh, 137223, is the host whose two offers Vast refused with 400 in pair 2's baseline.

**The market moved: no RTX 4080-class card was measured.** Pairs 1 and 2 were carried by the
RTX 4080 (0.70 Gmodmult/s) and RTX 4080S (0.71). This run's opening spread, which picks models
by price position, landed on the Q RTX 5000 ($0.104), the RTX 3090 ($0.169) and the RTX PRO
4000 ($0.222, the dearest model whose first slice fits the per-model share). In-run exploration
measures one unmeasured model at a time, cheapest per hour first, and only in a slot the
regime rents leave free. It could not start while the spread's RTX 3090 and RTX PRO 4000 were
still unmeasured (09:45-10:02). From 09:57:51 the fleet was at the cap, and each slot that
an upgrade or a hold freed went to a regime rent of a measured model in the same tick. So the
fleet only ever chose among those four models.
- The decision log names no RTX 4080 or 4080S. The opening's listing is not logged, so whether
  one was on offer at 09:45 is not known.
- One read-only offer search at 10:34:38, 2.5 min after the run ended (same filters as the
  fleet, no memo), listed: RTX 4080S 19 offers from $0.170/h; RTX 4080 11 from $0.182/h;
  RTX 5070 Ti 23 from $0.155/h; RTX 5080 23 from $0.206/h; RTX 3090 35 from $0.177/h; RTX PRO
  4000 15 from $0.222/h; Q RTX 5000 1 at $0.104/h; RTX 4090 49 from $0.350/h.
- So the fleet ran on a card about 0.65x a 4080S's speed at a higher $/h ($0.20-$0.34). That
  is why this optimised run took 46.0 min against 31.5-32.8 min, and cost $0.000261 per
  Gmodmult against $0.000177-$0.000201. It is the optimiser's design (spread by price, explore
  cheapest first), not a bug; Part B should weigh it under "where it did not do well".

**Churn.**

- **Rents: 28.** One was refused (the 410 ghost), so 27 machines were created.
  - **Opening, 09:45:45 (budget-bound, 7 rents).**
    - The baseline-floor rent was the ghost Titan Xp (offer 65800998, refused, 410).
    - The spread rented a Q RTX 5000 at $0.104, an RTX 3090 at $0.169 and an RTX PRO 4000 at
      $0.222.
    - The warm start added **3** Titan Xps at $0.048 (pair 2: 2), on hosts 140185, 140314
      and 137219.
  - **09:48:48 and 09:51:18 (cap-bound, fastest predicted): 4 more Titan Xps** at $0.048
    (hosts 140183, 140184, 140316, 137223). The Titan Xp was then the model these rents
    rated (provisional, n = 3 and 4): the RTX 3090 and RTX PRO 4000 were still booting. The
    Q RTX 5000 (m02, ready at 09:47:18) got no second machine; the log does not say why, and
    at 10:34 only one Q RTX 5000 offer was listed, at m02's price.
  - **09:53:18 (cap-bound, provisional n = 1): 7 RTX PRO 4000s** at $0.262-$0.313, R36's
    "at most 7 of the free slots per model until two models are verified".
  - **09:57:51 (cap-bound, measured n = 1): 3 RTX PRO 4000s** at $0.248-$0.264, to the
    20-machine cap at +12.1 min (pair 1: +3 min, pair 2: +11 min).
  - **10:05:53 and 10:16:00: 2 RTX PRO 4000s**, the two upgrades' replacements.
  - **10:19:00-10:21:01: 5 RTX PRO 4000s** at $0.201-$0.339, into the slots of the 5 held
    Titan Xps.
- **Releases: 26.**
  - 2 upgrades (below).
  - **5 hold releases**, all Titan Xps, 10:18:23-10:20:16: m05, m06, m09, m10, m08, each
    "idle, and every pending task is held for a machine predicted to end it sooner by more
    than the hold margin". At most **29 tasks held** at once. Each had done 1 task.
  - 19 end-of-work releases ("idle and no task is pending"), 10:27:50-10:31:46.
- **Upgrades: 2.**
  - 10:05:04: m02 (Q RTX 5000, 2.60e8 cycles/s measured) for an RTX PRO 4000 predicted 1.75x
    faster at $0.0001613 per 10^9 cycles, within the value ceiling. Its replacement m22 booted
    in 186 s and verified 4 tasks.
  - 10:15:27: m07 (Titan Xp, 8.20e7 measured) for an RTX PRO 4000 predicted 5.41x faster
    ("1195 s of work is left > 2 x 123 s median boot + 310 s for one task"). Its replacement
    **m23 took 722 s to boot**. It was ready at 10:28:02, when no task was pending any more,
    and was released in that same tick (destroyed at 10:29:02): **0 tasks, $0.0936
    recorded**. This upgrade bought nothing.
- **Destroys: 27**, each confirmed. **Extends: 31.**
- **Holds: 5** held releases, at most 29 tasks held at once.
- **Backups: 1. Superseded: 1.** At 10:27:02, task s71's attempt 1 on Titan Xp m11 (started
  10:01:51, predicted +566 s) got a backup on RTX PRO 4000 m26 (predicted +299 s, more than
  the 75 s hold margin sooner). **The original won:** m11 verified at 10:29:50 and the backup
  was superseded at 10:29:57, as with pair 2's s65.
- **Dead launches: 0.**
- **The tail: 358 s** from queue empty to the run's end (304 s to the last verified task, s94
  on m12 at 10:31:48). Pair 1 had 387 s, pair 2 335 s; T9's runs 639 and 761 s; T13-live's
  184 and 644 s.
- Median boot 123 s; median machine life 32.2 min. The slow boots: RTX 3090 m03 997 s, RTX
  PRO 4000 m23 722 s, Titan Xp m11 633 s, RTX PRO 4000 m04 394 s.
- Exploration $0.4129 (5.2 % of B); blind-rent spend $2.188 (17 machines).

**Throughput in 5-min bins:** 0.34, 1.31, 4.43, 5.92, 6.00, 6.25, 6.01, 7.10, 5.92 and 0.26
(the tail) Gmodmult/s. Machines live per bin: 8, 17, 20, 20, 21, 20, 25, 21, 20 and 8. The
plateau is about 6 Gmodmult/s against pairs 1-2's 7-11, because of the RTX PRO 4000 (0.46 per
machine against the 4080-class 0.70).

**Predictions (23 of each):**

- Finish:
  - first, at +3.1 min, said 453.2 min (+24,426 s): the Titan Xp's rate, the only one then;
  - middle, at +20.1 min, said 49.1 min (+181 s);
  - last, at +35.3 min, said 44.7 min against 46.0 actual (-78 s).
- Projected spend:
  - first $2.523 (-$0.885);
  - middle $3.180 (-$0.228);
  - last $3.427 (+$0.019 against $3.408).

**The Task 14 rules, and the counts asked for:**

- **Price guard skip lines (`model_price_skipped`): 52.** Pair 1 had 15, pair 2 48.
  - Each line kept out 37-48 offers, and its worst outlier was 28.6-31.1x its model's
    reference. The outliers were:
    - an RTX 3060 at $1.878/h against $0.060-$0.066 (up to 31.1x);
    - an RTX 3060 Ti at $1.878/h and one at $1.742/h, both against $0.075 (25.0x, 23.2x);
    - an RTX 5070 at $2.683/h against $0.128 (20.9x);
    - a GB10 at $6.686/h against $0.353 (19.0x).
  - Spread over the whole run: 10, 10, 5, 4, 5, 12, 5 and 1 per 5-min bin; 18 on hand-off
    ticks.
- **Value ceiling skip lines (`cap_value_skipped`): 0.** Every cap-bound rent was within 3x
  the planned fleet's $ per cycle; the dearest, m28 at $0.339/h, was at $0.0002124 per 10^9
  cycles against a ceiling of 3 x $0.0001607.
- **No rent was priced above 3x its model's cheapest listed offer.** The worst was RTX PRO
  4000 m28 at $0.339 against $0.201 (m24's rent two minutes earlier), **1.69x**; against the
  opening's best-priced $0.222 it is 1.53x. The other models' worst were:
  - Titan Xp: $0.048 against $0.046 (the ghost), 1.06x;
  - RTX 3090 and Q RTX 5000: their only rents, 1.00x.

  The listing itself is not logged, so the reference is the cheapest price of each model the
  log names up to that rent, as in pairs 1 and 2.
- **Regimes:** **1 budget-bound tick** (the opening: 7 rents) and **32 cap-bound ticks**
  (21 rents, 26 releases), counted as in pairs 1-2 (ticks with a regime-tagged decision).
- **Refused offers:** 1 (65800998, 410, the ghost), never retried.
- **A-I1 (released as "no task is pending" while a task it had tried was still pending):
  none.**
  - Each of the 19 end-of-work releases was checked against every task's attempts in
    `fleet_state.json`. No released machine had tried a task that was still unverified at
    its release, and no task was first started after any of them.
  - The backup machine m26 was released only after s71 had verified on m11.
- **Machines rented that completed 0 tasks: 1, RTX PRO 4000 m23** (host 156851, $0.2439/h):
  the m07 upgrade's replacement. Held 13.0 min, of which 722 s booting; $0.0936 recorded,
  $0.026 at Vast. Unlike pairs 1-2, every Titan Xp verified a task (one each).
- **Throughput per host (median end-to-end task rate, Gmodmult/s):**
  - **RTX PRO 4000, 17 hosts with a task: 0.434-0.488 (1.12x)**; by kernel rate 0.439-0.490
    (1.12x). Slowest m25 (host 156698), fastest m20 (host 151417). Autotune picked block 64 /
    tpi 4 on 16 hosts and 128/4 on 1 (m04). No bimodal split and no end-to-end outlier like
    pair 2's m23.
  - **Titan Xp, 7 hosts: 0.073-0.084 (1.14x).** TITAN X (Pascal): m09 0.0813, m08 0.0776,
    m05 0.0755. TITAN Xp: m10 0.0838, m07 0.0823, m11 0.0822, m06 0.0734. Host 140314 (m06)
    was the slowest again, as in pairs 1 and 2.
  - RTX 3090, 1 host: 0.444. Q RTX 5000, 1 host: 0.266.

## Spend: recorded against Vast-billed

The lab's figure is the decision core's `spent_usd` (`spent_source`: the manifest, equal to
the state). Vast's figures come from its charges API, read-only (`show_invoices_v1`,
`charges=True`, `format=tree`), filtered to each run's instance ids (each row's label was also
checked against the run id). Each row has GPU, disk and bandwidth lines. Both runs fell inside
one UTC day.

| | optimised | baseline |
|---|---|---|
| lab `spent_usd` (= `committed_usd` at the end) | $3.4078 | $2.3906 |
| **Vast, settled** | **$2.464** | **$2.308** |
| Vast: GPU / disk / bandwidth down / up | $2.286 / $0.143 / $0.035 / $0.000 | $1.898 / $0.399 / $0.011 / $0.000 |
| lab / Vast | 1.38 | 1.04 |
| billing tail, Vast (disk hours - lab life), per machine | -84 to +250 s | -264 to +239 s |

The pair at Vast: **$4.772** ($2.464 + $2.308), against **$5.798** recorded (1.22).

- **Settling.**
  - Optimised: **$2.464 at 10:35, 10:52, 11:32, 15:45, 16:06, 16:26 and 16:46** UTC, unchanged
    from 3 min to over 6 h after its end (10:32:03), every machine's row identical.
  - Baseline: $2.306 at 15:45:46, 1.5 min after its end (15:44:01), while m08 (destroyed last,
    at 15:43:59) was still accruing; then **$2.308 at 16:06, 16:26 and 16:46**, unchanged from
    22 min to 62 min after its end.
- **Every machine stayed inside the lab's 600 s billing-tail reserve.** The worst were the
  optimised run's m28 (+250 s) and the baseline's m13 (+239 s). Seven optimised machines and
  three baseline machines billed less disk time than the lab's life for them; the most, the
  baseline's m12, -264 s (it took 424 s to boot).
- **Why the optimised run's ratio is 1.38** (pairs 1-2: 1.39, 1.34).
  - The 600 s reserve alone is $0.896 of its $3.408 (27 machines), against real tails of
    -84 to +250 s.
  - Vast bills a loading instance as disk only, and the lab prices the whole boot at the full
    $/h. The slow boots were:
    - RTX 3090 m03, 997 s: 0.544 GPU hours against 0.786 disk hours;
    - RTX PRO 4000 m23, 722 s: 0.100 against 0.194;
    - Titan Xp m11, 633 s: 0.590 against 0.697;
    - RTX PRO 4000 m04, 394 s.
- **Why the baseline's ratio is near 1** (pairs 1-2: 1.01, 1.03). Eleven machines ran 1.6-5.1 h
  each, so boot and the tail reserve ($0.089) are a small share.
- **Bandwidth** is outside `spent_usd`, as the protocol says. Upload (`bwu`) billed $0.000 in
  both arms; download was $0.035 and $0.011.
- **The budget was never at risk.**
  - The optimised run's highest committed figure in its decisions was $4.34 of $8, at
    10:21:01.
  - The baseline's rent decisions never had less than $6.32 of $8 uncommitted, and it ended
    at $2.39.

## Teardown and the account

- **Teardown.** Both runs: `teardown_status: "succeeded"`, `teardown_detail.via` `fleet loop
  teardown`, rounds 0, nothing remaining.
  - Both `lab wait`s exited 0 with `teardown_leaks` and `teardown_unknown` empty.
  - Every machine was ended by a by-id destroy recorded `destroy confirmed`: 27 and 11.
- **Survivor checks, all clean:**
  - the harness's gate before the optimised run (09:45, over pairs 1-2's four runs);
  - its gate before the baseline (10:32:56, 5 runs, no survivors, no errors);
  - its final check at 15:44:25 (all 6 evaluation runs, no survivors, no errors);
  - **`fleet_eval.py survivors` at 15:44:34: `ok: true`, `survivors: {}`**, over the same 6 runs.
- **Account listing (ids and labels only, read-only).**
  - Before, at 09:45:20: only the four `lab-break-hashes-*` rentals (66245048, 66245156,
    66245271, 66245402), each `running`.
  - After, at 15:44:54: **no instances at all.** A second read through Vast's other listing
    endpoint at 15:45 also listed none, and an account read in the same call answered, so the
    empty listing is the account's real state, not a failed read.
  - **The four `lab-break-hashes-*` rentals ended with their own jobs, not through anything
    here.** The lab's event ledger shows that project's own `lab status` reading `succeeded`
    for its jobs at 11:04-11:10, and its own `lab fetch` of all four at 11:10:30-31. Neither of
    this pair's runs names any of their ids in its decisions, state or loop log; every destroy
    of ours was by the id of a machine in its own run's state. The ledger has no `reconcile` or
    `cancel` call today.
  - No `lab-vast-fleet-*` rental was listed after the pair, and no fleet loop process was
    running.
- **What this task did not do:** no `lab reconcile --apply`, no SkyPilot server action, no queue
  write, no source change.
- **This task's own Vast calls**, read-only and at least 2.5 s apart:
  - 3 account listings (2 before/after through the lab's paged listing, 1 cross-check through
    the older endpoint with one account read);
  - 1 offer search (10:34:38, the faster models' supply; nothing rented);
  - 1 charges probe and 1 charges read of pair 2's optimised run (one or two pages each), to check the reader against
    its recorded $1.720 (it matched to the cent, with the same GPU/disk/bandwidth split);
  - 7 charges reads of this pair (3 of the optimised run alone, then 4 of both), one page each.

## Odd

1. **The market moved under the optimised run.** No RTX 4080-class card entered its opening
   spread, which picks models by price position, and in-run exploration only takes the
   cheapest unmeasured model into a free slot. So the fleet ran on the RTX PRO 4000 (0.46
   Gmodmult/s at $0.20-$0.34/h) while RTX 4080S offers (0.71 in pair 2) were listed from
   $0.170/h 2.5 min after the run. The optimised run took 46.0 min (pairs 1-2: 32.8, 31.5) and
   cost $0.000261 per Gmodmult (0.000201, 0.000177). That is the main reason the baseline was
   30 % cheaper here. It is how the optimiser is designed, not a bug. Part B should name it
   under "where it did not do well": what the optimiser can learn is bounded by the four
   models its opening happens to price-sample.
2. **The baseline was supply-bound again,** as in pairs 1 and 2: the same ghost offer, and
   TITAN X (Pascal) cards listed as Titan Xp. This time it reached 11 machines, 7 of them the
   Titan Xps the optimised run had released minutes before. The protocol's "Supply" and
   "Order" biases cover both, so they are reported, not corrected.
3. **The m07 upgrade bought nothing.** Its replacement m23 (RTX PRO 4000) booted in 722 s
   against the 123 s median, was ready only after the queue had emptied, and was released
   idle: $0.0936 recorded, $0.026 at Vast. The rule's "1195 s of work left > 2 x 123 s median
   boot + 310 s" check passed on the median boot; a slow boot is what the median cannot see.
4. **A backup lost to its original.** At 10:27:02 the loop predicted s71's attempt on Titan Xp
   m11 to end at +566 s; it ended at 10:29:50, +168 s. The backup on m26 (predicted +299 s)
   was superseded at 10:29:57, after about 3 min of an RTX PRO 4000. A 400 s overestimate of
   a Titan Xp's remaining time is what triggered it.
5. **One Vast 429** hit the baseline loop's own listing at 10:59:11. No call from this task
   was near it (the nearest were at 10:52:32 and 11:32:41). The loop carried on without
   effect. The optimised run's loop log has no 429, R2 timeout or error.
6. **The other experiment's four rentals ended during the pair,** with their own jobs (see
   "Teardown and the account"). Nothing here acted on them.
7. Nothing in this pair is a lab or harness bug that invalidates it. The pair is complete and
   not void.
