# Phase 1 report: live tasks and the powchain benchmark (2026-12-21)

**Status:** final (2026-12-22). Every run below ended in its goal and was re-verified by `check_chain`.

## The benchmark

Problem setup:
- There are 1,024 groups of 3,072-5,120 random 160-bit keys, plus a 2048-bit prime p.
- A try computes `h = SHA-1(v^b mod p)` for the next exponent b.
- It is a match when `h XOR k` ends in D zero bits, for any key k in any group.
- The first match in a group solves that group. Every key counts at every moment.
- The run ends when all 1,024 groups are solved.
- On average the job needs `1.988e-3 x 2^D` tries: 8.95e12 at D=52, 1.43e14 at D=56 and 3.67e16 at D=64.

How v works in the two modes:
- **Chain mode (the original design):** each accepted match changes v for every machine, and the laptop's referee
  publishes the new v. A machine keeps searching under the old v until the new one arrives, which takes one
  round trip of about 5-6.5 s.
- **Rotate mode (the user's decision, 2026-12-21):** v changes on its own every 30 s epoch:
  `v_e = 2 + SHAKE256("powchain-v:<key_seed>:<e>") mod (p-3)`, which never repeats. Machines switch on their
  own clocks. A claim is valid for its epoch's v whatever the clock says. The referee only records who
  solved each group first. There is no round trip per match.

## Results

All D=52 runs below solved all 1,024 groups. `check_chain` re-verified every accepted solution
independently: 0 errors in every run.

| Run | Mode | Cards | Code | Time to goal | Spent | Messages | Wasted messages |
|---|---|---|---|---|---|---|---|
| run 1 `20261221-155101-46f3a2` | chain | 12 x RTX 4080 (Vast) | mont32 | 141 min | $5.83 | 26,544 | 15,916 stale + 9,604 already solved |
| R1 `20261221-170017-4d5868` | rotate | 14 x RTX 5080 (Vast) | mont32 | 27.5 min | $2.27 | 1,056 | 32 already solved |
| run 3 `20261221-172815-265d20` | rotate | 22 x RTX 5080 (17 Vast, 5 Salad; 30 asked) | mont32 | 22.9 min | $2.97 | 1,059 | 35 already solved |
| scale `20261221-180908-dacfb4` | rotate | 32 x RTX 5080 (Salad batch) | eo | 18.0 min | $3.29 ($0.81 machine time) | 1,060 | 18 already solved |

Run 1, in chain mode, needed 26.7e12 verified tries: 3.0x the average for D=52. That waste is the cost of
searching under a v that had already been replaced.

**Spent** is the lab's own accounting: billed $/h x time, plus a billing tail per machine.
- Vast's billed price is read from its listing.
- Salad's tail of 1,860 s is provisional, because Salad has no spend API. It makes up most of the
  scale run's $3.29.

**Mode comparison at D=52** (rotate runs vs run 1):
- 5-8x faster.
- About half the money.
- About one message per solution, instead of about 26 per solution.
- Search time for the rotate runs came out at or under the search-alone prediction. R1: 1,567 s against
  a predicted 1,756 s.

### D=56 (rotate)

Run `20261221-175959-dcc264`: RTX 5080s (21 rented over the run: 16 Vast, 5 Salad batch; RunPod had
none), eo kernel, 300 tasks of 2^40, budget $25.

| Figure | Value |
|---|---|
| Result | **succeeded**: all 1,024 groups solved; `check_chain` ok (1,024 solutions, 0 errors, 186 tasks checked) |
| Time to goal | 312.6 min (18,753 s from version 0 to the last solution) |
| Search-alone prediction at the measured fleet rate (11.8 G tries/s) | 11,217 s (187 min) |
| Messages | 1,026 (1.00 per solution; 2 already solved) |
| Verified tries | 204.5e12 (1.43x the D=56 average of 1.43e14) |
| Speed per card, in-task median | 0.606 G/s (Salad), 0.566 G/s (Vast) |
| Latency, medians | up 2.6 s (Salad) / 2.4 s (Vast); down 1.9 s / 2.2 s |
| Spent (lab accounting) | **$24.55** of the $25 budget; machine time $23.50 (Vast 78.3 card-hours $19.63, Salad 25.8 card-hours $3.87) |

What happened:
- 1,021 groups were solved in 184 min, close to the prediction. The last 3 groups then took 2 h 8 min.
  At the fleet's rate the last 3 are expected to take about 46 min, so this was a slow draw, not a fault:
  each group is solved at an exponential random time, and the last few dominate the run's length.
- The budget nearly ran out. From 23:03 UTC the loop could no longer extend 4 machines' slices and
  let them go; the goal came at 23:12 with $0.45 left. A larger budget margin would have been safer.
- The Salad listing on the watcher failed briefly three times; each time the loop left Salad offers
  out until a fresh heartbeat came back (about a minute), as designed. No machine was affected.
- Phase 2's D2 run reached the same goal in **81 min** for **$10.73** of machine time, on 48 cards with the
  faster `shoup` kernel and the vendor fixes (`phase2-report.md`).

## Speed per card (tries per second, measured inside tasks)

| Card | Vendor | mont32 kernel | eo kernel | $/h billed | Tries per $ (machine time, eo) |
|---|---|---|---|---|---|
| RTX 4080 | Vast | 0.385 G/s | 0.55 G/s (probe) | ~$0.22-0.27 | ~8e12 |
| RTX 5080 | Vast | 0.45-0.51 G/s | 0.63 G/s (R0b, in-task) | $0.18-0.38 | ~10e12 |
| RTX 5080 | Salad batch | 0.517 G/s | ~0.63 G/s | $0.15 | ~15e12 |
| RTX 5080 | RunPod | 0.561 G/s (probe) | | $0.39 | |

The `eo` multiplication kernel keeps the same 32-bit arithmetic but pairs the carry chains so the
registers don't need re-alignment.
- Probes measured it +28% on the RTX 5080 and +42% on the RTX 4080.
- In a live run the RTX 5080 went from 0.462 to 0.633 G/s, +37%.
- Results are identical to the CPU reference, checked on every probe (check 1, a state sample and an
  edge-value selftest).

## Latency (rotate runs, medians)

| Direction | Vast | Salad |
|---|---|---|
| Up: hit found -> referee | 2.4-2.5 s | 2.4-2.7 s |
| Down: new state published -> machine | 1.8-2.1 s | 1.7-1.8 s |

## Findings

1. **Chain mode is round-trip-bound at D=52.**
   - Each swap costs a 5-6.5 s round trip on top of the search.
   - Machines keep searching under a v that has already been replaced, so 60% of the messages were stale.
   - Rotate mode removes the round trip from the critical path.
2. **Cards don't scale linearly on short runs; boot time and the rent ramp dominate.**
   - Results: 14 cards took 27.5 min, 22 cards 22.9 min, 32 cards 18 min.
   - Most cards start in 80-230 s; some take 10-13 min, and one never started and was dropped after
     the 20-min allowance.
   - Salad gives 4 cards per search, with a search about every 2 min, so 32 cards took 14.5 min to rent.
3. **Salad is the cheapest per try.**
   - At batch priority it costs $0.15/h per RTX 5080, against $0.18-0.38 on Vast, at the same speed and
     latency.
   - Its container starts 15 s after create.
4. **Supply:**
   - Vast had about 18 RTX 5080 offers and very few RTX 4080s.
   - RunPod had almost no RTX 4080 or 5080 stock, and its RTX 5080 cost $0.38-0.39/h.
   - Salad showed 46-89 RTX 5080s at batch priority and 588 at low priority.

## Bugs found and fixed (all reviewed; tests added)

- Salad boot never worked on CUDA base images (no curl, wget or python3). The command now
  `apt-get`s python3 when needed. Live-verified.
- A fixed fleet was capped at the optimise-mode default `--max-machines 20`. A fleet asking for 30 got 20.
- The live pass was blocked behind the loop's ticks. It now runs on its own thread, and the referee log is
  chunked.
- A stop reached in the middle of a tick was not applied by that tick.
- `check_chain` read `state` instead of `referee_state`.
- Final-review fixes:
  - per-provider and per-machine latency tables in the report;
  - a restart is refused if the referee file changed, or if the live files are gone;
  - docs fixes; `MAX_MATCHES` set to 8192.
- Rotate mode review fixes: a deterministic winner tie-break, and chain mode ignores `rotate_s`.

## Spend

- Phase 1 spend: **$42.50 of $100** (`spend.md`, Phase 1 table, with the 5 duplicated probe rows counted once; includes the watcher droplet, $0.12 over 13.3 h, deleted 2026-12-22 04:27 UTC).
  The D=56 run was $24.55 of it.
- The watcher droplet costs ~$0.009/h and is deleted at the end of phase 2, because Salad runs need its
  heartbeat.

## D=64

At the best measured rate (RTX 5080, eo, Salad batch, about 15e12 tries per $):
- **Work:** D=64 needs about 3.67e16 tries. That is about 16,000 RTX 5080 card-hours.
- **Cost:** about $2,400 at Salad batch prices.
- **Time:** about 7 days on 100 cards.

Phase 2 redid this with measured numbers for more cards, vendors and kernels: see `phase2-report.md`,
section E. A D=64 run needs the user's go-ahead; it is not part of either $100 budget.
