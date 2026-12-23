# The benchmark {#bm}

Every phase of the campaign measures the same benchmark workload, and every result is read against the same law. This section defines both; the later sections use its equations and tests by reference.

In the owner's words: "we are only doing 2048 modmult as a benchmark for general experiments." One try is one 2048-bit modular multiplication, then a 160-bit hash of the 256-byte result, then a check of its low $D$ bits against the $K$ keys. The keys are arranged as $N$ groups of $M$ keys, so $K = N \times M$, and $D$ is the difficulty. The law below depends on no property of the workload beyond that per-try match probability.

## The law {#bm-law}

The law has three parts: the number of matches after a given number of tries, the number of groups solved, and the tries needed to solve a fraction of the groups or all of them.

### Matches {#bm-matches}

A try is a uniform draw as far as the match test is concerned: its low $D$ bits equal one of the $K = N \times M$ keys with probability $K / 2^D$ (keys distinct). After $T$ tries the number of matches is Binomial($T$, $K / 2^D$); with $K / 2^D$ tiny this is Poisson with mean

<!-- eq: bm-mean -->
$$E = \frac{T\,K}{2^{D}}, \qquad K = \sum_{g=1}^{N} M_g .$$

The same holds on any subset of tries, so counts on disjoint sets of stat lines are independent Poisson variables, and the observed/expected ratio $r = k / E$ for a count $k$ has the exact (Garwood) 95% interval

<!-- eq: bm-garwood -->
$$\left[\tfrac{1}{2E}\,\chi^{2}_{0.025}(2k),\ \tfrac{1}{2E}\,\chi^{2}_{0.975}(2k+2)\right].$$

At D=64 with K = 2^26 a try matches with probability 2^−38, so the 2^48.56 tries of the D=64 programme's main run (block 5, [[sec:d64-time]]) are expected to make about 1,505 matches. Stopping at a fixed count (the stop rule of block 5 and of the D=52 runs that reached 1,537) makes the ratio biased by about $1/n$; for $n$ = 1,537 that is 0.07%, negligible against ±5%. Runs that ended on the time cap (blocks 3 and 4, and the D=64 runs of block 2) carry no such bias.

Matches per dollar follow directly: ($K / 2^D$) × (tries per dollar). At fixed $D$ they scale with $K$ × rate, which is why the log-log slope of matches per dollar against $K$ is tested against 1 in [[sec:d64-nm]].

### Solved groups {#bm-solved}

A group $g$ of $M_g$ keys is hit by a try with probability $M_g / 2^D$. Under the Poisson law above, the group's first match after $T$ tries has probability

<!-- eq: bm-group -->
$$p_g(T) = 1 - e^{-T M_g / 2^{D}} .$$

Groups are disjoint key sets, so their hit counts are independent and the number solved, $S(T)$, has

<!-- eq: bm-solved -->
$$\mathbb{E}\,S(T) = \sum_{g=1}^{N} p_g(T), \qquad \operatorname{Var}\,S(T) = \sum_{g=1}^{N} p_g(T)\bigl(1-p_g(T)\bigr).$$

The band drawn on the solved-groups figures is $\mathbb{E}S \pm 1.96\sqrt{\operatorname{Var}S}$ with the drawn group sizes $M_g$ where the key seed is known. The observed $S$ is the number of distinct groups with a listed hit; a stat line whose match count exceeds its 40 listed records would make $S$ a lower bound from then on (it never happened: lower-bound lines = 0 in block 5). The ratio interval reported for solved groups is the observed over the two ends of the expected band: it reflects the expectation's own sampling spread and is not a count interval. At equal sizes $S(T) = N (1 - e^{-\lambda T})$ with $\lambda = M / 2^D$.

### Tries to solve a fraction, and every group {#bm-fraction}

With equal groups, each group's first match is an independent exponential waiting time (in tries) with rate $\lambda = M / 2^D$. The expected fraction of groups solved reaches $f$ after

<!-- eq: bm-fraction-tries -->
$$T_f = \frac{-\ln(1-f)}{\lambda} = -\ln(1-f)\,\frac{2^{D}}{M}.$$

Solving all $N$ groups is the maximum of $N$ independent exponentials:

<!-- eq: bm-all-tries -->
$$\mathbb{E}\,T_{\text{all}} = \frac{H_N}{\lambda}, \quad H_N = \sum_{k=1}^{N}\frac{1}{k}, \qquad \operatorname{Var}\,T_{\text{all}} = \frac{1}{\lambda^{2}}\sum_{k=1}^{N}\frac{1}{k^{2}}, \qquad \Pr(T_{\text{all}} \le T) = \bigl(1-e^{-\lambda T}\bigr)^{N}.$$

For $N$ = 1,024, $H_N$ = 7.509 and the standard deviation is 17.1% of the mean. The 95% spread of the random completion time comes from the quantile $T_q = -\ln\bigl(1-q^{1/N}\bigr)/\lambda$ at $q$ = 0.025 and 0.975. Because $-\ln(1-f)/H_N$ is independent of $D$ and $M$, 50%, 90% and 99% of the groups cost 9.2%, 30.7% and 61.3% of the all-groups expectation. <!-- facts: d64.b5.stopping_bias, d64.b5.solved_t.lower_bound_lines, d64.proj.H_N, d64.proj.sd_over_mean, d64.proj.M2p16.cost_frac_50pct_vs_all, d64.proj.M2p16.cost_frac_90pct_vs_all, d64.proj.M2p16.cost_frac_99pct_vs_all -->

If the group sizes vary, group $g$ is first hit after an exponential number of tries with rate $M_g / 2^D$, independently of the other groups, and the work $W$ to solve every group has mean and distribution function

<!-- eq: bm-ew -->
$$\mathbb{E}[W] = \int_0^\infty \Bigl[1-\prod_{g=1}^{N}\bigl(1-e^{-M_g w/2^{D}}\bigr)\Bigr]\,dw, \qquad F(w) = \Pr(W \le w) = \prod_{g=1}^{N}\bigl(1-e^{-M_g w/2^{D}}\bigr),$$

which reduce to [[eq:bm-all-tries]] when all $M_g$ are equal. A run's percentile under the law is $F$ at its observed $W$. Sizes spread evenly over 3,072 to 5,120 cost 1.08 × the equal-size figure at the same mean (derived; block 5's groups were all 65,536). <!-- facts: d64.proj.unequal_sizes_over_equal -->

Phases 1 and 2 used one key table throughout, key seed 1: $N$ = 1,024 groups with sizes drawn from 3,072 to 5,120, $K$ = 4,194,813 = 2^22.00 keys. For it [[eq:bm-ew]] gives E[W] = 1.9858 × 10^−3 × 2^D, that is 2^43.02 tries at D=52, 2^47.02 at D=56 and 2^55.02 at D=64 (derived, exact for the real sizes). The work of one run varies about that mean with a coefficient of variation of 18.4%; its 5th, 95th and 99th percentiles are 0.763, 1.344 and 1.585 × E[W]. Taking every group at the mean size underestimates E[W] by 7.7%, because the smallest groups tend to be the last ones solved. The fresh key seeds of phase 3 give laws that differ from this one by at most 0.13% at the 2.5% and 97.5% quantiles ([[sec:en-law]]). Every expected time, percentile and E[W] ratio of a D=52 or D=56 run in this report comes from this statement. <!-- facts: p1.law.groups, p1.law.size_min, p1.law.size_max, p1.law.keys, p1.law.keys_log2, p1.law.coef_e3, p1.law.ew_d52_log2, p1.law.ew_d56_log2, p2.law.log2_EW64, p1.law.cv, p1.law.q05, p1.law.q95, en.law.q99, p1.law.harmonic_bias, en.law.seed_quantile_max_rel_diff -->

## Statistics used {#bm-stats}

* *Garwood interval* for every observed/expected ratio [[eq:bm-garwood]]. Exact, so it stays valid for counts of 0 to 2 at D=64 in block 2 (very wide intervals there).
* *Poisson band for matches(t)*: at each minute the 2.5% and 97.5% Poisson quantiles of the expected cumulative count. The points are serially correlated, so "fraction of minutes inside" describes one trajectory and is not a test.
* *Dispersion of per-line counts.* Let line $k$ have count $x_k$ and mean $\lambda_k$ = tries × $K / 2^D$. The unconditional Pearson statistic $\chi^2_u=\sum (x_k-\lambda_k)^2/\lambda_k$ has mean $n$ and variance $\sum (2 + 1/\lambda_k)$ (a chi-square($n$) reference would assume 2 per term, but a Poisson term has $2 + 1/\lambda$, so small means would raise false flags); it mixes over-dispersion with a rate that is simply off. The *conditional* statistic given the run's total $X$ (multinomial with $\pi_k=\lambda_k/\sum\lambda$) isolates dispersion: mean $n-1$, variance $2(n-1)+\bigl(\sum 1/\pi_k - n^2-2n+2\bigr)/X$. Both are read on a normal tail; the two-sided $p$ is 2 × the smaller tail; the run flag uses the conditional test at 0.01. The dispersion index reported is chi-square / df.
* *Time-rescaling test.* If matches are a Poisson process with rate $\lambda(t)$, then $\Lambda(t)=\int_0^t\lambda$ turns it into a unit-rate process. The run's counted lines, placed at the midpoint of their rescaled time (cumulative expected matches), are cut into equal bins (min(20, total/5)); chi-square of observed against expected counts given the total, df = bins − 1. It tests the shape of the cumulative curve, not just the total.
* *Sidak correction* for the single most extreme line of a run: with $n$ lines and smallest two-sided exact Poisson $p$, $p_{adj}=1-(1-p_{\min})^{n}$; a line is flagged when $p_{adj}<0.05$.
* *Bootstrap over machines* for every rate and cost interval: 95% percentile interval, 10,000 resamples in the audit of phases 1 and 2 and 4,000, seeded per row, in phase 4. It treats machines as independent draws; machines inside one run share hosts and hours, so these intervals are optimistic. <!-- facts: cmp.src.p12.bootstrap_resamples, cmp.src.d64.bootstrap_resamples -->
* *Replicate noise* (block 2): the same card × provider ran at D=52 and D=64; per-try speed should not depend on $D$, so the two runs are replicates. Per-run sd of a log quantity = $\sqrt{\operatorname{mean}(d^2)/2}$ over the pairs $d$. Two single runs differ by more than $\exp(1.96\sqrt2\,\sigma)$ only about 5% of the time from noise alone.
* *Scaling.* Efficiency = aggregate tries/s / ($n$ × the one-machine reference rate), median over steady minutes; the log-log slope is an ordinary least-squares fit of log2 aggregate on log2 machines over the six fleets.
