# Run 1 and run 5, mid-run analysis (2026-12-21)

Snapshot: run 1 (D=52, 4080) read at about 16:49 UTC, still running, 610 of 1,024 groups solved,
30 tasks verified, spent $1.861. Run 5 (D=56, 5080) was **cancelled by the user at 16:45:59 UTC**:
226 of 1,024 solved, 12/700 tasks verified, 0 failed, spent $2.575 (ledger). Per the later
instruction, run 5 is used only for card rates and overheads; its projections are skipped (one
line in section 4 for context).
Sources: the run directories (`fleet_state.json`, `fleet_decisions.jsonl`, `fleet_loop.log`,
`live/log.jsonl`, `live/state.json`, `manifest.json`, `tasks/*/{result,gpu,metrics,live_out}`).
Scripts and raw outputs are in `/tmp/claude-1000/s/351547249423/scratchpad/analysis-run15/`
(`a1.py` machines and rates, `a2.py` swap fit, `a3/a4.py` gaps and delivery, `a5.py` verdicts,
`a6.py` money and overhead, `a8.py` per-task overhead split, `a9.py` hand-off, `a10.py`
utilisation, `a11.py` clock offsets, `a12.py` rotate scenarios; `out_*.txt`; `run1.md`/`run5.md`
are the report tool's output from earlier in the session). "(M)" = measured, "(E)" = estimated.

## 1. Per-card rates and time from rent to first try

In-task rate = the task's own `tries_per_s` (tries over the process's timed section); kernel rate =
`kernel_tries_per_s` in `gpu.json` (GPU time of the launches only). (M, a1.py, a8.py)

| | RTX 4080, Vast (run 1) | RTX 5080, Vast (run 5) |
|---|---|---|
| tasks / machines with a result | 30 / 10 | 12 / 11 (m13 had none yet, m02 never booted) |
| in-task rate, median over tasks | **0.384** G tries/s (p10 0.372, p90 0.397) | **0.499** (p10 0.449, p90 0.533) |
| kernel-only rate, median | 0.390 | 0.503 |
| prediction | 0.385 in-task, 0.393 probe | 0.550 in-task, 0.561 probe (RunPod) |
| measured vs prediction | -0.3% | **-9.3%** |
| per-host medians | 0.326 (m09) to 0.398 (m07) | 0.440 (m05) to 0.535 (m06) |
| hourly price (billed) | $0.182-0.382, fleet of 10 = $2.481/h | $0.182-0.302, fleet of 12 = $3.03/h |

- 4080: matches the probe. One slow host, **m09 at 0.326 (-15%)**, both its tasks (0.324, 0.327), so
  it is the host, not a bad moment. It is 1 of 10 cards, a 1.5% loss on the fleet.
- 5080 on Vast is 9-10% below what RunPod's 5080 gave in the probe (0.561). Hosts spread -12% to
  +7% around the median (m05 0.440, m09 0.445, m06 0.535). Only one task per host so far, so I
  cannot yet say host or moment. Correlation of rate with price is nil (4080 r=0.18, 5080 r=-0.07).
- Cost per 10^12 tries at billed price and the measured rate (machine time, no boot): 4080 $0.18,
  5080 $0.15 (the report tool says 0.18 and 0.15). The 5080 is 30% faster per card and 22% cheaper
  per try at these Vast prices.

Rent to first try, per card (M; "ready" is the loop's reading, quantised to its 30 s ticks, and the
assignment is made on the same tick; assign to first try is not timestamped, see section 6a):

| | rent -> ready (loop) | assign -> first hit seen by the loop | rent -> first try (E = ready + about 20 s) |
|---|---|---|---|
| run 1, 4080, 10 hosts | 60 s x6, 90 s x2, 150 s, 210 s (mean 94 s) | 18-56 s, median 28 s | 80-230 s |
| run 5, 5080, 12 hosts that booted | 74, 74, 90, 104 x4, 164 s (8 hosts), then **584, 644, 704, 764 s** | 28-178 s | 95-185 s for 8 hosts, **600-785 s for 4** |
| run 5, m02 | never: "dead launch ... no ready status within the 1200 s boot allowance" | | replaced by m13, rented 16:26:17, ready in 90 s |

The first hit is seen about 3 s of search plus about 2 s of transport after the first try, so
"first try" is roughly assign + 15-25 s (E).

## 2. Swap intervals against the model

Swap interval = time between two accepted solutions (the `at` of the `call` lines). Expected search
time E[X] = 2^D / (L x open key mass), L = sum of the active machines' in-task rates (built from
the attempts' start and end, a2.py). Additive model: interval = R + X. (M, a2.py output)

| run | bin of E[X] | swaps | mean interval | mean E[X] | interval minus E[X] |
|---|---|---|---|---|---|
| 1 | < 0.5 s | 178 | 5.46 s | 0.47 | 4.99 |
| 1 | 0.5-1 s | 412 | 5.62 | 0.61 | 5.01 |
| 1 | 1-2 s | 13 | 5.67 | 1.41 | 4.26 |
| 5 | 2-4 s | 154 | 9.40 | 3.55 | 5.86 |
| 5 | 4-8 s | 69 | 11.16 | 4.81 | 6.35 |

- Fitted round trip **R = 5.0-5.3 s in run 1, 5.9-6.4 s in run 5** (run-1 blocks of 50 swaps give
  4.5-5.5 with no trend; run 5 5.5-6.4). The probe's 5-6.5 s holds; run 5 is about 1 s slower.
- **Additive, not overlapping.** Run 5 separates them: with R=6 and X~Exp(3.55) the overlap model
  `max(R, X)` predicts a mean of 6.65 s; measured 9.4. Run 5's slope of interval against E[X] is
  1.4 (2-4 to 4-8 bins), additive predicts 1. Run 1 alone cannot tell (E[X] always under 1.5 s).
  Tails agree too: run 5 intervals above 10 s are 81 of 221 (37%); R=6, X~Exp(3.6) gives 34%.
- **Round-trip-bound or search-bound so far:** run 1: all 610 swaps are round-trip-bound (E[X] at
  most 1.5 s, under 25% of R). The crossover E[X]=R comes at about 56 groups still open (the last
  5% of swaps), so run 1 is a latency measurement, not a search one. Run 5: neither: search is 37-45%
  of each interval (E[X] 3.5-4.8 s against R 6). Search-bound (E[X] > R) only after about 4/5 of the
  groups were done at the 12-card rate.
- Where R comes from (medians, M, report tool): worker finds-to-reads 0.2-0.9 s (a11.py), worker
  read to verdict 1.35 s (run 5: 1.96; referee itself 0.29 / 0.24), publish to every worker having
  written it 2.16 s (run 5: 2.67), written to the task's switch 0.36 s (0.27) = 4.1-4.9 s plus the
  launch boundary (up to 0.5 s) and tails, against fitted 5.0 / 5.9. Consistent.

Stale and already_solved per swap (M, a5.py):

| quantity | model | run 1 observed | run 5 observed |
|---|---|---|---|
| stale per swap | lambda x R, lambda = L x (all key mass) / 2^D (every key counts, open or closed) | stale / (accepted x lambda) = **5.1 s** (blocks 4.7-5.6; early ramp 3.9) | **6.0 s** (5.8-6.5) |
| already_solved per swap | closed mass / open mass (a closed-group match under the current v, in the search time X before the first open match) | 0.12 at 8% closed (pred 0.09), 0.44 at 28% (0.39), 0.86 at 48% (0.92), 1.04 at 53% (1.13), 1.8 at 58% (1.38) | 0.10-0.23 at 8-21% closed (pred 0.09-0.26) |

So stale = the fitted R times the match rate, to within 10%, and already_solved follows from the
closed/open mass ratio alone, independent of D and the fleet. Totals so far: run 1 stale 7,848 /
already_solved 307 / accepted 578 at an earlier read (13.6 stale per swap); at the snapshot 16:49
about 14 and rising to 17-19 per swap as the fleet fills. Run 5 final: 226 accepted, 397 stale (1.8 per
swap, predicted lambda 0.33/s x 6 s = 2.0 at full), 26 already_solved. Predicted stale per swap at D=52
12 cards at the start (lambda 3.5/s x 5.1 s) is about 18, which run 1 reaches. No `invalid`, no
`duplicate`, 0 dropped messages in either run (`manifest.fleet.live`).

## 3. Where the time goes

Run 1, swap interval about 5.6 s: round trip about 5.1 s, search about 0.5 s. Run 5, about 9.8 s:
round trip about 6.0 s, search about 3.7 s. By stage see the list in section 2.

Delivery gaps with the live pass on its own thread: **none visible** (a4.py).
- Run 1, swaps whose interval contains a Vast offer search (n=23, every 150 s): mean 5.45 s, against
  5.58 s without (n=582). Same for assigns (5.98 vs 5.55), extends/rents (5.89 vs 5.57), result
  arrivals (5.28 vs 5.59). The maximum interval after the ramp is 10.2 s, 99th percentile 8.2 s;
  the loop's `call` spacing is a steady 2.0 s median (p95 2.3 s).
- Run 5 (n=14 with a search inside): 12.4 s against 9.8 s. A length-biased sample alone explains
  about +1.2 s at this interval spread; the rest (+1.4 s, n=14, sd about 1.3 s) is noise. Not evidence.
  (The 88 s and 104 s first intervals in the earlier figure are the ramp, with one or two machines.)
- The live pass itself: median 0.58 s (run 1) / 0.48 s (run 5), max 2.4 / 5.2 s.

Slow workers: **run 5 m01 (cheapest, $0.196) has a down median of 7.5 s** (p90 12.5, p99 14.5) and a
find-to-read median of 4.3 s, against 2-3 s and 0.2-0.9 s elsewhere; m05 3.9 s, m04 p99 9.3 s. In
run 1 all ten are 1.7-2.7 s (max 9.1 s). A slow worker only delays its own share (1/12 of the
fleet) but in chain mode its 5-10 extra seconds per swap are searched under a stale v.

GPU idle between tasks, per task, medians (M, a10.py, a8.py; 4080 task = 11.7 min, 5080 task = 18.2 min):

| piece | run 1 (4080) | run 5 (5080) | what it contains |
|---|---|---|---|
| kernel time (the GPU working) | 704.6 s | 1092.9 s | `kernel_s` in `gpu.json` |
| in-process, not in a launch | 10.0 s | 7.9 s | inside the timed section: CUDA context, table upload, initial `pow_all`, compile (1.5-2 s) and autotune (2.2 s) on a host's first task only, the host work between the 1,430 launches. Later tasks of a host: 7.5 s |
| outside the timed section | 13.0 s | 9.8 s | assignment seen by the idle worker (poll up to 2 s), bundle download, process start, `derive.run` (prime 1-3 s), cupy import, result archive and upload. No difference between a host's first and later tasks (10.2 vs 11.7 s), so the uv environment is **not** built per task, it is in the boot |
| hand-off gap | 14.4 s mean (median 12.6, 6.7-28, n=20) | 17.5 s (n=1) | result ended -> next assignment: the loop's 5 s result poll, archive download, verifier, assignment write, worker idle poll (2 s). A design estimate is about 7 s; measured median is 12.6 |
| total idle | 37.4 s | 35.1 s | |
| **GPU utilisation** = kernel / (wall + gap) | **0.950** | **0.969** | |

That gives tries per machine-second of 0.3705 against the in-task 0.3847 (run 1) and 0.487 against
0.499 (run 5). The in-task rate itself is 1.3% under the kernel-only rate (0.3847 vs 0.3901).
I cannot split the 10 s, 13 s and 14 s further from the files (no timestamps inside a task or at
hand-off); section 6a asks for the two lines of instrumentation that would.

## 4. Projected end and cost

Run 1 (the baseline, chain mode, still running). Monte Carlo from the live open-group list, 10
cards at their measured rates (3.66 G tries/s with 3.3% hand-off idle), R drawn from 4.9-5.5 s
(+/-1 s jitter), X exponential at the current open mass (a7.py, 3,000 runs):

| | remaining | end (UTC) | total run | spend (ledger without the 10-min tail) |
|---|---|---|---|---|
| additive, p5 / p50 / p95 | 1.06 / 1.20 / 1.46 h | 17:52 / 18:00 / 18:16 | 2.02 / 2.16 / 2.42 h | $4.49 / $4.85 / $5.49 |
| overlap model (lower bound) p50 | 0.99 h | 17:47 | 1.94 h | $4.31 |

The ledger will add a 10-minute tail on top (about $0.41 for 10 cards), so `spent_usd` should end
near **$5.3 (range 4.9-5.9)**, against the **$10 budget** and your 2.1-2.4 h, $8.1-9.0 for 12 cards.
It is lower because the fleet is 10 cards at $2.48/h, not 12 at $3.2/h with a 10% margin. Of the
remaining 1.2 h, about 0.6 h is round trips (414 open x 5.1 s) and 0.5-0.6 h is search, dominated by the
last groups (the last single group alone takes 2^52/(3.66e9 x 4,100) = about 300 s on average).
Task supply (400 x 2^38 = 1.1e14 tries) is 3.5x the consumption (about 3.0e13).

Run 5 (context only): at its measured fleet rate chain mode would have taken about 8.5 h (p50, range
7.1-11.2 h) and $22-34, over its own $35 only at the 95th percentile. Not pursued further.

Money accounting (M, a6.py): run 1: loop `spent_usd` 1.861 equals the sum of billed price x time
since rent (1.861) to the cent. Run 5: 2.575 against 2.032 summed from rent to destroy: the 0.543
difference is exactly 10 minutes of tail on each of the 13 ended machines (12 cancelled at $3.03/h
= 0.505, plus the dead m02 0.037). So the ledger is reserve-inclusive by design; the real Vast bill
is probably the lower figure (the guide says tails of 1-6 min). Dead launch m02 billed about $0.075
for 1,214 s and nothing else came of it.

## 5. Anything wrong or suspicious

1. **Run 1 m07's clock is 234 s behind real time**, steady over 45 minutes (a11.py: loop read time
   minus the task's `found_at` is 233.6-235.6 s on all 1,040 of its hits; every other host in both
   runs is within -0.8 to +0.4 s). Harmless in chain mode (hits carry `swaps`, not time). **Fatal
   for a rotate mode that switches on "each machine's own clock"**: that card would search a wrong
   epoch (7.8 epochs of 30 s) and every one of its matches would be wasted, 10% of this fleet (1 of
   22 hosts seen). The worker already measures its offset to R2's `Date` (`clock_offset_s`), but the task is not given it.
2. Run 5: 4 of 12 hosts took 584-764 s to become ready and one (m02) never did (1,214 s, billed,
   destroyed). A third of the fleet was late by 10-13 minutes. The 1,200 s boot allowance made the
   replacement (m13) wait 20 minutes; Vast's 5080 hosts looked fine otherwise (8 ready in 74-164 s).
3. Run 1 stuck at 10 of 12 cards: only 2-5 4080 offers were visible at any time, the loop rents one
   card per host, and offers 64761746 and 64761749 (same host 55547) both returned "410 Gone".
   The second was tried 3 minutes after the first because the memo is per offer, not per host.
4. 5080 rate 9-10% under the probe; one 4080 host 15% under. No failed tasks, no strikes
   (`consecutive_task_failures` 0 on every machine), no `invalid` or `duplicate`, no dropped
   messages, all verifier checks passed (30/30 and 12/12).
5. One 42 s interval in run 5 (16:14:11, E[X]=5.1 s): a probability of about 1 in 1,000 per swap for
   an exponential, about 0.2 expected in 213 swaps. Likely a transient; worth a look at that
   minute's host logs only if it recurs.
6. The `ready_at` times are multiples of 30 s from the rent (60, 90, 150, 210 in run 1): readiness
   is only noticed on the 30 s tick, and the assignment waits for the same tick.

## 6. Proposals, chain-mode runs (short; the rotate section below supersedes them for the POC)

Chain mode at D=52 is latency-bound for 95% of its swaps; the lever is R. R is about 5.1 s:
poll cadences (worker GET 2 s, loop pass 2 s, file check 1 s) account for roughly 2.5 s of it on
average. `--live-poll-s 1` would save about 1 s (the earlier 17-minute estimate), 0.5 s about 1.5 s,
at 2-4x the R2 reads. For D=56 R is only 18-20% of the run and the kernel (+45% with CGBN) is the
lever. Neither matters for rotate mode, where there is no per-match round trip.

# Rotate mode: configuration and optimisations

## 6a. Utilisation losses, measured (what the run time formula needs)

Run time = total tries / (fleet rate x utilisation) + mean boot per machine, because each machine
contributes from its own first try (T = tries / (n r) + mean boot, exact when all stop together).
Total tries needed = 2^D x E[sum over closings of 1/open mass] = **1.988e-3 x 2^D** (Monte Carlo,
groups closing in proportion to their size, actual sizes from `derive.group_sizes`, sd 3.2%;
a10.py). D=52: 8.95e12 tries (the probe note's 8.9e12); D=56: 1.43e14; D=64: 3.67e16. A uniform-closing
shortcut (H_N / M = 1.83e-3) is 8% too low.

| loss (per card) | measured | share of machine time |
|---|---|---|
| rent -> first try | 80-230 s (run 1), 95-185 s (8 of 12) or **600-785 s (4 of 12)** (run 5); one never (20 min) | at D=52 (35-40 min run): 5-15%; at D=56 (7 h): 0.5-2% |
| in-process non-kernel per task | 10.0 s / 7.9 s (7.5 s once the tune is cached) | 1.4% / 0.7% at 12 / 18 min tasks |
| outside-process per task | 13.0 s / 9.8 s | 1.8% / 0.9% |
| hand-off gap per task | 14.4 s / 17.5 s | 1.9% / 1.6% |
| launch granularity | launches are 0.4996-0.4998 s of kernel each; a switch lands on a launch boundary | at most 0.25 s mean per 30 s epoch = **0.8%** if an epoch edge cuts a launch (E); 0 if the last launch of an epoch is sized to the edge |
| epoch switch itself | `pow_all` restarts every chain: about 55 modmults x 131,072 chains at 0.46 G/s = 16 ms (E) | 0.05% |
| clock error | R2 `Date` has 1 s resolution; 21 of 22 hosts within +/-0.8 s of R2, one 234 s off | up to 1-3% of an epoch if not corrected; 100% for that host if not corrected |
| slowest card | m09 -15% (run 1); 5080 -12% | already inside the fleet rate |
| in-task rate vs kernel rate | -1.3% | included in "in-process" |

Utilisation as a function of task size (idle 37.4 s run 1 / 35.1 s run 5 per task, a10.py):

| `work` | 4080 task length | utilisation 4080 | 5080 task length | utilisation 5080 |
|---|---|---|---|---|
| 2^38 | 11.7 min | 0.950 | 9.1 min | 0.940 |
| 2^39 | 23.5 min | 0.974 | 18.2 min | 0.969 |
| 2^40 | 47.0 min | 0.987 | 36.4 min | 0.984 |
| 2^41 | 94 min | 0.993 | 73 min | 0.992 |

In rotate mode matches are delivered live, so a task cut off at the goal wastes only its
unverified result, not its tries. The only cost of a long task is a thinner verifier sample (fewer
tasks verified) and a dead machine losing the rest of one task's verification.

## 6b. Recommended rotate-run configuration, with prediction

Choices: **card** Vast RTX 5080 (30% faster per card, $0.144 per 10^12 tries against $0.186 for the 4080;
13-18 offers listed at once against 2-5 for the 4080, which capped run 1 at 10 cards); **`work`**
2^39 for D=52 (a card finishes one task of about 18 min in a 30-40 min run, 97% utilisation),
2^40 for D=56 (36 min, 98.4%); **`task_timeout_s`** 2.5x the task length; **boot allowance** 420 s
and rent 15-20% more cards than wanted (see ranking); **machine count** 12 for the POC.

Prediction (E, a12.py): rates are the measured kernel rates (4080 0.390, 5080 0.503) times the
utilisation above and 0.99 for epoch edges; prices are the measured fleet means (4080 $0.248/h,
5080 $0.2525/h; the 30-card case $0.30/h because the book is deeper); boot from 2 to 12 minutes per
card (the measured range, run-5 style = high end), teardown billed 1-6 minutes, tries and rate +/-5%.
"T total" includes boot. $ = cards x price x (T + teardown), no 10-minute ledger tail (add about
$0.01-0.02 per card for the ledger reserve).

| Run | cards, card | search time at full rate | T total, low / mid / high | $ low / mid / high | $ per 10^12 tries |
|---|---|---|---|---|---|
| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h | 1.40 / **1.71** / 2.38 | 0.15 |
| D=52 x12 | 12 x 4080 Vast | 0.55 h | 0.54 / **0.62** / 0.75 h | 1.66 / **1.99** / 2.54 | 0.18 |
| D=52 x30 | 30 x 5080 mix | 0.17 h | 0.23 / **0.31** / 0.44 h | 2.18 / **3.20** / 4.89 | 0.17 |
| D=56 x12 | 12 x 5080 Vast | 6.77 h | 6.29 / **6.85** / 7.83 h | 19.1 / **20.9** / 24.0 | 0.14 |
| D=56 x12 | 12 x 4080 Vast | 8.70 h | 8.06 / **8.77** / 9.95 h | 24.0 / **26.2** / 29.9 | 0.18 |
| D=56 x12 | 12 x 5080 RunPod at $0.39, probe rate 0.561 | 6.07 h | 5.65 / 6.15 / 7.01 h | 26.5 / 29.0 / 33.3 | 0.20 |
| D=56 x12 | 12 x 4080 Salad at $0.163 (if its boot works) | 8.70 h | 8.11 / 8.83 / 10.06 h | 15.9 / 17.4 / 19.9 | 0.12 |
| D=52 x12 | 12 x 4080 Salad at $0.163 | 0.55 h | 0.59 / 0.68 / 0.87 h | 1.19 / 1.44 / 1.90 | 0.12 |
| D=56 x12 | 12 x 5080 Vast with a CGBN kernel (+45%, E) | 4.67 h | 4.35 / 4.75 / 5.46 h | 13.2 / 14.6 / 16.9 | 0.10 |

Reading it:
- Against chain mode: D=52 goes from about 2.2 h and $5 (run 1, 10 cards) to about 0.5-0.6 h and
  $1.7-2.0 (3.5-4x faster, 60% cheaper): all of the chain run is round trips (5.1 s x 1,024), none
  of it is left. D=56 goes from about 8.5 h (chain, measured rate) to about 6.9 h (-19%) and from
  about $26 to $21: the round trips were 1.7 h of it.
- D=52 is boot-bound: search takes 26-33 minutes, the late hosts decide the end. Thirty cards
  shorten it from 31 to 19 minutes (mid) but cost more ($3.2 against $1.7) because each card pays
  boot and teardown (about $0.08 per card) for 10 minutes of work. **At D=52, 12 cards is right.**
- D=56: cost is almost independent of the card count (tries x $/try); the count only buys time.
  12 cards: 6.9 h. 24 cards would be about 3.6 h for about $21.5.
- Budgets: D=52 $10 is generous (use $5); D=56 $35 holds at the high case ($24) with a margin of 1.5x.
- D=64 for scale (E): 3.67e16 tries is 1,700 card-hours on 5080s = **$5,250 regardless of card
  count** (about $3,600 with the kernel +45%); 12 cards would need 144 days, 500 cards 3.5 days. At
  that size boot, hand-off, teardown and epochs are all under 1% and only $ per try matters:
  kernel, card price, the number of keys (tries scale as 1 / mean group size; the number of groups
  only enters through H_N), and reliability of long unattended machine-days.

## 6c. Optimisations for rotate mode, ranked by gain per effort

| # | Change | Gain (E unless noted) | Effort |
|---|---|---|---|
| 1 | **Give the task the R2 clock offset** (the worker already has `clock_offset_s`; pass it as an env var or file and compute the epoch from `time.time() + offset`), and have the rotate task refuse to start if the offset is over a few seconds. Correctness, not speed | without it 1 of 22 hosts seen (234 s off) wastes 100% of its tries | small |
| 2 | **Short boot allowance (about 420 s) and over-rent 15-20%.** Fast hosts are ready in 60-210 s; run 5's slow ones took 584-764 s and one never. A machine that joins late costs nothing in rotate mode (no state to catch up) | D=52: recovers 10-20 of the 40-minute run (up to 25%); D=56: 1-2% | parameters only (`boot_allowance_s`, `--machines`) |
| 3 | **Pick Vast RTX 5080 over 4080** | -21% time and -22% $ at the same count; avoids the 4080's 10-card ceiling | none |
| 4 | **Bigger tasks**: `work` 2^39 (D=52) and 2^40 (D=56) | +2.4% / +3.7% throughput (0.950 -> 0.974 / 0.987 on the 4080) | none (an argument) |
| 5 | **Align each epoch's last launch to the epoch edge** (size it from the remaining time) | +0.8% (0.25 s mean per 30 s), and no match straddling an edge | small |
| 6 | **Instrument the hand-off and startup**: log a wall-clock `first_launch_at` and the sum of host time between launches in `gpu.json`, and timestamps for assignment-seen, archive-uploaded, verified, assigned in the loop | turns the unexplained 10 + 13 + 14 s into parts; no speed by itself | small |
| 7 | Assign on the first heartbeat instead of the 30 s tick | 15 s mean per card, 0.7% of a D=52 run | small-medium |
| 8 | Cut the hand-off gap (median 12.6 s against a designed 7 s) | 0.7% at 2^39 tasks, 1% at 2^38; under 0.4% at 2^40 | medium; skip once tasks are big |
| 9 | Overlap the next task's process start with the previous result (warm worker) | up to the 10 + 13 s in-process and outside-process pieces, 1.2% at 2^39 | medium-high; skip once tasks are big |
| 10 | Host quality: a rate/price check after a card's first task (m09 -15%; run 5 $/try spans 0.11 to 0.17 by price) | 1-3% of cost at D=56; nothing at D=52 | medium |
| 11 | **CGBN TPI=4 multiply** (probe note proposal 1) | **-31% time and $ at D>=56** (6.85 -> 4.75 h, $21 -> $14.6); the only lever on D=64 | 2-4 days, medium risk |
| 12 | Salad 4080 at $0.163 once its boot bug is fixed | $0.122 per 10^12 tries, -15% against Vast 5080 but 30% slower per card, so more cards and more boot risk; worth it at D>=56 only | not ours to fix |

The cheap block (1-5) changes nothing in the hit path and together is worth about 25% of a D=52 run
and 4-6% of a D=56 run, plus the one correctness item. After it, D>=56 is kernel-bound.
