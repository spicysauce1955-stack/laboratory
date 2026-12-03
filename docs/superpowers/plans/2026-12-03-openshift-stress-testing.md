# OpenShift Backend Stress Testing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show that the OpenShift GPU-window backend (v0.14.0, merged in 497106a) keeps its promises under load, under faults and over many windows before the researcher trusts it with real H100 runs. The work is in three tiers: simulation in CI, the no-GPU sandbox, and a short gated drill on the H100 cluster.

**Architecture:**
- **Tier 1** drives the real `Controller` + `VolumeStore` against `FakeKube` and a simulated pod wrapper on a simulated clock. It checks invariants after every tick against an independent window oracle, and models tick cost from counted file and API operations.
- **Tier 2** runs a committed runner (`scripts/stress/ocp_stress.py`) against the sandbox (context `ocp`), sampling pods and `/healthz`.
- **Tier 3** reuses the same runner inside the researcher's own window on the H100 cluster, and never edits their schedule.

**Tech Stack:** pytest (seeded `random.Random`, no new deps), `tests/fakes/fake_kube.py`, stdlib-only runner calling `uv run lab` (JSON stdout) and `kubectl --context`.

**Spec:** `docs/superpowers/specs/2026-12-02-openshift-gpu-windows-design.md`. The stress scheme tests that spec's claims; the promises below are its claims made measurable.

## What it must prove (pass criteria)

| # | Promise | Measured as | Threshold |
|---|---|---|---|
| P1 | GPUs are free by every close (other teams' hours) | lab pods in the namespace at each close instant; controller delete lateness after `close − grace` | 0 pods at close, every close; lateness ≤ 30 s + 20 s (the documented bound) |
| P2 | Never more GPUs than a model's cap | Σ GPU requests of existing lab pods per model, every sample/tick | ≤ cap, always |
| P3 | No job or saved progress is lost | every job reaches its expected terminal state; a resumed segment starts at ≥ the saved step | 100% |
| P4 | Releases are accounted | exactly one `GpuRelease` per ended segment, `confirmed` unless a delete fault was injected for it | 100%, no false `unknown` alarms |
| P5 | Controller stays healthy at scale | tick duration (p95/max), peak RSS, unplanned restarts | p95 ≤ 10 s and max ≤ 30 s at 500 unsettled jobs; RSS ≤ 256 MiB (half the 512 MiB limit); 0 restarts we did not cause |
| P6 | The laptop stays usable at scale | `lab status` / `lab list` latency; one full `lab wait` refresh over many jobs | ≤ 5 s / ≤ 5 s / ≤ 60 s at 300 jobs |

The P5/P6 numbers are planning calls, not spec values. A miss is a finding to triage, not an automatic fix.

| Tier | Where | Costs | Can prove | Cannot prove |
|---|---|---|---|---|
| 1 | CI, laptop | nothing | P2–P4 over thousands of seeded windows incl. faults, restarts, DST; P5 via a cost model | real API/EFS latency, real pods |
| 2 | sandbox (`ocp`) | free; 3 CPUs, 0 GPUs, EFS | P1, P3–P6 on real OpenShift + EFS; calibrates Tier 1's cost model | anything GPU (caps, NCCL, CUDA image, checkpoint size) |
| 3 | H100 cluster | researcher's own GPU hours (≤ ~5 GPU-h) | P1–P3 with real GPUs, real checkpoint sizes, real storage class | long horizons (Tier 1 covers them) |

## Global Constraints

- **The test suite never touches real infrastructure.**
  - Tier 1 uses `FakeKube`. conftest refuses real kube clients except for `live_cloud`-marked tests.
  - The runner (Tier 2/3) is a script, not a test.
- **New pytest marker `stress`, excluded by default.** `addopts = "-q -m 'not packaging and not stress'"`.
  - Unmarked short soaks run in CI and together take ≤ 20 s.
  - The long soak and the benchmark are `-m stress`.
- No new dependency (runtime or dev): seeded `random.Random`, stdlib only in the runner.
- `ruff check` (line length 100) and `mypy --strict` on `src/lab` stay clean. Never run `ruff format`.
- **The runner pins its target.**
  - `--context` is required (no default) and the current-context is never read.
  - It prints the context and API host it acts on before acting.
- **Secrets stay out of everything.** No token or secret is ever printed or written to samples, summaries or results.
- **Committed results name no hostnames, IPs, namespaces or user names.**
- **The schedule is touched only on the sandbox.** The runner edits `lab-schedule` only with `--manage-schedule`.
  - It backs the schedule up first and restores it exactly (replace, never merge), also on Ctrl-C.
  - On the H100 cluster it never passes `--manage-schedule`: the researcher's windows are the schedule.
- **The runner refuses a busy namespace.** It refuses to start if the namespace holds non-terminal lab jobs it did not create (the pattern in `tests/live/test_openshift_live.py`).
- `lab` stdout is JSON only; the runner writes its own outputs to files under `--out`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nothing is pushed, merged, tagged or released without asking.

## Review Focus

1. **Slow ticks make close deletes late.** With hundreds of unsettled jobs on slow storage, a tick takes longer than 30 s and the controller's delete at `close − grace` slips past the documented bound. Task 4 asserts the modeled tick; Task 6 measures it live.
2. **Many segments end at the same close.** Thirty or more segments hit `close − grace` in one tick, the 20 s release-wait budget runs out, and some releases read `unknown`, a false alarm (R10). Task 3 `test_soak_close_storm` covers it.
3. **The controller restarts one tick before or after `close − grace`.** Its in-memory sightings and settled set are lost, so a segment may be stopped twice or not at all. Task 3 `test_soak_with_faults` injects restarts at those instants.
4. **DST nights shift a window.** A Europe/Berlin window across 2026-10-25 and 2027-03-28 starts or ends an hour off the researcher's local hours. Task 3 `test_soak_dst` checks it against an oracle that does not import `lab.openshift.schedule`.
5. **A lost create reply turns into a duplicate segment Job.** The create succeeded but the reply raised, or the API answered 409 under errors; the Job is created twice and doubles the GPUs, breaching the cap. Task 3 injects create-then-raise, and P2 is checked every tick.

---

### Task 1: Tick telemetry

The controller does not expose how long a tick takes, so neither P5 nor the Tier 1 cost model can be checked live. Add it.

**Files:**
- Modify: `src/lab/openshift/controller.py` (`TickSummary`, `Controller.tick`, `run_forever`)
- Modify: `src/lab/openshift/server.py` (`/healthz` body; `make_server` parameter)
- Modify: where the controller's `main` wires `make_server` (find the `last_tick_reader=` call site)
- Test: `tests/test_openshift_controller.py`, `tests/test_openshift_server.py`

**Interfaces:**
- Produces:
  - `TickSummary.duration_s: float`
  - `Controller.last_tick_duration_s: float | None`
  - `Controller.max_tick_duration_s: float` (since process start, starting at 0.0)
  - `make_server(..., tick_stats_reader: Callable[[], dict[str, float | int | None]] = lambda: {})`
  - `/healthz` JSON gains `last_tick_duration_s`, `max_tick_duration_s` and `peak_rss_bytes`, read by Task 5's runner.

- [ ] **Step 1: Write the failing tests**

```python
def test_tick_reports_its_duration(tmp_path: Path) -> None:
    clock = iter([100.0, 102.5])  # began, then every later read
    w = make_world(tmp_path, monotonic=lambda: next(clock, 102.5))
    out = w.tick(OPEN)
    assert out.duration_s == 2.5
    assert w.c.last_tick_duration_s == 2.5
    assert w.c.max_tick_duration_s == 2.5
```

In `tests/test_openshift_server.py`, `test_healthz_carries_tick_stats`:
- `tick_stats_reader` returns `{"last_tick_duration_s": 1.5, "max_tick_duration_s": 4.0, "peak_rss_bytes": 123}`;
- `/healthz` is 200 and its body has those three keys with those values;
- when the reader is the default, the body still has no extra keys and still answers 200.

- [ ] **Step 2: Run to verify they fail.** Run: `uv run pytest tests/test_openshift_controller.py::test_tick_reports_its_duration tests/test_openshift_server.py::test_healthz_carries_tick_stats -q`. Expected: FAIL (`AttributeError: duration_s` / missing keys).
- [ ] **Step 3: Implement.**
  - `duration_s = self.monotonic() - began`, set at the end of `tick`, before `return`.
  - `peak_rss_bytes` comes from `resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024`; it is Linux-only and reads KiB. If `resource` cannot be imported, omit the key.
  - `run_forever` logs `{"event": "slow_tick", "duration_s": ...}` whenever `duration_s > TICK_S / 2`, even when the summary is not busy.
- [ ] **Step 4: Run the two test files.** Run: `uv run pytest tests/test_openshift_controller.py tests/test_openshift_server.py -q`. Expected: all pass.
- [ ] **Step 5: Commit.** `feat(openshift): controller reports tick duration and peak RSS on /healthz`

### Task 2: Simulation harness

**Files:**
- Create: `tests/fakes/ocp_world.py`. Move `sched_cm`, `make_spec`, `submit`, `seg_name`, `record_segment`, `World`, `make_world` here out of `tests/test_openshift_controller.py` and import them back (no behavior change).
- Create: `tests/fakes/ocp_sim.py`
- Modify: `tests/fakes/fake_kube.py`. Add only what the sim needs, e.g. `create_then_raise: set[str]`: the Job is stored, then the call raises.
- Test: `tests/test_openshift_sim.py` (tests of the harness itself)

**Interfaces:**
- Produces (in `tests/fakes/ocp_sim.py`):
  - `Behavior` (frozen dataclass):
    - `kind: Literal["cooperative", "uncooperative", "fails", "oom", "never_schedules"]`
    - `work_s: float`
    - `save_s: float = 5.0`
  - `Faults` (dataclass):
    - `api_error_rate: float = 0.0` (pods/list/configmap reads raise a retryable `KubeError`)
    - `lost_create_reply_rate: float = 0.0`
    - `stale_record_reads: int = 0` (a new `segments.jsonl` line is invisible for this many reads, like EFS)
    - `delete_refusals: frozenset[str] = frozenset()` (job ids whose deletes get a definitive 403)
    - `restart_at: tuple[datetime, ...] = ()`
    - `clock_steps: tuple[tuple[datetime, float], ...] = ()` (at time t, the next tick's `now` jumps by s seconds; negative = NTP step back)
  - `SimCluster(root: Path, schedule: dict[str, str], *, start: datetime, seed: int, faults: Faults = Faults())`, with:
    - `.submit(behavior: Behavior, *, gpus: int = 1, model: str = "H100", expires: timedelta | None = None) -> str`
    - `.cancel(job_id: str) -> None`
    - `.run_until(until: datetime, *, tick_s: float = 30.0, step_s: float = 5.0) -> None`
    - `.violations: list[Violation]`
    - `.final_violations() -> list[Violation]`
  - `Violation(at: datetime, invariant: str, job_id: str | None, detail: str)`
  - `oracle_open(schedule: dict[str, str], t: datetime) -> bool`. It is built from `zoneinfo` and the range strings directly, and must **not** import `lab.openshift.schedule`.
- Consumes: `Controller(store, kube, settings, monotonic=..., sleep=...)` (inject a simulated monotonic and a no-op sleep), `VolumeStore`, `FakeKube`, `record_segment`.

**Simulated pod wrapper.** Each `step_s`, the sim:
- gives every non-deleted, non-suspended segment Job a running pod;
- advances its progress;
- ends it the way the real wrapper would for its `Behavior`:
  - **cooperative:** at `LAB_WINDOW_CLOSE_AT − grace` it writes progress to `checkpoint/progress` within `save_s` and records `paused`/exit 75. When work is done it records success.
  - **uncooperative:** it never saves, and is killed at the close (record per the wrapper's SIGKILL path).
  - **fails:** exits 1 midway.
  - **oom:** terminates `OOMKilled`, exit 137.
  - **never_schedules:** stays Pending with an `Insufficient nvidia.com/gpu` message.

A deleted Job's pod disappears after `save_s` (cooperative) or immediately. On resume the pod reads `checkpoint/progress`.

**Invariants, checked after every tick:**
- **`cap`:** Σ gpus of existing pods per model ≤ the schedule's cap.
- **`window`:** a segment Job is created only while `oracle_open` and with ≥ `min_slice_s` left. Its `LAB_WINDOW_CLOSE_AT` equals the oracle's next close.
- **`terminal_stable`:** a terminal state never changes.
- **`one_release`:** at most one `GpuRelease` per segment number.
- **`no_stray`:** every lab Job maps to a job dir.

**`final_violations()`:**
- every job is terminal and in the outcome its `Behavior` implies (cooperative → succeeded; fails/oom → failed; cancelled → cancelled; past `--expires` → failed "expired");
- one `GpuRelease` per ended segment, `confirmed` unless the job id is in `delete_refusals`;
- every resumed segment started at progress ≥ its saved progress.

- [ ] **Step 1: Move the helpers; run `uv run pytest tests/test_openshift_controller.py -q`. Expected: same pass count as before the move.**
- [ ] **Step 2: Write the failing harness tests:**
  - `test_oracle_open_matches_hand_cases`: Europe/Berlin `20:00-08:00`, with 2026-10-24 21:00 local open, 2026-10-25 08:30 local closed, and 2026-03-29 07:59 local open.
  - `test_one_cooperative_job_pauses_and_resumes`: work_s = 1.5 × window. After 2 windows the job succeeded, 2 segments, progress monotonic, no violations.
  - `test_invariant_cap_fires_when_broken`: hand-create a second pod over the cap and assert a `cap` violation is reported. This proves the checker can fail.
- [ ] **Step 3: Run them; expected FAIL (module missing).**
- [ ] **Step 4: Implement `ocp_sim.py` and any `FakeKube` additions.**
- [ ] **Step 5: Run `uv run pytest tests/test_openshift_sim.py tests/test_openshift_controller.py -q`; expected all pass.**
- [ ] **Step 6: Commit.** `test(openshift): simulated cluster + invariant checker for stress soaks`

### Task 3: Seeded soaks

**Files:**
- Create: `tests/test_openshift_soak.py` (unmarked; runs in CI; ≤ 20 s total)
- Create: `tests/test_openshift_stress.py` (`pytestmark = pytest.mark.stress`)
- Modify: `pyproject.toml` (the `stress` marker + addopts per Global Constraints)

**Interfaces:**
- Consumes: Task 2's `SimCluster`, `Behavior`, `Faults`.
- Produces: `run_soak(seed: int, *, days: float, jobs: int, faults: Faults, schedule: dict[str, str]) -> list[Violation]` in `tests/test_openshift_stress.py`, reused by the long soak and printed with its seed so any failure replays with one call.

**CI soaks** (each asserts `violations == [] and final_violations == []`, and on failure prints the seed and the first 10 violations):
- **`test_soak_mixed_behaviors`**
  - seed 0; a compressed schedule of several short windows a day (use what `lab-schedule` accepts); `H100=4`; grace 600.
  - 12 jobs: 1–2 GPUs each, mixed behaviors, staggered submits.
- **`test_soak_with_faults`**
  - api_error_rate 0.05, lost_create_reply_rate 0.1, stale_record_reads 2.
  - Restarts at one tick before and one tick after a `close − grace`.
  - One clock step back of 300 s.
  - One job in `delete_refusals`: expect `failed` release plus a `LabGpuReleaseUnconfirmed` Event, and no other violation.
- **`test_soak_dst`**
  - Europe/Berlin `01:00-04:00` across 2026-10-25 and 2027-03-28.
  - Cooperative jobs long enough to span both nights.
  - The `window` invariant is the oracle check.
- **`test_soak_close_storm`**
  - 30 one-GPU cooperative jobs, `H100=30`, all running at one close.
  - Expect all 30 stopped by that tick plus 2.
  - Every release `confirmed` or `in_progress` within its allowance, never `unknown`.

**`-m stress` long soak:** `test_long_soak[seed]`, seeds 0–19 × 7 sim days × 200 jobs × all fault kinds at the rates above.

- [ ] **Step 1: Add the marker and addopts; run `uv run pytest --collect-only -q | tail -1` and confirm the default collection count is unchanged.**
- [ ] **Step 2: Write the four CI soaks and the long soak.**
- [ ] **Step 3: Run `uv run pytest tests/test_openshift_soak.py -q --durations=5`.** Expected: pass, total ≤ 20 s. A real violation is a finding: stop, write it up in the ledger, fix it TDD-first with the soak as the failing test, then continue.
- [ ] **Step 4: Run `uv run pytest -m stress tests/test_openshift_stress.py -q -k long_soak`; record runtime and any violations (seed, invariant) in the results doc (Task 6 creates it; start it here if absent).**
- [ ] **Step 5: Commit.** `test(openshift): seeded soaks — faults, restarts, DST, close storm`

### Task 4: Tick-cost model

The controller's tick reads `state.json` + `spec.json` for every unsettled job and makes about 3 API calls (`pod_issue`) per active segment. Count those operations instead of sleeping, so the benchmark is fast and deterministic.

**Files:**
- Modify: `tests/test_openshift_stress.py` (add `test_tick_cost[...]`, marked stress)
- Modify: `tests/fakes/ocp_sim.py`. Add `CountingStore(VolumeStore)` and `CountingKube(FakeKube)`, which count file reads/writes and API calls per tick.

**Interfaces:**
- Produces:
  - `TickCost(file_ops: int, api_calls: int, cpu_s: float, peak_alloc_bytes: int)`
  - `modeled_s(cost, *, file_op_s: float, api_call_s: float) -> float`
  - Defaults: `file_op_s = 0.003` (EFS-like small-file latency) and `api_call_s = 0.03` (hosted control plane). Both are planning calls, recalibrated in Task 6 from the sandbox's measured tick.

- [ ] **Step 1: Write `test_tick_cost` parametrized over (queued, active) ∈ {(100, 8), (500, 30), (2000, 30)}.** It builds the jobs on a tmp volume (window open, active ones already running), ticks 5 times, takes the max `TickCost`, and asserts:
  - `modeled_s ≤ 10` at (500, 30);
  - `modeled_s ≤ 30` at (2000, 30);
  - `peak_alloc_bytes ≤ 64 MiB` at (2000, 30), measured with `tracemalloc`.

  It writes a JSON line per case to `$LAB_STRESS_OUT` if set.
- [ ] **Step 2: Run `uv run pytest -m stress tests/test_openshift_stress.py -k tick_cost -q -s`.** Expected: a table of cases. A threshold miss is a finding (Review Focus 1): record it, don't tune the threshold to pass.
- [ ] **Step 3: Commit.** `test(openshift): tick cost model (file ops, API calls, memory) at 100–2000 jobs`

### Task 5: Stress runner

**Files:**
- Create: `scripts/stress/ocp_stress.py` (stdlib only; `uv run python scripts/stress/ocp_stress.py --help`)
- Create: `scripts/stress/fixtures/`, holding `counter.py`, `ignore_term.py`, `ckpt_speed.py`, `oom.py` and `many_metrics.py`. Copy them from the 2026-12-02/03 scratch project (each is under 40 lines; read them before committing).
- Create: `scripts/stress/fixtures/gpu_train.py`. A small torch model on `cuda`, a checkpoint every N steps via `lab.experiment.checkpoint_dir`/`is_resume`/`stop_requested`/`exit_paused`, logging `step` every 50 steps. torch is the scratch project's dependency, never lab's.
- Test: `tests/test_stress_runner.py` (pure parts only; fake `kubectl`/`lab` via an injected runner function)

**Interfaces:**
- Produces:
  - **CLI:** `ocp_stress.py --context CTX --out DIR [--manage-schedule] <scenario>`.
  - **Scenarios:** `preflight`, `s1-queue-scale`, `s2-open-storm`, `s3-chaos-soak`, `s4-laptop-concurrency`, `h1-ckpt`, `h2-cold-start`, `h3-close-drill`, `h4-ddp`, `h5-uncooperative`, `report`.
  - **Outputs:** each scenario writes `DIR/<scenario>/samples.jsonl` plus a `summary.json` of `{"criteria": [{"id": "P1", "pass": bool, "measured": ..., "threshold": ...}], ...}`. `report` renders every summary into a markdown table with no hosts or namespaces.
- Consumes:
  - `/healthz`, read with `kubectl --context CTX exec deploy/lab-controller -- python -c <urllib GET localhost:<port>/healthz>`. That route needs no token.
  - `kubectl get pods -l <lab selector> -o json` for pod and GPU samples: every 10 s, and every 2 s from `close − grace − 60 s` to `close + 60 s`.
  - The `lab` CLI from a scratch project the runner creates with `lab init` under `DIR/project`, with the lab wheel built from HEAD.

- [ ] **Step 1: Write the failing tests:**
  - `test_refuses_without_context`
  - `test_refuses_busy_namespace`: a fake `lab`/`kubectl` reports a foreign non-terminal lab job, and the runner exits non-zero before submitting.
  - `test_schedule_restored_exactly_on_interrupt`: a fake `kubectl` records calls; `KeyboardInterrupt` mid-scenario ends in a replace with the backed-up data.
  - `test_never_touches_schedule_without_flag`
  - `test_p1_from_samples`: samples with one lab pod at close give P1 fail.
  - `test_p2_from_samples`
  - `test_report_has_no_hosts`: an API host in samples never reaches the report.
- [ ] **Step 2: Run `uv run pytest tests/test_stress_runner.py -q`; expected FAIL.**
- [ ] **Step 3: Implement the runner and copy in the fixtures.**
- [ ] **Step 4: Run the tests; expected pass. Run `uv run ruff check scripts/stress tests/test_stress_runner.py`; expected clean.**
- [ ] **Step 5: Commit.** `test(openshift): stress runner + fixtures for the sandbox and the H100 drill`

### Task 6: Tier 2 runs on the sandbox

**Before running:**
- The sandbox controller must be at HEAD (`lab openshift setup` from a HEAD wheel), so `/healthz` carries Task 1's fields.
- Every command uses `--context ocp --manage-schedule`.
- The Developer Sandbox idles long-running workloads, so keep each scenario under its noted length and re-check the controller between scenarios.

**Files:**
- Create: `docs/superpowers/stress/2026-12-openshift-results.md`

**Scenarios:**
- **S1 queue scale (≤ 45 min).**
  - Window closed. 300 `counter.py` jobs (`--cpus 0.25`), 8 parallel submitters.
  - Measure: submits per minute; tick duration and RSS from `/healthz` every 30 s; `lab status` and `lab list` latency (10 samples each); one `lab wait` refresh over all 300.
  - Then cancel all and run `lab openshift gc`.
  - Criteria: P5, P6.
  - Calibrate Task 4's model: fit `file_op_s` from the measured tick at 300 queued, and record it.
- **S2 open storm (≤ 40 min).**
  - 60 CPU jobs; CPU jobs are uncapped, so all 60 segment Jobs are created at window open. The 3-CPU quota turns most into `FailedCreate` (about 180 `pod_issue` API calls a tick).
  - Window 20 min, grace 120 s.
  - Criteria: P1 at the close, P5 tick max during the storm, P3/P4 afterwards (paused jobs resume in the next window).
- **S3 chaos soak (≤ 6 h).**
  - Windows 25 min every 40 min, grace 120 s.
  - Mix: 40% `counter`, 20% `ckpt_speed` (`CKPT_MB=512`), 10% each of `ignore_term`, `oom`, `many_metrics` and an exit-1 job.
  - Every 45 ± 15 min delete the controller pod, at least twice within 60 s of a `close − grace`.
  - Criteria: P1 at every close, P3, P4, and P5 (restarts other than ours = 0).
- **S4 laptop concurrency (≤ 30 min).**
  - 32 parallel submits, then 4 concurrent `lab wait` processes over all 32.
  - One port-forward killed mid-wait (kill the tunnel's local process).
  - Criteria: every submit accepted or refused with a clear error, the waits agree, exit codes per contract.

- [ ] **Step 1: `preflight` (busy-namespace check, schedule backup, controller at HEAD, doctor ok).**
- [ ] **Step 2: Run S1 → S4 in order; after each, `report` into the results doc.**
- [ ] **Step 3: Triage each failed criterion.**
  - Reproduce it in Tier 1 when the simulator can express it, and fix it TDD-first with that test.
  - Otherwise fix it with a unit test plus a live re-run of the scenario.
  - Anything that is a design change (for example a bulk status read if P6's `lab wait` refresh misses) goes to the researcher as a finding with options; it is not fixed silently.
- [ ] **Step 4: Restore the schedule (the runner does it; verify with `kubectl --context ocp get configmap lab-schedule -o json`) and commit the results doc.** `docs(openshift): sandbox stress results`

### Task 7: Tier 3 drill on the H100 cluster (gated)

Needs the researcher:
- the cluster login in their own terminal and the context name;
- the window to use (one of their own; the runner never edits the schedule);
- the cap to exercise (C);
- their real checkpoint size.

GPU budget: ≤ C × 75 min + 2 GPUs × 30 min, inside their own hours.

**Drills:**
- **H0 recon (no GPU).**
  - Re-run the original plan's Task 0 recon and the guide's "First run on a new cluster": RWX class, GPU product labels, egress/mirrors, fsGroup.
  - Then `lab openshift setup` and `lab doctor` (all ok).
- **H1 checkpoint calibration (no GPU, CPU pod).**
  - `ckpt_speed.py` with `CKPT_MB` = their checkpoint size, 3 runs.
  - Pass: median save time × 2 ≤ grace. Otherwise recommend a grace or a smaller save.
- **H2 cold start (no GPU, CPU pod).**
  - A torch/CUDA project's first segment: image pull + `uv sync` of torch onto the RWX volume. Record time from window open to the entrypoint's first log line. Then a second job (warm cache).
  - Report both, since they come out of every window's useful time.
- **H3 cap + close drill (C GPUs).**
  - Submit 2C one-GPU `gpu_train.py` jobs 45 min before a close.
  - Pass: P2 at every sample. P1 at the close. Every job paused with saved progress. Next window: oldest C resume first, at ≥ the saved step.
- **H4 DDP (2 GPUs).** A 2-GPU `torchrun` job through one close and resume. Pass: P1, P3, and NCCL over `/dev/shm` works (no bus error).
- **H5 uncooperative (1 GPU).** `ignore_term.py` holding GPU memory. Pass: the pod is gone by the close through the wrapper or deadline layers alone, release `confirmed`.

- [ ] **Step 1: Ask for the four inputs above. Nothing on the H100 cluster runs before the answer.**
- [ ] **Step 2: H0 → H5 with `--context <theirs>` (never `--manage-schedule`), `report` into the results doc.**
- [ ] **Step 3: Triage as in Task 6 Step 3. A P1 or P2 failure is a release blocker for v0.14.0.**
- [ ] **Step 4: Commit the results.** `docs(openshift): H100 drill results`

## Order and gates

- **Order:** Tasks 1–5 are code, run in order; Task 6 needs Task 1 deployed to the sandbox.
- **Release gate:** recommend no v0.14.0 tag until Tiers 1 and 2 pass, or their misses are triaged with the researcher.
- **Task 7 runs when the researcher picks a window,** before the first real research run on the H100s.
