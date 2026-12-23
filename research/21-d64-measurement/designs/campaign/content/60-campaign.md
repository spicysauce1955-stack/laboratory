# Across the campaign {#cmp}

The four phases were written up as they ran, each on its own budget and its own records. This section puts them on one basis where a question needs all of them: what the campaign cost and how the parts' totals reconcile, how fast one card ran from the first kernel to the last, what all eight D=56 runs say together, and what rotate mode bought over chain mode. It ends with what is known, what is not, and what is open. The datasets, figures and facts of this section are built by `data/build_cmp.py` from the other parts' data and facts files and, for the split of the phase-3 spend, from the four E-run `fleet_state.json` files.

## Cost accounting {#cmp-cost}

<!-- finding: On one basis the 117 runs cost $274.44: $196.31 of machine time and $78.12 of assumed billing tails; each part's own total and its ledger agree to within $0.08, the largest gap being one phase-1 run the ledger entered as an estimate. -->

The basis is the lab's own accounting, the same in every phase. Machine time is each machine's billed price per hour times its rented time, from rent to delete; the rent and delete times are measured (each run's `fleet_state.json`), Vast's price is the `dph_total` the loop read from Vast's listing (storage included, bandwidth excluded), and Salad's price is its batch list price, assumed to be what Salad bills. To that the lab adds an assumed billing tail after each delete: 1,860 s per Salad machine (provisional; Salad has no spend API), 600 s per Vast machine (the lab's rule; smoke tests in December measured Vast tails of 64 to 366 s) and 300 s per RunPod machine. The two fleet-watcher droplets are priced at their listed $0.009/h. Not counted anywhere: Vast bandwidth, the object store's requests and storage, and the laptop. No provider invoice or billing page was read, so every figure here is the lab's estimate of what it was billed, not a bill. <!-- facts: p2.salad_tail_s, p2.vast_tail_s, p2.runpod_tail_s, p2.vast_tail_measured_lo, p2.vast_tail_measured_hi, cmp.cost.droplet_price -->

<!-- table: CMP-T2 | Reconciliation of the campaign's spend (USD): machine time and assumed tails on one basis, each part's own total (the runs' manifests) and the ledger kept during the phase. -->
| Phase | Machine time | Assumed tails | Runs | Droplet booked in the part | Part's own total | Ledger | Ledger against the part |
|---|---:|---:|---:|---:|---:|---:|---|
| 1 | 35.60 | 6.86 | 42.46 | 0.12 | 42.58 | 42.50 | the ledger enters the Salad re-check run as about 0.05; its manifest records 0.13 |
| 2 | 45.38 | 21.96 | 67.34 | 0 | 67.34 | 67.34 | equal |
| 3 | 44.35 | 19.72 | 64.07 | 0 | 64.07 | 64.07 | equal |
| 4 | 70.99 | 29.59 | 100.58 | 0 | 100.58 | 100.58 | equal; the machine-level split reproduces each block's ledger figure |
| Second droplet (phases 3 and 4) | | | | | not booked | not booked | about 0.09, estimated here |
| Campaign | 196.31 | 78.12 | 274.44 | 0.12 | 274.56 | 274.48 | 0.07 apart (unrounded) |
<!-- source: data/cmp.json cmp_reconcile (build_cmp.py). Phase 1: p1.cost.* (the part's machine time includes the first droplet, here taken out); phase 2: p2.spend.*; phase 3: E1–E4 fleet_state.json; phase 4: d64_cost_by_block (analysis/all/machines.csv). Ledgers: research/20-live-tasks/spend.md (phases 1 and 2), item2/ledger.md, d64-run/programme.jsonl. -->
<!-- facts: cmp.cost.p1.*, cmp.cost.p2.*, cmp.cost.en.*, cmp.cost.d64.*, cmp.cost.droplet1, cmp.cost.droplet2, cmp.cost.machine, cmp.cost.tails, cmp.cost.runs, cmp.cost.parts, cmp.cost.ledgers, cmp.cost.ledger_vs_parts, cmp.cost.p1.ledger_gap, p1.recheck.spent, p1.cost.tails_total, p2.spend.tail_all -->

Two settlements make the table add up. Phase 1's own total, its runs and the first watcher droplet, is taken from the manifests, $42.58, not from the ledger's re-added rows, $42.50, nor from the running total of $42.38 the ledger recorded at 23:18 UTC; the difference is the Salad re-check run, whose spend the ledger entered as "~0.05" and the lab recorded as $0.13 ([[sec:app-disagreements]]). The phase-3 run E2, the Vast control, rented only Vast machines; its $26.16 splits into $20.91 of machine time and $5.25 of assumed Vast tails, which reproduces its recorded spend to the cent (derived here; the phase-3 part had left the split unrecorded). The fact base of phases 1 and 2 quoted their total as "$109.84 = $81.10 machine + $28.82 tails"; $109.84 is the ledgers' sum, while the parts it names add to the manifests' $109.92 ($42.58 + $67.34). This report uses the manifests throughout. <!-- facts: cmp.cost.p1.part_total, cmp.cost.p1.ledger, p1.money.ledger_close, p1.recheck.spent, en.E2.spent_usd, cmp.en.E2.machine, cmp.en.E2.tail, cmp.cost.p12.ledger, cmp.cost.p12.machine, cmp.cost.p12.tails, cmp.cost.p12.parts, cmp.cost.p2.part_total -->

Every phase stayed inside its cap: phase 1's runs used 42% of $100, phase 2 67% of $100, phase 3 70% of $91 and phase 4 20% of $500. The largest single uncertainty is Salad's billing tail: $57.03 of assumed Salad tails is 21% of everything the runs cost. If Salad stops billing at the delete, the runs cost $217.41; if it bills twice as long as assumed, $331.47. The tail is also where short runs lose most: in phase 2 it was 71% of D1's cost in the lab's accounting, against 25–28% in the long D=56 runs ([[sec:p2-costs]]). <!-- facts: cmp.cost.p1.runs_share_of_cap, cmp.cost.p2.runs_share_of_cap, cmp.cost.en.runs_share_of_cap, cmp.cost.d64.runs_share_of_cap, cmp.cost.salad_tail, cmp.cost.salad_tail_share, cmp.cost.salad_tail_x0_runs, cmp.cost.salad_tail_x2_runs, p2.d1.tail_share_pct, p2.d2.tail_share_pct, p2.d4.tail_share_pct -->

<!-- figure: CMP-F4 -->

Per try, [[fig:CMP-F4]] sets every D=56 run and the D=64 main run side by side in machine time per 2^40 tries, coloured by the providers each run rented; [[tab:CMP-T3]] adds the basis with one assumed billing tail per machine. Machine time per 2^40 tries fell 46%, from $0.121 in the phase-1 D=56 run to $0.066 in D5, and the three Salad-only runs of phase 3, on D5's kernels with RTX 5090s added to the mix, repeated it at $0.067–0.073. The Vast-only control E2, on the same code with RTX 5080s only, cost $0.194. Provider and card mix change together across these runs, so the chart alone cannot say how much of the gap is the provider's; on one card in the same hours, in the D=64 main run, Vast cost 1.89 times Salad per try while searching ([[sec:d64-hardware]]). The D=64 main run itself cost $0.125: it bought its speed with Vast machines, $34.59 of its $57.73. Vast is not the whole difference from D5: the main run's Salad machines alone cost $0.095 on the same basis, the main run ran only RTX 5080s where D5's cheapest card was the RTX 3090, and only 61% of its Salad rentals ever searched. The kernel and the law did not change: from D5 to the main run the Salad RTX 5080 kept 0.99 × its speed ([[tab:CMP-T7]]). With one assumed tail per machine the same runs cost $0.089 (D5) to $0.242 (E2) per 2^40 tries. <!-- facts: p2.p1d5.machine_fall_pct, cmp.cpt.p1d56.machine, cmp.cpt.d5.machine, cmp.cpt.e1.machine, cmp.cpt.e3.machine, cmp.cpt.e4.machine, cmp.cpt.e2.machine, cmp.cpt.block5.machine, d64.cost.block5.vast, d64.cost.block5.ledger_delta, d64.b5.vast_over_salad.intask, d64.b5.salad.usd_per_2p40_all_rented, d64.b5.salad.launch_yield, cmp.rate.5080.d5_to_b5_salad, cmp.cpt.d5.accounted, cmp.cpt.e2.accounted -->

## Rate per card through the kernel changes {#cmp-rates}

<!-- finding: Across runs on different hosts and vendors the RTX 5080 ran at 2^28.91 tries/s per card on kernel 1 (mont32) and at 2^29.45 on kernel 4 (shoup with the pipe schedule), 1.46 times faster; on the same code the D=64 programme's Salad RTX 5080s ran at 0.99 × D5's speed. -->

The kernel changed three times. Phase 1 began on mont32 and moved to eo at 17:54 UTC on 21 December; phase 2 added the shoup product (chosen automatically from the RTX 4080 generation up, eo kept on the RTX 3090) and then the lookup schedules (`pipe` on the RTX 5080, `pipe_csb_fence` on the RTX 3090), first used in D5. Phases 3 and 4 ran the same automatic choice as D5; the D=64 plan overrides neither setting. [[tab:CMP-T7]] gives the per-card speed of every run that measured one, for the three cards that ran in more than one phase. <!-- facts: p1.r0b.start -->

<!-- table: CMP-T7 | Speed while searching by run, card, provider and kernel: the median over a run's machines, with its bootstrap 95% interval over machines where one exists. Kernels: 1 mont32, 2 eo, 3 shoup, 4 shoup with the lookup schedule (pipe on the RTX 5080, pipe_csb_fence on the RTX 3090). Phases 1–2: rates while searching, by the in-task estimator (a verified task's tries over its search time); phase 4: sustained rates from the stat lines, a different estimator. With three machines the bootstrap interval is the range of the three, and is marked so. Rows of different runs differ by host population and vendor as well as by kernel, so a step between two rows is not a paired kernel gain; those are in [[tab:P2-T5]] and [[tab:P2-T6]]. -->
| Run | Phase | Card | Provider | Kernel | Speed, 2^x tries/s (95% interval, or range of 3 machines) | Machines | Method |
|---|---:|---|---|---:|---|---:|---|
| run 1 | 1 | RTX 4080 | Vast | 1 | 28.52 | 11 | in-task, mean over the run |
| R0 | 1 | RTX 5080 | Vast | 1 | 28.78 | 1 | in-task |
| run 5 | 1 | RTX 5080 | Vast | 1 | 28.91 (28.87–28.95) | 11 | in-task |
| R0b | 1 | RTX 5080 | Vast | 2 | 29.24 | 1 | in-task |
| P1-D56 | 1 | RTX 5080 | Vast | 2 | 29.08 (29.05–29.23) | 15 | in-task |
| P1-D56 | 1 | RTX 5080 | Salad | 2 | 29.18 (29.08–29.26) | 5 | in-task |
| D2 | 2 | RTX 5080 | Vast | 3 | 29.40 (29.39–29.43) | 11 | in-task |
| D2 | 2 | RTX 5080 | Salad | 3 | 29.40 (29.35–29.43) | 37 | in-task |
| D4 | 2 | RTX 5080 | Salad | 3 | 29.39 (29.36–29.44) | 24 | in-task |
| D5 | 2 | RTX 5080 | Salad | 4 | 29.45 (29.43–29.49) | 32 | in-task |
| D=64 main run | 4 | RTX 5080 | Vast | 4 | 29.34 (29.32–29.36) | 84 | sustained |
| D=64 main run | 4 | RTX 5080 | Salad | 4 | 29.44 (29.38–29.47) | 51 | sustained |
| D4 | 2 | RTX 3090 | Salad | 2 | 28.29 (28.25–28.38) | 32 | in-task |
| D5 | 2 | RTX 3090 | Salad | 4 | 29.05 (29.03–29.08) | 28 | in-task |
| block 3, K = 2^22 | 4 | RTX 3090 | Salad | 4 | 29.06 (range of 3 machines 28.76–29.11) | 3 | sustained |
| block 2, D=52 | 4 | RTX 3090 | Salad | 4 | 28.91 (range of 3 machines 28.89–29.18) | 3 | sustained |
| block 2, D=64 | 4 | RTX 3090 | Salad | 4 | 28.97 (range of 3 machines 28.93–29.08) | 3 | sustained |
<!-- source: data/cmp.json cmp_card_rates (build_cmp.py; each row names its fact id; machines behind the phase-1 rates from facts/perf/claims.csv). -->

On the RTX 5080 the rate rose from 2^28.91 tries/s (run 5, Vast, mont32) to 2^29.18 on eo (P1-D56, Salad), 2^29.40 on shoup (D2) and 2^29.45 with the `pipe` schedule (D5): 1.13 times from mont32 to eo on Vast (1.21 against P1-D56's Salad machines) and 1.46 times from mont32 to the final kernel (derived; different hosts and vendors, so these are not paired gains, which are in [[tab:P2-T5]] and [[tab:P2-T6]]). In the D=64 main run the Salad RTX 5080s ran at 2^29.44 and the Vast ones at 2^29.34 (sustained rates from the stat lines). The sustained rate of phase 4 and the in-task rate of phase 2 are different estimators; on the same card and code they agree to 1% (the D=64 main run's Salad machines against D5: 0.99). On the RTX 3090 the lookup schedules took the rate while searching from 2^28.29 (D4, eo) to 2^29.05 (D5), and phase 4's three-machine runs read 2^28.91 to 2^29.06. The RTX 4080 ran only in phase 1, at 2^28.52 on mont32. Probe rates are not in the table: on the same box they read 11–31% above sustained rates ([[sec:p2-kernel-live]]). <!-- facts: p1.run5.vast_rate_log2, p1.d56.salad_rate_log2, p1.d56.vast_rate_log2, cmp.rate.5080.mont32_to_eo_vast, p2.rate.d2_5080_salad_log2, p2.rate.d5_5080_salad_log2, cmp.rate.5080.mont32_to_eo, cmp.rate.5080.mont32_to_shoup_pipe, d64.b5.salad.rate, d64.b5.vast.rate, cmp.rate.5080.d5_to_b5_salad, p2.rate.d4_3090_salad_log2, p2.rate.d5_3090_salad_log2, d64.hw.3090.salad.D52.rate, d64.k.3090.K22.N1024.rate, p1.run1.card_rate_log2, p2.kg.probe_above_lo, p2.kg.probe_above_hi -->

## Every D=56 run {#cmp-d56}

<!-- finding: The eight D=56 runs needed 1.125 × the law's mean work on average; all of the excess sits in the four runs that were studied because three ended slowly, while the four unselected runs averaged 0.867 × and none was above the 90th percentile. -->

The campaign made eight D=56 runs: four in phases 1 and 2 on key seed 1 and four in phase 3 on fresh key seeds. [[tab:CMP-T3]] sets them side by side; [[fig:EN-F4]] draws their work against the law's range.

<!-- table: CMP-T3 | The eight D=56 runs: fleet, goal-clock time, work to solve every group against the law, the share of that work that was estimated, the end-phase solution rate relative to each run's own earlier pace, and dollars per 2^40 tries in machine time and with one assumed billing tail per machine (the D=64 main run, for comparison: $0.125 and $0.153, as in [[tab:D64-T10]]). The work of the first four is the fact base's calibrated effective tries (partly estimated); for E1–E4 it is measured stat-line tries plus a small estimated tail. -->
| Run | Phase | Key seed | Machines rented | Goal clock (min) | Work ÷ the law's mean work | Percentile | Estimated share of the work (%) | End-phase rate ÷ the run's earlier pace | $ per 2^40 tries, machine time | $ per 2^40 tries, machine time + one assumed tail |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| P1-D56 | 1 | 1 | 21 | 312.6 | 1.438 | 97.3 | 4.1 | 0.787 | 0.121 | 0.127 |
| D2 | 2 | 1 | 56 | 78.0 | 1.005 | 58.8 | 26.4 | 0.920 | 0.084 | 0.112 |
| D4 | 2 | 1 | 83 | 150.7 | 1.559 | 98.8 | 18.1 | 0.790 | 0.079 | 0.109 |
| D5 | 2 | 1 | 78 | 148.3 | 1.530 | 98.6 | 20.3 | 0.944 | 0.066 | 0.089 |
| E1 | 3 | 2 | 70 | 87.2 | 1.055 | 68.6 | 1.3 | 1.106 | 0.067 | 0.107 |
| E2 | 3 | 3 | 65 | 68.9 | 0.835 | 16.6 | 1.2 | 1.070 | 0.194 | 0.242 |
| E3 | 3 | 4 | 63 | 69.7 | 0.771 | 5.8 | 1.4 | 1.300 | 0.073 | 0.120 |
| E4 | 3 | 5 | 62 | 71.1 | 0.807 | 11.1 | 1.5 | 1.787 | 0.069 | 0.113 |
<!-- source: data/cmp.json cmp_d56 (from en.prior.* and en.E*.* in en-facts.json) and cmp_cost_per_try. -->
<!-- facts: en.prior.*.rented, en.prior.*.goal_min, en.prior.*.w_over_ew, en.prior.*.pct, en.prior.*.est_share, en.prior.*.end_ratio, en.E*.key_seed, en.E*.rented, en.E*.goal_min, en.E*.w_over_ew, en.E*.pct, en.E*.tail_share_w, en.E*.end_ratio, cmp.cpt.*, d64.b5.all.usd_per_2p40_all_rented_tail_k1 -->

Taken together, the eight needed 1.125 × the law's mean work on average, where the law gives a mean of 1 with a standard deviation of 0.065 for the mean of eight runs, and Fisher's combination of their upper-tail probabilities gives P = 0.021 (derived). Both numbers overstate the evidence against the law: four of the eight were studied because three of them ended slowly, and their work is partly estimated. The four that were not selected averaged 0.867 × with P = 0.93, and their endings ran faster than their own earlier pace, not slower. The earlier excess is unexplained and did not recur; runs are planned at the law's mean without it, and whether runs finish within the law's spread is left open ([[sec:en-verdict]]). <!-- facts: cmp.d56.mean_w_all8, cmp.d56.mean_w_all8_sd, cmp.d56.fisher_all8.p, cmp.d56.mean_w_E, cmp.d56.fisher_E.p, en.end.pooled -->

## What chain and rotate mode bought {#cmp-modes}

<!-- finding: Rotate mode made the length of a run a count of tries instead of a count of round trips: one message per solution instead of 25.9, no tries made under a replaced value, and every try usable by the law, which every later measurement relied on. -->

The comparison of [[sec:p1-chain-vs-rotate]] was made on one D=52 problem within an hour. [[tab:CMP-T4]] adds what the rest of the campaign showed about the two modes.

<!-- table: CMP-T4 | Chain mode (run 1, the only complete chain run) against rotate mode (every other live run of the campaign). -->
| Quantity | Chain mode | Rotate mode |
|---|---|---|
| What sets the time per solution | one round trip, R = 5.07 s, then the search | the fleet's search rate |
| Round trips in the run time | 86.5 of 139.7 minutes (run 1) | none |
| Messages per accepted solution | 25.9 | 1.00–1.09 on the 1,024-group runs of phases 1 and 2 (1.14 and 1.23 on the two 64-group validation runs); 1.01–1.02 hit lines delivered per solution in E1–E4 |
| Tries made under a replaced value | 1.95 of the 3.15 × the law's mean work searched | none: every try counts towards the law |
| A machine clock 234 s off | harmless (matches carry a version number) | changes only when that machine switches value |
| What the benchmark measures | the live channel's reaction time | tries per second and per dollar |
<!-- facts: p1.run1.R_fit, p1.run1.round_trips_min, p1.run1.goal_min, p1.run1.msgs_per_solution, p1.d56.msgs_per_solution, cmp.modes.msgs_rotate_max, p1.r0.msgs_per_solution, p1.r0b.msgs_per_solution, cmp.modes.en_hit_lines_per_solution_lo, cmp.modes.en_hit_lines_per_solution_hi, p1.run1.stale_work_over_ew, p1.run1.searched_over_ew, p1.mid.m07_offset_s -->

What rotate mode cost is what ruling R-L15 recorded when it was chosen: the benchmark no longer measures reaction time. The live paths are still measured as latencies ([[sec:p1-latency]], [[sec:d64-tick]]), but no run's length depends on them. What it bought reaches past phase 1. Because no try depends on what the referee decided, every try of every attempt is a valid draw from the law, so phase 2 could read each run's work against the law's mean work, phase 3 could count every try and match in per-epoch stat lines, and phase 4 could run without a solved mask and stop on a match count. None of those measurements is defined in chain mode, where a try made during a round trip belongs to a value already replaced.

## What is known and what is not {#cmp-known}

<!-- finding: Known to the precision stated: the match law (±0.5% at D=52, ±5% at D=64), that no accepted solution was wrong, and the machine cost per try. Not known: what Salad bills ($57.03 of the cost is assumed), why three earlier D=56 runs ended slowly, and how fleets behave past 115 machines. -->

<!-- table: CMP-T5 | What the campaign established, with its basis, and what it left open, with what would settle it. -->
| Question | Known, and on what basis | Not known, and what would settle it |
|---|---|---|
| Do matches follow tries × K / 2^D? | yes: to ±0.5% at D=52 (26 runs pooled) and ±5% at D=64 (one run); per card and kernel within about 5% while many groups are open (derived) | shortfalls under about 5% for a single card; whether the D=64 solved-group excess (+1.5 sd) recurs: a second long D=64 run |
| Can a wrong solution be accepted? | no: the referee recomputes every claim and `check_chain` re-derived every accepted solution (measured) | a match the GPU never reports leaves no trace except in the detection ratios; the GPU kernel was compared with the CPU in 309 checks, all on a 128-key table at D=16, and on the full table only through a host replica of the lookup |
| Are matches lost between card and referee? | not on the current code: 0 of 24,442 skipped matches hidden by the mask and 0 of 4,147 hit lines lost in E1–E4 (measured) | losses before the re-run fix in attempts that never returned; lines a first run wrote after the loop's last read when a re-run overwrites the outbox (a worker change, open) |
| Why did three earlier D=56 runs end slowly? | not a defect of the current code; not hard groups, the lost hits, a shrinking fleet or wrong try counts (derived) | the cause: chance under selection (combined P between 8.6 × 10^−4 and 0.016 by basis) or a cause removed after D5; not settled by any planned run |
| Why did E1–E4 end fast? | they did: 1.263 × their own earlier pace (1.094–1.451), probability 8.1 × 10^−4 under the law (exploratory) | not examined; with the three slow endings it leaves open whether runs finish within the law's spread |
| What does a try cost? | machine time per try with bootstrap intervals over machines (derived) | whether Salad bills its list price and when its billing stops ($57.03 of the campaign rests on 1,860 s); Vast's real tail (smoke tests 64–366 s against the 600 s assumed); no invoice was read |
| How fast is each card? | per card, vendor and kernel, while searching and sustained (measured) | why the rate while searching is 0.77–0.90 of the same box's start-up benchmark; why the RTX 3090 slows to 0.81 × at K = 2^26 (0.75–1.07) |
| How large can a fleet be? | aggregate rate linear to 115 machines; the loop's tick grows 0.57 s per machine (derived) | anything past 115 machines; the 250-slot Salad option of phase 2 is untested and needs a quota raise |
<!-- facts: d64.all.D52.match_ratio, d64.all.D52.runs, d64.b5.match_ratio, p2.detect.miss_bound, d64.b5.solved_z, p2.kg.gpu_cpu_comparisons, p2.kg.check1_keys, p2.kg.check1_D, en.mask.listed, en.mask.cases, en.deliv.written, en.deliv.loss, en.prior.fisher_p, en.prior.verified_fisher_p, en.end.pooled, en.end.pooled_p_fast, cmp.cost.salad_tail, p2.salad_tail_s, p2.vast_tail_measured_lo, p2.vast_tail_measured_hi, p2.vast_tail_s, p2.kg.inTask_over_autotune_lo, p2.kg.inTask_over_autotune_hi, d64.k.3090.ratio_2p26_over_2p22, d64.scale.tick_p50_slope, d64.scale.n115.machines_alive, p2.d64.mix.slots -->

## Open items {#cmp-open}

<!-- finding: Two owner actions cost nothing and come first, reading the providers' bills and asking Salad for a larger quota; a complete D=64 solve (all 1,024 groups), $295 at the law's mean with groups of 2^16 keys, is the one purchase, and no finding needs it; the engineering items wait for a fleet larger than the 115 machines measured, and the analysis items are not worth buying. -->

The owner's decisions, with what each costs, what it settles and a recommendation, are in [[tab:CON-T1]]; [[tab:CMP-T6]] lists the items that wait on none. The D=64 main run already measured the law at D=64; what is open there is only a complete solve. <!-- facts: d64.proj.M2p16.usd_rented_tail, p1.law.groups, d64.scale.n115.machines_alive -->

<!-- table: CMP-T6 | Items left open at the end of the campaign that wait on no decision of the owner. -->
| Item | Who | What it needs | Notes |
|---|---|---|---|
| The loop's tick above 135 machines | engineering | a short rung at the target size before any change to the loop | projected 84 s at 135 machines, enough for a complete solve ([[sec:d64-tick]]) |
| Outbox lines lost when a re-run overwrites the outbox | engineering | a worker change | the loop-side fix covers every other case ([[sec:p2-rerun]]) |
| The earlier slow and the new fast D=56 endings; the RTX 3090 at K = 2^26 | analysis | optional | no decision depends on them; not recommended |
<!-- facts: d64.scale.tick_p50_at135 -->

## Conclusion {#cmp-conclusion}

The campaign's cost is known to about a fifth: the runs cost $274.44 in the lab's accounting, of which $57.03 is a Salad billing tail that no record confirms ($217.41 without it, $331.47 at twice the assumed tail), and no provider's bill was read. The provider is the largest term in the price of a try, not the only one: the Salad-only D=56 runs cost $0.066 to $0.073 per 2^40 tries of machine time and the Vast-only control $0.194, but the D=64 main run's Salad machines alone cost $0.095. The law gives the mean work of a run (the four unselected D=56 runs averaged 0.867 × it); it has not been shown to give the spread, 3 of the 8 D=56 runs having ended above its 95th percentile. Every measurement after phase 1 exists because rotate mode makes every try a valid draw from the law. What is left for the owner is one reading that costs nothing, the providers' bills, and one purchase that no finding here requires, a complete D=64 solve (all 1,024 groups). <!-- facts: cmp.cost.runs, cmp.cost.salad_tail, cmp.cost.salad_tail_x0_runs, cmp.cost.salad_tail_x2_runs, cmp.cpt.d5.machine, cmp.cpt.e3.machine, cmp.cpt.e2.machine, d64.b5.salad.usd_per_2p40_all_rented, cmp.d56.mean_w_E, cmp.d56.above_p95, cmp.d56.runs, p1.law.groups -->
