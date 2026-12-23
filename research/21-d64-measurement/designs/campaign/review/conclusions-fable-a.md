<!-- Draft A of the conclusions, written against review/STANDARD.md ("Conclusions pass only if").
     Four pieces, each marked with where it goes. Every number is in a facts file and cited by id.
     Labels: Established = measured with a tight interval or several runs; Likely = one run or an
     assumption carries it; Open = not settled. -->

<!-- PIECE 1 and 2. Place: content/00-front.md, directly after the front matter and before
     "# Summary {#summary .unnumbered}". -->

# Conclusions and recommendations {#conclusions .unnumbered}

1. **A D=64 solve fits the $500 cap only with groups of 2^16 keys.** With 2^10 groups of 2^16 keys every group is solved for $192 counting only searching time, or $295 counting all rented time and one assumed billing tail (95% spread of the random completion time $144–271 and $221–417), in 6.3 hours on 135 cards; with groups of 2^12 keys the same solve costs 16 times as much, $3,069 to $4,718 and 4.2 days (projected from the D=64 main run's rate and prices; Salad's price and every tail assumed). If the solve is bought, use 2^16 keys per group and budget to the top of the spread; do not run 2^12. The 6.3 hours is a lower bound, because the main run held about 115 machines alive, not 135. Solving 90% of the groups costs 31% of solving all of them and 99% costs 61%, so a target below 100% is the cheapest lever left. **Likely** (one run's rate and prices carry the projection). [[sec:d64-projection]], [[sec:bm-fraction]] <!-- facts: d64.cost.cap, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p16.*, d64.proj.M2p16.wall_hours_135, d64.b5.all.machines_searching, d64.proj.ratio_M16_over_M12_cost, d64.proj.M2p12.usd_in_task, d64.proj.M2p12.usd_rented_tail, d64.proj.M2p12.wall_days_135, d64.scale.n115.machines_alive, d64.proj.M2p16.cost_frac_90pct_vs_all, d64.proj.M2p16.cost_frac_99pct_vs_all -->

2. **The match law holds at D=64 as it does at D=52, so future runs are sized by arithmetic, not by running them.** Observed over expected matches is 1.002 (0.998–1.006; 260,761 matches, 26 runs pooled) at D=52 and 1.021 (0.971–1.073; 1,537 matches, one run) at D=64 (derived; exact Poisson 95% intervals). Do not buy another run to test the law; stopping the main run at ±5% was correct and left the programme at $100.58 of its $500 cap. **Established** at D=52; **Established to ±5%** at D=64. One quantity is **Open**: solved groups ended at 809 against 788.6 expected (+1.5 sd, one run), which one run cannot separate from chance. [[sec:d64-ratio]], [[sec:d64-time]] <!-- facts: d64.all.D52.match_ratio, d64.all.D52.matches_observed, d64.all.D52.runs, d64.b5.match_ratio, d64.b5.matches_observed, d64.cost.total_ledger, d64.cost.cap, d64.b5.solved_observed, d64.b5.solved_expected, d64.b5.solved_z -->

3. **The current code has no defect that slows the end of a run; plan at the law's mean, without the 1.44 × hedge.** In four pre-registered D=56 runs, detection with 50 or fewer groups open was 1.016 (1.000–1.032; 15,327 matches), the solved mask hid 0 of 24,442 skipped matches, 0 of 4,147 hit lines were lost, and the runs needed 0.77 to 1.06 times the law's mean work (Fisher P = 0.93) (measured and derived; rules sealed before the first run). Plan every run at 1.0 times the mean work with the 99th percentile at 1.59 times; on the 48-card RTX 3090 projection that is $1,965 instead of $2,832. **Established** for the current code. Why three earlier runs needed 1.44 to 1.56 times the mean is **Open** (combined P between 8.6 × 10^−4 and 0.016 by basis) and no planned run would settle it: do not spend on it. [[sec:en-verdict]], [[sec:en-d64]], [[sec:en-limits]] <!-- facts: en.det.pooled.le50, en.mask.cases, en.mask.listed, en.deliv.loss, en.deliv.written, en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p, en.d64.excess, en.law.q99, en.d64.salad3090_usd, en.d64.salad3090_usd_x_excess, en.prior.P1.w_over_ew, en.prior.D4.w_over_ew, en.prior.fisher_p, en.prior.verified_fisher_p -->

4. **Rent Salad first and use Vast only to add speed.** On the same card in the same hours Vast cost 1.89 times Salad per 2^40 tries while searching (1.76–2.02) and 1.30 times once dead launches and one billing tail per machine are paid (1.13–1.49), while searching at 0.93 of Salad's rate (0.90–0.99) (derived from the D=64 main run; Salad's list price and both tails assumed). Fill the Salad quota before renting Vast: a Salad-only solve at 2^16 keys per group projects to $121 searching and $254 with tails, against $192 and $295 for the main run's mix. Salad's weakness is launch yield, 61% of rentals ever searched against 92% on Vast, and a quota of 45 to 50 replicas. **Likely** (direction confirmed in phase 2 at 1.44 and 1.34 times; the size rests on Salad's unread bill). [[sec:d64-hardware]], [[sec:p2-price]] <!-- facts: d64.b5.vast_over_salad.intask, d64.b5.vast_over_salad.tail, d64.b5.vast_over_salad.rate, d64.proj.M2p16.usd_in_task_salad, d64.proj.M2p16.usd_rented_tail_salad, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.b5.salad.launch_yield, d64.b5.vast.launch_yield, p2.d64.quota_left_lo, p2.d64.quota_left_hi, p2.vast_over_salad_d2_intask, p2.vast_over_salad_d2_tail -->

5. **What Salad actually billed is not known, and it moves the campaign's cost by a fifth.** Of the $274.44 the runs cost in the lab's accounting, $57.03 (21%) is an assumed Salad billing tail of 1,860 s per machine that no Salad record confirms; with no tail the campaign cost $217.53, with twice the tail $331.59 (derived; no provider invoice was read). Read Salad's Billing & Usage page for the two named runs before the next Salad-heavy run; until then quote every Salad cost as a range. **Open.** [[sec:cmp-cost]] <!-- facts: cmp.cost.runs, cmp.cost.salad_tail, cmp.cost.salad_tail_share, p2.salad_tail_s, cmp.cost.salad_tail_x0, cmp.cost.salad_tail_x2 -->

6. **Chain mode measures the live channel, not the fleet; do not use it to benchmark throughput.** Each accepted solution in chain run 1 paid a round trip of 5.07 s (standard error 0.045 s, fitted on 774 swaps), 62% of the run's 139.7 minutes, and the run searched 3.15 times the law's mean work, 1.95 of it under a value already replaced (derived from one complete chain run, which the chain model predicted to 5.6%). Use rotate mode for every run whose result is tries per second or per dollar, and accept that the benchmark then no longer measures reaction time; use chain mode only when the round trip itself is the question. **Established** that chain mode is bound by the round trip. The size of the gain, 5.3 to 8.8 times sooner for 39% to 56% of the money, is **Likely**: one run each, with different cards and fleet sizes. [[sec:p1-run1]], [[sec:p1-chain-vs-rotate]], [[sec:cmp-modes]] <!-- facts: p1.run1.R_fit, p1.run1.R_fit_se, p1.run1.R_fit_n, p1.run1.rt_share, p1.run1.goal_min, p1.run1.searched_over_ew, p1.run1.stale_work_over_ew, p1.run1.model_rel, p1.speedup.run1_r1, p1.speedup.run1_scale, p1.speedup.money_r1_share, p1.speedup.money_scale_share -->

7. **Fleets scale linearly to 115 machines; the laptop loop is the part that will not scale further.** Aggregate rate against fleet size has log-log slope 0.979 (0.948–1.010; 6 fleets from 1 to 115 machines), while the loop's median scheduled tick grows 0.57 s per machine (0.52–0.61) to 73 s at 115 machines (derived). Plan fleets up to about 135 machines on the current loop (projected tick 84 s); before a fleet past 150, make the tick cheaper or shard the loop (projected 177 s at 300). **Established** to 115 machines; **Open** beyond, including the 250-slot Salad option. [[sec:d64-scaling]], [[sec:d64-tick]] <!-- facts: d64.scale.loglog_slope, d64.scale.n115.machines_alive, d64.scale.tick_p50_slope, d64.scale.n115.tick_s_p50_scheduled, d64.scale.tick_p50_at135, d64.scale.tick_p50_at300, p2.d64.mix.slots -->

8. **Kernel and vendor work cut the machine cost of a try by 46%; plan on $0.05 to $0.07 per 2^40 tries on Salad.** Machine dollars per 2^40 tries fell from $0.121 in the phase-1 D=56 run to $0.066 in D5 (derived, one run each), and the cheapest tries measured were Salad RTX 3090s at $0.050 while searching (0.049–0.051; 28 machines; Salad's list price assumed). Keep the automatic kernel choice; it made the Salad RTX 3090 1.70 times faster in a live run (1.59–1.75) and the RTX 5080 1.16 times faster (1.08–1.26). A mixed Salad and Vast fleet costs more: the D=64 main run paid $0.100 while searching and $0.153 on all rented time with one tail. **Established** for the kernel gains; **Likely** for the prices. [[sec:p2-kernels]], [[sec:p2-price]], [[sec:cmp-rates]] <!-- facts: p2.p1d5.machine_fall_pct, p2.p1.usd40_machine, p2.d5.usd40_machine, p2.cp.d5_3090_salad.intask, p2.cp.d5_3090_salad.intask_lo, p2.cp.d5_3090_salad.intask_hi, p2.rate.d5_3090_salad_n, p2.live.salad3090_new, p2.live.salad3090_new_lo, p2.live.salad3090_new_hi, p2.live.salad5080_shoup, p2.live.salad5080_shoup_lo, p2.live.salad5080_shoup_hi, d64.proj.unit_usd_in_task, d64.proj.unit_usd_rented_tail -->

9. **Live tasks are correct and ready for other experiments.** `check_chain` re-derived every accepted solution of the 28 live runs of phases 1 and 2, the referee judged 0 of the D=64 main run's 20,106 lines invalid at 115 machines, and the one defect found, a restarted worker reusing its message numbers, lost 58 hits and 0 s of run time before it was fixed (measured). Build on the channel as it is; a referee must dedupe on the content of a claim, never on its message number. **Established.** Two things were not tested: the GPU kernel was compared with the CPU in 309 checks, all on a 128-key table at D=16, and lines written after the loop's last read are still lost when a re-run overwrites the outbox. [[sec:p1-checks]], [[sec:p2-rerun]], [[sec:d64-tick]], [[sec:cmp-known]] <!-- facts: p1.check.check_chain_runs, d64.b5.stat_lines, d64.b5.invalid_stat_lines, d64.scale.n115.machines_alive, p2.lost.total, p2.lost.realised_s, p2.kg.gpu_cpu_comparisons, p2.kg.check1_keys, p2.kg.check1_D -->

10. **Which Salad card is cheapest is not settled; do not choose a card on price.** The RTX 3090 leads the RTX 5080 by 20.5% per try with no billing tail, 12% at the assumed tail and 3% at twice that, because it ends on its own about five times as often; and at a table of 2^26 keys it runs at 0.81 of its 2^22 rate (0.75–1.07; 0.89, 0.82–0.98, against 24 earlier machines) while the RTX 5080 holds 0.98 (derived; cause untested). Take whichever of the two Salad supplies; reading Salad's bill (statement 5) decides between them. **Open.** [[sec:p2-price]], [[sec:d64-nm]] <!-- facts: p2.lead3090.tail0, p2.lead3090.tail1, p2.lead3090.tail2, p2.churn.ratio, d64.k.3090.ratio_2p26_over_2p22, d64.k.3090.machines.ratio_2p26_over_le2p24, d64.k.5080.ratio_2p26_over_2p22.block3 -->

## Decisions open for the owner {#conclusions-open}

<!-- table: CMP-T7 | Decisions left with the owner: what each costs, what it would settle, and what this report recommends. -->
| Decision | Cost | What it would settle | Recommendation |
|---|---|---|---|
| Buy a run that solves every group at D=64 | $192 to $295 at 2^16 keys per group, spread to $417; 6.3 hours or more on 135 cards | produces the solve; as a second long D=64 run it also tests whether the solved-group excess (+1.5 sd) recurs | only if the solve itself is wanted: the law is already measured (statement 2) |
| Read Salad's Billing & Usage for the two named runs | no money; minutes of the owner's time | $57.03 of the campaign's cost, the real Salad price per try, and the RTX 3090 against the RTX 5080 | do it first; every Salad figure in this report depends on it |
| Ask Salad for a higher replica quota | no money | whether a fleet above about 50 Salad machines, and so a Salad-only solve, is possible | ask before any D=64 solve (statement 4) |
| Review and merge PR #29 and PR #30 | review time | puts the per-epoch try and match counts and the D=64 measurement on main | merge; statement 3 found nothing to change first |
| Make the loop's tick cheaper or shard the loop | engineering time, not estimated | fleets past 150 machines (tick projected at 177 s for 300) | only before a fleet that large (statement 7) |
| Buy a RunPod paid tier | $250 a month for 16 GPUs, $750 for 48 | RunPod as supply at scale | not now: no result in this report depends on it |
| Give the benchmark a neutral name | no money | needed before anything is published | before publication |
| More runs to explain the earlier slow D=56 endings | $43 to $91 for three or four D=56 runs | nothing the four pre-registered runs did not already settle for the current code | do not buy |
<!-- facts: d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p16.*, d64.proj.M2p16.wall_hours_135, d64.b5.all.machines_searching, d64.b5.solved_z, cmp.cost.salad_tail, p2.d64.quota_left_hi, d64.scale.tick_p50_at300, p2.runpod.tier1_usd, p2.runpod.tier1_gpus, p2.runpod.tier2_usd, p2.runpod.tier2_gpus, p2.d64.followup_lo, p2.d64.followup_hi, p2.d64.raw_hit_runs_lo, p2.d64.raw_hit_runs_hi -->

<!-- PIECE 3. One Conclusion per part. Each block names its file and place. -->

<!-- Place: content/10-benchmark.md, end of file (after "## Statistics used {#bm-stats}"). -->

## Conclusion {#bm-conclusion}

<!-- finding: The cost of a run is fixed by D, the group size and the fraction of groups to be solved; 90% of the groups cost 31% of solving all of them. -->

The law needs one fact about the workload, the chance K / 2^D that a try matches, so every cost and time in this report follows from tries per second and dollars per try. Solving every one of N = 1,024 equal groups takes 7.509 times the tries of one group, with a standard deviation of 17.1% of the mean; 90% of the groups cost 31% of that and 99% cost 61%. Assuming every group has the mean size understates the work by 7.7%, so the later parts use the real sizes. <!-- facts: p1.law.groups, d64.proj.H_N, d64.proj.sd_over_mean, d64.proj.M2p16.cost_frac_90pct_vs_all, d64.proj.M2p16.cost_frac_99pct_vs_all, p1.law.harmonic_bias -->

<!-- Place: content/12-live.md, end of file (after "## Rotate mode: time, work and messages {#live-rotate-model}"). -->

## Conclusion {#live-conclusion}

<!-- finding: Chain mode's time per solution is the round trip plus the search; rotate mode's is the search alone, at an estimated cost of at most 0.8% of each epoch. -->

The two models settle what each mode can measure. In chain mode every solution waits one round trip before the next search can start, so a run's length counts round trips; in rotate mode no try depends on the referee, so a run's length counts tries, and the price is an estimated 0.05% of each 30 s epoch for the switch plus at most 0.8% for a launch cut by an epoch edge. Phase 1 tested both models on real machines. <!-- facts: p1.mid.epoch_switch_pct, p1.cfg.epoch_s, p1.mid.launch_edge_pct -->

<!-- Place: content/20-phase1.md, end of file (after table P1-T15 in "## What changed going into phase 2 {#p1-next}"). -->

## Conclusion {#p1-conclusion}

<!-- finding: Phase 1 proved live tasks correct and replaced chain mode with rotate mode; it handed on a slow D=56 ending and an unmeasured Salad bill. -->

Live tasks work: no accepted solution was wrong in any phase-1 run, and both live paths stayed near 2 s at the median up to 32 machines. Chain mode is bound by its round trip (5.07 s per solution, 62% of run 1), so rotate mode, 5.3 to 8.8 times sooner on the same D=52 problem, became the mode of every later run. Phase 1 cost $42.58 of its $100 cap. It handed phase 2 three levers (the rate per card, Salad's slow rent ramp and boot losses) and two open questions: the D=56 run that ended at the 97th percentile of the law, and Salad's billing tail. <!-- facts: p1.run1.R_fit, p1.run1.rt_share, p1.speedup.run1_r1, p1.speedup.run1_scale, cmp.cost.p1.part_total, p1.d56.stats_percentile -->

<!-- Place: content/30-phase2.md, end of file (after the last paragraph of "## Decisions and rulings {#p2-decisions}"). -->

## Conclusion {#p2-conclusion}

<!-- finding: Phase 2 cut the machine cost of a try by 46% and made Salad the cheapest supply; it ended with the D=56 excess unexplained and a D=64 solve priced near $2,000. -->

The machine cost of 2^40 tries fell from $0.121 to $0.066, the cheapest tries are Salad RTX 3090s at $0.050 while searching (0.049–0.051), and a 48-machine fleet now fills within 3 minutes. Vast cost 1.44 times Salad per try on the same card. The one defect found in the live channel lost 58 hits and no run time, and was fixed before the phase ended. Phase 2 handed on a question and a price: three of four D=56 runs needed 1.44 to 1.56 times the law's mean work with no cause found, and a D=64 solve on the phase's key table was put at $1,965 on 48 Salad RTX 3090s over 16.6 days, 1.44 times that if the excess was real, which is why phase 3 ran before any D=64 run. <!-- facts: p2.p1.usd40_machine, p2.d5.usd40_machine, p2.p1d5.machine_fall_pct, p2.cp.d5_3090_salad.intask, p2.cp.d5_3090_salad.intask_lo, p2.cp.d5_3090_salad.intask_hi, p2.d2.rent48_min, p2.vast_over_salad_d2_intask, p2.lost.total, p2.lost.realised_s, en.prior.P1.w_over_ew, en.prior.D4.w_over_ew, p2.d64.s3090.usd, p2.d64.s3090.slots, p2.d64.s3090.days, p2.excess_factor -->

<!-- Place: content/40-endings.md, end of file (after "## Limits of the conclusion {#en-limits}"). -->

## Conclusion {#en-conclusion}

<!-- finding: No defect: the current code detects, keeps and delivers matches as the law requires, and D=64 is planned at the law's mean without the 1.44 × hedge. -->

The pre-registered rules returned one verdict, chance plus selection: detection near the end of a run was 1.016 (1.000–1.032), the solved mask hid 0 of 24,442 matches, delivery lost 0 of 4,147 hit lines, and four unselected runs needed 0.77 to 1.06 times the law's mean work (Fisher P = 0.93). The verdict covers the current code only; why the three earlier runs were slow is not known and no planned run would settle it. Phase 3 handed phase 4 a plan at 1.0 times the mean work with the law's spread, no change to the worker or the loop, and the per-epoch counts of tries and matches on which the D=64 measurement rests. It cost $64.07 of a $91 cap. <!-- facts: en.det.pooled.le50, en.mask.cases, en.mask.listed, en.deliv.loss, en.deliv.written, en.E.w_over_ew_min, en.E.w_over_ew_max, en.verdict.fisher_p, en.cost.total_usd, en.cost.cap_usd -->

<!-- Place: content/50-d64.md, after "## Decisions made during the programme {#d64-decisions}" and before "## Provenance {#d64-provenance}". -->

## Conclusion {#d64-conclusion}

<!-- finding: The law holds at D=64 to ±5%, so a full solve is priced by arithmetic: $192 to $295 with groups of 2^16 keys, 16 times that with 2^12. -->

At D=64 matches followed the law, 1.021 of expected (0.971–1.073; 1,537 matches), as they did at D=52, 1.002 (0.998–1.006; 26 runs); stopping the main run there was correct and left the programme at $100.58 of its $500 cap. On the same card Vast cost 1.89 times Salad per try while searching (1.76–2.02), fleets scaled linearly to 115 machines (slope 0.979, 0.948–1.010), and the laptop loop's tick, 73 s at 115 machines, is what limits a larger fleet. The programme hands the owner one decision with its price: every group at D=64 for $192 to $295 with groups of 2^16 keys, against $3,069 to $4,718 with 2^12. Not settled by one run: the solved-group count, 809 against 788.6 expected (+1.5 sd). <!-- facts: d64.b5.match_ratio, d64.b5.matches_observed, d64.all.D52.match_ratio, d64.all.D52.runs, d64.cost.total_ledger, d64.cost.cap, d64.b5.vast_over_salad.intask, d64.scale.loglog_slope, d64.scale.n115.machines_alive, d64.scale.n115.tick_s_p50_scheduled, d64.proj.M2p16.usd_in_task, d64.proj.M2p16.usd_rented_tail, d64.proj.M2p12.usd_in_task, d64.proj.M2p12.usd_rented_tail, d64.b5.solved_observed, d64.b5.solved_expected, d64.b5.solved_z -->

<!-- Place: content/60-campaign.md, end of file (after table CMP-T6 in "## Open items {#cmp-open}"). -->

## Conclusion {#cmp-conclusion}

<!-- finding: On one basis the campaign cost $274.44, a fifth of it an unconfirmed Salad tail; the eight D=56 runs together do not contradict the law. -->

The 117 runs cost $274.44 in the lab's accounting, and each part's own total agrees with its ledger; $57.03 of it (21%) is Salad's assumed billing tail, so the true figure lies between $217.53 and $331.59 until Salad's records are read. The eight D=56 runs averaged 1.125 times the law's mean work, and all of the excess sits in the four runs selected for being slow; the four unselected runs averaged 0.867. The same RTX 5080 code ran at 0.99 of its phase-2 rate in the D=64 programme, so the rise in cost per try from $0.066 in D5 to $0.125 in the D=64 main run is the Vast share of the fleet, not the kernel or the law. <!-- facts: cmp.runs.total, cmp.cost.runs, cmp.cost.salad_tail, cmp.cost.salad_tail_share, cmp.cost.salad_tail_x0, cmp.cost.salad_tail_x2, cmp.d56.mean_w_all8, cmp.d56.mean_w_E, cmp.rate.5080.d5_to_b5_salad, cmp.cpt.d5.machine, cmp.cpt.block5.machine -->

<!-- PIECE 4. Statements now in the report that are hedged, buried or not decisive, each with its
     replacement. Not report content: an edit list. Fact ids for every number are the ones cited
     in pieces 1 to 3 above. -->

## Statements to sharpen {#conclusions-edits .unnumbered}

1. **Buried.** `00-front.md`, Summary finding 10, the campaign's main result for the owner, is tenth of eleven. Move it first (statement 1 above) and add the action: "If the solve is bought, use groups of 2^16 keys; do not run 2^12."

2. **Not decisive.** `00-front.md`, Summary, second paragraph: "Whether to buy that solve remains the owner's decision." Replace with: "The solve costs $192 to $295 with groups of 2^16 keys and is not needed to confirm the law; buy it only if the solve itself is wanted."

3. **No consequence.** `00-front.md`, Summary finding 5: "Between providers the price decides. ... (crude interval 0.90–0.99, a small but real gap)." Replace the opening with: "Rent Salad first: on the same card Vast cost 1.89 times Salad per try while searching (1.76–2.02) and 1.30 times with dead launches and tails (1.13–1.49), at 0.93 of Salad's speed." Drop "a small but real gap"; the interval says it.

4. **Hedged.** `00-front.md`, Summary finding 8: "it is inside what chance gives, but a bias of a few percent in solved groups cannot be excluded from one run." Replace with: "Solved groups ended +1.5 sd above the law (809 against 788.6): not evidence against the law, and not settled by one run. Open." The same wording recurs in the opening of `50-d64.md` ("A bias of up to a few percent ... cannot be excluded from this run alone") and in caveat 6 of [[sec:d64-caveats-list]].

5. **Hedged.** `00-front.md`, Summary finding 9, and the opening of `50-d64.md`: "a fleet well past 150 machines needs the loop made cheaper or sharded." Replace with: "Run up to about 135 machines on the current loop (projected tick 84 s); shard the loop before a fleet past 150. Nothing above 115 machines was tested."

6. **No consequence.** `00-front.md`, Summary finding 11: "A fifth of the money rests on one unmeasured assumption." Keep the verdict and add: "Read Salad's Billing & Usage for the two named runs before the next Salad-heavy run; until then every Salad cost is a range."

7. **Soft number.** `00-front.md`, Summary finding 4, and the opening of `30-phase2.md`: "nearly halved the machine cost of a try." Replace with: "cut the machine cost of a try by 46%, from $0.121 to $0.066 per 2^40 tries."

8. **Two verdicts in one item.** `00-front.md`, Summary finding 6 ends "The verdict does not explain the earlier runs". Split it: "The current code has no defect (Established)" and "Why three earlier runs were slow is not known and will not be settled by any planned run (Open)".

9. **Hedged finding.** `50-d64.md`, [[sec:d64-nm]] finding: "the rate depends only weakly on K = N × M and not on how K is split", with "suggestive, not established" in the opening summary. Replace with: "Choose the group size for cost, not speed: the cost of solving every group falls as 1 / M, and the RTX 5080 at 2^26 keys keeps 0.98 of its 2^22 rate. Whether the split of K matters is not settled (three runs of three machines)."

10. **Hedged.** `50-d64.md`, [[sec:d64-projection]]: "so the true cost lies between the two." Replace with: "Budget on the upper figure, $295, and to $417 for an unlucky run; the lower figure, $192, is reached only if machines live much longer than they did in the main run."

11. **List, not a verdict.** `60-campaign.md`, [[sec:cmp-known]] finding: "The match law, the correctness of accepted solutions and the machine cost per try are known to the precision stated; the cause ... are not." Replace with: "Known: the law to ±0.5% at D=52 and ±5% at D=64, and that no accepted solution was wrong. Not known: what Salad billed ($57.03 assumed), why three earlier D=56 runs were slow, and anything past 115 machines."

12. **Count, not a verdict.** `60-campaign.md`, [[sec:cmp-open]] finding: "Six items wait on the owner, the go-ahead for a D=64 solve first; three are engineering or analysis items that no decision depends on." Replace with: "Two owner actions cost nothing and come first: read Salad's bill and ask for a higher quota. The D=64 solve costs $192 to $295 and is optional. The analysis items should not be bought." Then replace table CMP-T6 with the table of [[sec:conclusions-open]], which adds cost and recommendation.

13. **Hedged.** `60-campaign.md`, [[sec:cmp-d56]], last sentence: "The reading of [[sec:en-verdict]] stands: the current code shows no excess, and the earlier one is unexplained but did not recur." Replace with: "The current code shows no excess (four unselected runs, mean 0.867, Fisher P = 0.93). The earlier excess is unexplained; plan without it."

14. **Buried.** `30-phase2.md`, [[sec:p2-price]], second reading: the RTX 3090's lead over the RTX 5080 "depends on the tail nobody measured" sits mid-paragraph. State it as the section's verdict: "Which Salad card is cheapest is open: the RTX 3090 leads by 20.5% with no tail and 3% at twice the assumed tail." (statement 10 above).

15. **Buried.** `40-endings.md`, [[sec:en-exploratory]] finding: "neither was examined further, and neither bears on the decision." Keep, and say what follows: "Open and not worth a run: E1–E4 ended at 1.26 times their bulk rate, the opposite of the earlier 0.85." <!-- facts: en.end.pooled, en.prior.end_ratio_pooled -->
