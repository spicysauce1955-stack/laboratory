# OpenShift GPU-window backend: stress results (2026-12)

These are the results of the stress plan (`docs/superpowers/plans/2026-12-03-openshift-stress-testing.md`).

- **Tier 1**, below, is the simulated cluster. It runs in the test suite.
- **Tier 2**, below it, is the live runs on the sandbox (Task 6).
- **Tier 3**, the H100 drill (Task 7), has not run. It waits on the researcher.
- **Tier 3 stand-in**, at the end, is H1, H2, H3 and H5 on a single-node GPU cluster. It does not replace Task 7.

## Status of the findings (fixed on 2026-12-06)

The researcher asked for the findings below to be fixed. Each took the option its section recommends, was reviewed on its own, and is on `main` (plan `docs/superpowers/plans/2026-12-06-openshift-findings-fixes.md`):

| Finding | Fix |
|---|---|
| S-1: a refused delete holds the cap slot | A refused delete frees the slot once the Job is finished with no live pod. The release stays unconfirmed, and the alarm fires once. A delete that gets no answer keeps the old one-tick allowance and is retried once more past it before any alarm. A release confirms once nothing of its Job is left (not listed, no pods). |
| S-3: the close-delete bound left out the read phase | Close-time stops go out before the queue's reads, so the 50 s bound holds while a tick fits its 30 s interval. |
| S-4: `lab wait` cost a tunnel and a status call per job | One `GET /v1/jobs?records=1` listing per cluster per refresh, applied through the per-job code, with a per-job fallback. |
| S-5: tick p95 just over P5's 10 s | `/healthz` reports the time each tick spends in the two bounded budgets, plus a net max tick. P5 judges the tick net of them. |
| S-6: H2's "cold" start was not checked | H2 classifies the cold job's cache from uv's own lines. Only uv fetching torch itself reads `cold`; a bare `Prepared N packages` reads `unknown`. A warm "cold" start fails. |
| S-7: a GPU pod that cannot fit holds its slot | Documented: pass `--cpus`/`--memory` on small or quota-bound nodes. The waiting reason was already in `lab status`. |
| S-8: the dev group reinstalled every segment | The job's `uv run` runs with `UV_NO_DEFAULT_GROUPS=true`, agreeing with the setup sync. A job opts back in from its command (`UV_NO_DEFAULT_GROUPS=false uv run ...` or `uv run --group dev ...`). |
| R24: an inert CHANGELOG claim | The sentence is dropped, and the test pins the error production really raises. |
| S-9: the S-8 fix's `UV_NO_DEFAULT_GROUPS=1` broke every `uv run` job (found by the live re-run) | The value is `true`, the only one every uv accepts. Checked against lab's pinned job image (uv 0.9.30): `1`/`0` fail with the cluster's error, `true`/`false` run. Confirmed on both clusters with v0.14.0: `uv run` jobs ran on the sandbox (S4) and on the GPU (H5). |

The sections below are the findings as they were found. Each "Nothing is changed" in them refers to that time. The live re-runs after the fixes are the last two sections.

## Tier 1: seeded soaks on the simulated cluster

**How it works.** The real `Controller` and `VolumeStore` tick against `FakeKube` on a simulated
clock, and simulated pods follow the wrapper's stop rules. The harness is
`tests/fakes/ocp_sim.py`.

**What is checked.** Invariants are checked while a soak runs, and again at its end:
- `cap`
- `no_stray`
- `window`, against an oracle that is independent of `lab.openshift.schedule`
- `terminal_stable`
- `one_release`
- `outcome`
- `release`
- `progress`

**Seeds.** Every soak is seeded. A failure prints its seed, its first 10 violations and the call
that replays it.

**Fault rates.** "Faults at the plan's rates" means:
- API errors on 5 % of reads;
- 10 % of create replies lost;
- segment records stale for 2 reads.

### CI soaks (`tests/test_openshift_soak.py`, unmarked)

Measured 2026-12-03 with `pytest tests/test_openshift_soak.py --durations=5`: **10.5 s of test
time, 11.0 s wall** with pytest start-up included. The budget is 20 s.

Violations: **none**.

| Soak | What it runs | Time |
|---|---|---|
| `test_soak_mixed_behaviors` | Seed 0; 12 jobs (1-2 GPUs, every behavior, staggered submits, cancels) over 2 days of four 3-hour windows a day (UTC, `H100=4`, grace 600). It pauses, resumes, hits the runaway guard, fails, OOMs, never schedules, and cancels a running pod. | 2.0 s |
| `test_soak_with_faults` | Seed 1, the same schedule and 12 jobs. Faults at the plan's rates. Restarts one tick before and one tick after a `close - grace`, and a −300 s clock step. One job's deletes are refused: its release is `failed` with one `LabGpuReleaseUnconfirmed` Event, and nothing else is a violation. | 3.5 s |
| `test_soak_dst[fall-back 2026-10-25]` | Europe/Berlin `01:00-04:00` over the nights before, of and after the change. Three cooperative jobs need all three nights. Every segment starts at its night's hand-derived opening and carries its hand-derived close, the `window` oracle agrees, and no pod holds a GPU at any close. | 2.3 s |
| `test_soak_dst[spring-forward 2027-03-28]` | The same, for the spring-forward change. | 2.3 s |
| `test_soak_close_storm` | 30 one-GPU cooperative jobs (`H100=30`), all running at one close, each saving for 5-50 s. All 30 are stopped and confirmed by the stop tick + 2. Each release is `confirmed`, or in progress inside its allowance; none is `unknown`, and there is no Event. | 0.4 s |

### Long soak (`tests/test_openshift_stress.py`, `-m stress`)

**Size: 20 seeds x 6 sim days x 200 jobs**, plus one job per seed whose deletes are refused.
Every fault kind runs at once (`soak_faults`):
- the CI fault rates;
- a controller restart one tick before and one tick after every `close - grace`;
- a −300 s clock step at a seeded tick each sim day, undone 2 h later.

The jobs mix behaviors, use 1-2 GPUs, are submitted staggered, and some are cancelled while
queued or running. Seeds rotate over three schedules:

| Schedule | What it is | Starts |
|---|---|---|
| compressed | UTC, four 3-h windows a day, `H100=4`, grace 600. This gives 24 closes, so 48 restarts. | Mon 2026-12-07 |
| berlin-week | Europe/Berlin, `mon-fri 20:00-08:00, sat,sun 00:00-24:00`, `H100=4,A100=2`, grace 600. The 2026-10-25 fall-back (01:00 UTC) falls inside the 53-h weekend stretch. | Fri 2026-10-23 |
| new-york | America/New_York, `01:00-05:00, 09:00-12:00, 17:00-21:00`, `H100=3`, grace 300. The 2027-03-14 spring-forward (07:00 UTC) falls inside the 01:00-05:00 window. | Wed 2027-03-10 |

**Floors.** A seed passes only if it has no violation *and* it clears every floor on what it
exercised (`missed_floors`). No violation alone proves nothing. A controller that starts nothing
has no violation either, because every job just expires, which is a correct outcome.

The draft long soak had exactly this hole. Every A100 job in the berlin-week soak expired
unrun, and the run still passed. The floors and their margins:

| Floor | Value | Lowest seen, all 20 seeds at 6 days (and at 5) | Catches |
|---|---|---|---|
| controller restarts applied | all scheduled (> 0) | exact every seed (48 / 8 / 36) | a restart fault that never fires |
| clock steps applied | all scheduled (> 0) | exact every seed (12: six back, six undone) | a clock fault that never fires |
| API errors raised | ≥ 1000 | 2577 (2099) | an API-error injector that never fires |
| create replies lost | ≥ 3 | 10 (9) | lost replies that never fire |
| segment Jobs per model in the caps | ≥ 20 | 77 A100 / 84 H100 (76) | a controller that starts nothing, or starves a model |
| uncancelled cooperative jobs `succeeded` | ≥ 50 % | 70.8 % (70.3 %) | starts nothing, or starves a model |
| refused-delete job | `succeeded`, releases `["failed"]`, ≥ 1 `LabGpuReleaseUnconfirmed` | every seed | a refused delete never tried |
| DST: segments created in the open stretch the change falls in | ≥ 3 | 6 (8) | a soak that does not cross its change |
| DST: segments created after the change | ≥ 5 | 32 (11) | a soak that does not cross its change |

**Each floor fires on a real regression.** Each was checked by injecting the regression in a
scratch run only (not committed), on the committed seeds at 6 days:

| Injected regression | Violations | Floors missed |
|---|---|---|
| none (seeds 1 and 2) | 0 | none |
| the controller starts no segment (seed 1) | 0 | lost replies, both models' segments, cooperative share, refused job, both DST floors |
| the controller never starts an A100 segment (seed 1) | 0 | A100 segments (0), cooperative share (37 of 90) |
| the soak's faults dropped (seed 0) | 0 | restarts, clock steps, API errors, lost replies |
| the API-error injector and lost replies broken (seed 0) | 0 | API errors, lost replies |
| restarts never applied (seed 0) | 0 | restarts (0 of 48) |
| no DST crossing: berlin from 10-18, new-york from 03-04 (seeds 1 and 2) | 0 | both DST floors (0 and 0) |

Every row has 0 violations. None of these regressions would have failed the long soak before the
floors.

**Run:** `pytest -m stress tests/test_openshift_stress.py -k long_soak`, measured 2026-12-03 on
one core, the machine otherwise idle, with the floors in place.
- **Result: 20 passed: 0 violations, every floor cleared.**
- **Wall clock: 27 min 26 s for all 20.**
- Peak RSS: 85 MiB.

Per seed:

| Schedule | Seeds | Per seed |
|---|---|---|
| compressed | 0, 3, 6, 9, 12, 15, 18 | 83-100 s |
| berlin-week | 1, 4, 7, 10, 13, 16, 19 | 57-67 s |
| new-york | 2, 5, 8, 11, 14, 17 | 88-112 s |
| **all seeds** | | **57-112 s (mean 82 s)** |

**Why 6 days.** The target was 7 sim days with a budget of 30 min. At 7 days the first draft of
the harness took 116-127 s a seed at load ~3, about 40 min for all 20. 6 days measured
27 min 26 s, as above, so the soak runs 6. For comparison, 5 days measured 23 min 20 s.

**Violations: none**, in this run or in any earlier one:
- two full 20-seed runs at 5 days, one before the `FakeKube` memory fix and one after it;
- a run of all 20 seeds at both 5 and 6 days in parallel processes, to collect the floor
  statistics;
- a 6-day run stopped after 7 seeds.

### Observations (not violations)

1. **S-1 (for the researcher): a refused delete keeps that job's GPUs out of the cap until the
   Job's TTL removes it -- about an hour after the Job finishes, plus one tick.** By design, "a
   delete that was not accepted never confirms, even with no pods": the release is `failed`, and
   a `LabGpuReleaseUnconfirmed` Event is the alarm.

   On a real cluster the hold is bounded. Segment Jobs carry `ttlSecondsAfterFinished: 3600`
   (`src/lab/openshift/objects.py:656`), and the TTL controller, under its own service account,
   deletes a finished Job within the hour. `_observe` retries a terminal job's release every tick,
   so the next retry after that gets a 404 with no pods. That reads as `confirmed`,
   `_record_release` (`src/lab/openshift/controller.py:886-907`) upgrades the entry in place, and
   the cap slot is freed. The hold is unbounded only if the TTL controller's delete is refused
   too.

   **The simulated cluster does not model the TTL** (neither `FakeKube` nor `SimKube` expires a
   Job), so in the soaks a refused job holds its GPUs for the rest of the soak. That premise is
   more pessimistic than a real cluster, and it is kept on purpose: modelling the TTL is deferred
   to the S-1 product task, if that task is approved.

   The cost is easy to miss. The queue is strict oldest-first with no backfill. Say a model has a
   cap of 2, one GPU is held this way, and the head of that model's queue needs 2 GPUs. Then the
   head blocks that model's whole queue for up to an hour after the Job finished (for good if the
   TTL delete is refused too), unless an operator acts.

   In the first draft of the long soak the refused job went to `A100=2`. The head was such a job,
   and in the berlin-week soak (checked on seed 1) no other A100 job ever ran: each was cancelled
   or expired in the queue. Nothing flagged it except the Event, because by the invariants that
   outcome is correct. The soak now gives the refused job the model with the largest cap.

   Whether a *finished* pod whose delete is refused should keep holding the cap is a question for
   the controller's design, not a violation.

2. **Most of a tick's cost is copying and reading records.** This was profiled on a 2-day
   200-job faulty soak.
   - About half of a simulated tick's CPU is `rec.model_copy(deep=True)` inside
     `Controller._update`, which runs at least twice per readable record per tick.
   - About 25 % is reading `state.json` and `spec.json` for every unsettled job.
   - The simulator's own overhead is under 1 %, so a soak's runtime is the controller's tick cost
     times the jobs on the volume.

   This is relevant to the tick-cost tasks (P5). It is not a bug at 30 s ticks.

3. **A test-fake memory bug was fixed.** `FakeKube` raised its stored `*_error` instance each time
   it was called. Every raise chained its frames onto that one instance's traceback. The
   controller retries a refused delete every tick, so each tick's records and specs stayed alive:
   peak RSS reached 6.5 GiB over the 20 seeds at 5 days. Each raise now starts a fresh traceback,
   and the peak is 84 MiB at 5 days and 85 MiB at 6. The product is not affected: the real client
   raises a new exception each time.

### Tick cost (`tests/test_openshift_stress.py::test_tick_cost`, `-m stress`)

What one controller tick asks of the volume and the API at 100-2000 jobs, counted at the
`VolumeStore` and `KubeOps` seams (`CountingStore`, `CountingKube` in `tests/fakes/ocp_sim.py`),
not slept. **This is the steady-state tick, not the close tick:** no segment is stopped, so it
has no deletes and no release waits. "API calls" are `KubeOps` method calls, not HTTP requests:
`pod_issue` is one or two requests, the others one each.

Each case has the window open, a GPU cap equal to the active count, `queued` waiting jobs and
`active` jobs with a segment, and takes the worst of 5 ticks per column. `cpu_s` is
`time.process_time` over a tick; peak alloc is `tracemalloc` over 5 more ticks. The jobs are on a
plain `make_world`, not a `SimCluster`, so the product's own schedule expansion is timed (not the
sim's cache). `modeled_s` = `cpu_s` + file ops x 0.003 s (EFS-like small file) + API calls x
0.03 s (hosted control plane); both are planning figures, to be recalibrated from the sandbox in
Task 6.

File ops count a metadata round trip like a read: `job_ids` is one listing plus one
`state.json` stat per job, `record` and `spec` one read each, `segments` two (the directory
listing, then the read).

Conditions: one run on a 24-core x86-64 Linux machine, CPython 3.12, otherwise idle; counts are
exact, and `cpu_s` varies by under 10 % between runs.

Active pods `running` (the asserted cases):

| queued | active | file ops | API calls | cpu_s | peak alloc | modeled_s | bound |
|---:|---:|---:|---:|---:|---:|---:|---|
| 100 | 8 | 341 | 3 | 0.011 | 0.55 MiB | 1.12 | none |
| 500 | 30 | 1651 | 3 | 0.039 | 2.6 MiB | 5.08 | <= 10 s: met |
| 2000 | 30 | 6151 | 3 | 0.16 | 10.0 MiB | 18.7 | <= 30 s: met; peak <= 64 MiB: met |

Active pods `pending` (a tick calls `pod_issue` for each):

| queued | active | file ops | API calls | cpu_s | peak alloc | modeled_s |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 8 | 341 | 11 | 0.011 | 0.55 MiB | 1.36 |
| 500 | 30 | 1651 | 33 | 0.038 | 2.6 MiB | 5.98 |
| 2000 | 30 | 6151 | 33 | 0.16 | 10.0 MiB | 19.6 |

Findings:

1. **The steady-state tick meets its thresholds; the close tick's delete bound does not hold at
   scale (S-3, below).** A modeled 18.7-19.6 s tick at 2000 jobs is about two thirds of the 30 s
   tick interval, and it is almost all volume latency: file ops are 98 % of `modeled_s`.

   **S-3 (for the researcher): the documented close-delete bound leaves out the tick's read
   phase.** The bound is "a tick (30 s) late, plus up to 20 s of a tick's shared release waits"
   (the spec's "window close, as enforced", the guide's "The controller", CLAUDE.md, and the stress
   runner's `P1_LATENESS_S` = 50 s). But a tick reads every unsettled job's `state.json` and
   `spec.json` (`src/lab/openshift/controller.py:452-486`) before `_decide_and_apply` reaches
   `_stop` and sends the first close delete. The bound treats that read as free. By this model the
   read is about 5 s at 500 unsettled jobs and about 19 s at 2000, so the worst-case delete comes
   about **55 s** (500 jobs) and about **70 s** (2000 jobs) after `close - grace`, against the
   documented 50 s. A running segment is still over by the close (the wrapper and the Job's
   deadline stop it), but a pod only the controller can stop -- scheduled and not yet running --
   gets its whole grace after the delete, so it can outlast the close by that much.

   Options, for the researcher to choose between:
   - **(a)** correct the spec's and the guide's bound to include the read phase (a tick + the
     read of every unsettled job + 20 s), and the stress runner's `P1_LATENESS_S` with it;
   - **(b)** have the controller issue its close-time stops before it reads the queued jobs, so
     the bound holds as written.

   Nothing has been changed for this yet: `P1_LATENESS_S`, the spec, the guide and CLAUDE.md
   still state 50 s (ruling R18). A sandbox run with few unsettled jobs will not show the gap: the
   read phase is about a second at 100 jobs.

2. **File ops scale as 3 per job on the volume**: the `state.json` stat in `job_ids`, then the
   `state.json` and `spec.json` reads (6151 for 2030 jobs), whatever the job's state, queued jobs
   included. The controller needs both files for every job every tick, to decide the cap and the
   queue order. CPU does not matter (0.16 s at 2000 jobs, with the schedule expanded twice and a
   deep copy of each record).
3. **API calls do not scale with jobs.** A tick makes 3 `KubeOps` calls (the Job list and two
   ConfigMaps) plus
   one `pod_issue` per *pending* active segment, not 3: `pod_issue` is asked only when the
   segment's Job is listed as pending, and a running segment costs none. At 30 pending segments
   that is 33 calls, 1 s modeled.
4. **Memory is not a problem:** 10 MiB at 2000 jobs, about 5 KiB per job.


## Tier 2: live runs on the sandbox (Task 6)

**Where.** A Red Hat Developer Sandbox project:
- no GPUs;
- a 3-CPU and 80Gi-storage ResourceQuota;
- one EFS (`efs-sc`) RWX claim of 5Gi.

It is for testing only. Its CPU-only, open-internet setup cannot show GPU, proxy or mirror problems; those are Task 7's job on the H100 cluster.

**How.**
- Every scenario ran from `scripts/stress/ocp_stress.py` with `--context` pinned and `--manage-schedule`.
- The runner backed up `lab-schedule` first and put it back exactly afterwards. Every run's `schedule_restored` passed on its first attempt, and the schedule read back unchanged after the last run.
- Samples are stamped on the cluster's clock. The measured laptop-to-cluster skew was +0.7 to +0.8 s, ± 0.9 s.
- The controller was deployed from a wheel built at the runner's checkout head. Preflight confirms that (`controller_at_head`) and passed before every block of runs, together with `not_busy`, `schedule_backed_up`, `clock_skew` and `doctor_ok` (10 checks).

| Scenario | Runner | Length | Result |
|---|---|---|---|
| S1 queue scale | 401f5f4 | 31 min | P5 PASS, **P6 FAIL** (S-4) |
| S2 open storm | 401f5f4 | 44 min | ALL PASS |
| S3 chaos soak #1 | 4edb6c8 | 1 h 33 min | **P1 FAIL as run**: a runner defect, PASS when re-judged; **P5 FAIL** (S-5); the rest PASS |
| S3 chaos soak #2 | dd84767 | 2 h 50 min | **P5 FAIL** (S-5); the rest PASS, P1 included |
| S4 laptop concurrency | 4edb6c8 | 30 min | ALL PASS |

S1 and S2 ran with the runner from before the final-review fix wave (ruling R22). Their criteria are the same, except that S2 had no submits criterion yet. S2's P3 saw all 60 jobs, so that criterion would have passed.

### S1: queue scale (300 queued jobs, window closed)

- **Submits:** 300 of 300 accepted, at 44 a minute (8 parallel submitters).
- **P5 PASS** at 300 queued (ruling R23: the plan states P5 at 500, and S1 queues 300). Tick max and p95 1.21 s, controller RSS 102 MiB, no restarts.
- **P6 FAIL.**
  - `lab status` median 3.0 s, max 3.1 s.
  - `lab list` 0.2 s.
  - One `lab wait` refresh over all 300 jobs took **252 s**, against a 60 s target. That is finding **S-4**, below.
- **Calibration of Task 4's model.** The median tick at 300 queued was 0.885 s, which fits `file_op_s` = **0.00088 s**. The planning figure was 0.003, so this EFS is about 3.4x faster than assumed.
  - Re-modelled with the fit, the steady-state tick is about 0.40 s at 100 jobs, 1.58 s at 500 and 5.66 s at 2000.
  - That shrinks S-3's read phase to about 1.5 s at 500 jobs and 5.4 s at 2000. The worst-case close delete is then about **51.5 s** and **55 s** against the documented 50 s: still over, by less.
  - The H100 cluster's volume is not this one. Calibrate it there (Task 7).
- Cleanup cancelled all 300 jobs, and `lab openshift gc` deleted 300, with none failed.

### S2: open storm (60 CPU jobs at one window open)

ALL PASS.
- The 3-CPU quota let 3 jobs run; the other 57 segment Jobs were `FailedCreate`.
- **P1:** no pod at either close, nor in the minute after. Delete lateness was at most 8.2 s.
- **P5:** during the storm, tick p95 3.41 s and max 4.72 s, RSS 104 MiB, no restarts.
- **P3:** 60 of 60 jobs in their expected state.
- **P4:** 33 segments, each with exactly one confirmed release.

### S3 #1: chaos soak (`--soak-hours 3`, 10 jobs)

- Windows were 25 min every 40 min, with a grace of 120 s.
- The 10 jobs mixed `counter`, `ckpt_speed` (512 MB checkpoints), `ignore_term`, `oom`, `many_metrics` and an exit-1 job.
- The controller pod was deleted twice, by plan, at +30 min and 20 s before the second `close - grace`.
- Every job ended on its own after 1 h 33 min, so the soak stopped there. Its third planned deletion, also 20 s before a `close - grace`, never came (see S3 #2).

| Criterion | Result |
|---|---|
| S3-submits | PASS: 10 of 10 accepted |
| P3 | PASS: 10 of 10 jobs in their expected end state. Each resume started at or after the saved step. |
| all_jobs_finished | PASS: no job left for the cleanup to cancel |
| P4 | PASS: 19 segments, one confirmed release each |
| P5 | **FAIL: tick p95 10.36 s vs 10 s.** Max 12.55 s against 30 s, RSS 102.6 MiB and flat, 0 restarts besides our 2. See **S-5**. |
| P1 | **FAIL as run; PASS re-judged** (below). No pod at either close, nor in the minute after. |
| schedule_restored | PASS |

**P1, as run.** At the 20:47 close (cutoff 20:45:00), seven segment Jobs were live.
- **Three had pods.** The controller deleted them at its next tick, 29-30 s after the cutoff: within the 50 s bound.
- **Four had never had a pod.** The quota had refused their pod creates. Their own `activeDeadlineSeconds` ended them at the cutoff exactly, and the next sample shows them finished.
  - The controller deleted those Job objects 120 s later. That is by design: a segment that is over with no readable record is kept for `RECORD_GRACE_S` (120 s) as the pod-log fallback. `_stop` skips it ("finished: nothing holds a GPU").
  - A finished Job creates no pods, so they held nothing.
  - The runner measured those deletes as 120.2 s late.

The second close came 20 s after a planned controller deletion, so its delete lateness was excused. It was measured anyway, at 22.8 s.

**Runner fix (ruling R30, dd84767).** A segment seen finished with no pod of it holding, before any delete, is now reported under `ended_on_own`. Its delete is still measured, but not judged: the controller's delete bound is for segments that hold something.
- The same false FAIL would have hit the H100 drill. A GPU pod still `Pending` at `close - grace` is ended by its Job's deadline, and its Job is kept for the record grace.
- Re-judged from S3 #1's own samples with the fixed criterion, P1 **passes**: the worst judged delete is 29.0 s. Six segments are `ended_on_own`, at 0.2 s and 2.2 s.

### S3 #2: chaos soak (`--soak-hours 6`, 20 jobs)

Ruling R31 re-ran S3 at the plan's full size, with the P1-fixed runner, because S3 #1 ended before its second deletion near a cutoff.
- Windows were again 25 min every 40 min, with a grace of 120 s. The 20 jobs used S3 #1's mix.
- The controller pod was deleted 4 times, by plan: at +32 min, 20 s before the `close - grace` of the 23:34 and 00:14 closes, and once mid-window at 01:03.
  - **Two deletions landed 20 s before a cutoff**: the case S3 #1 covered only once.
- Every job ended on its own after 2 h 50 min, so the soak stopped there, well inside its 02:15 hard stop. It saw 4 closes.

| Criterion | Result |
|---|---|
| S3-submits | PASS: 20 of 20 accepted |
| P3 | PASS: 20 of 20 jobs in their expected end state. Each resume started at or after the saved step. |
| all_jobs_finished | PASS: no job left for the cleanup to cancel |
| P4 | PASS: 50 segments, one confirmed release each |
| P1 | PASS: no pod at any of the 4 closes, nor in the minute after. The worst judged delete was 32.0 s, against 50 s. |
| P5 | **FAIL: tick p95 11.11 s vs 10 s.** Max 24.9 s against 30 s, peak RSS 102.0 MiB, 0 unplanned restarts (4 planned). See **S-5**. |
| schedule_restored | PASS |

**P1 in detail.**
- **22:54 (judged).** All 10 live segments had ended on their own by the cutoff.
  - Seven had never had a pod (quota-refused). Their deadlines ended them at the cutoff, and the controller deleted their Jobs 132 s later, after the record grace.
  - That is R30's case: the runner from before the fix would have failed P1 here again.
- **00:54 (judged).** The controller deleted the 2 segments that had not ended on their own 22.0 s and 32.0 s after the cutoff. The second delete waited behind the first's 10 s release wait.
- **23:34 and 00:14 (excused).** Both came 20 s after a planned controller deletion, so their delete lateness was measured but not judged.
  - At 00:14 the replacement controller had been up for under a minute. It still deleted the 2 segments that had not ended on their own 22.0 s and 32.0 s after the cutoff: inside the 50 s bound.
  - At 23:34 all 3 live segments had ended on their own.
  - Segments that ended on their own were deleted after the record grace, up to 144 s after the cutoff.

**Cleanup.** `lab openshift gc` deleted all 20 jobs. The 3 jobs it reported as unfetched are S4's: they were cancelled before producing anything, and gc keeps unfetched jobs by rule.

### S4: laptop concurrency

ALL PASS.

- **Submits:** 32 parallel submits, all 32 accepted.
- **Waits:** 4 concurrent `lab wait --interval 5` processes ran over all 32 jobs.
- **Tunnels broken:** the controller pod was deleted 3 min in, with all 4 waits still running.
  - lab's port-forward lives inside the `lab` process itself, so there is no separate local tunnel process to kill, as the plan suggested.
  - Deleting the pod at the far end of every open tunnel is how S4 breaks them.
- **Waits agree:** every wait rode through the deletion and reported the same state for all 32 jobs.
- **Exit codes:** each wait exited 1, the contract's code for "not all terminal when `--timeout` expired".
  - The waits' 20-minute timeout ran out with 5 of 32 jobs still to run: the 3-CPU quota gives about 1.5 jobs a minute, setup included.
  - So S4 exercised the timeout exit, not the all-terminal exit 0. S3's own `lab wait` did exit 0.
  - Each refresh over 32 jobs costs about 27 s (S-4), so `--interval 5` polls about every 30 s in practice.
- **Cleanup:** 5 jobs cancelled. `lab openshift gc` deleted 29. It left 3 with nothing fetched, by its rule that it deletes only fetched jobs.

### Findings for the researcher (Tier 2)

These are in addition to S-1 and S-3 above.

**S-4: a `lab wait` refresh costs about 0.84 s per OpenShift job** (252 s at 300 jobs; P6's target is 60 s).
- Cause: the client's `PortForwardTransport` opens one tunnel per request (`src/lab/openshift/client.py`), and `lab wait` reads each OpenShift job's status separately.
- The controller already serves a bulk read, `list_jobs` (`GET v1/jobs`).
- Options:
  - **(a)** resolve every OpenShift job in a refresh with one `list_jobs` call (recommended);
  - **(b)** reuse one tunnel per refresh (the transport deliberately avoids reuse today);
  - **(c)** document the per-job cost and require `--interval` to exceed it.
- Nothing is changed.

**S-5: two bounded per-tick budgets put S3's tick p95 just over P5's 10 s** (10.36 s in S3 #1, 11.11 s in S3 #2).
- Beyond its reads and decisions, a tick can spend time in two documented, bounded budgets:
  - **Removing finished jobs' workspaces** (`venv/` and `code/`): at most `WORKSPACE_BUDGET_S` (10 s) a tick. This runs after the tick's decisions, so no stop waits behind it.
    - Deleting a venv on this EFS took about 30 s. So each finished job costs about three 10 s ticks, and jobs that end together queue up into longer runs.
  - **First-release waits:** up to `release_wait_s` (10 s) per release, within a shared 20 s budget per tick (M6).
- **The cleanup is the main cause.**
  - In S3 #2, 57 of the 60 sampled ticks of 10 s or more came within 3 minutes after a job ended. Only 26 of the 264 ticks under 3 s did.
  - The clearest case is 00:54:10 to 00:56:40, after two jobs ended at 00:53:52. There was no segment Job or pod at all, so no release could wait, yet six ticks in a row took 10.2 s and the next took 7.2 s.
  - S3 #1 shows the same pattern. 24 of its 32 ticks of 7 s or more came within 3 minutes after a job ended. Six more formed a run after four jobs ended within 3 minutes.
- **The release waits show at close ticks.** S3 #2's maximum, 24.9 s, was the tick at the 00:52 cutoff: two close stops, each waiting its 10 s. S3 #1's other two slow ticks were close ticks too.
- **Method.** The controller's tick log shows only ticks that act, and `slow_tick` only above 15 s, so cleanup-only ticks never appear in it. These attributions come from the samples and the jobs' end times.
- **Stops and the 30 s limit.** The median tick was 0.37 s in S3 #2.
  - Neither budget delays a stop in the tick that runs it.
  - Together, though, they can take a tick past 30 s: 20 s of release waits plus 10 s of cleanup, plus the reads. The next tick then starts late, which adds one more term to S-3's bound.
  - S3 #2's worst tick was 24.9 s.
- Options:
  - **(a)** have `/healthz` report the time each tick spent in the two budgets (an additive field), and judge P5's p95 net of it (recommended: both budgets are bounded and documented, and P5's threshold was meant for the tick's own work);
  - **(b)** move workspace removal off the tick, into its own thread, so the tick holds only reads, decisions and release waits. This costs a second writer on the store;
  - **(c)** change nothing in the controller, and set P5's p95 threshold to 10 s + `WORKSPACE_BUDGET_S`.
- Nothing is changed (ruling R10: a threshold miss is a finding).

## Tier 3 stand-in: drills on a single-node GPU cluster (not the H100 cluster)

**Where.** A single-node OpenShift 5.0 cluster on GCP, built as a throwaway test cluster:
- one VM is both the control plane and the only worker: 8 vCPUs (7.5 allocatable, of which the platform's own pods request 3.58) and one NVIDIA L4 (24 GB);
- storage is a static `hostPath` RWX volume on the node's local disk (ruling R33). The platform ships no RWX class, and an in-cluster NFS server would have measured NFS, not the H100 cluster's storage either. So H1's and H2's timings are **local-disk numbers**.

It stands in for the H100 cluster only where the two behave alike. It cannot show:
- H4 (DDP): it has one GPU;
- the H100 cluster's storage, proxy, mirrors, node labels, taints and quotas;
- teammates' pods on the GPUs, or a multi-node scheduler.

**Task 7 on the H100 cluster is still required.**

**How.**
- Every drill ran from `scripts/stress/ocp_stress.py` with `--context` pinned.
- Drills refuse `--manage-schedule`, so the windows were set by hand with `lab openshift window set` before each drill (ruling R32): cap `L4=1`, grace 5 min.
- Samples are stamped on the cluster's clock. The measured skew was +0.5 to +0.6 s, ± 0.6 to 0.7 s.
- The controller ran a wheel built at 14f9698. Preflight passed before the first drill (`schedule_backed_up`, `controller_at_head`, `clock_skew`, `doctor_ok`).
- The GPU drills ran with `--gpu-cpus 3 --gpu-memory 12`. Lab's default, 4 CPUs per GPU, does not fit next to the platform's pods on this node (finding S-7).

| Drill | Runner | Result |
|---|---|---|
| H1 checkpoint, 2048 MiB | 0379f4a | **PASS**: median save 12.0 s, so it needs 24 s of the 300 s grace; P4 PASS |
| H2 cold start | 0379f4a | cold **78.8 s** submit to first line; warm **12.4 s** (two runs, below) |
| H5 uncooperative job | 41ab659 | **PASS as re-judged**: P1, H5-controller-down, H5-release, P2 PASS; **P4 FAIL as run** (a runner race, R38), PASS when re-judged |
| H3 close drill, C=1 | 41ab659 | **PASS as re-judged**: P1, P2, H3-paused, H3-oldest-first, H3-resume PASS; **P4 FAIL as run** (the same runner race, R38), PASS when re-judged |
| H4 DDP | - | not run: one GPU |

### H1: checkpoint at the researcher's size (2048 MiB)

**PASS.**
- Three saves: 12.7 s, 12.0 s, 12.0 s. The median, 12.0 s, times 2 is 24 s against a 300 s grace.
- **P4 PASS:** 3 segments, each with exactly one confirmed release.
- Local disk. The H100 cluster's volume will be slower; rerun H1 there.

### H2: cold and warm start of a torch project

- **Cold: 78.8 s** from submit to the entrypoint's first line, almost all of it `uv` fetching torch into the volume's cache. torch then imported in 8.0 s.
- **Warm: 12.4 s** (import 5.7 s).
- **The node already had the image**, so neither number includes an image pull.
- **The two numbers come from two runs.**
  - In the first run (11:55 UTC), the "cold" job was not cold. An earlier, aborted launch of the runner had already added torch to the scratch project, so the H1 run that followed synced torch into the cache. That run reported cold 7.1 s against warm 12.4 s, and still passed (finding S-6).
  - The volume's uv cache was then cleared (`uv cache clean` in the controller pod, ruling R34) and H2 rerun. Its cold job gave 78.8 s. The VM was preempted before its warm job finished, so the warm number is the first run's.
- The GPU drills' budget therefore used the planning setup minutes (3 + 1), which are more conservative than these.

### H5: an uncooperative GPU job with the controller down

**PASS as re-judged.** The job (`gpu_train uncooperative=1`) holds the L4 and ignores SIGTERM and the stop file. It was submitted 17 min before a close.
- **H5-controller-down PASS.** The runner scaled the controller to 0 at close - grace - 60 s. Replicas 0 and no controller pod were confirmed 23 s before the cutoff, and stayed so until the close.
- **P1 PASS.** With no controller, the wrapper and the Job's deadline alone had the pod gone by the close: 0 pods at the close and in the minute after.
- **H5-release PASS.** Once the controller was back (`controller_restored`, first attempt), it confirmed the segment's release.
- **P2 PASS:** never more than 1 L4 in use, over 304 samples.
- **P4 FAIL as run, PASS when re-judged.**
  - The runner cancels the paused job in its cleanup, then reads the controller's records at once. The controller applies a cancel on its next tick: it marked the job finished 11 s after the runner's read. So P4 saw `paused`.
  - Re-read from the controller's settled records afterwards, the job is `cancelled`, with one segment and one confirmed release. That passes.
  - The runner now waits, bounded, for the controller to settle its records before judging P4 (ruling R38).
- **Two earlier attempts did not count.**
  - In the first, the pod requested lab's default 4 CPUs and never scheduled (finding S-7). It passed P1 and the release trivially, with no pod.
  - In the second, the VM was preempted 10 minutes after the pod started.

### H3: the close drill, C = 1

**PASS as re-judged.** Two one-GPU `gpu_train` jobs were submitted 45 min before a close, with the L4 capped at 1. A 5-minute gap followed the close, then a second window.
- **P1 PASS.** At close - grace the wrapper's stop worked: the oldest job checkpointed and its segment finished on its own within 3.7 s. Its delete came 7.7 s after close - grace and is not judged, because nothing was held by then. 0 pods were left at the close, and none in the minute after.
- **P2 PASS:** never more than 1 L4 in use, over 494 samples.
- **H3-paused PASS.** The oldest job was `paused` at the close with a saved step, 155750.
- **H3-oldest-first PASS.** In the next window the first job seen holding the GPU was the oldest. The younger job stayed queued behind it, as strict oldest-first requires.
- **H3-resume PASS.** The oldest job resumed at step 155750, its saved step.
- **P4 FAIL as run, PASS when re-judged.**
  - The cleanup cancelled both jobs, the resumed oldest one and the queued younger one. It then read the controller's records before the controller's next tick applied the cancels: the race described under H5 (ruling R38).
  - Re-read from the controller's settled records afterwards, the oldest job is `cancelled` with two segments, each with one confirmed release: one at the close, one at the cancel. The younger job is `cancelled` and never ran. That passes.

### Findings for the researcher (Tier 3 stand-in)

**S-6: H2's "cold" start is not checked to be cold.**
- Any earlier run that synced the torch project makes H2's cold job a warm one. It still passes, and the GPU drills' budget then counts a warm number as the first segment's setup.
- **Fixed in the runner (ruling R37).** H2 now reads uv's own lines in the cold job's log (`Downloading`/`Downloaded torch` = cold; only `Installed N packages` = warm; the final review narrowed it, so a bare `Prepared N packages` reads `unknown`) and records `cache` in H2-cold's measure. A warm "cold" start fails, with a hint to clear the volume's uv cache, and the GPU drills' budget then falls back to the planning setup minutes.

**S-7: a GPU pod that cannot fit stays `Pending` and holds its cap slot.**
- With no `--cpus`/`--memory`, a GPU job's pod requests 4 CPUs and 16Gi per GPU (requests = limits). On this node only 3.92 CPUs were free, so H5's first pod stayed `Pending` ("Insufficient cpu") from submit to the close.
- Lab's check for a segment the cluster can never run does not fire, because the capacity could in principle free up. Meanwhile the job holds its place under the cap (P2 saw L4 = 1 the whole time), and under strict oldest-first with no backfill it blocks every younger job of that model.
- On the H100 cluster the same thing follows from a namespace CPU or memory quota, or from teammates' pods filling a node's CPUs while its GPUs are free.
- **What lab already does** (corrected after this write-up first went in): the controller puts the scheduler's message in the job's `waiting_reason`, which `lab status` shows, and `lab submit` prints the default request on stderr with how to change it.
- Options:
  - **(a)** document it in the guide: on small or quota-bound nodes, pass `--cpus`/`--memory` (taken). The stress runner gained `--gpu-cpus`/`--gpu-memory` for its GPU drills (ruling R35);
  - **(b)** fail such a segment after N ticks, as for a segment that can never run. This risks failing jobs that would have started minutes later.

**S-8: every segment of a project with a dev group uninstalls and reinstalls it.**
- A segment's setup runs `uv sync --frozen --no-default-groups` (the wrapper), which removes the dev group. The job's own `uv run ...` then syncs the default groups and installs it again.
- Every segment log here shows `Uninstalled 18 packages` and then `Installed 18 packages`. The runner's scratch project keeps `laboratory[openshift]` in its dev group, as a researcher's project may keep test or notebook tools.
- It cost about 0.2 s per segment on this local disk. On network storage it is likely seconds: deleting one venv on the sandbox's EFS took about 30 s. It also sits inside H2's first-line times.
- Options:
  - **(a)** give the job's environment uv's no-default-groups setting, so `uv run` agrees with the setup sync (recommended, if uv's setting covers `uv run`; check before relying on it);
  - **(b)** have the setup sync include the default groups, which puts dev tools in every pod;
  - **(c)** document it: job commands use `uv run --no-sync`, or `--no-default-groups`.
- Nothing is changed.

**Operating notes (the stand-in cluster, not lab).**
- The VM was a Spot instance. On the drill's day Google preempted it three times, after 16 min, 2 h 01 min and 47 min of uptime (and once three days earlier, after about 17 h). Starts often failed for lack of spare L4s in the zone, on-demand included. The drill switched it to on-demand at the owner's request, to finish.
- After a long stop:
  - the cluster's start script approved node certificates for only 60 s, and the kubelet-serving request came later;
  - the cluster's CSR signer had expired while the VM was off. Logs and `exec` failed with "unknown authority" for about 10 minutes, until the new signer reached the kubelet-serving CA.
- None of this is lab's, but it cost most of the drill's wall-clock.

## Tier 3 stand-in, after the fixes (2026-12-07)

The same single-node L4 cluster as the stand-in drills above. The controller was redeployed from a wheel of `main` after the fixes landed, and preflight confirmed it runs that wheel.
- **Reduced set.** The planned set (about 9 hours) was cut to preflight, S1 and H5. The unattended window was lost overnight, and the zone then had no spare L4 for about 25 minutes. S2, S3, S4, H1, H2 and H3 were not re-run after the fixes.
- S1 checks the S-4 fix (P6) and the S-5 budgets (P5, judged net). H5 checks the release path (S-1) with the controller down, and S-8 in a real segment.

### Preflight

ALL PASS: nothing else running, the schedule backed up, the controller at `main`'s head, clock skew 0.55 s, and `lab doctor` clean.

### S1: queue scale (300 queued jobs, window closed)

ALL PASS.
- **Submits:** 300 of 300 accepted, at 69 a minute.
- **P6 PASS.** One `lab wait` refresh over all 300 jobs took **2.74 s**, against the 60 s target. Before the fix it took 252 s on the sandbox.
  - This is not the same cluster as the 252 s figure, so the ratio is only indicative.
  - What changed is the request count: the refresh now makes one `GET /v1/jobs?records=1` per cluster instead of 300 single-job reads.
  - `lab status`: median 2.66 s, max 3.04 s. `lab list`: 0.2 s.
- **P5 PASS.** `/healthz` reported a net max tick of 2.24 s (the new S-5 field). The runner's own samples gave tick p95 and max 0.23 s, RSS 91.5 MiB, and no restarts.
- **Calibration:** `file_op_s` fit 0.000137 s on this local disk. The sandbox's EFS fit was 0.00088 s.
- **Cleanup:** 300 cancelled; the controller's records settled in 1.3 s; `lab openshift gc` deleted 300, with none failed. It reported 5 jobs of the earlier drill's project as another project's and left them alone.

### H5: the uncooperative pod, with the controller down

**FAIL (P2), and it found a regression: S-9 below.** The window closed at 09:27, with the controller scaled to 0 from 09:21.
- P1, H5-controller-down, H5-release, P4 and controller_restored PASS. All of them passed trivially, because no GPU pod ever ran.
- **P2 FAIL: "no sample saw a GPU in use".** The GPU job's one segment exited with code 2, 3 s after its pod started. The segment log ends:
  `error: invalid value '1' for '--no-default-groups' [possible values: true, false]`

**S-9: the S-8 fix broke every `uv run` job command on the cluster.**
- The S-8 fix sets `UV_NO_DEFAULT_GROUPS=1` for the job command. The uv in lab's pinned job image accepts only `true`/`false` for that variable.
- So any segment whose command is `uv run ...` (the documented way) fails at once.
- The laptop's newer uv (0.11.8) accepts `1`, and the unit tests only check the variable's value, never the image's uv. Neither the reviews nor the test suite could see it. This live run could.
- **Fixed** by setting `true`, with `UV_NO_DEFAULT_GROUPS=false` as the documented way to opt back in, and by a test that pins the value to one of those two.
- **Checked against the pinned image, not yet on a cluster.** In lab's pinned job image (uv 0.9.30), `uv run` fails on `UV_NO_DEFAULT_GROUPS=1` or `0` with the same error and runs on `true` or `false`. The GPU zone had no spare L4 for H5 again before the release.

## After the release: v0.14.0 on both clusters (2026-12-07)

One hour with both clusters running at once. Each controller was redeployed from the released wheel (`laboratory-0.14.0`, `main` at the release commit), and preflight passed every check on each, including that the controller runs that wheel.
- **S-9 is confirmed on a cluster, on both.**
  - Sandbox: S4's jobs run `uv run python experiments/counter.py`. They synced their environment, counted to the end and exited 0.
  - L4: H5's GPU job runs `uv run python experiments/gpu_train.py`. It trained on the L4 until the close. That morning the same job exited with code 2, 3 s after its pod started.
- **The sandbox had idled the controller.** The Developer Sandbox scales idle deployments to 0 replicas, so preflight's busy check found no controller pod to read and refused, as it should. Scaling the controller back to 1 cleared it. A sandbox left idle will do the same to a researcher: no window opens until the controller is back.
- **Not re-run:** S2, S3, H2 and H3. The real H100 drill (Task 7) is still to come.

### S4: laptop concurrency (sandbox)

ALL PASS.
- **Submits:** 32 of 32 accepted.
- **Waits agree:** four `lab wait`s ran at once over the 32 jobs, each now one bulk read per refresh (S-4). Every wait reported every job, and all four reported the same state for each.
- **Tunnels broken:** the controller pod was deleted while all four waits were running. All four carried on and still agreed.
- **Exit codes:** each wait exited 1, as expected. Their 20 min `--timeout` ended with 1 of the 32 jobs not yet finished under the sandbox's 3-CPU quota.
- **Cleanup:** 1 cancelled; `lab openshift gc` deleted 31, with none failed.

### H5: the uncooperative GPU job, with the controller down (L4)

ALL PASS. This is the drill that found S-9.
- The job holds the L4 and ignores SIGTERM and the stop file. The controller was scaled to 0 at 12:22:37, before the 12:23:00 cutoff, and stayed down until after the 12:28 close.
- **P1 PASS:** no GPU pod at the close, and none in the minute after it.
- **P2 PASS:** the L4 was in use in 238 of 307 samples, never above the cap of 1.
- **H5-release PASS:** the segment's release was confirmed once the controller was back.
- **P4 PASS:** 1 segment, no problems. The controller was restored to 1 replica on the first attempt.

### H1: checkpoint at 2048 MiB (L4)

**PASS.**
- Three saves: 11.8 s, 11.9 s and 12.0 s. The median, 11.9 s, times 2 is 24 s against a 300 s grace. Before the fixes: 12.0 s.
- **P4 PASS:** 3 segments, each with exactly one confirmed release.
- Local disk, as before. The H100 cluster's volume will be slower, so H1 still needs a run there.
