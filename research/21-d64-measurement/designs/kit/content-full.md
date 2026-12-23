# D=64 throughput measurement: the full report

Programme window 2026-12-22 19:40 to 2026-12-23 00:32 UTC (4.9 h of the 16 h that were available), 36 runs in 5 blocks, $100.58 of the $500 cap. This is the complete content behind the short report (`report.md`). Every number comes from `facts.json` (520 facts, produced by `derive_facts.py`) or from a saved analysis file named next to it; a number that is in neither is written "not recorded". Kinds: **measured** (read from run files), **derived** (a formula over measured values), **estimated** (a stand-in where the files lack the value), **assumed** (rests on an assumption the files cannot check: Salad's list price, the billing tails) and **projection**. Intervals are 95% unless stated. Rates are in 2^x tries/s, money in $ per 2^40 tries (one task at D=64), tries as 2^x.

A scope note, in the owner's words: "we are only doing 2048 modmult as a benchmark for general experiments." Everything here measures that benchmark workload: one try is one 2048-bit modular multiplication, then SHA-1 of the 256-byte result, then a check of its low D bits against the K keys. Nothing in this report depends on any property of the workload beyond that per-try match probability.

## 1. Summary

**The decision.** Stop early, as you suggested, and plan from the law. At D=64 the match counts follow the expected law (tries x K / 2^D) to the precision that was paid for, so a future run can be sized by arithmetic instead of by running it to completion. Solving a fraction f of the groups costs -ln(1-f) / lambda tries (lambda = M / 2^D); solving every group costs (2^D / M) x H_N, so 90% of the groups cost 31% of that and 99% cost 61% (projection). At (N, M) = (2^10, 2^16) every group is solved for about $192 to $295 and about 6.3 h on 135 cards; at M = 2^12 the same N costs 16 times as much, about $3,069 to $4,718 and 4.2 days, far over the $500 cap. <!-- facts: proj.M2p16.cost_frac_90pct_vs_all, proj.M2p16.cost_frac_99pct_vs_all, proj.M2p16.usd_in_task, proj.M2p16.usd_rented_tail, proj.M2p16.wall_hours_135, proj.ratio_M16_over_M12_cost, proj.M2p12.usd_in_task, proj.M2p12.usd_rented_tail, proj.M2p12.wall_days_135 -->

**Matches as a function of time (D=64).** Block 5 (RTX 5080, Salad and Vast, K = 2^26, N = 2^10 groups of M = 2^16) searched 2^48.56 tries in 99.6 minutes and found 1,537 matches against 1,505.3 expected: observed/expected 1.021 (95% interval 0.971 to 1.073, derived, n = 1,537). The cumulative curve was inside its 95% band at 100% of 104 minute marks; the time-rescaling test over 20 bins gives p = 0.28; per-line dispersion is 0.994 (p = 0.68). The +-5% interval is the stopping rule, not a surprise. <!-- facts: b5.log2_K, b5.log2_tries, b5.elapsed_min, b5.matches_observed, b5.matches_expected, b5.match_ratio, b5.matches_t.frac_in_band, b5.matches_t.minutes, b5.rescaling_p, b5.dispersion_index, b5.dispersion_p -->

**Solved groups as a function of time (D=64).** At the end 809 of 1,024 groups were solved against 788.6 expected (band 762 to 815; ratio 1.026, 0.993 to 1.061; derived): +1.5 sd. Through the run the observed curve ran above expectation: 94.4% of the 20,106 stat-line points are inside the pointwise band and the 5.6% outside are all above it (0 below). After the first 100 expected solves the largest excursion is +2.3 sd. One trajectory with serially correlated points and a pointwise band is not a test; the match count itself (+0.8 sd) shows no excess. A bias of up to a few percent in solved groups cannot be excluded from this run alone. <!-- facts: b5.solved_observed, b5.solved_expected, b5.solved_ratio, b5.solved_z, b5.solved_t.frac_in_band, b5.solved_t.frac_above_band, b5.solved_t.frac_below_band, b5.solved_t.max_z_after_100, b5.matches_z -->

**Hardware against price.** Per-try speed is within noise of the same card on the two providers (Vast/Salad rate 0.93, interval 0.90 to 0.99), so the price decides. In block 5, on the same card, in the same hours, Vast cost 1.89 times Salad per 2^40 tries in-task (1.76 to 2.02; Salad price assumed) and 1.30 times once dead launches and one tail per machine are paid (1.13 to 1.49; tails assumed). Salad's lower launch yield (61% of rentals ever searched, against 92% on Vast) is what erodes its advantage. Across cards: Salad 3090, 5090 and 5080 sit at 0.053, 0.057 and 0.062 in-task (not rankable, spread within noise); Vast 4090 is cheapest on Vast (0.085), then 5080, 5090 and 3090 (0.106). RTX 4090 had no Salad supply at all. <!-- facts: b5.vast_over_salad.rate, b5.vast_over_salad.intask, b5.vast_over_salad.tail, b5.salad.launch_yield, b5.vast.launch_yield, hw.3090.salad.mean.usd_per_2p40_in_task, hw.5090.salad.mean.usd_per_2p40_in_task, hw.5080.salad.mean.usd_per_2p40_in_task, hw.4090.vast.mean.usd_per_2p40_in_task, hw.3090.vast.mean.usd_per_2p40_in_task -->

**N and M.** At fixed D, the rate depends only weakly on K = N x M and not on how K is split. RTX 5080, Salad, three machines per point: K = 2^26 runs at 0.98 x the K = 2^22 rate; at large fleets 51 Salad machines at 2^26 over 44 at 2^22 give 1.04 (0.96 to 1.08); over all 5080 machines 2^26 is 0.960 (0.942 to 0.977, n = 343). The RTX 3090 does lose at 2^26: 0.81 x (about 19% down; crude interval 0.75 to 1.07); against the 24 earlier 3090 machines 0.89 (0.82 to 0.98). The cause (table size against memory or cache) was not tested. At K = 2^22 on the 5080, three splits of (N, M) differ by at most 0.19 log2 (2.1 sd of a three-machine median): suggestive, not established. What N and M change is yield per dollar: expected matches per $ scale with K x rate, log-log slope 0.98 (0.93 to 1.03) for the 5080. <!-- facts: k.5080.ratio_2p26_over_2p22.block3, k.5080.salad.ratio_2p26_over_2p22.largen, k.5080.machines.ratio_2p26_over_2p22, k.3090.ratio_2p26_over_2p22, k.3090.drop_2p26_vs_2p22, k.3090.machines.ratio_2p26_over_le2p24, split.range_log2, split.range_in_run_sds, mpd_slope.5080 -->

**Machines: linear or not.** Aggregate rate is close to linear in fleet size from 1 to 115 machines: log-log slope 0.979 (0.948 to 1.010, n = 6 fleets; 1 = linear). Per machine it falls from 2^29.45 to 2^29.32 tries/s (9%), within the spread of single machines. What does not scale flat is the laptop loop: its median scheduled tick grows 0.57 s per machine (0.52 to 0.61), 73 s at 115 machines. It did not hurt throughput here, but a fleet well past 150 needs the loop made cheaper or sharded. <!-- facts: scale.loglog_slope, scale.n1.log2_per_machine, scale.n115.log2_per_machine, scale.per_machine_loss_1_to_115, scale.tick_p50_slope, scale.n115.tick_s_p50_scheduled -->

**D=64 and D=52.** The law holds to about +-0.5% where there are enough matches to say: pooled over the 26 D=52 runs (2^47.62 tries, 260,761 matches) the ratio is 1.002 (0.998 to 1.006), and 26 of 26 runs' own intervals contain 1. Pooled over the 8 D=64 runs it is 1.020 (0.970 to 1.073, n = 1,541), dominated by block 5. Nothing at D=64 behaves differently from D=52 except that it needs 2^12 times more tries per match. <!-- facts: all.D52.runs, all.D52.log2_tries, all.D52.matches_observed, all.D52.match_ratio, all.D52.runs_ci_contains_1, all.D52.runs_total, all.D64.runs, all.D64.match_ratio -->

## 2. Theory

### 2.1 Matches

A try is a uniform draw as far as the match test is concerned: its low D bits equal one of the K = N x M keys with probability K / 2^D (keys distinct). After T tries the number of matches is Binomial(T, K / 2^D); with K / 2^D tiny this is Poisson with mean

$$E = \frac{T\,K}{2^{D}}, \qquad K = \sum_{g=1}^{N} M_g .$$

The same holds on any subset of tries, so counts on disjoint sets of stat lines are independent Poisson variables, and the observed/expected ratio $r = k / E$ for a count $k$ has the exact (Garwood) 95% interval

$$\left[\tfrac{1}{2E}\,\chi^{2}_{0.025}(2k),\ \tfrac{1}{2E}\,\chi^{2}_{0.975}(2k+2)\right].$$

At D=64 with K = 2^26 a try matches with probability 2^-38, so block 5's 2^48.56 tries make about 1,505 matches. Stopping at a fixed count (the stop rule of block 5 and of the D=52 runs that reached 1,537) makes the ratio biased by about 1/n; for n = 1,537 that is 0.07%, negligible against +-5%. Runs that ended on the time cap (blocks 3 and 4, and the D=64 runs of block 2) carry no such bias.

Matches per dollar follow directly: (K / 2^D) x (tries per dollar). At fixed D they scale with K x rate, which is why the log-log slope of matches per dollar against K is tested against 1 in section 5.4.

### 2.2 Solved groups

A group g of M_g keys is hit by a try with probability M_g / 2^D. Under the Poisson law above, the group's first match after T tries has probability

$$p_g(T) = 1 - e^{-T M_g / 2^{D}} .$$

Groups are disjoint key sets, so their hit counts are independent and the number solved, S(T), has

$$\mathbb{E}\,S(T) = \sum_{g=1}^{N} p_g(T), \qquad \operatorname{Var}\,S(T) = \sum_{g=1}^{N} p_g(T)\bigl(1-p_g(T)\bigr).$$

The band drawn on the solved-groups figure is $\mathbb{E}S \pm 1.96\sqrt{\operatorname{Var}S}$ with the drawn group sizes M_g where the key seed is known. The observed S is the number of distinct groups with a listed hit; a stat line whose match count exceeds its 40 listed records would make S a lower bound from then on (it never happened: lower-bound lines = 0 in block 5). The ratio interval reported for solved groups is the observed over the two ends of the expected band: it reflects the expectation's own sampling spread and is not a count interval. At equal sizes S(T) = N (1 - e^{-lambda T}) with lambda = M / 2^D.

### 2.3 Tries to solve a fraction, and every group

With equal groups, each group's first match is an independent exponential waiting time (in tries) with rate lambda = M / 2^D. Solving a fraction f of the N groups takes

$$T_f = \frac{-\ln(1-f)}{\lambda} = -\ln(1-f)\,\frac{2^{D}}{M}.$$

Solving all N groups is the maximum of N independent exponentials:

$$\mathbb{E}\,T_{\text{all}} = \frac{H_N}{\lambda}, \quad H_N = \sum_{k=1}^{N}\frac{1}{k}, \qquad \operatorname{Var}\,T_{\text{all}} = \frac{1}{\lambda^{2}}\sum_{k=1}^{N}\frac{1}{k^{2}}, \qquad \Pr(T_{\text{all}} \le T) = \bigl(1-e^{-\lambda T}\bigr)^{N}.$$

For N = 1,024, H_N = 7.509 and the standard deviation is 17.1% of the mean. The 95% spread of the random completion time comes from the quantile $T_q = -\ln\bigl(1-q^{1/N}\bigr)/\lambda$ at q = 0.025 and 0.975. Because $-\ln(1-f)/H_N$ is independent of D and M, 50%, 90% and 99% of the groups cost 9.2%, 30.7% and 61.3% of the all-groups expectation. If the group sizes vary, the integral $\int_0^\infty \bigl(1-\prod_g (1-e^{-\lambda_g t})\bigr)\,dt$ replaces H_N / lambda; sizes spread evenly over 3,072 to 5,120 cost 1.08 x the equal-size figure at the same mean (projection; block 5's groups were all 65,536). <!-- facts: b5.stopping_bias, b5.solved_t.lower_bound_lines, proj.H_N, proj.sd_over_mean, proj.M2p16.cost_frac_50pct_vs_all, proj.M2p16.cost_frac_90pct_vs_all, proj.M2p16.cost_frac_99pct_vs_all, proj.unequal_sizes_over_equal -->

### 2.4 Statistics used

* **Garwood interval** for every observed/expected ratio (above). Exact, so it stays valid for counts of 0 to 2 at D=64 in block 2 (very wide intervals there).
* **Poisson band for matches(t)**: at each minute the 2.5% and 97.5% Poisson quantiles of the expected cumulative count. The points are serially correlated, so "fraction of minutes inside" describes one trajectory and is not a test.
* **Dispersion of per-line counts.** Let line k have count x_k and mean lambda_k = tries x K / 2^D. The unconditional Pearson statistic $\chi^2_u=\sum (x_k-\lambda_k)^2/\lambda_k$ has mean n and variance $\sum (2 + 1/\lambda_k)$ (a chi-square(n) reference would assume 2 per term, but a Poisson term has 2 + 1/lambda, so small means would raise false flags); it mixes over-dispersion with a rate that is simply off. The **conditional** statistic given the run's total X (multinomial with $\pi_k=\lambda_k/\sum\lambda$) isolates dispersion: mean n-1, variance $2(n-1)+\bigl(\sum 1/\pi_k - n^2-2n+2\bigr)/X$. Both are read on a normal tail; the two-sided p is 2 x the smaller tail; the run flag uses the conditional test at 0.01. The dispersion index reported is chi-square / df.
* **Time-rescaling test.** If matches are a Poisson process with rate lambda(t), then $\Lambda(t)=\int_0^t\lambda$ turns it into a unit-rate process. The run's counted lines, placed at the midpoint of their rescaled time (cumulative expected matches), are cut into equal bins (min(20, total/5)); chi-square of observed against expected counts given the total, df = bins - 1. It tests the shape of the cumulative curve, not just the total.
* **Sidak correction** for the single most extreme line of a run: with n lines and smallest two-sided exact Poisson p, $p_{adj}=1-(1-p_{\min})^{n}$; a line is flagged when $p_{adj}<0.05$.
* **Bootstrap over machines** for every rate and cost interval: 95% percentile interval, 4,000 resamples, seeded per row. It treats machines as independent draws; machines inside one run share hosts and hours, so these intervals are optimistic.
* **Replicate noise** (block 2): the same card x provider ran at D=52 and D=64; per-try speed should not depend on D, so the two runs are replicates. Per-run sd of a log quantity = $\sqrt{\operatorname{mean}(d^2)/2}$ over the pairs d. Two single runs differ by more than $\exp(1.96\sqrt2\,\sigma)$ only about 5% of the time from noise alone.
* **Scaling.** Efficiency = aggregate tries/s / (n x the one-machine reference rate), median over steady minutes; the log-log slope is an ordinary least-squares fit of log2 aggregate on log2 machines over the six fleets.

## 3. Method

### 3.1 The workload and the fleet

The experiment is the powchain benchmark (`experiments/powchain`): GPU workers run tries in 30-second epochs (`v_mode=rotate`, `rotate_s=30`, `chains=4096`, `backend=gpu`, image `nvidia/cuda:12.8.1-base-ubuntu24.04`). Parameters of one run: difficulty D, N groups of M keys (drawn from the `group_size` spec; K = N x M), a key seed that fixes the key table, the prime seed (1 for every run), and `work` tries per task (2^38 for D=52 runs of blocks 2 and 3, 2^40 for D=64 runs, 2^41 for block 4). A run is one `lab sweep --embarrassingly-parallel` fixed fleet: a detached laptop-side loop hands tasks to machines it rents directly (no SkyPilot) from Vast and Salad, through R2, under a hard `--budget`. RunPod was a non-goal. Salad machines are container groups at `batch` priority; Vast machines are on-demand rentals, plus interruptible (bid) rentals in blocks 4 and 5 only. A fleet watcher (a small droplet) was live for the whole window and would end Salad machines after 15 minutes of loop silence; it was deleted at the end.

**Stat lines.** Each worker emits one stat line per 30-second epoch: the epoch number, exact tries, rows and owners, the match count `matches_n` (exact) and the match records (epoch, b, i, j; capped at 40 per line, so a count above the list is detected), and the GPU's SM clock, memory clock, temperature, power and throttle reasons from `nvidia-smi` (null where unavailable: temperature was present on 232 of 461 machine rows, clock and power on 393; `analysis/all/machines.csv`). A line carries `t`, the worker's wall clock; the loop stamps `received_at` on arrival. Rates use the worker clock; time axes use the loop clock.

**The referee** (`referee.py`) is a pure stdlib function in the laptop's loop. It judges each message exactly once (a restarted task is delivered again and counted, never deduplicated on `(task, attempt, seq)` alone), counts matches without a solved mask (`mode=measure`), re-checks up to two listed matches per stat line live (one modular exponentiation and one SHA-1 each), publishes a versioned `public` value of running totals that workers poll (so every pass also exercises the down path), and ends the run on the stop rule. Elapsed time for the rule is taken from message receive times so that the referee stays pure.

**Verification.** Three layers: the referee's live check of two matches per line; the task verifier (`verify.py:check`) on completed tasks (block 5: 311 of 5,569 tasks verified when the run stopped); and the analysis checks of section 5.8 (match sums against results, duplicate and out-of-range hits, dispersion). The planned offline recomputation of every listed match was dropped (ruling R-M18, section 9).

### 3.2 The programme

Spec: `docs/superpowers/specs/2026-12-22-powchain-d64-measurement-design.md` (approved 2026-12-22). Plan run: `scripts/powchain_programme_d64.json`, driven by `scripts/powchain_programme.py`. Order of invocation, which differs from the spec's block numbering (ruling R-M17): smoke (one block-2 entry), block 3, block 2, block 4, block 5.

* **Smoke** (19:41 to 20:05): `b2-rtx5080-salad-d52`, the same run as the first block-2 entry; counted once, in block 2's table, and its cost is booked as "smoke".
* **Block 3, key table** (20:05 to 20:32): RTX 5080 at K = 2^18, 2^20, 2^22, 2^24, 2^26 (N = 2^10, M = K / 2^10); RTX 3090 at the same five K; RTX 5090 at 2^22 and 2^24; plus the split at K = 2^22 on the 5080: (N, M) = (2^6, 2^16) and (2^14, 2^8). 14 runs, Salad only, D=52, three machines, time cap 1,200 s from the first stat line.
* **Block 2, hardware** (20:32 to 21:03): RTX 3090, 4090, 5080, 5090 on Salad and on Vast (Vast on-demand only), each at D=52 and D=64, K = 2^22 (group sizes 3,072 to 5,120, mean 4,096), three machines. 16 entries, 15 launched in this invocation (the smoke is the 16th); the two Salad 4090 runs rented nothing and were cancelled at $0.
* **Block 4, machine count** (21:03 to 22:41): RTX 5080 at D=52, K = 2^22, fixed fleets of 1, 4, 16 (Salad), 64 (45 Salad + 19 Vast) and "max" (45 Salad + 120 Vast requested, 165), Vast bids allowed, time cap 1,500 s.
* **Block 5, main run** (22:41 to 00:32): RTX 5080, D=64, K = 2^26 (N = 2^10, M = 2^16), 165 machines requested (45 Salad + 120 Vast), Vast bids allowed, 5,569 tasks of 2^40 tries, budget $360, caps 39,600 s (11 h) and `measure_min_s` 3,600 s; stop at 1,537 matches.

**Pre-registered rules.** (a) Block 5's K was the largest of {2^22, 2^24, 2^26} whose pooled block-3 RTX 5080 rate is at least 0.8 x the K = 2^22 rate, default 2^22 (R-M16, written before any block-3 data); the result 0.979 chose 2^26 <!-- facts: k.rule.result_5080 -->. (b) Block 5 would stop when matches reach 1,537, giving +-5% at 95% (`measure_target_matches`), with a floor of one hour. (c) The money rule: before every launch the orchestrator refuses a run whose full budget plus the spend so far plus the full budgets of runs still active would pass the $500 cap; worst case of the plan $486.

**Stopping rules and health stops.** Time caps: 1,200 s (blocks 2 and 3), 1,500 s (block 4), 39,600 s (block 5), each measured from the run's first stat line. Blocks 3 and 4 set the match target to 10^9, so only the time cap ended them; block 2 set 1,537, which ended six of its seven D=52 runs on count. Health stops (orchestrator): a run that has rented no machine 10 minutes after launch is cancelled (this fired twice: both Salad 4090 runs, at 20:44, $0); a run with zero counted lines long after its first rent is cancelled (never fired); an unreadable status is never a verdict. Deadline and cap: the deadline was 2026-12-23 11:39:53 UTC (16 h after T0, window opened 19:39:53) and the cap $500; neither was approached (window used 4.9 h, 20% of the cap) <!-- facts: cost.share_of_cap -->. The orchestrator also paced Vast-using launches 60 s apart and held ceilings of 45 Salad and 120 Vast machines in flight. One false start: the first launch at 19:40 failed (the `PATH` line in the env file was not expanded, R-M15) and nothing was rented.

### 3.3 Cost bases

All costs are in $ per 2^40 tries on four bases, plus the lab's own accounted spend.

* **In-task**: a machine's billed $/h over its sustained tries/s, median over machines. It prices the tries that were done.
* **All rented**: $/h x rented time (rent to end, dead launches included) over the tries searched.
* **All rented + one tail** (and + two tails): adds each machine's assumed billing tail at its $/h. **Tails are assumptions**: Salad 1,860 s (900 s + 960 s, the lab's provisional figure; Salad has no spend API, so when billing stops after a delete is unmeasured) and Vast 600 s (the lab's rule R37).
* **Billed price**: Vast's `dph_total` (a bid rental bills bid + storage), measured. Salad's batch list price (RTX 3090 $0.09/h, RTX 5080 $0.15/h, RTX 5090 $0.25/h), **assumed** to be what Salad bills. A Vast machine whose billed price was never seen is priced at the offer x 1.10 (R39, estimated).
* **Ledger spend** (`lab_spent_usd`, the programme total): billed $/h x time + the lab's own tail per machine. It is an estimate of the lab's own blindness, not a provider invoice; no invoice was read.

### 3.4 How each reported quantity was estimated

* **Sustained rate of a machine**: the median, over its stat lines after the first two of each attempt (table build and warm-up), of tries / dt, with dt the gap on the worker's clock to the attempt's previous line; a gap longer than epochs x 30 s + max(10 s, 2 x launch) gives no rate.
* **Rate of a setup**: the median over its searching machines of those rates, with a 95% bootstrap over machines (log2 scale). "Searching" means at least one counted stat line.
* **Observed/expected**: observed = the sum of `matches_n` over counted lines; expected = tries x K / 2^D over lines whose match count is known; lines judged invalid (none in this programme) count for nothing.
* **Scaling**: steady minutes are whole minutes after 90% of the most warm machines are warm and while at least 90% of the run's peak machines are alive; aggregate = a minute's received tries / 60 s from the machines alive all through it, median over steady minutes; efficiency against the sustained rate of a one-machine run of the same card, vendor, K and D (where none exists the run's own median machine stands in and the value is marked estimated).
* **Latency**: up = referee call time minus the worker's read of the line, each message once; down = publish-to-worker time from the `seen` records; pass = the lab's own median live pass (p95 is not kept anywhere); tick = the loop's `[tick]` lines (scheduled kind) from `fleet_loop.log`.
* **Hardware**: each block-2 setup is one run of three machines; the reported cell is the mean of the D=52 and D=64 runs, with the range of the two runs (not an interval).

## 4. Parameters

Columns: card, provider, D, N, M (group-size spec; a range means sizes drawn in it), log2 K, machines requested / rented (dead launches included) / searching, wall = launch to done in the orchestrator's ledger, window = minutes with stat lines (loop clock), log2 tries, matches, ledger cost, end status. "tasks x log2 work" is the number of tasks planned and the tries per task.

**Block 2: hardware (16 entries; the smoke run is the 5080 Salad D=52 entry; $2.5 budget each, cap 1,200 s)**

| run | card | provider | D | N | M | log2 K | machines req / rented / searching | tasks x work | wall min | window min | log2 tries | matches | cost | end |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b2-rtx3090-salad-d64 | RTX3090 | salad | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 4 x 2^40 | 23.4 | 22 | 40.84 | 0 | $0.24 | succeeded, time cap |
| b2-rtx3090-salad-d52 | RTX3090 | salad | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 12 x 2^38 | 23.7 | 23 | 40.59 | 1,539 | $0.24 | succeeded, target matches |
| b2-rtx3090-vast-d64 | RTX3090 | vast | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 4 x 2^40 | 24.4 | 23 | 40.63 | 2 | $0.28 | succeeded, time cap |
| b2-rtx3090-vast-d52 | RTX3090 | vast | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 12 x 2^38 | 23.8 | 23 | 40.44 | 1,376 | $0.28 | succeeded, time cap |
| b2-rtx4090-salad-d64 | RTX4090 | salad | 64 | 1024 | 3072-5120 | n/a | 3 / 0 / 0 | 4 x 2^40 | 11.6 | n/a | n/a | n/a | $0 | cancelled: rented nothing after 10 min |
| b2-rtx4090-salad-d52 | RTX4090 | salad | 52 | 1024 | 3072-5120 | n/a | 3 / 0 / 0 | 15 x 2^38 | 11.4 | n/a | n/a | n/a | $0 | cancelled: rented nothing after 10 min |
| b2-rtx4090-vast-d64 | RTX4090 | vast | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 4 x 2^40 | 24.1 | 23 | 41.80 | 1 | $0.56 | succeeded, time cap |
| b2-rtx4090-vast-d52 | RTX4090 | vast | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 15 x 2^38 | 12.5 | 11 | 40.61 | 1,581 | $0.39 | succeeded, target matches |
| b2-rtx5080-salad-d64 | RTX5080 | salad | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 4 x 2^40 | 22.8 | 22 | 41.27 | 0 | $0.40 | succeeded, time cap |
| b2-rtx5080-salad-d52 (smoke) | RTX5080 | salad | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 15 x 2^38 | 23.8 | 23 | 40.59 | 1,545 | $0.41 | succeeded, target matches |
| b2-rtx5080-vast-d64 | RTX5080 | vast | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 4 x 2^40 | 25.8 | 25 | 41.17 | 0 | $0.39 | succeeded, time cap |
| b2-rtx5080-vast-d52 | RTX5080 | vast | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 15 x 2^38 | 19.1 | 18 | 40.61 | 1,600 | $0.32 | succeeded, target matches |
| b2-rtx5090-salad-d64 | RTX5090 | salad | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 8 x 2^40 | 24.0 | 23 | 41.97 | 0 | $0.68 | succeeded, time cap |
| b2-rtx5090-salad-d52 | RTX5090 | salad | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 23 x 2^38 | 11.8 | 11 | 40.61 | 1,610 | $0.53 | succeeded, target matches |
| b2-rtx5090-vast-d64 | RTX5090 | vast | 64 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 8 x 2^40 | 23.5 | 22 | 42.21 | 1 | $0.75 | succeeded, time cap |
| b2-rtx5090-vast-d52 | RTX5090 | vast | 52 | 1024 | 3072-5120 | 22 | 3 / 3 / 3 | 23 x 2^38 | 10.8 | 10 | 40.62 | 1,598 | $0.46 | succeeded, target matches |

<!-- file: report-data.json run_table, block = 2; sources analysis/block2 + smoke/summary.json, setups.csv; programme.jsonl; scripts/powchain_programme_d64.json -->

**Block 3: key table (14 entries; Salad only; D=52; cap 1,200 s; $2.5 budget each)**

| run | card | provider | D | N | M | log2 K | machines req / rented / searching | tasks x work | wall min | window min | log2 tries | matches | cost | end |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b3-rtx5080-k18 | RTX5080 | salad | 52 | 1024 | 256-256 | 18 | 3 / 3 / 3 | 15 x 2^38 | 23.9 | 23 | 41.22 | 169 | $0.41 | succeeded, time cap |
| b3-rtx5080-k20 | RTX5080 | salad | 52 | 1024 | 1024-1024 | 20 | 3 / 3 / 3 | 15 x 2^38 | 22.8 | 22 | 41.31 | 647 | $0.40 | succeeded, time cap |
| b3-rtx5080-k22 | RTX5080 | salad | 52 | 1024 | 4096-4096 | 22 | 3 / 3 / 3 | 15 x 2^38 | 22.6 | 22 | 41.13 | 2,275 | $0.40 | succeeded, time cap |
| b3-rtx5080-k24 | RTX5080 | salad | 52 | 1024 | 16384-16384 | 24 | 3 / 3 / 3 | 15 x 2^38 | 22.9 | 22 | 41.04 | 8,376 | $0.40 | succeeded, time cap |
| b3-rtx5080-k26 | RTX5080 | salad | 52 | 1024 | 65536-65536 | 26 | 3 / 3 / 3 | 15 x 2^38 | 23.6 | 23 | 40.54 | 23,809 | $0.40 | succeeded, time cap |
| b3-rtx3090-k18 | RTX3090 | salad | 52 | 1024 | 256-256 | 18 | 3 / 3 / 3 | 12 x 2^38 | 22.9 | 22 | 40.79 | 102 | $0.24 | succeeded, time cap |
| b3-rtx3090-k20 | RTX3090 | salad | 52 | 1024 | 1024-1024 | 20 | 3 / 3 / 3 | 12 x 2^38 | 23.2 | 22 | 40.85 | 490 | $0.24 | succeeded, time cap |
| b3-rtx3090-k22 | RTX3090 | salad | 52 | 1024 | 4096-4096 | 22 | 3 / 3 / 3 | 12 x 2^38 | 23.0 | 22 | 40.71 | 1,630 | $0.24 | succeeded, time cap |
| b3-rtx3090-k24 | RTX3090 | salad | 52 | 1024 | 16384-16384 | 24 | 3 / 3 / 3 | 12 x 2^38 | 23.3 | 22 | 40.75 | 6,939 | $0.24 | succeeded, time cap |
| b3-rtx3090-k26 | RTX3090 | salad | 52 | 1024 | 65536-65536 | 26 | 3 / 3 / 3 | 12 x 2^38 | 24.1 | 23 | 40.44 | 22,296 | $0.24 | succeeded, time cap |
| b3-rtx5090-k22 | RTX5090 | salad | 52 | 1024 | 4096-4096 | 22 | 3 / 3 / 3 | 23 x 2^38 | 23.9 | 23 | 41.80 | 3,564 | $0.68 | succeeded, time cap |
| b3-rtx5090-k24 | RTX5090 | salad | 52 | 1024 | 16384-16384 | 24 | 3 / 3 / 3 | 23 x 2^38 | 23.6 | 22 | 41.92 | 15,621 | $0.67 | succeeded, time cap |
| b3-rtx5080-k22-g64 | RTX5080 | salad | 52 | 64 | 65536-65536 | 22 | 3 / 3 / 3 | 15 x 2^38 | 22.9 | 22 | 41.17 | 2,307 | $0.40 | succeeded, time cap |
| b3-rtx5080-k22-g16384 | RTX5080 | salad | 52 | 16384 | 256-256 | 22 | 3 / 3 / 3 | 15 x 2^38 | 23.8 | 23 | 41.21 | 2,435 | $0.41 | succeeded, time cap |

<!-- file: report-data.json run_table, block = 3; sources analysis/block3/summary.json, setups.csv; programme.jsonl; scripts/powchain_programme_d64.json -->

**Block 4: machine count (5 entries; D=52; K = 2^22; cap 1,500 s; budgets $2, $3, $6, $15, $25)**

| run | card | provider | D | N | M | log2 K | machines req / rented / searching | tasks x work | wall min | window min | log2 tries | matches | cost | end |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b4-rtx5080-m1 | RTX5080 | salad | 52 | 1024 | 4096-4096 | 22 | 1 / 1 / 1 | 2 x 2^41 | 28.6 | 28 | 40.03 | 1,045 | $0.15 | succeeded, time cap |
| b4-rtx5080-m4 | RTX5080 | salad | 52 | 1024 | 4096-4096 | 22 | 4 / 5 / 5 | 5 x 2^41 | 27.9 | 27 | 42.02 | 4,158 | $0.66 | succeeded, time cap |
| b4-rtx5080-m16 | RTX5080 | salad | 52 | 1024 | 4096-4096 | 22 | 16 / 17 / 16 | 20 x 2^41 | 28.8 | 27 | 43.92 | 15,448 | $2.44 | succeeded, time cap |
| b4-rtx5080-m64 | RTX5080 | salad+vast | 52 | 1024 | 4096-4096 | 22 | 64 / 66 / 64 | 80 x 2^41 | 33.7 | 29 | 45.85 | 59,220 | $10.55 | succeeded, time cap |
| b4-rtx5080-mmax | RTX5080 | salad+vast | 52 | 1024 | 4096-4096 | 22 | 165 / 113 / 101 | 207 x 2^41 | 34.7 | 29 | 46.28 | 79,381 | $17.77 | succeeded, time cap |

<!-- file: report-data.json run_table, block = 4; sources analysis/block4/summary.json, setups.csv; programme.jsonl; scripts/powchain_programme_d64.json -->

**Block 5: the long D=64 run (1 entry; budget $360; cap 39,600 s; stop at 1,537 matches; Vast bids allowed)**

| run | card | provider | D | N | M | log2 K | machines req / rented / searching | tasks x work | wall min | window min | log2 tries | matches | cost | end |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| b5-rtx5080-d64-full | RTX5080 | salad+vast | 64 | 1024 | 65536-65536 | 26 | 165 / 175 / 135 | 5569 x 2^40 | 111.2 | 104 | 48.56 | 1,537 | $57.73 | succeeded, target matches |

<!-- file: report-data.json run_table, block = 5; sources analysis/block5/summary.json, setups.csv; programme.jsonl; scripts/powchain_programme_d64.json -->

Common to every entry: prime seed 1, `chains` 4,096, `rotate_s` 30, `v_mode` rotate, `mode` measure, `measure_max_tries` 0, image `nvidia/cuda:12.8.1-base-ubuntu24.04`, lab 0.15.1, commit 638173a, `io_workers` 64, Salad priority `batch`. Per-task timeouts: 20 to 110 minutes by entry (plan JSON). Key seeds 6401 to 6436 in plan order (the smoke is 6410). Interruptible (bid) Vast rentals: 2 in the 64-machine rung, 11 in the max rung, 18 in block 5 (`analysis/*/setups.csv`, quantity machines_bid); none elsewhere. Salad had no bids; block 2 and 3 Vast was on-demand only. <!-- source: scripts/powchain_programme_d64.json, d64-run/programme.jsonl, analysis/all/summary.json, analysis/all/setups.csv -->

## 5. Results

### 5.1 Matches against expected, every run

Observed/expected with its exact 95% interval. D=64 block-2 runs have 0 to 2 matches, so their intervals are enormous and uninformative; the pooled D=64 row, dominated by block 5, is the D=64 result.

| run | D | log2 K | matches | expected | obs/exp | 95% interval (Garwood) | contains 1 |
|---|---|---|---|---|---|---|---|
| b2-rtx3090-salad-d64 | 64 | 22 | 0 | 0.4 | 0.000 | 0.000 to 8.243 | yes |
| b2-rtx3090-salad-d52 | 52 | 22 | 1,539 | 1,533.3 | 1.004 | 0.954 to 1.055 | yes |
| b2-rtx3090-vast-d64 | 64 | 22 | 2 | 0.4 | 5.167 | 0.626 to 18.665 | yes |
| b2-rtx3090-vast-d52 | 52 | 22 | 1,376 | 1,383.6 | 0.995 | 0.943 to 1.048 | yes |
| b2-rtx4090-vast-d64 | 64 | 22 | 1 | 0.9 | 1.154 | 0.029 to 6.429 | yes |
| b2-rtx4090-vast-d52 | 52 | 22 | 1,581 | 1,557.4 | 1.015 | 0.966 to 1.067 | yes |
| b2-rtx5080-salad-d64 | 64 | 22 | 0 | 0.6 | 0.000 | 0.000 to 6.041 | yes |
| b2-rtx5080-salad-d52 | 52 | 22 | 1,545 | 1,530.8 | 1.009 | 0.960 to 1.061 | yes |
| b2-rtx5080-vast-d64 | 64 | 22 | 0 | 0.6 | 0.000 | 0.000 to 6.511 | yes |
| b2-rtx5080-vast-d52 | 52 | 22 | 1,600 | 1,570.9 | 1.019 | 0.969 to 1.070 | yes |
| b2-rtx5090-salad-d64 | 64 | 22 | 0 | 1.0 | 0.000 | 0.000 to 3.728 | yes |
| b2-rtx5090-salad-d52 | 52 | 22 | 1,610 | 1,568.0 | 1.027 | 0.977 to 1.078 | yes |
| b2-rtx5090-vast-d64 | 64 | 22 | 1 | 1.2 | 0.866 | 0.022 to 4.827 | yes |
| b2-rtx5090-vast-d52 | 52 | 22 | 1,598 | 1,570.7 | 1.017 | 0.968 to 1.069 | yes |
| b3-rtx5080-k18 | 52 | 18 | 169 | 149.0 | 1.134 | 0.969 to 1.318 | yes |
| b3-rtx5080-k20 | 52 | 20 | 647 | 633.8 | 1.021 | 0.944 to 1.103 | yes |
| b3-rtx5080-k22 | 52 | 22 | 2,275 | 2,242.6 | 1.014 | 0.973 to 1.057 | yes |
| b3-rtx5080-k24 | 52 | 24 | 8,376 | 8,448.7 | 0.991 | 0.970 to 1.013 | yes |
| b3-rtx5080-k26 | 52 | 26 | 23,809 | 23,853.7 | 0.998 | 0.986 to 1.011 | yes |
| b3-rtx3090-k18 | 52 | 18 | 102 | 110.7 | 0.921 | 0.751 to 1.119 | yes |
| b3-rtx3090-k20 | 52 | 20 | 490 | 462.3 | 1.060 | 0.968 to 1.158 | yes |
| b3-rtx3090-k22 | 52 | 22 | 1,630 | 1,675.5 | 0.973 | 0.926 to 1.021 | yes |
| b3-rtx3090-k24 | 52 | 24 | 6,939 | 6,884.9 | 1.008 | 0.984 to 1.032 | yes |
| b3-rtx3090-k26 | 52 | 26 | 22,296 | 22,299.7 | 1.000 | 0.987 to 1.013 | yes |
| b3-rtx5090-k22 | 52 | 22 | 3,564 | 3,568.5 | 0.999 | 0.966 to 1.032 | yes |
| b3-rtx5090-k24 | 52 | 24 | 15,621 | 15,551.1 | 1.004 | 0.989 to 1.020 | yes |
| b3-rtx5080-k22-g64 | 52 | 22 | 2,307 | 2,306.3 | 1.000 | 0.960 to 1.042 | yes |
| b3-rtx5080-k22-g16384 | 52 | 22 | 2,435 | 2,367.3 | 1.029 | 0.988 to 1.070 | yes |
| b4-rtx5080-m1 | 52 | 22 | 1,045 | 1,047.7 | 0.997 | 0.938 to 1.060 | yes |
| b4-rtx5080-m4 | 52 | 22 | 4,158 | 4,140.7 | 1.004 | 0.974 to 1.035 | yes |
| b4-rtx5080-m16 | 52 | 22 | 15,448 | 15,459.6 | 0.999 | 0.984 to 1.015 | yes |
| b4-rtx5080-m64 | 52 | 22 | 59,220 | 58,865.2 | 1.006 | 0.998 to 1.014 | yes |
| b4-rtx5080-mmax | 52 | 22 | 79,381 | 79,437.0 | 0.999 | 0.992 to 1.006 | yes |
| b5-rtx5080-d64-full | 64 | 26 | 1,537 | 1,505.3 | 1.021 | 0.971 to 1.073 | yes |
| pooled D=52 (26 runs) | 52 | all | 260,761 | 260,218.8 | 1.002 | 0.998 to 1.006 | yes |
| pooled D=64 (8 runs) | 64 | all | 1,541 | 1,510.3 | 1.020 | 0.970 to 1.073 | yes |

<!-- file: report-data.json forest_ratio; facts: all.D52.*, all.D64.* -->

* Block 2 at D=64, all seven runs together: 4 matches observed against 5.02 expected, P(count at least as large) = 0.74.
* D=52: 26 of 26 runs' own intervals contain 1; pooled ratio 1.0021 (0.9982 to 1.0059) on 260,761 matches. <!-- facts: b2.D64.matches_observed, b2.D64.matches_expected, b2.D64.poisson_p_ge_obs, all.D52.runs_ci_contains_1, all.D52.runs_total, all.D52.match_ratio, all.D52.matches_observed -->
* The largest D=52 run (block 4 max rung, 79,381 matches) read 0.9993 (0.9924 to 1.0063); its Vast machines alone read 0.9886 (0.978 to 0.999), the only one of the 71 match-ratio intervals in `analysis/all/setups.csv` (run level and card x provider level) that excludes 1; about 3.5 would be expected to by chance if the law held exactly (the intervals are not independent), so I do not read it as an effect.
* Block 5 per provider: Salad 701 matches, ratio 1.002 (0.930 to 1.079); Vast 836, 1.037 (0.968 to 1.110). <!-- facts: b5.salad.matches_observed, b5.salad.match_ratio, b5.vast.matches_observed, b5.vast.match_ratio -->

### 5.2 D=64: matches and solved groups through time

Block 5 (99.6 minutes of searching, 20,106 stat lines, 0 invalid). Expected matches per group 1.47; under the law that leaves 77.0% of groups solved, observed 79.0%.

| minute | matches observed | expected | 95% band |
|---|---|---|---|
| 26 | 262 | 247.1 | 217 to 278 |
| 52 | 656 | 634.8 | 586 to 685 |
| 78 | 1079 | 1062.1 | 999 to 1126 |
| 104 | 1537 | 1505.3 | 1430 to 1582 |

<!-- facts: b5.elapsed_min, b5.stat_lines, b5.invalid_stat_lines, b5.matches_expected_per_group, b5.solved_fraction_if_law, b5.solved_fraction_observed, b5.matches_t.min26.observed, b5.matches_t.min26.expected, b5.matches_t.min52.observed, b5.matches_t.min52.expected, b5.matches_t.min78.observed, b5.matches_t.min78.expected, b5.matches_t.min104.observed, b5.matches_t.min104.expected -->

| time | solved observed | expected | 95% band | z |
|---|---|---|---|---|
| 26.0 min | 240 | 219.6 | 194 to 245 | +1.55 |
| 51.9 min | 503 | 473.1 | 442 to 504 | +1.88 |
| 77.9 min | 682 | 660.9 | 631 to 691 | +1.38 |
| 103.9 min (end) | 809 | 788.6 | 762 to 815 | +1.52 |

Points outside the pointwise band: 5.6% of lines, all above, between 288 s and 4370 s (last line 6231 s); the maximum excursion is 4.1 sd overall (the first points outside are at 0 to 2 groups, where the band is tiny) and 2.3 sd after the first 100 expected solves. Reading: one trajectory, positively serially correlated, ran a little above its expectation; the final +1.5 sd and the match count's +0.8 sd are both inside what chance gives. At D=52 the same law is seen from the other end: the block-4 max rung solved all 1,024 groups well inside its band (F4).

Time-rescaling check: statistic over 20 bins, p = 0.275. Dispersion (conditional on the total) 0.994, p = 0.68. <!-- facts: b5.solved_t.at25.minutes, b5.solved_t.at25.observed, b5.solved_t.at25.expected, b5.solved_t.at25.z, b5.solved_t.at50.minutes, b5.solved_t.at50.observed, b5.solved_t.at50.expected, b5.solved_t.at50.z, b5.solved_t.at75.minutes, b5.solved_t.at75.observed, b5.solved_t.at75.expected, b5.solved_t.at75.z, b5.solved_t.at100.minutes, b5.solved_t.at100.observed, b5.solved_t.at100.expected, b5.solved_t.at100.z, b5.solved_t.frac_above_band, b5.solved_t.first_out_s, b5.solved_t.last_out_s, b5.solved_t.last_line_s, b5.solved_t.max_z, b5.solved_t.max_z_after_100, b5.solved_z, b5.matches_z, b5.rescaling_p, b5.dispersion_index, b5.dispersion_p -->

### 5.3 Hardware: rate and price

Block 2, each card on each provider at D=52 and D=64 (replicates), three machines per run, 20 minutes. Rate = median sustained 2^x tries/s of the run's machines, 95% bootstrap over three machines in brackets; $/h billed (Salad assumed); in-task and rented-plus-one-tail in $ per 2^40 tries; the mean row's range is the two runs' values, not an interval.

| card | provider | run | log2 rate | $/h | in-task $ per 2^40 | rented + one tail $ per 2^40 | kind |
|---|---|---|---|---|---|---|---|
| RTX 3090 | salad | D52 | 28.91 | 0.090 | 0.055 (0.045 to 0.055) | 0.161 (0.119 to 0.258) | assumed |
| RTX 3090 | salad | D64 | 28.97 | 0.090 | 0.052 (0.049 to 0.054) | 0.135 (0.129 to 0.140) | assumed |
| RTX 3090 | salad | mean | 28.94 | range | 0.053 (0.052 to 0.055) | 0.148 (0.135 to 0.161) | assumed |
| RTX 3090 | vast | D52 | 28.74 | 0.169 | 0.105 (0.102 to 0.164) | 0.204 (0.172 to 0.268) | derived |
| RTX 3090 | vast | D64 | 28.85 | 0.169 | 0.107 (0.086 to 0.148) | 0.182 (0.142 to 0.241) | derived |
| RTX 3090 | vast | mean | 28.80 | range | 0.106 (0.105 to 0.107) | 0.193 (0.182 to 0.204) | derived |
| RTX 4090 | vast | D52 | 30.27 | 0.356 | 0.084 (0.084 to 0.095) | 0.253 (0.237 to 0.270) | derived |
| RTX 4090 | vast | D64 | 30.32 | 0.382 | 0.087 (0.083 to 0.092) | 0.161 (0.142 to 0.188) | derived |
| RTX 4090 | vast | mean | 30.29 | range | 0.085 (0.084 to 0.087) | 0.207 (0.161 to 0.253) | derived |
| RTX 5080 | salad | D52 | 29.37 | 0.150 | 0.066 (0.058 to 0.072) | 0.269 (0.196 to 0.882) | assumed |
| RTX 5080 | salad | D64 | 29.55 | 0.150 | 0.058 (0.058 to 0.065) | 0.165 (0.154 to 0.185) | assumed |
| RTX 5080 | salad | mean | 29.46 | range | 0.062 (0.058 to 0.066) | 0.217 (0.165 to 0.269) | assumed |
| RTX 5080 | vast | D52 | 29.47 | 0.233 | 0.097 (0.089 to 0.102) | 0.211 (0.187 to 0.255) | derived |
| RTX 5080 | vast | D64 | 29.39 | 0.232 | 0.093 (0.088 to 0.104) | 0.174 (0.154 to 0.212) | derived |
| RTX 5080 | vast | mean | 29.43 | range | 0.095 (0.093 to 0.097) | 0.193 (0.174 to 0.211) | derived |
| RTX 5090 | salad | D52 | 30.25 | 0.250 | 0.060 (0.051 to 0.061) | 0.344 (0.291 to 0.389) | assumed |
| RTX 5090 | salad | D64 | 30.38 | 0.250 | 0.055 (0.049 to 0.063) | 0.172 (0.160 to 0.181) | assumed |
| RTX 5090 | salad | mean | 30.32 | range | 0.057 (0.055 to 0.060) | 0.258 (0.172 to 0.344) | assumed |
| RTX 5090 | vast | D52 | 30.40 | 0.458 | 0.099 (0.092 to 0.099) | 0.298 (0.277 to 0.310) | derived |
| RTX 5090 | vast | D64 | 30.41 | 0.458 | 0.098 (0.093 to 0.099) | 0.162 (0.151 to 0.172) | derived |
| RTX 5090 | vast | mean | 30.40 | range | 0.099 (0.098 to 0.099) | 0.230 (0.162 to 0.298) | derived |

(RTX 4090 on Salad: no supply, both runs cancelled at $0; no row.)

<!-- file: report-data.json cost_card_provider; facts: hw.<card>.<provider>.<D52|D64|mean>.* -->

Replicate noise: 7 card x provider pairs have both runs; the largest pair difference in log2 rate is 0.18 (a factor of 1.13), per-run sd 0.072 log2 on speed and 4.5% (ln units) on in-task cost; two single runs differ by more than a factor of 1.13 in in-task cost only about once in twenty from noise alone. Per-machine spread over 262 machines: pooled sd 0.127 log2; a three-machine median has sd about 0.092 log2. With-tail costs are not usable for ranking: tail sd per run 0.31 ln units and a largest pair ratio of 2.0 x (assumed tails on 20-minute runs). <!-- facts: noise.replicate_pairs, noise.rate_max_pair_diff, noise.rate_log2_sd_per_run, noise.cost_ln_sd_per_run, noise.cost_two_run_95pct_factor, machine_rate.sd_pooled, machine_rate.sd_of_3_machine_median, noise.tail_ln_sd_per_run, noise.tail_max_pair_ratio -->

Per-machine sustained rate pooled over blocks 2 to 4 (K up to 2^24), mean of machines with a 95% interval on the mean and the sd:

| card | provider | machines | mean log2 rate | 95% interval of mean | sd (log2) |
|---|---|---|---|---|---|
| RTX 3090 | salad | 18 | 29.01 | 28.95 to 29.06 | 0.121 |
| RTX 3090 | vast | 6 | 28.71 | 28.51 to 28.91 | 0.251 |
| RTX 4090 | vast | 6 | 30.27 | 30.20 to 30.34 | 0.087 |
| RTX 5080 | salad | 139 | 29.43 | 29.41 to 29.45 | 0.124 |
| RTX 5080 | vast | 75 | 29.43 | 29.40 to 29.45 | 0.116 |
| RTX 5090 | salad | 12 | 30.25 | 30.15 to 30.36 | 0.184 |
| RTX 5090 | vast | 6 | 30.43 | 30.39 to 30.47 | 0.051 |

<!-- facts: machine_rate.<card>.<provider>.K_le_2p24, .sd -->

**Block 5, the better test** (long, concurrent, same card, same hours):

| provider | rented / searching / bid | log2 rate (95%) | in-task $/2^40 | all rented $/2^40 | + one tail $/2^40 (95%) | launch yield | median life min | obs/exp matches |
|---|---|---|---|---|---|---|---|---|
| salad | 84 / 51 / 0 | 29.44 (29.38 to 29.47) | 0.063 | 0.095 | 0.132 (0.119 to 0.152) | 61% | 107 | 1.002 |
| vast | 91 / 84 / 18 | 29.34 (29.32 to 29.36) | 0.119 | 0.151 | 0.172 (0.161 to 0.185) | 92% | 83 | 1.037 |
| all | 175 / 135 / 18 | 29.36 (29.33 to 29.38) | 0.100 | 0.125 | 0.153 (0.143 to 0.166) | 77% | 92 | 1.021 |

All dollar columns assumed for Salad (list price) and the tail column assumed for both. <!-- file: report-data.json b5_providers; facts: b5.salad.*, b5.vast.*, b5.all.* -->

Vast/Salad in-task 1.89 (1.76 to 2.02), with tails 1.30 (1.13 to 1.49); speed ratio 0.932 (0.900 to 0.988; crude interval from the two intervals' ends). Launch yield: 61% of Salad rentals ever returned a counted line, 92% of Vast. From `analysis/block5/machines.csv` (derived here): 33 of 84 Salad rentals produced no line (some were dead launches that never sent a ready status inside the 2,700 s boot budget), 7 of 91 Vast (1,200 s budget), and 12 of the 18 Vast bid rentals were preempted by the provider. Median boot (rent to ready): Salad 145 s (10th to 90th percentile 137 to 467 s), Vast 134 s (68 to 248 s). Whole fleet of 135 searching cards: in-task 0.100 (0.077 to 0.108) and 0.153 with one tail (0.143 to 0.165), expected matches per $ at D=64: 40.1 in-task, 26.1 with a tail. <!-- facts: b5.vast_over_salad.intask, b5.vast_over_salad.tail, b5.vast_over_salad.rate, b5.salad.launch_yield, b5.vast.launch_yield, b5.all.usd_per_2p40_in_task, b5.all.usd_per_2p40_all_rented_tail_k1, b5.all.matches_per_usd_in_task, b5.all.matches_per_usd_all_rented_tail_k1 -->

Reading: RTX 4090 Salad had no supply in either run (cancelled at $0 after 10 minutes of renting nothing). Within Salad, 3090, 5080 and 5090 are not rankable (spread 0.053 to 0.062, close to the noise bound). Within Vast the 4090 (0.085) leads the 5080 (0.095), 5090 (0.098) and 3090 (0.106); only the 3090's gap to the 4090 (a factor of 1.24) clearly exceeds the noise factor of 1.13. Rates per card (mean of the two runs): RTX 4090 Vast 2^30.29, RTX 5090 Salad 2^30.32 and Vast 2^30.40, RTX 5080 Salad 2^29.46 and Vast 2^29.43, RTX 3090 Salad 2^28.94 and Vast 2^28.80 tries/s. <!-- facts: hw.3090.salad.mean.usd_per_2p40_in_task, hw.5080.salad.mean.usd_per_2p40_in_task, hw.4090.vast.mean.usd_per_2p40_in_task, hw.5080.vast.mean.usd_per_2p40_in_task, hw.5090.vast.mean.usd_per_2p40_in_task, hw.3090.vast.mean.usd_per_2p40_in_task, noise.cost_two_run_95pct_factor, hw.4090.vast.mean.rate, hw.5090.salad.mean.rate, hw.5090.vast.mean.rate, hw.5080.salad.mean.rate, hw.5080.vast.mean.rate, hw.3090.salad.mean.rate, hw.3090.vast.mean.rate -->

### 5.4 N and M: rate, split, yield

K sweep (block 3, Salad, three machines per point, D=52, N = 2^10, M = K / 2^10; the match ratio at each K is in section 5.1):

| card | K | log2 rate (95% bootstrap, 3 machines) | in-task $ per 2^40 (Salad price assumed) | expected matches per $ at D=52 |
|---|---|---|---|---|
| RTX 5080 | 2^18 | 29.45 (29.39 to 29.55) | 0.0627 | 1,021 |
| RTX 5080 | 2^20 | 29.59 (29.39 to 29.60) | 0.0568 | 4,509 |
| RTX 5080 | 2^22 | 29.37 (29.34 to 29.42) | 0.0662 | 15,469 |
| RTX 5080 | 2^24 | 29.47 (29.21 to 29.57) | 0.0616 | 66,504 |
| RTX 5080 | 2^26 | 29.34 (29.11 to 29.46) | 0.0676 | 242,355 |
| RTX 3090 | 2^18 | 28.99 (28.96 to 29.07) | 0.0515 | 1,243 |
| RTX 3090 | 2^20 | 29.10 (29.00 to 29.19) | 0.0477 | 5,362 |
| RTX 3090 | 2^22 | 29.06 (28.76 to 29.11) | 0.0491 | 20,863 |
| RTX 3090 | 2^24 | 28.96 (28.83 to 29.16) | 0.0528 | 77,583 |
| RTX 3090 | 2^26 | 28.77 (28.69 to 28.86) | 0.0603 | 271,868 |
| RTX 5090 | 2^22 | 30.17 (30.11 to 30.19) | 0.0634 | 16,156 |
| RTX 5090 | 2^24 | 30.28 (29.85 to 30.43) | 0.0587 | 69,829 |

<!-- file: report-data.json rate_vs_k (block 3 rows); facts: k.<card>.K<k>.N1024.* -->

Ratios of the 2^26 rate to the 2^22 rate: RTX 5080 block-3 runs 0.979 (one run of three machines each, noise sd about 0.09 log2); the pre-registered rule threshold is 0.8 x, so K = 2^26 was chosen. Large fleets: 51 Salad machines at 2^26 (block 5) against 44 at 2^22 (block 4) 1.04 (0.96 to 1.08); Vast, 84 at 2^26 against 20 at 2^22, 0.94 (0.86 to 0.97), but confounded (different hosts, hour, and D); all 5080 machines 0.960 (0.942 to 0.977; 205 machines at 2^22 against 138 at 2^26, Welch; runs not independent). RTX 3090: three-machine runs 0.81 x (0.75 to 1.07), 0.886 against the two block-2 Salad 3090 runs used as extra replicates, 0.893 (0.818 to 0.976) against all 24 earlier 3090 machines; I read it as a real drop of 10 to 20% with an untested cause. RTX 5090 (only to 2^24): 1.08 against 2^22, one run each: flat. <!-- facts: k.5080.ratio_2p26_over_2p22.block3, k.rule.threshold, k.5080.salad.ratio_2p26_over_2p22.largen, k.5080.vast.ratio_2p26_over_2p22.largen, k.5080.machines.ratio_2p26_over_2p22, k.3090.ratio_2p26_over_2p22, k.3090.ratio_2p26_over_replicates, k.3090.machines.ratio_2p26_over_le2p24, k.5090.ratio_2p24_over_2p22 -->

Split at fixed K = 2^22 on the 5080 (Salad, three machines each):

| split | log2 rate (95%) | over the (2^10, 2^12) run |
|---|---|---|
| N=2^14, M=2^8 | 29.56 (29.32 to 29.73) | 1.144 |
| N=2^10, M=2^12 | 29.37 (29.34 to 29.42) | 1.000 |
| N=2^6, M=2^16 | 29.40 (29.38 to 29.45) | 1.021 |

<!-- facts: split.* -->

The range is 0.19 log2 (2.1 sd of a three-machine median); the two larger-M splits agree to 2%. Raising M or N did not slow the 5080. <!-- facts: split.range_log2, split.range_in_run_sds -->

Yield per dollar: expected matches per dollar = (K / 2^D) x tries per dollar. The log-log slope of matches per $ against K over 2^18 to 2^26 is 0.98 (0.93 to 1.03, n = 5) for the 5080 and 0.97 (0.92 to 1.02) for the 3090, both consistent with 1 (Salad price assumed). For solving all N groups at fixed N, cost scales as 1 / M, so a larger M is cheaper until the rate drops; 2^26 is the largest K measured. <!-- facts: mpd_slope.5080, mpd_slope.3090 -->

### 5.5 Machine count: scaling

Block 4's five rungs (RTX 5080, D=52, K = 2^22) and block 5's steady state. "Machines alive" is the median over steady minutes; rungs rented 1, 5, 17, 66 and 113 machines (nominal 1, 4, 16, 64, max). The max rung asked for 165, rented 113, had 101 searching and 94 alive at the steady median, so the "94 of 165" in the build ledger counts alive machines, not rentals. Block 5 rented 175 in total and reached 135 searching.

| machines alive | log2 aggregate tries/s | log2 per machine | aggregate / 1-machine aggregate (ideal = n) | efficiency | kind | steady minutes |
|---|---|---|---|---|---|---|
| 1 | 29.45 | 29.45 | 1.0 | 0.997 | derived | 24 |
| 4 | 31.57 | 29.57 | 4.3 | 1.085 | derived | 19 |
| 16 | 33.41 | 29.41 | 15.5 | 0.967 | derived | 22 |
| 62 | 35.36 | 29.41 | 60.0 | 0.976 | estimated | 19 |
| 94 | 35.97 | 29.41 | 91.3 | 0.980 | estimated | 12 |
| 115 | 36.16 | 29.32 | 104.7 | 0.950 | estimated | 48 |

<!-- facts: scale.n1, n4, n16, n62, n94, n115 .log2_aggregate, .log2_per_machine, .efficiency, .machines_alive -->

Log-log slope 0.979 (0.948 to 1.010, n = 6). Per-machine loss from 1 to 115 machines 8.9%; the reference is one machine whose own spread is about 9%, so efficiencies are about 1 +- 0.1. The last three are estimated (no one-machine reference of the same setup). <!-- facts: scale.loglog_slope, scale.per_machine_loss_1_to_115 -->

### 5.6 Loop tick and live latency

| machines alive | scheduled tick p50 s | p95 s | ticks |
|---|---|---|---|
| 1 | 6.4 | 8.8 | 55 |
| 4 | 9.0 | 13.0 | 54 |
| 16 | 18.3 | 27.8 | 53 |
| 62 | 43.3 | 101.3 | 36 |
| 94 | 58.4 | 141.7 | 27 |
| 115 | 73.4 | 97.6 | 85 |

<!-- facts: scale.n*.tick_s_p50_scheduled, tick_s_p95_scheduled -->

Fit: median scheduled tick = 7.2 s + 0.567 s per machine (0.522 to 0.613; R^2 = 0.997, n = 6 rungs). Straight-line projections (untested): 84 s at 135 machines, 177 s at 300. The harness had predicted 13 to 15 s at 256 machines on fake Vast with no Salad; the ledger puts the measured tick at 3 to 4 times that prediction. It does not affect the measurement (live passes run separately).

| machines alive | up p50 s | up p95 s | down p50 s | down p95 s | lab pass p50 s | up samples |
|---|---|---|---|---|---|---|
| 1 | 2.6 | 3.3 | 2.2 | 3.1 | 0.19 | 52 |
| 4 | 1.9 | 4.1 | 2.6 | 3.1 | 0.25 | 186 |
| 16 | 2.8 | 5.3 | 2.6 | 3.0 | 0.40 | 785 |
| 62 | 4.3 | 5.8 | 2.5 | 3.6 | 0.40 | 2,941 |
| 94 | 4.1 | 6.1 | 2.0 | 3.0 | 1.03 | 4,001 |
| 115 | 5.0 | 6.3 | 1.9 | 2.9 | 1.88 | 20,106 |

<!-- facts: scale.n*.up_s_p50, up_s_p95, down_s_p50, down_s_p95, pass_s_p50 -->

Publish-to-worker (down) latency stays at 1.9 to 2.7 s (median). Up latency (worker's read to the referee's call) grows from 1.9 s to 5.0 s, and the lab's median live pass from 0.2 s to 1.9 s. None of this limited the run: all 20,106 block-5 lines were judged, with 0 invalid and 1,534 matches live-checked, 0 bad. <!-- facts: scale.tick_p50_intercept, scale.tick_p50_slope, scale.tick_p50_r2, scale.tick_p50_at135, scale.tick_p50_at300, scale.down_s_p50.min, scale.down_s_p50.max, scale.up_s_p50.min, scale.up_s_p50.max, scale.pass_s_p50.min, scale.pass_s_p50.max, b5.stat_lines, b5.invalid_stat_lines, b5.live_checked, b5.live_bad -->

### 5.7 Tries: how much was searched

Block 5: 2^48.56 tries; Salad 2^47.45, Vast 2^47.65. The D=52 runs pooled searched 2^47.62 tries and the eight D=64 runs 2^48.63. Over all 34 measured runs the analysis read 31,095 stat lines, 0 invalid, 207,162 listed matches (`analysis/all/summary.json`, sums over runs). <!-- facts: b5.log2_tries, b5.salad.log2_tries, b5.vast.log2_tries, all.D52.log2_tries, all.D64.log2_tries -->

### 5.8 Checks run and outcomes

| check | scope | outcome |
|---|---|---|
| Sum of a task's counted `matches_n` against `len(result.matches)` | 451 tasks with a result, 34 runs | 447 equal; 4 "explained restart" (a pass restarted within an attempt: the last pass equals the result; 2 in block 5, 1 each in two block-3 runs); 0 unexplained mismatches |
| Listed hit records unique and in range | all runs | 0 duplicate keys, 0 out of range (207,162 listed records) |
| Dispersion, conditional on total, per run | 34 runs (4 with no matches have no test) | none flagged at 0.01; smallest conditional p = 0.049; smallest unconditional p = 0.011 (`analysis/all/checks.csv`, check = dispersion) |
| Dispersion, block 5 | 20,106 lines | index 0.994, p = 0.68; unconditional index 1.015, p over 0.31 |
| Most extreme line per run, Sidak over the run's lines | 34 runs | 2 flagged: block 3 5090 K=2^22 line p_adj = 0.030 (of 121 lines) and 5090 K=2^24 line p_adj = 0.044 (of 129); about 1.7 expected by chance at 0.05 over 34 runs |
| Block 5 extreme line, Sidak-adjusted | 20,106 lines | p_adj = 0.930 |
| Time-rescaling, block 5 | 20 bins | p = 0.275 |
| Referee live check | block 5 | 1,534 matches checked, 0 bad; the 3 fewer than the 1,537 listed: reason not recorded |
| Task verification | block 5 | 311 of 5,569 tasks verified at the stop (the rest not needed); a verification failure is not recorded, and the run ended succeeded |
| Offline recomputation of every listed match | none | not done (R-M18) |

Checks and flags live in `analysis/all/checks.csv` and `summary.json` `problems`. <!-- facts: b5.stat_lines, b5.dispersion_index, b5.dispersion_p, all.line_outlier1.p_adjusted, all.line_outlier1.lines, all.line_outlier2.p_adjusted, all.line_outlier2.lines, b5.rescaling_p, b5.live_checked, b5.live_bad, b5.matches_observed -->

## 6. Projection: solving every group

Method: section 2.3. Conversion uses block 5's measured per-card rate (2^29.36 tries/s, n = 135 searching cards) and its dollars per 2^40 tries: in-task 0.0998 (0.0774 to 0.1082; Salad price assumed) and rented + one tail 0.1534 (0.1427 to 0.1655; tails assumed). The in-task price is the cost of tries performed; the rented-plus-tail price also pays dead launches, boot and one assumed tail per machine at roughly 90-minute machine lives. A campaign with longer machine lives would pay less of that, so the true cost lies between the two.

| D=64, N = 2^10 | log2 tries, all solved | log2 tries for 90% / 99% | card-hours RTX 5080 (95% spread) | wall h at 135 cards | cost in-task | cost all rented + tail |
|---|---|---|---|---|---|---|
| M = 2^12 (K = 2^22) | 54.91 | 53.20 / 54.20 | 13,643 (10,225 to 19,273) | 101.1 | $3,069 (2,300 to 4,335) | $4,718 (3,536 to 6,665) |
| M = 2^16 (K = 2^26) | 50.91 | 49.20 / 50.20 | 853 (639 to 1,205) | 6.3 | $192 (144 to 271) | $295 (221 to 417) |

<!-- facts: proj.M2p12.*, proj.M2p16.* -->

Intervals are the spread (2.5% to 97.5%) of the random completion time with the price at its point value. The price's own 95% interval at the expected tries adds -22% to +8% on the in-task M = 2^16 number ($149 to $208). Block 5 itself stopped at 2^48.56 tries, -2.35 log2 units short of the all-solved expectation for M = 2^16 (a factor of 5.1). Salad-only in-task / with tail: M = 2^16 $121 / $254; M = 2^12 $1,937 / $4,070.

**Assumptions:** equal group sizes; 135 cards searching continuously (block 5 reached about 115 alive in steady state, so wall times are a lower bound); linear scaling (holds to 115 machines); rate and prices as in block 5 for both M values (rate flat to K = 2^26 on 5080s; a 3090 would lose 10 to 20%); Salad's list price and the tails as assumed; no change in supply. The conclusion: M = 2^16 fits under the $500 cap with room for the unlucky tail of the spread, M = 2^12 does not. <!-- facts: proj.rate_per_card, proj.unit_usd_in_task, proj.unit_usd_rented_tail, proj.M2p16.usd_in_task_price_ci_rel_lo, proj.M2p16.usd_in_task_price_ci_rel_hi, proj.M2p16.usd_in_task_price_ci, b5.log2_tries, proj.block5_log2_tries_over_M16_all_solved, proj.M2p16.usd_in_task_salad, proj.M2p16.usd_rented_tail_salad, proj.M2p12.usd_in_task_salad, proj.M2p12.usd_rented_tail_salad -->

## 7. Cost accounting

Ledger total $100.58 of $500 (20%, assumed: billed prices plus the lab's own tails, Salad's price taken as billed). Manifests sum to the same figure (smoke counted once). By invocation (order smoke, block 3, block 2, block 4, block 5) and split by provider at the machine level:

| invocation | ledger | manifest sum | Salad rented | Salad tail | Vast rented | Vast tail |
|---|---|---|---|---|---|---|
| smoke | $0.41 | $0.41 | $0.17 | $0.23 | $0.00 | $0.00 |
| block 3 | $5.36 | $5.36 | $2.26 | $3.10 | $0.00 | $0.00 |
| block 2 | $5.51 | $5.51 | $0.80 | $1.29 | $2.21 | $1.22 |
| block 4 | $31.57 | $31.57 | $9.35 | $9.84 | $9.05 | $3.32 |
| block 5 | $57.73 | $57.73 | $16.63 | $6.51 | $30.52 | $4.08 |

<!-- facts: cost.*.ledger_delta, cost.*.manifest_sum; file: report-data.json cost_by_block (machines.csv sums) -->

Block 5 alone is 57% of the spend and used 16% of its $360 budget: Salad $23.14 and Vast $34.59; $47.14 was rented time and $10.59 assumed tails. The two cancelled Salad 4090 runs cost $0. Blocks 2 to 4 together are 43% of the total. Window length 4.87 h. The machine-level provider split is summed from `analysis/all/machines.csv` (rented_usd and tail_usd) and reproduces each block's ledger figure to the cent. <!-- facts: cost.total_ledger, cost.cap, cost.share_of_cap, cost.block5.share_of_total, cost.block5.share_of_budget, cost.block5_budget, cost.block5.salad, cost.block5.vast, cost.block5.rented_no_tail, cost.block5.tail, cost.cancelled_spend, cost.blocks_2_to_4_share_of_total, cost.window_hours -->

Cost per 2^40 tries on all bases, by card and provider, is in section 5.3; per K in section 5.4.

## 8. Caveats and deviations from the approved design

**Caveats**

1. Every Salad dollar rests on two assumptions that were not measured: that the batch list price is what Salad bills, and that billing stops 1,860 s after deletion. Salad has no spend API; the owner can calibrate from Salad's Billing & Usage page. The Vast tail of 600 s is the lab's rule. No provider invoice was read.
2. Each block-2 setup is one run of three machines and each block-3 K point is one run; ranges and noise come from replicates and no single comparison is treated as an effect. The replicate scheme assumes D does not change per-try speed, which these data cannot check.
3. Machines inside a run share hosts and hours, so machine-level intervals are optimistic. Blocks 2 and 3 ran at different hours from block 5, and supply moved during the window (no Salad 4090 at all; 61% Salad yield in block 5). Only block 5 has both providers in the same hours.
4. The stopping rule (stop at 1,537 matches) fixes the count and lets tries vary; the ratio's bias is about 0.07%.
5. Listed matches were checked live (two per stat line) and at task verification; not exhaustively offline. Two block-5 tasks restarted a pass within an attempt, and their line sums were reconciled to the last pass; two lines in block 3 were flagged as Poisson outliers after adjustment (0.03 and 0.04, among 121 and 129 lines).
6. The solved-group excess (+1.5 sd at the end) is the one place where D=64 leans away from the law.
7. The 3090's K = 2^26 drop is 19% from the run pair and 11% from the machine pool; the cause is untested. GPU temperature is present on only 232 of 461 machine rows.
8. Rates of Salad's RTX 4090 and any D=64 cell of block 2 beyond 0 to 2 matches carry no match-law information.

**Deviations from the approved design**

* Order: smoke, block 3, block 2, block 4, block 5, run one after another (R-M17), not blocks 2 and 3 side by side; whole programme took 4.9 h of the 16 h window.
* Block 5: budget $360 in the plan against the spec's $400 (11 h cap unchanged); K = 2^26 (rule R-M16) against the spec's default 2^22; 165 machines requested (45 Salad + 120 Vast) against the spec's about 48 Salad + 30 to 40 Vast; no second beside-run was launched. It stopped after 99.6 minutes on its stop rule, not at the caps.
* Blocks 3 and 4: the match target was set to 10^9, so the time cap (1,200 s and 1,500 s) ended every run, where the spec said D=52 runs stop at 2^10.6 matches or 20 minutes. Six of block 2's seven D=52 runs reached 1,537 matches and stopped on count; the seventh (3090 Vast) ended on the time cap with 1,376. The reason for the 10^9 setting is not recorded in the plan; ruling R-M10 records its effect.
* The offline re-check of every listed match (spec section 6) was dropped (R-M18).
* Block 4's top rung got 113 rentals of the 165 requested (market supply); the spec's "about 160" was not reached.
* The plan placed Vast on-demand only in block 2 as specified; block 3 used Salad only, as specified.
* One extra false start at 19:40 (R-M15, nothing rented).
* Of the analysis follow-ups parked by R-M6, the cross-checks of Task 2(b) were built into the analysis tool (section 5.8); only the offline recompute (M3) was dropped (R-M18).

**Disagreements between sources**

* `report.md` says the max rung rented 113 machines with 101 searching and 94 alive; the build ledger (`progress.md`) says "the market gave 94 of 165". Both are right: 94 is the steady-state alive median, 113 the rentals (`b4.max.machines_rented`, `scale.n94`).
* `progress.md` says block 2 had "14 measured runs"; the block-2 invocation measured 13 (16 entries, 2 cancelled, 1 smoke run counted in the smoke invocation), 14 with the smoke.
* Spec section 5 caps block 5 at $400; the plan JSON and ledger use $360.
* `progress.md` first describes block 4's "live latency stays flat"; it then corrects itself: only publish-to-worker is flat, up-latency grows from 1.9 to 5.0 s.
* `report.md` marks the first block-2 run and the smoke as one run (`20261222-194103-4879c1`); the plan lists 16 block-2 entries and the ledger shows the smoke launched under `--only`, so the 36 runs are 16 + 14 + 5 + 1 with the smoke inside the 16.

## 9. Decisions made during the programme

Rulings from `progress.md`, each with what it costs if wrong.

* **R-M1.** T6 reads a top-level `io_workers` from the plan (default 8) and sets `LAB_FLEET_IO_WORKERS` in each launch's env. Cost if wrong: one env var.
* **R-M2.** On-disk table cache (`$POWCHAIN_TABLE_CACHE`, keyed by key seed, groups, group size, difficulty, density shift and a format version), so K = 2^26 runs do not measure the table build. Cost if wrong: a stale cache only if the key misses a parameter; the version bump guards that.
* **R-M3.** The loop writes `[tick] n=<int> kind=<scheduled|handoff> s=<float> machines=<int>` per tick so block 4 can report tick times. Cost if wrong: one parser line.
* Unnumbered (standing ruling): an agent stopped by API safeguards is re-dispatched once on a narrower brief, never with the work done by the lead. Cost if wrong: not recorded.
* Unnumbered: fold two minor findings of the analysis tool (a rate-gap limit that may drop a rate under jitter over 5 s; a stat line with no `t` breaking the rate chain) into Task 6's dispatch as small fixes. Cost if wrong: not recorded.
* **R-M4.** Plan `io_workers` = 64; accept a few minutes of ramp (an Assign write is serial, about 1.4 s each). Cost if wrong: a few minutes of ramp per run.
* **R-M5.** Accept slower ticks when several Vast loops run at once in blocks 2 and 3 (3-machine, 20-minute-task runs). Cost if wrong: slower re-assignment, which only shifts the clock start the analysis already measures from the first counted line.
* **R-M6.** Leave the deferred minors (M2, M3, M4, M5, M10 and the harness minors). Cost if wrong: M5 shortens a late-booting box's measured time in block 2; M3 and Task-2(b) had to be done before the law was reported.
* **R-M7.** One cheap real entry through the orchestrator before the window (`--only`). Cost if wrong: about $2.5.
* **R-M8.** Add the orchestrator's run files to the common git exclude so launches are not dirty. Cost if wrong: a dirty snapshot per run, harmless.
* **R-M9.** Do not build the two extra stop rules (stalled counted lines; invalid lines outnumbering counted ones); the budget caps money and runs were checked every 20 to 30 minutes. Cost if wrong: not recorded in the ledger.
* **R-M10.** Leave block 3's per-task timeouts; the referee ends each block-3 run at 1,200 s from its first counted line, well before a 2x timeout. Cost if wrong: not recorded in the ledger.
* **R-M11.** The window opens with the `--only` smoke, a block-2 Salad RTX 5080 entry, so its data counts; the deadline is the smoke start plus 16 h. Cost if wrong: not recorded in the ledger (R-M13 later records the consequence for block 5's length).
* **R-M12.** Send three guarded status-read fixes back to the fix-wave agent (N1, N2, check 3, plus N3), because each could cancel a healthy block-5 run. Cost if wrong: about 20 minutes before the window.
* **R-M13.** Block 5's latest start for its full 11 h is 4 h 09 min into the window, not 6 h 09 min; accept a shorter block 5. Cost if wrong: a wider interval if K stays at 2^22.
* **R-M14.** Park the out-of-scope items (no "lines stopped growing" rule; an unreadable manifest holds unknowns; block 5's 60-minute task timeout sized at 2^22, check block 3's 2^26 rate before choosing K). Cost if wrong: not recorded in the ledger. The check it asks for passed: the 2^26 rate was 0.98 x the 2^22 rate, so no smaller K was needed.
* **R-M15.** Use `programme/providers.env` without the `PATH` line (the loader does not expand `$PATH`). Cost if wrong: not recorded; the first launch attempt, without it, failed with rc 1 and nothing was rented.
* **R-M16 (pre-registered before any block-3 data).** Block 5's K = the largest of {2^22, 2^24, 2^26} whose RTX 5080 in-task rate is at least 0.8 x the 2^22 rate, default 2^22. Cost if wrong: too small a K widens block 5's interval; too large shortens block 5.
* **R-M17.** Run order smoke, block 3, 2, 4, 5, one orchestrator per run dir. Cost if wrong: not recorded; the ledger's reason is that block 3 first gives K early and Salad's ceiling of 45 makes blocks 2 and 3 two waves either way.
* **R-M18.** Drop the offline recompute of each listed match (the likely trigger of an agent stop). Cost if wrong: the report must say matches were checked live (sampled) and at task verification, not exhaustively offline; it does.

## 10. Provenance

Run ids (all `2026122x-...`), by block, are in the parameter tables of section 4. Data files, all under `/home/user/.superset/projects/laboratory/.worktrees/d64-run/programme/analysis/` (`analysis/` below):

* Per block: `analysis/{smoke,block2,block3,block4,block5}/` with `summary.json`, `setups.csv`, `scaling.csv`, `checks.csv`, `machines.csv`, `matches_t.csv`, `solved_groups_t.csv`, `stat_lines.csv` (large) and PNG figures. `analysis/all/` pools the 34 measured runs (`summary.json` 194 KB; `solved_groups_t.csv` 31,095 rows; `stat_lines.csv` 7.8 MB).
* Facts: `research/21-d64-measurement/facts.json`, produced by `derive_facts.py` from those files; the short report is `research/21-d64-measurement/report.md`; `research/21-d64-measurement/data/` holds its figures and small tables.
* Orchestrator ledger `d64-run/programme.jsonl` (196 events); plan `scripts/powchain_programme_d64.json`; build and run ledger `.superpowers/sdd/2026-12-22-powchain-d64-measurement/progress.md`; spec `docs/superpowers/specs/2026-12-22-powchain-d64-measurement-design.md`.
* Raw runs `d64-run/runs/<run id>/` (not read for this report).
* Figure data: `designs/kit/report-data.json`, rebuilt by `designs/kit/build_report_data.py`.

Run ids by block: Smoke and block 2: `20261222-203204-f82723` (b2-rtx3090-salad-d64); `20261222-203217-a55e58` (b2-rtx3090-salad-d52); `20261222-203228-53f865` (b2-rtx3090-vast-d64); `20261222-203338-5f4710` (b2-rtx3090-vast-d52); `20261222-203350-fbf1cb` (b2-rtx4090-salad-d64); `20261222-203402-f55793` (b2-rtx4090-salad-d52); `20261222-203447-517b9c` (b2-rtx4090-vast-d64); `20261222-203557-9b2e85` (b2-rtx4090-vast-d52); `20261222-203610-9c9b06` (b2-rtx5080-salad-d64); `20261222-194103-4879c1` (b2-rtx5080-salad-d52); `20261222-203707-e83e38` (b2-rtx5080-vast-d64); `20261222-203817-61a122` (b2-rtx5080-vast-d52); `20261222-203829-c7f8d1` (b2-rtx5090-salad-d64); `20261222-203841-34ee14` (b2-rtx5090-salad-d52); `20261222-203926-ba5251` (b2-rtx5090-vast-d64); `20261222-204036-a8e7f7` (b2-rtx5090-vast-d52). Block 3: `20261222-200524-bdb212` (b3-rtx5080-k18); `20261222-200536-f34b19` (b3-rtx5080-k20); `20261222-200548-69e8bf` (b3-rtx5080-k22); `20261222-200602-cf952b` (b3-rtx5080-k24); `20261222-200614-d5b839` (b3-rtx5080-k26); `20261222-200627-804542` (b3-rtx3090-k18); `20261222-200640-f98263` (b3-rtx3090-k20); `20261222-200652-f53865` (b3-rtx3090-k22); `20261222-200705-3ea80e` (b3-rtx3090-k24); `20261222-200717-c358c8` (b3-rtx3090-k26); `20261222-200730-dc1d25` (b3-rtx5090-k22); `20261222-200743-099b4c` (b3-rtx5090-k24); `20261222-200755-be4647` (b3-rtx5080-k22-g64); `20261222-200807-f988a0` (b3-rtx5080-k22-g16384). Block 4: `20261222-210321-6dfe66` (b4-rtx5080-m1); `20261222-210333-ac29f4` (b4-rtx5080-m4); `20261222-210346-a71c6a` (b4-rtx5080-m16); `20261222-213231-c0e1d6` (b4-rtx5080-m64); `20261222-220613-61816f` (b4-rtx5080-mmax). Block 5: `20261222-224103-6d3cc4` (b5-rtx5080-d64-full).

## 11. Figures

Every figure's data is a key in `report-data.json` ({"note", "columns", "rows"}). Figure titles state the finding.

| # | key in report-data.json | title (the finding) | what is plotted | rows |
|---|---|---|---|---|
| F1 | `b5_matches_t` | Block 5 found 1,537 matches against 1,505 expected, inside the 95% band at every minute | x: minutes since run start; y: cumulative matches; series: observed, expected, band lo/hi; optional second axis machines_reporting | 104 |
| F2 | `b5_solved_t` | 809 of 1,024 groups were solved against 789 expected; the observed curve ran slightly above its band | x: minutes since run start; y: groups solved; series: observed, expected, band lo/hi (column log2_tries gives an alternative x) | 300 |
| F3 | `b4max_matches_t` | At D=52 with 101 searching machines the matches curve follows the law over 29 minutes | x: minutes; y: cumulative matches; series: observed, expected, band; machines_reporting shows the ramp | 29 |
| F4 | `b4max_solved_t` | At D=52 the largest fleet solved every group early, inside the band | x: minutes; y: groups solved; series: observed, expected, band | 300 |
| F5 | `forest_ratio` | Every run's observed/expected matches has an interval that contains 1 except one marginal case; pooled D=52 is within 0.6% and D=64 within 7% | x: observed/expected with Garwood 95% interval; y: one row per run (grouped by block), pooled rows at the bottom; reference line at 1 | 36 |
| F6 | `rate_vs_k` | Rate is flat in K for the RTX 5080 and 5090 and drops for the RTX 3090 at 2^26 | x: log2 K; y: log2 tries/s per machine with 95% bootstrap; series: card (and provider for the large-fleet points) | 16 |
| F7 | `split_k22` | At fixed K = 2^22, the split of K into N and M changes the 5080 rate by at most 14% | x: split (N, M); y: log2 rate with 95% interval | 3 |
| F8 | `cost_card_provider` | Salad is about half the price of Vast per 2^40 tries in-task for every card both carry | x: card x provider (D=52, D=64 and mean); y: in-task $ per 2^40 tries with interval; secondary: rented + tail; block 5 rows for the 5080 | 23 |
| F9 | `machine_rates` | Machines of one card and provider agree to about 9%; providers agree to within 7% for the same card | x: card x provider; y: per-machine sustained log2 tries/s (strip or box plot over the rows; filter block 5 for the large sample) | 403 |
| F10 | `scaling` | Aggregate tries/s grows almost linearly with machine count (log-log slope 0.98) | x: machines alive (log); y: aggregate 2^x tries/s; reference line slope 1 through the one-machine point; efficiency as labels | 6 |
| F11 | `tick_vs_machines` | The laptop loop's tick grows 0.57 s per machine and reaches 73 s at 115 machines | x: machines alive; y: scheduled tick seconds, p50 and p95, with the fitted line (fit block) and the 135-machine projection | 6 |
| F12 | `latency_vs_machines` | Down latency stays near 2 to 3 s while up latency grows from 1.9 to 5.0 s over 115 machines | x: machines alive; y: seconds; series: up p50/p95, down p50/p95, lab pass p50 | 6 |
| F13 | `cost_by_block` | Block 5 is 57% of the $100.58 spent; blocks 2 to 4 are 43% | x: block (invocation order); y: ledger $, stacked by provider (rented + tail) from the machine-level columns | 5 |
| F14 | `b5_providers` | On the same card in the same hours Vast cost 1.9 times Salad in-task and 1.3 times with dead launches and tails | x: basis (in-task, all rented, + tail); y: $ per 2^40 tries; series: provider; launch_yield as a side annotation | 3 |
| F15 | `projection_curves` | Solving the groups at M = 2^16 needs 16 times fewer tries than at M = 2^12; 90% costs 31% of all | x: log2 tries; y: expected fraction of the 1,024 groups solved; series: M = 2^12, 2^16; vertical markers: block 5 stop and the all-solved expectations (markers block) | 57 |
| F16 | `projection_table` | All groups at M = 2^16 cost $192 to $295; at M = 2^12 $3,069 to $4,718 | x: setup; y: cost (in-task and + tail) with the completion-time spread as error bars | 2 |

Tables in the report (numbered by their section): parameters x4 (section 4), match ratio per run (5.1), D=64 matches and solved checkpoints x2 (5.2), hardware (5.3), per-machine rates (5.3), block 5 providers (5.3), K sweep (5.4), split (5.4), scaling (5.5), tick (5.6), latency (5.6), checks (5.8), projection (6), cost by block (7).
