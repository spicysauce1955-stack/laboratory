# Phase 2: vendors, kernels, hardware and runs D1–D5 {#p2}

Phase 2 nearly halved the machine cost of a try and made a 48-machine fleet fill in minutes, on a second $100 budget of which it spent $67.34 (accounted; $45.38 of it machine time). It ran from the first hardware probe at 18:32 UTC on 21 December to the merge of the live re-run fix at 04:56 and the final report commit at 05:10 on 22 December. Machine dollars per 2^40 tries searched fell from $0.121 in the phase-1 D=56 run ([[sec:p1-d56]]) to $0.066 in D5, a 46% drop (derived, one run each); counting the assumed billing tail, from $0.127 to $0.089, a 30% drop. <!-- facts: p2.spend.accounted, p2.spend.machine, p2.t.p2_first_probe, p2.t.fix_merge, p2.t.report_final, p2.p1.usd40_machine, p2.d5.usd40_machine, p2.p1d5.machine_fall_pct, p2.p1.usd40_accounted, p2.d5.usd40_accounted, p2.p1d5.accounted_fall_pct, p2.d2.asked, p2.cap -->

The results that carry forward:

- The cheapest tries measured are on Salad RTX 3090s running the new key-check schedule: $0.050 per 2^40 tries while searching (95% interval 0.049–0.051, n = 28 machines; derived), $0.057 counting all rented time, $0.073 with the assumed Salad billing tail.
- Two kernel rounds raised the probe rate by 13–23% on Ada and Blackwell cards (shoup) and by 48% on the RTX 3090 (the lookup schedules); live, the Salad RTX 3090 ran 1.70 times faster in D5 than in D4 (1.59–1.75).
- The vendor work rented 48 machines within 3 minutes (D2), made Vast bid rentals usable (billed 18–34% under the cheapest on-demand offer) and added 62% more single-GPU Vast offers through unverified hosts.
- D2 solved all 1,024 groups at D=56 in 78.0 minutes against 312.6 in phase 1; the fleets explain 2.6–2.8 times of that 4.0, luck the rest (P = 0.06 of 4.0 or more by luck alone).
- Three of the four D=56 rotate runs, D4 and D5 among them, needed more tries than the 97th percentile of the law; this was open when phase 2 ended.
- A worker restarted mid-task re-ran its attempt and reused message numbers, and the loop dropped those lines: 58 hits lost over four D=56 runs (49 of them in phase 2), none on a run's last group, so no run ended later. The fix was merged before the phase ended.
- Phase 2's D=64 options: on 48 Salad slots, $1,965 to $2,223 of machine time at the mean tries and 12.5 to 16.6 days; on 250 slots, $2,182 and 2.5 days. Every figure is 1.44 times larger if the D=56 excess persists.

<!-- facts: p2.cp.d5_3090_salad.intask, p2.cp.d5_3090_salad.intask_lo, p2.cp.d5_3090_salad.intask_hi, p2.rate.d5_3090_salad_n, p2.cp.d5_3090_salad.rented, p2.cp.d5_3090_salad.tail1, p2.kg.shoup_eo_5090, p2.kg.shoup_eo_4080, p2.kg.gain_new_3090, p2.live.salad3090_new, p2.live.salad3090_new_lo, p2.live.salad3090_new_hi, p2.d2.rent48_min, p2.vast.bid_live_lo, p2.vast.bid_live_hi, p2.vast.unverified_pct, p2.d2.goal_min, p2.p1.goal_min, p2.p1d2.speedup_luckfree_lo, p2.p1d2.speedup_luckfree_hi, p2.p1d2.speedup_goal, p2.p1d2.p_luck, p2.lost.total, p2.lost.phase2, p2.d64.s3090.usd, p2.d64.s5080.usd, p2.d64.s5080.days, p2.d64.s3090.days, p2.d64.mix.slots, p2.d64.mix.usd, p2.d64.mix.days, p2.excess_factor, p2.law.N, p2.p1.sim_pct -->

## Aims {#p2-aims}

The aims were the owner's. At about 18:15 UTC the owner granted a second $100 budget, separate from phase 1's, and set its scope in their own words: "improve the vendor support, overall algorithm improvements and to get the most of the hardware and per $ candidate search we possibly can on this benchmark". The owner then narrowed the vendor work to the three vendors already in use ("our existing vendors, just increase their limits and improve the code that utilize them"), and at 18:30 set the working conditions: twelve hours without any input from them, which fixed a deadline of about 06:30 UTC. At about 18:55 the owner reported that Vast had approved the workload by email. <!-- facts: p2.t.budget_granted, p2.cap, p2.t.unattended, p2.hours_unattended, p2.t.deadline, p2.t.vast_approval -->

The plan (approved with the budget) named one number for every experiment: verified tries per dollar, with boot, idle time and billing tail included, plus tries per second per card. It split the work into five workstreams with planned budgets: A hardware (about $15), B vendors (about $20), C kernel (about $15), D fleet economics with end-to-end runs at D=52 and D=56 (about $35), E a D=64 projection, and a reserve of about $15. It kept phase 1's rules (a hard cap checked before every run, at most five concurrent agents, Vast API calls at least 2 s apart) and one rule the owner holds: no D=64 run without the owner's go-ahead. <!-- facts: p2.plan.a, p2.plan.b, p2.plan.c, p2.plan.d, p2.plan.reserve, p2.agents_max, p2.vast.api_spacing_s -->

## Method {#p2-method}

Every live run was one `lab sweep --embarrassingly-parallel` fixed or optimise-mode fleet: a loop on the laptop rents machines directly from Vast and Salad (RunPod was used in one validation run only), hands them tasks through object storage, and runs the referee that judges hits as they arrive ([[sec:live-referee]]). All end-to-end runs used rotate mode ([[sec:live-modes]]): each machine derives a fresh multiplier v from its own clock every 30 s epoch, so no try is ever repeated and nothing the referee decides changes what any machine computes. Hardware and kernel probes ran `gpu_probe.py` on one rented card: it checks the GPU against the CPU reference and times every kernel variant at D=52. <!-- facts: p2.rotate_s, p2.modulus_bits, p2.probe.D -->

### Bases and units {#p2-bases}

Money comes in three bases, and every dollar figure here names its own:

- *In-task*: the machine's $/h over its in-task rate, the cost of a machine while it searches (derived).
- *All rented time*: machine dollars over tries searched, which adds boot, idle time, dead launches and the work cut off at the goal (derived).
- *Accounted*: machine dollars plus an assumed billing tail per machine after its delete, 1,860 s on Salad, 600 s on Vast and 300 s on RunPod. This is the lab's own `spent_usd`. The tails are assumptions: Salad has no spend API, and December smoke tests measured Vast tails of 64–366 s.

<!-- facts: p2.salad_tail_s, p2.vast_tail_s, p2.runpod_tail_s, p2.vast_tail_measured_lo, p2.vast_tail_measured_hi -->

Salad's $/h is its batch list price, assumed to be what Salad bills; no invoice was compared. Vast's $/h is the billed `dph_total` the loop read (storage included, bandwidth excluded). Costs per try are in dollars per 2^40 tries, converted from the sources' dollars per 10^12 tries as in phase 1 ([[sec:p1-method]]). <!-- facts: p2.salad_tail_s, p2.vast_tail_s, p2.runpod_tail_s, p2.vast_tail_measured_lo, p2.vast_tail_measured_hi, p2.to40 -->

Run times are on the goal clock unless labelled otherwise (the clocks are defined in [[sec:app-terms]]); in D1–D5 the loop clock is 1.4–2.9 minutes longer. The phase-2 report mixed the two ([[sec:app-disagreements]]). <!-- facts: p2.clock_gap_lo, p2.clock_gap_hi --> Tries searched include an estimate for attempts that never returned a result (cut off at the goal, lost, preempted or restarted), at the machine's own measured rate: 17–27% of the tries in D2, D4 and D5, and all of them in D1 and D3, where no task finished. <!-- facts: p2.d4.est_share_pct, p2.d2.est_share_pct, p2.d1.est_share_pct, p2.d3.est_share_pct, p2.law.N -->

### The law each run is held to {#p2-law}

Every run of D1–D5 used phase 1's key table (key seed 1). The law for it is stated once, in [[sec:bm-fraction]]: the work W to solve every group follows [[eq:bm-ew]], with E[W] = 2^43.02 tries at D=52 and 2^47.02 at D=56, an 18.4% run-to-run spread and the percentiles given there. The expected number of groups solved after a given number of tries, used for the solved-groups figure, is [[eq:bm-solved]] with the real group sizes. <!-- facts: p2.law.N, p2.law.log2_EW52, p2.law.log2_EW56, p2.law.cv_pct -->

Expected against observed is reported four ways per run: tries searched against E[W] (with the law's CDF at that value) and the calibrated effective tries against the mean need (with its percentile, from the audit's per-run calibration); completion time against a projection made before the run, where one exists, and against the time simulated for the fleet the run actually had (50,000 draws, ramp included); in-task rate per card against the probe of the same kernel; spend against budget. Intervals are bootstrap 95% intervals over machines unless a row says otherwise. Every number comes from the audited fact base of 22 December (`facts/perf`, `facts/stats`, `facts/build`) or from the run directories; where an older phase-2 report differs, the audit is used and the difference is listed in [[sec:app-disagreements]]. <!-- facts: p2.sim_draws -->

## Parameters of every run and probe {#p2-params}

Phase 2 launched 54 runs: 5 end-to-end runs (D1–D5) and 49 probes and validation runs. [[tab:P2-T1]] gives the end-to-end runs, [[tab:P2-T2]] the probe and validation runs by workstream; every run also appears in the campaign's run list ([[sec:app-runs]]). <!-- facts: p2.runs.total, p2.ws.d.runs, p2.runs.small -->

<!-- table: P2-T1 | Parameters of runs D1–D5. Every run: rotate mode (30 s epochs), N = 1,024 groups, key seed 1, prime seed 1, 4,096 chains, goal = all 1,024 groups solved, GPU-vs-CPU verifier and referee on. Machines: asked (fixed fleet) or the cap (optimise mode) / rented over the run / most rented at once. -->
| Run | D | N | M (keys per group) | K | Mode | Cards | Providers | Machines asked / rented / peak | Vast bids, unverified hosts | Budget ($) | Tasks × tries | Kernel (commit) |
|---|---:|---:|---|---|---|---|---|---|---|---:|---|---|
| D1 | 52 | 1,024 | 3,072–5,120 | 2^22.00 | fixed | RTX 5080 | Salad batch, Vast | 40 / 41 / 40 | yes, yes | 10 | 150 × 2^39 | eo (debba94) |
| D2 | 56 | 1,024 | 3,072–5,120 | 2^22.00 | fixed | RTX 5080 | Salad batch, Vast | 48 / 56 / 48 | yes, yes | 25 | 400 × 2^40 | shoup via `mul_impl=auto` (8d0743d) |
| D3 | 52 | 1,024 | 3,072–5,120 | 2^22.00 | fixed | RTX 5090 | Vast | 16 / 21 / 17 | yes, yes | 5 | 100 × 2^40 | shoup via auto (8d0743d) |
| D4 | 56 | 1,024 | 3,072–5,120 | 2^22.00 | optimise | RTX 3090, 5080, 5090, 4090 | Salad batch | up to 48 / 83 / 48 | no, no | 35 | 280 × 2^40 | shoup; eo on the 3090 (f0af8e2) |
| D5 | 56 | 1,024 | 3,072–5,120 | 2^22.00 | optimise | RTX 3090, 5080, 5090, 4090 | Salad batch | up to 48 / 78 / 48 | no, no | 30 | 280 × 2^40 | shoup with the lookup schedules: pipe (5080), pipe_csb_fence (3090) (bc0efd6) |
<!-- source: data/p2.json p2_params_d (fleet_spec.json, manifest.json and fleet_state.json of each run) -->
<!-- facts: p2.d1.D, p2.d2.D, p2.d3.D, p2.d4.D, p2.d5.D, p2.law.N, p2.law.log2_K, p2.d1.asked, p2.d1.rented, p2.d1.peak, p2.d2.asked, p2.d2.rented, p2.d2.peak, p2.d3.asked, p2.d3.rented, p2.d3.peak, p2.d4.asked, p2.d4.rented, p2.d4.peak, p2.d5.rented, p2.d5.peak, p2.d1.budget, p2.d2.budget, p2.d3.budget, p2.d4.budget, p2.d5.budget, p2.d1.tasks, p2.d2.tasks, p2.d3.tasks, p2.d4.tasks, p2.d5.tasks, p2.log2_work_d1, p2.log2_work_task, p2.law.M_lo, p2.law.M_hi -->

<!-- table: P2-T2 | Probe and validation runs of phase 2, by workstream. Probes time the full step at D=52 on a 1,024-group table (3,072–5,120 keys per group; the probe table held 4,202,475 keys); validation runs are live rotate runs at D=40 with 64 groups of 64 keys and ten tasks of 2^36 tries. Accounted dollars include the assumed tail. -->
| Workstream | What | Runs (launched) | Machines rented | D | Providers | Budget each ($) | Accounted ($) | Commits |
|---|---|---:|---:|---|---|---|---:|---|
| A | Hardware probes, one card each | 21 (15) | 16 | 52 (probe) | Salad batch, Vast | 1 | 1.12 | 58d12d2 |
| B | Vendor validation: Vast bids and unverified hosts (4 runs), Salad ramp and boot hand-off (4 runs) | 8 (8) | 25 | 40 (live) | Vast, Salad, RunPod | 1 or 3.5 | 1.55 | 3a0e204, e84e44e, 90542e9, 251e877, d3569e1 |
| C | Kernel round 2 (shoup): 11 probes and one tiny live run | 12 (12) | 12 | 52 (probe); 40 (live) | Vast | 1 | 0.88 | 10694a7 to 823c1a0 |
| C | Kernel round 3 (lookup schedules): 8 probes | 8 (8) | 9 | 52 (probe) | Salad batch, Vast | 1 | 0.64 | 821e0e6 to 51c4b36 |
<!-- source: data/p2.json p2_params_small; every run is listed in data/p2-runs.json -->
<!-- facts: p2.ws.a.runs, p2.ws.b.runs, p2.ws.c1.runs, p2.ws.c2.runs, p2.ws.a.accounted, p2.ws.b.accounted, p2.ws.c1.accounted, p2.ws.c2.accounted, p2.probe.table_entries, p2.runs.probes_launched, p2.probe.D, p2.law.N, p2.law.M_lo, p2.law.M_hi, p2.validation.D, p2.validation.groups, p2.validation.keys, p2.validation.tasks, p2.validation.log2_work, p2.ws.b.vast_runs, p2.ws.b.salad_runs, p2.ws.b.budget_salad, p2.ws.c1.probes -->

## Vendor support {#p2-vendors}

<!-- finding: The vendor work turned renting from the bottleneck into a few minutes' ramp: D2 had 48 machines within 3 minutes, against 14.5 minutes for 32 Salad machines before. -->

Workstream B changed how the loop rents from Salad and Vast; RunPod got no functional change. Each change was reviewed, validated in a tiny live run and then used in D1–D5. [[tab:P2-T3]] lists the changes with what was measured before and after. <!-- facts: p2.d2.rent48_min, p2.salad.scale_rent_min, p2.salad.scale_machines -->

<!-- table: P2-T3 | Vendor changes in phase 2, with the evidence before and after. All measured in live runs unless marked. -->
| Vendor | Change | Before | After |
|---|---|---|---|
| Salad | Offers per search | 4 per class per search, a search about every 120 s: 32 machines took 14.5 min (phase-1 scale run) | Half of Salad's availability estimate, up to 32 and the quota left: 8 of 8 rented in the first tick; D1 had 33 Salad machines within 5 min |
| Salad | Capacity hold | none (Salad answers a create 201 whatever its supply) | A class whose new group was never placed and is still allocating 180 s after its create is held for 600 s; never fired live |
| Salad | API spacing | 0.25 s, exactly Salad's 240 requests per minute | 0.30 s |
| Salad | First task after boot | at the next 30 s scheduled tick (all 110 first assignments in earlier runs) | within one 5 s poll of the machine reading ready |
| Salad | uv install on images without curl or wget | installer, then tarball: 8–11 s | tarball first, pinned to 0.11.8 and checked against its SHA-256: about 3 s (docker), 6 s live |
| Salad | Boot command (phase-1 fix, 16:21 UTC; [[sec:p1-failures]]) | the CUDA base image has no curl, wget or python3; one check run sat booting for 18.6 min | python3 installed by apt only when no fetcher works, under a 300 s timeout, within the 1,000-byte argument limit |
| Vast | `--vast-interruptible` (opt-in) | on-demand only | bid at 1.10 × the minimum bid where bid plus storage ≤ 0.85 × that machine's on-demand price; a stopped bid is destroyed in the same tick with no strike and its task handed out again |
| Vast | `--vast-unverified` (opt-in) | verified hosts only: 169 single-GPU offers on six models | 273 offers (+62%); RTX 5080 18 → 32, 5090 50 → 85, 3090 38 → 65, 4090 48 → 72 |
| Vast | Cross-run host memo | per-checkout dead-host memo only | a host whose boot provably took ≥ 500 s (or a dead launch) is ranked last for 24 h, a 410 Gone offer for 30 min; ordering only, never a refusal |
| Vast | Account listing | the SDK listing crashed on a stopped rental, which bids produce, and blinded the reconciler | paged v1 listing |
| RunPod | none | $0 tier capped at 8 GPUs; RTX 5080 at $0.38–0.39/h | unchanged; never chosen by a cheapest-first fleet |
<!-- source: ledger/vendor-salad-report.md, ledger/vendor-vast-report.md, research/20-live-tasks/vendor-research.md, facts/build/findings.md section 3 -->
<!-- facts: p2.salad.offers_per_search_old, p2.salad.search_interval_s, p2.salad.scale_rent_min, p2.salad.check_rented, p2.d1.rented_salad, p2.d1.salad_ramp_min, p2.salad.stall_s, p2.salad.hold_s, p2.salad.spacing_old_s, p2.salad.rate_limit, p2.salad.spacing_s, p2.salad.first_assign_tick_s, p2.salad.first_assign_all_tick, p2.salad.handoff_poll_s, p2.salad.boot_uv_old, p2.salad.uv_version, p2.salad.boot_uv_new, p2.salad.uv_fix_check_s, p2.salad.checkrun_boot_min, p2.salad.apt_timeout_s, p2.salad.cmd_limit_bytes, p2.vast.bid_margin, p2.vast.bid_max_frac, p2.vast.offers_base, p2.vast.offers_unverified, p2.vast.unverified_pct, p2.vast.5080_verified, p2.vast.5080_any, p2.vast.5090_verified, p2.vast.5090_any, p2.vast.3090_verified, p2.vast.3090_any, p2.vast.4090_verified, p2.vast.4090_any, p2.vast.memo_threshold_s, p2.vast.memo_ttl_h, p2.vast.memo_410_min, p2.runpod.cap_gpus, p2.runpod.price_5080_lo, p2.runpod.price_5080_hi, p2.http.created, p2.salad.boot_uv_old_lo, p2.salad.boot_uv_old_hi, p2.http.gone, p2.t.salad_bootfix, p2.d1.salad_ramp_min -->

### Salad {#p2-salad}

The one-search ramp worked as designed: in the validation run the first search read 67 RTX 5080s available with 43 replicas of quota left, offered 32, and all eight machines were rented in the first tick; seven were ready 60–103 s after the rent (measured). The eighth was still booting when the goal ended the run. The worker now reports a boot timeline. On Salad the median stages were: container start 32 s after the rent (28–62), worker start 13 s later, uv 9 s before the uv fix and about 3 s after, `uv sync` 5 s; ready 78 s after the rent, against a 90 s median in earlier runs (measured, seven machines; a mechanism check, not a precise speed-up). Placing and pulling the container is the largest share, and it is Salad's. <!-- facts: p2.salad.check_available, p2.salad.check_quota_left, p2.salad.check_offers, p2.salad.check_rented, p2.salad.check_ready_lo, p2.salad.check_ready_hi, p2.salad.boot_container, p2.salad.boot_container_lo, p2.salad.boot_container_hi, p2.salad.boot_worker, p2.salad.boot_uv_old, p2.salad.boot_uv_new, p2.salad.boot_sync, p2.salad.boot_ready, p2.salad.boot_ready_before -->

Supply was the binding fact, not code. At 20:36 UTC Salad listed 73 RTX 5080s at $0.15/h, 52 RTX 3090s at $0.09/h, 6 RTX 5090s at $0.25/h and one RTX 4090 at $0.16/h at batch priority, with 45 replicas of quota left. During the hardware probes Salad had no batch stock for the 4090, 4070 Ti, 4070 Ti Super or 5090 at several looks, and 2 of 8 Salad launches were never placed (21 min each, then cancelled). The Salad RTX 3090 was cheap and erratic: all three Salad 3090 boxes in the lookup round had slow spells of 3–10 times, one lost its GPU mid-probe, and in D4 and D5 a Salad 3090 ended on its own 0.28 times per machine-hour (95% interval 0.20–0.40; 33 ends over 116 machine-hours) against 0.06 for the Salad 5080 (0.03–0.11; 9 over 153). <!-- facts: p2.salad.supply_5080, p2.salad.price_5080, p2.salad.supply_3090, p2.salad.price_3090, p2.salad.supply_5090, p2.salad.price_5090, p2.salad.supply_4090, p2.salad.price_4090, p2.salad.quota_left, p2.salad.probe_unplaced, p2.salad.probe_launches, p2.salad.probe_unplaced_min, p2.salad.3090_unstable, p2.salad.3090_slow_lo, p2.salad.3090_slow_hi, p2.churn.3090_rate, p2.churn.3090_lo, p2.churn.3090_hi, p2.churn.3090_n, p2.churn.3090_h, p2.churn.5080_rate, p2.churn.5080_lo, p2.churn.5080_hi, p2.churn.5080_n, p2.churn.5080_h -->

Not verified on Salad by the end of phase 2: when billing stops after a delete (the 1,860 s tail is an assumption), what happens when a container exits on its own, whether the class hold fires on a real stall, and the stop at a zero balance. Salad did restart containers on its own: five of D5's seven re-runs began within 02:37–02:39 UTC, which is what exposed the re-run bug ([[sec:p2-rerun]]). <!-- facts: p2.salad_tail_s, p2.salad.restarts_d5_in, p2.salad.restarts_d5_of, p2.t.restart -->

### Vast {#p2-vast}

Bids were cheaper than Vast advertises and cheaper than on-demand. The search-time comparison on the same machines gave bid plus storage at 0.50–0.90 of on-demand by model, savings of 10–50% (median about 28%) against the advertised 50–80%; 78 of the 149 bid offers were on machines whose on-demand ask was not rentable, so the bid pool is partly extra supply. Live, all 9 bid rentals of the validation runs billed exactly bid plus storage, 18–34% under the cheapest on-demand offer of the same model. 4 of 13 bid creates were refused (three 410 Gone, one 400), each costing one 30 s tick and nothing else. <!-- facts: p2.vast.bid_saving_lo, p2.vast.bid_saving_hi, p2.vast.bid_saving_med, p2.vast.bid_advert_lo, p2.vast.bid_advert_hi, p2.vast.bid_extra_supply, p2.vast.bid_offers, p2.vast.bid_live_n, p2.vast.bid_live_lo, p2.vast.bid_live_hi, p2.vast.bid_refused, p2.vast.bid_creates, p2.vast.bid_refused_410, p2.vast.bid_ratio_lo, p2.vast.bid_ratio_hi, p2.http.gone, p2.http.bad_request, p2.tick_s -->

How often a bid is outbid was not measured over a long run. The evidence is small: one unprompted stop in roughly 25 bid-machine-minutes of validation (90 s after the rent), two preempted bids of four in D2, and six of D3's fourteen RTX 5090 bids marked preempted, five of them within about 6 minutes. Every preempted machine was destroyed in the tick it was seen stopped and its task handed out again without a strike, and D3 still reached its goal. <!-- facts: p2.vast.check_bid_minutes, p2.vast.checkA_stop_s, p2.d2.preempted, p2.d2.bids, p2.d3.preempted, p2.d3.bids, p2.vast.d3_preempt_spend, p2.vast.d3_preempt_min -->

The verified-host filter was the only search filter that cost real supply: removing it added 104 single-GPU offers (+62%), while the reliability, CUDA, disk and external filters each moved 0–5 offers; dropping the bandwidth cap would have added 14%, and it stays, because bandwidth is not counted in the lab's money. The host memo came from a join of 262 Vast boots on 164 hosts: no bandwidth or disk floor separated slow boots (the best, `inet_down` ≥ 500 Mb/s, cut slow boots from 16% to 12% while dropping 24% of supply), but the host did. After a slow or never-ready boot the same host's next boot was slow 8 times in 18; after a fast boot, once in 80. The 500 s threshold is about four times the 122 s median boot and marks 14% of boots. <!-- facts: p2.vast.unverified_extra, p2.vast.unverified_pct, p2.vast.bandwidth_extra_pct, p2.vast.memo_boots, p2.vast.memo_hosts, p2.vast.floor_inet, p2.vast.floor_slow_before, p2.vast.floor_slow_after, p2.vast.floor_supply_lost, p2.vast.memo_slow_after_slow, p2.vast.memo_after_slow_n, p2.vast.memo_slow_after_fast, p2.vast.memo_after_fast_n, p2.vast.memo_threshold_s, p2.vast.memo_median_boot_s, p2.vast.memo_marked_share, p2.vast.filters_noise_hi -->

The vendor terms were read before any run larger than a probe (ruling R-L24): RunPod's and Salad's terms have no clause on this kind of workload; Vast's mining clause applies only to credit bought by card and is written for public-ledger transactions. The owner then had Vast approve the workload in writing, and Vast was used at any scale within the phase budget.

### Supply, boots, dead launches and preemptions in D1–D5 {#p2-supply}

[[tab:P2-T4]] gives the rent side of each end-to-end run and [[fig:P2-F6]] every machine's boot. A dead launch is a machine never ready within the 1,200 s boot allowance; a machine still booting when the goal ended the run is cut short, not dead. <!-- facts: p2.boot.allowance_s -->

<!-- table: P2-T4 | Rent side of D1–D5 (measured). Rent decisions include creates the provider refused (nothing rented). Boot = rent to the loop seeing the worker ready, median over machines that became ready (n). -->
| Run | Rent decisions | Machines rented (Salad / Vast) | Refused creates | Never ready: dead launch / cut short | Bid rentals / preempted | Boot median, Salad (s) | Boot median, Vast (s) | Slowest ready boot (s) | Dead-launch $ |
|---|---:|---|---:|---|---|---:|---:|---:|---:|
| D1 | 44 | 41 (33 / 8) | 3 | 0 / 5 | 3 / 1 | 106 (30) | 165 (6) | 298 | 0.00 |
| D2 | 58 | 56 (38 / 18) | 2 | 4 / 0 | 4 / 2 | 132 (38) | 168 (14) | 1,117 | 0.46 |
| D3 | 28 | 21 (0 / 21) | 7 | 0 / 8 | 14 / 6 | — | 89 (13) | 231 | 0.00 |
| D4 | 86 | 83 (83 / 0) | 3 | 1 / 0 | 0 / 0 | 106 (82) | — | 999 | 0.21 |
| D5 | 83 | 78 (78 / 0) | 5 | 1 / 0 | 0 / 0 | 109 (77) | — | 1,659 | 0.19 |
<!-- source: facts/build/scripts/rent_counts.out, never_ready_cost.out; facts/perf/data/machines.csv -->
<!-- facts: p2.d1.rent_decisions, p2.d2.rent_decisions, p2.d3.rent_decisions, p2.d4.rent_decisions, p2.d5.rent_decisions, p2.d1.rented, p2.d1.rented_salad, p2.d1.rented_vast, p2.d2.rented, p2.d2.rented_salad, p2.d2.rented_vast, p2.d3.rented, p2.d4.rented, p2.d5.rented, p2.d1.refused, p2.d2.refused, p2.d3.refused, p2.d4.refused, p2.d5.refused, p2.d1.dead_launch, p2.d1.cut_short, p2.d2.dead_launch, p2.d3.cut_short, p2.d4.dead_launch, p2.d5.dead_launch, p2.d1.bids, p2.d1.preempted, p2.d2.bids, p2.d2.preempted, p2.d3.bids, p2.d3.preempted, p2.boot.d1_salad_med, p2.boot.d1_salad_n, p2.boot.d1_vast_med, p2.boot.d1_vast_n, p2.boot.d2_salad_med, p2.boot.d2_salad_n, p2.boot.d2_vast_med, p2.boot.d2_vast_n, p2.boot.d3_vast_med, p2.boot.d3_vast_n, p2.boot.d4_salad_med, p2.boot.d4_salad_n, p2.boot.d5_salad_med, p2.boot.d5_salad_n, p2.boot.d1_vast_max, p2.boot.d2_salad_max, p2.boot.d3_vast_max, p2.boot.d4_salad_max, p2.boot.d5_salad_max, p2.d1.dead_usd, p2.d2.dead_usd, p2.d3.dead_usd, p2.d4.dead_usd, p2.d5.dead_usd -->

<!-- figure: P2-F6 -->

Median boots were 106–132 s on Salad and 89–168 s on Vast; the slow tail was on Salad in the long runs (up to 1,659 s in D5). Dead launches were a Vast cost: 4 of D2's 18 Vast rents (0.22) never became ready and held four slots for about 21 minutes each, costing $0.46; Salad had one dead launch in 115 RTX 5080 rents over D2, D4 and D5. In the short D=52 runs the cost was the goal arriving first: in D3, eight machines still booting at the goal cost $0.90, 35% of the run. <!-- facts: p2.boot.d1_salad_med, p2.boot.d2_salad_med, p2.boot.d3_vast_med, p2.boot.d2_vast_med, p2.vast.d2_dead, p2.vast.d2_rents, p2.vast.d2_p_dead, p2.d2.dead_slot_min, p2.d2.dead_usd, p2.salad.dead_5080, p2.salad.rents_5080, p2.d3.cut_short, p2.d3.cut_short_usd, p2.vast.d3_cut_short_share_pct, p2.boot.d5_salad_max -->

## Kernels {#p2-kernels}

<!-- finding: The shoup product raised the probe rate 13–23% on Ada and Blackwell cards and lost 18% on the RTX 3090; the lookup round then made the 3090 48% faster than its old default, and live the Salad 3090 ran 1.70 times faster. -->

Workstream C changed only the GPU kernel, behind two task parameters (`mul_impl`, `lookup`) whose `auto` value picks per architecture. Every variant had to pass the probe's GPU-against-CPU checks before it ran in a fleet. [[fig:P2-F1]] shows the probe rate of each card through the kernel versions and [[tab:P2-T5]] the paired gains.

<!-- figure: P2-F1 -->

### Where the time went {#p2-kernel-split}

On an RTX 5080 with phase 1's `eo` kernel the 2048-bit multiplication took about 87% of a try, the hash about 13% and the key lookup plus launch overhead 0–2% (measured from the probe's multiply-only, hash-only and full variants). The hash's compiled code was already tight, so it was left alone, and the work went into the multiplication. <!-- facts: p2.k.mul_share, p2.k.sha_share, p2.k.lookup_share_hi, p2.modulus_bits -->

### Shoup's fixed-multiplier product {#p2-shoup}

The multiplier v is fixed for a whole 30 s epoch, so a Shoup-style product can precompute it and floor(v · 2^2048 / p) once per epoch and replace the Montgomery reduction; a rare second correction is decided by a warp vote, about once in 2^25 steps. It needs about 6,240 wide multiply-adds per step against eo's 8,128, 23% fewer. The plan had expected about 25% fewer multiplies; phase 1's probe analysis had expected no saving at all. Measured on probes, shoup gained 22.5% on the RTX 4090 (three boxes), 22.7% on the 4080 (one box), 15.8% on the 5080 (two boxes) and 12.9% on the 5090 (one box), and lost 17.9% on the RTX 3090 (four boxes). So `mul_impl=auto` chose shoup from sm_89 up and kept eo on the 3090. <!-- facts: p2.k.vote_rare, p2.k.shoup_mads, p2.k.eo_mads, p2.k.shoup_mads_cut_pct, p2.k.plan_saving, p2.k.phase1_estimate, p2.kg.shoup_eo_4090, p2.kg.shoup_eo_4090_boxes, p2.kg.shoup_eo_4080, p2.kg.shoup_eo_4080_boxes, p2.kg.shoup_eo_5080, p2.kg.shoup_eo_5080_boxes, p2.kg.shoup_eo_5090, p2.kg.shoup_eo_5090_boxes, p2.kg.shoup_eo_3090, p2.kg.shoup_eo_3090_boxes, p2.rotate_s -->

Two bugs surfaced only on real cards: the first shoup probes hung, because a full-mask warp vote waited on threads that had already exited ($0.23 of cancelled probes), and on sm_120 the compiler spilled registers so that a correct shoup ran at 2^25.46 tries/s on an RTX 5080 until the code was restructured. A fused variant (`shoupf`) spills on sm_120 at any setting and is never selected there. <!-- facts: p2.k.hang_usd, p2.k.shoup_spill_5080_log2 -->

### The lookup round {#p2-lookup}

After shoup, the key check was no longer free: removing it made shoup 75% faster on the RTX 3090, 13% on the 4090 and 6.5% on the 5080, while on eo it cost about nothing. The guess was a stalled read of a 16 MB pre-filter bitmap. That was mostly wrong: the bitmap is 32 MB, and the cost had three separate causes, each removed by its own output-identical schedule (ruling of 23:21 UTC, cap $6). <!-- facts: p2.kg.nolookup_shoup_3090, p2.kg.nolookup_shoup_4090, p2.kg.nolookup_shoup_5080, p2.kg.bitmap_guess_mb, p2.kg.bitmap_mb, p2.lookup_cap -->

- `pipe`: load the bitmap word before the multiplication and test it after; the compiler had split the step at the branch and added about 1,150 instructions per step.
- `csb`: an evict-first load of the bitmap word, so the bitmap's random lines stop pushing the step's own data out of the RTX 3090's 6 MB L2.
- `fence`: a 256 KB index, so the exact search takes about 7 loads within one 512-byte stretch instead of 22 dependent loads across the table.

<!-- facts: p2.kg.extra_instr, p2.kg.l2_3090_mb, p2.kg.fence_index_kb, p2.kg.fence_loads, p2.kg.search_loads, p2.kg.fence_stretch_bytes -->

On the RTX 3090 all three were needed: each alone or any pair reached only 2^28.78–2^28.84 tries/s, and `pipe_csb_fence` ran as fast as no key check at all. The evict-first hint that helps the 3090 costs the RTX 4090 25%, because the 4090's 72 MB L2 holds the bitmap, so `lookup=auto` is chosen per architecture: `pipe_csb_fence` on sm_86, `pipe_fence` on sm_89, `pipe` on sm_120. Old against new default on the same box: RTX 3090 +48% (eo to shoup with `pipe_csb_fence`), RTX 4090 +16.6%, RTX 5080 +4.4%, each from one box. Eight probes cost $0.64. <!-- facts: p2.kg.any_pair_lo_log2, p2.kg.any_pair_hi_log2, p2.kg.nolookup_3090, p2.kg.new_3090, p2.kg.csb_cost_4090, p2.kg.l2_4090_mb, p2.kg.auto_3090, p2.kg.pf_4090, p2.kg.pipe_5080, p2.kg.lookup_probes, p2.ws.c2.accounted -->

<!-- table: P2-T5 | Paired kernel gains on probes (measured): the ratio of two kernels timed on the same box, median over boxes, with the range over boxes in brackets and the number of boxes in parentheses. A dash: not probed. -->
| Change | RTX 3090 | RTX 4080 | RTX 4090 | RTX 5080 | RTX 5090 |
|---|---|---|---|---|---|
| eo against mont32 (phase-1 kernel) | +42.8% [42.4, 44.5] (6) | +42.3% [42.3, 43.0] (2) | +43.0% [42.5, 43.2] (3) | +30.1% [27.0, 30.4] (6) | +30.1% [25.5, 30.4] (3) |
| shoup against eo | −17.9% [−21.0, −15.6] (4) | +22.7% [22.3, 23.1] (1) | +22.5% [21.8, 25.4] (3) | +15.8% [15.3, 15.8] (2) | +12.9% (1) |
| shoup: `pipe` against the plain key check | +37.0% [33.2, 38.9] (3) | — | +9.1% [7.8, 10.5] (2) | +4.4% (1) | — |
| shoup: `pipe_csb_fence` against plain | +75.7% (1) | — | +16.2% (1) | — | — |
| shoup: no key check against plain | +75.3% (1) | — | +13.0% [12.6, 13.5] (2) | +6.5% (1) | — |
| New default against old default | +48.3% (1) | — | +16.6% (1) | +4.4% (1) | — |
<!-- source: data/p2.json p2_kernel_gains; facts/perf/data/kernel_gains.csv -->
<!-- facts: p2.kg.eo_mont32_3090, p2.kg.eo_mont32_3090_lo, p2.kg.eo_mont32_3090_hi, p2.kg.eo_mont32_3090_boxes, p2.kg.eo_mont32_4080, p2.kg.eo_mont32_4080_lo, p2.kg.eo_mont32_4080_hi, p2.kg.eo_mont32_4090, p2.kg.eo_mont32_4090_lo, p2.kg.eo_mont32_4090_hi, p2.kg.eo_mont32_5080, p2.kg.eo_mont32_5080_lo, p2.kg.eo_mont32_5080_hi, p2.kg.eo_mont32_5090, p2.kg.eo_mont32_5090_lo, p2.kg.eo_mont32_5090_hi, p2.kg.shoup_eo_3090, p2.kg.shoup_eo_3090_lo, p2.kg.shoup_eo_3090_hi, p2.kg.shoup_eo_4080, p2.kg.shoup_eo_4080_lo, p2.kg.shoup_eo_4080_hi, p2.kg.shoup_eo_4090, p2.kg.shoup_eo_4090_lo, p2.kg.shoup_eo_4090_hi, p2.kg.shoup_eo_5080, p2.kg.shoup_eo_5080_lo, p2.kg.shoup_eo_5080_hi, p2.kg.shoup_eo_5090, p2.kg.pipe_3090, p2.kg.pipe_3090_lo, p2.kg.pipe_3090_hi, p2.kg.pipe_4090, p2.kg.pipe_4090_lo, p2.kg.pipe_4090_hi, p2.kg.pipe_5080, p2.kg.pcf_3090, p2.kg.pcf_4090, p2.kg.nolookup_shoup_3090, p2.kg.nolookup_shoup_4090, p2.kg.nolookup_shoup_4090_lo, p2.kg.nolookup_shoup_4090_hi, p2.kg.nolookup_shoup_5080, p2.kg.auto_3090, p2.kg.pf_4090 -->

A gain of a few percent on one box can be drift. Back-to-back repeats on one box agree to 0.04–0.9%; the same card and kernel differ across boxes by a 2.7% coefficient of variation (RTX 5080 and 3090, six boxes each), 6% on the 4090 and 15% on the 5090, whose Salad box ran at lower clocks; and one RTX 5080 box changed speed by 17% between two repeats of the same schedule. The large gains (eo, shoup, the 3090's lookup schedules) repeat on every box probed; the 5080's `pipe` gain and every single-box row in [[tab:P2-T5]] do not have that support. <!-- facts: p2.kg.repeat_lo, p2.kg.repeat_hi, p2.kg.box_cv, p2.kg.box_cv_4090, p2.kg.box_cv_5090, p2.kg.drift_box -->

### Ideas researched and dropped {#p2-dropped}

Tensor cores were researched at the desk and dropped. No published work does 2048-bit modular multiplication on tensor cores; on these consumer cards the int8 tensor throughput per SM is about equal to the 32-bit multiply-add throughput once the 16 times wider operands are counted; batching the chains as a matrix product needs about 1.6 times the work of the current kernel, with the carries and the hash still on the ordinary cores. The estimate was 0.8 to 1.3 times the current rate after weeks of work (projected), not worth a round. A cheaper hash was dropped for the reason above, and a 28-bit-limb product (`r28`, phase 1) stayed slower on Ampere and Ada. <!-- facts: p2.kg.tensor_width, p2.kg.tensor_work, p2.kg.tensor_lo, p2.kg.tensor_hi, p2.modulus_bits, p2.bits32, p2.r28_bits -->

### Live confirmation {#p2-kernel-live}

<!-- finding: Live in-task rates confirmed the large probe gains (RTX 3090 ×1.70, RTX 5080 shoup ×1.16) and left the 5080's 4% `pipe` gain barely distinguishable from zero. -->

The probe predicts a kernel's gain on one box; a run observes it over a fleet of other boxes. [[tab:P2-T6]] sets the two side by side and [[fig:P2-F2]] draws them.

<!-- table: P2-T6 | In-task rate per card between runs (measured), median over machines, with the bootstrap 95% interval of the ratio, against the probe's paired gain for the same change. Live ratios also carry any change in the host population. -->
| Card, vendor | Change | Runs | Machines | In-task rate before → after (tries/s) | Live ratio [95%] | Probe ratio |
|---|---|---|---|---|---|---|
| RTX 5080, Salad | eo → shoup | P1-D56 → D2 | 5 → 37 | 2^29.18 → 2^29.40 | 1.16 [1.08, 1.26] | 1.16 |
| RTX 5080, Vast | eo → shoup, plus unverified and bid hosts | P1-D56 → D2 | 15 → 11 | 2^29.08 → 2^29.40 | 1.25 [1.14, 1.28] | 1.16 |
| RTX 5080, Salad | same kernel, other boxes | D2 → D4 | 37 → 24 | 2^29.40 → 2^29.39 | 0.99 [0.96, 1.04] | 1 |
| RTX 5080, Salad | plain key check → `pipe` | D4 → D5 | 24 → 32 | 2^29.39 → 2^29.45 | 1.04 [1.00, 1.09] | 1.04 |
| RTX 3090, Salad | eo → shoup with `pipe_csb_fence` | D4 → D5 | 32 → 28 | 2^28.29 → 2^29.05 | 1.70 [1.59, 1.75] | 1.48 |
<!-- source: data/p2.json p2_kernel_gains; facts/perf/data/live_rate_changes.csv, kernel_gains.csv -->
<!-- facts: p2.live.salad5080_shoup_n_from, p2.live.salad5080_shoup_n_to, p2.live.salad5080_shoup_log2_from, p2.live.salad5080_shoup_log2_to, p2.live.salad5080_shoup, p2.live.salad5080_shoup_lo, p2.live.salad5080_shoup_hi, p2.kg.shoup_eo_5080_ratio, p2.live.vast5080_shoup_n_from, p2.live.vast5080_shoup_n_to, p2.live.vast5080_shoup_log2_from, p2.live.vast5080_shoup_log2_to, p2.live.vast5080_shoup, p2.live.vast5080_shoup_lo, p2.live.vast5080_shoup_hi, p2.live.salad5080_same_n_from, p2.live.salad5080_same_n_to, p2.live.salad5080_same_log2_from, p2.live.salad5080_same_log2_to, p2.live.salad5080_same, p2.live.salad5080_same_lo, p2.live.salad5080_same_hi, p2.live.salad5080_pipe_n_from, p2.live.salad5080_pipe_n_to, p2.live.salad5080_pipe_log2_from, p2.live.salad5080_pipe_log2_to, p2.live.salad5080_pipe, p2.live.salad5080_pipe_lo, p2.live.salad5080_pipe_hi, p2.kg.pipe_5080_ratio, p2.live.salad3090_new_n_from, p2.live.salad3090_new_n_to, p2.live.salad3090_new_log2_from, p2.live.salad3090_new_log2_to, p2.live.salad3090_new, p2.live.salad3090_new_lo, p2.live.salad3090_new_hi, p2.kg.auto_3090_ratio -->

<!-- figure: P2-F2 -->

The Salad RTX 3090 gained more live (1.70) than on its one probe box (1.48), and the Vast RTX 5080 more than the paired probe gain (1.25 against 1.16), because the host populations changed between the runs: the Salad 5080 population was stable from D2 to D4 (0.99, interval 0.96–1.04), Vast's was not. A sustained in-task rate is also lower than the short benchmark a task runs at its own start on the same box: in-task rates were 0.77–0.90 of it (median per card and run), that is, the start-up benchmark reads 11–31% high, and the first and last epochs of a 26–30 minute task agree to within 0.2%, so heat is not the cause; the cause was not established. Correctness held through every change: 309 GPU-against-CPU comparisons on 10 card models were all equal, 117 of them under the lookup schedules, but every such check runs on a 128-key table at D=16, and the full 4.2-million-key table was checked only through a host replica of the GPU lookup. <!-- facts: p2.live.salad3090_new, p2.kg.auto_3090_ratio, p2.live.vast5080_shoup, p2.kg.shoup_eo_5080_ratio, p2.live.salad5080_same, p2.live.salad5080_same_lo, p2.live.salad5080_same_hi, p2.kg.inTask_over_autotune_lo, p2.kg.inTask_over_autotune_hi, p2.kg.probe_above_lo, p2.kg.probe_above_hi, p2.kg.task_epoch_drift, p2.kg.gpu_cpu_comparisons, p2.kg.gpu_cpu_models, p2.kg.gpu_cpu_lookup, p2.kg.check1_keys, p2.kg.check1_D, p2.task_minutes_lo, p2.task_minutes_hi, p2.law.K_million -->

## Hardware probes and price per try {#p2-hardware}

<!-- finding: Salad's batch tier beat Vast on every card compared on both, and on the new kernel the Salad RTX 3090 gave the cheapest tries on every basis, at $0.050 per 2^40 tries in-task. -->

### Probes against the desk estimates {#p2-probes}

Workstream A first estimated every rentable card at the desk, from the rule rate = k × SMs × boost clock calibrated on the RTX 4080 and 5080 (the multiplication is bound by 32-bit multiply-add issue, 64 per clock per SM on every architecture considered). Data-centre cards came out 2–10 times worse per dollar and were not probed; AMD cards would need a rewrite of the carry chains. Then 21 probe runs (15 launched, $1.12 accounted) measured 11 card and vendor pairs on the eo kernel. [[tab:P2-T7]] and [[fig:P2-F3]] give the result. <!-- facts: p2.desk.imad_per_clk, p2.desk.dc_worse_lo, p2.desk.dc_worse_hi, p2.ws.a.runs, p2.runs.probes_launched, p2.ws.a.accounted, p2.hw.pairs, p2.bits32 -->

<!-- table: P2-T7 | Hardware probes on the eo kernel (measured): billed $/h (Salad: batch list price, assumed), probe rate of the full step at D=52, and machine dollars per 2^40 tries on the probe rate (derived; machine time only). Desk error = desk estimate against the probe. Probes read 11–31% above sustained in-task rates. -->
| Card | Vendor | $/h | Probe rate (tries/s) | $ per 2^40 tries, probe | Desk estimate error |
|---|---|---:|---|---:|---|
| RTX 5080 | Salad | 0.150 | 2^29.48 | 0.061 | calibration card |
| RTX 3090 | Salad | 0.090 | 2^28.58 | 0.068 | −2% / +1% (both 3090s) |
| RTX 5090 | Salad | 0.250 | 2^29.92 | 0.075 | −22% (lower clocks) |
| RTX 4070 Ti | Vast | 0.137 | 2^28.72 | 0.094 | −1% |
| RTX 5090 | Vast | 0.458 | 2^30.39 | 0.099 | +8% |
| RTX 3080 | Vast | 0.102 | 2^28.19 | 0.102 | −10% |
| RTX 4090 | Vast | 0.355 | 2^29.82 | 0.115 | +1% |
| RTX 3090 | Vast | 0.150 | 2^28.54 | 0.117 | −2% / +1% |
| RTX 5060 Ti | Vast | 0.102 | 2^27.96 | 0.119 | −10% |
| RTX 4070 Ti Super | Vast | 0.168 | 2^28.64 | 0.123 | −16% |
| RTX 5070 Ti | Vast | 0.155 | 2^28.12 | 0.162 | −47% (one throttled host, probed twice) |
<!-- source: data/p2.json p2_probe_price; facts/perf/data/kernel_probe_rates.csv; research/20-live-tasks/hardware-probes.md section 4 -->
<!-- facts: p2.pp.5080_salad_usd40, p2.pp.3090_salad_usd40, p2.pp.5090_salad_usd40, p2.pp.4070ti_vast_usd40, p2.pp.5090_vast_usd40, p2.pp.3080_vast_usd40, p2.pp.4090_vast_usd40, p2.pp.3090_vast_usd40, p2.pp.5060ti_vast_usd40, p2.pp.4070tisuper_vast_usd40, p2.pp.5070ti_vast_usd40, p2.desk_err.3090_lo, p2.desk_err.3090_hi, p2.desk_err.5090_salad, p2.desk_err.4070ti, p2.desk_err.5090_vast, p2.desk_err.3080, p2.desk_err.4090, p2.desk_err.5060ti, p2.desk_err.4070tisuper, p2.desk_err.5070ti, p2.kg.probe_above_lo, p2.kg.probe_above_hi -->

<!-- figure: P2-F3 -->

The desk model held to about ±15% except where a host's clocks differed (the Salad 5090 ran at 2,017 MHz against 2,542 on Vast, a 28% rate gap on one card model). The vendor mattered more than the card: every card does about the same work per SM per clock, so the price separates them, and Salad's batch tier was the cheaper of the two vendors for both cards probed on both (RTX 3090 and 5090). No GPU result differed from the CPU on any card, including the first runs of these kernels on Ampere (RTX 3090 and RTX 3080). The probe harness could not force its mid-range switch on cards above about 96 SMs (RTX 4090, 5090); the kernel round fixed that harness limit later, and the check then passed on both. <!-- facts: p2.desk_err.band, p2.hw.5090_salad_mhz, p2.hw.5090_vast_mhz, p2.hw.5090_gap, p2.kg.check1_sm_limit -->

### Price per 2^40 tries in the runs {#p2-price}

The probe ranks cards by a short benchmark on one box; the D=56 runs price whole fleets. [[tab:P2-T8]] and [[fig:P2-F4]] give the cost per try of each card, vendor and kernel in D2, D4 and D5 on the four bases. [[fig:P2-F5]] shows the per-machine rates behind them: machines of one card and vendor differed by 4–12% (coefficient of variation), while one machine's tasks agreed to within 0.1%, so the spread is between boxes, not over time. <!-- facts: p2.rate.machine_cv_lo, p2.rate.machine_cv_hi, p2.rate.task_cv_max -->

<!-- table: P2-T8 | Dollars per 2^40 tries by card, vendor and kernel in the phase-2 D=56 runs (derived), on four bases, with bootstrap 95% intervals over machines in brackets. Tail = 1,860 s per Salad machine, 600 s per Vast machine (assumed). Salad $/h assumed = list price. Machines: rented / with a measured rate. -->
| Card, vendor, kernel (run) | Machines | $/h | In-task rate (tries/s) | In-task | All rented time | + 1 × tail | + 2 × tail |
|---|---|---:|---|---|---|---:|---:|
| RTX 3090 Salad, shoup + `pipe_csb_fence` (D5) | 31 / 28 | 0.090 | 2^29.05 | 0.050 [0.049, 0.051] | 0.057 [0.055, 0.059] | 0.073 | 0.089 |
| RTX 5080 Salad, shoup + `pipe` (D5) | 47 / 32 | 0.150 | 2^29.45 | 0.063 [0.061, 0.064] | 0.072 [0.070, 0.076] | 0.100 | 0.127 |
| RTX 5090 Salad, shoup (D4) | 18 / 14 | 0.250 | 2^30.16 | 0.063 [0.058, 0.066] | 0.079 [0.072, 0.089] | 0.119 | 0.160 |
| RTX 5080 Salad, shoup (D4) | 30 / 24 | 0.150 | 2^29.39 | 0.064 [0.062, 0.066] | 0.070 [0.068, 0.073] | 0.096 | 0.122 |
| RTX 5080 Salad, shoup (D2) | 38 / 37 | 0.150 | 2^29.40 | 0.065 [0.063, 0.066] | 0.074 [0.072, 0.076] | 0.104 | 0.134 |
| RTX 3090 Salad, eo (D4) | 34 / 32 | 0.090 | 2^28.29 | 0.083 [0.080, 0.086] | 0.089 [0.087, 0.092] | 0.116 | 0.142 |
| RTX 5080 Vast, shoup (D2) | 18 / 11 | 0.223 | 2^29.40 | 0.093 [0.085, 0.100] | 0.118 [0.106, 0.139] | 0.139 | 0.161 |
<!-- source: data/p2.json p2_card_price; facts/perf/data/card_value.csv (× 1.0995) -->
<!-- facts: p2.cp.d5_3090_salad.machines, p2.cp.d5_3090_salad.machines_rate, p2.cp.d5_3090_salad.dph, p2.rate.d5_3090_salad_log2, p2.cp.d5_3090_salad.intask, p2.cp.d5_3090_salad.intask_lo, p2.cp.d5_3090_salad.intask_hi, p2.cp.d5_3090_salad.rented, p2.cp.d5_3090_salad.rented_lo, p2.cp.d5_3090_salad.rented_hi, p2.cp.d5_3090_salad.tail1, p2.cp.d5_3090_salad.tail2, p2.cp.d5_5080_salad.intask, p2.cp.d5_5080_salad.rented, p2.cp.d5_5080_salad.tail1, p2.cp.d5_5080_salad.tail2, p2.rate.d5_5080_salad_log2, p2.cp.d4_5090_salad.intask, p2.cp.d4_5090_salad.rented, p2.cp.d4_5090_salad.tail1, p2.cp.d4_5090_salad.tail2, p2.rate.d4_5090_salad_log2, p2.cp.d4_5080_salad.intask, p2.cp.d4_5080_salad.tail1, p2.rate.d4_5080_salad_log2, p2.cp.d2_5080_salad.intask, p2.cp.d2_5080_salad.tail1, p2.rate.d2_5080_salad_log2, p2.cp.d4_3090_salad.intask, p2.cp.d4_3090_salad.tail1, p2.rate.d4_3090_salad_log2, p2.cp.d2_5080_vast.intask, p2.cp.d2_5080_vast.rented, p2.cp.d2_5080_vast.tail1, p2.cp.d2_5080_vast.tail2, p2.cp.d2_5080_vast.dph, p2.rate.d2_5080_vast_log2 -->

<!-- figure: P2-F4 -->

<!-- figure: P2-F5 -->

Three readings follow. First, the Salad RTX 3090 on the new kernel is first on every basis, and the kernel moved it from last but one (eo, $0.083 in-task in D4) to first ($0.050). Second, how far it leads the Salad RTX 5080 depends on the tail nobody measured: a Salad 3090 ends on its own about five times as often (0.28 against 0.06 per machine-hour), so over a long run it pays boot, start-up and tail five times as often, and its lead falls from 20.5% with no tail to 12% at the assumed 1,860 s and 3% at twice that (derived, renewal model). Third, Vast cost 1.3–1.7 times Salad for the same card (1.44 in-task in D2; 1.34 with tails); the phase-2 report's 1.5–1.9 came from probes. The Salad 5090 is second in-task but falls to fifth of the seven on all rented time: its machines lived a median of 1.0 hour and 4 of 18 ended on their own. <!-- facts: p2.cp.d4_3090_salad.intask, p2.cp.d5_3090_salad.intask, p2.churn.ratio, p2.churn.3090_rate, p2.churn.5080_rate, p2.lead3090.tail0, p2.lead3090.tail1, p2.lead3090.tail2, p2.salad_tail_s, p2.vast_over_salad_lo, p2.vast_over_salad_hi, p2.vast_over_salad_d2_intask, p2.vast_over_salad_d2_tail, p2.vast_over_salad_report_lo, p2.vast_over_salad_report_hi, p2.rate.d4_5090_salad_life_h, p2.hw.5090_self_ended, p2.d4.rented_5090 -->

## Runs D1–D5 {#p2-runs}

<!-- finding: Every run reached its goal and every solution re-verified; D2 finished at the 59th percentile of the time simulated for its fleet, while D4 and D5 needed 1.60 and 1.69 times the mean tries and finished at the 99th. -->

The five end-to-end runs tested the vendor work and the kernels at scale (workstream D). No completion time was projected before any of them: the budgets and the timeouts were the only numbers set in advance, so completion time is compared with the time simulated afterwards for the fleet each run actually had. [[tab:P2-T9]] sets every run against the law, its simulated time and its budget; [[fig:P2-F7]] follows the D=56 runs' solved groups through time against the expected count for the tries they searched, and [[fig:P2-F9]] puts their run times against the simulation. <!-- facts: p2.d2.sim_pct, p2.d4.tries_over_EW, p2.d5.tries_over_EW, p2.d4.sim_pct, p2.d5.sim_pct -->

<!-- table: P2-T9 | D1–D5, expected against observed. Tries / E[W] with the law's CDF at that value; effective / mean need = the audit's calibrated effective tries over the mean need, with its percentile; simulated time for each fleet as run (mean, 5th–95th percentile). D1 and D3 finished no task, so their tries are estimated from rates borrowed from other runs (est.); they were not simulated. -->
| Run | D | Tries searched | Tries / E[W] (CDF) | Effective / mean need (percentile) | Goal clock (min) | Simulated (min) | Loop clock (min) | Estimated share of tries | Accounted / budget ($) |
|---|---:|---|---|---|---:|---|---:|---:|---|
| D1 | 52 | 2^42.71 (est.) | 0.80 (0.11) est. | — | 9.2 | not simulated | 11.9 | 100% | 3.98 / 10 |
| D2 | 56 | 2^47.00 | 0.98 (0.53) | 1.01 (59th) | 78.0 | 77.8 (60.9–102.6) | 81.0 | 26.5% | 14.31 / 25 |
| D3 | 52 | 2^42.67 (est.) | 0.78 (0.08) est. | — | 11.2 | not simulated | 12.8 | 100% | 2.55 / 5 |
| D4 | 56 | 2^47.70 | 1.60 (0.991) | 1.56 (99th) | 150.7 | 107.5 (87.6–135.5) | 153.3 | 17.4% | 22.74 / 35 |
| D5 | 56 | 2^47.78 | 1.69 (0.995) | 1.53 (99th) | 148.3 | 101.4 (80.0–132.9) | 151.2 | 20.5% | 19.58 / 30 |
<!-- source: data/p2.json p2_expected_observed; facts/perf/data/run_summary.csv, facts/stats/data/luck_runtime_quantiles.csv -->
<!-- facts: p2.d1.log2_tries_searched, p2.d1.tries_over_EW, p2.d1.model_cdf, p2.d1.goal_min, p2.d1.loop_min, p2.d1.est_share_pct, p2.d1.accounted, p2.d1.budget, p2.d2.log2_tries_searched, p2.d2.tries_over_EW, p2.d2.model_cdf, p2.d2.eff_over_need, p2.d2.sim_pct, p2.d2.goal_min, p2.d2.sim_min, p2.d2.sim_q05, p2.d2.sim_q95, p2.d2.loop_min, p2.d2.est_share_pct, p2.d2.accounted, p2.d2.budget, p2.d3.log2_tries_searched, p2.d3.tries_over_EW, p2.d3.model_cdf, p2.d3.goal_min, p2.d3.loop_min, p2.d3.est_share_pct, p2.d3.accounted, p2.d3.budget, p2.d4.log2_tries_searched, p2.d4.tries_over_EW, p2.d4.model_cdf, p2.d4.eff_over_need, p2.d4.sim_pct, p2.d4.goal_min, p2.d4.sim_min, p2.d4.sim_q05, p2.d4.sim_q95, p2.d4.loop_min, p2.d4.est_share_pct, p2.d4.accounted, p2.d4.budget, p2.d5.log2_tries_searched, p2.d5.tries_over_EW, p2.d5.model_cdf, p2.d5.eff_over_need, p2.d5.sim_pct, p2.d5.goal_min, p2.d5.sim_min, p2.d5.sim_q05, p2.d5.sim_q95, p2.d5.loop_min, p2.d5.est_share_pct, p2.d5.accounted, p2.d5.budget -->

<!-- figure: P2-F7 -->

<!-- figure: P2-F9 -->

Every run reached its goal, `check_chain` re-derived every accepted solution with no error, the referee judged no claim invalid or duplicate, and every run stayed inside its budget, at 40–65% of it. The rotate design held at fleet scale: 1.01–1.09 messages per solution. Two further checks set observed against expected per card. [[tab:P2-T10]] compares each card's in-task rate with the probe of the same kernel; [[tab:P2-T11]] compares the matches verified tasks found with the matches their own measured tries should have found. <!-- facts: p2.d1.spend_over_budget_pct, p2.d4.spend_over_budget_pct, p2.d5.msgs_per_solution, p2.d1.msgs_per_solution -->

<!-- table: P2-T10 | In-task rate per card against the probe (measured; derived ratios). Probe = median over probed boxes of the same kernel and schedule; same-box start-up = the task's own short benchmark at its start, median over the card's tasks. D1 and D3 finished no task. -->
| Run | Card, vendor, kernel | Machines with a rate | In-task rate [95%] (tries/s) | Probe (tries/s) | In-task / probe | In-task / same-box start-up |
|---|---|---:|---|---|---:|---:|
| D2 | RTX 5080 Salad, shoup | 37 | 2^29.40 [29.35, 29.43] | 2^29.58 | 0.89 | 0.84 |
| D2 | RTX 5080 Vast, shoup | 11 | 2^29.40 [29.39, 29.43] | 2^29.58 | 0.88 | 0.84 |
| D4 | RTX 3090 Salad, eo | 32 | 2^28.29 [28.25, 28.38] | 2^28.60 | 0.81 | 0.79 |
| D4 | RTX 5080 Salad, shoup | 24 | 2^29.39 [29.36, 29.44] | 2^29.58 | 0.88 | 0.83 |
| D4 | RTX 5090 Salad, shoup | 14 | 2^30.16 [30.08, 30.31] | 2^30.59 (one Vast box) | 0.74 | 0.88 |
| D5 | RTX 3090 Salad, shoup + `pipe_csb_fence` | 28 | 2^29.05 [29.03, 29.08] | 2^29.12 (one Vast box) | 0.95 | 0.90 |
| D5 | RTX 5080 Salad, shoup + `pipe` | 32 | 2^29.45 [29.43, 29.49] | 2^29.66 | 0.87 | 0.83 |
<!-- source: facts/perf/data/card_value.csv, kernel_rates_by_card.csv -->
<!-- facts: p2.rate.d2_5080_salad_n, p2.rate.d2_5080_salad_log2, p2.rate.d2_5080_salad_log2_lo, p2.rate.d2_5080_salad_log2_hi, p2.vsprobe.d2_5080_salad_probe_log2, p2.vsprobe.d2_5080_salad, p2.rate.d2_5080_salad_over_autotune, p2.rate.d2_5080_vast_n, p2.rate.d2_5080_vast_log2, p2.rate.d2_5080_vast_log2_lo, p2.rate.d2_5080_vast_log2_hi, p2.vsprobe.d2_5080_vast, p2.rate.d2_5080_vast_over_autotune, p2.rate.d4_3090_salad_n, p2.rate.d4_3090_salad_log2, p2.rate.d4_3090_salad_log2_lo, p2.rate.d4_3090_salad_log2_hi, p2.vsprobe.d4_3090_salad_probe_log2, p2.vsprobe.d4_3090_salad, p2.rate.d4_3090_salad_over_autotune, p2.rate.d4_5080_salad_n, p2.rate.d4_5080_salad_log2, p2.rate.d4_5080_salad_log2_lo, p2.rate.d4_5080_salad_log2_hi, p2.vsprobe.d4_5080_salad, p2.rate.d4_5080_salad_over_autotune, p2.rate.d4_5090_salad_n, p2.rate.d4_5090_salad_log2, p2.rate.d4_5090_salad_log2_lo, p2.rate.d4_5090_salad_log2_hi, p2.vsprobe.d4_5090_salad_probe_log2, p2.vsprobe.d4_5090_salad, p2.rate.d4_5090_salad_over_autotune, p2.rate.d5_3090_salad_n, p2.rate.d5_3090_salad_log2, p2.rate.d5_3090_salad_log2_lo, p2.rate.d5_3090_salad_log2_hi, p2.vsprobe.d5_3090_salad_probe_log2, p2.vsprobe.d5_3090_salad, p2.rate.d5_3090_salad_over_autotune, p2.rate.d5_5080_salad_n, p2.rate.d5_5080_salad_log2, p2.rate.d5_5080_salad_log2_lo, p2.rate.d5_5080_salad_log2_hi, p2.vsprobe.d5_5080_salad_probe_log2, p2.vsprobe.d5_5080_salad, p2.rate.d5_5080_salad_over_autotune -->

<!-- table: P2-T11 | Matches found by verified tasks against the law (derived): expected = each task's own measured tries × the keys open in its view / 2^56; Poisson 95% interval on the ratio. The phase with one group open is left out (a task that hits the last group is cut off before it can finish). -->
| Run | Card | Kernel | Observed | Expected | Observed / expected [95%] |
|---|---|---|---:|---:|---|
| D2 | RTX 5080 | shoup, plain | 951 | 919.9 | 1.034 [0.969, 1.102] |
| D4 | RTX 3090 | eo, plain | 442 | 456.5 | 0.968 [0.880, 1.063] |
| D4 | RTX 5080 | shoup, plain | 345 | 347.2 | 0.994 [0.892, 1.104] |
| D4 | RTX 5090 | shoup, plain | 132 | 135.6 | 0.973 [0.814, 1.154] |
| D5 | RTX 3090 | shoup, `pipe_csb_fence` | 460 | 468.8 | 0.981 [0.894, 1.075] |
| D5 | RTX 5080 | shoup, `pipe` | 410 | 443.8 | 0.924 [0.837, 1.018] |
<!-- source: facts/stats/findings.md section 1; facts/stats/claims.csv rows H2-* -->
<!-- facts: p2.detect.d2_5080_n, p2.detect.d2_5080_exp, p2.detect.d2_5080, p2.detect.d2_5080_lo, p2.detect.d2_5080_hi, p2.detect.d4_3090_n, p2.detect.d4_3090_exp, p2.detect.d4_3090, p2.detect.d4_3090_lo, p2.detect.d4_3090_hi, p2.detect.d4_5080_n, p2.detect.d4_5080_exp, p2.detect.d4_5080, p2.detect.d4_5080_lo, p2.detect.d4_5080_hi, p2.detect.d4_5090_n, p2.detect.d4_5090_exp, p2.detect.d4_5090, p2.detect.d4_5090_lo, p2.detect.d4_5090_hi, p2.detect.d5_3090_n, p2.detect.d5_3090_exp, p2.detect.d5_3090, p2.detect.d5_3090_lo, p2.detect.d5_3090_hi, p2.detect.d5_5080_n, p2.detect.d5_5080_exp, p2.detect.d5_5080, p2.detect.d5_5080_lo, p2.detect.d5_5080_hi -->

In-task rates sat 5–26% below the probe of the same kernel, mostly the start-up gap described above; the RTX 5090's 0.74 is a Salad box against a Vast box at higher clocks. Every card and kernel found matches at the law's rate within its interval (pooled over the four D=56 rotate runs, 3,765 matches against 3,842 expected, 0.980 [0.949, 1.012]), so misses of more than about 5% are excluded while many groups were open. <!-- facts: p2.vsprobe.d5_3090_salad, p2.vsprobe.d4_5090_salad, p2.detect.pooled, p2.detect.pooled_lo, p2.detect.pooled_hi, p2.vsprobe.below_lo, p2.vsprobe.below_hi, p2.detect.pooled_obs, p2.detect.pooled_exp, p2.detect.miss_bound -->

### D1: the vendor work at D=52 {#p2-d1}

D1 (ruling R-L28, 19:59–20:11 UTC) asked for 40 RTX 5080s on Salad batch and Vast with bids and unverified hosts, on the phase-1 eo kernel, to measure the vendor gains early. It rented 41 machines from 44 rent decisions within 5 minutes (33 Salad, 8 Vast of which 3 bids) and solved all 1,024 groups in 9.2 minutes on the goal clock, against 15.8 for the phase-1 scale run of 32 Salad machines. No task finished before the goal, so the tries (0.80 E[W]) and rates are estimates borrowed from other runs, and the early solve curve sat at 0.65 of the law at the 128th solution, which shows the borrowed start-up lags do not fit: use D1 for cost only. It spent $3.98 of $10, of which $1.17 was machine time and $2.81 assumed tails (71%; Salad $2.56). Five machines were still booting at the goal. Projection before the run: not recorded. Rate against the probe: not measured. <!-- facts: p2.d1.start_utc, p2.d1.end_utc, p2.d1.asked, p2.d1.rented, p2.d1.rent_decisions, p2.d1.salad_ramp_min, p2.d1.rented_salad, p2.d1.rented_vast, p2.d1.bids, p2.d1.goal_min, p2.scale.goal_min, p2.d1.tries_over_EW, p2.d1.model_at_128, p2.d1.accounted, p2.d1.budget, p2.d1.machine, p2.d1.tail, p2.d1.tail_share_pct, p2.d1.tail_salad, p2.d1.cut_short, p2.law.N, p2.salad.scale_machines, p2.sol.k128 -->

### D2: the first D=56 run on the new stack {#p2-d2}

D2 (ruling R-L29, 20:34–21:55 UTC) ran 48 RTX 5080s on Salad batch and Vast bids with shoup. It had 48 machines rented within 3 minutes and 44 searching by minute 10; four Vast dead launches held slots for about 21 minutes each. It solved all groups in 78.0 minutes on the goal clock (81.0 on the loop clock) after 0.98 E[W] tries, at the 59th percentile of the 77.8 minutes simulated for its fleet: an ordinary draw. The fleet averaged 2^34.81 tries/s over the goal clock and 2^34.87 after the ramp. In-task, a Salad and a Vast RTX 5080 ran at the same rate (2^29.40 each). It spent $14.31 of $25: $10.73 of machine time and $3.58 of assumed tails (25%). Against the phase-1 D=56 run (312.6 minutes) D2 was 4.0 times faster on one clock; luck-free, each fleet's own time to search E[W] tries gives 2.6 times (210 against 80 minutes) and the simulation 2.8 times. Of the logarithm of the 4.0, machine count was 63% (48 asked against 20 held by phase 1's cap bug: mostly a choice, not new supply), tries needed 30%, per-card speed 12%, and a lower searching share took back 6%. <!-- facts: p2.d2.start_utc, p2.d2.end_utc, p2.d2.asked, p2.d2.rent48_min, p2.d2.searching_min10, p2.vast.d2_dead, p2.d2.dead_slot_min, p2.d2.goal_min, p2.d2.loop_min, p2.d2.tries_over_EW, p2.d2.sim_pct, p2.d2.sim_min, p2.d2.log2_agg_rate, p2.d2.log2_rate_after_ramp, p2.rate.d2_5080_salad_log2, p2.rate.d2_5080_vast_log2, p2.d2.accounted, p2.d2.budget, p2.d2.machine, p2.d2.tail, p2.d2.tail_share_pct, p2.p1.goal_min, p2.p1d2.speedup_goal, p2.p1.EW_fleet_min, p2.d2.EW_fleet_min, p2.p1d2.speedup_luckfree_lo, p2.p1d2.speedup_luckfree_hi, p2.p1d2.share_machines, p2.p1.cap, p2.p1d2.share_luck, p2.p1d2.share_kernel, p2.p1d2.share_searching, p2.d2.minute10 -->

### D3: Vast RTX 5090 bids only {#p2-d3}

D3 (ruling R-L30, 20:35–20:47 UTC, beside D2) ran 16 RTX 5090s on Vast, bids and unverified hosts only, with shoup, to measure the fastest card and the bid opt-in at scale. It rented 21 machines (14 bid rentals, 12 unverified hosts, no dead launch; ready 55–231 s), saw six bids preempted, five of them within about 6 minutes, and still solved all groups in 11.2 minutes on the goal clock. Eight machines still booting at the goal cost $0.90 of its $2.55 (35%). No task finished, so its tries are estimated (0.78 E[W]) and its in-task rate is unmeasured; on the probe the Vast 5090 costs $0.099 per 2^40 tries, more than any Salad card, so bids make it usable but not cheap. Spend $2.55 of $5. <!-- facts: p2.d3.start_utc, p2.d3.end_utc, p2.d3.asked, p2.d3.rented, p2.d3.bids, p2.vast.d3_unverified_hosts, p2.d3.dead_launch, p2.vast.d3_ready_lo, p2.vast.d3_ready_hi, p2.d3.preempted, p2.vast.d3_preempt_spend, p2.vast.d3_preempt_min, p2.d3.goal_min, p2.d3.cut_short, p2.d3.cut_short_usd, p2.d3.accounted, p2.vast.d3_cut_short_share_pct, p2.d3.tries_over_EW, p2.pp.5090_vast_usd40, p2.d3.budget -->

### D4: the optimiser on mixed Salad cards {#p2-d4}

D4 (ruling of 23:18 UTC; 23:18–01:52) was the plan's last untested item: optimise mode on Salad batch only, up to 48 machines over RTX 3090, 5080, 5090 and 4090, with shoup except on the 3090. With no measured rates yet, the optimiser opened with the cheapest card per hour and rented 24 RTX 3090s in the first tick (34 over the run); on the old kernel the 3090 was the dearest card per try. Once rates were measured it swapped 14 idle 3090s for 5080s and 5090s (predicted 1.8–2.6 times faster per slot), but only as their tasks ended, and a 2^40-try task takes a 3090 about 55 minutes. So 51% of D4's searching ran on 3090s, and the fleet ran at 2^34.32 tries/s in minutes 10–60 against 2^34.95 in its last 30 minutes ([[fig:P2-F8]]). <!-- facts: p2.d4.start_utc, p2.d4.end_utc, p2.d4.asked, p2.d4.opening_3090, p2.d4.opening_3090_max, p2.d4.optimiser_swapped, p2.d4.optimiser_pred_lo, p2.d4.optimiser_pred_hi, p2.log2_work_task, p2.d4.task_min_3090, p2.d4.share_3090_search_pct, p2.d4.log2_rate_after_ramp, p2.d4.log2_rate_last30, p2.d4.window_lo, p2.d4.window_hi, p2.d4.window_last -->

<!-- figure: P2-F8 -->

D4 solved all groups in 150.7 minutes after 1.60 E[W] tries; its fleet's simulated time was 107.5 minutes (87.6–135.5), so it finished at the 99th percentile. Its last group alone took 2,034 s, 33.9 minutes against an expected 12.2 (P = 0.06). It spent $22.74 of $35: $16.42 of machine time over 121.3 machine-hours and $6.31 of assumed Salad tail (28%). Every card found matches at the law's rate ([[tab:P2-T11]]). Its tries were slightly cheaper than D2's on machine dollars ($0.079 against $0.084 per 2^40 tries searched) because Salad hours cost less. <!-- facts: p2.d4.goal_min, p2.d4.tries_over_EW, p2.d4.sim_min, p2.d4.sim_q05, p2.d4.sim_q95, p2.d4.sim_pct, p2.d4.last_group_s, p2.d4.last_group_obs_min, p2.d4.last_group_exp_min, p2.d4.last_group_p, p2.d4.accounted, p2.d4.budget, p2.d4.machine, p2.d4.machine_h, p2.d4.tail_salad, p2.d4.tail_share_pct, p2.d4.usd40_machine, p2.d2.usd40_machine -->

### D5: D4's setup on the lookup kernel {#p2-d5}

D5 (ruling of about 01:05 UTC; 01:53–04:24) repeated D4 exactly on the lookup code, launched before that code's review finished because `check_chain` re-derives every solution, so a kernel bug could not produce a false success. The new defaults resolved live as intended (shoup with `pipe_csb_fence` on the 3090, shoup with `pipe` on the 5080). The Salad 3090 ran at 2^29.05 tries/s in-task, 1.70 times D4's, and the optimiser kept it, swapping out only 3 slow 3090s; 20 of the 31 Salad 3090s ended on their own. D5 rented 78 machines (31 RTX 3090, 47 RTX 5080; one dead launch). <!-- facts: p2.d5.start_utc, p2.d5.end_utc, p2.rate.d5_3090_salad_log2, p2.live.salad3090_new, p2.d5.swapped, p2.d5.3090_self_ended, p2.d5.3090_rented, p2.d5.rented, p2.d5.rented_3090, p2.d5.rented_5080, p2.d5.dead_launch -->

D5 reached its 1,022nd solution at 72.8 minutes against D4's 109.6, then its last two groups took 75 minutes, with a 50-minute gap before the 1,023rd. Verified tasks alone did 8.43 expected hits' worth of tries on the two open groups in that gap and found none (P = 2.2 × 10^−4 as a single interval; about 0.01 counted among the last ten intervals of the D=56 runs). It finished in 148.3 minutes after 1.69 E[W] tries, at the 99th percentile of the 101.4 minutes simulated for its fleet, and spent $19.58 of $30: $14.49 of machine time and $5.08 of assumed Salad tail (26%). Its tries were the cheapest of the phase on machine dollars, $0.066 per 2^40 tries searched. The phase-2 report's "33% faster than D4 up to the 1,022nd solution" read D4's slow draw as speed; luck-free, D4's fleet needed 13% longer than D5's (106 against 94 minutes to search E[W]). <!-- facts: p2.d5.min_to_1022, p2.d4.min_to_1022, p2.d5.last_two_min, p2.d5.gap_min, p2.d5.gap_expected_hits, p2.d5.gap_p, p2.d5.gap_p_family, p2.d5.goal_min, p2.d5.tries_over_EW, p2.d5.sim_pct, p2.d5.sim_min, p2.d5.accounted, p2.d5.budget, p2.d5.machine, p2.d5.tail_salad, p2.d5.tail_share_pct, p2.d5.usd40_machine, p2.d5.report_faster_pct, p2.d4d5.luckfree_pct, p2.d4.EW_fleet_min, p2.d5.EW_fleet_min, p2.sol.k1022, p2.sol.k1023 -->

### The D=56 excess {#p2-excess}

<!-- finding: Three of the four D=56 rotate runs needed 1.44–1.56 times the mean effective tries (97th–99th percentile; combined P = 8.6 × 10^−4), and the slowness sat in the end phase; phase 2 ended without a cause. -->

With D2, D4 and D5 the campaign had four D=56 rotate runs, and three of them (the phase-1 run, D4, D5) needed 1.44, 1.56 and 1.53 times the mean effective tries, at the 97th, 99th and 99th percentiles; combined under the law, P = 8.6 × 10^−4 (estimated, calibrated per run). The fleet did not shrink at the end, and the matches per card fitted the law, but with 50 or fewer groups open solutions arrived at 0.854 of each run's own bulk rate (0.74–0.98; P = 0.010). Hard groups, the visible lost hits, fleet shrinkage and errors in the try rate were ruled out by the audit; a detection or delivery shortfall late in a run, or chance compounded by the fact that these runs were studied because they ended slowly, were not. The phase-2 end-phase investigation concluded the opposite (pooled over nine rotate runs, endings no slower than the law), which the audit did not support for D=56. The campaign's third phase was designed to settle it and found chance and selection, not a defect ([[sec:en-verdict]]). <!-- facts: p2.d4.eff_over_need, p2.d5.eff_over_need, p2.d4.sim_pct, p2.d5.sim_pct, p2.law.combined_p, p2.endphase.open, p2.endphase.ratio, p2.endphase.lo, p2.endphase.hi, p2.endphase.p, p2.p1.eff_over_need, p2.p1.sim_pct -->

## The live re-run bug {#p2-rerun}

<!-- finding: A restarted worker re-ran its task and reused its message numbers, and the loop's exactly-once filter dropped those lines: 58 hits lost over four D=56 runs (49 in phase 2), none on a run's last-solved group, so no run ended later; fixed loop-side by 04:56 UTC. -->

*Mechanism.* A task's worker writes each hit as a numbered line to its outbox, and the loop delivers each line to the referee once, treating (task, attempt, line number) as the line's identity. When a worker restarted before its result was in, it re-ran the same attempt from the beginning and numbered its lines from 1 again. The loop saw line numbers it had already delivered and skipped them, without looking at their content. The re-run's first hits were therefore never judged, and were not even counted as dropped.

*How it was found.* At 04:05 UTC D5 had two groups open with about 7 expected hits' worth of verified tries spent on them and no hit. The investigation of that gap (read-only, on the run files) ruled out the hit pipeline's rate, the key table, the workers' solved-group lists and group-specific slowness, and in comparing each task's local outbox with what the loop had delivered it found lines with the same number and different content. Salad had restarted several D5 containers at 02:37–02:39 UTC. <!-- facts: p2.t.anomaly, p2.t.restart, p2.d5.gap_hits_live -->

*How many.* Comparing each verified task's local output with the delivered message of the same number, a twin that names another group is a lost hit: 58 in all, every one on a group still open when found ([[tab:P2-T12]]). A second, coarser count (local hits against final solve times, 30 s margin) gives 56. Both see only tasks that returned a result, so both are lower bounds: hits lost in attempts that never finished are invisible. <!-- facts: p2.lost.total, p2.lost.total_coarse, p2.lost.margin_s -->

<!-- table: P2-T12 | Hits lost to the re-run bug in the four D=56 rotate runs. Exact = twin-line count; coarse = local hits against solve times, 30 s margin; both lower bounds. Realised cost = run time the hits would have saved if delivered; expected cost = simulation with the dropped windows' tries removed, at the low and high end of the unknown window (estimated). -->
| Run | Lost hits, exact | Lost hits, coarse | Re-runs with losses | Most in one task | Last-solved group | Realised cost (s) | Expected cost (s) | Expected cost (% of run time) |
|---|---:|---:|---:|---:|---:|---:|---|---|
| P1-D56 | 9 | 9 | 1 | 9 | 619 | 0 | 14–20 | 0.08–0.11 |
| D2 | 5 | 4 | 3 | 2 | 489 | 0 | 19–101 | 0.41–2.15 |
| D4 | 24 | 23 | 9 | 5 | 587 | 0 | 99–251 | 1.1–2.78 |
| D5 | 20 | 20 | 5 | 12 | 703 | 0 | 98–190 | 1.1–2.14 |
| Total | 58 | 56 | 18 | | | 0 | | 0.1–2.8 |
<!-- source: data/p2.json p2_lost_hits; facts/stats/data/lost_hits_summary.csv, lost_hits_delay_sim.csv; facts/build/scripts/lost_hits.out -->
<!-- facts: p2.lost.p1, p2.lost.p1_coarse, p2.lost.p1_reruns, p2.lost.p1_max_task, p2.lost.p1_last_group, p2.lost.p1_cost_lo_s, p2.lost.p1_cost_hi_s, p2.lost.p1_cost_lo_pct, p2.lost.p1_cost_hi_pct, p2.lost.d2, p2.lost.d2_coarse, p2.lost.d2_reruns, p2.lost.d2_max_task, p2.lost.d2_last_group, p2.lost.d2_cost_lo_s, p2.lost.d2_cost_hi_s, p2.lost.d2_cost_lo_pct, p2.lost.d2_cost_hi_pct, p2.lost.d4, p2.lost.d4_coarse, p2.lost.d4_reruns, p2.lost.d4_max_task, p2.lost.d4_last_group, p2.lost.d4_cost_lo_s, p2.lost.d4_cost_hi_s, p2.lost.d4_cost_lo_pct, p2.lost.d4_cost_hi_pct, p2.lost.d5, p2.lost.d5_coarse, p2.lost.d5_reruns, p2.lost.d5_max_task, p2.lost.d5_last_group, p2.lost.d5_cost_lo_s, p2.lost.d5_cost_hi_s, p2.lost.d5_cost_lo_pct, p2.lost.d5_cost_hi_pct, p2.lost.total, p2.lost.total_coarse, p2.lost.realised_s, p2.lost.cost_pct_lo, p2.lost.cost_pct_hi, p2.lost.reruns_total -->

*Effect on run length.* None that the data can see. In rotate mode the groups are independent and a run ends when its last group is solved; no lost hit was on a run's last-solved group (P1-D56 619, D2 489, D4 587, D5 703), and the lost hits on late groups (P1-D56's and D2's groups solved 1,023rd, D4's solved 1,021st and 1,023rd) were on groups solved before the last one anyway. Delivering them would have solved those groups earlier and left every run's time unchanged. The phase-2 report's "so the bug lengthened those runs" is not supported. Re-running also repeated about 2^42.75 tries in D5 (about 3% of its work) as billable time, but in rotate mode those tries were real search: the first runs' other hits were delivered and judged. Delivering the visible lost hits moves the end-phase rate of [[sec:p2-excess]] only from 0.854 to 0.855, so the bug does not explain the D=56 excess. <!-- facts: p2.lost.p1_last_group, p2.lost.d2_last_group, p2.lost.d4_last_group, p2.lost.d5_last_group, p2.lost.d2_g588_rank, p2.lost.d4_g949_rank, p2.lost.d4_g671_rank, p2.lost.d5_redone_log2, p2.lost.d5_redone_pct, p2.endphase.ratio, p2.endphase.ratio_delivered, p2.sol.k1021, p2.sol.k1023 -->

*Fix.* A message is now identified by (task, attempt, line number) plus the SHA-256 of its content: a new payload under a reused number is delivered once and counted (`rerun_messages`), and an identical re-read is still never delivered twice, across loop restarts too. The fix is in the loop only, so workers already deployed are covered. Seven new tests failed before it; the review simulated crash windows and found no double delivery and no loss (no Critical or Important findings); the full suite passed (5,618 tests). It was merged into the phase-2 integration branch at 04:56 UTC. Left open: lines a first run wrote after the loop's last read of its outbox are still lost when the re-run overwrites the outbox (a worker change), and messages delivered before the upgrade carry no digest. <!-- facts: p2.lost.fix_tests, p2.lost.suite, p2.t.fix_merge -->

## D=64 options {#p2-d64}

<!-- finding: Phase 2's measurements put a D=64 run at $1,965 [1,880, 2,090] of machine time on 48 Salad RTX 3090s (16.6 days) or $2,182 on 250 mixed Salad slots (2.5 days) at the mean tries, 1.59 times that at the 99th percentile, and 1.44 times that if the D=56 excess persists. -->

A D=64 run needs E[W] = 2^55.02 tries on average, 256 times a D=56 run. Before phase 2 the plan's estimate was about 16,000 RTX 5080 card-hours: about $2,400 on Salad, or about 7 days on 100 cards (projected). Phase 2's own report (section E) priced each card at its in-task cost times E[W], which leaves out boot, churn and the tail. The audit of 22 December recomputed the options from the same phase-2 measurements with each rent as a renewal cycle (exponential machine lives measured in D4 and D5, boot and start-up times, dead-launch rates) and the tail at 0, 1 and 2 times the assumed value. [[tab:P2-T13]] gives the audited options and [[tab:P2-T14]] sets the report's figures against them. <!-- facts: p2.law.log2_EW64, p2.d64r.d56_ratio, p2.plan.d64_card_hours, p2.plan.d64_usd, p2.plan.d64_days, p2.plan.d64_cards -->

<!-- table: P2-T13 | D=64 options from phase-2 measurements (projected). Dollars per 2^40 tries in-task and on all rented time with 0, 1 or 2 times the assumed tail; machine dollars at E[W] with the tail at 1 × [95% interval over rate and churn]; at the 99th percentile of tries; days on the slots at E[W] (5th–95th percentile of tries). -->
| Option | Slots | In-task | Tail × 0 | Tail × 1 | Tail × 2 | Machine $ at E[W], tail × 1 | At 99th percentile ($) | Days at E[W] (5th–95th) |
|---|---:|---:|---:|---:|---:|---|---:|---|
| Salad RTX 3090, shoup + `pipe_csb_fence` (D5) | 48 | 0.049 | 0.051 | 0.059 | 0.067 | 1,965 [1,880, 2,090] | 3,116 | 16.6 (12.7–22.3) |
| Salad RTX 5080, shoup + `pipe` (D5) | 48 | 0.062 | 0.065 | 0.067 | 0.069 | 2,223 [2,149, 2,300] | 3,524 | 12.5 (9.5–16.8) |
| Salad RTX 5090, shoup (D4) | 48 | 0.064 | 0.068 | 0.076 | 0.084 | 2,534 [2,280, 2,971] | 4,017 | 7.9 (6.1–10.7) |
| Vast RTX 5080, shoup (D2) | 48 | 0.096 | 0.104 | 0.108 | 0.112 | 3,594 [3,409, 4,073] | 5,698 | 13.5 (10.3–18.1) |
| 50 Salad RTX 3090 + 200 Salad RTX 5080 (needs a quota raise) | 250 | — | 0.063 | 0.066 | 0.068 | 2,182 | 3,460 | 2.5 (1.9–3.4) |
<!-- source: data/p2.json p2_d64; facts/perf/data/d64_estimate.csv, d64_mix.csv (× 1.0995 for the per-try columns) -->
<!-- facts: p2.d64.s3090.slots, p2.d64.s3090.intask, p2.d64.s3090.tail0, p2.d64.s3090.tail1, p2.d64.s3090.tail2, p2.d64.s3090.usd, p2.d64.s3090.usd_lo, p2.d64.s3090.usd_hi, p2.d64.s3090.usd_p99, p2.d64.s3090.days, p2.d64.s3090.days_p05, p2.d64.s3090.days_p95, p2.d64.s5080.intask, p2.d64.s5080.tail0, p2.d64.s5080.tail1, p2.d64.s5080.tail2, p2.d64.s5080.usd, p2.d64.s5080.usd_lo, p2.d64.s5080.usd_hi, p2.d64.s5080.usd_p99, p2.d64.s5080.days, p2.d64.s5080.days_p05, p2.d64.s5080.days_p95, p2.d64.s5090.intask, p2.d64.s5090.tail0, p2.d64.s5090.tail1, p2.d64.s5090.tail2, p2.d64.s5090.usd, p2.d64.s5090.usd_lo, p2.d64.s5090.usd_hi, p2.d64.s5090.usd_p99, p2.d64.s5090.days, p2.d64.s5090.days_p05, p2.d64.s5090.days_p95, p2.d64.v5080.intask, p2.d64.v5080.tail0, p2.d64.v5080.tail1, p2.d64.v5080.tail2, p2.d64.v5080.usd, p2.d64.v5080.usd_lo, p2.d64.v5080.usd_hi, p2.d64.v5080.usd_p99, p2.d64.v5080.days, p2.d64.v5080.days_p05, p2.d64.v5080.days_p95, p2.d64.mix.slots, p2.d64.mix.tail0, p2.d64.mix.tail1, p2.d64.mix.tail2, p2.d64.mix.usd, p2.d64.mix.usd_p99, p2.d64.mix.days, p2.d64.mix.days_p05, p2.d64.mix.days_p95, p2.d64.mix_3090, p2.d64.mix_5080 -->

<!-- table: P2-T14 | The phase-2 report's D=64 figures (projected at in-task cost × E[W]) against the audit's on the same in-task basis and with churn, boot and the assumed tail. -->
| Card (vendor) | Report: machine $ | Report: card-hours | Audit, in-task basis ($) | Audit, churn + boot + tail × 1 ($) |
|---|---:|---:|---:|---:|
| RTX 3090 (Salad), new kernel | 1,670 | 18,500 | 1,645 | 1,965 |
| RTX 5080 (Salad), new kernel | 2,110 | 14,000 | 2,077 | 2,223 |
| RTX 5090 (Salad) | 2,160 | 8,600 | — | 2,534 |
| RTX 5080 (Vast bids) | 3,050 | 14,500 | — | 3,594 |
<!-- source: research/20-live-tasks/phase2-report.md section E; facts/perf/findings.md section 5 -->
<!-- facts: p2.d64r.3090.usd, p2.d64r.3090.card_h, p2.d64.intask_3090_check, p2.d64.s3090.usd, p2.d64r.5080.usd, p2.d64r.5080.card_h, p2.d64.intask_5080_check, p2.d64.s5080.usd, p2.d64r.5090.usd, p2.d64r.5090.card_h, p2.d64.s5090.usd, p2.d64r.v5080.usd, p2.d64r.v5080.card_h, p2.d64.v5080.usd -->

The options, as phase 2 left them:

- *48 Salad slots* (today's quota of about 50): 12.5 days with RTX 5080s or 16.6 days with RTX 3090s, $2,223 or $1,965 of machine time at the mean. The 3090 is cheaper per try but its lead rests on its unmeasured lifetime (3.5 hours, extrapolated from runs no longer than 2.5 hours, against 17 for the 5080) and on the Salad tail.
- *250 Salad slots* (50 RTX 3090 and 200 RTX 5080, about 2^37.29 tries/s): 2.5 days and $2,182 at the mean, $3,460 at the 99th percentile. It needs a raised Salad quota, and the live pass was estimated to handle about 40 in-flight machines at a 2 s poll (measured pass medians were already 1.2–1.5 s at 40–83 machines), so its capacity at 250 is untested. The report's cap of about $3,500 covers the 99th percentile only while the real Salad tail is at most about 1.25 times the assumed one.
- *Vast RTX 5080 bids* as extra supply: about 32 offers, adding about 2^34.42 tries/s at about 1.4 times the Salad price per try.

<!-- facts: p2.d64r.quota, p2.d64.s5080.days, p2.d64.s3090.days, p2.d64.s5080.usd, p2.d64.s3090.usd, p2.d64.life_3090_h, p2.d64.life_runs_h, p2.d64.life_5080_h, p2.d64.mix_3090, p2.d64.mix_5080, p2.d64.mix_log2_rate, p2.d64.mix.days, p2.d64.mix.usd, p2.d64.mix.usd_p99, p2.d64.live_pass_machines, p2.d64.live_pass_poll_s, p2.d64.live_pass_med_lo, p2.d64.live_pass_med_hi, p2.d64.live_pass_m_lo, p2.d64.live_pass_m_hi, p2.d64r.cap, p2.d64.cap_tail_x, p2.d64r.vast_bids_offers, p2.d64r.vast_bids_log2, p2.d64r.vast_bids_x, p2.d64.s3090.slots, p2.d64.mix.slots -->

Every figure assumes every hit is delivered (the re-run fix), Salad's stock and prices hold for days, the loop runs without a gap on an always-on host with the watcher's heartbeat unbroken (Salad machines cannot delete themselves), and replacements arrive within a minute. If a D=64 run needs what the D=56 runs needed (1.44 times E[W] on their mean), every cost and duration is 1.44 times larger: $2,830 and 23.9 days for the 48 RTX 3090s. The audit's recommendation was to run no D=64 before the excess was explained, at about $43–91 for three or four more D=56 runs with a counter of raw kernel hits. The go-ahead stayed with the owner, under the plan's rule. The campaign's fourth phase then measured D=64 match rates through time instead of solving every group ([[sec:d64-projection]]). <!-- facts: p2.excess_factor, p2.d64.s3090.usd_x144, p2.d64.s3090.days_x144, p2.d64.raw_hit_runs_lo, p2.d64.raw_hit_runs_hi, p2.d64.followup_lo, p2.d64.followup_hi, p2.d64.s3090.slots -->

## Costs {#p2-costs}

<!-- finding: Phase 2 spent $67.34 of its $100 cap (accounted); the end-to-end runs took $63.15 against a plan of $35, and $18.17 of the total is an assumed Salad tail. -->

[[tab:P2-T15]] sets each workstream's spend against the plan, and [[fig:P2-F10]] splits it by run. The probe, vendor and kernel workstreams each spent a tenth of their plans or less; the end-to-end runs took 1.8 times theirs, which the reserve and the underspend absorbed. Machine time was $45.38; the assumed tails were $21.96, of which Salad's $18.17 (27% of the phase) is the largest single unknown, because Salad has no spend API. The ledger and the run manifests agree on phase 2 ($67.34 both). <!-- facts: p2.ws.d.over_plan, p2.spend.machine, p2.spend.tail_all, p2.spend.tail_salad, p2.spend.salad_tail_share_pct, p2.spend.ledger, p2.spend.accounted -->

<!-- table: P2-T15 | Phase-2 spend by workstream against the plan (accounted dollars: machine time, derived, plus the assumed tails). -->
| Workstream | Plan ($) | Runs | Machine time ($) | Salad tail ($, assumed) | Vast and RunPod tails ($, assumed) | Accounted ($) |
|---|---:|---:|---:|---:|---:|---:|
| A hardware probes | 15 | 21 | 0.34 | 0.43 | 0.36 | 1.12 |
| B vendor validation | 20 | 8 | 0.26 | 0.70 | 0.59 | 1.55 |
| C kernel probes (shoup and lookup rounds) | 15 | 20 | 0.69 | 0.14 | 0.69 | 1.52 |
| D end-to-end runs D1–D5 | 35 | 5 | 44.09 | 16.90 | 2.16 | 63.15 |
| Reserve | 15 | | | | | |
| Phase 2 | 100 | 54 | 45.38 | 18.17 | 3.79 | 67.34 |
<!-- source: facts/build/scripts/money_split.out (re-derived from every fleet_state.json; equal to the manifests' spent_usd); research/20-live-tasks/phase2-plan.md -->
<!-- facts: p2.plan.a, p2.plan.b, p2.plan.c, p2.plan.d, p2.plan.reserve, p2.cap, p2.ws.a.runs, p2.ws.a.machine, p2.ws.a.tail_salad, p2.ws.a.tail_other, p2.ws.a.accounted, p2.ws.b.runs, p2.ws.b.machine, p2.ws.b.tail_salad, p2.ws.b.tail_other, p2.ws.b.accounted, p2.ws.c.runs, p2.ws.c.machine, p2.ws.c.tail_salad, p2.ws.c.tail_other, p2.ws.c.accounted, p2.ws.d.runs, p2.ws.d.machine, p2.ws.d.tail_salad, p2.ws.d.tail_other, p2.ws.d.accounted, p2.runs.total, p2.spend.machine, p2.spend.tail_salad, p2.spend.tail_vast_runpod, p2.spend.accounted -->

<!-- figure: P2-F10 -->

The tail weighs most where runs are short: it was 71% of D1's accounted cost and 50% of D3's, and 25–28% of D2, D4 and D5 (Salad's share alone 21%, 28% and 26%). Some money bought no tries: dead launches cost $0.46 in D2 and $0.19–0.21 in D4 and D5, and machines still booting at the goal cost $0.42 in D1 and $0.90 in D3. <!-- facts: p2.d1.tail_share_pct, p2.d3.tail_share_pct, p2.d2.tail_share_pct, p2.d4.tail_share_pct, p2.d5.tail_share_pct, p2.d2.salad_tail_share_pct, p2.d4.salad_tail_share_pct, p2.d5.salad_tail_share_pct, p2.d2.dead_usd, p2.d5.dead_usd, p2.d4.dead_usd, p2.d1.cut_short_usd, p2.d3.cut_short_usd -->

## Decisions and rulings {#p2-decisions}

<!-- finding: Phase 2 ran on nine numbered rulings (R-L22 to R-L30) and nine unnumbered ones; the owner's own decisions were the budget, the scope, the twelve unattended hours and Vast's approval, and four asks were left with the owner at the end. -->

The ledger records each ruling with its reason and its cost if wrong. [[tab:P2-T16]] lists phase 2's, with what happened; rulings the ledger left without a number are marked unnumbered.

<!-- table: P2-T16 | Phase-2 rulings (ledger progress.md), with the outcome. Times UTC, 21–22 December. The ledger times only some rulings; a range gives a ruling's place between the two timed events around it in the ledger's order. -->
| Ruling | Time | Decision | Why | Cost if wrong | Outcome |
|---|---|---|---|---|---|
| R-L22 | 18:35 | Start phase 2 at once, in parallel with the phase-1 D=56 run; money tracked per phase | the twelve-hour deadline made the plan's time frames binding | phase-2 money spent about 3 h earlier, same totals | phase 2 ran 18:32–05:10 on its own ledger |
| R-L23 | 18:30–18:35 | Publish no container image; boot work uses public images and the lab's own object storage | an outward-facing publish needs the owner | the largest boot lever (an own image) stays a recommendation | the apt and uv steps stayed (about 13 s and 3 s on Salad) |
| R-L24 | 18:30–18:35 | Read the three vendors' terms before any run larger than a probe | a term might forbid this workload | a delay of the D runs | no blocking clause; Vast's applies to card-bought credit only |
| R-L25 | 18:45–18:55 | Continue on all three vendors; lean on Salad; Vast at the tens of machines already used until the owner acts | the terms plainly allow Salad and RunPod | a Vast account flag | the owner had Vast approve the workload (about 18:55); the limit was lifted |
| R-L26 | 18:55–19:28 | Opt-in for unverified Vast hosts, default unchanged | the verified filter was the one filter costing real supply | dead launches waste boot minutes | used in D1–D3; D3 had 12 unverified hosts and no dead launch |
| R-L27 | 18:55–19:28 | A user-global slow-host memo for Vast, 24 h, ranking only | the host predicts a slow boot (8 of 18 against 1 of 80) | a good host ranked lower for a day | built, with a 500 s threshold |
| unnumbered | 18:55–19:47 | Defer a cap on preemptions per task | the run budget bounds it | a few extra boots and tails on a contested task | not needed in D1–D3 |
| R-L28 | before 19:59 | Start D1 on the merged vendor code with the eo kernel | measure the vendor gains at scale early | one D=52 run (about $4) on code that changes slightly | D1: $3.98, goal in 9.2 min |
| R-L29 | before 20:34 | Start D2: 48 RTX 5080s, Salad and Vast bids, shoup, $25, 4 h timeout | the kernel and vendor code were merged and reviewed | none for the run's results | D2: $14.31, goal in 78.0 min |
| R-L30 | before 20:35 | D3 beside D2: 16 Vast RTX 5090 bids, $5 | the fastest card and the bid opt-in at scale | about $2 | D3: $2.55, six bids preempted, goal reached |
| unnumbered | 23:18 | D4: optimise mode on Salad-only mixed cards at D=56, $35, from a pinned worktree | the plan's last untested item and the best-per-dollar configuration for D=64 | up to $35 | D4: $22.74; it showed the optimiser's slow opening |
| unnumbered | 23:21 | One more kernel round (lookup), cap $6 | the RTX 3090 at $0.09/h, with 51 in stock, becomes the best card per dollar if its lookup stall goes | up to $6 and an unmerged branch | $0.64; RTX 3090 +48% on the probe |
| unnumbered | 01:05 | D5 = D4 on the lookup code, $30, launched before that code's review ended | the live end-to-end check the kernel agent could not do; `check_chain` re-verifies every solution | up to $30, and a rerun if the review forced a kernel change | D5: $19.58; the review approved after one fix round |
| unnumbered | 01:05–01:20 | Fold the lookup review's cheap minors into its one fix round | no later task builds on the branch; the deadline | a larger re-review | merged at 01:23 |
| unnumbered | 04:05 | Let D5 run to its goal or its 4 h timeout rather than stop it | its ending is the live test of the anomaly | up to about $12 more | D5 reached its goal at 04:21 for $19.58 |
| unnumbered | 04:05–04:31 | Fix the re-run bug now, loop-side; merge only if review and gates finish by about 06:15 | it loses real solutions and inflates the end of a run that a D=64 projection rests on | an unmerged branch | merged at 04:56 with the gates green |
| unnumbered | 04:31–04:56 | Fold the review's documentation and log-wording minors into a last small wave; defer the hashing-cost and memory minors | the documentation could mislead other referee authors | a slower pass at very large outboxes | done; two minors and one manifest field deferred |
| unnumbered | 04:56 | The coordinator read the last wave's 27-line diff instead of sending it for re-review | no logic change; the deadline | a wording slip | merged as part of 2bf32a3 |
<!-- source: ledger/progress.md (rulings R-L22 to R-L30 and the later unnumbered rulings); outcomes from the run manifests and research/20-live-tasks/spend.md -->
<!-- facts: p2.t.p2_start_ruling, p2.rl22_hours, p2.t.p2_first_probe, p2.t.report_final, p2.d1.start_utc, p2.d2.start_utc, p2.d3.start_utc, p2.rl28_usd, p2.d2.timeout_h, p2.rl30_usd, p2.lookup_cap, p2.rl_3090_stock, p2.t.lookup_merge, p2.rl_d5_extra, p2.t.d5_goal, p2.t.fix_deadline, p2.lost.diff_lines, p2.salad.boot_worker, p2.salad.boot_uv_new, p2.t.vast_approval, p2.vast.d3_unverified_hosts, p2.vast.memo_slow_after_slow, p2.vast.memo_after_slow_n, p2.vast.memo_slow_after_fast, p2.vast.memo_after_fast_n, p2.vast.memo_threshold_s, p2.d1.accounted, p2.d1.goal_min, p2.d2.budget, p2.d2.accounted, p2.d2.goal_min, p2.d3.budget, p2.d3.accounted, p2.d3.preempted, p2.d4.budget, p2.d4.accounted, p2.ws.c2.accounted, p2.kg.gain_new_3090, p2.d5.budget, p2.d5.accounted, p2.t.anomaly, p2.t.fix_merge, p2.vast.memo_ttl_h, p2.d3.asked, p2.salad.price_3090 -->

The owner's decisions in phase 2 were the second budget and its scope (about 18:15), keeping to the three existing vendors, the twelve unattended hours (18:30), and Vast's written approval (about 18:55). Phase 2 ended with four asks for the owner: read Salad's Billing & Usage for two runs to calibrate the 1,860 s tail (it decides the RTX 3090 against the RTX 5080 and about a quarter of every Salad run's cost); ask Salad to raise the replica quota (about 45–50 left); buy a RunPod paid tier only if RunPod is wanted at scale ($250 a month for 16 GPUs, $750 for 48, returned as credit); and decide go or no-go, with a budget, on D=64. The report also suggested a neutral name for the benchmark before anything is published. <!-- facts: p2.t.budget_granted, p2.t.unattended, p2.t.vast_approval, p2.salad_tail_s, p2.d64.quota_left_lo, p2.d64.quota_left_hi, p2.runpod.tier1_usd, p2.runpod.tier1_gpus, p2.runpod.tier2_usd, p2.runpod.tier2_gpus -->
