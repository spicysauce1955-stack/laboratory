<!-- Draft for review. Four parts: (1) the opening Conclusions section, (2) the owner's open decisions, (3) one Conclusion paragraph per part, ready to paste, (4) sharper replacements for hedged or buried statements. Parts 1 and 2 go into content/00-front.md directly after the front matter, before "# Summary". Every number is from data/*-facts.json or a table of the report; nothing here is new. -->

# Conclusions and recommendations {#conclusions .unnumbered}

Ten statements, most consequential first. Each gives the verdict, the number that decides it, what to do about it, and how firm it is: **Established** (measured with a tight interval or on several runs), **Likely** (one run or an unmeasured assumption carries it) or **Open** (not settled).

1. **A D=64 run that solves every group is affordable at M = 2^16 keys per group and at no smaller M.**
   *Deciding number:* with N = 2^10 groups, M = 2^16 costs $192 in-task to $295 on all rented time with one billing tail, and $417 at the unlucky 97.5% end of the law's spread; M = 2^12 costs exactly 16 times as much, $3,069 to $4,718 (projected at the D=64 main run's measured rate and prices; Salad's price and every tail assumed).
   *Do:* if the solve is wanted, approve N = 2^10, M = 2^16 under a $500 cap and plan on more than the 6.3 hours projected for 135 cards, because the main run held about 115 alive. Do not run M = 2^12: it takes 4.2 days and no assumption brings it under $500.
   *Likely* for the dollar figure (one run's rate and prices); the factor of 16 between the two is arithmetic. [[sec:d64-projection]]
   <!-- facts: d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p16.*, d64.proj.ratio_M16_over_M12_cost, d64.proj.M2p12.usd_in_task, d64.proj.M2p12.usd_rented_tail, d64.proj.M2p12.wall_days_135, d64.proj.M2p16.wall_hours_135, d64.scale.n115.machines_alive, d64.cost.cap -->

2. **The match law holds at D=64, so a run is sized by arithmetic and not by a trial run.**
   *Deciding number:* observed over expected matches was 1.021 (0.971–1.073; exact Poisson 95%; 1,537 matches, one run) at D=64 and 1.002 (0.998–1.006; 260,761 matches, 26 runs) at D=52; the D=64 count stayed inside its 95% band at all 104 minute marks.
   *Do:* compute tries, time and cost of any future run from tries × K / 2^D. Do not buy another measurement run to re-test the law; ±5% at D=64 is the precision that was paid for, and tightening it changes no decision above.
   *Established.* [[sec:d64-ratio]], [[sec:d64-time]]
   <!-- facts: d64.b5.match_ratio, d64.b5.matches_observed, d64.all.D52.match_ratio, d64.all.D52.matches_observed, d64.all.D52.runs, d64.b5.matches_t.frac_in_band, d64.b5.matches_t.minutes, d64.b5.match_ratio_half_width -->

3. **The current code has no defect that slows a run's ending, so the 1.44 × hedge is dropped.**
   *Deciding number:* four pre-registered D=56 runs on fresh key seeds needed 0.77 to 1.06 × the law's mean work E[W] (Fisher P = 0.93), with 0 of 24,442 skipped matches hidden by the solved mask and 0 of 4,147 hit lines lost in delivery.
   *Do:* plan at 1.0 × E[W] and budget for the law's own spread, 1.34 × at the 95th percentile and 1.59 × at the 99th. Do not add the 1.44 × factor on top. Do not spend on explaining the three earlier slow runs: no planned run can separate chance from a cause removed after D5.
   *Established* for the current code; the cause of the earlier runs stays *Open* and no decision depends on it. [[sec:en-verdict]], [[sec:en-limits]]
   <!-- facts: en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p, en.mask.cases, en.mask.listed, en.deliv.loss, en.deliv.written, en.law.q95, en.law.q99, en.d64.excess -->

4. **The cheapest try is on Salad, and the D=64 main run paid nearly twice that because it bought speed on Vast.**
   *Deciding number:* on the same card in the same hours Vast cost 1.89 times Salad per 2^40 tries in-task (1.76–2.02; bootstrap over machines) and 1.30 times once dead launches and one tail per machine are paid (1.13–1.49). Machine dollars per 2^40 tries were $0.066 in the all-Salad run D5 and $0.125 in the D=64 main run, where $34.59 of $57.73 went to Vast. Kernel and law were the same in both.
   *Do:* fill the Salad quota first and rent Vast only for wall-clock time. A Salad-only solve at M = 2^16 is projected at $121 in-task and $254 with tails, against $192 and $295 for the main run's mix.
   *Likely:* the ratio is measured against Salad's list price and an assumed tail, neither read from a bill (statement 5). [[sec:d64-hardware]], [[sec:cmp-cost]]
   <!-- facts: d64.b5.vast_over_salad.intask, d64.b5.vast_over_salad.tail, cmp.cpt.d5.machine, cmp.cpt.block5.machine, d64.cost.block5.vast, d64.cost.block5.ledger_delta, d64.proj.M2p16.usd_in_task_salad, d64.proj.M2p16.usd_rented_tail_salad, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail -->

5. **What Salad actually bills has never been read, and a fifth of the campaign's cost rests on it.**
   *Deciding number:* $57.03 of the $274.44 the runs cost (21%) is an assumed Salad tail of 1,860 s per machine. With no tail the campaign cost $217.53; with twice the tail, $331.59. No provider invoice was read in any phase.
   *Do:* read Salad's Billing & Usage page for the two runs named in [[sec:cmp-open]] before any further Salad spend. It costs nothing and fixes the Salad advantage of statement 4, the card choice of statement 9 and the upper figure of statement 1.
   *Open.* [[sec:cmp-cost]]
   <!-- facts: cmp.cost.salad_tail, cmp.cost.runs, cmp.cost.salad_tail_share, p2.salad_tail_s, cmp.cost.salad_tail_x0, cmp.cost.salad_tail_x2 -->

6. **A fleet of up to 115 machines scales linearly; the laptop loop is what limits a larger one.**
   *Deciding number:* aggregate rate against machines has log-log slope 0.979 (0.948–1.010; 6 fleets, 1 to 115 machines; 1 = linear), while the loop's median scheduled tick grows 0.57 s per machine (0.52–0.61) to 73 s at 115.
   *Do:* run the 135-card solve on the loop as it is; the tick is projected at 84 s there and limited no run. Before any fleet past about 150 machines, make the tick cheaper or shard the loop; at 300 machines the straight line gives 177 s, and nothing above 115 was measured.
   *Established* to 115 machines; *Open* beyond. [[sec:d64-scaling]], [[sec:d64-tick]]
   <!-- facts: d64.scale.loglog_slope, d64.scale.tick_p50_slope, d64.scale.n115.tick_s_p50_scheduled, d64.scale.n115.machines_alive, d64.scale.tick_p50_at135, d64.scale.tick_p50_at300 -->

7. **Chain mode measures the live channel, not the fleet, and is not to be used for throughput.**
   *Deciding number:* every accepted solution paid a round trip of 5.07 s (standard error 0.045 s; fitted on 774 swaps), 62% of the run's 139.7 minutes, and the run searched 3.15 × E[W]. Rotate mode finished the same D=52 problem 5.3 to 8.8 times sooner at 1.02 to 1.03 messages per solution.
   *Do:* use rotate mode for every run. More generally, do not design a live task in which each result invalidates work in flight unless results arrive much less often than once per 5 s round trip: such a run is timed by the channel however many machines it rents.
   *Established* (the round trip is fitted within one run and the chain model predicts that run's time to 5.6%); the 5.3 to 8.8 ratio is one run each and also carries fleet and luck. [[sec:p1-run1]], [[sec:p1-chain-vs-rotate]]
   <!-- facts: p1.run1.R_fit, p1.run1.R_fit_se, p1.run1.R_fit_n, p1.run1.rt_share, p1.run1.goal_min, p1.run1.searched_over_ew, p1.speedup.run1_r1, p1.speedup.run1_scale, p1.scale.msgs_per_solution, p1.r1.msgs_per_solution -->

8. **Live tasks are correct and ready for other experiments at up to 115 machines.**
   *Deciding number:* 0 messages judged invalid in any phase; `check_chain` re-derived every accepted solution of the 28 live runs of phases 1 and 2; the one channel defect (a restarted worker reusing message numbers) lost 58 visible hits and 0 s of run time and was fixed on 22 December.
   *Do:* build the next experiment on the channel as merged. Plan on about 2 s each way up to 32 machines and on a 5.0 s median up path at 115. Two gaps remain and neither blocks a run: the GPU lookup was compared with the CPU only on a 128-key table at D=16 (309 comparisons), and lines written after the loop's last read are lost when a re-run overwrites the outbox.
   *Established.* [[sec:p1-checks]], [[sec:p2-rerun]], [[sec:en-m3]], [[sec:d64-checks]]
   <!-- facts: p1.check.check_chain_runs, p2.lost.total, p2.lost.realised_s, p2.t.fix_merge, d64.scale.up_s_p50.max, d64.b5.invalid_stat_lines, p2.kg.gpu_cpu_comparisons, p2.kg.check1_keys, p2.kg.check1_D -->

9. **For the D=64 solve the card is the RTX 5080; the RTX 3090's price lead is too small and too fragile to plan on.**
   *Deciding number:* at K = 2^26, the table the solve needs, the RTX 5080 runs at 0.98 × its K = 2^22 rate and the RTX 3090 at 0.81 × (0.75–1.07; one run of three machines each; 0.89 against 24 earlier machines, 0.82–0.98). In-task, Salad's 3090, 5090 and 5080 sit at $0.053, $0.057 and $0.062 per 2^40 tries, inside the 1.13 × noise between two single runs, and a Salad 3090 ends on its own about five times as often (0.28 against 0.06 per machine-hour).
   *Do:* plan the solve on RTX 5080s, the card the projection was measured on. Take 3090s as extra Salad supply, not as a saving. Do not spend on finding the cause of the 3090's drop unless a 3090-only fleet is planned.
   *Likely.* [[sec:d64-nm]], [[sec:d64-hardware]], [[sec:p2-price]]
   <!-- facts: d64.k.5080.ratio_2p26_over_2p22.block3, d64.k.3090.ratio_2p26_over_2p22, d64.k.3090.machines.ratio_2p26_over_le2p24, d64.hw.3090.salad.mean.usd_per_2p40_in_task, d64.hw.5090.salad.mean.usd_per_2p40_in_task, d64.hw.5080.salad.mean.usd_per_2p40_in_task, d64.noise.cost_two_run_95pct_factor, p2.churn.3090_rate, p2.churn.5080_rate, p2.churn.ratio -->

10. **Whether solved groups at D=64 run ahead of the law is not settled; the lean is in the buyer's favour.**
    *Deciding number:* the main run ended at 809 of 1,024 groups solved against 788.6 expected, +1.5 sd (ratio 1.026, 0.993–1.061; one run), while its match count was +0.8 sd.
    *Do:* nothing separate. Plan on the law; the excess is toward more groups solved, not fewer, so it does not raise the cost of statement 1. The solve itself is the second long D=64 run that settles it.
    *Open.* [[sec:d64-time]]
    <!-- facts: d64.b5.solved_observed, d64.b5.solved_expected, d64.b5.solved_z, d64.b5.solved_ratio, d64.b5.matches_z -->

## Decisions open for the owner {#conclusions-open}

<!-- table: CON-T1 | Decisions that wait on the owner, in the order they should be taken, with what each costs and what it settles. -->
| Decision | Recommendation | What it costs | What it settles |
|---|---|---|---|
| Read Salad's Billing & Usage for runs `20261221-195857-f9f1d7` and `20261221-180908-dacfb4` | do it first | nothing but the owner's time | $57.03 of the campaign's accounted cost; whether Vast is 1.30 or 1.89 times Salad once tails are paid; every Salad figure in the D=64 projection |
| Go-ahead for a D=64 run that solves every group | N = 2^10, M = 2^16, RTX 5080, $500 cap | $192 to $295 at the law's mean, $417 at the 97.5% end of its spread; 6.3 h or more on 135 cards | a complete D=64 solve; whether the solved-group excess (+1.5 sd) recurs; the loop and the channel over a run of hours at 135 machines |
| Every group, or 99% of them | owner's call | 99% of the groups cost 61% of the all-groups work, 90% cost 31% | how much of the run is spent on the last few groups |
| Salad only, or Salad with Vast | Salad first, Vast for speed | Salad only: $121 in-task, $254 with tails, on a quota of 45 to 50 replicas; the mix: $192 and $295 | money against wall-clock time |
| Ask Salad for a larger replica quota | ask now; it is free | nothing | whether the cheaper Salad-only fleet can pass about 50 machines |
| Review and merge PR #29 and PR #30 | merge | review time | the hit statistics and the D=64 measurement code reach main; PR #30 is stacked on #29 |
| RunPod paid tier | do not buy | $250 a month for 16 GPUs, $750 for 48 | nothing this campaign needs: RunPod was left out of phase 4 |
| A neutral name for the benchmark | before anything is published | nothing | the name under which results are shared |
<!-- facts: cmp.cost.salad_tail, d64.b5.vast_over_salad.tail, d64.b5.vast_over_salad.intask, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p16.*, d64.proj.M2p16.wall_hours_135, d64.b5.solved_z, d64.proj.M2p16.cost_frac_99pct_vs_all, d64.proj.M2p16.cost_frac_90pct_vs_all, d64.proj.M2p16.usd_in_task_salad, d64.proj.M2p16.usd_rented_tail_salad, p2.d64.quota_left_lo, p2.d64.quota_left_hi, p2.runpod.tier1_usd, p2.runpod.tier1_gpus, p2.runpod.tier2_usd, p2.runpod.tier2_gpus, d64.cost.cap -->

Not a decision for the owner, and not recommended: further work on why three earlier D=56 runs ended slowly, why E1–E4 ended fast, or why the RTX 3090 slows at K = 2^26. No planned run settles the first, and no decision above depends on any of them ([[sec:cmp-open]]). Engineering owes two items regardless of the go-ahead: a cheaper or sharded loop before any fleet past about 150 machines ([[sec:d64-tick]]) and the worker change that keeps outbox lines across a re-run ([[sec:p2-rerun]]).

# Conclusion paragraphs for each part {#conclusions-parts .unnumbered}

Each block below is ready to paste as the last section of its part. The file and the place are named above each block.

**The benchmark.** Paste at the end of `content/10-benchmark.md`, after `## Statistics used {#bm-stats}`.

## Conclusion {#bm-conclusion}

The benchmark reduces every run to one number, the per-try match probability K / 2^D, and the law derived from it gives the matches after any number of tries, the groups solved, and the tries to solve a fraction or all of them. Two consequences carry the planning. The work to solve every group varies from run to run with a standard deviation of 17.1% of its mean at N = 1,024 equal groups, so one run can honestly need 1.34 times the mean at the 95th percentile and 1.59 times at the 99th. And the last groups are the expensive ones: 90% of the groups cost 31% of the all-groups work and 99% cost 61%. Every later part reads its runs against these statements.
<!-- facts: d64.proj.sd_over_mean, en.law.q95, en.law.q99, d64.proj.M2p16.cost_frac_90pct_vs_all, d64.proj.M2p16.cost_frac_99pct_vs_all -->

**Live tasks.** Paste at the end of `content/12-live.md`, after `## Rotate mode: time, work and messages {#live-rotate-model}`.

## Conclusion {#live-conclusion}

The two modes are separated by one inequality. A chain-mode run takes about N round trips plus the search time, so it is timed by the channel whenever the expected search between solutions is shorter than the round trip, and the fleet's tries during each round trip are wasted. A rotate-mode run takes the ramp plus the search time, wastes no try and sends about one message per group. The models hand phase 1 three things to measure: the round trip R, the tries a chain run consumes against E[W], and the messages per solution in each mode.

**Phase 1.** Paste at the end of `content/20-phase1.md`, after `## What changed going into phase 2 {#p1-next}`.

## Conclusion {#p1-conclusion}

Phase 1 settled two things. Live tasks work on rented machines: every run allowed to finish reached its goal, every accepted solution was re-derived, and no message was judged invalid. Chain mode is the wrong benchmark for a fleet: each solution paid a 5.07 s round trip, 62% of run 1's time, and the run searched 3.15 × E[W], where rotate mode finished the same problem 5.3 to 8.8 times sooner. It left one thing unsettled, the D=56 run that ended at the 97th percentile of the law after 128.9 minutes on its last three groups, and it missed that run's projected time by a factor of 1.8 because the projection assumed more machines than the cap allowed and the law's mean instead of its spread. It handed phase 2 rotate mode, the eo kernel, a per-card rate to raise and an unmeasured Salad billing tail.
<!-- facts: p1.run1.R_fit, p1.run1.rt_share, p1.run1.searched_over_ew, p1.speedup.run1_r1, p1.speedup.run1_scale, p1.d56.last3_min, p1.d56.proj_vs_obs -->

**Phase 2.** Paste at the end of `content/30-phase2.md`, after `## Decisions and rulings {#p2-decisions}`.

## Conclusion {#p2-conclusion}

Phase 2 nearly halved the machine cost of a try, from $0.121 to $0.066 per 2^40 tries, and fixed where the cheapest tries are: Salad, at $0.050 in-task on the RTX 3090 (0.049–0.051) with Vast at 1.3 to 1.7 times Salad for the same card. It made renting a matter of minutes, 48 machines within 3, and it found and fixed the one defect of the live channel, which had lost 58 visible hits and no run time. Its D=64 options of about $2,000 and 12 to 17 days on 48 Salad slots are superseded: they assumed groups of about 2^12 keys, and phase 4 priced the same solve at $192 to $295 with M = 2^16 ([[sec:d64-projection]]). It handed on two open questions, why three of four D=56 runs needed 1.44 to 1.56 × E[W] and what Salad really bills; phase 3 answered the first for the current code, and the second is still open.
<!-- facts: p2.p1.usd40_machine, p2.d5.usd40_machine, p2.cp.d5_3090_salad.intask, p2.cp.d5_3090_salad.intask_lo, p2.cp.d5_3090_salad.intask_hi, p2.vast_over_salad_lo, p2.vast_over_salad_hi, p2.d2.rent48_min, p2.lost.total, p2.lost.realised_s, p2.d64.s3090.usd, p2.d64.s5080.days, p2.d64.s3090.days, p2.d64.s3090.slots, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, en.prior.P1.w_over_ew, en.prior.D4.w_over_ew -->

**Slow D=56 endings.** Paste at the end of `content/40-endings.md`, after `## Limits of the conclusion {#en-limits}`.

## Conclusion {#en-conclusion}

The current worker, kernels and delivery path have no defect that slows a run's ending. Under rules sealed before the first run, detection with 50 or fewer groups open was 1.016 (1.000–1.032), the solved mask hid 0 of 24,442 skipped matches, delivery lost 0 of 4,147 hit lines, and the four runs needed 0.77 to 1.06 × E[W] (Fisher P = 0.93). Why three earlier runs needed 1.44 to 1.56 × E[W] is not explained and will not be: four new runs cannot separate chance under selection from a cause removed after D5, and P1-D56's verified tries alone already reach 1.43 × E[W]. The part handed phase 4 a plan at 1.0 × E[W] with the law's spread, without the 1.44 × hedge, and the per-epoch stat lines on which the D=64 measurement rests.
<!-- facts: en.det.pooled.le50, en.mask.cases, en.mask.listed, en.deliv.loss, en.deliv.written, en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p, en.prior.P1.w_over_ew, en.prior.D4.w_over_ew, en.prior.P1.verified_w_over_ew, en.d64.excess -->

**The D=64 measurement programme.** Paste in `content/50-d64.md`, after `## Decisions made during the programme {#d64-decisions}` and before `## Provenance {#d64-provenance}`.

## Conclusion {#d64-conclusion}

The match law holds at D=64 to the ±5% that was paid for, 1.021 (0.971–1.073) on 1,537 matches, and to ±0.5% at D=52 over 26 runs, so a D=64 run is sized by arithmetic. The arithmetic says solve with M = 2^16: $192 to $295 and about 6.3 hours on 135 cards, against $3,069 to $4,718 and 4.2 days at M = 2^12. Fleets scale linearly to 115 machines (slope 0.979, 0.948–1.010), the same card runs at nearly the same speed on both providers, and Vast costs 1.89 times Salad per try in-task (1.76–2.02), so the price of a run is set by its provider mix. Three things are not settled by this part: the solved-group count ended +1.5 sd above the law on one run, the laptop loop's tick reaches 73 s at 115 machines and is untested beyond, and every Salad dollar rests on an unread bill. The part hands the owner one decision, the go-ahead for the solve.
<!-- facts: d64.b5.match_ratio, d64.b5.matches_observed, d64.all.D52.match_ratio, d64.all.D52.runs, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p16.wall_hours_135, d64.proj.M2p12.usd_in_task, d64.proj.M2p12.usd_rented_tail, d64.proj.M2p12.wall_days_135, d64.scale.loglog_slope, d64.b5.vast_over_salad.intask, d64.b5.solved_z, d64.scale.n115.tick_s_p50_scheduled -->

**Across the campaign.** Paste at the end of `content/60-campaign.md`, after `## Open items {#cmp-open}`.

## Conclusion {#cmp-conclusion}

On one basis the 117 runs cost $274.44, of which $78.12 is assumed billing tails and $57.03 of that a Salad tail no record confirms; the true figure lies between $217.53 and $331.59 until Salad's billing page is read. Across all eight D=56 runs the excess work sits only in the four that were studied because three ended slowly; the four unselected runs averaged 0.867 × E[W], so the law is the planning basis. Rotate mode is what made every later measurement possible, because only there is every try a valid draw from the law. What remains is one purchase and one reading: the D=64 solve at M = 2^16, and Salad's bill.
<!-- facts: cmp.runs.total, cmp.cost.runs, cmp.cost.tails, cmp.cost.salad_tail, cmp.cost.salad_tail_x0, cmp.cost.salad_tail_x2, cmp.d56.mean_w_E -->

# Statements to sharpen {#conclusions-sharpen .unnumbered}

Each row names a statement in the current Summary (`content/00-front.md`) or in a section's finding line, what is wrong with it, and the replacement.

<!-- table: CON-T2 | Hedged, buried or indecisive statements in the report and their replacements. -->
| Where | As written | Problem | Replacement |
|---|---|---|---|
| Summary, second paragraph, last sentence | "Whether to buy that solve remains the owner's decision." | states the open question and withholds the recommendation | "The recommendation is to buy it at N = 2^10, M = 2^16 under a $500 cap: $192 to $295 at the law's mean, $417 at the unlucky end." |
| Summary, finding 3 | "The match law holds wherever enough matches were counted." | the qualifier reads as a hedge and no consequence follows | "The match law holds: to ±0.5% at D=52 (26 runs) and ±5% at D=64 (one run). Size every future run from it." |
| Summary, finding 5 | "Between providers the price decides ... (crude interval 0.90–0.99, a small but real gap)." | the verdict is a description; the action is absent | "Rent Salad first and Vast only for speed: on the same card Vast costs 1.89 times Salad per try in-task (1.76–2.02) and runs at 0.93 of Salad's rate." |
| Summary, finding 6, last sentence | "The verdict does not explain the earlier runs ..." | the limit is stated but not what follows from it | "The current code has no defect; plan D=64 at 1.0 × E[W]. Why the earlier runs were slow is unexplained, no planned run will explain it, and no decision depends on it." |
| Summary, finding 8 | "it is inside what chance gives, but a bias of a few percent in solved groups cannot be excluded from one run" | two hedges in one sentence and no label | "Open: one run, +1.5 sd toward more groups solved. It does not raise the cost of a solve, and the solve settles it." |
| Summary, finding 9 | "It did not limit any run, but a fleet well past 150 machines needs the loop made cheaper or sharded." | "well past" is vague and the near-term answer is missing | "A 135-card run needs no change to the loop (tick projected at 84 s). Do not rent past about 150 machines before the loop is made cheaper or sharded." |
| Summary, finding 10 | "Solving every group at D=64 is affordable only with large groups." | "large" is not a number and the unlucky case is missing | "Solve D=64 with M = 2^16, not 2^12: $192 to $295 ($417 at the 97.5% end of the spread) against $3,069 to $4,718." |
| Summary, finding 11 | "A fifth of the money rests on one unmeasured assumption." | names the problem, not the remedy | "Salad's bill has never been read: $57.03 of $274.44 is an assumed tail. Read Salad's Billing & Usage page before the next Salad run." |
| Summary, closing paragraph | "the go-ahead for a D=64 solve, the merge of PRs #29 and #30, a raised Salad quota and a neutral name for the benchmark are the owner's to decide" | four decisions of very different weight in one list, none with a cost | replace with a pointer to [[sec:conclusions-open]] |
| `30-phase2.md`, finding of `p2-d64` | "Phase 2's measurements put a D=64 run at $1,965 ... on 48 Salad RTX 3090s (16.6 days) ..." | superseded by phase 4 and not marked; a reader of this part alone takes about $2,000 as the price | add: "Superseded: with M = 2^16 the same solve is projected at $192 to $295 ([[sec:d64-projection]])." |
| `50-d64.md`, finding of `d64-nm` | "At fixed D the rate depends only weakly on K = N × M and not on how K is split ..." | describes; the choice it supports is in the text, not the finding | "Use K = 2^26 on RTX 5080s: the rate is 0.98 × the K = 2^22 rate. The RTX 3090 falls to 0.81 × (0.75–1.07) there, cause untested." |
| `50-d64.md`, `d64-nm`, split paragraph | "suggestive, not established" | hedge without a label | "Open: three splits of K = 2^22 differ by at most 0.19 log2, 2.1 sd of a three-machine median." |
| `50-d64.md`, finding of `d64-hardware` | "... so the price decides ..." | no card or provider is named as the choice | "Salad is the cheaper provider on the same card (Vast 1.89 times in-task, 1.76–2.02); among Salad's cards none is cheaper beyond noise." |
| `20-phase1.md`, finding of `p1-time` | "... the D=56 projection of about 2.9 hours missed by a factor of 1.8 ..." | reports the miss, not the rule it teaches | add: "Project on the fleet the cap allows and quote the law's 95th percentile, 1.34 × the mean, beside the mean." |
| `40-endings.md`, finding of `en-verdict` | "chance plus selection, no defect" | the label claims an explanation of the earlier runs that [[sec:en-limits]] withdraws | "No defect in the current code; the new runs' work is ordinary. The earlier runs' slowness is not explained." |
| `60-campaign.md`, finding of `cmp-open` | "Six items wait on the owner, the go-ahead for a D=64 solve first ..." | lists without recommending | "Two items matter: read Salad's bill (free) and decide the D=64 solve ($192 to $295 at M = 2^16). The rest are housekeeping." |
<!-- facts: d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p16.*, d64.proj.M2p12.usd_in_task, d64.proj.M2p12.usd_rented_tail, d64.all.D52.runs, d64.b5.match_ratio_half_width, d64.b5.vast_over_salad.intask, d64.b5.vast_over_salad.rate, d64.b5.solved_z, d64.scale.tick_p50_at135, cmp.cost.salad_tail, cmp.cost.runs, p2.d64.s3090.usd, p2.d64.s3090.days, d64.k.5080.ratio_2p26_over_2p22.block3, d64.k.3090.ratio_2p26_over_2p22, d64.split.range_log2, d64.split.range_in_run_sds, p1.d56.proj_vs_obs, en.law.q95 -->
