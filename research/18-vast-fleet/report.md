# Vast fleet evaluation: does `--optimize` beat a fixed fleet of the cheapest card?

The final report of the Vast adaptive-parallel build (Task 11, Part B), written 2026-12-19 from
files only: no Vast call, no rental. The feature is `lab sweep --embarrassingly-parallel`, which
rents a fleet of Vast GPUs under a hard budget and hands them a fixed list of tasks, and its
`--optimize` mode, which chooses and changes the fleet live. The harness's full tables are in
[`eval/summary.md`](eval/summary.md) (from `fleet_eval.py report --write`). Each pair's detail is
in its notes: [pair 1](eval/pair-1/notes.md), [pair 2](eval/pair-2/notes.md) and
[pair 3](eval/pair-3/notes.md). The protocol, fixed before the first pair, is
[`eval-protocol.md`](eval-protocol.md).

## The answer in one paragraph

**On time, yes; on cost, about a draw.** In all three pairs (same 95 tasks, same $8 budget) the
optimised fleet finished first: in 32.8, 31.5 and 46.0 minutes against the fixed fleet's 12.3,
9.0 and 5.2 hours, so 22.5x, 17.0x and 6.7x faster (median 17.0x). Most of that gap comes from
the market, not the card: the fixed rule picked the cheapest card per hour, the Titan Xp, whose
cheapest listing was a ghost that Vast refused for over 38 hours, and only 3-4 Titan Xp offers
were listed against the 20 machines the rule asked for, so the fixed fleet ran on 2-11 machines.
A full 20-machine Titan Xp fleet would have needed about 2.5-2.7 hours (an estimate), which puts
the optimiser's speed advantage over that card at roughly 3.3x-5x. Per unit of work the two arms
were close and the sign flipped: by the lab's own conservative ledger the fixed fleet was 10 %
cheaper per Gmodmult in pair 1, 4 % dearer in pair 2 and 30 % cheaper in pair 3, while on
Vast's actual bill the optimiser was 19 % and 26 % cheaper in pairs 1-2 and 7 % dearer in pair 3.
Pair 3 shows the optimiser's main weakness: its opening tried four models picked by price
position, none of them the RTX 4080 class that carried pairs 1-2, so it ran on slower cards. With
n = 3 and a market that moved between pairs, the data supports this: `--optimize` reliably
finishes a fixed list of work several times sooner for about the same money, but it does not
reliably make the work cheaper. All 570 evaluation tasks were verified, no run went past its
budget, and no rental was left behind. After the evaluation, a follow-up (Task 15) taught the
optimiser to remember each card's measured speed across runs and use it to choose which cards to
try first. Its one validation run, outside the protocol, was the fastest optimised run measured:
27.5 minutes, at pairs 1-2's cost per unit (its own section, before section 4).

## Terms used

- **modmult**: one 2048-bit modular multiplication, the benchmark's unit of work. **Gmodmult** =
  10^9 modmults. Rates are in **Gmodmult/s**. Costs are in **µ$ per Gmodmult** (millionths of a
  dollar): 201 µ$ = $0.000201 per Gmodmult = $0.201 per 10^12 modmults, the kernel race's unit.
- **The workload**: 95 tasks of 2^37 modmults each (65,536 independent chains of 2^21 steps),
  13,057 Gmodmult in all. Every result is checked twice: the box checks 16 chains, and the laptop
  checks 64 chains, picked by a hash of all the results, against Python's `pow()`.
- **Kernel rate** is the GPU kernel alone. **End-to-end rate** is the whole task, transfers and
  checks included. Per model, the two medians were within 1-3 %.
- **T**: time from the run's start to its last verified task. The protocol compares the arms on T.
- **Recorded spend**: the lab's own figure, on which the budget cap is enforced. It is billed $/h
  x each machine's life as the loop counts it, plus a **10-minute reserve** per machine for Vast's
  billing tail (Vast keeps billing for a few minutes after a delete). It excludes bandwidth.
- **Billed**: what Vast's charges API says it charged (GPU + disk + bandwidth), read once the
  figure had settled.
- **Budget-bound / cap-bound**: which limit binds.
  - Budget-bound: the money runs out first, so the optimiser ranks offers by $ per modmult.
  - Cap-bound: the 20-machine limit binds first, so it ranks them by speed, to finish sooner.
- **Baseline rule** (the "fixed fleet"): N machines of the cheapest-per-hour single-GPU model on
  offer at launch, with N = min(20, floor(B / ($/h x T_opt))). At B = $8 the 20 cap always binds.
- **Opening spread / warm start**: the optimiser's first tick. It rents one machine each of a few
  models spaced across the price range, to measure them, plus extra machines of the cheapest
  model, so it never starts slower than the fixed fleet.
- **Hold, backup, superseded, tail**: the end-of-run rules (Task 13).
  - Hold: release a slow idle machine and keep its next task for a faster one.
  - Backup: run a second attempt of a slow running task on a fast idle machine. The attempt that
    loses is superseded.
  - Tail: from the moment the last task is first handed out to the run's end.
- **Dead launch**: a rental that never became ready. **Ghost offer**: one that stays listed but
  that Vast refuses to rent.

**Code versions.**
- All three pairs and the supplementary run ran commit `0c14bbc` (Task 14 merged).
- The final review's fix wave (`599f101..7241d32`: I-A to I-D plus 20 minor fixes) was merged
  afterwards as `c8d79b6`. This report and `eval/summary.md` were generated on `c8d79b6`.
- The wave changes nothing in these numbers. The regenerated ratios equal the ones each pair
  agent computed on `0c14bbc`, and I-C (VOID pairs) only applies to void pairs, of which there
  were none.

## 1. The answer

### What the protocol measured

| | pair 1 | pair 2 | pair 3 |
|---|---|---|---|
| run ids (optimised / baseline) | `…093056-67a054` / `…100457-23c636` | `…231551-0cebbf` / `…234850-a65748` | `…094536-6648cb` / `…103300-804bc6` |
| tasks verified | 95 / 95 both | 95 / 95 both | 95 / 95 both |
| **T, optimised** | **1,969 s (32.8 min)** | **1,892 s (31.5 min)** | **2,763 s (46.0 min)** |
| **T, baseline** | **44,330 s (12.31 h)** | **32,229 s (8.95 h)** | **18,585 s (5.16 h)** |
| **time ratio** (baseline / optimised) | **22.51** | **17.04** | **6.73** |
| spend recorded, opt / base | $2.6260 / $2.3654 | $2.3108 / $2.4065 | $3.4078 / $2.3906 |
| spend billed, opt / base | $1.886 / $2.334 | $1.720 / $2.336 | $2.464 / $2.308 |
| µ$ per Gmodmult recorded, opt / base | 201 / 181 | 177 / 184 | 261 / 183 |
| **$ per Gmodmult ratio, recorded** | **0.90** | **1.04** | **0.70** |
| µ$ per Gmodmult billed, opt / base | 144 / 179 | 132 / 179 | 189 / 177 |
| $ per Gmodmult ratio, billed (not a protocol measure) | 1.24 | 1.36 | 0.94 |
| fleet rate (Gmodmult / T), opt / base | 6.63 / 0.295 | 6.90 / 0.405 | 4.73 / 0.703 |
| machines created, opt / base | 21 / 4 | 21 / 7 | 27 / 11 |
| winner (protocol: faster, both complete) | optimised | optimised | optimised |

How to read the table:
- Ratios are baseline / optimised, so > 1 means the optimiser did better.
- T, the recorded figures and the protocol's ratios are from [`eval/summary.md`](eval/summary.md).
- Billed figures are Vast's charges as each pair agent read them (pair notes, "Spend"). The billed
  ratio is my arithmetic on them.

**Spread (n = 3; all pairs complete, none void):**
- time ratio 6.73 / 17.04 / 22.51 (median 17.04);
- recorded $ per Gmodmult ratio 0.70 / 0.90 / 1.04 (median 0.90);
- billed ratio 0.94 / 1.24 / 1.36 (median 1.24);
- winners: optimised 3, baseline 0.

Three pairs show the spread. They cannot support a significance claim, and this report makes
none.

### What it means

**1. The time ratios mostly measure a thin market for the cheapest card, not that card at
N = 20.** In every pair the rule chose 20 Titan Xps at $0.0456/h (pair notes, "What the fixed
fleet actually got"):
- **The $0.0456 offer was a ghost.** Offer 65800998 was refused with 410 Gone nine times across
  eight runs, from 01:14 on 12-18 to 10:33 on 12-19, and was still listed at 15:11 on 12-19.
  Every real Titan Xp billed $0.0483/h.
- **Only 3-4 Titan Xp offers were listed against N = 20.** The fixed fleet ran on 2-4 machines in
  pair 1, 2-7 in pair 2 and 3-11 in pair 3.
- **Many "Titan Xp" rentals were TITAN X (Pascal) cards** by the driver's device name: 3 of 4,
  4 of 7 and 4 of 11. Both cards ran at the same speed here, 0.073-0.083 Gmodmult/s per host.

The naive cheapest-per-hour rule met a market that could not supply it. A user applying the rule
would hit the same wall. It is not, though, the cheapest card's speed at full strength.

**2. Estimate (clearly labelled): a full 20-machine Titan Xp fleet.**
- One task is 2^37 modmults = 137.4 Gmodmult. The baseline Titan Xps ran at a median 0.076
  Gmodmult/s, and 0.073 on the slowest host. A task therefore takes 137.4 / 0.076 = 1,808 s
  (30.1 min), or 1,883 s on the slowest host.
- 95 tasks / 20 machines = 4.75, so the last machines run 5 tasks in a row:
  - 5 x 1,808 = **9,042 s**;
  - 5 x 1,883 + 210 s of boot (pair 2's baseline median) = **9,624 s**;
  - so **about 2.5-2.7 h**.
- Against each optimised T, that gives these time ratios:
  - pair 1: 9,042-9,624 / 1,969 = **4.6-4.9x**;
  - pair 2: / 1,892 = **4.8-5.1x**;
  - pair 3: / 2,763 = **3.3-3.5x**.
- Its spend would be close to what the baselines spent: about 48.7 machine-hours (95 x 1,808 s,
  plus 20 boots) x $0.0483 = $2.35, plus 20 reserves of 10 min = $0.16, so about $2.5 recorded.
  The measured baselines spent $2.37-2.41.
- It ignores idle gaps (about a minute in all) and assumes 20 rentable Titan Xps, which the
  market never had. Pair 1's notes reach the same ~2.5 h.

**3. $ per Gmodmult is the cleaner measure of the optimiser's choices, and it shows no reliable
gain.** It does not depend on fleet size.
- By the protocol's recorded measure, the baseline was cheaper in two pairs of three (median
  ratio 0.90).
- By Vast's bill, the optimiser was cheaper in two of three (median 1.24).
- They disagree because the lab's ledger charges every machine a 10-minute reserve and prices its
  boot at the full hourly rate. The optimised fleets ran 21-27 short-lived machines, so that
  conservatism costs them $0.70-0.90 a run; the baseline's 4-11 long-lived machines barely feel
  it (section 4).
- Neither measure shows a consistent saving.

**4. At B = $8 the optimiser was always cap-bound.** After the opening tick, every decision in all
three runs was taken with the 20-machine cap binding, not the money; the highest committed figure
was $4.34 of $8. So it ranked offers by speed, as designed. Finishing sooner was its objective in
these runs, and it did that; a cheaper unit price never was.

**5. The biases the protocol named in advance showed up:**
- **Supply:** reported, not corrected (above).
- **Order:** the optimised run always went first. Its warm start rented the cheap Titan Xps the
  baseline would want, then released them minutes before the baseline began, which rented them:
  1 host in pair 1, 2 in pair 2 and 7 of 11 in pair 3. This helped the baseline get machines.
- **Market drift:** pairs 1-2's optimised runs found the RTX 4080 class at $0.16-0.25/h, and
  pair 3's opening never sampled it (section 3).
- **n = 3.**

## 2. Rates achieved

**Answer.** The same work was measured on 20 GPU models, from 0.074 Gmodmult/s (GTX 1080 Ti) to
0.71 (RTX 4080 SUPER) in the fleet, and 1.20 on an RTX 5090 in the kernel race.
- **Cheapest per hour is not cheapest per unit of work.** At their machine price:
  - Pascal cards at $0.048-0.068/h cost 164-256 µ$ per Gmodmult;
  - the best mid-range Ada and Blackwell cards (RTX 4070S, 4070, 5060 Ti, 5070) at
    $0.09-0.13/h cost 61-80 µ$;
  - the RTX 4080 class cost 88-98 µ$, at about 9x a Titan Xp's speed.
- **All-in cost is 1.3-2.4x the machine price** for most models in the optimised fleets: boot,
  the reserve, idle gaps, the tail and exploration. For the baseline's 12-hour Titan Xps it is
  1.04x.
- **CGBN beat our own kernel on every card,** by 26-46 % at the evaluation's batch size.

### Per GPU model

Rates are medians over a model's verified tasks. The two cost columns:
- "at that $/h" is the machine price of the work: median billed $/h / (end-to-end rate x 3600);
- "all-in recorded" is the model's recorded spend over its verified work, everything included.

| GPU model (arch) | where measured | machines / tasks | kernel Gmodmult/s | end-to-end Gmodmult/s | billed $/h, median (range) | µ$ per Gmodmult at that $/h | all-in recorded µ$ per Gmodmult |
|---|---|---|---|---|---|---|---|
| RTX 4080S (sm_89) | pair 2 opt | 16 / 88 | 0.713 | 0.708 | 0.225 (0.158-0.254) | 88 | 161 |
| RTX 4080 (sm_89) | pair 1 opt; supplementary | 10 / 65; 10 / 95 | 0.704; 0.684 | 0.701; 0.681 | 0.248 (0.182-0.342); 0.238 (0.208-0.342) | 98; 97 | 179; 146 |
| RTX 4070S (sm_89) | T13-live run 1 | 2 / 15 | 0.524 | 0.519 | 0.113 (0.110-0.117) | 61 | 140 |
| RTX PRO 4000 (sm_120) | pair 3 opt | 18 / 81 | 0.461 | 0.459 | 0.264 (0.201-0.339) | 160 | 266 |
| RTX 5070 (sm_120) | T9 run 1 | 2 / 16 | 0.446 | 0.445 | 0.128 | 80 | 115 |
| RTX 3090 (sm_86) | pair 3 opt | 1 / 5 | 0.447 | 0.444 | 0.169 | 106 | 224 |
| RTX 4070 (sm_89) | T9 run 2 | 3 (1 dead) / 10 | 0.418 | 0.415 | 0.110 (0.110-0.123) | 74 | 256 |
| Q RTX 6000 (sm_75) | T9 run 2 | 2 / 17 | 0.350 | 0.339 | 0.142 and 0.479 | 116 and 392 | 387 |
| RTX A5000 (sm_86) | pair 2 opt | 1 / 3 | 0.347 | 0.347 | 0.222 | 178 | 381 |
| RTX 5060 Ti (sm_120) | T13-live run 1 | 1 / 7 | 0.339 | 0.338 | 0.092 | 75 | 141 |
| RTX 3070 Ti (sm_86) | pair 1 opt | 3 / 10 | 0.324 | 0.321 | 0.195 (0.106-0.254) | 169 | 257 |
| RTX 5070 Ti (sm_120) | pair 1 opt | 6 / 20 | 0.313 | 0.312: four hosts 0.28-0.31, two 0.64 | 0.168 (0.155-0.171) | 150 (73 on a fast host) | 224 |
| Q RTX 5000 (sm_75) | T9 run 1, pairs 2-3 | 4 / 13 | 0.268-0.289 | 0.266-0.288 | 0.104-0.174 | 109-179 | 191-241 |
| RTX 4060 (sm_89) | T9 run 1 | 1 / 6 | 0.222 | 0.222 | 0.090 | 113 | 147 |
| RTX 3060 laptop (sm_86) | T9 run 2, T13-live run 2 | 11 / 35 | 0.172-0.187 | 0.171-0.187 | 0.076-0.083 (0.075-0.087) | 123 | 178-226 |
| GTX 1660 S (sm_75) | T13-live run 2 | 4 (1 did no task) / 6 | 0.133 | 0.132 | 0.062-1.478 | 130 at $0.062 | 2,210 (one $1.478/h box) |
| GTX 1080 Ti (sm_61) | T9 run 1, T13-live run 1 | 8 / 15 | 0.074-0.097 | 0.074-0.097 (hosts 0.068-0.103) | 0.068 (0.048-0.068) | 196-256 | 250-417 |
| Titan Xp (sm_61) | the three baselines | 22 / 285 | 0.076 | 0.076 | 0.048 | 177 | 183 |
| Titan Xp (sm_61) | optimise runs (T9, T13-live, pairs 1-3) | 15 / 11 | 0.081-0.082 | 0.081-0.082 | 0.048 | 166 | 250-946 |
| GTX 1070 Ti (sm_61) | T13-live run 1 | 3 / 6 | 0.082 | 0.082 | 0.048 (0.048-0.301) | 164 | 738 |
| GTX 1080 (sm_61) | T7 (fixed smoke) | 2 / 8 | 0.075-0.082 | 0.078 | 0.048 | 173 | 288 |
| RTX 5060 (sm_120) | T13-live run 2 | 1 dead launch / 0 | -- | -- | 0.088 | -- | -- |

Sources:
- evaluation rows: [`eval/summary.md`](eval/summary.md) "GPU models", the pair notes, and each
  run's `fleet_state.json` for the billed $/h;
- T7: [`smoke-fixed.md`](smoke-fixed.md);
- T9: [`smoke-optimize.md`](smoke-optimize.md) and the `fleet_eval summarize` output in its
  evidence file;
- T13-live: [`smoke-tail.md`](smoke-tail.md) and its evidence file.

The smokes ran on earlier code with the same kernel: T7 `92df69d`, T9 `a4238c3`/`cf84b62`,
T13-live `162d13a`.

What the table shows:
- **The best value at the machine price** was the RTX 4070S (61 µ$), then the RTX 4070 (74), RTX
  5060 Ti (75) and RTX 5070 (80), then the 4080 class (88-98). The 4080 class is the fastest per
  machine, which is what wins a cap-bound run. The Pascal cards cost 164-256 µ$.
- **All-in against machine price.** Short machine lives (median 26-32 min) each carry a boot, the
  10-minute reserve and a share of the tail. One bad rent shows up clearly in a model's all-in
  figure, for example:
  - 738 µ$ for a GTX 1070 Ti fleet that included one $0.301/h box;
  - 2,210 µ$ for a GTX 1660 S fleet that included one $1.478/h box.

  Both came before Task 14's price guards. A dead launch shows up the same way (RTX 4070, 256).
- **Hosts differ within one model.**
  - RTX 5070 Ti: bimodal by host, 0.28-0.31 against 0.64, a 2.3x spread on identical 70-SM cards.
  - GTX 1080 Ti: 0.068-0.103 (1.5x).
  - RTX 4080S: 0.637-0.754 (1.18x).
  - Titan Xp: 0.073-0.084 (1.14x).
  - RTX PRO 4000: 0.434-0.488 (1.12x).

  The optimiser predicts per model, so it cannot prefer a fast host.
- **One model's price varies about 2x across offers.** The RTX 4080 billed $0.182-0.342/h and the
  RTX PRO 4000 $0.201-0.339/h, both inside the 3x per-model price guard.
- **Every verified task in every run used the CGBN kernel,** on Pascal (sm_61), Turing (sm_75),
  Ampere (sm_86), Ada (sm_89) and Blackwell (sm_120), built on the box in 2-5 s. It never fell
  back to our own kernel.

### The kernel race: CGBN against our own kernel

**Answer: NVIDIA's CGBN library won on every card.** It led by 26-46 % at batch 65,536 (the
evaluation's batch) and by 7-37 % at batch 4,096. So `backend=auto` uses `gpu-cgbn`. Our own
Montgomery kernel, `gpu-own`, stays as the fallback and as an independent cross-check. Both
kernels' results were byte-identical, chain for chain, on every card
([`kernel-race.md`](kernel-race.md)).

| card (arch) | gpu-own Gmodmult/s | gpu-cgbn Gmodmult/s | CGBN lead | billed $/h | gpu-cgbn µ$ per Gmodmult |
|---|---|---|---|---|---|
| Tesla T4 (sm_75) | 0.103 | 0.150 | +46 % | 0.116 | 213 |
| RTX 3090, 1x box (sm_86) | 0.301 | 0.422 | +40 % | 0.208 | 137 |
| RTX 3090, GPU 0 of a 2x box (sm_86) | 0.340 | 0.479 | +41 % | 0.314 (half of 0.628) | 182 |
| RTX 4090 (sm_89) | 0.740 | 0.992 | +34 % | 0.616 | 173 |
| RTX 5090 (sm_120) | 0.950 | 1.200 | +26 % | 0.776 | 180 |

- Rates are kernel-only at batch 65,536, each the mean of three 60 s runs. End-to-end rates were
  within 1 %. The race cost $0.876.
- The race bought its 4090 and 5090 through SkyPilot at $0.62-0.78/h. The fleet's live market
  listed the RTX 4090 from $0.350/h (one read-only search, pair 3's notes, 10:34 on 12-19).
- **Estimate:** at $0.350/h a 4090 would cost about 98 µ$ per Gmodmult, the 4080's value at 1.4x
  its speed. This rests on one listing and the race's rate. The fleet never rented one
  (section 3).

## 3. How well the optimiser does

**Answer: well at its own goal, with one real weakness.**
- **What went well:**
  - it filled the 20-machine cap with the fastest model it had measured within 3-12 minutes;
  - its finish and spend predictions converged to within 2.6 minutes and 2 cents;
  - its tail rules cut the end-of-run wait to about 6 minutes;
  - it had no dead launches.
- **The weakness is in choosing *which* models to measure.** The opening samples four models by
  hourly-price position, and later exploration tries only the cheapest unmeasured model. In
  pair 3 that missed the RTX 4080 class entirely, and the run took 46 minutes on cards 0.65x as
  fast.

### The opening

The opening takes the cheapest model, as the fixed fleet would. It adds three more models spaced
evenly in hourly price, up to the dearest model whose first slice fits a share of 10 % of the
budget split six ways ($0.133 at B = $8). At this budget that ceiling is near $0.22/h.

| | pair 1 | pair 2 | pair 3 |
|---|---|---|---|
| cheapest model (the fixed fleet's choice) | Titan Xp ghost, refused 410 | the same | the same |
| spread, by price position | RTX 3070 Ti $0.106, RTX 5070 Ti $0.168, RTX 4080 $0.225 | Q RTX 5000 $0.104, RTX 4080S $0.158, RTX A5000 $0.222 | Q RTX 5000 $0.104, RTX 3090 $0.169, RTX PRO 4000 $0.222 |
| warm start (more of the cheapest model) | 1 Titan Xp | 2 Titan Xp | 3 Titan Xp, then 4 more on its provisional rate |
| model that carried the run | RTX 4080: 65 of 95 tasks | RTX 4080S: 88 of 95 | RTX PRO 4000: 81 of 95 |
| 20-machine cap reached | +3 min | +11 min | +12.1 min |
| exploration spend (spread machines' whole lives) | $0.328 (4.1 % of B) | $0.330 (4.1 %) | $0.413 (5.2 %) |

How pair 3 missed the 4080 class ([pair 3 notes](eval/pair-3/notes.md), "The market moved"):
- The spread's middle slot went to an RTX 3090 at $0.169/h.
- An RTX 4080S was listed from $0.170/h, 2.5 minutes after the run ended. Whether one was on
  offer at the opening is not known: the opening's listing is not logged.
- In-run exploration measures one unmeasured model at a time, cheapest per hour first, and only
  in a slot the regime rents leave free.
- From 09:57:51 the fleet was at the cap, and every freed slot went to a measured model.

So the fleet only ever chose among the four models its opening happened to sample.

### Regimes

| | pair 1 | pair 2 | pair 3 |
|---|---|---|---|
| budget-bound ticks | 1 (the opening) | 1 (the opening) | 1 (the opening) |
| cap-bound ticks | 17 | 17 | 32 |
| highest committed money | $3.74 of $8 | $2.95 of $8 | $4.34 of $8 |
| price-guard skip lines / worst rent vs the model's cheapest | 15 / 2.40x | 48 / 1.67x | 52 / 1.69x |
| value-ceiling skip lines | 0 | 0 | 0 |

The counts are of ticks that carried a decision tagged with a regime. After the opening, the
20-machine cap bound in every run, so the optimiser ranked offers by predicted speed. Two price
checks from Task 14 constrained it:
- the **value ceiling**: a cap-bound rent may cost at most 3x the planned fleet's $ per modmult.
  It never had to act;
- the **per-model price guard**: an offer may cost at most 3x its model's cheapest listed offer.
  It kept out offers priced up to 31x their model, such as an RTX 3060 at $1.878/h against
  $0.060.

### Rents, releases and upgrades

| | pair 1 | pair 2 | pair 3 |
|---|---|---|---|
| rents (refused by Vast) | 22 (1) | 23 (2) | 28 (1) |
| machines created | 21 | 21 | 27 |
| releases: end of work / held / upgrade | 18 / 2 / 0 | 19 / 0 / 1 | 19 / 5 / 2 |
| extends / destroys (all confirmed) | 19 / 21 | 19 / 21 | 31 / 27 |
| median boot / median machine life | 150 s / 28.1 min | 184 s / 26.2 min | 123 s / 32.2 min |
| dead launches | 0 | 0 | 0 |
| machines that verified no task | 2 Titan Xp ($0.058 rec., $0.036 billed) | 2 Titan Xp ($0.068, $0.050) | 1 RTX PRO 4000 ($0.094, $0.026) |

An upgrade swaps the slowest idle machine at the cap for a faster offer.
- **Pair 2:** a Q RTX 5000 for an RTX 4080S predicted 2.38x faster. The replacement ran 1.5x the
  old rate, but it was the slowest 4080S end to end: its task lost 127 s outside the kernel, cause
  not examined.
- **Pair 3, first upgrade:** a Q RTX 5000 for an RTX PRO 4000 (1.75x). The replacement verified 4
  tasks.
- **Pair 3, second upgrade:** a Titan Xp for an RTX PRO 4000 (5.41x). The replacement booted for
  722 s against a 123 s median, was ready only after the queue had emptied, and did nothing.

**No end-of-work release lost a task.** No machine was released as "no task is pending" while a
task it had tried was still unverified (final review I-A). Pairs 2-3's agents checked this, and I
ran the same check on pair 1's files: 0 of 18.

### The tail rules

| | pair 1 | pair 2 | pair 3 |
|---|---|---|---|
| held releases (most tasks held at once) | 2 (23) | 0 | 5 (29) |
| backups: won / lost to the original | 1 / 0 | 2 / 1 | 0 / 1 |
| tail, optimised | 387 s | 335 s | 358 s |
| tail, fixed fleet (same measure) | 1,758 s | 1,722 s | 1,852 s |

- **The tail is about 6 minutes in every pair.** Before the tail rules, T9's two runs had 639 and
  761 s: the last 10 minutes ran on two GTX 1080 Tis while faster RTX 5070s sat released.
  T13-live's runs had 184 and 644 s. Workloads and fleets differ, so this is not a controlled
  comparison. A fixed fleet has no backups, so its tail is one Titan Xp task long (~30 min).
- **Backups won three times, all against Titan Xps:**
  - pair 1: a backup on an RTX 4080 beat a Titan Xp predicted to end 769 s later;
  - pair 2: two backups beat two Titan Xps.
- **Backups lost twice,** at a few minutes of one fast machine each:
  - pair 2's s65: the original, on a 4080S, was 152 s late and still finished first;
  - pair 3's s71: the loop overestimated a Titan Xp's remaining time by 400 s.
- **Holds:** pair 3 released its five Titan Xps at 10:18-10:20, with up to 29 tasks held for the
  RTX PRO 4000s.

### Dead launches

There were none in the six evaluation runs: 91 machines, all ready. The build's only two were in
smokes: an RTX 4070 (T9 run 2) and an RTX 5060 (T13-live run 2). Each cost under $0.06 recorded
and next to nothing at Vast, which bills a loading instance for its disk only.

### Prediction accuracy

**Provisional against verified rates.** A provisional rate is one machine's reading of its own
task in progress, discounted to 0.8x until a task verifies.
- Rents on a provisional rate predicted **0.74-0.86 of the model's verified median**, so the raw
  in-task readings were within **0.93-1.08x** of the truth.
- Rents on a measured rate predicted 0.92-0.97 of the verified median.
- The in-task reading used to run up to 1.6x high; that bug was fixed in `ebbc5aa` before the
  evaluation.
- These are my arithmetic: each rent decision's `predicted_cps` (in each run's
  `fleet_decisions.jsonl`) against `eval/summary.md`'s verified medians.

**Finish time.** The first predictions, at +2-3 min, were 5.6-9.8x too long, because only slow or
unmeasured models had rates then. The last were within 2.6 minutes.

| | pair 1 | pair 2 | pair 3 |
|---|---|---|---|
| first prediction | +2 min: 184 min | +3 min: 210 min | +3 min: 453 min |
| last prediction | +22 min: 30.2 min (-158 s) | +17 min: 30.2 min (-80 s) | +35 min: 44.7 min (-78 s) |
| actual T | 32.8 min | 31.5 min | 46.0 min |

**Spend.** The first projections were $0.77-0.96 low. The last were within $0.004, $0.008 and
$0.019 of the final spend.

### Where it lost time or money, and why

1. **Pair 3's opening missed the fast models.** This was the largest loss, and it is a weakness of
   the opening rule.
   - The fleet ran on RTX PRO 4000s (0.46 Gmodmult/s at $0.20-0.34/h) while RTX 4080S offers
     (0.71 in pair 2) were listed from $0.170/h.
   - T was 46.0 min against 31.5-32.8 in pairs 1-2.
   - It cost 261 µ$ per Gmodmult recorded against 177-201. The baseline was 30 % cheaper, so the
     optimised run cost 1.43x the baseline per unit.
   - The opening picks models by price position, and exploration tries only the cheapest
     unmeasured model, so what the optimiser can learn is bounded by the four models it happens
     to sample.
   - A follow-up, Task 15, now remembers measured rates across runs to choose which models to
     try first. Its one validation run is in "After the evaluation: cross-run priors (Task 15)"
     below.
2. **Dearer fast cards are never tried at this budget.** The spread's ceiling (~$0.22/h at
   B = $8) keeps out the RTX 4090 and 5090. In a cap-bound run speed per slot is what counts, and
   a 4090 at $0.350/h would have been about 1.4x a 4080 at similar value (section 2's estimate,
   not measured here).
3. **The warm start's Titan Xps.**
   - In pairs 1-2, two Titan Xps per run verified nothing, because faster backups finished their
     tasks first: $0.058 and $0.068 recorded, $0.036 and $0.050 at Vast.
   - In pair 3, seven Titan Xps did 7 of 95 tasks at 250 µ$ and held cap slots for the first ~30
     minutes.
   - The warm start is there so that optimise never starts slower than the fixed fleet. At a
     binding cap, though, a Titan Xp slot is worth about 1/9 of a 4080 slot.
4. **An upgrade that bought nothing** (pair 3: $0.094 recorded, $0.026 at Vast). The rule checks
   "work left > 2 x median boot + one task", and a 722 s boot is invisible to a median.
5. **Two lost backups (above), and a slow ramp in pair 2.** The fleet held 13 machines for 7
   minutes while a rule that spreads early rents across models waited on an RTX A5000's
   11-minute boot. It still finished in 31.5 minutes.
6. **The ledger's conservatism, not real money.** Each of the 21-27 machines carries the
   10-minute reserve: $0.707, $0.696 and $0.896 of the optimised runs' recorded spend (26-30 %).
   That is why the optimiser looks dearer on the recorded measure than on Vast's bill
   (section 4).

## Against a fixed fleet chosen with hindsight (supplementary, outside the protocol)

**Answer: a fixed RTX 4080 fleet was slower than the optimiser but cheaper per unit.** The model
was chosen because pair 1's optimised run had measured the 4080 as its best value. The run is
n = 1, chosen with hindsight and capped by supply, so it is reported here and never mixed into
the pair statistics. Detail: [`eval-extra/informed-fixed-1/notes.md`](eval-extra/informed-fixed-1/notes.md).

| | informed fixed (RTX 4080) | pair 1 optimised | fixed / optimised |
|---|---|---|---|
| run | `20261218-101530-149b98` | `20261218-093056-67a054` | |
| tasks verified | 95 / 95 | 95 / 95 | |
| T | 2,518 s (41.97 min) | 1,969 s (32.8 min) | 1.28x slower |
| spend recorded / billed | $1.9065 / $1.486 | $2.6260 / $1.886 | 0.73x / 0.79x |
| µ$ per Gmodmult recorded / billed | 146 / 114 | 201 / 144 | 0.73x / 0.79x |
| peak live (creates, refused) | 10 (14, 4) | 20 (22, 1) | |

- **Sizing.** The rule with the model fixed gave floor(8 / ($0.18167/h x 0.547 h)) = 80, capped
  at 20.
- **Supply capped it at 10 live.** Only 7 RTX 4080 offers passed the filters, and Vast refused 4
  creates with a bare 400. All four of those offers had been rented by pair 1's optimised run that
  morning.
- **Fixed mode has no price ceiling within its model.** As supply thinned it paid up to
  $0.3417/h, 1.88x the sizing price.
- **Limits.**
  - n = 1.
  - The model came from the optimised run's own measurement, which a user choosing in advance
    would not have.
  - It started 11 minutes after that run ended, in a different market.
  - Supply, not the rule, set its size.
- **What it suggests.** A well-chosen single model on fewer machines was 21-27 % cheaper per
  unit. The optimiser took 22 % less time by mixing models to reach 20 machines, and paid for
  exploration. Like pair 3, this points at model choice as the next gain.

## After the evaluation: cross-run priors (Task 15) (supplementary, outside the protocol)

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

## 4. Cost accounting against Vast's bill

**Answer: the lab's recorded spend was above Vast's bill in every fleet run.**
- It was 1.01-1.04x for the long-lived baselines and the tiny T7 smoke, and 1.16-2.08x for the
  other fleets.
- Most of the gap is the 10-minute billing-tail reserve. Without it, the three optimised runs'
  recorded spend is within -6 % to +2 % of the bill.
- **The hard cap held: no run went past its budget.**

| run | budget | recorded | billed | recorded / billed | real billing tail per machine |
|---|---|---|---|---|---|
| T7 fixed smoke | $3 | $0.0396 | $0.038 | 1.04 | 1 and 366 s (reserve then 300 s) |
| T9 run 1 | $6 | $0.9758 | $0.842 | 1.16 | 3 to 278 s |
| T9 run 2 | $5 | $0.8335 | $0.590 | 1.41 | 12 to 269 s |
| T13-live run 1 | $4 | $0.6307 | $0.444 | 1.42 | 42 to 261 s |
| T13-live run 2 | $3 | $1.4091 | $0.679 | 2.08 | -18 to 251 s |
| pair 1 optimised | $8 | $2.6260 | $1.886 | 1.39 | -46 to +225 s |
| pair 1 baseline | $8 | $2.3654 | $2.334 | 1.01 | -160 to +103 s |
| supplementary | $8 | $1.9065 | $1.486 | 1.28 | -209 to +205 s |
| pair 2 optimised | $8 | $2.3108 | $1.720 | 1.34 | -58 to +354 s |
| pair 2 baseline | $8 | $2.4065 | $2.336 | 1.03 | -97 to +196 s |
| pair 3 optimised | $8 | $3.4078 | $2.464 | 1.38 | -84 to +250 s |
| pair 3 baseline | $8 | $2.3906 | $2.308 | 1.04 | -264 to +239 s |
| **all fleet runs** | | **$21.30** | **$17.13** | **1.24** | |

"Real billing tail" is Vast's billed disk hours minus the lab's life for that machine. The sources
are the pair notes, the supplementary notes and the smoke write-ups ("Spend" in each).

Why recorded is higher:
1. **The 10-minute reserve per machine** (ruling R37).
   - Vast's real tails ran from -264 to +366 s. A negative tail means Vast billed less disk time
     than the lab counted.
   - Since the reserve went from 5 to 10 minutes, every one of 144 machines (T9, T13-live, the
     pairs and the supplementary run) stayed inside it. The worst was +354 s.
   - The reserve is $0.70-0.90 of each optimised run's recorded spend, but $0.03-0.09 of a
     baseline's.
2. **Boot is billed as disk only.** Vast charges a loading instance for its disk alone, while the
   lab prices the whole boot at the full rate.
   - Example: pair 3's RTX 3090 booted for 997 s and billed 0.544 GPU-hours against 0.786
     disk-hours.
   - A dead launch costs the lab its whole boot window and Vast almost nothing (T9: $0.0559
     against $0.006).
3. **R39's 1.10x.** Until a listing shows a machine's billed price, the lab commits money at the
   offer's price x 1.10. A listing shows it within about one tick, so this lifts the *committed*
   figure briefly and the *final* spend not at all.
   - All 101 machines of the evaluation and the supplementary run had a billed price by their
     end.
   - One billed above its offer ($0.2544 against $0.2467/h), and the lab used the billed price.
4. **The loop counts each life slightly long,** from just before the create to the tick that
   confirms the machine gone: 41-50 s per machine in T7.
5. **In the other direction, bandwidth:** Vast bills it and the lab does not count it. Offers are
   filtered to at most $0.02/GB each way, so it stayed small: download $0.004-0.038 per evaluation
   run, upload $0.000.

**The hard cap's record.**
- Every fleet run ended with `over_budget: false`.
- The highest committed figure was $4.34 of $8 (pair 3 optimised) in the evaluation, and $1.83 of
  $3 (T13-live run 2) in the smokes.
- **One machine's real tail exceeded its reserve:** T7's m01, at 366 s against the then 300 s,
  which cost $0.0002 for that machine. The run's total still covered it. It is why the reserve
  became 600 s (`5ee5b70`).
- **Teardown:** every machine of every fleet run was ended by a confirmed by-id destroy. The
  survivor check after each pair found none of ours left.
- **The other experiment's four rentals were never touched.** They ended with their own jobs
  during pair 3.

## 5. Bugs found and fixed during the build

One line per bug, with its fix commit. The review rounds are in the build's ledger
(`.superpowers/sdd/2026-12-17-vast-adaptive-parallel/progress.md`, git-ignored). Every decision
taken without asking is copied verbatim to [`rulings.md`](rulings.md).

**Found by paid runs or the spike:**
- **The Vast `poweroff` backstop did nothing.** The SkyPilot path's on-box lifetime bound ran
  `poweroff`, and on the measured Vast box there was no systemd and no `CAP_SYS_BOOT`, so the
  rental kept billing.
  - It now DELETEs the instance through Vast's per-instance API, live-verified: the rental was
    gone 45 s after arming (`e1545cc`, docs `28ead5a`).
  - Since `dc1046c` it reads Vast's answer.
  - The skill and CLAUDE.md were corrected in `4b6cb98`.
- **Workdir provenance.** SkyPilot uploaded the live work tree at launch, not the submit-time
  snapshot. A race job ran 4 tests, added during its 13-minute provisioning, that its recorded
  diff lacks (`024e5a2`, `3f7232f`).
- **The billing tail overran its reserve.** In T7, Vast billed one machine 366 s past its delete
  against a 300 s reserve; the reserve is now 600 s (`5ee5b70`).
- **The verifier could not import a module beside it,** so T7's loop would have refused to start
  (`92df69d`).
- **`lab status` showed no money for a fleet run,** so T7's abort rule could never fire
  (`99834e9`).
- **Serial R2.** A tick's R2 calls ran one after another, taking ~21 s of every 30 s tick at 8
  machines and stalling the hand-off. They now run 8 at once (`23d12a7`).
- **The hand-off: a hand-off tick never weighed an upgrade** of the machine it freed (`cf84b62`).
- **The 1.6x provisional rate.** The worker dated the earliest metric line of each read at the
  read, so in-task rates read up to 1.6x high, and a $0.479/h card was chosen over a faster
  $0.110/h one (`ebbc5aa`).
- **The tail.** Runs spent their last 10-11 minutes on the slowest machines while fast ones sat
  released. Task 13 added the hand-out by predicted end, holds, money-gated backups and
  supersede (`918dd7b`, `64f2328`, `c802171`, `7886d85`).
- **Task 14, from T13-live's findings:**
  - a cap-bound rent took a GTX 1660 S at $1.478/h, 23x its model's price, which was 52 % of the
    run's recorded spend. Fixed by the value ceiling (`5eaf776`) and the per-model price guard
    (`16cb555`; `a7974a2` makes sure it can never shut a run out);
  - a refused offer was retried. Now it is never chosen again in the run (`c067cd2`), and a 429
    rate limit is not memoised as a refusal (`2306944`);
  - the median boot counted only finished boots; the boot estimate now counts machines still
    booting (`dd8e28a`);
  - a backup went to the first idle machine; backups are now placed by earliest finish
    (`5eaf776`).

**Found in review or design, before they cost money:**
- **The paging bug.** The listing sent its page token under the wrong name, and Vast served page
  one again, so the listing never got past page 1. It now pages with `after_token`, and a partial
  listing raises instead of reading as "the machine is gone" (`10008b8`).
- **The Vast key leaked into the loop log.** vastai-sdk puts the account key in the URL's query
  string, and a `requests` connection error quoted the URL without its scheme, which escaped the
  scrub. The key could have reached `fleet_loop.log` and `lab logs`. Every log line and error text
  is now redacted (`881ee9b`, `1919a14`). This was caught before the first paid fleet run.
- **Bandwidth was excluded from spend.** Each task uploaded ~19 MB gzipped (~2.7 GB for a
  140-task run) at the host's upload price, which no filter bounded and the ledger did not count.
  Results are now commit-then-sample, 33 MB down to 34 KB (`01c9804`, `f0c6eb1`), and offers are
  capped at $0.02/GB each way (`10008b8`).
- **The idle gap.** T7 measured 21 s from a result to the next task, 9 % of a 4-minute task. The
  prompt hand-off (Task 12, `3b2bf7e`..`b22dc11`) and the serial-R2 fix brought it to 17 s in T9
  and 11.5-12.5 s in T13-live.
- **The stale offer cache.** A hand-off tick could decide on offers a failed listing had left
  behind, and release a working machine with nothing to rent in its place (`d9cb253`).
- **The decision core and the worker:**
  - a failing log write killed the worker's watchdog (`dd84e71`);
  - a silent machine was extended until the budget ran out (`f55dc8d`);
  - loop gaps counted as machine silence, so healthy boxes were destroyed (`5f88493`);
  - never-ready boxes were extended, and slow boots were killed (`bf68352`, `096b41d`);
  - the last ready machine could be released (`5ee5b70`);
  - an unseen billed price was assumed equal to the offer's; it is now the offer x 1.10
    (`428c4ad`).
- **Backend and harness:**
  - dead-loop cleanup was unbounded and could race a cancel (`fbeb1f0`, `a1f7829`);
  - the harness would have resubmitted a paid run on exit 0 with unreadable output (`698218b`);
  - a dead loop's stale state read as $0 spent (`e3f27b1`).

**The final review, merged after the last pair** (`599f101..7241d32`, merge `c8d79b6`):
- **I-A** (`599f101`): the hand-out dropped machines that had tried a task before applying the
  life filter. An idle machine that had failed a task once could be released as "no task is
  pending" while that task waited. It was seen in 0 of 726 simulated releases and in none of the
  three pairs.
- **I-B** (`daf3216`): dead-loop cleanup accepted one empty listing as "all destroyed". A
  just-created rental could then bill until its own dead-man timer, ~11-15 min.
- **I-C** (`7de06ff`): VOID pairs were kept in the harness's spread. This changes nothing here.
- **I-D** (`4b6cb98`): delivery. The skill and CLAUDE.md still called the backstop a poweroff;
  the wave also adds CHANGELOG entries and a packaging guard that covers the worker.
- **Notable minors** (`daf3216`, `dc1046c`, `7de06ff`, `7241d32`):
  - a failed offer search is retried after the refresh interval, not every tick;
  - JSON written by the host is read with a 1 MiB cap, and only the result members its record
    lists are taken;
  - the onstart budget is 12,000 bytes;
  - the self-destruct reads Vast's answer;
  - a job that fails before its supervisor starts no longer reads as "teardown succeeded".

**Task 15's review rounds** (built after the evaluation, merges `44f3888` and `145c465`):
- **The opening could stop discovering models** (`6a43a0e`). With priors filling its named
  slots, the price-spread pick could land on models the priors already named, so a new model was
  never tried. The spread now prefers models no prior names, and falls back to all fitting
  models when every one is named. In 20 simulated markets with misleading priors, spend and peak
  stayed within budget; a lying prior can cost time (one market: 29,700 s against 15,780 s),
  never money.
- **The recency cap counted runs, not models** (`d2c283f`). "The newest 5 runs" meant
  single-model fixed runs crowded out the others: seeding from the seven evaluation runs would
  have dropped the only plain RTX 4080 measurements. It is now the newest 5 runs that measured
  each model, within 30 days.
- **Left as minors:** the prior $ per modmult formula is written three times; the memo's file
  lock has no timeout (it runs after the run's result is final, so only the exit could hang);
  the exploration tie-break is untested; and exploration tries every prior-named model, even one
  with a poor prior, before an unnamed one.

**Found, not fixed (pre-existing, outside the fleet path):** SkyPilot writes the account's full
Vast API key to `~/.vast_api_key` on every box it rents, where the host's owner can read it. The
fleet path never puts the account key on a box. The SkyPilot path needs a decision.

## 6. Total money

**Answer: $25.23 recorded and about $20.08 billed, out of the $100 mandate (25 % and 20 %).**
Of the billed figure, $18.90 was read from Vast's own charges. The other $1.18 is the lab's
estimates for two early steps that were never read from Vast.

| step | cap | recorded (conservative) | billed | source |
|---|---|---|---|---|
| T1 spike (3 direct rentals) | $2 | $0.017 | $0.017 | [`spike.md`](spike.md) |
| F2 own kernel (GPU tests) | $6 | $0.62 (worst case) | ≈ $0.30, not read from Vast | the ledger only |
| B1 backstop fix (1 live check) | $1 | $0.026 | $0.026 | [`backstop-fix.md`](backstop-fix.md) |
| F3 kernel race (5 cards, 2 dead launches) | $8 | $0.876 | $0.876, the lab's estimate, not read from Vast | [`kernel-race.md`](kernel-race.md) |
| T7 fixed smoke | $4 | $0.0396 | $0.038 | [`smoke-fixed.md`](smoke-fixed.md) |
| T9 optimise smoke (2 runs) | $8 | $1.8093 | $1.432 | [`smoke-optimize.md`](smoke-optimize.md) |
| T13-live tail smoke (2 runs) | $4 | $2.0398 | $1.123 | [`smoke-tail.md`](smoke-tail.md) |
| pair 1 | $16 | $4.9913 | $4.220 | [pair 1 notes](eval/pair-1/notes.md) |
| supplementary informed-fixed run | $8 | $1.9065 | $1.486 | [its notes](eval-extra/informed-fixed-1/notes.md) |
| pair 2 | $16 | $4.7174 | $4.056 | [pair 2 notes](eval/pair-2/notes.md) |
| pair 3 | $16 | $5.7984 | $4.772 | [pair 3 notes](eval/pair-3/notes.md) |
| Task 15 validation (priors run 1) | $8 | $2.3935 | $1.729 | [its notes](eval-extra/priors-1/notes.md) |
| **total** | | **$25.23** | **≈ $20.08** ($18.90 read from Vast) | |

- **The evaluation itself** (three pairs) cost $15.51 recorded and $13.05 billed, against the
  plan's $48. With the supplementary run, it cost $17.41 and $14.53.
- **What I could not reconcile:**
  - **F2** exists only in the ledger: $0.124 recorded by the lab, "≈ $0.30" estimated including
    two dead A100 launches the lab did not record, and $0.62 as the worst case. There is no Vast
    charges read for it, so the billed column carries the estimate and the recorded column the
    worst case.
  - **F3's $0.876** is the lab's hourly x wall estimate plus an upper bound for two dead
    launches, not a Vast invoice.
  - **A cent of rounding.** The ledger says $22.85 because it rounded the running total up
    between pairs ($12.3279 to $12.33), and its billed running totals carry an earlier rounding
    too. The items sum to $25.23 recorded and $20.08 billed.
- No figure is inferred from the account balance; all are from our own rentals.

## 7. Conclusions, limits and what to do next

**Conclusions.**
1. **The feature works end to end on real Vast.** This held across 5 smoke runs, 6 evaluation
   runs and 2 supplementary runs:
   - every task was verified, with 0 wrong results;
   - no run exceeded its budget;
   - every machine was destroyed and the destroy confirmed;
   - there was no dead launch in the evaluation.
2. **`--optimize` finishes a fixed list of work sooner than the cheapest-per-hour fleet, every
   time.** It was 6.7-22.5x faster as measured, and an estimated 3.3-5x against a full-strength
   20-card fleet. It does this by measuring cards live, filling the machine cap with the fastest
   one measured, and cutting the tail to ~6 minutes.
3. **It does not reliably make work cheaper.** Per Gmodmult the arms were within about 30 % of
   each other. The sign flipped between pairs, and between the lab's ledger and Vast's bill. At
   B = $8 the optimiser was cap-bound, so it was optimising time, not $ per unit.
4. **The next gain is in model choice.** Pair 3 and the supplementary run point the same way: the
   optimiser is only as good as the models its opening happens to sample. Task 15's priors are
   the first step: in their one run they put both fast models in the opening, but the market they
   were built for (pair 3's, where price alone misses the fast class) has not been tested.

**Limits.**
- **n = 3.** The spread is wide: time ratio 6.7-22.5x, $ ratio 0.70-1.04. No significance is
  claimed.
- **Market drift.** Each run met a different market. The 4080 class was found in pairs 1-2 and
  missed in pair 3, and the baseline's supply grew from 4 to 11 machines.
- **The baseline was supply-limited,** which was reported and not corrected. So the measured time
  ratios overstate the gap to the cheapest card at full strength (section 1).
- **One workload, one regime.** The workload is GPU-bound and embarrassingly parallel, with tiny
  I/O. The budget never bound after the opening, so the budget-bound ranking ran live only in the
  openings and in simulation.
- **The idle-gap floor.** A machine idles 11-17 s between a result and its next task:
  - about 6 s is the worker's own upload;
  - up to 5 s is the loop polling for results;
  - about 3 s is deciding and writing.

  On a 4080 a task takes ~196 s, so that is ~6 % of machine time. Removing it is a design change
  (the worker writes its result record first, or is handed its next task before the check), and
  a ruling left it as a known limit.
- **The conservative billing.** The lab prices boot at the full rate and reserves 10 minutes per
  machine. That keeps the cap hard: the worst real tail was 366 s. But it puts the ledger
  1.3-1.4x above the bill for short-lived fleets (up to 2.1x in a smoke). So the lab under-uses
  budgets, and $ comparisons are skewed against fleets of many machines.
- **The supplementary runs** are n = 1 each: the informed fixed run was chosen with hindsight,
  and the Task 15 run had no baseline beside it.

**What to do next.**
1. **Test Task 15's priors where they matter.** They are built and ran once (their own section
   above). Still untested: a market like pair 3's, where the price spread misses the fast class;
   in-run exploration with priors, which never ran because the fleet was at the cap; and a
   baseline run beside them.
2. **A cross-run memo of refused and ghost offers.** The per-run memo cannot help the baseline
   rule or a new run: the same ghost was refused 9 times across 8 runs.
3. **Consider marking a refused offer's host, with an expiry.** In pair 2, two offers on one host
   were both refused with 400. Pair 3 cuts the other way: one of those offers rented normally the
   next day, and another refused host worked 2.5 minutes later.
4. **Predict per host, not only per model.** The RTX 5070 Ti ran at 0.28-0.31 or 0.64 Gmodmult/s
   depending on the host.
5. **Rethink the warm start when the cap binds.** In each of pairs 1-2 it rented two Titan Xps
   that verified nothing, about $0.05 a run at Vast.
6. **Let the opening reach dearer fast cards when the cap binds** (the 4090 point in section 3).
   Task 15's priors can name such a card only after some run has measured it.
7. **A longer harness wait for thin-market baselines.** The harness's 8 h `lab wait` gave up
   (exit 5) in pairs 1 and 2, and each needed a re-run of the same command.
8. **Open-ended work, the next design step.** The spec's v1 left out "as many tasks as the budget
   buys, by a deadline". It was built so that this is an additional stop rule and objective
   ("stop at budget or deadline", "most verified cycles") on the same measurement, predictor,
   hand-out and cap. The budget-bound ranking, barely exercised here, becomes the main regime
   there, so it needs its own live evaluation.
