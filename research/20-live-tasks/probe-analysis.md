# Powchain probe analysis: why 0.39 G tries/s, and what it does to runs 1-5

Source of the numbers: probe 2 (commit 628750d, one Vast RTX 4080, 76 SMs, 2535 MHz,
`runs/20261221-143210-d31a7e/.../probe.json`). The sums are in
`/tmp/claude-1000/s/351547249423/scratchpad/analysis/powchain_runs.py` (CPU arithmetic only;
output in `out.txt` beside it). "M" = measured, "E" = estimated by this note.

## 1. Why the full kernel is at 0.393 G tries/s

### What was measured (M)

| Variant | G tries/s | ns per try | Registers |
|---|---|---|---|
| full | 0.393 | 2.54 | 194 |
| mul_only | 0.458 | 2.18 | 255 (+8 B local: it spills) |
| hash_only | 4.63 | 0.216 | 168 |
| no_lookup | 0.376 | 2.66 | 182 |
| mul + hash added up | | 2.40 | |

- The multiply is 86% of a try, the SHA-1 is 8.5%, and the remaining ~6% is overhead that neither
  half shows alone (the full kernel keeps 194 registers live across both).
- The key lookup costs nothing measurable: no_lookup came out *slower* than full (0.376 vs
  0.393), so the 4.5% gap is run-to-run noise. The pre-filter (1.55% false positives) is fine.
- The autotune table is flat (0.362-0.394 over block 64-256 x per_sm 1024-4096). The first row
  (64 x 1024, 77k chains) is 8% low because the GPU is not full; every other row is within 1.5%.
  So occupancy tuning is exhausted and block size is not a lever.
- "Full is 86% of mul_only" is therefore not a bug. Even a free hash would give at most +8%
  (0.458). **Everything that matters is the 2048-bit Montgomery product.**

### Comparison with the modmult benchmark (M, from `research/18-vast-fleet/`)

| Card, kernel | Gmodmult/s | Source |
|---|---|---|
| RTX 4090, own TPI=1 (best own at large batch) | 0.74 sustained (0.79 in the tune table) | kernel-race, 4090 |
| RTX 4090, own TPI=8 / 4 / 16 / 32 | 0.77 / 0.69 / 0.66 / 0.56 (tune, batch 65k) | same |
| RTX 4090, CGBN TPI=4, block 64 | 0.99 sustained (1.10 tune) | same |
| RTX 4080 / 4080S fleet, CGBN | 0.65-0.71 (many tasks) | `report.md` |
| RTX 4080 probe, own TPI=1, mul_only | 0.458 | this probe |
| RTX 4080, spec's guess for own | 0.49 | spec 2.5 |

- The powchain kernel is the modmult `gpu-own` kernel with TPI fixed to 1, so it is on the
  slower side of a known 1.34x gap: on the 4090 CGBN (TPI=4, 16 limbs per thread) beats own TPI=1
  by 34% sustained, and on the 4080 class the fleet's CGBN rate (0.65-0.71) is 1.4-1.5x the
  probe's own-kernel 0.458.
- Scaling check (E): 4090 own 0.74 x (76 SMs / 128 SMs) = 0.44, against 0.458 measured on the
  4080. So the powchain multiply performs like `gpu-own` TPI=1 and nothing is wrong beyond that.
- Why TPI=1 is the limit (E): a Montgomery product at 64 limbs is about 16,384 32-bit multiply-adds
  (8,192 for the product, 8,192 for the reduction). At 64 IMAD per clock per SM that is a roof of
  about 0.75 G products/s on this card. Own TPI=1 reaches ~61% of it; CGBN's 0.65-0.70 is ~86-93%.
  The roof assumes 64 IMAD/clk/SM and a sustained 2.5 GHz, so treat the percentages as
  indicative.
- Register pressure is the visible symptom, not a separate cause: 64 limbs of x plus ~66 of the
  accumulator already need ~130 registers; mul_only uses all 255 and spills, full uses 194. That
  leaves 8-10 warps per SM (2-3 per scheduler), too few to hide the dependent carry chains
  (`mad.lo.cc` / `madc.hi.cc`). A cooperative layout puts 16 limbs per thread, ~60 registers, so
  the SM holds 3-4x the warps and the chains overlap.
- In our own modmult code the cooperative variants (TPI 4/8) were *not* faster than TPI=1 at a
  large batch (own TPI=4: 0.69 vs 0.79). The CGBN advantage comes from CGBN's schedule, not from
  the TPI number. So "port montmul.cu to TPI=4" would likely not pay; "use CGBN's TPI=4
  `cgbn_mont_mul`" would.

### Ranked proposals

All gains are on the full kernel's 0.393 G tries/s. Do not expect more than the roof.

| # | Change | Expected gain (E) | Effort | Risk |
|---|---|---|---|---|
| 1 | Replace the multiply by CGBN's TPI=4 (or 8) `cgbn_mont_mul`, vendored already in `experiments/modmult/gpu_cgbn/`. Keep the chain in normal form; hash after a shared-memory transpose so each lane hashes one whole chain (a 4-chain-per-16-lane transpose costs ~256 B of smem traffic per try, under 1% of the multiply). | multiply 0.458 -> 0.65-0.70, full kernel **0.55-0.62 G/s (+40-55%)**; with a hash at 13% of the time | 2-4 days: new kernel, nvcc/cubin build instead of NVRTC (the CGBN path needs nvcc and g++ on the box; the image `nvidia/cuda:12.8.1-base` has no nvcc, modmult downloads it, 81 MB, ~12 s), re-run check1/check2 against the CPU reference | Medium: the entry/exit conversion is not needed here (c_step is already in Montgomery form), but the box needs nvcc; CGBN is archived; GPU and CPU paths must still agree bit for bit (check1 already tests this) |
| 2 | Microbenchmark `mad.wide.u32` against `mad.lo.cc` + `madc.hi.cc`, and a 2-row interleaved schedule, inside the TPI=1 multiply. Also try `__launch_bounds__(128, 2)` / `-maxrregcount=168` to stop the 255-register spill in mul_only (the full kernel does not spill, so this mostly helps mul_only). | Unknown, plausibly 0-15% (+0-0.06 G/s). Low confidence: I have no evidence that this layout beats ~65% of the roof | 0.5-1 day, all inside `powchain.cu`, the host model in `tests/host_pc.cpp` must keep matching | Low |
| 3 | Fuse nothing, keep the layout, but speed the hash: precompute the constant SHA-1 padding block's schedule (block 5 is constant already), 2 of 80 rounds' constants. | at most +2-4% (the hash is 8.5% of a try) | 0.5 day | Low |
| 4 | Move to a faster card class for the multiply-bound phase: RTX 4090 own kernel ~0.62 G tries/s (E, 0.393 x 0.74/0.458 x ~1 clock) at the lister's $0.35/h is 157 micro-$/G tries, against 173 for the 4080 at $0.245. | -9% cost per try, +58% speed per card | none for the code | Offer availability (4090 was not rented by the fleet); not worth a change before D=64 planning |
| 5 | Do nothing (accept 0.393). | 0 | 0 | The run 5 budget needs raising, see section 2 |

Not worth doing: re-tuning block / per_sm (flat), removing the lookup (free), a Shoup-style
fixed-multiplier product (w is constant, but the saving is ~0% because it still needs ~2 n^2
products), and skipping hashes (every try must be hashed).

Recommendation: proposal 1 is the only change that moves run cost, and it matters only for run 5
and the D=64 phase, not for runs 1-4 (section 2). If it is not ready, raise run 5's budget (below)
and run the series as built.

## 2. The proof-of-concept predictions at the measured rate

### Model (what was recomputed)

- A swap with u groups open takes `max(RTT, X)` or `RTT + X`, where X is exponential with mean
  `2^D / (rate x sum of open group sizes)`; group sizes uniform 3,072-5,120 (mean 4,096), N = 1,024.
  300 simulated runs per cell; the sd of run time is in `out.txt` (0.05-0.1 h at D=52, 1.4 h at D=56).
- **Which swap model?** The spec text says `max`, but the spec's run 5 numbers (7.3 h, $24, 74%
  useful) are reproduced *exactly* by `RTT + X` at 0.62 G/s (7.19 h, $23.9, 74%), and its run 1
  (2.0-2.2 h) lies between the two. Both are shown; the **additive** one is the safer bound
  (the new v reaches the machines only after the round trip, so the first match valid under it
  can only come after that).
- Cost = cards x $0.245 x 1.10 x (run hours + 0.20 h boot and tail). The 0.20 h is calibrated so the
  spec's run 1 gives $7.2; it also gives the spec's run 5 $24 at 0.62. Salad is priced the same as
  Vast/RunPod: the spec states no Salad price, and $16 for 30 cards over 1.85 h implies about
  the same per-card-hour (E).
- RTT: 6.5 s at 2 s polls, 5.5 s at 1 s polls (spec). 1 s polls are only 17 minutes faster.
- Tries: consumed = fleet rate x run time; useful = fleet rate x total search time; stale = the
  rest. Task supply = tasks x work.

### Results at the measured 0.393 G tries/s per card (E)

| Run | Spec (0.49-0.62 G/s) | Hours: overlap / additive | $: overlap / additive | Budget | Margin (overlap / additive) | Fits? |
|---|---|---|---|---|---|---|
| 1: D52, 12 cards, 400 x 2^38 | 2.0-2.2 h, $7.2 | 2.11 / 2.38 | 7.5 / 8.3 | $10 | 1.34x / 1.20x | yes |
| 2: run 1 again | as run 1 | 2.11 / 2.38 | 7.5 / 8.3 | $10 | 1.34x / 1.20x | yes |
| 3: D52, 30 cards, 1,000 x 2^38 | 1.8-1.9 h, $16 | 1.93 / 2.06 | 17.2 / 18.3 | $22 | 1.28x / 1.20x | yes |
| 4: D52, 12 cards, 1 s polls | 1.81 h, $6.5 | 1.84 / 2.09 | 6.6 / 7.4 | $9 | 1.36x / 1.21x | yes |
| 5: D56, 12 cards, 700 x 2^39 | 7.3 h, $24 | 8.98 / 10.27 | 29.7 / 33.9 | $32 | 1.08x / **0.95x** | **no, thin or short** |

Tries (E, at 0.393 G/s; overlap model, additive adds ~12% consumed and ~12% stale at D=52):

| Run | Consumed | Useful | Stale or wasted | Useful share | Supply | Supply / consumed |
|---|---|---|---|---|---|---|
| 1, 2 | 3.6e13 | 8.9e12 | 2.7e13 | 25% | 1.10e14 | 3.1x |
| 3 | 8.2e13 | 8.9e12 | 7.3e13 | 11% | 2.75e14 | 3.4x |
| 4 | 3.1e13 | 8.9e12 | 2.2e13 | 29% | 1.10e14 | 3.5x |
| 5 | 1.5e14 | 1.43e14 | 1.0e13 | 94% (82% additive) | 3.85e14 | 2.5x |

Useful tries do not depend on the card rate (they are fixed by D and the keys); only how many
are consumed and how long it takes does.

### What changes, and what does not

- **Runs 1-4 hardly move.** At D=52 the run is latency-bound (about 1,000 of the 1,024 swaps
  wait on the round trip, not on the search), so a 37% slower card adds only 0.1 h (2.0 -> 2.1 h) and
  about 8 cents. More cards or a faster kernel would only buy more stale matches. The spec's
  "latency-bound" claim holds, and the run answers its own question (RTT) rather than rate.
- **Run 5 is where the rate bites**: at D=56 the run is search-bound (542-677 of 1,024 swaps
  search-limited), so run time and money scale as ~1/rate. Search alone is about 101 card-hours
  ($27) at 0.393 G/s, plus $6.6 of latency overhead.
- Sensitivity of run 5, overlap model (additive is ~+1.3 h and ~$4.2 more): 0.30 G/s: 11.5 h, $37.9;
  0.35: 10.0 h, $33.0; 0.393: 9.0 h, $29.7; 0.45: 8.0 h, $26.5; 0.58: 6.5 h, $21.5.
  The laptop must stay awake 9-10.5 h, not 7.
- RTT sensitivity (run 1): +1 s of round trip = +0.28 h and +$0.9 at D=52. A 9 s round trip
  costs $9.7 and eats the $10 budget. RTT is the number to watch, more than the kernel.
- With a 0.58 G/s kernel (proposal 1): run 1 2.0-2.2 h / $7.2-7.8, run 5 6.4-7.6 h / $21.5-25.1,
  i.e. the spec's original numbers return. Runs 1-4 are unchanged within 5%.

### Budgets and the $100 cap

- Runs 1, 2, 3, 4 keep a 1.2x-1.36x margin. That is below the spec's design margin of 1.4x but
  does not need a change; a budget stop would still mean the estimate is badly wrong.
- **Run 5's $32 budget no longer holds with margin.** Expected $29.7-33.9. Either raise it to
  $42 (about 1.25x the additive estimate) or build proposal 1 first. Option C: run D = 55,
  which halves the search part (~$20 at 0.393) and still keeps the run search-bound (E, not
  simulated here).
- Series total at 0.393 G/s: $68-76 for runs 1-5 plus run 0 (~$1.5-3), the probes (~$0.12 so far)
  and the watcher droplet, so $72-82 of the $100 cap. A $42 run 5 budget still fits
  ($42 + $42.3 for runs 1-4 + ~$4 = $88), leaving about $12 for repeats instead of the spec's ~$38.
  A rerun of run 5 is no longer affordable; of runs 1/4 it is.

## 3. Warning signs for the live runs

1. **Task timeouts are fine (E).** At 0.393 G/s a 2^38 task is 11.7 min of kernel against the
   30-minute timeout (`--timeout 30m` in the plan), a 2^39 task is 23.3 min against 45. Add ~0.5-1
   min of startup (NVRTC 1.9 s, key table build 17.6 s, upload). The slowest card that still
   makes it is 0.158 G/s (2^38) and 0.208 G/s (2^39): a card at 40% of the probe rate passes,
   one at half the probe rate fails run 5's 2^39 tasks with only 1.9x margin. Run 5 is the
   tighter one. If Salad cards are shared or throttled, watch their first task's time in run 3.
2. **The rate is a short measurement.** The probe shows one 4080 at its boost clock
   (2535 MHz); the nvidia-smi line was taken at idle. A 7-10 h run on a 320 W card can settle 3-8%
   lower from heat or power limits (E, not measured), which matters only for run 5. The probe also
   used a fresh card; a 4080 SUPER measured the same rate in the fleet work. Salad's 4080s are
   assumed to match; probe 3 on a 5080 is not a 4080.
3. **No 4080 on RunPod** (probe 2 cancelled: "NONE in both clouds"). Runs 1, 4 and 5 name
   `vast,runpod`; if RunPod has none, 12 4080s must all come from Vast. That is an availability
   risk (not a rate risk) and the lab's 42% dead-launch rate on Vast (see CLAUDE.md placement
   notes) lengthens the boot phase. The 0.20 h overhead per card may be optimistic for run 5.
4. **Stale matches grow with a faster kernel, not a slower one.** A better kernel raises stale
   tries at D=52 and does nothing for the run time. If the point of runs 1-4 is to check
   the timing model, they are rate-independent, which is useful: the measured RTT will be read
   cleanly.
5. **Run 5's useful-tries claim moves with the model**: 94% useful (overlap) or 82% (additive),
   against the spec's 74%; the measured split between the two models is itself a finding the
   run can report (does a swap need `RTT + X` or `max(RTT, X)`?).
6. The task supply is comfortable in every run (2.5-3.5x), so no change to the seed counts.

## 4. What I would do

1. Raise run 5's budget to $42 in the plan and spec (or go to D=55), update the stated
   expectation to about 9-10.3 h and $30-34, and tell the user the laptop needs ~10 h.
2. Do not delay runs 1-4 for the kernel; they are insensitive to it.
3. If there is a day to spend before run 5, build proposal 1 (CGBN TPI=4 with the transposed
   hash) and keep the TPI=1 kernel as the fallback and the bit-exact cross-check. It also pays
   for the D=64 phase (a 40-50% cut of ~$3,700).
4. Add the measured per-card rate (0.393) and the explanation above to section 2.5 of the spec
   when the series report is written.

## 5. Addendum: the Vast price actually billed, and the RTX 5080 probe

### Two new measured inputs (M)

- Vast 4080 in probe 2: `billed_dph` = **$0.265/h** (`fleet_state.json`), not the $0.245 used in
  section 2 (the spec says $0.24-0.25). The lab's accounting multiplies a not-yet-listed price by
  1.10; I kept that factor on top (E, so the figures below are an upper estimate once a listing
  shows the real price).
- RTX 5080 probe (RunPod Community, $0.39/h list, sm_120, 84 SMs, 2655 MHz): full **0.561 G
  tries/s**, mul_only 0.645, hash_only 5.25, no_lookup 0.535. Full is 87% of mul_only, the same
  shape as the 4080 (86%), and the full kernel sits at 255 registers (mul_only 218). It is 1.43x a 4080
  per card for 1.47x the price.

### $ per G tries (M rates, list prices, without the 1.10)

| Card | G tries/s | $/h | micro-$ per G tries |
|---|---|---|---|
| RTX 4080 (Vast, billed) | 0.393 | 0.265 | 187 |
| RTX 5080 (RunPod Community, list) | 0.561 | 0.39 | 193 |
| RTX 4080 at the spec's $0.245 | 0.393 | 0.245 | 173 |

Per try they are equal within 3%; the 5080 buys speed per card, not cheaper tries. It is Low stock
and has no on-demand floor, so it cannot be planned on.

### Effect on the predictions (E, rerun at $0.265 and for the 5080)

Hours / $ , overlap model then additive model, 12 cards, 0.20 h overhead:

| Run | 12 x 4080 (0.393, $0.265) | 12 x 5080 (0.561, $0.39) | 6 + 6 mixed |
|---|---|---|---|
| 1 (D52) | 2.12 h $8.1 / 2.38 h $9.0 | 2.02 h $11.4 / 2.22 h $12.5 | 2.06 h $9.8 / 2.28 h $10.7 |
| 5 (D56) | 9.0 h $32.2 / 10.3 h $36.6 | 6.6 h $35.2 / 7.8 h $40.9 | 7.6 h $33.7 / 8.8 h $38.9 |

- **A mixed or all-5080 fleet changes no D=52 run's time** (latency-bound: 2.0-2.1 h either way)
  and adds money: run 1 goes to $9.8-12.5 against its $10 budget, so a 5080 in runs 1-4 is a
  loss. Keep runs 1-4 on 4080s if offered; if RunPod's 5080 is the only RunPod card, cap its
  machines (or drop RunPod from those runs) rather than raise budgets.
- **Run 5 changes the time, not the money**: mixed 6+6 saves 1.4-1.5 h over all-4080 (laptop awake
  7.6-8.8 h instead of 9-10.3 h) for about the same dollars ($33.7-38.9 vs $32.2-36.6).
- **At the billed $0.265, runs 1 and 5 lose margin.** Run 1: $8.1-9.0 against $10 (1.11-1.23x) still
  fits, but thinly. **Run 5 ($32) no longer fits in any variant** (all-4080 $32.2-36.6; 5080
  $35-41). Raise it to $42-45 or go to D=55. With $45, the series total is about
  $9+9+20+8+45+~5 = $96 at the additive estimate, right at the $100 cap, so a repeat of run 5
  is out and run 3 (30 cards) is the one to trim (about $19-20 at $0.265) if money gets tight.
- The kernel: the 5080's own TPI=1 kernel sits at 255 registers, i.e. it also benefits from the
  cooperative layout (section 1, proposal 1); no new ranking.
