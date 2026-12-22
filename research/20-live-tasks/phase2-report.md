# Phase 2 report: most tries per dollar (2026-12-21/22)

**Status:** final (2026-12-22 ~06:00 UTC).

The goal, in the user's words: "improve the vendor support, overall algorithm improvements and to get the
most of the hardware and per $ candidate search we possibly can on this benchmark".

The metric is verified tries per dollar. A try is one chain step: 2048-bit modular multiplication, then
SHA-1, then the key check.

Rules: a $100 cap, at most 5 agents, every change reviewed, live runs only on rented machines.
Plan: `phase2-plan.md`. Spend: `spend.md` (Phase 2 section).

## A. Hardware: which card, where

Live probes covered 10 card x vendor pairs for $1.12 (`hardware-probes.md`), on the `eo` kernel, in
T tries per $ (10^12 tries per dollar of machine time):

| Card | Vendor (priority) | G tries/s | $/h | T tries/$ |
|---|---|---|---|---|
| RTX 5080 | Salad batch | 0.749 | 0.15 | 18.0 |
| RTX 3090 | Salad batch | 0.402 | 0.09 | 16.1 |
| RTX 5090 | Salad batch | 1.019 | 0.25 | 14.7 |
| RTX 4070 Ti | Vast | 0.444 | 0.137 | 11.7 |
| RTX 5090 | Vast | 1.409 | 0.458 | 11.1 |
| RTX 3080 | Vast | | | 10.9 |
| RTX 4090 | Vast | 0.95 | | 9.6 |
| RTX 3090 | Vast | | | 9.4 |
| RTX 5060 Ti | Vast | | | 9.2 |
| RTX 4070 Ti Super | Vast | | | 9.0 |
| RTX 5070 Ti | Vast | 0.293 (one throttled host) | | 6.8 |

What these show:
- **The vendor matters more than the card.** Every card does about 64 integer multiply-adds per clock
  per SM, so the price is what separates them. Salad batch is 1.5-1.9x better per $ than Vast for the
  same card.
- **Salad batch stock is uneven.** It had none for the 4090, 4070 Ti, 4070 Ti Super or 5090 on several
  looks, and 2 of 8 Salad launches were never placed.
- **Correctness held everywhere.** No GPU-vs-CPU mismatch occurred on any card or impl, including Ampere
  (sm_86), which had never run these kernels before.
- **Data-centre cards** (L4, A100, H100) are 2-10x worse per $ by the desk research, so they were not
  probed.

## B. Vendors: our three, better used

**Terms** (`vendor-terms.md`): RunPod and Salad have no mining or hashing clause. Vast bans crypto
mining only on card-bought credit. The user emailed Vast, and Vast approved this workload.

**Salad** (`vendor-salad-report.md`, feat/vendor-salad):
- **One-search ramp:**
  - A search now offers half the availability estimate, up to 32, where it used to offer 4.
  - 32 machines used to take 14.5 min to rent; now 8 come in the first tick, and in D1 33 came within
    5 min.
- **Capacity hold:** a group never placed and still allocating after 180 s holds its class for 600 s.
  Reallocation and image preparation do not trigger it.
- **API pacing:** calls are spaced 0.30 s, and groups use `image_caching`.
- **Faster first task:** a machine that boots gets its first task within one 5 s poll, not at the next
  30 s tick.
- **Boot timeline:** the worker now reports where its boot went.
  - **Median Salad boot:** placement + pull 32 s, apt + fetch 13 s, uv 9 s (now about 3-6 s), `uv sync`
    5 s.
  - **uv:** pinned to 0.11.8 and checked against its sha256.

**Vast** (`vendor-vast-report.md`, feat/vendor-vast):
- **`--vast-interruptible`:**
  - Bid rentals, used only where bid + storage is at most 0.85 of that machine's on-demand price.
  - Live, they billed exactly bid + storage, 18-34% under the cheapest on-demand offer.
  - A preempted machine is destroyed in the same check, and its task is reassigned with no strike.
- **`--vast-unverified`:** +62% single-GPU offers. The RTX 5080 went from 18 to 32 offers.
- **Cross-run host memo** (`~/.lab/fleet/host_memo.json`): a slow-booting host (500 s or more) is ranked
  last for 24 h, and a 410 Gone offer for 30 min. Advisory only; it never refuses a rent.
- **Fixed:** the lab's account listing now goes through Vast's paged v1 listing, which tolerates a
  stopped rental. The SDK listing crashed on stopped rentals and blinded reconcile.
- **Finding:** no bandwidth or disk floor separates slow boots. The host itself does: a host that booted
  slowly before boots slowly again 8 times in 18, against 1 in 80 after a fast boot.

**RunPod:** the $0 tier is capped at 8 GPUs. Its RTX 5080 costs $0.38-0.39/h, the most of the three for
that card. No code change.

## C. Kernel

**Where the time goes** on an RTX 5080 with `eo`: the multiplication is 87%, SHA-1 13%, and the key
lookup plus launch 0-2%.

**`shoup`** is a fixed-multiplier product. It precomputes w and floor(w*2^2048/p) for each epoch, and
needs about 6,240 wide multiply-adds instead of 8,128.

`mul_impl=auto` picks the faster product per card type: `shoup` on Ada and Blackwell, and (until the lookup
round below) `eo` on Ampere.

| Card | eo (G/s) | shoup (G/s) | Gain |
|---|---|---|---|
| RTX 5080 | 0.696 | 0.801 | +15% |
| RTX 4080 | 0.561 | 0.686 | +22% |
| RTX 4090 | 0.927 | 1.175 | +27% |
| RTX 5090 | 1.430 | 1.616 | +13% |
| RTX 3090 | 0.412 | 0.339 | -18%, so it stayed on eo until the lookup round |

Versus phase 1's starting kernel (`mont32`), the gain is +50% on the RTX 5080 and +75% on the RTX 4080.

**Lookup round** (`feat/powchain-lookup`, report `lookup-report.md` in the plan workspace, 8 probes, $0.64):
the key check was costing shoup 44% on the RTX 3090 and 4-12% on newer cards. The guess was a stalled
read of the 16 MB pre-filter bitmap. That was mostly wrong:
- The bitmap is 32 MB, not 16 (4.2M keys is just over 2^22).
- The same check costs eo only about 1% on the same card, so a stall cannot be the main cause.

Three costs add up, and three output-identical changes remove one each:

| Cost | Fix (`lookup=` part) |
|---|---|
| The compiler splits the step at the pre-filter branch: about 1,150 extra instructions per step | `pipe`: load the bitmap word before the multiply, test it after |
| On the 3090 (6 MB L2) the bitmap's random lines push the step's own data out of L2 | `csb`: an evict-first load of the bitmap word |
| The exact search is 22 dependent loads across the 32 MB table | `fence`: a 256 KB index, so about 7 loads in one 512-byte stretch |

| Card | Old auto (G/s) | New auto (G/s) | Gain | Without any key check |
|---|---|---|---|---|
| RTX 3090 | eo 0.395 | shoup `pipe_csb_fence` **0.585** | **+48%** | 0.584 |
| RTX 4090 | shoup 1.156 | shoup `pipe_fence` **1.347** | **+16.5%** | 1.298 |
| RTX 5080 | shoup 0.807 | shoup `pipe` **0.845** | **+4.7%** | 0.859 |

Same box, old and new timed in turns. The 3090 now runs as fast as with no key check at all, and
`mul_impl=auto` picks shoup on it. Each fix alone, or any pair, gets the 3090 only to 0.46-0.48: all
three are needed. The hint that helps the 3090 costs the 4090 25%, whose 72 MB L2 holds the bitmap, so
`lookup=auto` is chosen per architecture.

Limits:
- **Box count.** The 3090 figure is from one stable Vast box. All three Salad 3090 probe boxes had slow
  spells of 3-10x, and one lost its GPU.
- **Single boxes.** The sm_89 choice rests on one 4090; the fence was not measured on the 5080.
- **Correctness.** GPU-vs-CPU equality of every hit held under every schedule in every probe.

**Other kernel ideas checked and dropped:**
- **SHA-1.** It is about 13% of a step, and its compiled code is already tight: the constant padding
  block is folded in. No change was made.
- **Tensor cores** (desk research, `tensor-research.md` in the plan workspace). No published work does
  2048-bit modular multiplication on tensor cores. The published wins use small moduli or recast the
  whole problem as matrix products.
  - On these consumer cards, int8 tensor throughput per SM is about equal to 32-bit multiply-add
    throughput once the 16x wider operands are counted.
  - Batching our chains as a matrix product needs about 1.6x more work than the current kernel, and
    the carries and SHA-1 still run on the normal cores.
  - Expected result: somewhere between 0.8x and 1.3x, after weeks of work. Not worth a round.

## D. End-to-end runs

| Run | Setup | Code | Time to goal | Machine $ | Accounted $ |
|---|---|---|---|---|---|
| phase 1 best D=52 (scale) | 32 x 5080 Salad | eo | 18.0 min (947 s search) | 0.81 | 3.29 |
| **D1** `20261221-195857-f9f1d7` | 40 x 5080: 33 Salad batch, 8 Vast incl. 3 bids | eo + vendor work | **11.9 min (549 s)** | 1.17 | 3.98 |
| **D3** `20261221-203500-3967d2` (D=52) | 16 x 5090, Vast bids only (interruptible + unverified) | shoup | 12.8 min (671 s) | 1.27 | 2.55 |

At D=56 (16x the work of D=52):

| Run | Setup | Code | Time to goal | Machine $ | Accounted $ |
|---|---|---|---|---|---|
| phase 1 D=56 `20261221-175959-dcc264` | 21 x 5080 over the run (16 Vast, 5 Salad) | eo | 312.6 min | 23.50 | 24.55 |
| **D2** `20261221-203415-f5e513` | 48 x 5080 asked (56 rented over the run: Salad batch + Vast bids) | shoup (auto) + all vendor work | **81.0 min** | **10.73** | 14.31 |
| D4 `20261221-231839-20e3bf` | optimise mode, up to 48 mixed Salad cards (83 rented: 34 x 3090, 30 x 5080, 18 x 5090) | shoup, eo on the 3090 | 150.7 min | 16.42 | 22.74 |
| D5 `20261222-015309-78a1a8` | D4 again (78 rented: 31 x 3090, 47 x 5080) | new key check, shoup on the 3090 | 148.3 min (72.8 to the 1,022nd) | 14.49 | 19.58 |

"Accounted $" includes Salad's provisional 1,860 s billing tail per machine. That tail is now the largest
money unknown: it was about $2.8 of D1's $3.98. Measuring it needs the user's Salad portal (Billing &
Usage).

**D2 in detail** (`20261221-203415-f5e513`, code integ2 8d0743d):
- **Result:** all 1,024 groups solved; `check_chain` ok (1,024 solutions, 0 errors, 94 tasks checked); 1,041
  messages, 1.02 per solution.
- **Speed:** 0.707 G tries/s per RTX 5080 in-task on Salad, 0.703 on Vast: the same card gives the same
  speed on both vendors. The fleet ran at 33.7 G/s.
- **Time:** 4,682 s from version 0 to the last solution, against 3,922 s predicted from search alone. The
  difference is the ramp (machines arriving) and the random last groups.
- **Rentals:** 58 rents, 4 dead launches, 2 Vast bids preempted. All were replaced with no lost work
  beyond the preempted task's partial search.
- **Money:** machine time $10.73: Salad 48.3 card-hours $7.24 and Vast 16.4 card-hours $3.50. About 87% of
  machine time was spent searching; the rest was boot and the end of the run. Per 10^12 tries of machine
  time: $0.06 on Salad, $0.09 on Vast.
- **Latency medians:** up 3.7 s (Salad) / 3.5 s (Vast); down 1.8 s / 2.0 s. One message per solution
  keeps this off the critical path.

**D3** (Vast RTX 5090 bids only, D=52): 5 of 14 bids were preempted within about 6 min. Each was
destroyed and its task reassigned in the same check, and the run still finished in 12.8 min. There were
0 dead launches, 12 of them on unverified hosts. Bids are usable for this workload, but the RTX 5090's
price makes it worse per try than a Salad RTX 5080.

**D4: the optimiser on mixed Salad cards** (`20261221-231839-20e3bf`, code integ2 f0af8e2, D=56, Salad
batch only, RTX 5080/3090/5090/4090 allowed, up to 48 machines, $35 cap, optimise mode):
- **Result:**
  - All 1,024 groups solved; `check_chain` ok (1,024 solutions, 0 errors, 172 tasks).
  - Run time: 150.7 min.
  - Cost: $22.74 accounted, $16.42 machine time (121 card-hours).
  - Slower and dearer than D2's 81 min and $14.31.
- **What it rented:** 83 machines over the run: 34 x 3090, 30 x 5080, 18 x 5090, and one 4090, which
  never booted.

| Card | In-task G/s | $/h | $ per 10^12 tries, in-task | $ per 10^12 verified tries, all machine time |
|---|---|---|---|---|
| RTX 3090 (eo) | 0.326 | 0.09 | 0.077 | 0.103 |
| RTX 5080 (shoup) | 0.712 | 0.15 | 0.059 | 0.075 |
| RTX 5090 (shoup) | 1.179 | 0.25 | 0.059 | 0.088 |

- **What the optimiser did:**
  - With no measured rates yet, it opened with one machine of each card, then filled the fleet with
    the cheapest per hour: 34 RTX 3090s.
  - On the old kernel the 3090 is the worst per try: it was the slowest per dollar, not the best.
  - Once rates were measured, it swapped 14 idle 3090s for 5080s and 5090s ("upgrade (cap-bound)",
    predicted 1.8-2.6x faster for the slot).
  - It only swaps a machine between tasks, and a 2^40-try task takes a 3090 about 55 min. So the
    fleet was still mostly 3090s for the first hour.
  - The fleet ran at about 22 G/s for the first hour and about 33 G/s by the end, against D2's 34 G/s
    from the start.
- **Luck:** the last group alone took 2,034 s (34 min), about 3x its expected wait.
- **Lessons:**
  1. Smaller tasks while the rates are still unknown (for example 2^38 tries, about 14 min on a 3090)
     would let the optimiser correct a bad opening in minutes, not an hour.
  2. Price per hour is a poor opening guess. The run's measured rates are now saved as priors, but
     priors only order the opening; they do not yet steer the warm start.
  3. Salad 3090s showed slow spells in the probes too. A card that is cheap but erratic costs more in
     practice than its average rate says.

**D5: D4 again on the new kernel** (`20261222-015309-78a1a8`, code bc0efd6, same settings as D4, $30 cap):
- **New defaults:** both chosen live as intended, read from each task's `gpu.json`:
  - 3090 (sm_86, 6 MB L2): shoup + `pipe_csb_fence`.
  - 5080 (sm_120, 64 MB L2): shoup + `pipe`.
- **In-task rates on Salad:**

| Card | D4 (old kernel) | D5 (new kernel) | Change | $ per 10^12 tries, in-task |
|---|---|---|---|---|
| RTX 3090 | 0.326 | **0.551** (67 tasks) | **+69%** | **0.045** (was 0.077) |
| RTX 5080 | 0.712 | 0.726 (108 tasks) | +2% | 0.057 |

  - The 3090 went from the worst card per dollar to the best. The optimiser kept it: it swapped out
    only 3 slow 3090s, where D4 swapped 14.
  - The 5080's live gain is smaller than the probe's +4.7%. Box-to-box spread on Salad is of the same
    size.
- **Pace:**

| Groups solved | D2 | D4 | D5 |
|---|---|---|---|
| 512 | 10.9 min | 15.5 min | 14.1 min |
| 896 | 23.2 min | 35.9 min | 31.6 min |
| 1,000 | 41.0 min | 63.4 min | 54.1 min |
| 1,022 | 71.3 min | 109.6 min | 72.8 min |

- **Result:**
  - All 1,024 groups solved; `check_chain` ok (1,024 solutions, 0 errors, 175 tasks).
  - Run time: 148.3 min.
  - Cost: $19.58 accounted, $14.49 machine time (119 card-hours, 78 machines: 31 x 3090, 47 x 5080).
  - Up to the 1,022nd solution it ran 33% faster than D4 (72.8 against 109.6 min).
  - The last two groups then took 75 min, an outlier (item 7 under Conclusions). That is why the
    total is no better than D4's.
- **Per dollar, counting all machine time** (boot, idle, and tasks cut off at the goal):
  - The 3090 cost $0.068 per 10^12 verified tries, the 5080 $0.080.
  - 20 of the 31 Salad 3090s ended early on their own, which fits their unsteadiness in the probes.
    The optimiser also swapped out 3 slow ones.

**Against phase 1 at D=56:** 3.9x faster (81 vs 313 min) for less than half the machine money ($10.73 vs
$23.50). The causes, in order:
1. More cards could be rented quickly: the Salad ramp and the Vast filters.
2. A cheaper card mix: most of the time on Salad batch.
3. The `shoup` kernel: per card in-task, +24% on Vast (0.703 vs 0.566 G/s) and +17% on Salad (0.707 vs 0.606).

## E. D=64

Per-card rates are from D5 (the new kernel) where it measured the card, otherwise from D2 and D4.

**Size.** D=64 needs on average 1.988e-3 x 2^64 = **3.67e16 tries**: 256x D=56, 4,100x D=52. That is
36,700 units of 10^12 tries.

**Run time is random.** The run ends when the last of 1,024 groups is solved, so its length is a sum of
1,024 waits. A simulation with the real group sizes gives a spread of 18% (one standard deviation); the
slowest 1 run in 100 needs about 1.6x the average tries. A budget therefore needs about +50-60% over the
average cost. (See also the end-phase question under Conclusions.)

**Cost per card**, from in-task rates measured live on Salad batch (machine time only; boot and the run's
end added about 13% in D2):

| Card (vendor) | Rate used, G/s | $/h | $ per 10^12 tries | D=64 machine $ | Card-hours |
|---|---|---|---|---|---|
| **RTX 3090 (Salad), new kernel** | 0.551 (D5, 67 tasks) | 0.09 | **0.045** | **1,670** | 18,500 |
| RTX 5080 (Salad), new kernel | 0.726 (D5, 108 tasks) | 0.15 | 0.057 | 2,110 | 14,000 |
| RTX 5090 (Salad) | 1.179 (D4, old kernel) | 0.25 | 0.059 | 2,160 | 8,600 |
| RTX 5080 (Vast bids) | 0.703 (D2, old kernel) | ~0.21 | 0.083 | 3,050 | 14,500 |
| RTX 3090 (Salad), old kernel | 0.326 (D4) | 0.09 | 0.077 | 2,820 | 31,300 |

**Time** depends on how many machines can be held. Salad listed about 52 RTX 3090s and over 200 RTX
5080s at batch priority:
- At today's Salad quota (about 50 machines): about **12 days** with 5080s (36 G/s) or **15 days** with
  3090s (28 G/s).
- With the quota raised to 250 (50 x 3090 + 200 x 5080, about 172 G/s): about **2.5 days**, about $2,050
  of machine time, about $2,350 with boot and end overhead. A budget cap of about $3,500 covers the
  slow tail.
- Adding Vast 5080 bids (about 32 offers) adds about 23 G/s at about 1.4x the price per try.

**What a D=64 run needs that D=56 did not:**
- The loop on an always-on host. A laptop that sleeps for days is not a home for it.
- The watcher heartbeat without a gap for the whole run, since Salad machines have no self-delete.
- A raised Salad quota.
- The billing tail measured first. It is provisional, and over thousands of machine-hours it matters
  less, but the per-hour rate must be confirmed against Salad's invoice.

## Conclusions

1. **Best tries per dollar today:** a Salad batch RTX 3090 on the new kernel.
   - In-task it costs $0.045 per 10^12 tries, against $0.057-0.059 for a Salad RTX 5080 or 5090.
   - Counting all machine time in D5, it costs $0.068 against the 5080's $0.080.
   - Vast is about 1.4x dearer for the same card (D2: $0.09 against $0.06), even with bids.
   - The 3090 is the less steady of the two. The 5080 has the larger stock (over 200 at batch,
     against about 50 3090s).
2. **The kernel gained the most per card:**
   - RTX 5080 from 0.57-0.61 to 0.71-0.78 G/s in-task (phase 1 eo to shoup).
   - RTX 3090 from 0.33 to 0.58 G/s (eo to shoup with the new key check).
   - Every kernel change is output-identical: checked GPU against CPU on every card, and every
     solution re-verified by `check_chain`.
3. **The vendor work gained the most per run:**
   - Salad's one-search ramp fills 48 machines in minutes.
   - Vast bids and unverified hosts add cheap supply.
   - Together with the kernel, D=56 went from 313 min and $23.50 (phase 1) to 81 min and $10.73 (D2).
4. **The optimiser picks the right card, slowly.** In D4 it found the 3090 was poor value and replaced
   it, but only as each 55-min task ended. Shorter tasks while rates are unknown, and priors that steer
   the warm start, are the two fixes (not built).
5. **Salad RTX 3090s are erratic.** All three probe boxes had 3-10x slow spells, and one lost its GPU.
   In the live runs their median rate held, so the average is good, but a long run should watch for
   and replace slow boxes.
6. **Tensor cores and SHA-1 tweaks are not worth a round.** The 2048-bit multiply on the normal cores
   is the right path on these cards.

7. **Are the slow endings real?** (`endphase-report.md` in the plan workspace.) Several D=56 runs
   spent a long time on their last groups. Pooled over 9 rotate runs, the end is not slower than the
   maths says:
   - With 10 or fewer groups open: 89 solutions against 87.9 expected.
   - Without D5, with 1-2 groups open: 16 against about 17.
   - The one outlier is D5's gap from the 1,022nd to the 1,023rd solution: about 8-9 expected hits'
     worth of tries passed with no hit on the two open groups (P about 2e-4 for that gap, about 4e-3
     after allowing for picking the worst of 18 such gaps).
   - Ruled out: hit delivery, the referee, the workers' solved-group lists, the key table (an offline
     copy of the GPU lookup finds all 4,194,813 keys), duplicate tries, and any group being hard.
   - While many groups were open, every card found hits at the predicted rate (93-104%). So D5's gap
     is most likely chance, but this is not proven.
   - The experiment that would settle it costs about $0.10: count the kernel's hits before the
     solved-group filter.
8. **A real bug found on the way:** a worker that restarts mid-task re-runs it and numbers its
   messages from 1 again, and the loop dropped the re-run's first messages as already seen.
   - It lost 58 hits on open groups across the four D=56 runs. Some of them were on groups that
     ended up among the last, so the bug lengthened those runs.
   - It also wasted the first run's work, about 3% of D5.
   - Salad restarted several D5 containers at once at 02:37.
   - **Fixed** on `fix/live-rerun-seq`, merged into `integ2/phase2` (2bf32a3). The loop now identifies
     a message by its number plus a SHA-256 of its content. A re-run's message is refereed once,
     counted (`rerun_messages` in `live/state.json`) and logged; an identical re-read is still never
     refereed twice, across loop restarts too.
   - The fix is loop-side only, so workers already deployed are covered.
   - Reviewed (crash windows simulated: no message refereed twice, none lost).
   - 7 new tests, each failing before the fix.
   - Left open:
     - A first run's lines written after the loop's last read are still lost when Salad restarts the
       container. Fixing that needs a worker change.
     - Messages delivered before the upgrade carry no content hash.

**Open items (deferred, none blocking):**
- The fence was not measured on sm_120, and the 4080/5090 were not rerun with the new key check.
- The on-card check 1 with multi-row fence buckets runs on the next probe.
- Salad's billing tail is still provisional (ask 1).
- The name "powchain" reads like crypto mining. Something like "modmul-sha-bench" would describe the
  benchmark better if it is published.

## Spend

Phase 2 spent **$67.34 of $100**, every row in `spend.md`:

| Workstream | $ |
|---|---|
| End-to-end runs D1-D5 | 63.16 |
| Vendor validation runs (B) | 1.55 |
| Hardware probes (A) | 1.12 |
| Kernel probes, shoup round (C) | 0.88 |
| Kernel probes, lookup round (C) | 0.64 |

Salad's share is provisional: in D4 and D5, 26-28% of the accounted cost is the assumed 1,860 s billing tail per
machine (ask 1).

## Asks for the user

1. **Salad:** look at Billing & Usage for runs `20261221-195857-f9f1d7` and `20261221-180908-dacfb4`,
   to see when billing stops after a delete. This calibrates the provisional 1,860 s tail: a quarter of a long
   Salad run's accounted cost, and most of a short one's.
2. **Salad:** ask support to raise the replica quota (about 45-50 left; one group per machine).
3. **RunPod:** only if RunPod is wanted at scale, a paid usage tier: $250/month allows 16 GPUs and
   $750/month allows 48. The payment comes back as credit.
4. **D=64:** a go/no-go with a budget. See section E.
