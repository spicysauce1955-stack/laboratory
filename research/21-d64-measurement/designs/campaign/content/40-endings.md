# Slow D=56 endings {#en}

Three of the four D=56 runs of phases 1 and 2 needed 1.44–1.56 × the law's mean work to solve every group, the 97th–99th percentile, and with ≤ 50 groups open their solutions came at 0.85 of each run's own earlier pace. On 2026-12-22 a pre-registered investigation (PR #29) asked whether a defect caused this. It added per-epoch try and match counts to the live log, fixed its measures and decision rules before any data and sealed them with a sha256, and made four new D=56 runs, E1–E4, for $64.07 of a $91 cap. Detection, the worker's solved mask and delivery all came out clean, and the new runs' work was unremarkable (0.77–1.06 × the law's mean work, Fisher P = 0.93). The pre-registered verdict is chance plus selection, no defect; nothing in the worker or the loop was changed before D=64. Not pre-registered, and not explained: the new runs ended faster than their own earlier pace (1.26 ×), the opposite of the earlier 0.85. So the law's mean work plans a run, while the law's spread is not shown: 3 of the campaign's 8 D=56 runs ended above its 95th percentile.
<!-- facts: en.prior.P1.w_over_ew, en.prior.D4.w_over_ew, en.prior.*.pct, en.prior.end_ratio_pooled, en.cost.total_usd, en.cost.cap_usd, en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p, en.end.pooled, en.d56.above_p95, en.d56.runs -->

## The question {#en-question}

<!-- finding: Before D=64 the open question was whether the earlier runs' 1.44–1.56 × excess work was a defect; if it was, every D=64 cost and time carried a factor of about 1.44. -->

The audited fact base for phases 1 and 2 ended on an open finding: three of the four D=56 runs (P1-D56, D4, D5) needed 1.438, 1.559 and 1.530 × the mean work the law predicts, and only D2 (1.005) was ordinary. With ≤ 50 groups open the four runs produced solutions at 0.854 of their own earlier pace (95% interval 0.740–0.977, n = 200 solutions, one-sided P = 0.0105). No cause had been found. The fact base's advice was to read every D=64 cost and time as possibly 1.44 × larger until the question was settled (derived from estimated tries: the mean of the four runs' tries searched ÷ the law's mean work, uncalibrated, 1.441, range 0.983–1.692).
<!-- facts: en.prior.P1.w_over_ew, en.prior.D2.w_over_ew, en.prior.D4.w_over_ew, en.prior.D5.w_over_ew, en.prior.end_ratio_pooled, en.prior.end_p_pooled, en.d64.excess -->

What that factor meant in money: the D=64 projection then current put 48 Salad RTX 3090s at $1,965 (1,880–2,090) and 16.6 days for the mean work of 2^55.02 tries (estimated, one assumed billing tail per machine). Multiplied by 1.441 that becomes about $2,832 and 23.9 days (projected), $867 more for the same result. A defect in detection, in the worker's solved mask or in delivery would also have biased every match count the D=64 programme was designed to measure, so the handoff made this investigation a gate: "if the slow endings are a defect, fix it first".
<!-- facts: en.d64.salad3090_usd, en.d64.salad3090_days, en.d64.ew_log2, en.d64.excess, en.d64.salad3090_usd_x_excess, en.d64.salad3090_days_x_excess, en.d64.salad3090_usd_added -->

Two blind spots stopped the earlier analysis from deciding. First, the tries of attempts that never returned a result (cut off at the goal, restarted, lost) were only estimated, and at the very end of a run almost all exposure sits in such attempts: 93% of D2's last-two-groups exposure was estimated. Second, a worker drops a match on any group its solved mask marks as solved, so a wrong mask, or a detection shortfall late in a run, left no trace in the log.
<!-- facts: en.prior.D2.est_share_last2 -->

## The four earlier D=56 runs {#en-earlier}

<!-- finding: Three earlier runs sat at the 97th–99th percentile of the law (1.44–1.56 × the law's mean work); on verified tries alone, a lower bound, P1-D56 was already at 1.43 × (97th), so the excess was not only an artefact of estimated tries. -->

All four ran in rotate mode at D=56 with key_seed 1: 1,024 groups of 3,072–5,120 keys, K = 4,194,813. [[tab:EN-T1]] gives each run's work against the law on the fact base's two bases: calibrated effective tries, where the tries of attempts without a result are estimated (4–26% of all tries), and verified tasks only, a lower bound on the work that needs no estimate.
<!-- facts: en.law.K_ks1, en.param.M_lo, en.param.M_hi, en.prior.*.est_share -->

<!-- table: EN-T1 | The four earlier D=56 runs (phases 1 and 2): work to solve every group against the law, on two bases, and run time on the goal clock (version-0 publish to the 1,024th accepted solution) against the expectation for each run's own fleet. -->
| Run | Machines rented | Work ÷ the law's mean work, effective tries | Percentile | Tries estimated (%) | Work ÷ the law's mean work, verified tries only | Percentile | Goal clock (min) | Expected (min) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| P1-D56 | 21 | 1.438 | 97.3 | 4 | 1.429 | 97.2 | 312.6 | 217.7 |
| D2 | 56 | 1.005 | 58.8 | 26 | 0.722 | 1.8 | 78.0 | 77.8 |
| D4 | 83 | 1.559 | 98.8 | 18 | 1.322 | 94.2 | 150.7 | 107.5 |
| D5 | 78 | 1.530 | 98.6 | 20 | 1.345 | 95.0 | 148.3 | 101.4 |
<!-- source: facts/stats/data/luck_runtime_quantiles.csv, tries_summary.csv; facts/perf/data/luck_d56.csv (tries_verified), run_summary.csv. Effective tries are estimated (calibrated per run); verified-only W is measured; percentiles are derived. Run ids: P1 20261221-175959-dcc264, D2 20261221-203415-f5e513, D4 20261221-231839-20e3bf, D5 20261222-015309-78a1a8. -->
<!-- facts: en.prior.*.rented, en.prior.*.w_over_ew, en.prior.*.pct, en.prior.*.est_share, en.prior.*.verified_w_over_ew, en.prior.*.verified_pct, en.prior.*.goal_min, en.prior.*.expected_min -->

### The law for the work to solve every group {#en-law}

Solving every group takes the largest of the N independent first-hit waits, W; its mean E[W] and distribution function F are [[eq:bm-ew]], and a run's percentile is F at its observed W. For key_seed 1's group sizes the law's mean work E[W] is 2^47.02 tries at D=56, with a coefficient of variation of 18.4% ([[sec:bm-fraction]]). The law is skewed to the right ([[tab:EN-T2]]; [[fig:EN-F4]] marks its 95th percentile): its central 95% range is 0.735–1.448 × the mean and its 99th percentile 1.585 ×. Most of the work is in the ending: in expectation 52% of all tries go to the last 24 groups, 21% to the last two and 14% to the last one, because the smallest groups tend to finish last.
<!-- facts: en.law.ew_ks1_log2, en.law.cv, en.law.q025, en.law.q975, en.law.q99, en.law.share_last24, en.law.share_last2, en.law.share_last1 -->

<!-- table: EN-T2 | Quantiles of the work to solve all 1,024 groups, as multiples of the law's mean work, for key_seed 1's group sizes (derived, exact). At the 2.5% and 97.5% quantiles the laws for E1–E4's key seeds differ from it by at most 0.13%. -->
| Percentile | 1 | 5 | 10 | 25 | 50 | 75 | 90 | 95 | 99 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Work ÷ the law's mean work | 0.704 | 0.763 | 0.800 | 0.871 | 0.968 | 1.094 | 1.239 | 1.344 | 1.585 |
<!-- source: facts/stats/data/model_summary.csv (q01_over_mean … q99_over_mean). -->
<!-- facts: en.law.q01, en.law.q05, en.law.q10, en.law.q25, en.law.q50, en.law.q75, en.law.q90, en.law.q95, en.law.q99, en.law.seed_quantile_max_rel_diff -->

### How unusual the earlier endings were {#en-unusual}

Under the law each run's percentile is uniform, so three of four at the 97th–99th percentile is improbable: Fisher's combination of the four run times gives P = 8.6 × 10^−4 (estimated, from 50,000 simulations of each run's fleet). The slowness sat in the ending. With ≤ 50 groups open the four runs ran at 0.854 of their own earlier pace (0.740–0.977, P = 0.0105), 0.828 without D5 (0.701–0.966) and 0.825 on verified tries alone (P = 0.002); by bin it was 0.886 at 11–50 groups open, 0.925 at 3–10 and 0.424 for the last two ([[tab:EN-T11]]).
<!-- facts: en.prior.fisher_p, en.prior.end_ratio_pooled, en.prior.end_p_pooled, en.prior.end_ratio_noD5, en.prior.end_ratio_verified, en.prior.end_p_verified, en.prior.rate_bin.11-50, en.prior.rate_bin.3-10, en.prior.rate_bin.1-2 -->

The fact base attached two caveats that no p-value corrects. The runs were examined because they ended slowly, and the ≤ 50 boundary was chosen after seeing an earlier end-phase table. The estimated tries are not the whole story either: on verified tries only, which can only understate W, P1-D56 was at 1.429 × the law's mean work (percentile 97.2) and D4 and D5 at 1.322 and 1.345 (percentiles 94.2 and 95.0); the combined P on that basis is 0.016 (derived).
<!-- facts: en.prior.P1.verified_w_over_ew, en.prior.P1.verified_pct, en.prior.D4.verified_w_over_ew, en.prior.D5.verified_w_over_ew, en.prior.D4.verified_pct, en.prior.D5.verified_pct, en.prior.verified_fisher_p -->

### Hypotheses {#en-hypotheses}

<!-- finding: Four candidate causes were already ruled out from the earlier runs' data; three possible defects and the accounting itself needed new measurements, and the investigation was built to test exactly those. -->

[[tab:EN-T3]] lists every explanation considered, what it predicts and how it was settled. The first four were settled from the earlier runs' own data by the fact base. The next four were the ones the earlier logs could not test; each became a pre-registered measure with a decision rule. The last is what remains if all the others fail.

<!-- table: EN-T3 | Explanations considered for the slow endings, what each predicts, the test, and the outcome. Rows 1–4: fact base, before E1–E4. Rows 5–9: pre-registered measures on E1–E4. -->
| # | Explanation | Predicts | Test | Outcome |
|---:|---|---|---|---|
| 1 | Hard groups | the same groups end late in every run (all four used the same keys) | cross-run rank correlation of per-group solve exposure | ruled out: Spearman −0.043 to 0.029 |
| 2 | The known lost-hits bug (re-run lines dropped) | delivering the lost hits restores the end rate | end rate with the 58 visible lost hits delivered | ruled out as the cause: 0.854 becomes 0.855; none was on a last group |
| 3 | The fleet shrinking at the end | fewer machines searching in the ending | attempts running at the goal that reported within 120 s | ruled out: 157 of 158 |
| 4 | Wrong try rates | try counts off in the ending | tries measured in verified tasks | ruled out for verified tasks; tries without a result were estimated |
| 5 | Card-side detection shortfall late in a run (kernel or lookup) | fewer matches per try with few groups open | measure 1 | ruled out: 1.016 (1.000–1.032) with ≤ 50 open |
| 6 | Wrong solved mask on the worker | matches on open groups skipped as solved | measure 2 | ruled out: 0 cases in 24,442 |
| 7 | Hits lost between worker and referee | hit lines written but never delivered | measure 3 | ruled out: 0 lost of 4,147 |
| 8 | Wrong accounting or exposure definition | the excess recurs once every try is measured | measure 4 | not supported: 0.77–1.06 × the law's mean work, Fisher P = 0.93 |
| 9 | Chance plus selection | new runs, not selected, are clean on rows 5–7 and unremarkable on row 8 | measures 1–4 together | the matching rule row ([[sec:en-verdict]]) |
<!-- source: rows 1–4 facts/stats/claims.csv E9, E12 and facts/SYNTHESIS.md:30–37, facts/stats/data/endphase_pooled.csv; rows 5–9 the pre-registered analysis re-run by data/build_en.py. -->
<!-- facts: en.prior.group_corr_lo, en.prior.group_corr_hi, en.prior.lost_hits, en.prior.end_ratio_pooled, en.prior.end_ratio_lost_delivered, en.prior.alive_at_goal, en.det.pooled.le50, en.mask.listed, en.mask.cases, en.deliv.written, en.deliv.loss, en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p -->

## Pre-registration {#en-prereg}

<!-- finding: The measures and decision rules were written down, made numeric and hashed (sha256 d48431a1…) at 14:56:26 UTC, 2.2 minutes before the first of the four runs was created. -->

The owner approved the run plan on 2026-12-22 ("do 1 and 2") with a spend of $43–91 for three or four runs and a hard cap of $91 in the lab's accounting. The plan fixed four measures and five decision rules; a second file, written before any run was launched, turned them into exact definitions and numeric thresholds and says of itself: "nothing here may change after data arrive. Anything computed beyond this list is labelled 'exploratory' in the result."
<!-- facts: en.cost.approved_lo_usd, en.cost.cap_usd -->

### Measures as fixed {#en-measures}

The run plan's measures, verbatim:

> Per run, from the `stat` lines in `live/log.jsonl`. Every attempt counts, including those cut off at the goal or restarted, up to their last upload. Tries are measured, not estimated.
>
> 1. **Detection:** sum(owners) / (sum(tries) x 4,194,813-ish total keys of this seed / 2^56), per bin of open groups (>200, 51-200, 11-50, 3-10, 1-2), with an exact Poisson 95% CI. Expected: 1.
> 2. **Mask check:** the `solved_hits` whose group was still open in the referee's state more than 5 s before the stat line's `t`. Expected: 0.
> 3. **Delivery:** per attempt, `owners_open` (hit lines written) against hit messages delivered (`payloads` in call lines). Expected: equal, except lines after an attempt's last upload.
> 4. **Run level:** W/E[W] with measured tries, its model percentile, and the solution rate with <= 50 groups open relative to each run's bulk rate.

The operationalisation made them exact. Measure 1 uses each run's own K (the sum of its key seed's group sizes) and bins every stat line by the groups open at its span's midpoint, with a pooled ≤ 50 bin; the ratio's interval is the exact (Garwood) Poisson interval on the observed count. Measure 2 counts a case when a listed skipped match's group had no accepted solution at the stat line's time minus 5 s, and reports any entries beyond the 60-entry list cap. Measure 3 works per incarnation of an attempt (a restarted worker starts a new one) and compares the matches its stat lines say it wrote as hit lines with its delivered hit lines up to its last stat line. Measure 4 builds the fleet's tries curve from the stat lines, adds an estimated tail for an incarnation that stopped reporting before the end (reported as a share of W), takes W at the first hit on the last group, and computes the end-phase rate by the fact base's time-change method: the exposure between consecutive solutions, calibrated by a per-run factor c fitted on solutions 2–974, gives the rate of the last 50 relative to the run's own earlier pace, with a one-sided P from Gamma(50, 1). The tail estimate uses each incarnation's rate over its last 10 epochs of 30 s.
<!-- facts: en.param.N, en.def.* -->

### Decision rules {#en-rules}

<!-- table: EN-T4 | The decision rules, verbatim from the run plan, fixed before any data. -->
| Outcome | What it means |
|---|---|
| 1-3 clean, and the new runs' percentiles unremarkable | Chance plus selection: no defect. Plan D=64 at 1.0 x E[W] with the model's spread. |
| 1 shows a late-phase shortfall (CI below 1 with <= 50 groups open) | Card-side detection problem: investigate the kernel or lookup before D=64. |
| 2 shows cases | The worker's solved mask is wrong: fix it before D=64. |
| 3 shows losses | Delivery loss: fix the worker or outbox path before D=64. |
| 1-3 clean, but W/E[W] high again | The accounting or exposure definition is suspect: re-check the analysis and model. |
<!-- source: item2/run-plan.md, "Decision rules (fixed in advance)". -->

The numeric thresholds, verbatim from the operationalisation:

> - "Percentiles unremarkable" = Fisher's combined one-sided P over the new runs' upper-tail probabilities (1 - percentile) >= 0.05, and fewer than half the new runs above the 90th percentile.
> - "W/E[W] high again" = the negation of that.
> - Measures 1-3 "clean" = no late-phase shortfall, no mask case, no delivery loss.

and: "**Late-phase shortfall** = the pooled <=50 bin's CI upper bound < 1."

### How it was sealed {#en-seal}

The operationalisation's sha256, d48431a11787b908a2945c3d001f4749f943b8db5be363d5e1960cef194387ea, was written down at 14:56:26 UTC; the first run, E2, was created at 14:58:39 UTC (measured). The file kept in the handoff folder still has that hash. The analysis code was written afterwards against the sealed definitions, by a separate agent given a neutral description of the data and told not to interpret the results; it was finished at 15:08 UTC (file time), while E1 and E2 were running, and was exercised on their partial data. It has 18 tests, one of which pins the law's mean work for key_seed 1 to the fact base's value. Re-run on the raw run directories, it reproduces the recorded analysis output byte for byte (checked by this report's build script). What was sealed is the definitions and rules, not the code.
<!-- facts: en.prereg.sha256, en.prereg.sealed_utc, en.prereg.first_launch_utc, en.prereg.lead_min, en.prereg.analysis_code_utc, en.prereg.analysis_tests -->

## Runs E1–E4 {#en-runs}

<!-- finding: Four D=56 runs with fresh key seeds, three on D5's Salad setup and one on 48 Vast RTX 5080s, all reached the goal; together they rented 260 machines and wrote 24,007 stat lines. -->

E1 repeated D5's setup with a fresh key seed; E2 ran at the same time on another vendor as a control (48 Vast RTX 5080s, fixed fleet, interruptible bids and unverified hosts allowed), which also halved the wall time; E3 and E4 followed on Salad, whose replica quota would not hold two runs at once, E4 only if the spend so far plus $28 stayed within $91. Fresh key seeds give fresh keys and a fresh v sequence, so no run's solutions are valid in another. All four ran the same task definition: D = 56, N = 1,024 groups of 3,072–5,120 keys, 280 tasks of 2^40.0 tries each, a new v every 30 s, prime_seed 1, and one stat line per task per epoch. A fleet watcher covered the Salad runs.
<!-- facts: en.param.D, en.param.N, en.param.M_lo, en.param.M_hi, en.param.tasks, en.param.work_log2, en.param.rotate_s, en.param.prime_seed, en.param.stat_every, en.cost.cap_usd -->

The code was the hit-stats branch (PR #29) at commit 6cf3d44. It adds two things to the live channel. Every task writes one stat line per 30 s epoch with its exact tries in that epoch, the matches its kernel found, the matches it wrote as hit lines, the matches it skipped because its mask said the group was solved (up to 60 listed, the count exact) and the worker's time. The loop now logs each delivered message's payload, which is what lets the stat lines be read back. Verified tasks ran shoup multiplication with the pipe lookup schedule (pipe_csb_fence on the RTX 3090), the same kernels as D5.

<!-- table: EN-T5 | Parameters and fleets of E1–E4. Measured from each run's fleet_spec.json, fleet_state.json, manifest.json and live/state.json. Times UTC, manifest start to end (loop clock). -->
| | E1 | E2 | E3 | E4 |
|---|---:|---:|---:|---:|
| Run id | 20261222-145947-e21b88 | 20261222-145839-a37830 | 20261222-163515-8c744e | 20261222-175056-cbb33b |
| key_seed | 2 | 3 | 4 | 5 |
| K (keys) | 4,192,516 | 4,156,118 | 4,211,940 | 4,194,694 |
| Provider, fleet mode | Salad batch, optimise ≤ 48 | Vast, fixed 48 | Salad batch, optimise ≤ 48 | Salad batch, optimise ≤ 48 |
| Cards rented | RTX 3090 35, RTX 5090 20, RTX 5080 14, RTX 4090 1 | RTX 5080 65 | RTX 3090 27, RTX 5080 25, RTX 5090 10, RTX 4090 1 | RTX 3090 29, RTX 5080 21, RTX 5090 12 |
| Machines rented / ever ready / most at once | 70 / 68 / 48 | 65 / 55 / 48 | 63 / 61 / 48 | 62 / 59 / 48 |
| Budget ($) | 28 | 30 | 28 | 28 |
| Start–end (UTC) | 14:59–16:30 | 14:58–16:10 | 16:35–17:48 | 17:51–19:05 |
| Tasks verified (of 280) | 105 | 83 | 61 | 69 |
| Stat lines / hit lines delivered | 7,294 / 1,038 | 5,517 / 1,038 | 5,438 / 1,042 | 5,758 / 1,037 |
<!-- source: e-run/runs/<run id>/ via data/build_en.py; dataset en_runs. -->
<!-- facts: en.E*.run_id, en.E*.key_seed, en.E*.K, en.E*.cards.*, en.E*.rented, en.E*.ready, en.E*.peak, en.E*.budget_usd, en.E*.start_utc, en.E*.end_utc, en.E*.tasks_verified, en.E*.stat_lines, en.E*.hit_lines -->

All four runs reached the goal and tore down cleanly. E2 lost 10 rentals as dead launches and 7 to bid preemption, which the fleet replaced. No stat line had to cover more than one epoch, so the per-attempt line budget was never reached. The referee judged no claim invalid.
<!-- facts: en.E2.ends.dead, en.E2.ends.preempted, en.E*.stat_lines_multi_epoch, en.E*.invalid, en.E.machines_rented, en.E.stat_lines -->

## Measure 1: detection {#en-m1}

<!-- finding: Matches found per try matched the law in every bin; with ≤ 50 groups open the pooled ratio was 1.016 (1.000–1.032) over 15,327 matches, so the rule's late-phase shortfall did not occur. -->

Expected: matches found = tries × K / 2^56 in every bin, a ratio of 1. Observed, pooled over the four runs with every try of every attempt counted: 0.990 with more than 200 groups open, 0.992 at 51–200, 1.024 at 11–50, 1.021 at 3–10 and 0.996 at 1–2 ([[tab:EN-T6]], [[fig:EN-F2]]). The rule's test is the pooled ≤ 50 bin: 15,327 matches against 15,084.0 expected in 12,179 stat lines, ratio 1.016 (1.000–1.032). Its upper bound is above 1, so there is no late-phase shortfall; if anything the late bins found slightly more matches than the law, not fewer. Each run's own ≤ 50 interval contains 1 ([[tab:EN-T6]], last row). Of the 20 per-run bins (five per run, the pooled ≤ 50 bin aside), 2 have intervals that exclude 1, both above it (E2 with more than 200 open, E4 at 11–50); chance alone gives about one at the 95% level.
<!-- facts: en.det.pooled.*, en.det.late_shortfall, en.det.E*.le50, en.det.per_run_bins, en.det.per_run_bins_excluding_1 -->

<!-- table: EN-T6 | Measure 1: matches found / expected (tries × K / 2^56) by groups open at each stat line's span midpoint, with exact Poisson 95% intervals. Every stat line of every attempt counted. -->
| Groups open | E1 | E2 | E3 | E4 | E1–E4 pooled | Observed / expected, pooled |
|---|---:|---:|---:|---:|---:|---:|
| >200 | 0.955 (0.910–1.002) | 1.047 (1.000–1.096) | 0.975 (0.930–1.023) | 0.982 (0.936–1.029) | 0.990 (0.967–1.013) | 7,009 / 7,081.1 |
| 51–200 | 0.978 (0.930–1.027) | 0.995 (0.947–1.045) | 0.994 (0.944–1.047) | 1.002 (0.953–1.052) | 0.992 (0.968–1.017) | 6,253 / 6,302.0 |
| 11–50 | 1.004 (0.951–1.058) | 1.006 (0.958–1.055) | 1.003 (0.943–1.066) | 1.101 (1.038–1.168) | 1.024 (0.996–1.052) | 5,175 / 5,054.9 |
| 3–10 | 1.027 (0.990–1.065) | 1.029 (0.979–1.080) | 1.024 (0.972–1.077) | 0.975 (0.905–1.049) | 1.021 (0.996–1.045) | 6,686 / 6,550.3 |
| 1–2 | 1.010 (0.953–1.071) | 0.986 (0.864–1.122) | 1.001 (0.922–1.084) | 0.986 (0.936–1.037) | 0.996 (0.963–1.030) | 3,466 / 3,478.8 |
| ≤50 | 1.017 (0.990–1.045) | 1.015 (0.981–1.049) | 1.012 (0.977–1.048) | 1.019 (0.985–1.055) | 1.016 (1.000–1.032) | 15,327 / 15,084.0 |
<!-- source: item2/analysis/analyse_item2.py re-run on e-run/runs (dataset en_detection_all; identical to item2/analysis-summary.md section 1). Derived from measured tries and matches. -->
<!-- facts: en.det.* -->

<!-- figure: EN-F2 -->

The comparison in [[fig:EN-F2]] shows why the earlier logs could not answer this. The fact base could only count matches in verified tasks, because only they returned a complete record: 0.928 (0.802–1.068) with 3–50 groups open. The new stat lines count every attempt, including those cut off at the goal, and give 1.016 (1.000–1.032) with ≤ 50 open.
<!-- facts: en.prior.detection_3_50, en.det.pooled.le50 -->

## Measure 2: mask check {#en-m2}

<!-- finding: Workers skipped 24,442 matches as already solved; every one was on a group the referee had accepted more than 5 s earlier: 0 cases, the rule's expectation. -->

Expected: 0 skipped matches on a group still open 5 s before the stat line was written. Observed: the four runs' stat lines listed 24,442 skipped matches (7,632, 5,942, 5,256 and 5,612), every skipped match was listed (no line exceeded the 60-entry cap, so the count is complete, not a lower bound), and none was on a group without an accepted solution 5 s earlier: 0 cases. With no slack at all (the group accepted after the line's time) the count is also 0 (exploratory). The worker's solved mask never hid a match on an open group.
<!-- facts: en.mask.listed, en.mask.E*.listed, en.mask.unlisted, en.mask.cases, en.mask.after_t, en.mask.no_t -->

## Measure 3: delivery {#en-m3}

<!-- finding: The stat lines said 4,147 matches were written as hit lines and 4,147 were delivered: 0 lost, the rule's expectation. -->

Expected: every hit line a worker wrote up to its last upload is delivered. Observed, over 598 incarnations of attempts in the four runs: 4,147 hit lines written according to the stat lines, 4,147 delivered, 0 lost in every run. Another 8 hit lines arrived after their incarnation's last stat line and are outside the test by definition. An exploratory cross-check against the local outbox of every verified task (318 tasks, 3,582 distinct hits written) finds no hit written there and never delivered. The re-run lines that the old lost-hits bug used to drop were delivered: 249, 0, 484 and 836 re-run messages in E1–E4.
<!-- facts: en.deliv.incarnations, en.deliv.written, en.deliv.delivered, en.deliv.loss, en.deliv.E*.loss, en.deliv.after_last_upload, en.deliv.liveout_tasks, en.deliv.liveout_written_hits, en.deliv.liveout_written_not_delivered, en.E*.rerun_messages -->

## Measure 4: run level {#en-m4}

<!-- finding: With every try measured the four runs needed 0.77–1.06 × the law's mean work (6th–69th percentile); none was above the 90th and Fisher's combined P was 0.93, so the work was unremarkable. -->

Expected: work ÷ the law's mean work near 1, each run inside its law's central 95% range, and percentiles spread uniformly. Observed ([[tab:EN-T7]], [[fig:EN-F4]]): 1.055, 0.835, 0.771 and 0.807 × the law's mean work, at percentiles 68.6, 16.6, 5.8 and 11.1. Every run is inside its range, none is above the 90th percentile, and Fisher's combined one-sided P over the upper tails is 0.932 (χ² = 3.03 on 8 degrees of freedom), far above the 0.05 threshold. Three of the four needed less work than the mean, not more. The estimated tails of incarnations that stopped reporting before the end are 1.2–1.5% of W, against 4–26% of all tries in the earlier runs; at the referee's accept time instead of the first hit, W changes by at most 0.1%.
<!-- facts: en.E*.w_over_ew, en.E*.pct, en.verdict.above_p90, en.verdict.fisher_p, en.verdict.fisher_chi2, en.E*.tail_share_w, en.prior.*.est_share, en.E*.w_accept_over_ew -->

<!-- table: EN-T7 | Measure 4, run level: the law's mean for each run's own group sizes, the measured work W at the first hit on the last group, and its percentile under the law. -->
| Run | The law's mean work (tries) | Work W (tries) | Work ÷ the law's mean work | Law's 95% range | Percentile | Upper-tail P | Estimated tail share of W (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| E1 | 2^47.03 | 2^47.11 | 1.055 | 0.734–1.448 | 68.6 | 0.314 | 1.3 |
| E2 | 2^47.03 | 2^46.77 | 0.835 | 0.735–1.446 | 16.6 | 0.834 | 1.2 |
| E3 | 2^47.01 | 2^46.64 | 0.771 | 0.735–1.447 | 5.8 | 0.942 | 1.4 |
| E4 | 2^47.02 | 2^46.71 | 0.807 | 0.735–1.447 | 11.1 | 0.889 | 1.5 |
<!-- source: item2/analysis/analyse_item2.py re-run (run_level). E[W] and percentiles derived; W from measured stat-line tries plus the estimated tails in the last column. -->
<!-- facts: en.E*.ew_log2, en.E*.w_log2, en.E*.w_over_ew, en.E*.pct, en.E*.upper_tail_p, en.E*.tail_share_w -->

<!-- figure: EN-F4 -->

The end-phase rate, the measure's second part, was reported as pre-registered but no decision rule uses it. With ≤ 50 groups open the four runs solved groups at 1.106, 1.070, 1.300 and 1.787 × their own earlier pace, 1.263 (1.094–1.451) pooled over 200 solutions ([[tab:EN-T8]]). The earlier runs' 0.85 did not recur; the new endings were faster than the runs' earlier pace, and [[sec:en-exploratory]] takes this further.
<!-- facts: en.E*.end_ratio, en.end.pooled, en.prior.end_ratio_pooled -->

<!-- table: EN-T8 | End-phase rate: solutions with ≤ 50 groups open relative to each run's own earlier pace, its bulk rate on solutions 2–974 (50 solutions per run), with that calibration c and the one-sided probability of an ending at least this slow. Earlier runs from the fact base (tries partly estimated, Gamma interval); E1–E4 as pre-registered (measured tries, Garwood interval). -->
| Run | c | Rate ÷ own earlier pace | 95% interval | P(this slow or slower) |
|---|---:|---:|---:|---:|
| P1-D56 | 0.965 | 0.787 | 0.584–1.020 | 0.035 |
| D2 | 1.023 | 0.920 | 0.683–1.192 | 0.259 |
| D4 | 0.965 | 0.790 | 0.587–1.024 | 0.038 |
| D5 | 0.907 | 0.944 | 0.701–1.223 | 0.324 |
| P1-D56, D2, D4, D5 pooled | | 0.854 | 0.740–0.977 | 0.0105 |
| E1 | 0.934 | 1.106 | 0.821–1.458 | 0.743 |
| E2 | 0.979 | 1.070 | 0.794–1.411 | 0.666 |
| E3 | 0.993 | 1.300 | 0.965–1.714 | 0.958 |
| E4 | 0.949 | 1.787 | 1.327–2.357 | 0.9999 |
| E1–E4 pooled | | 1.263 | 1.094–1.451 | 0.9992 |
<!-- source: facts/stats/data/endphase_bins.csv (summed per run by data/build_en.py), facts/stats/claims.csv E1-D56_all; item2/analysis/analyse_item2.py re-run (run_level). Dataset en_endphase. -->
<!-- facts: en.prior.*.c, en.prior.*.end_ratio, en.prior.*.end_p_slow, en.prior.end_ratio_pooled, en.prior.end_p_pooled, en.E*.c, en.E*.end_ratio, en.E*.end_p_slow, en.end.pooled, en.end.pooled_p_slow -->

## Verdict {#en-verdict}

<!-- finding: The rule row "1-3 clean, and the new runs' percentiles unremarkable" matched, the row named "chance plus selection": the current code has no defect and needed no change before D=64; the earlier runs' slowness is not explained by it. -->

[[tab:EN-T9]] applies each fixed rule to its measure. Measures 1–3 are clean and the percentiles unremarkable, so exactly one row of [[tab:EN-T4]] fires: "Chance plus selection: no defect. Plan D=64 at 1.0 x E[W] with the model's spread." The analysis script applies the rules literally and returns that row and no other. The verdict was written on 2026-12-22, the day the runs were made; in its words, "Changes required to the worker or loop before D=64: none." The branch adds only the reporting used here.
<!-- facts: en.verdict.text -->

<!-- table: EN-T9 | Each pre-registered rule against its measure on E1–E4: expected, observed, and whether the rule fires. -->
| Measure | Rule fires if | Expected | Observed | Fires |
|---|---|---|---|---|
| 1. Detection | pooled ≤ 50 interval below 1 | 1 | 1.016 (1.000–1.032), n = 15,327 | no |
| 2. Mask check | any case | 0 | 0 of 24,442 | no |
| 3. Delivery | any loss | 0 | 0 of 4,147 | no |
| 4. Run level | Fisher P < 0.05, or half or more of the runs above the 90th percentile | uniform percentiles | P = 0.932; 0 of 4 above the 90th | no |
| Verdict | 1–3 clean and 4 unremarkable | | all four hold | chance plus selection: no defect |
<!-- source: item2/run-plan.md and item2/analysis-operationalised.md (rules); data/build_en.py re-run of the analysis (observed). -->
<!-- facts: en.det.pooled.le50, en.mask.cases, en.mask.listed, en.deliv.loss, en.deliv.written, en.verdict.fisher_p, en.verdict.above_p90 -->

What the verdict establishes is narrower than its label. It shows that the current worker, kernels and delivery path detect, keep and deliver matches as the law requires, and that four unselected runs needed ordinary amounts of work. It does not show why the earlier runs were slow. The verdict note explains the earlier 1.44–1.56 × as coming from runs whose late tries were partly estimated; the fact base does not support that for P1-D56, whose verified tries alone already reach 1.429 × the law's mean work with only 4% of its tries estimated ([[sec:en-unusual]]). The rule-based decision does not depend on that sentence. Nor does the verdict show that runs spread as narrowly as the law says: four runs cannot test a 95th percentile, 3 of the campaign's 8 D=56 runs ended above it, and the new runs' endings were faster than the law ([[sec:en-exploratory]]). The rule's "with the model's spread" is therefore not carried forward: plans use the law's mean work with a hard budget stop, not its upper percentiles as a ceiling.
<!-- facts: en.prior.P1.verified_w_over_ew, en.prior.P1.est_share, en.d56.above_p95, en.d56.runs -->

## Exploratory findings {#en-exploratory}

<!-- finding: Not pre-registered: E1–E4 ended faster than their own earlier pace (1.26 ×), the opposite of the earlier 0.85, and that earlier pace ran at 0.96 of the law; neither was examined further, and both leave the law's spread unconfirmed. -->

Everything in this section was computed after the data, outside the sealed list, and carries no decision.

*Fast endings.* Pooled, the last 50 solutions of each run came at 1.263 × the run's own earlier pace (1.094–1.451); an ending at least this fast has probability 8.1 × 10^−4 under the law (one-sided, derived, not corrected for having been noticed after the fact). E4 alone was 1.787 (1.327–2.357). By groups open ([[tab:EN-T11]]), E1–E4 ran at 1.295 × their earlier pace at 11–50 open (1.102–1.504), 1.068 at 3–10 and 1.641 for the last two (8 solutions), where the earlier runs ran at 0.886, 0.925 and 0.424. Lost work can only slow an ending, so this cannot come from undelivered hits. E4 also has the largest per-run detection excess, 102.3 more matches than the 1,007.7 expected at 11–50 open (3.22 Poisson sd); a 10% excess in one part of the ending can explain only a small part of a 1.787 × ending. The cause was not examined.
<!-- facts: en.end.pooled, en.end.pooled_p_fast, en.E4.end_ratio, en.expl.rate_bin.11-50, en.expl.rate_bin.3-10, en.expl.rate_bin.1-2, en.prior.rate_bin.11-50, en.prior.rate_bin.3-10, en.prior.rate_bin.1-2, en.expl.E4_11_50_excess, en.expl.E4_11_50_z -->

<!-- table: EN-T11 | End-phase rate by groups open before each solution: solutions ÷ the solutions the law expects from the tries, each run calibrated to its own earlier pace (its bulk rate, fitted on solutions 2–974), pooled over four runs per set, with Gamma 95% intervals. Earlier runs: the fact base, tries partly estimated. E1–E4: exploratory, not pre-registered, computed with the pre-registered definitions (pooled over 50 or fewer groups open it gives the pre-registered 1.263 of [[tab:EN-T8]]). The more-than-200 bin is near 1 by construction, since it holds most of the calibration span. -->
| Groups open | Earlier four runs: rate ÷ own earlier pace | 95% interval | Solutions | E1–E4: rate ÷ own earlier pace | 95% interval | Solutions |
|---|---:|---:|---:|---:|---:|---:|
| more than 200 | 1.006 | 0.971–1.040 | 3,296 | 1.003 | 0.969–1.038 | 3,296 |
| 51–200 | 0.970 | 0.893–1.049 | 600 | 0.975 | 0.899–1.055 | 600 |
| 11–50 | 0.886 | 0.754–1.028 | 160 | 1.295 | 1.102–1.504 | 160 |
| 3–10 | 0.925 | 0.633–1.272 | 32 | 1.068 | 0.730–1.468 | 32 |
| 1–2 | 0.424 | 0.183–0.764 | 8 | 1.641 | 0.709–2.959 | 8 |
<!-- source: facts/stats/data/endphase_bins.csv summed over P1-D56, D2, D4, D5; data/build_en.py on e-run/runs (dataset en_rate_bins). -->
<!-- facts: en.prior.rate_bin.gt200, en.prior.rate_bin.51-200, en.prior.rate_bin.11-50, en.prior.rate_bin.3-10, en.prior.rate_bin.1-2, en.expl.rate_bin.gt200, en.expl.rate_bin.51-200, en.expl.rate_bin.11-50, en.expl.rate_bin.3-10, en.expl.rate_bin.1-2, en.end.pooled, en.def.calib_first, en.def.calib_last -->

*A slightly slow earlier pace.* The end-phase ratio is relative to each run's calibrated earlier pace, and the calibration factors c were all below 1 (0.934–0.993). Pooled, solutions 2–974 came at 0.963 (0.933–0.994) of the rate the law predicts from the measured tries, while matches per try in the same phases were 0.990 and 0.992. Against the law itself, without calibration, the endings ran at 1.217 (1.054–1.392). The gap between the earlier solution rate and the match rate was not examined.
<!-- facts: en.E*.c, en.expl.bulk_rate_vs_law, en.det.pooled.gt200, en.det.pooled.51-200, en.expl.end_rate_vs_law, cmp.src.en.expl.bulk_rate_vs_law, cmp.src.en.expl.end_rate_vs_law -->

*Solved groups through time.* Applying the law to each run's measured tries curve and comparing the groups solved minute by minute (dataset `en_solved_t`), 90.7% of the 1,600 points lie inside the pointwise 95% band; the largest excursions after the first 100 expected solutions are −3.25 sd (E1, early in the run), −2.95 sd (E4), −2.57 sd (E2) and +2.13 sd (E3). Points on one trajectory are serially correlated, so this describes the runs and is not a test. The referee accepted a group a median 3.8–4.8 s after the worker found its first hit.
<!-- facts: en.solved_t.frac_in_band, en.E*.solved_t.max_z, en.E*.accept_lag_median_s -->

## Costs {#en-costs}

<!-- finding: The investigation cost $64.07 in the lab's accounting, 70% of its $91 cap, of which $14.47 is assumed Salad billing tails. -->

The cap was $91 in the lab's accounting, its own fleet spend: machine time + one assumed billing tail per machine. The four runs cost $64.07 ([[tab:EN-T10]]). On Salad the tails are assumed at 1,860 s per machine, unmeasured because Salad has no spend API; they are 38% of the three Salad runs' $37.91. Per try, the Vast control E2 cost 2.0–2.3 × the Salad runs (machine time + one assumed tail, derived). E2 ran only RTX 5080s and the Salad runs mixed cards, so this is not a same-card comparison.
<!-- facts: en.cost.cap_usd, en.cost.total_usd, en.cost.share_of_cap, en.cost.salad_tail_usd, en.cost.salad_runs_usd, en.cost.salad_tail_share, en.cost.vast_over_salad_lo, en.cost.vast_over_salad_hi -->

<!-- table: EN-T10 | Spend and time of E1–E4. The lab's accounting = its fleet spent_usd (machine time at the billed rate plus one assumed billing tail per machine). Loop clock = manifest start to end; goal clock = version-0 publish to the last accepted solution (the clock of [[tab:EN-T1]]). -->
| Run | Budget ($) | The lab's accounting ($) | Assumed Salad tails ($) | Loop clock (min) | Goal clock (min) | Tries searched | $ per 2^40 tries, machine time + one assumed tail |
|---|---:|---:|---:|---:|---:|---:|---:|
| E1 | 28 | 14.50 | 5.38 | 90.5 | 87.2 | 2^47.09 | 0.107 |
| E2 | 30 | 26.16 | 0 | 72.0 | 68.9 | 2^46.76 | 0.242 |
| E3 | 28 | 11.76 | 4.57 | 72.7 | 69.7 | 2^46.62 | 0.120 |
| E4 | 28 | 11.65 | 4.53 | 74.0 | 71.1 | 2^46.69 | 0.113 |
| Total | 114 | 64.07 | 14.47 | | | | |
<!-- source: e-run/runs/<run id>/manifest.json (fleet.spent_usd, times), fleet_state.json (billed rates, tails), live/state.json; item2/ledger.md. Tries searched = measured stat-line tries, without the estimated tails. E2 rented only Vast machines: its assumed tails are Vast's 600 s per machine, $5.25, and its machine time $20.91, derived from fleet_state.json in [[sec:cmp-cost]]. -->
<!-- facts: en.E*.budget_usd, en.E*.spent_usd, en.E*.tail_usd, en.E*.loop_min, en.E*.goal_min, en.E*.tries_log2, en.E*.usd_per_2p40, en.cost.total_usd, en.cost.salad_tail_usd, en.cost.budget_total, cmp.en.E2.machine, cmp.en.E2.tail -->

The fleet watcher's droplet, deployed for the Salad runs and then handed on to the D=64 session, is not in the lab's accounting; its cost for phases 3 and 4 together, about $0.09 at the listed price, is estimated in [[sec:cmp-cost]]. <!-- facts: cmp.cost.droplet2 -->

## What it means for D=64 {#en-d64}

<!-- finding: D=64 could be planned at the law's mean work with a hard budget stop; phase 2's 1.44 × hedge, set on the earlier runs' tries searched and worth about $867 on its 48-card RTX 3090 projection, was dropped, while the law's spread stayed unconfirmed. -->

The gate passed. With no defect found, D=64 is planned at the law's mean work: for the D=56 runs' table of 1,024 groups of 3,072–5,120 keys, that is 2^55.02 tries at D=64; other choices of N and M follow the same law [[eq:bm-ew]]. The law's upper percentiles (1.344 × the mean at the 95th, 1.585 × at the 99th) are not used as a ceiling, because its spread is not shown: 3 of the campaign's 8 D=56 runs ended above its 95th percentile, and the new runs ended faster than it. A run gets a hard budget stop instead. Phase 2's 1.441 × hedge, the earlier runs' mean tries searched ÷ the law's mean work, is dropped, which on phase 2's 48-card Salad RTX 3090 projection, for groups of about 2^12 keys, is the difference between $1,965 and about $2,832 (projected); phase 4 then priced groups of 2^16 keys on RTX 5080s instead ([[sec:d64-projection]]). No change to the worker, the kernels or the loop was needed. The per-epoch stat lines built for this investigation stay: they count every try and every match of every machine each 30 s, including matches on solved groups, which is the measurement the D=64 programme rests on.
<!-- facts: en.d64.ew_log2, en.law.cv, en.law.q95, en.law.q99, en.d56.above_p95, en.d56.runs, en.d64.excess, en.d64.salad3090_usd, en.d64.salad3090_usd_x_excess -->

## Limits of the conclusion {#en-limits}

<!-- finding: The verdict rests on four unselected runs on the current code; it leaves the earlier runs' slowness unexplained and cannot separate chance from a cause fixed after D5. -->

- *Small n and selection.* Four new runs test whether the excess recurs; they cannot say why the earlier runs were slow. For those, "chance" means accepting a combined P between 8.6 × 10^−4 (effective tries) and 0.016 (verified tries only), weakened by a selection whose size nobody can compute.
- *Uncontrolled differences.* The E runs differ from the earlier ones in more than measurement: fresh key seeds, the stat-line build, and the fix that delivers re-run lines, merged at 04:56 UTC on 2026-12-22, after D5 had ended. Before that fix, losses in attempts that never returned a result were invisible, and the fact base could not count them. Kernels are not among the differences between D5 and E1, E3 and E4, which used the same setup.
- *What was sealed.* The definitions and rules were hashed before launch; the analysis code was written after launch and tested on E1 and E2's partial data. Its output follows the sealed definitions and reproduces exactly from the raw logs.
- *Clocks.* Worker times (stat lines, first hits) and referee times (accepts) are used as recorded, without skew correction; some workers' clocks ran up to 23.2 s ahead in E1 and 16.55 s in E4 (from the analysis output's data notes).
- *Not recorded.* Salad's real billing tails (assumed 1,860 s per machine); and the expected run time of E1–E4's own fleets, which was never simulated, so their goal-clock times have no expectation to compare with.
<!-- facts: en.prior.fisher_p, en.prior.verified_fisher_p, en.prior.fixed_lost_hits_after_D5_utc, en.E1.clock_ahead_max_s, en.E4.clock_ahead_max_s -->

## Conclusion {#en-conclusion}

Under rules sealed before the first run, the current worker, kernels and delivery path lose no matches: detection with 50 or fewer groups open was 1.016 (1.000–1.032), the solved mask hid 0 of 24,442 matches, and delivery lost 0 of 4,147 hit lines. Four unselected runs needed 0.77 to 1.06 × the law's mean work (Fisher P = 0.93), so the law's mean plans a run, and phase 2's 1.44 × hedge, set on the earlier runs' tries searched, is dropped. The law's spread is not shown: 3 of the campaign's 8 D=56 runs ended above its 95th percentile, and the new runs' endings came at 1.26 × their own earlier pace (probability 8.1 × 10^−4 under the law, found after the fact and not examined). So plans use the law's mean with a hard budget stop, not its upper percentiles as a ceiling. Why the three earlier runs were slow is not explained either, since P1-D56 already needed 1.43 × on verified tries alone, and no planned run can separate chance under selection from a cause removed after D5. Phase 3 cost $64.07 of its $91 cap and left phase 4 the per-epoch counts of tries and matches on which the D=64 measurement rests. <!-- facts: en.det.pooled.le50, en.mask.cases, en.mask.listed, en.deliv.loss, en.deliv.written, en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p, en.d64.excess, en.d56.above_p95, en.d56.runs, en.end.pooled, en.end.pooled_p_fast, en.prior.P1.verified_w_over_ew, en.cost.total_usd, en.cost.cap_usd -->
