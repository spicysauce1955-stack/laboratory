# D=64 throughput measurement: results

Programme window 2026-12-22 19:40 to 2026-12-23 00:32 UTC (4.9 h). Every number below is in `facts.json`, produced by `derive_facts.py` from the saved analysis outputs; `data/` holds the figures and small tables. Kinds: measured, derived, estimated, assumed (a Salad list price or a billing tail is behind it) or projection. Intervals are 95% unless stated.

## The answer

At D=64 the matches follow the expected law, and the law is tight enough to plan with. Block 5 (RTX 5080, Salad and Vast, K = 2^26, N = 2^10 groups of M = 2^16) searched 2^48.56 tries in 99.6 minutes and found 1,537 matches against 1,505 expected: observed/expected 1.021 (95% interval 0.971 to 1.073, derived, n = 1,537). The interval is ±5% because that was the stopping rule. The counts also have the right shape. Per-line dispersion is 0.994 (p = 0.68), the time-rescaling test over 20 bins gives p = 0.28, and the cumulative curve sat inside its 95% band at all 104 minute marks ([figure](data/block5/matches_t.png)). Pooled over the 26 D=52 runs (2^47.62 tries, 260,761 matches), the ratio is 1.002 (0.998 to 1.006), and all 26 runs' own intervals contain 1. So the law holds to about ±0.5% where there are enough matches to say, and D=64 agrees with it to the ±5% we paid for. Nothing at D=64 behaves differently from D=52 except that it needs 2^12 times more tries per match.

Solved groups are the measure the owner cares about, and they track the law less cleanly. At the end 809 of 1,024 groups were solved against 788.6 expected (band 762 to 815; ratio 1.026, 0.993 to 1.061; derived). That is +1.5 sd. Through the run the observed curve ran above expectation: 94.4% of the 20,106 stat-line points are inside the pointwise band, and all of the 5.6% outside are above it, between 5 and 73 minutes ([figure](data/block5/solved_groups_t.png)). After the first 100 expected solves the largest excursion is +2.3 sd. One trajectory has strongly serial points and a pointwise band, so this is not a test, and the match count itself (+0.8 sd) shows no excess. I read it as one fluctuation. A bias of up to a few percent in solved groups cannot be excluded from this run alone. At 1.47 expected matches per group the law predicts 77.0% solved; 79.0% was observed.

The decision this implies: stop early, as the owner suggested, and plan from the law. Solving a fraction f of the groups costs −ln(1−f)/λ tries with λ = M/2^D. Solving every group costs (2^D/M)·H_N, so 90% costs 31% of that and 99% costs 61% (projection). The projection section turns this into card-hours and dollars. The headline: at (N, M) = (2^10, 2^16) all groups solve for about $190 to $295 and about 6 h on 135 cards. At M = 2^12 the same N costs 16 times as much, roughly $3,100 to $4,700 and 4 days, far over the $500 cap.

## Hardware against price

Block 2 ran each card on each provider twice (D=52 and D=64), three machines per run, 20 minutes. Per-try speed should not depend on D, so the two runs serve as replicates. Seven card × provider pairs have both runs. They differ by at most 0.18 in log2 rate (13%), and the per-run noise is 0.072 log2 (about 5%) on speed and 4.5% on in-task cost (derived, n = 7 pairs). Two single runs therefore differ by more than 13% in in-task cost only about one time in twenty from noise alone. Across 262 machines the per-machine spread is 0.127 log2 (9%), and a three-machine median has sd about 0.09 log2. Each cell below is two runs (six machines); the range is the two runs' values, not an interval.

| card | provider | $/h | rate, 2^x tries/s | in-task $ per 2^40 tries | rented + tail, $ per 2^40 (two runs) |
|---|---|---|---|---|---|
| RTX 3090 | Salad | 0.09 (assumed) | 28.94 | 0.053 (0.052 to 0.055) | 0.135 to 0.161 |
| RTX 3090 | Vast | 0.169 | 28.80 | 0.106 (0.105 to 0.107) | 0.182 to 0.204 |
| RTX 4090 | Salad | no supply, both runs cancelled at $0 | | | |
| RTX 4090 | Vast | 0.36 to 0.38 | 30.29 | 0.085 (0.084 to 0.087) | 0.161 to 0.253 |
| RTX 5080 | Salad | 0.15 (assumed) | 29.46 | 0.062 (0.058 to 0.066) | 0.165 to 0.269 |
| RTX 5080 | Vast | 0.233 | 29.43 | 0.095 (0.093 to 0.097) | 0.175 to 0.211 |
| RTX 5090 | Salad | 0.25 (assumed) | 30.32 | 0.057 (0.055 to 0.060) | 0.172 to 0.344 |
| RTX 5090 | Vast | 0.458 | 30.40 | 0.099 (0.098 to 0.099) | 0.162 to 0.298 |

Within Salad, 3090, 5080 and 5090 are 0.053, 0.062 and 0.057 in-task: the spread is 16%, close to the noise bound, so I would not rank them. Within Vast the 4090 (0.085) is ahead of the 5080 (0.095), 5090 (0.099) and 3090 (0.106); only the 3090's gap to the 4090 (25%) clearly exceeds noise. The provider difference is large and real in this data: Vast is 1.5 to 2.0 times Salad in-task for every card both carry. Salad's side rests on its assumed batch list price, so the factor inherits that assumption.

The with-tail columns are not usable for ranking. They assume a 1,860 s Salad tail and a 600 s Vast tail on 20-minute runs, so the tail is most of the bill and the two replicate runs differ by up to 2.0 times (per-run sd 31% in ln units, assumed). Block 5 is the better test of the same question because it is long, concurrent and large. Both providers ran at once on the same card: Salad 51 searching machines, Vast 84.

| block 5, RTX 5080 | Salad | Vast |
|---|---|---|
| rented / searching | 84 / 51 (61% yield) | 91 / 84 (92% yield, 18 as bids) |
| rate, 2^x tries/s | 29.44 (29.38 to 29.47) | 29.34 (29.32 to 29.36) |
| in-task, $ per 2^40 tries | 0.063 (0.061 to 0.066), assumed | 0.119 (0.112 to 0.126) |
| all rented, no tail | 0.095 (0.088 to 0.106) | 0.151 (0.142 to 0.164) |
| all rented + tail | 0.132 (0.119 to 0.152), assumed | 0.172 (0.161 to 0.186), assumed |

Vast/Salad is 1.89 (1.77 to 2.02) in-task and 1.30 (1.13 to 1.49) once dead launches and tails are paid. Salad's cost advantage shrinks because 39% of the Salad machines rented never searched, against 8% on Vast. For the whole fleet of 135 searching cards the cost is 0.100 in-task (0.077 to 0.108) and 0.153 with one tail (0.143 to 0.166) per 2^40 tries (assumed). The speed of the same card on the two providers is the same to within 7%.

## N and M

The rate depends on K = N × M only weakly, and not at all on how K is split, within what was measured. On Salad, the 5080 in block 3 ran at 2^29.45, 29.59, 29.37, 29.47 and 29.34 tries/s for K = 2^18, 2^20, 2^22, 2^24 and 2^26: ratio 0.98 between 2^26 and 2^22. This is the figure behind the pre-registered rule (threshold 0.8×), which chose 2^26 for block 5. Each point is one run of three machines, so the larger runs are the better evidence. 51 Salad machines at 2^26 against 44 at 2^22 give 1.04 (0.96 to 1.08). On Vast, 84 machines at 2^26 against 20 at 2^22 give 0.94 (0.86 to 0.97), but those are different hosts at a different hour. Over all 5080 machines, 2^26 is 4% slower than 2^22 (0.960, 0.942 to 0.977, n = 343, derived; runs are not independent). So at 2^26 the 5080 loses a few percent at most.

The 3090 does lose. Its three-machine runs read 29.06 at 2^22, 28.96 at 2^24 and 28.77 at 2^26, a ratio of 0.81 (about 19% down; crude interval 0.75 to 1.07 from three machines each). Against all 18 earlier 3090 machines (K up to 2^24) the 2^26 machines are 11% slower (0.893, 0.818 to 0.976). I would call it a real drop of 10 to 20% on the 3090, with the cause (table size against memory or cache) untested. The 5090 was only taken to 2^24 and is flat (1.08 against 2^22, one run each).

At fixed K = 2^22 on the 5080, three splits gave 29.56 (N = 2^14, M = 2^8), 29.37 (2^10, 2^12) and 29.40 (2^6, 2^16). The two larger-M splits agree to 2%. M = 2^8 is 14% faster, which is 2.1 sd of a three-machine median: suggestive, not established. In terms of the owner's question, raising M or N did not slow the 5080 down.

What N and M change is the yield per dollar. Expected matches per dollar equal K/2^D times tries per dollar, so at fixed D they scale with K × rate. The log-log slope of matches per $ against K over 2^18 to 2^26 is 0.98 (0.93 to 1.03, n = 5) for the 5080 and 0.97 (0.92 to 1.02) for the 3090, both consistent with 1 (Salad price assumed). For the goal of solving all N groups at fixed N, cost scales as 1/M, so larger M is cheaper until the rate drops, and 2^26 is the largest K measured.

## Machines

Aggregate rate is close to linear in fleet size over 1 to 115 machines. On the log-log scale the slope is 0.979 (0.948 to 1.010, n = 6 fleets), where 1 is linear. The aggregate was 2^29.45 tries/s at 1 machine, 2^31.57 at 4, 2^33.41 at 16, 2^35.36 at 62, 2^35.97 at 94 and 2^36.16 at 115 (block 5's median alive, mixed providers). Per machine this falls from 2^29.45 to 2^29.32, 9% over the range. The reference is a single machine, whose own spread is about 9%, so the reported efficiencies (0.997, 1.085, 0.967, 0.976, 0.980, 0.950) are about 1 ± 0.1. The last three are estimated because no one-machine reference of the same setup exists. The fleets rented 1, 5, 17, 66 and 113 machines (nominal 1, 4, 16, 64, max). The max rung asked for 165, rented 113 and had 101 searching, with 94 alive in the steady minutes, so the "94 of 165" in the ledger notes counts alive machines and not rentals. Block 5 rented 175 machines in total (165 requested) and reached 135 searching.

Live latency is flat in one direction only. The time for a published version to reach a worker stays at 1.9 to 2.7 s (median). The time for the referee to receive a line grows from 1.9 s with 4 machines to 5.0 s with 115, and the lab's median live pass grows from 0.2 s to 1.9 s. None of this limited the run: 20,106 lines were judged with zero invalid and a 1,534-of-1,537 live check count with no bad ones.

The real limit is the laptop loop. Its median scheduled tick grows at 0.57 s per machine (0.52 to 0.61, R² = 0.997): 6.4 s at 1 machine, 43 s at 62, 58 s at 94 and 73 s at 115 (95th percentile 98 s at 115, 142 s at 94). A straight line gives 84 s at 135 and 177 s at 300 (projection, untested). It has not hurt the throughput so far, but a fleet well past 150 would need the loop made cheaper or sharded before it is trusted.

## Projection: the owner's real goal

The expected tries to solve every group is (2^D/M) × H_N. Equal-size groups make each group's first match an independent geometric waiting time, so the slowest of N groups takes (2^D/M)·H_N tries on average (H_1024 = 7.509; the numerical integral agrees). The spread is wide: the standard deviation is 17% of the mean. If group sizes vary the integral over the individual M_g replaces the formula, and sizes evenly spread over 3,072 to 5,120 cost 8% more than the mean size, a correction that block 5's equal groups do not need. The conversion uses block 5's measured per-card rate (2^29.36 tries/s, n = 135) and its dollars per 2^40 tries. The in-task price is the cost of tries performed. The rented-plus-tail price also pays for dead launches, boot and one assumed tail per machine at roughly 90-minute machine lives. A campaign with longer machine lives would pay less of those, so the true cost lies between the two.

| D=64, N = 2^10 | M = 2^12 (K = 2^22) | M = 2^16 (K = 2^26) |
|---|---|---|
| tries to solve all, 2^x (95% spread of the random completion) | 54.91 (54.49 to 55.41) | 50.91 (50.49 to 51.41) |
| tries for 90% / 99% solved, 2^x | 53.20 / 54.20 | 49.20 / 50.20 |
| card-hours, RTX 5080 | 13,640 (10,230 to 19,270) | 853 (639 to 1,205) |
| wall at 135 cards | 101 h (76 to 143), 4.2 days | 6.3 h (4.7 to 8.9) |
| cost in-task | $3,069 (2,300 to 4,335) | $192 (144 to 271) |
| cost all rented + tail | $4,718 (3,536 to 6,665) | $295 (221 to 417) |
| Salad only, in-task / with tail | $1,937 / $4,070 | $121 / $254 |

Intervals are the spread of the random completion time, with the price held at its point value. The price's own 95% interval, at the expected tries, adds about ±13% on the in-task number ($149 to $208 for M = 2^16). Block 5 itself stopped at 2^48.56 tries, 2.35 log2 units (5.1×) short of the all-solved expectation for M = 2^16. The conclusion is that M = 2^16 fits under the $500 cap with room for the unlucky tail of the spread, and M = 2^12 does not. All projection assumptions: equal group sizes, 135 cards searching continuously, linear scaling (holds to 115 machines here), rates and prices as in block 5 for both M values (rate flat to K = 2^26 on 5080s; the 3090 would lose 10 to 20%), and Salad's list price and the tails as assumed.

## What it cost

The ledger total is $100.58, 20% of the $500 cap (assumed: billed prices plus the lab's own tails, with Salad's price taken as billed). Manifests sum to the same number, with the smoke run counted once. By invocation the ledger shows: smoke $0.41, block 3 $5.36, block 2 $5.51, block 4 $31.57, block 5 $57.73. Block 5 alone is 57% of the spend. Of its $57.73, Salad cost $23.14 and Vast $34.59; $47.14 was rented time and $10.59 was assumed tails. The two cancelled Salad 4090 runs cost $0. Block 5 had a $360 budget and used 16% of it.

## Caveats and confounders

Everything with a Salad dollar in it rests on the assumption that the batch list price is what Salad bills and that billing stops 1,860 s after deletion; neither was measured, and Salad has no spend API. The Vast tail of 600 s is the lab's rule. The provider difference in dollars is therefore the soundest finding about hardware only for the in-task basis, and even there the Salad side is assumed.

Each block-2 setup is one run of three machines, and block 3's K points are single runs; I report ranges and noise from replicates and never treat one comparison as an effect. The replicate scheme assumes D does not change speed, which these data cannot check. Machines within a run share hosts and hours, so the machine-level intervals are optimistic. Block 5's two providers shared the same hour, which is what makes its comparison fair; blocks 2 and 3 were run at different times of the 4.9 h window, and the supply of Salad and Vast moved during it (no Salad 4090s at all, a 61% Salad yield in block 5).

The stopping rule (stop at 1,537 matches) fixes the count and lets the tries vary. The ratio is biased by about 1/n (0.07%) and the Poisson interval is approximately right, which is negligible against ±5%.

Listed matches were checked live (two per stat line, by the referee) and at task verification (311 of 5,569 tasks verified when the run stopped; 1,534 matches live-checked, 0 bad, the reason for the three fewer than the 1,537 listed is not in the files). They were not exhaustively re-checked offline. Two tasks in block 5 restarted a pass within an attempt, and their line sums were reconciled to the last pass; two lines in other runs were flagged as Poisson outliers after adjustment (p = 0.03 and 0.04, among about 120 lines each). The solved-group excess discussed above is the one place where the D=64 data lean away from the law, and only by 1.5 sd at the end.

Sources: the `source` field of each fact names the file and filter. Where two sources gave different numbers for the same thing, I give both. The 94 and 113 machines of the max rung are an example (alive median versus rented). The 3090's drop is 19% from the run pair and 11% from the machine pool. The first block-2 run and the smoke run are the same run (`20261222-194103-4879c1`), counted once in the cost.
