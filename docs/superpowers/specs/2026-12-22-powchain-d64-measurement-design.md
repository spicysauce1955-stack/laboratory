# Powchain D=64 measurement programme: design

**Status:** draft for the owner's approval (2026-12-22). Branch `feat/powchain-measure`, based on
`feat/powchain-hit-stats` (e79e2de).
**Units:** powers of 2 throughout. Work is in tries (2^x), money in $ per 2^40 tries (one task),
and rates in 2^x tries/s. Times are in minutes and hours.

## 1. Intent

The owner wants to measure **matches as a function of time** for the powchain workload. One try
is a 2048-bit modular multiplication, then SHA-1 of the 256-byte result, then a check of its low
D bits against K = N × M keys. The programme measures how that rate depends on three things:

1. **Hardware:** each card type's rate and its rate per dollar.
2. **N and M:** the number of groups and the size of each group.
3. **The number of machines:** whether the rate grows linearly with fleet size, and where the lab
   bends that line.

D=64 is the main concern; D=52 is also in. Runs do **not** go to "every group solved". Each one
runs only until its result is more than sufficient (§5). This is a measurement programme, not a
race to finish D=64.

### Why this design and not the obvious one

Per try, a match happens with probability K / 2^D. So the expected matches(t) curve is fixed by
the tries done: E[matches(t)] = tries(t) × K / 2^D. Tries are measured exactly every 30 s from the
stat lines built in item 2. That gives two different kinds of measurement:

- **Speed and cost.** A setup's tries/s, $/h and matches per $ are measured precisely in minutes.
  Matches add nothing to precision here.
- **The match law itself.** Do observed matches follow tries × K / 2^D, at D=52 and at D=64, for
  every card, table size and fleet size? This needs matches, and matches at D=64 are rare. With
  today's table (K = 2^22) an RTX 5080 (2^29.45 tries/s) finds one match per ~2^12.55 s, about
  100 min. At D=52 it finds one every ~1.5 s.

## 2. Goals, non-goals, anti-goals

**Goals.**
- Per card × vendor, give each of these with an interval and n:
  - sustained tries/s, $/h billed, and matches per $ on three cost bases;
  - boot time and machine lifetime.
- Per K = N × M, give:
  - tries/s per card;
  - the observed/expected match ratio;
  - the K that maximises matches per $ for each card.
- Per fleet size, give:
  - total tries/s against machine count, and efficiency = total / (n × single-machine rate);
  - up and down live latency;
  - loop tick and pass times.
- At D=64, show that the pooled match rate equals tries × K / 2^64 to within **±5% at 95%**, and
  draw matches(t) against the expected curve.
- All raw data logged, so every number can be re-derived by a script.

**Non-goals.**
- Solving all groups at D=64.
- New GPU kernels.
- RunPod.
- An always-on loop host: the 16 h window runs on the owner's laptop.
- Changing the lab's defaults.

**Anti-goals.** Any of these makes the programme a failure even if it runs:
- spending past **$500**;
- touching anyone else's rentals, droplets or experiments;
- results that mix clocks or cost bases, or show an assumed value (the Salad billing tail) as
  measured;
- presenting one machine or one run as an effect;
- a D=64 match rate inflated or deflated by a defect that item 2 has not ruled out.

## 3. Constraints

**Money and time:**
- **$500 accounted**, a hard cap for the whole programme. Item 2's runs (cap $91) come out of
  separate money.
- **One continuous 16 h window** with the laptop awake. It starts after block 1 is built and
  reviewed.

**Fleet:**
- Salad (batch, about 48 replicas under the current quota) and Vast (bids and unverified hosts
  allowed), used together to raise machine counts.
- A fleet watcher must be live for any Salad run. Deploy it at the window's start and delete it at
  the end.

**Gate from item 2 (decided before the window, not during it):** the 16 h window opens only after
item 2's verdict, and after any fix that verdict calls for.
- Item 2 is already running (2026-12-22) and finishes well before block 1 is built. So it never
  competes with blocks 2-4 for Salad's quota or the laptop.
- No automated go/no-go is needed inside the window.
- Blocks 2-4 measure the observed/expected match ratio directly anyway.

**Standing rules:**
- No secrets in the repo, logs or manifests.
- Tests never touch real infrastructure.
- No pattern-based process kills.
- At most 5 concurrent agents.
- Vast API calls at least 2 s apart.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| **A** | Every setup gets a ~20 min D=64 run, for speed, and a short D=52 run, for its match rate. One long pooled D=64 run tests the match law at D=64. | Cheap (≤ ~$460) and fast (16 h). D=64 per-setup match rates are inferred from tries plus the D=52 law, not counted. | **Chosen by the owner** (2026-12-22) |
| B | Every setup at D=64, each run until 2^8.6 matches (±10%). | Direct, but about $80-100 per setup and ~$3k in all, at ±10% only. | Rejected: cost |
| C | One big mixed D=64 run. | Saves boots and tails, but cannot vary K (one table per run) or fleet size cleanly. | Rejected: cannot answer N/M or scaling |

## 5. The experiments (the 16 h window)

### Block 2: hardware (hours 0-3, alongside block 3)

- **Setups:** RTX 3090, 4090, 5080 and 5090 on Salad and on Vast, so 8 setups. **Vast here is
  on-demand only**, with no bids: with n=3, a mix of bid and on-demand prices and preemptions
  could not be separated afterwards. Blocks 4 and 5 allow bids, recorded per machine. Each is a fixed
  fleet of **3 machines**, for box-to-box spread. Setups the market cannot supply on the day are
  recorded as such and skipped.
- **Runs:** each setup runs once at D=64 and once at D=52, with K = 2^22 (N = 2^10, M from 3,072
  to 5,120, today's table).
- **D=64 run:** at least 20 min of steady searching per machine after its first task starts. It
  gives tries/s; any matches are recorded.
- **D=52 run:** stops when its matches reach 2^10.6 (±5%) or after 20 min.
- **Cost:** about $10.

### Block 3: key table (hours 0-3, alongside block 2)

- **K sweep:** K = 2^18, 2^20, 2^22, 2^24 and 2^26 (N = 2^10, M = K / 2^10, fixed group size).
  Each K on each Salad card type that is in supply (3090, 5080, 5090; 4090 if available),
  3 machines each.
- **Split at K = 2^22:** (N, M) = (2^6, 2^16), (2^10, 2^12) and (2^14, 2^8), on the RTX 5080 only.
  This shows whether the split matters when K is fixed (expected: no).
- **Runs and stop rules:** D=52 for the match ratio, same stop rule as block 2. Tries/s comes from
  the same runs, since speed does not depend on D (see §7).
- **Cost:** about $20.
- **What its result feeds:** the K at which each card gives the most matches per $. If a larger K
  keeps most of its speed, block 5 uses it: matches per try grow with K, so the D=64 match law is
  reached sooner and cheaper.

### Block 4: number of machines (hours 3-5)

- **Ladder:** RTX 5080 fixed fleets of 1, 4, 16, 64 and *max* machines. Max is Salad's ~48 plus
  as many Vast 5080s as can be rented, target ~160.
- **Runs:** each rung is a separate run at D=52 with K = 2^22, so real hit traffic flows. It
  measures at least 15 min of steady state after its ramp.
- **What it measures:** total tries/s, efficiency, up and down latency, loop tick and pass times,
  R2 errors, ramp time and dead launches.
- **Cost:** about $25-30.

### Block 5: the long D=64 run (hours 5-16)

- **Fleet:** **one fixed RTX 5080 run across Salad and Vast** (`--providers salad,vast
  --accelerators RTX5080:1`, as D2 did). The target is the most 5080s the market gives, about 48
  Salad plus about 30-40 Vast. One model means one referee, and so one live stop rule.
- **More cards:** if the money and the window leave room, a second fixed run on another model
  (Vast RTX 5090, or Salad RTX 3090) may run beside it. It is pooled only in the analysis, and the
  stop rule belongs to the main run.
- **Settings:** K from block 3's result, defaulting to 2^22. `stat_every=1`. Vast bids allowed.
- **Stop rule:** the main run's matches reach ±5%, about 2^10.6 matches. Caps: 11 h and **$400**.
- **Expected outcome at about 85 machines:**
  - K = 2^22: about 500 matches in 11 h (about ±9%).
  - K = 2^24, if it keeps about 80% of its speed: about 1,600 matches, so ±5% in about 10 h.
  - With a second run beside it, proportionally more.

*(Builder-check call: a fixed fleet takes one GPU model. A multi-model fixed mode would be a lab
change, and optimise mode never holds a stable fleet. So the main run is single-model.)*

### The schedule and the money

| Block | Hours | Cap |
|---|---|---|
| 2 + 3 | 0-3 | $40 |
| 4 | 3-5 | $40 |
| 5 | 5-16 | $400 |
| Margin | | $20 |

- Before each launch, the orchestration script reads the lab's own spend for the programme's runs.
  It refuses to start a run whose budget would take the total past $500.
- If a block finishes early, the next one starts early.
- If the window ends with block 5 still running, block 5 stops at 16 h regardless.

## 6. What is measured and logged

**Per machine, every 30 s** (stat lines from item 2, extended):
- epoch, tries (exact), rows and owners (every match, whatever the solved state);
- the matches as [epoch, b, i, j] (list capped, count exact);
- GPU SM clock, memory clock, temperature, power and throttle reasons, from `nvidia-smi`
  (recorded as null where it is not available);
- the worker's wall time.

**Per machine:**
- card, vendor, billed $/h;
- boot timeline (rent → ready → first task), lifetime, end reason (from `fleet_decisions.jsonl`
  and state).

**Per run:**
- every setting: D, N, M, K, key and prime seeds, kernel impl and lookup, image, lab commit;
- every message's payload (item 2's call-line `payloads`);
- loop tick and pass durations;
- up and down latency samples (the outbox `read_at` and `seen` records already carry them);
- accounted $ with the tail shown separately.

**Matches are verified twice:**
- The referee re-checks up to 2 listed matches per stat line live (one `pow` and SHA-1 each).
- An offline checker re-checks every listed match after the run.

## 7. What gets built (block 1, before the window, $0)

1. **Measuring mode for the referee** (`mode=measure`).
   - Every match counts, and there is no solved mask.
   - Its `public` value is the running totals. Changing it every pass also exercises the down
     path.
   - It ends the run (`done`) on the stop rule. That rule is: either matches ≥ the target and the
     95% half-width ≤ the target fraction, or the time or tries caps are reached. Elapsed time is
     taken from message receive times, so the referee stays pure.
   - Budget and timeout remain the lab's own caps.
2. **Worker side in measuring mode:**
   - no hit lines, only stat lines, which carry the match lists (capped, exact counts) and the GPU
     telemetry;
   - the item 2 line-budget rule still holds.
3. **Large key tables.** Today `derive.Run` builds a Python dict of every key. That cannot reach
   2^24-2^26 keys on a rented box.
   - Build the GPU table (lows, owners, bitmap, fence) directly with numpy, without the dict.
   - Measure build time and RAM at 2^24 and 2^26.
   - If 2^26 does not fit the boxes' RAM or a 5 min build, the K sweep stops at 2^24 and the
     report says so.
   - Equal group sizes are already supported (`group_size=M-M`).
4. **Loop capacity for ~160 machines.** Every scheduled tick rewrites every machine's assignment,
   8 PUTs at a time at ~1.5 s each. At 160 machines that is ~30 s of a 30 s tick, before reads.
   - Make the R2 concurrency configurable.
   - Build a **load harness** in which simulated workers on the laptop write real R2 objects,
     160-256 of them, with no GPUs or rentals. R2 operations cost cents.
   - Measure tick time, pass time and latencies.
   - Choose settings that keep a tick under its interval at 256 machines.
   - The harness is a script, not a pytest test (tests never touch R2).
5. **Analysis tooling** (`scripts/powchain_measure.py`). It reads a run's files and writes tidy
   CSVs and figures:
   - matches(t) against the expected curve, with a Poisson time-rescaling check;
   - per-setup speed and cost tables with intervals;
   - observed/expected per K;
   - the scaling curve and latency against fleet size.
   Every number is labelled measured, derived, estimated or assumed.
6. **Orchestration** (`scripts/powchain_programme.py`). It launches each block's runs with their
   caps, checks the $500 ledger before each launch, and writes a programme log.

**Speed does not depend on D.** The kernel path is the same: the bitmap uses F = min(D, ...)
bits, chosen by K, and the fence uses min(16, D) bits. That holds for D=52 and D=64 at every K
here, and block 2's paired D=52/D=64 runs check it.

## 8. Risks and what the plan does about them

| Risk | What happens |
|---|---|
| Item 2 finds a defect | Block 5 waits for the fix; blocks 2-4 still run. |
| Salad or Vast supply short on the day | Fleets are smaller and the report says so. The ±5% target may not be reached in 11 h; the run stops at its caps and reports the precision it got. |
| Salad billing tail (assumed 1,860 s) | Shown separately. The owner can calibrate it from Salad's Billing & Usage page at any time. |
| Laptop sleeps | The watcher ends Salad machines after 15 min of loop silence, and Vast workers end themselves. The runs lose time, not money. |
| The loop cannot keep up at ~160 machines | The load harness finds this before the window. Block 5 is capped at what the harness proved. |
| Box-to-box spread (3-15%) | At least 3 machines per setup, with intervals across machines. |

## 8a. Definitions

- **Cost bases** (as in the 2026-12-22 audit), each per 2^40 tries:
  - **in-task**: billed $/h divided by sustained in-task tries/s;
  - **all rented time**: machine $ divided by tries searched (boot, idle and dead launches
    included);
  - **all rented time + k x tail**: the same plus k times the assumed billing tail, for k = 0, 1
    and 2 (Salad 1,860 s, Vast 600 s; assumptions, shown separately).
- **Billed price:** Vast's `dph_total` (a bid rental bills bid + storage); Salad's batch list
  price, assumed to be what Salad bills.

## 8b. Several runs at once

Blocks 2-4 run several fixed runs side by side, each with its own loop on the laptop.
- **Vast's 2 s spacing must hold across processes.** It is per process today. Block 1 adds a
  user-global file-lock limiter, or the orchestration script staggers the runs' Vast phases.
- **The load harness (§7.4) must test the real shape:** several loops sharing the laptop,
  totalling about 160-256 machines, as well as one large loop.

## 9. Left to the builder

- Exact file and function names.
- The stat-line schema extension, within the 4,096-byte line limit.
- How the orchestration script sequences runs within a block.
- Figure styling (follow the dataviz rules).
- The exact live-verification sample.
- How `nvidia-smi` is invoked.
