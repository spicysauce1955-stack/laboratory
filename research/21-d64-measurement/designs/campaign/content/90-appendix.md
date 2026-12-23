# Appendices {#app .appendix}

## Every run of the campaign {#app-runs}

[[tab:APP-T1]] lists the 117 runs of the campaign and the two fleet-watcher droplets, in order of start, the two droplets last. Times are the run's own record: in phases 1 to 3 the manifest's start and end (the loop clock), in phase 4 the orchestrator's launch and done events. Spend is the lab's accounting, machine time plus the assumed billing tails; the second droplet's spend is estimated at its listed price and is in no part's total ([[sec:cmp-cost]]). Each part's own run table gives the parameters ([[tab:P1-T6]], [[tab:P2-T1]], [[tab:P2-T2]], [[tab:EN-T5]], [[tab:D64-T1]] to [[tab:D64-T4]]); [[fig:CMP-F1]] draws the same list against time. <!-- facts: cmp.runs.total -->

<!-- table: APP-T1 | Every run of the campaign and the two watcher droplets, merged from the four parts' run lists (data/cmp-runs.json). Phase 1–2 and 3–4 mark the droplets, which served two phases each. Peak machines: most rented at once (phases 1–3) or most with a stat line in one minute (phase 4). Wall: start to end in minutes. -->
| Run id | Label | Phase | Start (UTC) | End (UTC) | D | Mode | Cards | Providers | Peak machines | Outcome | Wall (min) | Spend ($) |
|---|---|---|---|---|---:|---|---|---|---:|---|---:|---:|
| `20261221-142440-e0e72a` | probe 1 | 1 | 21 Dec 14:24 | 21 Dec 14:27 | – | static | RTX 4080 | asked vast; rented vast | 1 | succeeded | 3.1 | 0.06 |
| `20261221-143210-d31a7e` | probe 2 (Vast) | 1 | 21 Dec 14:32 | 21 Dec 14:35 | – | static | RTX 4080 | asked vast; rented vast | 1 | succeeded | 3.6 | 0.06 |
| `20261221-143222-f2c144` | probe 2 (RunPod) | 1 | 21 Dec 14:32 | 21 Dec 14:43 | – | static | RTX 4080 | asked runpod; rented none (nothing rented) | 0 | cancelled | 11.0 | 0.00 |
| `20261221-144345-376bc0` | probe 3 (RunPod) | 1 | 21 Dec 14:43 | 21 Dec 14:46 | – | static | RTX 5080 | asked runpod; rented runpod | 1 | succeeded | 3.1 | 0.05 |
| `20261221-151043-bb854f` | run 0 (Vast) | 1 | 21 Dec 15:10 | 21 Dec 15:26 | 40 | chain | RTX 4080 | asked vast; rented vast | 1 | succeeded, goal reached | 15.2 | 0.09 |
| `20261221-151055-198eb3` | run 0 (RunPod) | 1 | 21 Dec 15:11 | 21 Dec 15:24 | 40 | chain | RTX 5080 | asked runpod; rented runpod | 1 | succeeded, goal reached | 13.6 | 0.12 |
| `20261221-151107-47caae` | run 0 (Salad batch) | 1 | 21 Dec 15:11 | 21 Dec 15:17 | 40 | chain | RTX 4080 | asked salad; rented none (nothing rented) | 0 | cancelled | 6.1 | 0.00 |
| `20261221-151731-93432e` | run 0 (Salad low) | 1 | 21 Dec 15:17 | 21 Dec 15:30 | 40 | chain | RTX 4080 | asked salad; rented none (nothing rented) | 0 | cancelled | 13.1 | 0.00 |
| `20261221-154456-b52a9e` | Salad re-check | 1 | 21 Dec 15:45 | 21 Dec 16:03 | 40 | chain | RTX 4080 | asked salad; rented salad | 1 | cancelled | 18.6 | 0.13 |
| `20261221-155101-46f3a2` | run 1 | 1 | 21 Dec 15:51 | 21 Dec 18:12 | 52 | chain | RTX 4080 | asked vast,runpod; rented vast | 11 | succeeded, goal reached | 141.0 | 5.83 |
| `20261221-160552-eccb63` | run 5 | 1 | 21 Dec 16:06 | 21 Dec 16:46 | 56 | chain | RTX 5080 | asked vast,runpod; rented vast | 13 | cancelled | 40.0 | 2.57 |
| `20261221-162131-84dc16` | Salad fix check | 1 | 21 Dec 16:21 | 21 Dec 16:34 | 40 | chain | RTX 4080 | asked salad; rented salad | 1 | succeeded, goal reached | 13.3 | 0.12 |
| `20261221-165437-d1db66` | R0 | 1 | 21 Dec 16:54 | 21 Dec 16:59 | 40 | rotate | RTX 5080 | asked vast; rented vast | 1 | succeeded, goal reached | 5.1 | 0.05 |
| `20261221-170017-4d5868` | R1 | 1 | 21 Dec 17:00 | 21 Dec 17:27 | 52 | rotate | RTX 5080 | asked vast,runpod; rented vast | 15 | succeeded, goal reached | 27.5 | 2.27 |
| `20261221-170050-fff51b` | kernel probe 1 | 1 | 21 Dec 17:00 | 21 Dec 17:10 | – | static | RTX 5080 | asked vast; rented vast | 1 | succeeded | 9.2 | 0.07 |
| `20261221-171729-a177e2` | kernel probe 2 | 1 | 21 Dec 17:17 | 21 Dec 17:22 | – | static | RTX 5080 | asked vast; rented vast | 1 | succeeded | 5.1 | 0.05 |
| `20261221-172403-80e033` | kernel probe 3 | 1 | 21 Dec 17:24 | 21 Dec 17:27 | – | static | RTX 4080 | asked vast; rented vast | 1 | succeeded | 3.1 | 0.05 |
| `20261221-172815-265d20` | run 3 | 1 | 21 Dec 17:28 | 21 Dec 17:51 | 52 | rotate | RTX 5080 | asked vast,runpod,salad; rented salad,vast | 20 | succeeded, goal reached | 22.9 | 2.97 |
| `20261221-173003-5ce945` | kernel probe 4 | 1 | 21 Dec 17:30 | 21 Dec 17:35 | – | static | RTX 5080 | asked vast; rented vast | 1 | succeeded | 5.2 | 0.05 |
| `20261221-174807-57e87e` | kernel fix probe | 1 | 21 Dec 17:48 | 21 Dec 17:51 | – | static | RTX 5080 | asked vast; rented vast | 1 | succeeded | 3.1 | 0.04 |
| `20261221-175441-26824c` | R0b | 1 | 21 Dec 17:54 | 21 Dec 17:59 | 40 | rotate | RTX 5080 | asked vast; rented vast | 1 | succeeded, goal reached | 4.4 | 0.04 |
| `20261221-175959-dcc264` | P1-D56 | 1 | 21 Dec 18:00 | 21 Dec 23:14 | 56 | rotate | RTX 5080 | asked vast,runpod,salad; rented salad,vast | 20 | succeeded, goal reached | 314.0 | 24.55 |
| `20261221-180908-dacfb4` | scale | 1 | 21 Dec 18:09 | 21 Dec 18:27 | 52 | rotate | RTX 5080 | asked salad; rented salad | 31 | succeeded, goal reached | 18.0 | 3.29 |
| `20261221-183219-0d130f` | HW probe RTX 4090 Salad | 2 | 21 Dec 18:32 | 21 Dec 18:36 | 52 | probe | RTX 4090 | salad | 0 | cancelled | 4.0 | 0.00 |
| `20261221-183223-f62f14` | HW probe RTX 3090 Salad (first try) | 2 | 21 Dec 18:32 | 21 Dec 18:53 | 52 | probe | RTX 3090 | salad | 1 | cancelled | 21.1 | 0.08 |
| `20261221-183228-5aa726` | HW probe RTX 4070 Ti Super Salad | 2 | 21 Dec 18:32 | 21 Dec 18:37 | 52 | probe | RTX 4070S Ti | salad | 1 | cancelled | 4.6 | 0.05 |
| `20261221-183718-bbc7a0` | HW probe RTX 4090 Vast | 2 | 21 Dec 18:37 | 21 Dec 18:46 | 52 | probe | RTX 4090 (2) | vast | 2 | failed | 8.6 | 0.17 |
| `20261221-183723-487e92` | HW probe RTX 4070 Ti Super Vast | 2 | 21 Dec 18:37 | 21 Dec 18:41 | 52 | probe | RTX 4070S Ti | vast | 1 | succeeded | 3.6 | 0.04 |
| `20261221-184214-ec3bb9` | HW probe RTX 5070 Ti Vast | 2 | 21 Dec 18:42 | 21 Dec 18:48 | 52 | probe | RTX 5070 Ti | vast | 1 | succeeded | 5.6 | 0.04 |
| `20261221-184727-29c35b` | HW probe RTX 3080 Vast | 2 | 21 Dec 18:47 | 21 Dec 18:51 | 52 | probe | RTX 3080 | vast | 1 | succeeded | 4.1 | 0.02 |
| `20261221-184807-54e6cd` | HW probe RTX 5060 Ti Vast | 2 | 21 Dec 18:48 | 21 Dec 18:51 | 52 | probe | RTX 5060 Ti | vast | 1 | succeeded | 3.6 | 0.02 |
| `20261221-184833-f001c3` | Kernel shoup probe 5080 (hung) | 2 | 21 Dec 18:48 | 21 Dec 19:12 | 52 | probe | RTX 5080 | vast | 1 | cancelled | 23.7 | 0.11 |
| `20261221-184847-226fd6` | Kernel shoup probe 4080 (hung) | 2 | 21 Dec 18:48 | 21 Dec 19:13 | 52 | probe | RTX 4080 | vast | 1 | cancelled | 24.6 | 0.12 |
| `20261221-185109-089678` | HW probe RTX 5090 Salad (no stock) | 2 | 21 Dec 18:51 | 21 Dec 18:52 | 52 | probe | RTX 5090 | salad | 0 | cancelled | 1.0 | 0.00 |
| `20261221-185113-3c81fe` | HW probe RTX 4070 Ti Salad (no stock) | 2 | 21 Dec 18:51 | 21 Dec 18:52 | 52 | probe | RTX 4070 Ti | salad | 0 | cancelled | 1.5 | 0.00 |
| `20261221-185341-3126a2` | HW probe RTX 5090 Vast | 2 | 21 Dec 18:53 | 21 Dec 18:59 | 52 | probe | RTX 5090 | vast | 1 | failed | 6.1 | 0.12 |
| `20261221-185345-51e9e9` | HW probe RTX 4070 Ti Vast | 2 | 21 Dec 18:53 | 21 Dec 19:05 | 52 | probe | RTX 4070 Ti | vast | 1 | succeeded | 11.1 | 0.05 |
| `20261221-185349-568d8e` | HW probe RTX 3090 Vast | 2 | 21 Dec 18:53 | 21 Dec 19:06 | 52 | probe | RTX 3090 | vast | 1 | succeeded | 12.1 | 0.06 |
| `20261221-185833-fa0e9b` | Vast check A: 4090 bids | 2 | 21 Dec 18:58 | 21 Dec 19:03 | 40 | fixed fleet, rotate | RTX 4090 (4) | vast | 3 | succeeded | 4.7 | 0.20 |
| `20261221-190004-ebebf1` | HW probe RTX 5080 Salad | 2 | 21 Dec 19:00 | 21 Dec 19:03 | 52 | probe | RTX 5080 | salad | 1 | succeeded | 3.1 | 0.09 |
| `20261221-190040-253920` | Vast check B: 5080 bid + on-demand | 2 | 21 Dec 19:00 | 21 Dec 19:05 | 40 | fixed fleet, rotate | RTX 5080 (2) | vast | 2 | succeeded | 4.8 | 0.09 |
| `20261221-190414-35cfa4` | HW probe RTX 4090 Salad (retry) | 2 | 21 Dec 19:04 | 21 Dec 19:26 | 52 | probe | RTX 4090 | salad | 1 | cancelled | 21.6 | 0.14 |
| `20261221-190418-747da0` | HW probe RTX 5090 Salad (retry) | 2 | 21 Dec 19:04 | 21 Dec 19:10 | 52 | probe | RTX 5090 | salad | 1 | failed | 5.6 | 0.15 |
| `20261221-190516-18c2fe` | Salad check: 8 x 5080 ramp | 2 | 21 Dec 19:05 | 21 Dec 19:08 | 40 | fixed fleet, rotate | RTX 5080 (8) | salad | 8 | succeeded | 2.7 | 0.67 |
| `20261221-190532-ad1870` | Boot hand-off check: Vast 5080 | 2 | 21 Dec 19:05 | 21 Dec 19:12 | 40 | fixed fleet, rotate | RTX 5080 | vast | 1 | succeeded | 6.3 | 0.05 |
| `20261221-190544-685efd` | Boot hand-off check: RunPod 5080 | 2 | 21 Dec 19:05 | 21 Dec 19:11 | 40 | fixed fleet, rotate | RTX 5080 | runpod | 1 | succeeded | 5.5 | 0.07 |
| `20261221-191117-59f11d` | Vast check C: 4 x 4090 bids | 2 | 21 Dec 19:11 | 21 Dec 19:13 | 40 | fixed fleet, rotate | RTX 4090 (4) | vast | 4 | succeeded | 2.5 | 0.20 |
| `20261221-191127-bf1416` | HW probe RTX 5070 Ti Vast (same host) | 2 | 21 Dec 19:11 | 21 Dec 19:15 | 52 | probe | RTX 5070 Ti | vast | 1 | succeeded | 3.6 | 0.04 |
| `20261221-191133-bedcec` | HW probe RTX 4070 Ti Super Salad (retry) | 2 | 21 Dec 19:11 | 21 Dec 19:12 | 52 | probe | RTX 4070S Ti | salad | 0 | cancelled | 1.1 | 0.00 |
| `20261221-191353-e0322d` | Kernel shoup probe 5080 (spill) | 2 | 21 Dec 19:14 | 21 Dec 19:18 | 52 | probe | RTX 5080 | vast | 1 | succeeded | 4.1 | 0.05 |
| `20261221-191707-8fb2e4` | HW probe RTX 3090 Salad (retry) | 2 | 21 Dec 19:17 | 21 Dec 19:20 | 52 | probe | RTX 3090 | salad | 1 | succeeded | 3.1 | 0.05 |
| `20261221-191944-b987ba` | HW probe RTX 4070 Ti Salad (retry) | 2 | 21 Dec 19:19 | 21 Dec 19:20 | 52 | probe | RTX 4070 Ti | salad | 0 | cancelled | 1.0 | 0.00 |
| `20261221-191949-18923e` | HW probe RTX 4070 Ti Super Salad (retry 2) | 2 | 21 Dec 19:19 | 21 Dec 19:21 | 52 | probe | RTX 4070S Ti | salad | 0 | cancelled | 1.5 | 0.00 |
| `20261221-192232-3f6d94` | Kernel shoup probe 5080 | 2 | 21 Dec 19:22 | 21 Dec 19:27 | 52 | probe | RTX 5080 | vast | 1 | succeeded | 4.6 | 0.04 |
| `20261221-192246-6b593f` | Kernel shoup probe 4080 | 2 | 21 Dec 19:22 | 21 Dec 19:36 | 52 | probe | RTX 4080 | vast | 1 | succeeded | 13.1 | 0.08 |
| `20261221-192839-879555` | Vast check D: unverified hosts | 2 | 21 Dec 19:28 | 21 Dec 19:31 | 40 | fixed fleet, rotate | RTX 5080 (4) | vast | 4 | succeeded | 3.1 | 0.18 |
| `20261221-193916-1fe798` | Kernel shoup probe 3090 | 2 | 21 Dec 19:39 | 21 Dec 19:48 | 52 | probe | RTX 3090 | vast | 1 | succeeded | 8.6 | 0.05 |
| `20261221-193930-35e8f3` | Kernel shoup probe 4090 | 2 | 21 Dec 19:39 | 21 Dec 19:48 | 52 | probe | RTX 4090 | vast | 1 | succeeded | 9.1 | 0.12 |
| `20261221-193943-39c2d2` | Kernel shoup probe 5090 | 2 | 21 Dec 19:39 | 21 Dec 19:44 | 52 | probe | RTX 5090 | vast | 1 | succeeded | 4.1 | 0.11 |
| `20261221-194225-68a2cb` | Salad fix-round check: 1 x 5080 | 2 | 21 Dec 19:42 | 21 Dec 19:46 | 40 | fixed fleet, rotate | RTX 5080 | salad | 1 | succeeded | 4.3 | 0.09 |
| `20261221-195222-7c8efe` | Kernel shoupl probe 3090 | 2 | 21 Dec 19:52 | 21 Dec 19:58 | 52 | probe | RTX 3090 | vast | 1 | succeeded | 6.1 | 0.05 |
| `20261221-195236-582651` | Kernel shoupl probe 4080 | 2 | 21 Dec 19:52 | 21 Dec 19:59 | 52 | probe | RTX 4080 | vast | 1 | succeeded | 6.6 | 0.06 |
| `20261221-195250-b7e872` | Kernel shoupl probe 5080 | 2 | 21 Dec 19:52 | 21 Dec 19:57 | 52 | probe | RTX 5080 | vast | 1 | succeeded | 4.4 | 0.04 |
| `20261221-195857-f9f1d7` | D1 | 2 | 21 Dec 19:59 | 21 Dec 20:11 | 52 | fixed fleet, rotate | RTX 5080 (41) | salad+vast | 40 | succeeded | 11.9 | 3.98 |
| `20261221-200301-af7eff` | Kernel auto: tiny live 5080 | 2 | 21 Dec 20:03 | 21 Dec 20:07 | 40 | fixed fleet, rotate | RTX 5080 | vast | 1 | succeeded | 4.8 | 0.04 |
| `20261221-203415-f5e513` | D2 | 2 | 21 Dec 20:34 | 21 Dec 21:55 | 56 | fixed fleet, rotate | RTX 5080 (56) | salad+vast | 48 | succeeded | 81.0 | 14.31 |
| `20261221-203500-3967d2` | D3 | 2 | 21 Dec 20:35 | 21 Dec 20:47 | 52 | fixed fleet, rotate | RTX 5090 (21) | vast | 17 | succeeded | 12.8 | 2.55 |
| `20261221-231839-20e3bf` | D4 | 2 | 21 Dec 23:18 | 22 Dec 01:52 | 56 | optimise fleet, rotate | RTX 3090 (34), RTX 4090, RTX 5080 (30), RTX 5090 (18) | salad | 48 | succeeded | 153.3 | 22.74 |
| `20261221-234338-867df1` | Lookup probe 1 3090 Salad | 2 | 21 Dec 23:43 | 21 Dec 23:56 | 52 | probe | RTX 3090 | salad | 1 | succeeded | 12.6 | 0.07 |
| `20261221-234350-338aae` | Lookup probe 1 5080 Vast | 2 | 21 Dec 23:43 | 21 Dec 23:53 | 52 | probe | RTX 5080 | vast | 1 | succeeded | 9.1 | 0.07 |
| `20261221-234358-85f648` | Lookup probe 1 4090 Vast | 2 | 21 Dec 23:44 | 21 Dec 23:54 | 52 | probe | RTX 4090 | vast | 1 | succeeded | 10.6 | 0.11 |
| `20261222-000308-b19048` | Lookup probe 2 3090 Salad | 2 | 22 Dec 00:03 | 22 Dec 00:09 | 52 | probe | RTX 3090 | salad | 1 | succeeded | 6.7 | 0.06 |
| `20261222-000316-a01d5d` | Lookup probe 2 5080 Vast | 2 | 22 Dec 00:03 | 22 Dec 00:09 | 52 | probe | RTX 5080 | vast | 1 | succeeded | 5.6 | 0.05 |
| `20261222-001709-6fb29e` | Lookup probe 3 3090 Salad (GPU lost) | 2 | 22 Dec 00:17 | 22 Dec 00:22 | 52 | probe | RTX 3090 | salad | 1 | failed | 5.6 | 0.05 |
| `20261222-001717-be2bd7` | Lookup probe 3 4090 Vast | 2 | 22 Dec 00:17 | 22 Dec 00:26 | 52 | probe | RTX 4090 | vast | 1 | succeeded | 8.6 | 0.11 |
| `20261222-002647-8d6663` | Lookup probe 4 3090 Vast | 2 | 22 Dec 00:26 | 22 Dec 00:56 | 52 | probe | RTX 3090 (2) | vast | 2 | succeeded | 29.3 | 0.13 |
| `20261222-015309-78a1a8` | D5 | 2 | 22 Dec 01:53 | 22 Dec 04:24 | 56 | optimise fleet, rotate | RTX 3090 (31), RTX 5080 (47) | salad | 48 | succeeded | 151.2 | 19.58 |
| `20261222-145839-a37830` | E2 (key_seed 3) | 3 | 22 Dec 14:58 | 22 Dec 16:10 | 56 | rotate | RTX 5080 (65) | vast | 48 | succeeded, goal reached | 72.0 | 26.16 |
| `20261222-145947-e21b88` | E1 (key_seed 2) | 3 | 22 Dec 14:59 | 22 Dec 16:30 | 56 | rotate | RTX 3090 (35), RTX 5090 (20), RTX 5080 (14), RTX 4090 (1) | salad | 48 | succeeded, goal reached | 90.5 | 14.50 |
| `20261222-163515-8c744e` | E3 (key_seed 4) | 3 | 22 Dec 16:35 | 22 Dec 17:48 | 56 | rotate | RTX 3090 (27), RTX 5080 (25), RTX 5090 (10), RTX 4090 (1) | salad | 48 | succeeded, goal reached | 72.7 | 11.76 |
| `20261222-175056-cbb33b` | E4 (key_seed 5) | 3 | 22 Dec 17:51 | 22 Dec 19:05 | 56 | rotate | RTX 3090 (29), RTX 5080 (21), RTX 5090 (12) | salad | 48 | succeeded, goal reached | 74.0 | 11.65 |
| `20261222-194103-4879c1` | b2-rtx5080-salad-d52 | 4 | 22 Dec 19:41 | 22 Dec 20:04 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, target matches | 23.8 | 0.41 |
| `20261222-200524-bdb212` | b3-rtx5080-k18 | 4 | 22 Dec 20:05 | 22 Dec 20:29 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 23.9 | 0.41 |
| `20261222-200536-f34b19` | b3-rtx5080-k20 | 4 | 22 Dec 20:05 | 22 Dec 20:28 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 22.8 | 0.40 |
| `20261222-200548-69e8bf` | b3-rtx5080-k22 | 4 | 22 Dec 20:05 | 22 Dec 20:28 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 22.6 | 0.40 |
| `20261222-200602-cf952b` | b3-rtx5080-k24 | 4 | 22 Dec 20:05 | 22 Dec 20:28 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 22.9 | 0.40 |
| `20261222-200614-d5b839` | b3-rtx5080-k26 | 4 | 22 Dec 20:06 | 22 Dec 20:29 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 23.6 | 0.40 |
| `20261222-200627-804542` | b3-rtx3090-k18 | 4 | 22 Dec 20:06 | 22 Dec 20:29 | 52 | rotate | RTX 3090 | salad | 3 | succeeded, time cap | 22.9 | 0.24 |
| `20261222-200640-f98263` | b3-rtx3090-k20 | 4 | 22 Dec 20:06 | 22 Dec 20:29 | 52 | rotate | RTX 3090 | salad | 3 | succeeded, time cap | 23.2 | 0.24 |
| `20261222-200652-f53865` | b3-rtx3090-k22 | 4 | 22 Dec 20:06 | 22 Dec 20:29 | 52 | rotate | RTX 3090 | salad | 3 | succeeded, time cap | 23.0 | 0.24 |
| `20261222-200705-3ea80e` | b3-rtx3090-k24 | 4 | 22 Dec 20:07 | 22 Dec 20:30 | 52 | rotate | RTX 3090 | salad | 3 | succeeded, time cap | 23.3 | 0.24 |
| `20261222-200717-c358c8` | b3-rtx3090-k26 | 4 | 22 Dec 20:07 | 22 Dec 20:31 | 52 | rotate | RTX 3090 | salad | 3 | succeeded, time cap | 24.1 | 0.24 |
| `20261222-200730-dc1d25` | b3-rtx5090-k22 | 4 | 22 Dec 20:07 | 22 Dec 20:31 | 52 | rotate | RTX 5090 | salad | 3 | succeeded, time cap | 23.9 | 0.68 |
| `20261222-200743-099b4c` | b3-rtx5090-k24 | 4 | 22 Dec 20:07 | 22 Dec 20:31 | 52 | rotate | RTX 5090 | salad | 3 | succeeded, time cap | 23.6 | 0.67 |
| `20261222-200755-be4647` | b3-rtx5080-k22-g64 | 4 | 22 Dec 20:07 | 22 Dec 20:30 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 22.9 | 0.40 |
| `20261222-200807-f988a0` | b3-rtx5080-k22-g16384 | 4 | 22 Dec 20:08 | 22 Dec 20:31 | 52 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 23.8 | 0.41 |
| `20261222-203204-f82723` | b2-rtx3090-salad-d64 | 4 | 22 Dec 20:32 | 22 Dec 20:55 | 64 | rotate | RTX 3090 | salad | 3 | succeeded, time cap | 23.4 | 0.24 |
| `20261222-203217-a55e58` | b2-rtx3090-salad-d52 | 4 | 22 Dec 20:32 | 22 Dec 20:55 | 52 | rotate | RTX 3090 | salad | 3 | succeeded, target matches | 23.7 | 0.24 |
| `20261222-203228-53f865` | b2-rtx3090-vast-d64 | 4 | 22 Dec 20:32 | 22 Dec 20:56 | 64 | rotate | RTX 3090 | vast | 3 | succeeded, time cap | 24.4 | 0.28 |
| `20261222-203338-5f4710` | b2-rtx3090-vast-d52 | 4 | 22 Dec 20:33 | 22 Dec 20:57 | 52 | rotate | RTX 3090 | vast | 3 | succeeded, time cap | 23.8 | 0.28 |
| `20261222-203350-fbf1cb` | b2-rtx4090-salad-d64 | 4 | 22 Dec 20:33 | 22 Dec 20:45 | 64 | rotate | RTX 4090 | salad | 0 | cancelled, rented nothing | 11.6 | 0.00 |
| `20261222-203402-f55793` | b2-rtx4090-salad-d52 | 4 | 22 Dec 20:34 | 22 Dec 20:45 | 52 | rotate | RTX 4090 | salad | 0 | cancelled, rented nothing | 11.4 | 0.00 |
| `20261222-203447-517b9c` | b2-rtx4090-vast-d64 | 4 | 22 Dec 20:34 | 22 Dec 20:58 | 64 | rotate | RTX 4090 | vast | 3 | succeeded, time cap | 24.1 | 0.56 |
| `20261222-203557-9b2e85` | b2-rtx4090-vast-d52 | 4 | 22 Dec 20:35 | 22 Dec 20:48 | 52 | rotate | RTX 4090 | vast | 3 | succeeded, target matches | 12.5 | 0.39 |
| `20261222-203610-9c9b06` | b2-rtx5080-salad-d64 | 4 | 22 Dec 20:36 | 22 Dec 20:58 | 64 | rotate | RTX 5080 | salad | 3 | succeeded, time cap | 22.8 | 0.40 |
| `20261222-203707-e83e38` | b2-rtx5080-vast-d64 | 4 | 22 Dec 20:37 | 22 Dec 21:02 | 64 | rotate | RTX 5080 | vast | 3 | succeeded, time cap | 25.8 | 0.39 |
| `20261222-203817-61a122` | b2-rtx5080-vast-d52 | 4 | 22 Dec 20:38 | 22 Dec 20:57 | 52 | rotate | RTX 5080 | vast | 3 | succeeded, target matches | 19.1 | 0.32 |
| `20261222-203829-c7f8d1` | b2-rtx5090-salad-d64 | 4 | 22 Dec 20:38 | 22 Dec 21:02 | 64 | rotate | RTX 5090 | salad | 3 | succeeded, time cap | 24.0 | 0.68 |
| `20261222-203841-34ee14` | b2-rtx5090-salad-d52 | 4 | 22 Dec 20:38 | 22 Dec 20:50 | 52 | rotate | RTX 5090 | salad | 3 | succeeded, target matches | 11.8 | 0.53 |
| `20261222-203926-ba5251` | b2-rtx5090-vast-d64 | 4 | 22 Dec 20:39 | 22 Dec 21:02 | 64 | rotate | RTX 5090 | vast | 3 | succeeded, time cap | 23.5 | 0.75 |
| `20261222-204036-a8e7f7` | b2-rtx5090-vast-d52 | 4 | 22 Dec 20:40 | 22 Dec 20:51 | 52 | rotate | RTX 5090 | vast | 3 | succeeded, target matches | 10.8 | 0.46 |
| `20261222-210321-6dfe66` | b4-rtx5080-m1 | 4 | 22 Dec 21:03 | 22 Dec 21:31 | 52 | rotate | RTX 5080 | salad | 1 | succeeded, time cap | 28.6 | 0.15 |
| `20261222-210333-ac29f4` | b4-rtx5080-m4 | 4 | 22 Dec 21:03 | 22 Dec 21:31 | 52 | rotate | RTX 5080 | salad | 4 | succeeded, time cap | 27.9 | 0.66 |
| `20261222-210346-a71c6a` | b4-rtx5080-m16 | 4 | 22 Dec 21:03 | 22 Dec 21:32 | 52 | rotate | RTX 5080 | salad | 16 | succeeded, time cap | 28.8 | 2.44 |
| `20261222-213231-c0e1d6` | b4-rtx5080-m64 | 4 | 22 Dec 21:32 | 22 Dec 22:06 | 52 | rotate | RTX 5080 | salad+vast | 63 | succeeded, time cap | 33.7 | 10.55 |
| `20261222-220613-61816f` | b4-rtx5080-mmax | 4 | 22 Dec 22:06 | 22 Dec 22:40 | 52 | rotate | RTX 5080 | salad+vast | 96 | succeeded, time cap | 34.7 | 17.77 |
| `20261222-224103-6d3cc4` | b5-rtx5080-d64-full | 4 | 22 Dec 22:41 | 23 Dec 00:32 | 64 | rotate | RTX 5080 | salad+vast | 122 | succeeded, target matches | 111.2 | 57.73 |
| `lab-fleet-watcher-20261221T150808Z` | fleet watcher droplet | 1–2 | 21 Dec 15:08 | 22 Dec 04:27 | – | infrastructure | s-1vcpu-1gb droplet | DigitalOcean | 1 | deleted | 798.0 | 0.12 |
| `lab-fleet-watcher-20261222T145713Z` | fleet watcher droplet (phases 3 and 4) | 3–4 | 22 Dec 14:57 | 23 Dec 00:50 | – | infrastructure | – | DigitalOcean droplet `632716679` | 1 | deleted | 593.0 | 0.09 |
<!-- source: data/cmp-runs.json, built by data/build_cmp.py from p1-runs.json, p2-runs.json, en-runs.json and d64-runs.json; the second droplet from item2/ledger.md:7 and the D=64 ledger (progress.md:315). -->
<!-- facts: cmp.runs.*, cmp.cost.droplet1, cmp.cost.droplet2, cmp.cost.droplet2_hours -->

## Symbols and terms {#app-terms}

<!-- table: APP-T2 | Symbols, terms and conventions used throughout the report. -->
| Term | Meaning |
|---|---|
| try | One 2048-bit modular multiplication, then a hash, then a lookup of the low D bits of the result in a table of K keys ([[sec:bm]]). Tries are written as 2^x. |
| D | The difficulty: a try matches a key when the low D bits of its hash equal the key. The campaign used D=40 (tiny live runs), 52, 56 and 64; GPU-against-CPU checks used D=16. |
| N, M, M_g, K | N groups of keys; M keys per group, or M_g for group g when sizes vary (a range such as 3,072–5,120 means sizes drawn in it); K = N × M keys in all. |
| key seed, prime seed | Seeds that fix the key table and the prime. Phases 1 and 2 used key seed 1 throughout; phase 3 seeds 2 to 5; phase 4 one seed per run (6401 to 6436). Every run used prime seed 1. |
| v | The value that enters every try. Chain mode replaces it with each accepted solution; rotate mode derives it from the key seed and the epoch ([[sec:live-modes]]). |
| match, hit | A try whose low D bits equal a key; a try matches with probability K / 2^D [[eq:bm-mean]]. "Hit" and "match" mean the same; "hit line" is a match written to a task's outbox. |
| solution, solved group | The first accepted match on a group. A run whose goal is "all groups solved" ends at the N-th solution. |
| W, E[W] | W is the number of tries one run needs to solve every group, a random quantity; E[W] is its mean under the law [[eq:bm-ew]]: 2^43.02 tries at D=52, 2^47.02 at D=56 and 2^55.02 at D=64 for key seed 1. W / E[W] and its percentile F(W) compare a run with the law. |
| tries searched, verified, effective, measured | Searched: tries of every attempt, with an estimate at the machine's rate for attempts that left no result (phases 1–2). Verified: tries of tasks the verifier checked only, a lower bound. Effective: the audit's per-run calibrated tries (phases 1–2). Measured: tries counted exactly in per-epoch stat lines (phases 3–4). |
| epoch | A 30 s interval of rotate mode, on each machine's own clock; one value of v per epoch. Stat lines report one epoch each. |
| tick | The loop's scheduled 30 s pass on the laptop: renting, assigning tasks, heartbeats. A hand-off tick between two scheduled ticks only writes assignments. |
| live pass | The loop's 2 s pass that reads every outbox in flight, calls the referee and publishes its value ([[sec:live-channel]]). |
| up and down latency | Up: from the worker's read of a message line to the referee's verdict. Down: from the publish of a version to the worker writing it into the task's copy. |
| round trip, R | Chain mode: from a winning match being found to every machine searching under the new value; R is its fitted mean [[eq:live-interval]]. |
| verdicts | accepted, stale, already solved, duplicate, invalid ([[tab:P1-T2]]). Stale exists only in chain mode: a valid match under a value already replaced. |
| chain mode, rotate mode | The two ways v is set ([[sec:live-modes]]). Every live run started after 16:45 UTC on 21 December used rotate mode. |
| goal clock | The convention for run times: from the referee's publish of version 0 to the acceptance of the last solution, read from the run's live log. Every run time in this report is on the goal clock unless it is labelled otherwise. |
| loop clock | A run's manifest start to its manifest end; it adds start-up and teardown and is 1.3–2.2 minutes longer than the goal clock in phase 1 and 1.4–2.9 minutes in phase 2. Used only where labelled. |
| wall, window (phase 4) | The D=64 programme's runs stop on a match count or a time cap, not on a goal. Wall: the orchestrator's launch to its done event. Window: minutes with stat lines, on the laptop's receive times. |
| worker clock, laptop receive time | Stat lines carry the worker's time t; the loop stamps each message on arrival. Rates use the worker's clock; time axes in phase 4 use the receive times. |
| in-task, sustained and probe rate | In-task: a verified task's tries over its search time (phases 1–2). Sustained: the median over a machine's stat lines after its first two of each attempt (phase 4). Probe: a short timed benchmark on one box, 11–31% above sustained rates. All per card, as 2^x tries/s. |
| machine time | Billed $/h × rented time, rent to delete. Vast's $/h is the billed `dph_total`; Salad's is its batch list price, assumed billed. |
| billing tail | Billing assumed to continue after a delete: Salad 1,860 s, Vast 600 s, RunPod 300 s per machine. Assumed, never measured on Salad. |
| accounted, ledger | Accounted: machine time plus the assumed tails, the lab's own `spent_usd`, summed from the runs' manifests. Ledger: the running record kept during a phase. |
| cost bases per try | In-task: $/h over the in-task or sustained rate, the cost of a machine while it searches. All rented: machine dollars over tries searched (boot, idle, dead launches and the cut-off at the goal included). All rented + one tail: adds one assumed tail per machine. All as $ per 2^40 tries, one D=64 task; the sources' $ per 10^12 tries are converted by × 1.0995. |
| dead launch, cut short | A machine never ready within the 1,200 s boot allowance; a machine still booting when the goal ended the run is cut short, not dead. |
| bid rental, unverified host | Vast interruptible rental at a bid price; a host Vast has not verified. Both opt-in from phase 2. |
| fixed fleet, optimise mode | A fleet of the machines asked for; or one the loop composes from several cards by measured price per try. |
| referee, verifier, `check_chain` | The pure function in the loop that judges every message ([[sec:live-referee]]); the task checker run on finished tasks; the script that re-derives every accepted solution after a run. |
| stat line | One line per task per epoch with its exact tries and matches (phases 3–4). |
| kernels | mont32 and eo (phase 1), shoup (phase 2: Shoup's fixed-multiplier product), and the lookup schedules `pipe`, `csb`, `fence` and `pipe_csb_fence` (phase 2). `auto` picks per architecture ([[sec:p2-kernels]]). |
| run names | Phase 1: probes 1–3, run 0, run 1, run 5, R0, R0b, R1, run 3, scale, P1-D56 (written P1 in some figures of phases 2 and 3). Phase 2: D1–D5. Phase 3: E1–E4. Phase 4: the smoke and blocks 2 to 5. |
| intervals | Count ratios: exact (Garwood) Poisson 95% intervals. Rates and costs: 95% percentile bootstrap over machines. Solved groups: the expected count ± 1.96 sd (a band, not a test). Ranges in brackets of one run are min–max. |
<!-- facts: p1.cfg.epoch_s, p1.cfg.pass_s, p1.cfg.tick_s, p1.law.ew_d52_log2, p1.law.ew_d56_log2, p2.law.log2_EW64, p1.clock.diff_min, p1.clock.diff_max, p2.clock_gap_lo, p2.clock_gap_hi, p2.kg.probe_above_lo, p2.kg.probe_above_hi, p2.salad_tail_s, p2.vast_tail_s, p2.runpod_tail_s, p1.cfg.to_2p40, p1.cfg.boot_allowance_s, cmp.src.d64.key_seed_first, cmp.src.d64.key_seed_last, en.E*.key_seed -->

## Decisions index {#app-decisions}

[[tab:APP-T3]] lists every ruling and owner decision named in the report, in time order, with its reason and what it would cost if wrong, as the ledgers recorded them. "Owner" marks the owner's own decisions; R-L marks the coordinator's rulings of phases 1 and 2, R-M those of the D=64 programme; "operator" marks calls of the session that ran phase 3. Where a ledger did not time a ruling, its place is given by the events around it. All times UTC.

<!-- table: APP-T3 | Decisions index: every ruling and owner decision of the campaign, with when, what, why and the cost if wrong as recorded ("not recorded" where the ledger gives none). -->
| Id | When | Decision | Why | Cost if wrong | Section |
|---|---|---|---|---|---|
| owner | 21 Dec 13:57 | Design approved: the benchmark's rule; the referee in the laptop's loop; 2 s polls; a $100 cap for all of phase 1; Salad allowed; proof of concept at D=52 on RTX 4080s | the owner's choices | not recorded | [[sec:p1-design]] |
| R-L1–R-L3, R-L6 | 21 Dec, build | Test fixtures, two parallel lanes, pipelined reviews, fix rounds | organising the build | changed no run | [[sec:p1-decisions]] |
| owner | 21 Dec, before run 0 | "you can run multiple experiments in parallel" | shorten the waiting | not recorded | [[sec:p1-decisions]] |
| R-L4 | before 15:10 | Run 0 on three providers at once; run 5 beside run 1 once run 1 is healthy | the owner's instruction | one wasted run's spend | [[sec:p1-decisions]] |
| R-L5 | before 14:24 | GPU probe early, from a clean worktree | find GPU-only bugs hours earlier | at most $1 | [[sec:p1-run0]] |
| R-L7 | before 14:43 | RunPod's part of run 0 on an RTX 5080 | RunPod had no RTX 4080 | RunPod untested in a large live run | [[sec:p1-run0]] |
| R-L8 | before 15:10 | Run 5 kept at D=56, budget raised to $45 | the owner-approved shape; the probe rate made the run longer | run 5 ends on its budget | [[sec:p1-decisions]] |
| R-L9 | 15:10 | Run 0 launched before the loop's review returned | find live-path bugs on real machines in parallel | at most $3 and a rerun | [[sec:p1-run0]] |
| R-L10 | before 15:17 | Salad at low priority | its RTX 4080 batch class was empty | preemptions | [[sec:p1-run0]] |
| R-L11 | 15:51 | Run 1 launched on 948c191 with reviews pending | the open finding cost cents; saves about 1 h | run 1 not exactly the reviewed code | [[sec:p1-run1]] |
| R-L12 | 16:06 | Run 5 on 12 RTX 5080s, budget $35 | run 1 held Vast's few RTX 4080s; the RTX 5080 ran 1.43 times faster | run 5 measures the RTX 5080, not the RTX 4080 | [[sec:p1-run5]] |
| R-L13 | 16:06 | Run 5 started after 14 healthy minutes of run 1, not 30 | the live path was proven at scale | a late fault hits both runs | [[sec:p1-run5]] |
| owner | ~16:30 | "lets not make the v as a chain but as a rotating list" | not recorded | not recorded | [[sec:live-modes]] |
| R-L14 | after 16:30 | Rotate as a new mode; chain stays the default | runs 1 and 5 must still verify from their parameters | one more parameter per run | [[sec:p1-decisions]] |
| R-L15 | after 16:30 | Epochs on each machine's own clock; the solved set published to tasks | the referee has no clock, so it stays pure and replayable | the benchmark no longer measures reaction time | [[sec:live-modes]] |
| owner | ~16:45 | "i dont want v to be repeated"; rotate mode becomes the proof of concept | not recorded | not recorded | [[sec:p1-run5]] |
| owner | 16:46 | Run 5 cancelled at 226 groups | follows from the decision above | not recorded | [[sec:p1-run5]] |
| R-L16 | after 16:45 | Run 2 becomes R1 (rotate, beside run 1); run 3 rotate for scaling; run 4 re-decided later (dropped) | rotate is the proof of concept | not recorded | [[sec:p1-rotate52]] |
| R-L17 | after 16:45 | Run 1 left to finish as the chain baseline | the owner asked how much rotation helps | about $3 on a design the owner dropped | [[sec:p1-chain-vs-rotate]] |
| R-L18 | 16:45–17:28 | Per-provider latency only in the report tool, not in `lab status` | the report is where runs are compared | no live per-provider view | [[sec:p1-decisions]] |
| R-L19 | 17:28 | Run 3 on 30 RTX 5080s with Salad at batch priority, budget $8 | Salad batch was the cheapest | preempted Salad machines lose their task's tail | [[sec:p1-rotate52]] |
| R-L20 | 18:00 | P1-D56 started at once on 4fbe914 with 26 asked, without the fleet-cap fix | waiting about 1 h for the fix would end later | about 0.5 h slower than a fixed fleet | [[sec:p1-d56]] |
| R-L21 | 18:09 | Scale run: 32 Salad RTX 5080s on the cap fix, budget $8, beside P1-D56 | validates the cap fix, Salad at scale and scaling | $3–6 of Salad time | [[sec:p1-rotate52]] |
| owner | ~18:15 | A second $100 budget for phase 2, its scope in the owner's words, then kept to the three existing vendors | not recorded | not recorded | [[sec:p2-aims]] |
| owner | 18:30 | Twelve hours unattended, no prompts | not recorded | not recorded | [[sec:p2-aims]] |
| R-L22 | 18:35 | Phase 2 starts at once beside P1-D56; money kept per phase | the twelve-hour deadline | phase-2 money spent about 3 h earlier | [[sec:p2-decisions]] |
| R-L23 | 18:30–18:35 | Publish no container image; boot work uses public images and the lab's object storage | an outward-facing publish needs the owner | the largest boot lever stays a recommendation | [[sec:p2-decisions]] |
| R-L24 | 18:30–18:35 | Read the three vendors' terms before any run larger than a probe | a term might forbid this workload | a delay of the D runs | [[sec:p2-vast]] |
| R-L25 | 18:45–18:55 | Continue on all three vendors, lean on Salad, keep Vast at tens of machines until the owner acts | the terms plainly allow Salad and RunPod | a Vast account flag | [[sec:p2-decisions]] |
| owner | ~18:55 | Vast approved the workload in writing; Vast usable at any scale within the budget | not recorded | not recorded | [[sec:p2-vast]] |
| R-L26 | 18:55–19:28 | Opt-in for unverified Vast hosts, default unchanged | the verified filter was the one filter costing real supply | dead launches waste boot minutes | [[sec:p2-vast]] |
| R-L27 | 18:55–19:28 | A user-global slow-host memo for Vast, 24 h, ranking only | the host predicts a slow boot | a good host ranked lower for a day | [[sec:p2-vast]] |
| unnumbered | 18:55–19:47 | Defer a cap on preemptions per task | the run budget bounds it | a few extra boots and tails | [[sec:p2-decisions]] |
| R-L28 | before 19:59 | D1 on the merged vendor code with the eo kernel | measure the vendor gains at scale early | one D=52 run (about $4) | [[sec:p2-d1]] |
| R-L29 | before 20:34 | D2: 48 RTX 5080s, Salad and Vast bids, shoup, $25, 4 h timeout | kernel and vendor code merged and reviewed | none for the run's results | [[sec:p2-d2]] |
| R-L30 | before 20:35 | D3 beside D2: 16 Vast RTX 5090 bids, $5 | the fastest card and the bid opt-in at scale | about $2 | [[sec:p2-d3]] |
| unnumbered | 23:18 | D4: optimise mode on Salad-only mixed cards at D=56, $35 | the plan's last untested item | up to $35 | [[sec:p2-d4]] |
| unnumbered | 23:21 | One more kernel round (lookup), cap $6 | the RTX 3090 becomes the best card per dollar if its lookup stall goes | up to $6 and an unmerged branch | [[sec:p2-lookup]] |
| unnumbered | 22 Dec 01:05 | D5 = D4 on the lookup code, $30, launched before that code's review ended | `check_chain` re-verifies every solution | up to $30 and a rerun | [[sec:p2-d5]] |
| unnumbered | 01:05–01:20 | Fold the lookup review's cheap minors into its one fix round | the deadline | a larger re-review | [[sec:p2-decisions]] |
| unnumbered | 04:05 | Let D5 run to its goal or its 4 h timeout | its ending is the live test of the anomaly | up to about $12 more | [[sec:p2-rerun]] |
| unnumbered | 04:05–04:31 | Fix the re-run bug loop-side; merge only if review and gates finish by about 06:15 | it loses real solutions | an unmerged branch | [[sec:p2-rerun]] |
| unnumbered | 04:31–04:56 | Fold documentation minors into a last small wave; defer the hashing-cost and memory minors | the documentation could mislead other referee authors | a slower pass at very large outboxes | [[sec:p2-decisions]] |
| unnumbered | 04:56 | Read the last 27-line diff instead of sending it for re-review | no logic change; the deadline | a wording slip | [[sec:p2-decisions]] |
| owner | 22 Dec, before 14:56 | Approve the slow-endings plan ("do 1 and 2"): three or four D=56 runs, $43–91, hard cap $91 accounted | settle the excess before D=64 | not recorded | [[sec:en-prereg]] |
| operator | 14:56 | Measures and decision rules fixed, made numeric and sealed by sha256 before any run | pre-registration | not recorded | [[sec:en-seal]] |
| operator | 14:58 | E2 on 48 Vast RTX 5080s as a control beside E1 on Salad; E3 and E4 after, E4 only if the spend so far plus $28 stayed within $91 | another vendor as control; Salad's quota holds one run at a time | not recorded | [[sec:en-runs]] |
| rule | 22 Dec | Verdict: chance plus selection, no defect; D=64 planned at 1.0 × E[W]; no change to the worker or the loop | the pre-registered rule row that fired | D=64 costs and times about 1.44 times larger, about $867 more on the 48-card projection | [[sec:en-verdict]] |
| operator | 22 Dec, after E4 | The watcher droplet handed to the D=64 session, not deleted | the D=64 programme needed one | not recorded | [[sec:en-costs]] |
| owner | 22 Dec | D=64 programme: matches as a function of time, no need to run to completion; D=64 and D=52; Salad and Vast; $500 and a 16-hour window | not recorded | not recorded | [[sec:d64-programme]] |
| owner | 22 Dec | Design approved; build and run without further input | not recorded | not recorded | [[sec:d64-programme]] |
| R-M1–R-M3 | 22 Dec, build | `io_workers` in the plan; an on-disk key-table cache; tick lines in the loop log | measure without the table build; report tick times | one env var; a stale cache if the key misses a parameter; one parser line | [[sec:d64-decisions]] |
| unnumbered | 22 Dec, build | An agent stopped by API safeguards is re-dispatched once on a narrower brief | standing ruling | not recorded | [[sec:d64-decisions]] |
| unnumbered | 22 Dec, build | Fold two minor findings of the analysis tool into Task 6 | small fixes | not recorded | [[sec:d64-decisions]] |
| R-M4, R-M5 | 22 Dec, build | `io_workers` = 64; accept slower ticks with several Vast loops at once | a few minutes of ramp is acceptable | a few minutes of ramp per run; slower re-assignment | [[sec:d64-decisions]] |
| R-M6, R-M7 | 22 Dec, build | Leave the deferred minors; one cheap real entry before the window | the real launch path had never run | about $2.5 | [[sec:d64-decisions]] |
| R-M8–R-M10 | before 19:40 | Exclude the orchestrator's files from git; no extra stop rules; keep block 3's task timeouts | the budget caps money; runs checked every 20 to 30 minutes | not recorded (R-M8: a harmless dirty snapshot) | [[sec:d64-decisions]] |
| R-M11, R-M12 | before 19:40 | The window opens with the smoke entry; send three status-read fixes back before the window | each fix could cancel a healthy block-5 run | about 20 minutes before the window | [[sec:d64-decisions]] |
| R-M13 | before 19:40 | Block 5's latest start for its full 11 h is 4 h 09 min into the window; accept a shorter block 5 | the planning number was wrong | a wider interval if K stays at 2^22 | [[sec:d64-decisions]] |
| R-M14 | before 19:40 | Park out-of-scope items; check block 3's 2^26 rate before choosing K | keep the window | not recorded | [[sec:d64-decisions]] |
| R-M15 | 19:40 | Use the providers file without its `PATH` line | the loader does not expand `$PATH` | not recorded; the first launch failed and rented nothing | [[sec:d64-programme]] |
| R-M16 | 19:41–20:05 | Block 5's K by a pre-registered rule: the largest of 2^22, 2^24, 2^26 at 0.8 × the 2^22 rate or better | keep most of the speed, gain matches per try | too small widens block 5's interval; too large shortens block 5 | [[sec:d64-nm]] |
| R-M17 | before 20:05 | Run order smoke, block 3, 2, 4, 5 | block 3 gives K early; Salad's ceiling makes blocks 2 and 3 two waves anyway | not recorded | [[sec:d64-programme]] |
| R-M18 | after 21:03 | Drop the offline recomputation of every listed match | the likely trigger of an agent stop | the report must say matches were checked live and at verification only | [[sec:d64-checks]] |
| owner's proposal | 23 Dec 00:32 | Block 5 stopped at 1,537 matches (±5%) instead of solving every group; D=64 planned from the law | the owner's "no need to run to completion" | not recorded | [[sec:d64-projection]] |
<!-- facts: p1.time.spec_approved, p1.money.cap, p1.cfg.pass_s, p1.ledger.rl5_usd, p1.ledger.rl8_budget, p1.ledger.rl9_usd, p1.ledger.rl11_h, p1.run5.budget, p1.ledger.rl12_rate_ratio, p1.ledger.rl13_min, p1.ledger.rl13_planned_min, p1.time.decide_rotate, p1.time.decide_norepeat, p1.run5.accepted, p1.ledger.rl17_usd, p1.run3.machines_asked, p1.run3.budget, p1.d56.machines_asked, p1.ledger.rl20_wait_h, p1.ledger.rl20_slower_h, p1.scale.machines_asked, p1.scale.budget, p1.ledger.rl21_usd, p1.time.budget2, p1.ledger.phase2_budget, p1.time.unattended, p1.ledger.unattended_h, p1.time.phase2_start, p1.ledger.rl22_h, p2.t.vast_approval, p2.vast.memo_ttl_h, p2.rl28_usd, p2.d2.asked, p2.d2.budget, p2.d2.timeout_h, p2.d3.asked, p2.d3.budget, p2.rl30_usd, p2.d4.budget, p2.lookup_cap, p2.d5.budget, p2.rl_d5_extra, p2.t.fix_deadline, p2.lost.diff_lines, en.cost.approved_lo_usd, en.cost.cap_usd, en.prereg.sealed_utc, en.d64.excess, en.d64.salad3090_usd_added, d64.cost.cap, d64.cost.block5_budget, d64.k.rule.result_5080, d64.b5.matches_observed -->

## Source disagreements {#app-disagreements}

Where two sources give different values for the same quantity, [[tab:APP-T4]] records what each says and which the report uses. The rule throughout: the audited fact base of 22 December and the run files over the phase reports written during the runs, and one basis (the goal clock, the manifests' money, tries searched or measured, named) over a mixture. The first six rows were settled when the parts were integrated; the rows after them up to the smoke run were recorded by the parts' writers; the last eleven come from the independent review of the whole report. Rows marked "changed" altered a number or a cell of a part.

<!-- table: APP-T4 | Source disagreements and how each was settled. -->
| Where | What the sources say | What the report uses, and why |
|---|---|---|
| Lost hits ([[sec:p2-rerun]], [[sec:en-hypotheses]], Summary) | The campaign specification and the phase-2 brief named 56, "a lower bound, not 58", as the audit's figure. The audit's synthesis and its check summary (item A5f) name 58, the stats analyst's exact twin-line count, and call the build analyst's 56 (30 s margin; 55 at 60 s) a coarser count. | 58 everywhere, with 56 beside it in [[tab:P2-T12]]; the audit adjudicated it. Both counts are lower bounds: losses in attempts that never returned are invisible. |
| Phase-1 total ([[sec:p1-costs]], [[sec:cmp-cost]]) | phase1-report.md and spend.md: $42.50 (the ledger's rows re-added, $42.4965); the ledger's line at 23:18 UTC: $42.38; the runs' manifests: $42.58 (the Salad re-check entered as "~0.05", recorded as $0.1347). | $42.58 from the manifests (audit M02), the basis used for every phase. |
| Money of phases 1 and 2 ([[sec:cmp-cost]]) | The synthesis: "$109.84 = $81.10 machine + $28.82 tails". | $109.84 is the ledgers' sum; the parts add to the manifests' $109.92 (check summary A5c). The manifests are used. |
| E2's spend ([[sec:en-costs]], [[sec:cmp-cost]]) | The slow-endings part: split not recorded, "not reproduced from fleet_state.json". | Changed: fleet_state.json gives $20.91 of machine time and $5.25 of assumed Vast tails, which reproduce the manifest's $26.16 to the cent; EN-T10's Salad-tail cell for E2 now reads 0 (E2 rented no Salad machine). |
| Second watcher droplet ([[sec:en-costs]], [[sec:cmp-cost]]) | The slow-endings part: cost not recorded; the D=64 ledger: deleted at the end. | Changed: about $0.09, estimated at the listed $0.009/h over 9.9 h (deployed 14:57, deleted 00:50–00:59); reported beside the accounted total, not in it. |
| Clock names ([[sec:d64-fleet]], [[sec:app-terms]]) | The D=64 draft used "loop clock" for the laptop's receive times; phases 1 to 3 use it for manifest start to end. | One convention, stated in [[tab:APP-T2]]; the D=64 text now says "laptop receive times". No value changed. |
| Run times, phase 1 ([[sec:p1-method]]) | phase1-report.md's table mixes clocks: run 1 141 min, R1 27.5, run 3 22.9 and scale 18.0 are manifest start to end; P1-D56's 312.6 is version 0 to the last solution. | The goal clock for every run: run 1 139.7, R1 26.1, run 3 21.4, scale 15.8, P1-D56 312.6 min. |
| Scale run messages ([[sec:p1-rotate52]]) | phase1-report.md: 1,060; live/log.jsonl and the manifest: 1,042 (1,024 accepted + 18 already solved). | 1,042. |
| Run 3 machines ([[sec:p1-rotate52]]) | phase1-report.md and spend.md: 22 RTX 5080s (17 Vast, 5 Salad); fleet_state.json: 21 rentals (16 Vast, 5 Salad) from 23 rent decisions, 2 refused, never more than 20 live. | 21 rented, at most 20 live. |
| Run 1 machines ([[sec:p1-run1]]) | phase1-report.md: 12 RTX 4080s; 12 were asked, 11 rented, 9.3 alive on average (the mid-run analysis saw 10 at its snapshot). | 12 asked, 11 rented. |
| R1 machines ([[sec:p1-rotate52]]) | phase1-report.md: 14; 14 were asked and 15 rented, one a dead launch. | 14 asked, 15 rented. |
| Chain-mode waste ([[sec:p1-run1]]) | phase1-report.md: 3.0 times (verified tries, 26.7 × 10^12); the synthesis: 3.2–3.6 times (3.586 is run 1's tries over R1's, which includes R1's luck); tries searched over the law's mean: 3.15. | 3.15 E[W] searched, 2.98 verified. |
| P1-D56 tries ([[sec:p1-d56]]) | phase1-report.md: 1.43 times (verified tries); the perf audit: 1.489 (tries searched); the stats audit: 1.438 (calibrated effective tries). | Different bases, each reported with its basis. |
| P1-D56 fleet rate ([[sec:p1-d56]]) | phase1-report.md calls 11.8 G tries/s the measured fleet rate; that is the peak one-minute rate (2^33.46). | The mean over the goal clock, 2^33.40 tries/s. |
| Search-alone predictions ([[sec:p1-time]]) | spend.md and phase1-report.md: R1 1,756 s, P1-D56 11,217 s, from equal group sizes (7.7% low). | 1,902 s and 12,152 s at the same fleet rates (stats audit M7). |
| P1-D56 last three groups ([[sec:p1-d56]]) | phase1-report.md: "expected to take about 46 min". | 59.6 min: the three open groups' sizes at the end-phase fleet rate (derived in build_p1.py). |
| Up-latency label ([[sec:p1-latency]]) | phase1-report.md: "hit found -> referee"; the values start at the worker's read of the line, 0.42–1.10 s after the match (run0.md). | The correct label. |
| Run 1 round trip ([[sec:p1-run1]]) | The probe analysis assumed 6.5 s; the mid-run fit gave 5.0–5.3 s; the part fits 5.07 s on swaps with E[X] under 2 s (5.57 s averaging every swap after 600 s, a noisier estimate). | 5.07 s. |
| D2 run time ([[sec:p2-d2]]) | The phase-2 report and spend.md: 81.0 min, the loop clock; the goal clock is 78.0 min. | 78.0 for every comparison (perf findings section 6, stats claim L1-D2). |
| D2 against phase 1 ([[sec:p2-d2]]) | phase2-report D: "3.9x faster (81 vs 313 min)", the loop clock against the goal clock. | On one clock 4.0 times (goal; 3.88 on the loop clock), and 2.6–2.8 times with luck removed (P = 0.06). |
| Fleet rates ([[sec:p2-runs]]) | "33.7 G/s" (D2, phase-2 report and ledger) and "44.6 G/s" (D4) sum every machine's median rate. | The means over the goal clock: 2^34.81 (D2) and 2^34.56 (D4) tries/s. |
| D2 search-alone prediction ([[sec:p2-d2]]) | phase2-report: 3,922 s predicted from search alone, with every group at the mean size (7.7% low). | Not used: D2 is compared with the time simulated for its fleet, and finished at its 59th percentile. |
| D5 against D4 ([[sec:p2-d5]]) | phase2-report: "33% faster than D4 up to the 1,022nd solution". | It reads D4's slow draw as speed; luck-free the difference is 13%. |
| D4's first hour ([[sec:p2-d4]]) | phase2-report: "about 22 G/s for the first hour, against D2's 34 G/s from the start". | The audit: D4 19.6 G/s over the first hour, D2 29.2, 31.5 after the ramp, 33.9 at the peak minute. |
| Shoup on the RTX 4090 ([[sec:p2-shoup]]) | phase2-report C and the kernel report: "+27%", one box at best of repeats. | The median of three boxes, +22.5% (21.8–25.4). |
| eo against mont32 ([[sec:p2-kernels]]) | The synthesis: "+30% (Blackwell) to +43% (Ampere/Ada) on every box"; these are medians, per box 25.5–44.7% (check summary A5b). | The medians with their box ranges ([[tab:P2-T5]]). |
| Live RTX 5080 eo to shoup ([[sec:p2-kernel-live]]) | perf findings and an earlier synthesis: 1.17 (1.08–1.26). | The data give 1.1648, so 1.16 (check summary A1). |
| Probe against in-task rate ([[sec:p2-kernel-live]]) | perf findings and the synthesis: probes read "10-25%" above sustained rates. | In-task is 0.77–0.90 of the start-up benchmark, so probes read 11–31% high (check summary A2). |
| Salad against Vast ([[sec:p2-price]]) | phase2-report A and hardware-probes.md: Salad "1.5-1.9x" better per dollar for the same card, from one-box probes. | Live: 1.3–1.7 times (1.44 in-task in D2, 1.34 with tails). |
| Probe tries per dollar ([[sec:p2-probes]]) | Probe tables overstate in-task value (Salad RTX 5080 eo 18.0 × 10^12 tries per dollar on the probe against 14.5 × 10^12 in-task in phase 1). | The probe table is kept as a ranking only. |
| Probe rates ([[sec:p2-probes]]) | hardware-probes.md quotes attempt 1 of each probe (Salad RTX 5080 0.749, Salad 5090 1.019 G tries/s); the audited table takes the median of repeats (0.748, 1.018). | The audited medians; the differences are at most about 3%. |
| End-phase verdict ([[sec:p2-excess]]) | phase2-report conclusion 7 and the end-phase report: "the end is not slower than the maths says" (89 solutions against 87.9 expected with 10 or fewer open, nine rotate runs pooled). | Not supported for the D=56 runs (0.854 of the bulk rate with 50 or fewer open, P = 0.010); reported as open at the end of phase 2. |
| Re-run bug's effect ([[sec:p2-rerun]]) | phase2-report conclusion 8: "so the bug lengthened those runs"; and "re-runs wasted the first run's compute, ~3% of D5". | No lost hit was on a last-solved group: realised cost 0 s (expected 0.1–2.8%). The redone tries (about 2^42.75 in D5) were real search whose other hits were delivered: reported as redone billable work. |
| D3 preemptions ([[sec:p2-d3]]) | spend.md, the ledger and the phase-2 report: 5 of 14 bids preempted; fleet_state.json marks 6 (one probably seen after the goal). | 6, with five within about 6 minutes. |
| D1 and D3 never-ready machines ([[sec:p2-supply]]) | The perf run table: 5 and 8 "dead launches". | No machine reached the 1,200 s allowance; they were booting when the goal came: cut short, not dead. |
| Rents ([[sec:p2-supply]]) | spend.md: "44 rents" (D1), "58" (D2), "28" (D3), counting refused creates. | Machines rented 41, 56 and 21; rent decisions 44, 58 and 28. Both given. |
| D1's tail ([[sec:p2-d1]]) | phase2-report: "about $2.8 of D1's $3.98" is the Salad tail. | The tails were $2.81 in all: Salad $2.56, Vast $0.25. |
| D=64 options ([[sec:p2-d64]]) | phase2-report: $1,670 / $2,110 / $2,160 / $3,050 (in-task × E[W]), leaving out churn, boot and tail, with a Vast price ($0.21/h) below D2's measured median ($0.223/h). | The audit: $1,965 / $2,223 / $2,534 / $3,594 at one tail. |
| GPU against CPU ([[sec:p2-kernel-live]]) | phase2-report conclusion 2: "checked GPU against CPU on every card". | The checks ran on a 128-key table at D=16; the full table was checked only through a host replica of the lookup. |
| D2 searching share ([[sec:p2-d2]]) | phase2-report: "about 87% of machine time was spent searching". | The audit's state split: 85.7%. |
| Salad tail shares ([[sec:p2-costs]]) | The synthesis: "Salad tails are 25-28% of D2/D4/D5"; that holds for all tails; Salad's alone is 21%, 28% and 26% (check summary A5e). | Both given. |
| Phase-2 report time ([[sec:p2]]) | Its header: "final (2026-12-22 ~06:00 UTC)". | Its last commit is 05:10:41 UTC. |
| Cause of the earlier excess ([[sec:en-verdict]]) | item2/VERDICT.md: the earlier 1.44–1.56 × E[W] "came from runs whose late-phase tries were partly estimated". The fact base: on verified tries only (a lower bound) P1-D56 needed 1.429 × E[W] (97.2nd percentile) with 4% estimated; D4 and D5 1.322 and 1.345. | The fact base; the pre-registered decision does not depend on the attribution. |
| Basis of the earlier excess ([[sec:en-earlier]]) | facts/stats, calibrated effective tries: 1.438, 1.005, 1.559, 1.530, Fisher P = 8.6 × 10^−4; facts/perf, uncalibrated searched tries: 1.489, 0.983, 1.601, 1.692, Fisher P = 2.6 × 10^−4. | The stats values, as the synthesis directs. |
| End-phase intervals ([[sec:en-m4]]) | The fact base uses a Gamma interval; the pre-registered script the Garwood interval: upper bounds 1.444 and 1.451 for the pooled E1–E4 ending. | Each series with its own source's method, labelled; [[fig:EN-F6]] uses the Gamma interval for both. |
| Keys in measure 1 ([[sec:en-measures]]) | run-plan.md: "4,194,813-ish total keys of this seed" (key seed 1's K); the operationalisation and the script: each run's own K (4,156,118 to 4,211,940). | The operationalisation, which is the sealed definition. |
| E1–E4 durations ([[sec:en-costs]]) | VERDICT.md and the item-2 ledger give "Minutes" 90.5, 72.0, 72.7, 74.0: the loop clock. On the goal clock: 87.2, 68.9, 69.7, 71.1. | Both, labelled; only goal-clock times are compared with earlier runs. |
| Block 4's top rung ([[sec:d64-scaling]]) | report.md: 113 rented, 101 searching, 94 alive; the D=64 ledger: "the market gave 94 of 165". | Both right: 94 is the steady-state median alive, 113 the rentals. |
| Block 2 runs ([[sec:d64-parameters]]) | The D=64 ledger: "14 measured runs". | The block-2 invocation measured 13 (16 entries, 2 cancelled, the smoke counted separately), 14 with the smoke. |
| Block 5 budget ([[sec:d64-deviations]]) | The spec: $400; the plan and the ledger: $360. | $360, as run. |
| Live latency at scale ([[sec:d64-tick]]) | The D=64 ledger first: "live latency stays flat"; corrected later in the same ledger. | Only publish-to-worker stays flat; the up path grows from 1.9 to 5.0 s. |
| The smoke run ([[sec:d64-programme]]) | report.md treats the first block-2 entry and the smoke as one run (`20261222-194103-4879c1`). | The plan lists 16 block-2 entries with the smoke inside them, so the 36 runs are 16 + 14 + 5 + 1. |
| Phase-1 end ([[sec:p1]]) | The phase-1 text said the D=56 run ended "recorded at 23:18 UTC", the ledger's entry; P1-D56's manifest ends at 23:14:06, as do [[tab:APP-T1]] and the timeline. | Changed in review: 23:14 UTC, the run's own record, with the ledger's 23:18 named. |
| Run 5 matches against the law ([[sec:p1-run5]]) | The interval 0.930–1.085 was a normal approximation, while [[sec:bm-stats]] states the exact (Garwood) interval for every ratio. | Changed in review: 0.932–1.088, the Garwood interval, now computed in data/build_p1.py; run 1's 0.999–1.024 is the same at three decimals. |
| D=64 tables rounded twice ([[tab:D64-T8]], [[tab:D64-T10]], [[tab:D64-T11]], [[tab:D64-T13]], [[tab:D64-T15]]) | Cells taken from two-decimal figure data and rounded again: up p50 at 1 machine 2.6 (fact 2.653), down p50 at 4 machines 2.6 (2.652), down p95 at 1 machine 3.1 (3.153); aggregate over one machine at 4 machines 4.3 (from the figure data's 4.35; the facts' log2 rates give 2^2.12); RTX 4090 Vast D=64 with one tail 0.161 (0.1605), RTX 5080 Vast D=64 with one tail 0.174 (0.1745), RTX 5090 Vast mean in-task 0.099 (0.0985; the text said 0.098); block-5 Vast with one tail, upper end 0.185 (0.1855); RTX 3090 at K = 2^26 2^28.77 (28.765). | Changed in review to the facts rounded once: 2.7, 2.7, 3.2; 4.4; 0.160, 0.175 (and the mean rows' ranges), 0.098; 0.186; 28.76. |
| Run 5 spend ([[tab:APP-T1]]) | 2.58, from the run list's 2.575, itself rounded from the manifest's 2.5745; the phase-1 text gives $2.57. | Changed in review: 2.57. |
| Vast against Salad, per-try speed (Summary, [[sec:d64]], [[sec:d64-hardware]]) | "Within noise" for a block-5 ratio of 0.93 whose crude interval, 0.90–0.99, excludes 1. | Changed in review, no number changed: in block 5 Vast's RTX 5080s ran at 0.93 of Salad's, a small real gap; over blocks 2 to 4 both providers' RTX 5080s averaged 2^29.43 tries/s. |
| Tries per match, D=64 against D=52 (Summary, [[sec:d64]]) | "2^12 times more tries" per match; block 5 used K = 2^26 and the D=52 runs K = 2^18 to 2^26. | Holds at equal K only; "at the same K" added. |
| Salad-tail scenarios (Summary finding 11) | $217.53 and $331.59 sat beside the runs' $274.44, but are the parts' $274.56 (which includes the first droplet) without and with twice the Salad tail. | The basis is named in the finding; no number changed. |
| Open items ([[sec:cmp-open]]) | The finding said five items wait on the owner; [[tab:CMP-T6]] lists six. | Changed in review: six. |
| Bootstrap resamples ([[sec:bm-stats]]) | "4,000 resamples" for every rate and cost interval; that is phase 4's count, while the audit of phases 1 and 2 used 10,000 (perf/scripts/card_rates.py). | Changed in review: both counts given. |
| Rotate-mode messages per solution ([[tab:CMP-T4]]) | 1.00–1.09 for "every other live run"; the two 64-group validation runs R0 and R0b sent 1.14 and 1.23. | Changed in review: the range is named for the 1,024-group runs and the two others are given. |
| Figure headlines ([[fig:D64-F2]], [[fig:D64-F8]], [[fig:D64-F9]], [[fig:CMP-F3]]) | "ran slightly above its band" (the curve left its pointwise band at 5.6% of lines and ended inside it); "Salad is about half the price of Vast" (between half and two thirds by card); "providers agree to within 7% for the same card" (true of the RTX 5080 only); "the D=64 programme's fleets ran at the same rate" (block 5's Vast RTX 5080s ran at 0.93 of Salad's). | Changed in review in data/build_d64.py and data/build_cmp.py; no data value changed. |
<!-- facts: p1.d56.end, p1.run5.matches_ratio_lo, p1.run5.matches_ratio_hi, p1.run1.matches_ratio_lo, p1.run1.matches_ratio_hi, d64.scale.n1.up_s_p50, d64.scale.n4.down_s_p50, d64.scale.n1.down_s_p95, d64.scale.n4.log2_aggregate, d64.scale.n1.log2_aggregate, d64.hw.4090.vast.D64.usd_per_2p40_all_rented_tail, d64.hw.5080.vast.D64.usd_per_2p40_all_rented_tail, d64.hw.5090.vast.mean.usd_per_2p40_in_task, d64.b5.vast.usd_per_2p40_all_rented_tail_k1, d64.k.3090.K26.N1024.rate, p1.run5.spent, d64.b5.vast_over_salad.rate, d64.machine_rate.5080.salad.K_le_2p24, d64.machine_rate.5080.vast.K_le_2p24, cmp.cost.runs, cmp.cost.parts, cmp.cost.salad_tail_x0, cmp.cost.salad_tail_x2, cmp.src.p12.bootstrap_resamples, cmp.src.d64.bootstrap_resamples, p1.r0.msgs_per_solution, p1.r0b.msgs_per_solution, d64.b5.solved_t.frac_above_band, p2.lost.total, p2.lost.total_coarse, p1.money.total_manifests, p1.money.total_ledger, p1.money.ledger_close, p1.recheck.spent, cmp.cost.p12.ledger, cmp.cost.p12.machine, cmp.cost.p12.tails, cmp.cost.p12.parts, cmp.en.E2.machine, cmp.en.E2.tail, en.E2.spent_usd, cmp.cost.droplet2, cmp.cost.droplet_price, cmp.cost.droplet2_hours, cmp.src.dis.* -->

Besides the settlements above, integration made editorial changes that alter no number: the law for unequal groups is stated once [[eq:bm-ew]] and the phase-2 and slow-endings parts refer to it instead of restating it; the phase-1 D=56 run is called P1-D56 in every text and table; intervals use an en dash throughout; rates are given only as 2^x tries/s (one column of G tries/s was removed from [[tab:P2-T7]]); the hash is named as a hash; and the D=64 part, first written to the owner, is in the report's impersonal voice.

## Provenance {#app-provenance}

Code. The campaign's code is in three pull requests on the laboratory repository. PR #28 (live tasks and the benchmark, phases 1 and 2, including the re-run fix merged at 04:56 UTC on 22 December as 2bf32a3) was merged as 14160a0. PR #29, branch `feat/powchain-hit-stats`, adds the per-epoch stat lines and payload logging of phase 3; the E runs ran its commit 6cf3d44. PR #30, branch `feat/powchain-measure`, stacked on #29, adds the measuring referee, the programme orchestrator and the analysis tool of phase 4; the D=64 runs ran 638173a (lab 0.15.1), and the branch also holds this report. Each run's commit is in its part's parameter table ([[tab:P1-T6]], [[tab:P2-T1]], [[tab:P2-T2]], [[sec:en-runs]], [[sec:d64-parameters]]). PRs #29 and #30 were open when this report was written.

Run directories. Every run's files are under `/home/user/.superset/projects/laboratory/.worktrees/<worktree>/runs/<run id>/` (manifest.json, fleet_spec.json, fleet_state.json, live/log.jsonl, tasks/). [[tab:APP-T5]] gives the worktree of each group of runs; the run ids are in [[tab:APP-T1]].

<!-- table: APP-T5 | Where the runs and the evidence of each phase are kept (paths under the laboratory's .worktrees/ unless absolute). -->
| Phase | Run worktrees (runs) | Analyses and ledgers |
|---|---|---|
| 1 | `powchain-probe` (10), `rotate-run` (5), `powchain-kernel` (5), `powchain-run5` (1), `salad-fix` (1), `scale-run` (1) | audited fact base `hit-stats/.superpowers/handoff-2026-12-22/facts/` (`SYNTHESIS.md`, `perf/`, `stats/`, `build/`, each with `claims.csv`, `findings.md`, `data/`, `scripts/`); `research/20-live-tasks/` (phase1-report.md, run0.md, run1-run5-midrun.md, spend.md); ledger `live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md` |
| 2 | `hw-probe` (21), `powchain-kernel` (12), `powchain-lookup` (8), `vendor-salad` (4), `vendor-vast` (4), `d2-run` (2), `d-run` (1), `d4-run` (1), `d5-run` (1) | the same fact base; `research/20-live-tasks/` (phase2-plan.md, phase2-report.md, hardware-probes.md, hardware-research.md, probe-analysis.md, vendor-research.md, vendor-terms.md, spend.md); the same ledger |
| 3 | `e-run` (4) | `hit-stats/.superpowers/handoff-2026-12-22/item2/` (run-plan.md, analysis-operationalised.md, analysis/, analysis-summary.md, VERDICT.md, ledger.md) and `HANDOFF.md` there |
| 4 | `d64-run` (36) | `d64-run/programme.jsonl`, `d64-run/programme/analysis/`; `research/21-d64-measurement/` (facts.json from derive_facts.py, report.md, data/); ledger `measure/.superpowers/sdd/2026-12-22-powchain-d64-measurement/progress.md` |
<!-- facts: cmp.runs.p1, cmp.runs.p2, cmp.runs.en, cmp.runs.d64 -->

This report. Content is in `research/21-d64-measurement/designs/campaign/content/` (one markdown file per part), data in `data/`, the build in `build/` and the ten designs in `themes/`. Each part's datasets, figure specs, facts and run list are written by its own script, which reads the sources above and never writes outside `data/`:

- `data/build_p1.py` (phase 1, `20-phase1.md`, `12-live.md`) and `data/build_p2.py` (phase 2): system Python, standard library only;
- `data/build_en.py` (phase 3): needs NumPy and SciPy (the measure worktree's `.venv`); it re-runs the pre-registered analysis and checks that its output reproduces item2/analysis-summary.md byte for byte;
- `data/build_d64.py` (phase 4, `10-benchmark.md`, `50-d64.md`): from `designs/kit/report-data.json` and `research/21-d64-measurement/facts.json`;
- `data/build_cmp.py` (`00-front.md`, `60-campaign.md`, this appendix): standard library; it reads the other parts' outputs, so it runs last. `--appendix-a` prints [[tab:APP-T1]].

To rebuild every report from the sources, from the campaign folder: `python3 data/build_p1.py`, `python3 data/build_p2.py`, `<measure>/.venv/bin/python -I data/build_en.py`, `python3 data/build_d64.py`, `python3 data/build_cmp.py`, then `python3 build/build.py --all`, `python3 build/check.py` (every report at three widths, light and dark) and `python3 build/check_numbers.py` (every number in the text against the facts files and datasets). Every number in the text cites its fact ids in the source; a fact names its file and line, claim row or script.
