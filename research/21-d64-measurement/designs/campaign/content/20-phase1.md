# Phase 1: proof of concept {#p1}

Phase 1 ran on 2026-12-21, from the first GPU probe at 14:24 UTC to the end of the D=56 rotate run at 23:14 UTC (its manifest; the ledger recorded it at 23:18). It built live tasks and showed that they work end to end on rented GPUs: every run allowed to finish reached its goal, every accepted solution was re-derived independently, and no message was judged invalid. It also showed that the benchmark's first design, chain mode, measures the channel's reaction time rather than the fleet: chain run 1 spent 62% of its 139.7 minutes on round trips and searched 3.15 times the tries the law needs. Rotate mode, which the owner chose at about 16:45 UTC, solved the same D=52 problem 5.3 to 8.8 times sooner, on larger fleets of a faster card, with 1.02 to 1.03 messages per solution. The D=56 rotate run, P1-D56, finished in 312.6 minutes, at the 97th percentile of the law for its fleet. Phase 1's runs cost $42.46 of its $100 cap in the lab's accounting ($42.58 with the first watcher droplet). <!-- facts: cmp.cost.p1.runs, cmp.cost.p1.part_total, p1.probe1.start, p1.d56.end, p1.time.close, p1.run1.rt_share, p1.run1.goal_min, p1.run1.searched_over_ew, p1.time.decide_norepeat, p1.speedup.run1_r1, p1.speedup.run1_scale, p1.r1.msgs_per_solution, p1.run3.msgs_per_solution, p1.scale.msgs_per_solution, p1.d56.goal_min, p1.d56.stats_percentile, p1.money.total_manifests, p1.money.cap -->

## Aims {#p1-aims}

The owner set the purpose: "prove the code end to end, check the estimates against measurements, find and fix bugs, and learn what makes runs faster and cheaper, as input to the D = 64 phase". Their statement of the proof of concept was "D = 52 on 4080s with 2 s check is the POC for our code and will serve us to validate our estimations and learn how to improve and make our runs faster and more efficient (and find and fix bugs along the way)", with 2^10 groups of about 2^12 keys. The approved plan turned this into a series of runs, each answering one question, with fixes between runs. <!-- facts: p1.law.groups -->

<!-- table: P1-T4 | The planned series and the question each run was to answer, as approved before any run. Expected times and costs are the design's, at a per-card rate it assumed. -->
| Planned run | Question | Expected | Budget ($) | What happened |
|---|---|---|---:|---|
| 0: one machine each on Vast, RunPod, Salad, D=40 | kernel against the CPU reference; try rate; live paths and timing per provider; Salad's first live use | about $1.50 in all | 1 each | Vast and RunPod ran; Salad failed three times before its boot fix |
| 1: D=52, 12 RTX 4080s, chain mode | every prediction (rate, round trip, time, spend, messages) and the bugs | 2.0–2.2 h, about $7.2 | 10 | ran as the chain baseline |
| 2: run 1 again after fixes | whether the fixes worked | about $7 | 10 | replaced by R1, the rotate-mode counterpart (R-L16) |
| 3: D=52, 30 machines, with Salad | the loop at 2.5 times the traffic; Salad in a live run | 1.8–1.9 h, about $16 | 22 | ran in rotate mode with a budget of $8 (R-L19) |
| 4: run 1 with 1 s polls | what faster polling buys | about $6.5 | 9 | dropped: polls stop mattering in rotate mode |
| 5: D=56, 12 machines, chain mode | the tail of swap times when search dominates, over about 7 h | about 7.3 h, $24 | 32 | ran on RTX 5080s, cancelled at 226 of 1,024 groups |
<!-- source: live-tasks worktree, docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md section 5; outcomes from the ledger (.superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md). -->
<!-- facts: p1.spec.run0_usd, p1.spec.run0_budget, p1.proj.run1_spec_h, p1.proj.run1_spec_usd, p1.spec.run1_budget, p1.spec.run2_usd, p1.spec.run2_budget, p1.spec.run3_traffic, p1.spec.run3_h, p1.spec.run3_usd, p1.spec.run3_budget, p1.spec.run4_usd, p1.spec.run4_budget, p1.spec.run5_hours, p1.proj.run5_spec_h, p1.proj.run5_spec_usd, p1.spec.run5_budget, p1.run5.accepted, p1.law.groups, p1.run3.budget -->

## The approved design {#p1-design}

<!-- finding: The owner fixed the benchmark's rule, the referee's place in the laptop's loop, 2 s polls and a $100 cap for all of phase 1; the series was planned so that each run answered one question with a budget of about 1.4 times its expected spend. -->

The design was approved at 13:57 UTC ("looks good, go ahead"). [[tab:P1-T5]] separates the owner's own choices from the designer's calls, which were stated to the owner and not objected to. <!-- facts: p1.time.spec_approved -->

<!-- table: P1-T5 | Design decisions in force at the first run. "Owner" marks the owner's own choices; "designer" marks calls the designer made and stated. -->
| Decision | By | Note |
|---|---|---|
| The benchmark's rule: N groups of keys, a match when the low D bits of the hash equal a key, the first match solves its group, the run ends when every group is solved | owner | "all at once. all keys count at all times" |
| The referee runs in the control loop on the laptop that starts the run (approach A) | owner | rejected: machines judging each other through the object store (B); the referee on the watcher droplet (C) |
| Live polls every 2 s | owner | the loop's pass and the workers' state reads |
| A hard cap of $100 for all live spending of phase 1, probes and watcher droplet included | owner | raised from $10 for a single run |
| Salad may be used | owner | "there's now budget on salad you can use" |
| Proof of concept at D=52 on RTX 4080s, 2^10 groups of about 2^12 keys | owner | then improve and run at D=64 with a separate design |
| "[:-D]" means the last D bits; the new v is the winning number; the prime, the first v and the keys are derived from seeds | designer | stated to the owner, not objected to |
| A series of runs, each answering one question, budgets about 1.4 times the expected spend | designer | adding money to one run buys no speed |
<!-- source: live-tasks worktree, docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md sections 1, 5 and 6. -->
<!-- facts: p1.money.cap, p1.spec.first_budget, p1.cfg.poll_owner, p1.law.groups, p1.spec.budget_factor -->

## Method {#p1-method}

Every live run was a fixed fleet started with `lab sweep --embarrassingly-parallel`: a detached loop on the laptop rents machines directly from Vast, RunPod and Salad, cheapest first, hands them tasks through the object store and works until the referee reports the goal or the budget runs out. All runs used the CUDA base image, 4,096 chains per task, a 1,200 s boot allowance (a machine not ready by then is a dead launch, destroyed and replaced) and a 30 s scheduled tick; the D=52 and D=56 runs used one key table, key seed 1, with the group sizes given in [[sec:live-rotate-model]]. A fleet watcher on a small droplet ended machines of a loop silent for 15 minutes; Salad, which cannot end its own machines, was rented only under a fresh watcher heartbeat. <!-- facts: p1.cfg.chains, p1.cfg.boot_allowance_s, p1.cfg.tick_s, p1.cfg.watcher_silence_min -->

Times are on the goal clock, read from each run's live log (the clocks are defined in [[sec:app-terms]]); in these runs the loop clock is 1.3 to 2.2 minutes longer. The older phase-1 report mixed the two ([[sec:app-disagreements]]). <!-- facts: p1.clock.diff_min, p1.clock.diff_max -->

Tries are counted two ways. Verified tries are the tries of tasks the verifier checked. Tries searched add an estimate for attempts that left no result (cut off at the goal, or lost): the machine's measured rate times its search time, from the audited fact base. The estimated share is small in long runs (P1-D56 4%, run 1 5%) and large in short ones (R1 30%, run 3 62%; scale 100%, because the goal came before any task finished). <!-- facts: p1.d56.tries_est_share, p1.run1.tries_est_share, p1.r1.tries_est_share, p1.run3.tries_est_share, p1.scale.tries_est_share -->

Expected values come from the law of [[sec:bm]] with the real group sizes (solved groups and their 95% band from [[eq:bm-solved]]), and from the chain and rotate models of [[sec:live]]. Projections are those written before each run, quoted with their source. Money is the lab's accounting: billed $/h times rented time, plus an assumed billing tail per machine after its delete (Vast 600 s and RunPod 300 s, lab rules; Salad 1,860 s, provisional, because Salad has no spend API). Machine time is the first term alone. Salad's price is its list price, assumed billed. Costs per try are in $ per 2^40 tries, converted from the audit's $ per 10^12 tries by × 1.0995. <!-- facts: p1.tail.vast_s, p1.tail.runpod_s, p1.tail.salad_s, p1.cfg.to_2p40 -->

Three independent checks guard correctness: the referee recomputes every claim before accepting it; the verifier checks each finished task by a commitment to every hash it computed plus 64 tries sampled from it and recomputed; and `check_chain` re-derives every accepted solution after the run. <!-- facts: p1.verify.samples -->

### Parameters {#p1-params}

<!-- table: P1-T6 | Parameters of every phase-1 live run. N groups of M keys each, K keys in all; tasks of 2^x tries; polls are the loop's live pass and the workers' state reads; the epoch applies to rotate mode only. Goal in every run: all N groups solved. -->
| Run | D | N | M | K | Mode | Multiply | Card | Providers asked | Machines asked / rented | Tasks × tries | Budget ($) | Polls (s) | Epoch (s) | Code |
|---|---:|---:|---|---:|---|---|---|---|---:|---|---:|---:|---:|---|
| run 0 (Vast) | 40 | 64 | 64 | 4,096 | chain | mont32 | RTX 4080 | Vast | 1 / 1 | 10 × 2^36 | 1 | 2 | – | `0562dd8` |
| run 0 (RunPod) | 40 | 64 | 64 | 4,096 | chain | mont32 | RTX 5080 | RunPod | 1 / 1 | 10 × 2^36 | 1 | 2 | – | `0562dd8` |
| run 1 | 52 | 1,024 | 3,072–5,120 | 4,194,813 | chain | mont32 | RTX 4080 | Vast, RunPod | 12 / 11 | 400 × 2^38 | 10 | 2 | – | `948c191` |
| run 5 | 56 | 1,024 | 3,072–5,120 | 4,194,813 | chain | mont32 | RTX 5080 | Vast, RunPod | 12 / 13 | 700 × 2^39 | 35 | 2 | – | `fe42840` |
| Salad fix check | 40 | 64 | 64 | 4,096 | chain | mont32 | RTX 4080 | Salad (low) | 1 / 1 | 10 × 2^36 | 1 | 2 | – | `d601fce` |
| R0 | 40 | 64 | 64 | 4,096 | rotate | mont32 | RTX 5080 | Vast | 1 / 1 | 10 × 2^36 | 1 | 2 | 30 | `664421a` |
| R1 | 52 | 1,024 | 3,072–5,120 | 4,194,813 | rotate | mont32 | RTX 5080 | Vast, RunPod | 14 / 15 | 50 × 2^39 | 5 | 2 | 30 | `d54c20f` |
| run 3 | 52 | 1,024 | 3,072–5,120 | 4,194,813 | rotate | mont32 | RTX 5080 | Vast, RunPod, Salad (batch) | 30 / 21 | 100 × 2^39 | 8 | 2 | 30 | `7233327` |
| R0b | 40 | 64 | 64 | 4,096 | rotate | eo | RTX 5080 | Vast | 1 / 1 | 10 × 2^36 | 1 | 2 | 30 | `4fbe914` |
| P1-D56 | 56 | 1,024 | 3,072–5,120 | 4,194,813 | rotate | eo | RTX 5080 | Vast, RunPod, Salad (batch) | 26 / 21 | 300 × 2^40 | 25 | 2 | 30 | `4fbe914` |
| scale | 52 | 1,024 | 3,072–5,120 | 4,194,813 | rotate | eo | RTX 5080 | Salad (batch) | 32 / 32 | 100 × 2^39 | 8 | 2 | 30 | `58d12d2` |
<!-- source: each run's fleet_spec.json (tasks[0].overrides, machines, providers, budget_usd, live_poll_s) and manifest.json (code.git_commit); machines rented from fleet_state.json; multiply from facts/perf/data/run_summary.csv (kernels) and research/20-live-tasks/spend.md. Every run: prime seed 1, key seed 1, 4,096 chains, boot allowance 1,200 s. -->
<!-- facts: p1.run0v.budget, p1.run0r.budget, p1.run1.budget, p1.run5.budget, p1.saladfix.budget, p1.r0.budget, p1.r1.budget, p1.run3.budget, p1.r0b.budget, p1.d56.budget, p1.scale.budget, p1.run1.machines_asked, p1.run1.machines_rented, p1.run5.machines_asked, p1.run5.machines_rented, p1.r1.machines_asked, p1.r1.machines_rented, p1.run3.machines_asked, p1.run3.machines_rented, p1.d56.machines_asked, p1.d56.machines_rented, p1.scale.machines_asked, p1.scale.machines_rented, p1.run1.tasks, p1.run5.tasks, p1.r1.tasks, p1.run3.tasks, p1.d56.tasks, p1.scale.tasks, p1.run0v.tasks, p1.run1.work_log2, p1.run5.work_log2, p1.r1.work_log2, p1.d56.work_log2, p1.run0v.work_log2, p1.law.keys, p1.law.size_min, p1.law.size_max, p1.cfg.epoch_s, p1.cfg.pass_s, p1.run0v.commit, p1.run1.commit, p1.run5.commit, p1.saladfix.commit, p1.r0.commit, p1.r1.commit, p1.run3.commit, p1.r0b.commit, p1.d56.commit, p1.scale.commit -->

## Run 0: the first live runs {#p1-run0}

<!-- finding: The channel worked on its first real machines: both D=40 chain runs reached their goal with a round trip of 6.5 s (Vast) and 5.0 s (RunPod) at the median, against the 6–7 s the design expected, and the matches matched the law. -->

Three GPU probes came first. Probe 1, on a Vast RTX 4080, found the GPU equal to the CPU reference on its first check and crashed on the next two (the CUDA base image has no random-number library); after the fix, probe 2 measured 2^28.55 tries/s on a Vast RTX 4080 and probe 3 2^29.06 on a RunPod RTX 5080. The design had assumed 2^28.87 to 2^29.21 tries/s per RTX 4080 (the lower figure for the lab's own multiplication); the rate of run 0 on Vast while searching, 2^28.52, was 21% below its low end. RunPod had no RTX 4080 in stock, so its share of run 0 used an RTX 5080 (R-L7). <!-- facts: p1.run0.probe_vast_log2, p1.run0.probe_runpod_log2, p1.proj.spec_rate_own_log2, p1.proj.spec_rate_log2, p1.proj.spec_rate_own, p1.proj.spec_rate, p1.run0.rate_vast_log2, p1.run0.rate_vs_spec_low -->

Run 0 started at 15:10 UTC on Vast and RunPod, one machine each, 64 groups of 64 keys at D=40, ten tasks of 2^36 tries. Both reached their goal, in 14.6 and 12.9 minutes on the goal clock, for $0.09 and $0.12. Salad did not run: its RTX 4080 batch class had no supply, the low-priority attempt was refused for want of credits, and the re-check after credits were added booted for 18.6 minutes without starting a worker (the boot bug in [[sec:p1-failures]]). <!-- facts: p1.run0v.start, p1.run0v.goal_min, p1.run0r.goal_min, p1.run0v.spent, p1.run0r.spent, p1.recheck.min, p1.run0v.work_log2 -->

<!-- table: P1-T7 | Run 0: expected against observed. Expected values are the design's or the law's; the round-trip parts are in [[tab:P1-T3]]. -->
| Quantity | Expected | Basis | Vast RTX 4080 | RunPod RTX 5080 |
|---|---|---|---|---|
| Round trip, median (s) | 6–7, under 10 at worst | design | 6.5 (p90 8.0) | 5.0 (p90 6.5) |
| Per-card rate in task (2^x tries/s) | probe: 28.55 / 29.06 | measured | 28.52 | 29.03 |
| Matches per task of 2^36 tries | 256 | law: tries × K / 2^D | 254, 246, 240 | 271, 269, 241, 249 |
| Stale messages per swap | 9.3 / 10 | match rate × round trip | 9.5 | 11.7 |
| Messages carrying a solution | almost none | design | 7% | 6% |
| Run time lost to loop blackouts | none | design | 54 s of 737 s (7.4%) | 28 s of 604 s (4.6%) |
<!-- source: research/20-live-tasks/run0.md sections 1-4 (measured on the run files); expected per-task matches derived. -->
<!-- facts: p1.proj.spec_rtt, p1.proj.spec_rtt_worst, p1.run0.rtt_vast, p1.run0.rtt_vast_p90, p1.run0.rtt_runpod, p1.run0.rtt_runpod_p90, p1.run0.probe_vast_log2, p1.run0.probe_runpod_log2, p1.run0.rate_vast_log2, p1.run0.rate_runpod_log2, p1.law.matches_per_tiny_task, p1.run0.matches_per_task, p1.run0.stale_model_vast, p1.run0.stale_model_runpod, p1.run0.stale_obs_vast, p1.run0.stale_obs_runpod, p1.run0.solution_share_vast, p1.run0.solution_share_runpod, p1.run0.blackout_vast_s, p1.run0.blackout_vast_pct, p1.run0.blackout_runpod_s, p1.run0.blackout_runpod_pct -->

Transport, not search, set the pace: the up and down paths took 66% of the Vast run and 53% of the RunPod run, the GPU's search 28% and 32%, the referee 2%. The tail was the loop, not the protocol: at every task end the loop's main thread checked and verified the result, wrote assignments and searched for offers for 17 to 35 s, and the live pass waited behind it; Vast's up latency reached 35.4 s. That had been found by review the same afternoon, and the fix, a live pass on its own thread with its own storage client, was committed at 15:38 UTC, before run 1. <!-- facts: p1.run0.share_up_vast, p1.run0.share_up_runpod, p1.run0.share_search_vast, p1.run0.share_search_runpod, p1.run0.share_ref, p1.run0.blackout_min_s, p1.run0.blackout_max_s, p1.run0v.up_max, p1.time.pass_fix -->

## Run 1: chain mode at D=52 {#p1-run1}

<!-- finding: Run 1 reached its goal in 139.7 minutes, 5.6% above the chain model for its own fleet (132.2 ± 15.8 minutes, 95%); each of its 1,024 swaps paid a round trip of 5.07 s, 62% of the run, and it searched 3.15 times the tries the law needs. -->

Run 1 started at 15:51 UTC on code that included the pass-thread fix, before the last reviews had returned (R-L11). It asked for 12 RTX 4080s; Vast listed only 2 to 5 eligible offers at any time and RunPod none, so it rented 11 and averaged 9.30 machines alive. Each searching machine ran at 2^28.52 tries/s, 0.3% under the probe, and the fleet at 2^31.65 tries/s on average. It solved all 1,024 groups in 139.7 minutes for $5.83 of its $10 budget; `check_chain` re-derived every solution with no error. <!-- facts: p1.run1.start, p1.run1.machines_asked, p1.mid.offers_4080, p1.run1.machines_rented, p1.run1.alive_mean, p1.run1.card_rate_log2, p1.mid.run1_rate_vs_probe, p1.run1.agg_rate_log2, p1.run1.goal_min, p1.run1.spent, p1.run1.budget -->

The latency-bound model ([[sec:live-chain-model]]) explains the run. Fitting [[eq:live-interval]] to the 774 swaps after the first 600 s whose expected search was under 2 s gives a round trip R = 5.07 s (standard error 0.045 s). An independent estimate from the stale count alone, stale messages over the fleet's match rate summed over swaps, gives 5.15 s. With that R, the model for this fleet predicts 132.2 minutes, 86.5 of them round trips and 44.3 of them search; the run took 139.7, 0.93 standard deviations of the search part's randomness above the model. 954 of the 1,024 swaps were latency-bound: their expected search was shorter than R until about 64 groups remained. <!-- facts: p1.run1.R_fit_n, p1.run1.R_fit, p1.run1.R_fit_se, p1.run1.R_from_stale, p1.run1.model_min, p1.run1.round_trips_min, p1.run1.sum_ex_min, p1.run1.goal_min, p1.run1.model_z, p1.run1.latency_bound_swaps, p1.run1.crossover_open, p1.law.groups -->

<!-- figure: P1-F2 -->

The additive form of the model holds and the overlap form does not ([[fig:P1-F2]]). Where the expected search is short, the two cannot be told apart. Where it is 2 to 16 s (136 swaps), the observed mean interval is 6% to 21% above R + E[X], but in all three bins the time added beyond the search stays within the 95% range of a mean of exponential searches around R; the overlap model falls 34% to 40% below the observation, outside that range in every bin. The new value reaches the machines only after the round trip, so the next useful search cannot start earlier. <!-- facts: p1.run1.bins_mid_n, p1.run1.bins_mid_excess_lo, p1.run1.bins_mid_excess_hi, p1.run1.bins_mid_r_in_range, p1.run1.bins_mid_overlap_short_lo, p1.run1.bins_mid_overlap_short_hi -->

<!-- table: P1-T8 | Run 1: expected against observed. "Model, this fleet" uses the run's measured fleet rate and the R fitted on the run; projections are those written before the run. -->
| Quantity | Projected before the run | Model, this fleet | Observed | Basis of observed |
|---|---|---|---|---|
| Time to the last solution (min) | design 2.0–2.2 h; probe analysis 2.12–2.38 h (12 cards) | 132.2 (116.4–148.0) | 139.7 | measured |
| Round trip R (s) | 6–7 | – | 5.07 (fit); 5.15 (from stale) | derived |
| Tries searched ÷ the law's mean work | – | 2.95 | 3.15 (2^44.68 tries) | derived, 5% estimated |
| Messages | about 50,000 | 26,238 (tries × K / 2^D) | 26,544 (ratio 1.012, 0.999–1.024) | measured |
| Stale messages | almost all | 15,669 (R × the sum of λ over swaps) | 15,916 (ratio 1.016) | measured |
| Already solved | – | 9,545 (the rest) | 9,604 | measured |
| Spend ($) | design 7.2; probe analysis 8.1–9.0 | – | 5.83 (machine time 5.37) | derived |
<!-- source: run 1 live/log.jsonl and manifest.json; fleet rate and tries from facts/perf/data (run_summary.csv, fleet_per_minute.csv, attempts.csv); projections from the design spec section 2.5 and research/20-live-tasks/probe-analysis.md section 2. The ratio interval is a Poisson count interval only. -->
<!-- facts: p1.proj.run1_spec_h, p1.proj.run1_overlap_h, p1.proj.run1_additive_h, p1.run1.model_min, p1.run1.sd_search_min, p1.run1.goal_min, p1.proj.spec_rtt, p1.run1.R_fit, p1.run1.R_from_stale, p1.run1.work_model_over_ew, p1.run1.searched_over_ew, p1.run1.tries_searched_log2, p1.run1.tries_est_share, p1.proj.run1_spec_msgs, p1.run1.matches_expected, p1.run1.messages, p1.run1.matches_ratio, p1.run1.matches_ratio_lo, p1.run1.matches_ratio_hi, p1.run1.stale_pred, p1.run1.stale, p1.run1.stale_ratio, p1.run1.already_pred, p1.run1.already_solved, p1.proj.run1_spec_usd, p1.proj.run1_overlap_usd, p1.proj.run1_additive_usd, p1.run1.spent, p1.run1.machine_usd -->

Three numbers of the table carry the result. The messages follow the law of matches to 1.2%: a chain-mode task reports every match, so its messages count its tries. The stale messages follow R times the match rate to 1.6%, with R fitted on the intervals, not on the messages. And of the 3.15 × the law's mean work searched, the model attributes 1.95 to round trips, so about 62% of the run's tries were made under a value already replaced. The design's 50,000 messages assumed a faster card and a longer round trip. <!-- facts: p1.run1.matches_ratio, p1.run1.stale_ratio, p1.run1.searched_over_ew, p1.run1.stale_work_over_ew, p1.run1.stale_work_share, p1.proj.run1_spec_msgs -->

Run 1 also exposed a host clock 234 s behind real time (machine m07), harmless in chain mode, where matches carry a version number and not a time. In rotate mode it only changes when that machine switches value. <!-- facts: p1.mid.m07_offset_s -->

## Run 5: chain mode at D=56, cancelled {#p1-run5}

<!-- finding: Run 5 was cancelled by the owner after 40.0 minutes at 226 of 1,024 groups, when rotate mode became the proof of concept; its messages matched the law (649 against 644 expected) and its RTX 5080s ran 9.3% below the probe of the same card on RunPod. -->

Run 5 started at 16:06 UTC, 14 minutes into a healthy run 1 rather than the planned 30 (R-L13). Vast's RTX 4080s were held by run 1, so it ran on 12 RTX 5080s at a projected 6.6–7.8 h and $23–29 within a $35 budget (R-L12). Four of its machines took 584 to 764 s to become ready and one never did (a dead launch, destroyed at the 1,200 s allowance); its 13 rentals averaged 12.0 alive. Its fitted round trip was 5.9 to 6.4 s, about one second longer than run 1's, and one cheap host's state reads took 7.5 s at the median. <!-- facts: p1.run5.start, p1.ledger.rl13_min, p1.ledger.rl13_planned_min, p1.proj.run5_rl12_h, p1.proj.run5_rl12_usd, p1.run5.budget, p1.mid.run5_late_lo, p1.mid.run5_late_hi, p1.run5.dead_launches, p1.run5.machines_rented, p1.run5.alive_mean, p1.mid.R_run5_lo, p1.mid.R_run5_hi, p1.mid.run5_slow_worker_down -->

At about 16:45 UTC the owner chose rotate mode as the proof of concept ("use the rotating v as the POC and not the ones requires roundtrips"), and run 5 was cancelled at 16:46 UTC at 226 solutions, after 40.0 minutes and $2.57 ($2.03 of machine time). At D=56 the search is a large part of each swap, so the run also tested the additive model: the mid-run analysis found a mean interval of 9.4 s where the overlap model predicts 6.65 s. Its 649 messages against 644 expected from its tries (ratio 1.008, 0.932–1.088) match the law as run 1's did. Projected at its measured rate, chain mode would have taken about 8.5 h for the whole run. <!-- facts: p1.time.decide_norepeat, p1.run5.end, p1.run5.accepted, p1.run5.loop_min, p1.run5.spent, p1.run5.machine_usd, p1.mid.overlap_obs_run5, p1.mid.overlap_pred_run5, p1.run5.messages, p1.run5.matches_expected, p1.run5.matches_ratio, p1.run5.matches_ratio_lo, p1.run5.matches_ratio_hi, p1.proj.run5_midrun_h -->

The per-card rate is run 5's lasting result: 2^28.91 tries/s at the median machine (95% bootstrap interval over machines 2^28.87 to 2^28.95), 9.3% below the 2^29.06 the RunPod RTX 5080 gave in its probe, with hosts spread from −12% to +7% around the median. <!-- facts: p1.run5.vast_rate_log2, p1.run5.vast_rate_lo_log2, p1.run5.vast_rate_hi_log2, p1.mid.run5_rate_vs_probe, p1.run0.probe_runpod_log2, p1.mid.host_spread_lo, p1.mid.host_spread_hi -->

## Rotate mode at D=52 {#p1-rotate52}

<!-- finding: The three rotate D=52 runs followed the law: they reached 1,000 solved groups at 0.44 to 0.53 × the law's mean work against the law's 0.48, two finished inside the 5–95% time range the law gives for their fleets and the third (scale) below it, and all sent 1.02 to 1.03 messages per solution. -->

R0, a one-machine D=40 run at 16:54 UTC on the rotate code, reached its goal in 266 s from the loop's start against 176 s of search alone predicted, the difference being the machine's boot; it sent 73 messages for 64 solutions, 9 of them already solved. R0b repeated it at 17:54 UTC on the combined code with the eo multiplication: the rate while searching rose from 2^28.78 to 2^29.24 tries/s (+37%) on the same card model. <!-- facts: p1.r0.start, p1.r0.loop_to_last_s, p1.proj.r0_search_s, p1.r0.messages, p1.r0.accepted, p1.r0.already_solved, p1.r0b.start, p1.r0.rate_log2, p1.r0b.rate_log2, p1.r0b.gain -->

R1, the rotate counterpart of run 1, started at 17:00 UTC with 14 RTX 5080s asked (12 plus about 15% for slow boots). Run 3 started at 17:28 UTC with 30 asked across Vast, RunPod and Salad at batch priority, to measure scaling; it never had more than 20 live, because a fixed fleet was silently capped at the default maximum of 20 machines ([[sec:p1-failures]]). The scale run started at 18:09 UTC with 32 Salad machines on the code that fixed the cap; Salad offered 4 machines per search and searched about every 2 minutes, so renting all 32 took 14.5 minutes. <!-- facts: p1.r1.start, p1.r1.machines_asked, p1.ledger.r1_asked_note, p1.run3.start, p1.run3.machines_asked, p1.run3.alive_peak, p1.d56.cap20, p1.scale.start, p1.scale.machines_asked, p1.salad.offers_per_search, p1.salad.search_every_min, p1.salad.ramp_min -->

<!-- figure: P1-F4 -->

<!-- table: P1-T9 | Rotate-mode runs that reached the goal: expected against observed. The law's mean work is 2^43.02 tries at D=52 and 2^47.02 at D=56; the work rows use tries searched, the only basis for the D=52 runs (P1-D56's calibrated work, 1.44 × at the 97th percentile, is in [[tab:P1-T10]]); the law's time range is when the fleet's own cumulative tries reached the 5th and 95th percentiles of the tries needed. -->
| Quantity | R1 | run 3 | scale | P1-D56 |
|---|---:|---:|---:|---:|
| Machines asked / rented / mean alive | 14 / 15 / 14.0 | 30 / 21 / 19.9 | 32 / 32 / 16.3 | 26 / 21 / 19.9 |
| Fleet rate, mean over the run (2^x tries/s) | 32.22 | 32.89 | 32.68 | 33.40 |
| Tries searched at 1,000 solved ÷ the law's mean work; law 0.48 | 0.49 | 0.53 | 0.44 | 0.48 |
| Tries searched ÷ the law's mean work | 0.88 | 1.14 | 0.73 | 1.49 |
| Law's quantile of the tries searched | 0.27 | 0.81 | 0.022 | 0.981 |
| Estimated share of the tries | 30% | 62% | 100% | 4% |
| Time to the last solution, observed (min) | 26.1 | 21.4 | 15.8 | 312.6 |
| Law, this fleet: mean (min) | 30.6 | 18.9 | 21.5 | 210.3 |
| Law, this fleet: 5–95% (min) | 23.1–40.8 | 15.3–25.8 | 16.7–28.6 | 161.4–281.1 |
| Projection before the run (min) | 30.6 (27.0–40.8) | 18.6 (13.8–26.4) | not recorded | 174 |
| Messages per solution | 1.03 | 1.03 | 1.02 | 1.00 |
| Already solved, observed / expected (w = 5 s) | 32 / 23 | 35 / 37 | 18 / 32 | 2 / 3.3 |
| Spend / budget ($) | 2.27 / 5 | 2.97 / 8 | 3.29 / 8 | 24.55 / 25 |
<!-- source: each run's live/log.jsonl, fleet_spec.json, fleet_state.json and manifest.json; facts/perf/data/run_summary.csv, solve_times.csv and run_expected_time.csv (extrapolated at the last 30 minutes' rate where the run ended first); projections from research/20-live-tasks/run1-run5-midrun.md section 6b (12 and 30 cards) and ledger ruling R-L20. -->
<!-- facts: p1.law.ew_d52_log2, p1.law.ew_d56_log2, en.prior.P1.w_over_ew, en.prior.P1.pct, p1.r1.machines_asked, p1.r1.machines_rented, p1.r1.alive_mean, p1.run3.machines_asked, p1.run3.machines_rented, p1.run3.alive_mean, p1.scale.machines_asked, p1.scale.machines_rented, p1.scale.alive_mean, p1.d56.machines_asked, p1.d56.machines_rented, p1.d56.alive_mean, p1.r1.agg_rate_log2, p1.run3.agg_rate_log2, p1.scale.agg_rate_log2, p1.d56.agg_rate_log2, p1.law.x_for_1000, p1.r1.x_at_1000, p1.run3.x_at_1000, p1.scale.x_at_1000, p1.d56.x_at_1000, p1.r1.searched_over_ew, p1.run3.searched_over_ew, p1.scale.searched_over_ew, p1.d56.searched_over_ew, p1.r1.pow_cdf, p1.run3.pow_cdf, p1.scale.pow_cdf, p1.d56.pow_cdf, p1.r1.tries_est_share, p1.run3.tries_est_share, p1.scale.tries_est_share, p1.d56.tries_est_share, p1.r1.goal_min, p1.run3.goal_min, p1.scale.goal_min, p1.d56.goal_min, p1.r1.exp_mean_min, p1.run3.exp_mean_min, p1.scale.exp_mean_min, p1.d56.exp_mean_min, p1.r1.exp_p05_min, p1.r1.exp_p95_min, p1.run3.exp_p05_min, p1.run3.exp_p95_min, p1.scale.exp_p05_min, p1.scale.exp_p95_min, p1.d56.exp_p05_min, p1.d56.exp_p95_min, p1.proj.r1_mid_h, p1.proj.r1_lo_h, p1.proj.r1_hi_h, p1.proj.run3_mid_h, p1.proj.run3_lo_h, p1.proj.run3_hi_h, p1.proj.scale_h, p1.proj.d56_rl20_h, p1.r1.msgs_per_solution, p1.run3.msgs_per_solution, p1.scale.msgs_per_solution, p1.d56.msgs_per_solution, p1.r1.already_solved, p1.run3.already_solved, p1.scale.already_solved, p1.d56.already_solved, p1.r1.race_expected, p1.run3.race_expected, p1.scale.race_expected, p1.d56.race_expected, p1.race.w_s, p1.r1.spent, p1.r1.budget, p1.run3.spent, p1.run3.budget, p1.scale.spent, p1.scale.budget, p1.d56.spent, p1.d56.budget -->

The rotate runs' solved-group curves follow the law's curve throughout most of each run ([[fig:P1-F4]]). Chain run 1's lies far to the right of it from the first groups: it had searched 0.90 × the law's mean work at 512 solved groups, where the law needs 0.086, because most of its tries were made under a value already replaced. The scale run's tries are entirely estimated, from the rate of P1-D56's Salad machines on the same card and kernel, so its low position (2nd percentile of the law) may be partly a rate estimate that is too low; its time to the goal, which needs no estimate, was also below the law's 5–95% range for its fleet. Run 3 searched 1.14 × the law's mean work, R1 0.88: ordinary draws from a law whose run-to-run spread is 18.4%. <!-- facts: p1.run1.x_at_512, p1.law.x_for_512, p1.scale.pow_cdf, p1.scale.goal_min, p1.scale.exp_p05_min, p1.run3.searched_over_ew, p1.r1.searched_over_ew, p1.law.cv -->

Short runs are bound by boot, not by search. Boot took 18% to 20% of the machine-hours of R1, run 3 and scale, against 1.1% in P1-D56; machines that boot late contribute nothing, and a dead launch was billed for its whole 1,200 s boot allowance ($0.08 each in R1 and run 3). The analysis before R1 therefore recommended renting 15–20% more machines than wanted and a shorter boot allowance; R1 applied the first. <!-- facts: p1.r1.boot_share, p1.run3.boot_share, p1.scale.boot_share, p1.d56.boot_share, p1.cfg.boot_allowance_s, p1.r1.dead_launch_usd, p1.run3.dead_launch_usd, p1.mid.over_rent, p1.ledger.r1_asked_note -->

## Kernel probes: mont32 to eo {#p1-kernel}

<!-- finding: The eo multiplication was 28% faster than mont32 on an RTX 5080 probe and 42% faster on an RTX 4080, and 37% faster in a live RTX 5080 task; it became the kernel of P1-D56 and of the scale run. -->

Five static probe runs between 17:00 and 17:48 UTC (kernel probes 1 to 4 and one fix-round probe, one Vast machine each) timed the multiplication kernels on the same box: mont32, the kernel of every earlier run; r28, a product on 28-bit limbs; and eo, which keeps the 32-bit arithmetic but pairs the carry chains so that registers need no re-alignment. On the full try eo was 28% faster than mont32 on the RTX 5080 and 42% faster on the RTX 4080 (measured, one box each); r28 gave no useful gain and was dropped. Every probe passed the GPU-against-CPU checks, including the edge-value self-test and sampled-state checks added in the fix round. eo became the default; in R0b's task the RTX 5080 ran at 2^29.24 tries/s against R0's 2^28.78 on mont32, 37% faster. Paired gains on more boxes, measured in phase 2, are in [[tab:P2-T5]]. <!-- facts: p1.kernel.eo_5080, p1.kernel.eo_4080, p1.r0.rate_log2, p1.r0b.rate_log2, p1.r0b.gain -->

## The D=56 rotate run, P1-D56 {#p1-d56}

<!-- finding: P1-D56 solved all 1,024 groups at D=56 in 312.6 minutes for $24.55 of its $25 budget; it tracked the law to 1,021 groups at 183.7 minutes, then needed 128.9 minutes for the last three against 59.6 expected, ending at the 97th percentile of the law for its fleet. -->

P1-D56 started at 18:00 UTC on code 4fbe914 with the eo multiplication, 26 machines asked across Vast, RunPod and Salad at batch priority (R-L20): waiting about an hour for the cap fix would have ended it later. The cap held it at 20 machines; it rented 21 over the run (16 Vast, 5 Salad, none on RunPod), one of them a dead launch, and averaged 19.9 alive. Its 300 tasks of 2^40 tries ran at 2^29.18 tries/s per Salad RTX 5080 (95% bootstrap interval over machines 2^29.08–2^29.26) and 2^29.08 per Vast RTX 5080 (2^29.05–2^29.23), and the fleet averaged 2^33.40 tries/s. <!-- facts: p1.d56.start, p1.d56.commit, p1.d56.machines_asked, p1.ledger.rl20_wait_h, p1.d56.cap20, p1.d56.machines_rented, p1.d56.rented_vast, p1.d56.rented_salad, p1.d56.rented_runpod, p1.d56.dead_launches, p1.d56.alive_mean, p1.d56.tasks, p1.d56.work_log2, p1.d56.salad_rate_log2, p1.d56.salad_rate_lo_log2, p1.d56.salad_rate_hi_log2, p1.d56.vast_rate_log2, p1.d56.vast_rate_lo_log2, p1.d56.vast_rate_hi_log2, p1.d56.agg_rate_log2 -->

<!-- figure: P1-F3 -->

The run kept pace with the law for 1,021 groups ([[fig:P1-F3]]): it reached 1,000 solved at 0.48 × the law's mean work, as the law expects, and 1,021 at 183.7 minutes, when the law expected 1,022.6 for the tries searched by then. The last three groups (121, 619 and 810, of 3,551, 3,327 and 3,351 keys) then took 128.9 minutes. At the end-phase fleet rate of 2^33.34 tries/s the law expects 59.6 minutes for three such groups; the last group alone took 117.4 minutes against 32.8 expected (probability 0.028 of a wait at least that long). In all, calibrated, the run needed 1.44 × the law's mean work, the law's 97th percentile ([[tab:P1-T10]] gives the other bases). <!-- facts: p1.d56.x_at_1000, p1.law.x_for_1000, p1.d56.t1021_min, p1.d56.exp_at_1021, p1.d56.open3_groups, p1.d56.open3_keys, cmp.src.p1.d56_open3_keys, p1.d56.last3_min, p1.d56.last30_rate_g_log2, p1.d56.last3_exp_min, p1.d56.last_group_min, p1.d56.last_group_exp_min, p1.d56.last_group_p, en.prior.P1.w_over_ew, en.prior.P1.pct -->

<!-- table: P1-T10 | P1-D56: expected against observed. -->
| Quantity | Expected or projected | Observed | Basis |
|---|---|---|---|
| Time to the last solution (min) | projection 174 (R-L20, about 22 machines); law for this fleet 210.3 (161.4–281.1); simulation with ramp 217.7 (167.2–290.8) | 312.6, the 97.3rd percentile of the simulation | measured; expected estimated |
| Work ÷ the law's mean work | 1 (5–95%: 0.763–1.344) | 1.438 calibrated, the 97th percentile; 1.429 on verified tries alone, a lower bound | derived |
| Last 24 groups, from the 1,000th solution (min) | 110.0 (90th percentile 160.3) | 208.3 (probability 0.023) | estimated |
| Matches found by verified tasks, observed / expected | 1 | 0.957 (0.900–1.018), n = 1,025 | derived |
| Solutions per unit of expected matches from all tries | 1 | 0.952 (0.895–1.012) | estimated |
| Already-solved messages | 3.3 (w = 5 s) | 2 of 1,026 | measured |
| Spend ($) | 20.9 at 12 cards; 21.5 at 24 cards | 24.55 (machine time 23.50) of 25 | derived |
| Visible matches lost to the rerun bug | 0 | 9, none on the last group, cost 0 s | measured |
<!-- source: rotate-run/runs/20261221-175959-dcc264 (live/log.jsonl, manifest.json); facts/stats/claims.csv (L1-P1, E5-P1, E10-P1, H2-P1-5080, H4-P1, B1-P1, B2-P1) and facts/stats/data/luck_runtime_quantiles.csv; facts/perf/data/run_expected_time.csv; projections from the ledger (R-L20) and research/20-live-tasks/run1-run5-midrun.md section 6b. -->
<!-- facts: p1.d56.goal_min, p1.proj.d56_rl20_h, p1.ledger.rl20_cards, p1.d56.exp_mean_min, p1.d56.exp_p05_min, p1.d56.exp_p95_min, p1.d56.stats_expected_min, p1.d56.stats_q05_min, p1.d56.stats_q95_min, p1.d56.stats_percentile, p1.law.q05, p1.law.q95, p1.d56.verified_over_ew, p1.d56.stats_eff_tries, en.prior.P1.w_over_ew, en.prior.P1.pct, p1.d56.after1000_exp_min, p1.d56.after1000_p90_min, p1.d56.after1000_min, p1.d56.after1000_p, p1.d56.detect_ratio, p1.d56.detect_lo, p1.d56.detect_hi, p1.d56.detect_n, p1.d56.solve_ratio, p1.d56.solve_lo, p1.d56.solve_hi, p1.d56.race_expected, p1.d56.already_solved, p1.d56.messages, p1.proj.d56_x12_usd, p1.proj.d56_x24_usd, p1.d56.spent, p1.d56.machine_usd, p1.d56.budget, p1.d56.lost_hits, p1.d56.lost_hits_cost_s -->

The slowness sits in the end phase and nowhere else that was measured. Matches found by verified tasks agree with the law to within their interval; the fleet stayed near 20 machines searching until the budget let four go in the last ten minutes, and every one of the 16 attempts still running at the goal had reported within its last two minutes; and the nine matches lost to the rerun bug fell on groups other than the last one. At the time the slow ending was read as a slow draw; three of the four D=56 runs of phases 1 and 2 ended this slowly, and the pre-registered investigation of that pattern is [[sec:en]]. <!-- facts: p1.d56.detect_ratio, p1.d56.cap20, p1.d56.slices_machines, p1.d56.heard_at_goal, p1.d56.lost_hits, p1.campaign.slow_d56 -->

The budget nearly ran out. From 23:03 UTC the loop could no longer extend four machines' paid slices and let them go; the last solution came at 23:12 UTC with $0.45 of the $25 left. The run's loop also retried 128 outbox reads that timed out, none losing a message, and left Salad offers out three times when the watcher's Salad listing failed briefly, as designed. <!-- facts: p1.d56.slices_from, p1.d56.slices_machines, p1.d56.last_solution_utc, p1.money.d56_left, p1.d56.budget, p1.d56.outbox_retries, p1.d56.salad_listing_failures -->

## Chain against rotate {#p1-chain-vs-rotate}

<!-- finding: On the same D=52 problem rotate mode finished 5.3 to 8.8 times sooner than chain mode, for 39% to 56% of the money, with 25 times fewer messages per solution; most of the gain is the tries chain mode wasted, the rest more machines and a faster card. -->

<!-- table: P1-T11 | Chain mode against rotate mode on the D=52 problem (1,024 groups, the same key table). Tries in units of the law's mean work, 2^43.02 tries. -->
| Quantity | run 1 (chain) | R1 (rotate) | run 3 (rotate) | scale (rotate) |
|---|---:|---:|---:|---:|
| Card, multiply | RTX 4080, mont32 | RTX 5080, mont32 | RTX 5080, mont32 | RTX 5080, eo |
| Machines, mean alive | 9.3 | 14.0 | 19.9 | 16.3 |
| Fleet rate (2^x tries/s) | 31.65 | 32.22 | 32.89 | 32.68 |
| Time to the last solution (min) | 139.7 | 26.1 | 21.4 | 15.8 |
| Run 1's time over this run's | 1 | 5.3 | 6.5 | 8.8 |
| Tries searched ÷ the law's mean work | 3.15 | 0.88 | 1.14 | 0.73 |
| Messages per solution | 25.9 | 1.03 | 1.03 | 1.02 |
| Spend, lab accounting ($) | 5.83 | 2.27 | 2.97 | 3.29 |
| Spend over run 1's | 1 | 0.39 | 0.51 | 0.56 |
<!-- source: each run's live/log.jsonl and manifest.json; facts/perf/data/run_summary.csv. -->
<!-- facts: p1.law.ew_d52_log2, p1.run1.alive_mean, p1.r1.alive_mean, p1.run3.alive_mean, p1.scale.alive_mean, p1.run1.agg_rate_log2, p1.r1.agg_rate_log2, p1.run3.agg_rate_log2, p1.scale.agg_rate_log2, p1.run1.goal_min, p1.r1.goal_min, p1.run3.goal_min, p1.scale.goal_min, p1.speedup.run1_r1, p1.speedup.run1_run3, p1.speedup.run1_scale, p1.run1.searched_over_ew, p1.r1.searched_over_ew, p1.run3.searched_over_ew, p1.scale.searched_over_ew, p1.run1.msgs_per_solution, p1.r1.msgs_per_solution, p1.run3.msgs_per_solution, p1.scale.msgs_per_solution, p1.run1.spent, p1.r1.spent, p1.run3.spent, p1.scale.spent, p1.speedup.money_r1_share, p1.speedup.money_run3_share, p1.speedup.money_scale_share -->

The comparison is not like for like: R1 used a different card and more machines than run 1. The audit's decomposition of the 5.35-fold run-time ratio between run 1 and R1 assigns most of it to tries: run 1 searched 3.59 times R1's tries, 76% of the logarithm of the ratio; the larger fleet accounts for 24%, the change of card for 12%, and a smaller searching share of R1's rented time takes back 13%. The tries ratio itself contains luck, since R1 needed only 0.88 × the law's mean work; against the law's mean, chain mode's waste is the 3.15 × of [[tab:P1-T8]], and the chain model attributes 1.95 of it to round trips. <!-- facts: p1.attr.run1_r1_total, p1.attr.run1_r1_tries, p1.attr.run1_r1_tries_pct, p1.attr.run1_r1_machines_pct, p1.attr.run1_r1_mix_pct, p1.attr.run1_r1_searching_pct, p1.r1.searched_over_ew, p1.run1.searched_over_ew, p1.run1.stale_work_over_ew -->

The messages tell the same story per run ([[tab:P1-T16]]). In chain mode every match is a message, so chain run 1 sent 25.9 messages per solution, 15,916 of them stale; the rotate D=52 runs sent 1.02 to 1.03, with no stale messages, by construction, and 18 to 35 already-solved races; P1-D56 sent 1.00. Run 5, cancelled at 226 solutions, sent 2.87, since at D=56 the search is long against the round trip. No run had an invalid or duplicate message. <!-- facts: p1.run1.msgs_per_solution, p1.run1.stale, p1.scale.msgs_per_solution, p1.r1.msgs_per_solution, p1.run3.msgs_per_solution, p1.d56.msgs_per_solution, p1.scale.already_solved, p1.run3.already_solved, p1.run5.accepted, p1.run5.msgs_per_solution -->

<!-- table: P1-T16 | Referee verdicts per phase-1 live run, in time order: accepted (one per solved group), stale (found under a value already replaced; chain mode only) and already solved (a match on a group solved before it arrived). Run 5 was cancelled at 226 of 1,024 groups. -->
| Run | Mode | D | Groups | Accepted | Stale | Already solved | Messages per accepted solution |
|---|---|---:|---:|---:|---:|---:|---:|
| run 0 (Vast) | chain | 40 | 64 | 64 | 610 | 232 | 14.16 |
| run 0 (RunPod) | chain | 40 | 64 | 64 | 751 | 256 | 16.73 |
| run 1 | chain | 52 | 1,024 | 1,024 | 15,916 | 9,604 | 25.92 |
| run 5 | chain | 56 | 1,024 | 226 | 397 | 26 | 2.87 |
| Salad fix check | chain | 40 | 64 | 64 | 518 | 335 | 14.33 |
| R0 | rotate | 40 | 64 | 64 | 0 | 9 | 1.14 |
| R1 | rotate | 52 | 1,024 | 1,024 | 0 | 32 | 1.03 |
| run 3 | rotate | 52 | 1,024 | 1,024 | 0 | 35 | 1.03 |
| R0b | rotate | 40 | 64 | 64 | 0 | 15 | 1.23 |
| P1-D56 | rotate | 56 | 1,024 | 1,024 | 0 | 2 | 1.00 |
| scale | rotate | 52 | 1,024 | 1,024 | 0 | 18 | 1.02 |
<!-- source: call lines of each run's live/log.jsonl (data/p1.json p1_verdicts and p1_params). -->

## Completion time against projections {#p1-time}

<!-- finding: Projections written before each run were within 15% of the observed time for the three D=52 runs that had one, but the D=56 projection of about 2.9 hours missed by a factor of 1.8: the law for the fleet that ran expected 210 minutes, and the run took 313. -->

For run 1 the probe analysis, at the probe's rate and 12 cards, projected 2.12 h (overlap model) to 2.38 h (additive model); the run took 139.7 minutes, 3.5% above the midpoint, with fewer cards and a shorter round trip than assumed offsetting each other. For R1 and run 3 the mid-run analysis projected 0.51 h and 0.31 h (made for 12 and 30 cards); the runs took 15% less and 15% more. No time was projected for the scale run. For P1-D56, ruling R-L20 projected about 2.9 h with about 22 machines; the run took 312.6 minutes. Two things separate them: the cap allowed 20 machines, so the law for the fleet that actually ran expected 210.3 minutes; and the run then needed 1.44 × the law's mean work instead of 1 (its 97th percentile) and took 1.49 times that expectation. [[tab:P1-T8]], [[tab:P1-T9]] and [[tab:P1-T10]] give each run's projection, the law's range for its fleet and the observed time. <!-- facts: p1.proj.run1_overlap_h, p1.proj.run1_additive_h, p1.run1.goal_min, p1.proj.run1_vs_obs, p1.proj.r1_mid_h, p1.proj.run3_mid_h, p1.proj.r1_vs_obs, p1.proj.run3_vs_obs, p1.proj.scale_h, p1.proj.d56_rl20_h, p1.ledger.rl20_cards, p1.d56.cap20, p1.d56.goal_min, en.prior.P1.w_over_ew, en.prior.P1.pct, p1.d56.exp_mean_min, p1.d56.obs_over_law -->

The reports' own "search-alone prediction" understated every rotate run by 7.7%: it took every group to have the mean size, whereas the smaller groups are the ones left at the end. R1's 1,756 s becomes 1,902 s and P1-D56's 11,217 s becomes 12,152 s at the same fleet rates. <!-- facts: p1.law.harmonic_bias, p1.proj.r1_search_s, p1.proj.r1_search_corr_s, p1.proj.d56_search_s, p1.proj.d56_search_corr_s -->

## Live-path latency {#p1-latency}

<!-- finding: From 1 to 32 machines both live paths stayed near 2 s at the median (up 1.5–2.6 s, down 1.7–3.2 s), and the loop's live pass took 0.6 s at 11–21 machines and 1.4 s at 32, as the design expected (0.6 s at 12 and 1.5 s at 30). -->

In the runs after the pass-thread fix the up path's median was 1.5 to 2.6 s and its 90th percentile 2.4 to 4.2 s; the down path's median was 1.7 to 3.2 s and its 90th percentile 2.2 to 4.4 s ([[tab:P1-T17]]). The loop's live pass, the time to read every outbox in flight and call the referee, had a median of 0.58 s in run 1 and R1, 0.64 s in run 3 and P1-D56, and 1.40 s with the scale run's 32 machines, against the design's 0.6 s at 12 machines and 1.5 s at 30. At 32 machines the pass uses most of its 2 s period; the review had put its capacity at about 40 machines in flight. <!-- facts: p1.saladfix.up_med, p1.run3.up_med, p1.saladfix.up_p90, p1.d56.up_p90, p1.scale.down_med, p1.r0.down_med, p1.run3.down_p90, p1.run5.down_p90, p1.run1.pass_med, p1.r1.pass_med, p1.run3.pass_med, p1.d56.pass_med, p1.scale.pass_med, p1.proj.spec_pass12, p1.proj.spec_pass30, p1.ledger.pass_capacity -->

The run before the fix shows what the fix removed: in run 0 on Vast the up path's maximum was 35.4 s, against 25.6 s in run 1 and at most 11.4 s in the rotate runs. In P1-D56 the medians did not differ by provider (up 2.44 s Vast, 2.58 s Salad). The up latency the lab records starts at the worker's read of a line; the time from the match to that read, 0.42 to 1.10 s at the median in run 0, comes on top. <!-- facts: p1.run0v.up_max, p1.run1.up_max, p1.run3.up_max, p1.up.d56_vast_salad, p1.run0.b1_runpod, p1.run0.b1_vast -->

<!-- table: P1-T17 | Live-path latency per phase-1 live run, in time order. Up: the worker's read of a message line to the referee's commit, one value per message; down: the publish of a version to the worker writing it, one value per machine and version. Quantiles by linear interpolation; machines are those rented. -->
| Run | Machines | Up, median (s) | Up, 10th–90th (s) | Up, n | Down, median (s) | Down, 10th–90th (s) | Down, n | Worst up (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| run 0 (Vast) | 1 | 2.60 | 1.53–4.23 | 906 | 2.45 | 1.54–3.45 | 61 | 35.4 |
| run 0 (RunPod) | 1 | 2.03 | 1.13–3.52 | 1,071 | 2.36 | 1.40–3.14 | 62 | 8.3 |
| run 1 | 11 | 2.08 | 1.11–3.13 | 26,544 | 2.04 | 1.58–2.98 | 8,870 | 25.6 |
| run 5 | 13 | 2.31 | 1.23–3.73 | 649 | 2.67 | 1.82–4.35 | 2,310 | 20.5 |
| Salad fix check | 1 | 1.54 | 0.77–2.35 | 917 | 2.95 | 1.78–3.29 | 62 | 5.6 |
| R0 | 1 | 2.04 | 0.94–2.70 | 73 | 3.21 | 3.06–3.36 | 27 | 5.3 |
| R1 | 15 | 2.39 | 1.39–3.66 | 1,056 | 2.06 | 1.41–2.98 | 3,153 | 9.8 |
| run 3 | 21 | 2.56 | 1.55–3.57 | 1,059 | 1.81 | 0.97–2.15 | 3,498 | 11.4 |
| R0b | 1 | 2.39 | 1.30–2.94 | 79 | 1.98 | 1.74–3.25 | 20 | 3.4 |
| P1-D56 | 21 | 2.48 | 1.37–4.24 | 1,026 | 2.03 | 1.54–3.17 | 13,741 | 10.4 |
| scale | 32 | 2.37 | 1.44–3.11 | 1,042 | 1.74 | 1.01–2.50 | 3,058 | 7.6 |
<!-- source: each run's live/log.jsonl (data/p1.json p1_latency). -->

## Correctness {#p1-checks}

<!-- finding: No accepted solution was wrong: check_chain re-derived all 1,024 solutions of every 1,024-group phase-1 run with no error, the referee judged no message invalid or duplicate, and no verified task failed. -->

The referee recomputed every claim and judged none invalid and none duplicate in any phase-1 live run. `check_chain`, re-run by the audit, re-derived every accepted solution with no error on the five 1,024-group runs that reached the goal (and on the 28 live runs of phases 1 and 2 in all). The verifier passed every task it checked: 97 in run 1, 186 in P1-D56. The GPU matched the CPU reference in every probe comparison (309 over the campaign, on ten card models). <!-- facts: p1.run1.invalid, p1.run1.duplicate, p1.d56.invalid, p1.check.v05, p1.check.check_chain_runs, p1.run1.tasks_verified, p1.d56.tasks_verified, p1.check.gpu_cpu, p1.check.card_models -->

Two limits apply. The GPU-to-CPU comparison used a small table at D=16, never the table of 4,194,813 keys the runs used. And in the scale run the goal came before any task finished, so the verifier checked nothing there; its correctness rests on the referee's recomputation and `check_chain`. <!-- facts: p1.law.keys, p1.scale.tasks_verified -->

## What failed and how it was fixed {#p1-failures}

<!-- finding: Every defect that running on real machines exposed in phase 1 was fixed and reviewed before the next run that depended on it; none produced a wrong accepted solution, and the costliest, the fixed-fleet cap, held two runs at 20 machines. -->

<!-- table: P1-T12 | Defects found in phase 1, in the order they showed. Fixed means committed and reviewed; times UTC. -->
| Defect | How it showed | Cost | Fix |
|---|---|---|---|
| The probe drew random numbers with a library the CUDA base image lacks | probe 1: checks 2 and 3 crashed | part of a $0.06 probe | no random-number library on the card (628750d) |
| `check_chain` read the wrong key of the state file | first run of `check_chain` on run 0's files | none | 5c9c165 |
| Live passes waited behind the loop's tick work | review, then run 0: up latency up to 35.4 s, 4.6–7.4% of run time | a few % of run 0 | live pass on its own thread with its own storage client (948c191, 15:38) |
| The whole live log was re-uploaded every tick | review | none (fixed before long runs) | append-only chunks |
| A goal reached in the middle of a tick was applied a tick late | review | cents per incident | fe42840 |
| Salad's boot could not fetch its script on the CUDA base image (no curl, wget or python3) | Salad re-check run: booting for 18.6 minutes | $0.13; Salad absent from runs 1 and 5 | install python3 when no fetcher exists (d601fce, 16:21; f95bcf3) |
| A fixed fleet was capped at the optimise-mode default of 20 machines | run 3 (30 asked) and P1-D56 (26 asked) never exceeded 20 live | smaller fleets in two runs | cap = the larger of the two settings (24d9a86, 18:06) |
| Salad offered 4 machines per search, one search about every 2 minutes | scale run: 14.5 minutes to rent 32 | ramp time in every Salad run of phase 1 | in phase 2: half of Salad's availability estimate per search, up to 32 |
| Workers restarted mid-task renumbered their messages and the loop skipped them | found in phase 2 | 9 visible matches in P1-D56, 0 s of run time | in phase 2: identity includes a digest of the payload |
<!-- source: facts/build/findings.md sections 1, 3 and 4; the ledger; research/20-live-tasks/phase1-report.md (bugs). -->
<!-- facts: p1.run0v.up_max, p1.run0.blackout_runpod_pct, p1.run0.blackout_vast_pct, p1.time.pass_fix, p1.recheck.min, p1.recheck.spent, p1.time.salad_fix, p1.run3.machines_asked, p1.d56.machines_asked, p1.d56.cap20, p1.time.cap_fix, p1.salad.offers_per_search, p1.salad.ramp_min, p1.scale.machines_asked, p1.d56.lost_hits, p1.d56.lost_hits_cost_s, p1.probe1.spent -->

The final review of the branch added per-provider and per-machine latency tables to the report tool, refused a restart when the referee file had changed or the live files were gone, and lowered the verifier's cap on matches per task. The rotate review fixed the order in which the referee breaks a tie between two claims on one group. Supply, not code, limited three runs: Vast listed 2 to 5 RTX 4080s, RunPod had no RTX 4080 and few RTX 5080s at $0.38–0.39/h, and Salad's RTX 4080 batch class was empty. <!-- facts: p1.mid.offers_4080, p1.runpod.price_5080 -->

## Costs {#p1-costs}

<!-- finding: Phase 1's runs cost $42.46 of its $100 cap in the lab's accounting: $24.55 for P1-D56, $8.53 for the three rotate D=52 runs, $8.40 for the two chain runs and $0.98 for everything else; $6.86 of it is assumed billing tails. The fleet watcher droplet adds $0.12. -->

<!-- table: P1-T13 | Phase-1 spend by workstream, in USD. Machine time is billed $/h times rented time; tails are the lab's assumed billing after each delete (Salad 1,860 s, Vast 600 s, RunPod 300 s), not invoices. -->
| Workstream | The lab's accounting | Machine time | Salad tail | Vast and RunPod tails |
|---|---:|---:|---:|---:|
| P1-D56 | 24.55 | 23.50 | 0.39 | 0.67 |
| Rotate D=52 runs (R1, run 3, scale) | 8.53 | 4.31 | 2.87 | 1.35 |
| Chain runs (run 1; run 5, cancelled) | 8.40 | 7.41 | 0 | 0.99 |
| Probes, tiny live runs, Salad checks, kernel probes | 0.98 | 0.39 | 0.17 | 0.42 |
| Fleet watcher droplet (listed price × 13.3 h) | 0.12 | 0.12 | 0 | 0 |
| Phase 1, with the droplet | 42.58 | 35.72 | 3.42 | 3.44 |
<!-- source: facts/build/findings.md section 7 (re-derived from every run's fleet_state.json, equal to each manifest's spent_usd to the cent); re-added here from the manifests in build_p1.py. -->
<!-- facts: p1.cost.d56.accounted, p1.cost.d56.machine, p1.cost.d56.salad_tail, p1.cost.d56.other_tail, p1.cost.rot52.accounted, p1.cost.rot52.machine, p1.cost.rot52.salad_tail, p1.cost.rot52.other_tail, p1.cost.chain.accounted, p1.cost.chain.machine, p1.cost.chain.salad_tail, p1.cost.chain.other_tail, p1.cost.small.accounted, p1.cost.small.machine, p1.cost.small.salad_tail, p1.cost.small.other_tail, p1.cost.watcher.accounted, p1.cost.watcher.machine, p1.cost.total.accounted, p1.cost.total.machine, p1.cost.total.salad_tail, p1.cost.total.other_tail, p1.money.total_manifests, p1.cost.share_of_cap, p1.cost.other_total, p1.cost.tails_total -->

Every run stayed inside its budget. The budgets were set at about 1.4 times the expected spend, and the margin was used up only once: P1-D56, which needed 1.44 × the law's mean work, ended with $0.45 of its $25 ([[tab:P1-T18]]). Per try, P1-D56 was the cheapest run of the phase at $0.121 per 2^40 tries in machine time, and its cost while searching was $0.076 per 2^40 tries on a Salad RTX 5080 ($0.072–0.079) against $0.131 on Vast ($0.122–0.140). In the short Salad-heavy runs the assumed tail dominates: the scale run's cost per try in the lab's accounting is 4.1 times its machine-time cost, so whether Salad really bills 1,860 s after a delete decides most of what short Salad runs cost ([[tab:P1-T18]]). <!-- facts: p1.spec.budget_factor, p1.money.d56_left, en.prior.P1.w_over_ew, p1.d56.usd2p40_machine, p1.d56.salad_usd2p40_in_task, p1.d56.salad_usd2p40_in_task_lo, p1.d56.salad_usd2p40_in_task_hi, p1.d56.vast_usd2p40_in_task, p1.d56.vast_usd2p40_in_task_lo, p1.d56.vast_usd2p40_in_task_hi, p1.scale.usd2p40_accounted, p1.scale.usd2p40_machine, p1.scale.tail_factor, p1.tail.salad_s -->

<!-- table: P1-T18 | Money per main phase-1 run, in USD: the budget, the lab's accounting (billed $/h × rented time plus an assumed billing tail per machine, Vast 600 s, Salad 1,860 s), machine time alone, and both per 2^40 tries searched (tries partly estimated: R1 30%, run 3 62%, scale 100%). Run 5 was cancelled at 226 of 1,024 groups. P1-D56's machine cost per try is the first bar of [[fig:CMP-F4]]. -->
| Run | Budget | Spent, the lab's accounting | Machine time | $ per 2^40 tries, machine time | $ per 2^40 tries, the lab's accounting |
|---|---:|---:|---:|---:|---:|
| run 1 | 10 | 5.83 | 5.37 | 0.210 | 0.227 |
| run 5 | 35 | 2.57 | 2.03 | 0.202 | 0.256 |
| R1 | 5 | 2.27 | 1.63 | 0.229 | 0.317 |
| run 3 | 8 | 2.97 | 1.86 | 0.201 | 0.321 |
| P1-D56 | 25 | 24.55 | 23.50 | 0.121 | 0.127 |
| scale | 8 | 3.29 | 0.81 | 0.137 | 0.554 |
<!-- source: each run's fleet_spec.json and manifest.json; facts/perf/data/run_summary.csv (data/p1.json p1_spend and p1_usd_per_2p40). -->
<!-- facts: p1.*.budget, p1.*.spent, p1.*.machine_usd, p1.*.usd2p40_machine, p1.*.usd2p40_accounted, p1.r1.tries_est_share, p1.run3.tries_est_share, p1.scale.tries_est_share, p1.tail.salad_s -->

## Decisions and rulings {#p1-decisions}

<!-- finding: The decision that shaped the rest of the campaign was the owner's: at about 16:45 UTC rotate mode, with a value that never repeats, replaced chain mode as the proof of concept; the coordinator's rulings traded small, stated risks for wall-clock time. -->

Each ruling in the ledger names its reason and what it costs if wrong. [[tab:P1-T14]] lists those of phase 1 that changed a run, and the owner's decisions among them; rulings R-L1 to R-L3 and R-L6 organised the build (test fixtures, two parallel lanes, pipelined reviews) and changed no run.

<!-- table: P1-T14 | Decisions and rulings of phase 1 that changed a run, in ledger order. "Owner" marks the owner's own decisions; R-L marks the coordinator's rulings. -->
| Id | Decision | Reason | Cost if wrong |
|---|---|---|---|
| owner | "you can run multiple experiments in parallel" | shorten the waiting | – |
| R-L4 | run 0 on three providers at once; run 5 beside run 1 once run 1 is healthy | the owner's instruction | one wasted run's spend |
| R-L5 | run the GPU probe early, from a clean worktree | find GPU-only bugs hours earlier | at most $1 |
| R-L7 | RunPod's part of run 0 on an RTX 5080 | RunPod had no RTX 4080 | RunPod untested in a large live run |
| R-L8 | run 5 kept at D=56, budget raised to $45 | the owner-approved shape; the probe rate made the run longer | run 5 ends on its budget |
| R-L9 | run 0 launched before the loop's review returned | find live-path bugs on real machines in parallel | at most $3 and a rerun |
| R-L10 | Salad at low priority | its RTX 4080 batch class was empty | preemptions |
| R-L11 | run 1 launched on 948c191 with reviews pending | the open finding cost cents, at the end; saves about 1 h | run 1 not exactly the reviewed code |
| R-L12 | run 5 on 12 RTX 5080s, budget $35 | run 1 held Vast's few RTX 4080s; the RTX 5080 ran 1.43 times faster | run 5 measures the RTX 5080, not the RTX 4080 |
| R-L13 | run 5 started after 14 healthy minutes of run 1, not 30 | the live path was proven at scale | a late fault hits both runs |
| owner, ~16:30 | "lets not make the v as a chain but as a rotating list" | – | – |
| R-L14 | rotate as a new mode; chain stays the default | runs 1 and 5 must still verify from their parameters | one more parameter per run |
| R-L15 | epochs on each machine's own clock; solved set published to tasks | the referee has no clock, so it stays pure and replayable | the benchmark no longer measures reaction time |
| owner, ~16:45 | "i dont want v to be repeated"; "use the rotating v as the POC and not the ones requires roundtrips" | – | – |
| owner, 16:46 | run 5 cancelled at 226 groups | follows from the decision above | – |
| R-L16 | run 2 becomes R1 (rotate, beside run 1's chain); run 3 rotate for scaling; run 4 re-decided later | rotate is the proof of concept | – |
| R-L17 | run 1 left to finish as the chain baseline | the owner asked how much rotation helps | about $3 on a design the owner dropped |
| R-L18 | per-provider latency only in the report tool, not in `lab status` | the report is where runs are compared | no live per-provider view |
| R-L19 | run 3 on 30 RTX 5080s with Salad at batch priority, budget $8 | Salad batch was the cheapest | preempted Salad machines lose their task's tail |
| R-L20 | P1-D56 started at once on 4fbe914 with 26 asked, without the cap fix | waiting about 1 h for the fix would end later | about 0.5 h slower than a fixed fleet |
| R-L21 | scale run: 32 Salad RTX 5080s on the cap fix, budget $8, beside P1-D56 | validates the cap fix, Salad at scale and scaling against R1 and run 3 | $3–6 of Salad time |
| owner, ~18:15 | a second $100 budget, for phase 2 | – | – |
| owner, 18:30 | 12 hours unattended, no prompts | – | – |
| R-L22 | phase 2 starts at once, beside P1-D56; money kept per phase | the 12-hour deadline | phase-2 money spent about 3 h earlier |
<!-- source: ledger .superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md (live-tasks worktree), rulings R-L4 to R-L22 and the owner's messages quoted there; times from facts/build/timeline.csv. -->
<!-- facts: p1.ledger.rl5_usd, p1.ledger.rl9_usd, p1.ledger.rl11_h, p1.ledger.rl17_usd, p1.ledger.rl20_slower_h, p1.ledger.rl21_usd, p1.ledger.rl22_h, p1.ledger.unattended_h, p1.ledger.rl8_budget, p1.run5.budget, p1.ledger.rl12_rate_ratio, p1.ledger.rl13_min, p1.ledger.rl13_planned_min, p1.time.decide_rotate, p1.time.decide_norepeat, p1.run5.end, p1.run5.accepted, p1.run3.machines_asked, p1.run3.budget, p1.d56.machines_asked, p1.ledger.rl20_wait_h, p1.scale.machines_asked, p1.scale.budget, p1.time.budget2, p1.ledger.phase2_budget, p1.time.unattended, p1.time.phase2_start -->

## What changed going into phase 2 {#p1-next}

<!-- finding: Phase 2 started from rotate mode, the eo multiplication and the fixed-fleet cap fix, with the per-card rate, Salad's rent ramp, boot losses, the unmeasured Salad billing tail and the loop's pass time at large fleets identified as the next levers. -->

Phase 2 began at 18:35 UTC under its own $100 budget, while P1-D56 was still running. [[tab:P1-T15]] lists what phase 1 left it. <!-- facts: p1.time.phase2_start, p1.ledger.phase2_budget -->

<!-- table: P1-T15 | What phase 1 established, and what it set up for phase 2. -->
| Phase 1 established | Consequence for phase 2 |
|---|---|
| Chain mode measures round trips (R = 5.07 s per swap, 62% of run 1); rotate mode measures the fleet | every later run used rotate mode; reaction time is no longer a benchmark result |
| The law holds for rotate runs (P1-D56 detection ratio 0.957, 0.900–1.018) | run time and cost follow from tries per second and price per try |
| Per-card rate is the lever: eo raised the RTX 5080 from 2^28.78 to 2^29.24 tries/s | phase 2's kernel work (shoup, key-lookup schedules) and hardware probes |
| Salad batch is the cheapest per try, but rents 4 machines per search | phase 2's Salad ramp fix and multi-card fleets |
| Boot is 18–20% of short runs' machine-hours; a dead launch costs its whole 1,200 s allowance | Vast bid and unverified-host options, the slow-host memo |
| The Salad billing tail (1,860 s) is assumed, and is most of what a short Salad run costs in the lab's accounting | an open question for the owner (Salad's billing records) |
| The live pass took 1.4 s at 32 machines of its 2 s period | measured again on the larger phase-2 fleets |
| P1-D56 ended at the 97th percentile, slowly in its last groups | the slow-endings investigation |
<!-- source: this section; the phase 2 plan (research/20-live-tasks/phase2-plan.md). -->
<!-- facts: p1.run1.R_fit, p1.run1.rt_share, p1.d56.detect_ratio, p1.d56.detect_lo, p1.d56.detect_hi, p1.r0.rate_log2, p1.r0b.rate_log2, p1.salad.offers_per_search, p1.r1.boot_share, p1.scale.boot_share, p1.tail.salad_s, p1.cfg.boot_allowance_s, p1.scale.pass_med, p1.cfg.pass_s, p1.d56.stats_percentile -->

## Conclusion {#p1-conclusion}

Phase 1 settled two things. Live tasks work on rented machines: every run allowed to finish reached its goal, every accepted solution was re-derived and no message was judged invalid. Chain mode times the channel rather than the fleet: a 5.07 s round trip per solution took 62% of run 1, which searched 3.15 × the law's mean work where the rotate runs searched 0.73 to 1.14 ×. Every later run therefore used rotate mode, which solved the same D=52 problem 5.3 to 8.8 times sooner, most of it fewer tries (run 1 searched 3.59 times R1's tries), the rest more machines and a faster card. Phase 1's runs cost $42.46 ($42.58 with the first watcher droplet) of its $100 cap and handed phase 2 three levers (the per-card rate, Salad's slow rent ramp and boot losses) and two open questions: why P1-D56 ended at the 97th percentile of the law, and what Salad bills after a delete. <!-- facts: p1.run1.R_fit, p1.run1.rt_share, p1.run1.searched_over_ew, p1.scale.searched_over_ew, p1.run3.searched_over_ew, p1.speedup.run1_r1, p1.speedup.run1_scale, p1.attr.run1_r1_tries, cmp.cost.p1.runs, cmp.cost.p1.part_total, p1.money.total_manifests, p1.money.cap, p1.d56.stats_percentile -->
