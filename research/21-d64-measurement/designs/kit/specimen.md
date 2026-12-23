# Specimen content: identical in every design candidate

Use this text and these numbers exactly. Do not add, round differently, or invent any number.
You may shorten sentences only where a design's genre demands it (for example a datasheet's
terse rows), never change a value. Superscripts: write 2^48.56 as 2<sup>48.56</sup>. Use the
real minus sign (−), the multiplication sign (×), and thin or non-breaking spaces where a
typographer would.

Data for the four figures is in `kit/timeseries.json` (figures 1, 2) and in the tables below
(figures 3, 4). Embed the data inline in the page (the page must be one self-contained file).

---

## Title block

- Title: **D=64 throughput measurement**
- Subtitle / one-line scope: Matches and solved groups against the expected law, cost per unit
  of work by card and provider, and scaling with table size and machine count.
- Programme window: 2026-12-22 19:40 to 2026-12-23 00:32 UTC (4.9 h used of a 16 h window)
- Spend: $100.58 of a $500 cap
- Runs: 36 (5 blocks)
- Status: complete; code in pull request #30 (not merged)

## Summary (the decision comes first)

At D=64 the matches follow the expected law, and the law is tight enough to plan with. The main
run (block 5) searched 2^48.56 tries in 99.6 minutes and found 1,537 matches against 1,505.3
expected: observed/expected 1.021 (95% interval 0.971 to 1.073).

Solved groups came out at 809 of 1,024 against 788.6 expected (95% band 762 to 815), +1.5 sd:
above expectation, within chance for one run.

Decision: stop early and plan from the law. Solving every group with N = 2^10 groups of
M = 2^16 keys costs about $192 (in-task) to $295 (with dead launches and billing tails) and
about 6.3 h on 135 RTX 5080 cards. With M = 2^12 it costs 16 times as much: $3,069 to $4,718
and 4.2 days, far over the $500 cap.

Key figures (show these prominently, once):
- observed/expected matches: 1.021 (0.971 to 1.073)
- solved groups: 809 observed, 788.6 expected
- cheapest cost: $0.053 per 2^40 tries (RTX 3090 on Salad; Salad price assumed)
- scaling slope: 0.979 (0.948 to 1.010) from 1 to 115 machines (1 = linear)
- spend: $100.58 of $500

## 1. Theory: the expected law

The workload is a benchmark used for general experiments: each try is one 2048-bit modular
multiplication followed by a hash, and the result is compared against a table of K = N × M
keys, arranged as N groups of M keys. Each key matches a given try with probability 2^−D.

- Expected matches after T tries: E[X] = T · K / 2^D, and X is Poisson distributed.
- A group is solved at its first match. After T tries, P(group g solved) = 1 − exp(−T · M_g / 2^D),
  so the expected number of solved groups is Σ_g (1 − exp(−T · M_g / 2^D)).
- Tries to solve a fraction f of equal groups: T_f = −ln(1 − f) · 2^D / M.
- Expected tries to solve all N groups: E[T_all] = (2^D / M) · H_N, where H_N is the N-th
  harmonic number (H_1024 = 7.509). Its standard deviation is 17% of the mean.
- Consequence: 90% of the groups cost 31% of the all-solved tries, and 99% cost 61%.

## 2. What was run

Five blocks, in this order, inside one window:

| block | purpose | UTC | runs | spend |
|---|---|---|---|---|
| smoke | end-to-end check of the scheduler (also block 2's first run) | 19:41–20:05 | 1 | $0.41 |
| 3 | table size K = 2^18 to 2^26 on RTX 5080, 3090, 5090 | 20:05–20:32 | 14 | $5.36 |
| 2 | card × provider × D (52, 64), 3 machines, 20 min | 20:32–21:03 | 15 | $5.51 |
| 4 | machine count 1, 4, 16, 64, max | 21:03–22:41 | 5 | $31.57 |
| 5 | main D=64 run | 22:41–00:32 | 1 | $57.73 |

Parameters of block 5:

| parameter | value |
|---|---|
| difficulty D | 64 |
| groups N | 2^10 = 1,024 |
| keys per group M | 2^16 |
| table size K | 2^26 (chosen by a rule fixed before block 3: largest K at ≥ 0.8× the 2^22 rate) |
| card | RTX 5080 |
| providers | Salad (batch priority) and Vast (on-demand, plus interruptible bids) |
| machines | 165 requested, 175 rented, 135 searching (51 Salad, 84 Vast) |
| stopping rule | stop at 1,537 matches (Poisson interval ±5%) |
| duration | 99.6 min |
| tries | 2^48.56 |
| cost | $57.73 |

## 3. Expected against observed (block 5 unless stated)

| quantity | expected | observed | ratio or test |
|---|---|---|---|
| matches | 1,505.3 | 1,537 | 1.021 (0.971 to 1.073) |
| solved groups of 1,024 | 788.6 (band 762 to 815) | 809 | 1.026 (0.993 to 1.061), +1.5 sd |
| fraction solved at 1.47 expected matches per group | 77.0% | 79.0% | — |
| per-line dispersion (variance/mean) | 1 | 0.994 | p = 0.68 |
| time-rescaling test, 20 bins | uniform | — | p = 0.28 |
| cumulative matches inside the 95% band | 104 of 104 minute marks | 104 of 104 | — |
| D=52, 26 runs pooled (2^47.62 tries, 260,761 matches) | ratio 1 | 1.002 (0.998 to 1.006) | all 26 runs' intervals contain 1 |

Figure 1. Cumulative matches against time, block 5. Observed step line; expected line; 95%
Poisson band. Data: `block5_matches_by_minute` (x = minute, or log2 cumulative tries).
Caption: "Observed matches stayed inside the 95% band at all 104 minute marks; the run stopped
at 1,537 matches, 2^48.56 tries."

Figure 2. Solved groups against time, block 5. Observed; expected; pointwise 95% band. Data:
`block5_solved_groups`. Caption: "94.4% of the 20,106 stat-line points lie inside the pointwise
band; all points outside are above it, between minutes 5 and 73. The points are serially
correlated, so this is a description, not a test."

## 4. Hardware against price (block 2)

Each cell is two runs of three machines (D=52 and D=64; speed does not depend on D, so they are
replicates). The range is the two runs' values. Per-run noise: 0.072 log2 on speed (about 5%),
4.5% on in-task cost.

| card | provider | $/h | rate, 2^x tries/s | in-task $ per 2^40 tries (range) |
|---|---|---|---|---|
| RTX 3090 | Salad | 0.09 (assumed) | 28.94 | 0.053 (0.052–0.055) |
| RTX 3090 | Vast | 0.169 | 28.80 | 0.106 (0.105–0.107) |
| RTX 4090 | Salad | no supply; both runs cancelled at $0 | — | — |
| RTX 4090 | Vast | 0.36–0.38 | 30.29 | 0.085 (0.084–0.087) |
| RTX 5080 | Salad | 0.15 (assumed) | 29.46 | 0.062 (0.058–0.066) |
| RTX 5080 | Vast | 0.233 | 29.43 | 0.095 (0.093–0.097) |
| RTX 5090 | Salad | 0.25 (assumed) | 30.32 | 0.057 (0.055–0.060) |
| RTX 5090 | Vast | 0.458 | 30.40 | 0.098 (0.098–0.099) |

Figure 3. In-task $ per 2^40 tries by card and provider: a dot per cell with its two-run range,
Salad and Vast distinguished. Caption: "Vast costs 1.5 to 2.0 times Salad for every card both
carry. Salad's side rests on its list price, which Salad does not let us check against a bill."

## 5. Scaling with machine count (block 4 and block 5)

| machines (alive, median) | aggregate rate, 2^x tries/s | efficiency vs 1 machine |
|---|---|---|
| 1 | 29.45 | 0.997 |
| 4 | 31.57 | 1.085 |
| 16 | 33.41 | 0.967 |
| 62 | 35.36 | 0.976 (estimated) |
| 94 | 35.97 | 0.980 (estimated) |
| 115 | 36.16 | 0.950 (estimated) |

(Efficiency = aggregate / (n × a single-machine reference rate). That reference itself has about
9% spread, so the efficiencies read 1 ± 0.1.)

Figure 4. Aggregate rate against machines, log-log (x = log2 machines, y = 2^x tries/s), with
the line of perfect scaling from the 1-machine point (29.45 + log2 n). Caption: "Slope 0.979
(0.948 to 1.010); 1 is linear. The laptop loop's tick grows 0.57 s per machine (73 s at 115),
the first limit past about 150 machines."

## Caveat (keep beside the numbers it qualifies)

Every Salad dollar rests on the assumption that the batch list price is what Salad bills and
that billing stops 1,860 s after deletion; Salad has no spend API, so neither was measured.
Matches were checked live (two per stat line) and at task verification, not re-checked
exhaustively offline.
