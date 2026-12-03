# OpenShift GPU-window backend: stress results (2026-12)

These are the results of the stress plan (`docs/superpowers/plans/2026-12-03-openshift-stress-testing.md`).

- **Tier 1**, below, is the simulated cluster. It runs in the test suite.
- **Tier 2**, the sandbox runs, is added by Task 6.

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

**Size: 20 seeds x 5 sim days x 200 jobs**, plus one job per seed whose deletes are refused.
Every fault kind runs at once (`soak_faults`):
- the CI fault rates;
- a controller restart one tick before and one tick after every `close - grace`;
- a −300 s clock step at a seeded tick each sim day, undone 2 h later.

The jobs mix behaviors, use 1-2 GPUs, are submitted staggered, and some are cancelled while
queued or running. Seeds rotate over three schedules:

| Schedule | What it is | Starts |
|---|---|---|
| compressed | UTC, four 3-h windows a day, `H100=4`, grace 600. This gives 20 closes, so 40 restarts. | Mon 2026-12-07 |
| berlin-week | Europe/Berlin, `mon-fri 20:00-08:00, sat,sun 00:00-24:00`, `H100=4,A100=2`, grace 600. The 2026-10-25 fall-back falls inside the 53-h weekend stretch. | Fri 2026-10-23 |
| new-york | America/New_York, `01:00-05:00, 09:00-12:00, 17:00-21:00`, `H100=3`, grace 300. The 2027-03-14 spring-forward falls inside the 01:00-05:00 window. | Wed 2027-03-10 |

**DST coverage.** Every berlin-week and new-york seed starts segments after its change (9-42 per
seed). In all but one (new-york seed 11), pods also run across the change itself.

**Run:** `pytest -m stress tests/test_openshift_stress.py -k long_soak`, measured 2026-12-03 on
one core with load ~1.
- **Result: 20 passed, 0 violations.**
- **Wall clock: 23 min 20 s for all 20.**
- Peak RSS: 84 MiB.

Per seed:

| Schedule | Seeds | Per seed |
|---|---|---|
| compressed | 0, 3, 6, 9, 12, 15, 18 | 68-81 s |
| berlin-week | 1, 4, 7, 10, 13, 16, 19 | 52-62 s |
| new-york | 2, 5, 8, 11, 14, 17 | 72-92 s |
| **all seeds** | | **52-92 s (mean 70 s)** |

**Why 5 days.** The target was 7 sim days with a budget of about 30 min. At 7 days the first
draft of the harness took 116-127 s a seed at load ~3, about 40 min for all 20. 6 days would take
about 27 min on an idle machine (its first 7 seeds took 1.15x their 5-day time), with no room
left for a loaded one. So the days were cut to the floor of 5, keeping all 20 seeds and both DST
crossings.

**Violations: none.** That covers this run and every other run of the soaks on the final harness.
These included:
- a second full 20-seed run at 5 days, before a memory fix (the soak logic was unchanged);
- a parallel coverage run of the 13 DST seeds;
- the 6-day partial run.

### Observations (not violations)

1. **A refused delete keeps that job's GPUs out of the cap, for good.** This is by design: "a
   delete that was not accepted never confirms, even with no pods". The release is `failed`, and a
   `LabGpuReleaseUnconfirmed` Event is the alarm.

   The cost is easy to miss. The queue is strict oldest-first with no backfill. Say a model has a
   cap of 2, one GPU is held this way, and the head of that model's queue needs 2 GPUs. Then the
   head blocks that model's whole queue until an operator acts.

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
   peak RSS reached 6.5 GiB over the 20 seeds. Each raise now starts a fresh traceback, and the
   peak is 84 MiB. The product is not affected: the real client raises a new exception each time.
