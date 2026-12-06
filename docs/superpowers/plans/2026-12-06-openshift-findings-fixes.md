# OpenShift backend: fix the stress findings (S-1, S-3, S-4, S-5, S-7, S-8, R24)

**Goal:** fix the open findings of the stress plan
(`docs/superpowers/plans/2026-12-03-openshift-stress-testing.md`, results in
`docs/superpowers/stress/2026-12-openshift-results.md`), merge, and stress-test the result live.

**Spec:** `docs/superpowers/specs/2026-12-02-openshift-gpu-windows-design.md` (the backend's
design), with the findings' recommended options as the decisions (the researcher asked for the
findings to be fixed on 2026-12-06; each task names the option taken).

**Base:** branch `feat/openshift-gpu-drill` at ee4124f (main 14f9698 + the runner fixes R27,
R35, R37, R38 + the stand-in drill results).

## Global constraints

- `ruff check` (line length 100) and `mypy --strict` on `src/lab` are the gates. **Never run
  `ruff format`.**
- Tests run hermetically:
  `env -u LAB_R2_ENDPOINT -u LAB_R2_BUCKET -u DIGITALOCEAN_TOKEN -u DIGITALOCEAN_ACCESS_TOKEN LAB_DOTENV=0 uv run pytest ...`
  (addopts include `-q`). A fresh worktree needs `uv sync --all-extras --all-groups` first, or
  dozens of unrelated tests fail on missing extras. The suite never touches real infrastructure;
  OpenShift tests use `tests/fakes/fake_kube.py` (and the simulated cluster where the soaks use
  it).
- The CLI and MCP server are thin shells over `lab.core.Lab`; `tests/test_cli_mcp_parity.py`
  fails on flag drift.
- `kubernetes` is imported only inside function bodies in `src/lab/openshift/kube.py` and
  `client.py` (`-m packaging` pins it).
- Every product change gets a CHANGELOG line under the unreleased 0.14.0 section, and the guide
  (`docs/guides/openshift-backend.md`), the spec and CLAUDE.md are kept true where they state the
  changed behaviour.
- The stress runner (`scripts/stress/ocp_stress.py`) stays standard-library only.
- Never print or commit a secret. Commits end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nothing is pushed.

## Lanes

Two worktree lanes, so the controller's tasks never share a file with the client's:
- **Lane A** (controller + runner): Task 1 -> Task 2 -> Task 3, sequential, one branch.
- **Lane B** (client, wrapper, docs): Task 4 -> Task 5 -> Task 6, sequential, one branch.
Then both merge into `feat/openshift-gpu-drill`, a whole-branch review and one fix wave, a local
merge into `main`, and Task 7 (live stress).

### Task 1: S-1 -- a refused delete must not hold the cap once nothing can hold a GPU

**Finding.** A segment Job whose delete the cluster refuses never confirms its release ("a delete
that was not accepted never confirms, even with no pods"), so its job keeps its cap slot until the
Job's TTL (`ttlSecondsAfterFinished: 3600`) removes it and a retry then reads a 404 -- about an
hour, unbounded if the TTL delete is refused too. Under strict oldest-first with no backfill that
blocks the model's whole queue.

**Option taken:** free the slot when the Job is in a final condition and has no live pods.

**Requirements.**
1. When a segment's release is not confirmed because the delete was refused (or did not
   complete), but the cluster shows that segment's Job **finished** (a final condition: Complete
   or Failed) **and** it has **no pods**, nothing of it can hold a GPU: the controller lets the
   active segment go exactly as after a confirmed release, so the job no longer counts toward its
   model's cap (`decide`'s `used`) and the queue moves on the same tick.
   *Amended (final review):* a transient failure (a 5xx, a timeout) keeps the pre-S-1 allowance
   -- silent, no record, no Event; only a refusal is let go at once (R10).
2. The release record stays honest: the `GpuRelease` for that segment keeps the non-confirmed
   outcome it had (`failed`/`unknown`) -- the Job object lingers and the delete permission is
   broken, which is what the `LabGpuReleaseUnconfirmed` Event alarms on -- with a detail that says
   the Job is finished with no pods, so its GPUs are free. The retry that later reads a 404 still
   upgrades it to `confirmed` in place.
3. A Job that is not finished, or still has a pod (any phase, including terminating), keeps the
   slot exactly as today.
4. Model the Job TTL in the fakes only if a test needs it; the simulated cluster's soaks keep
   their pessimistic premise unless an invariant would now be false (then update the invariant
   and say why).

**Tests** (fail on the current code): a refused delete of a finished Job with no pods frees the
cap -- the next queued job of that model starts on the same or next tick -- while the release
stays non-confirmed with the new detail; with a pod present (or the Job not finished) the slot is
held as before; a later 404 still upgrades the release to `confirmed`.

**Docs:** the spec's and guide's statements about a refused delete holding the slot; CHANGELOG.

### Task 2: S-3 -- close-time stops before the queue's reads

**Finding.** The documented close-delete bound ("a tick (30 s) late, plus up to 20 s of a tick's
shared release waits") treats the tick's read phase as free, but a tick reads every unsettled
job's `state.json` and `spec.json` before `_decide_and_apply` reaches `_stop`. Modelled: ~5 s at
500 unsettled jobs, ~19 s at 2000, so the worst-case delete is ~55 s / ~70 s after
`close - grace`, against 50 s.

**Option taken:** (b) the controller issues its close-time stops before it reads the queued
jobs, so the bound holds as written.

**Requirements.**
1. In a tick at or after `close - grace` (or whenever the window is closed), the controller
   first reads only the jobs that hold a live segment (the listing of segment Jobs tells it which
   jobs those are, without reading every record), decides their stops with the same rules as
   today (`decide`'s `window_closed`, cancellation, expiry), and sends those deletes; only then
   does it read the remaining unsettled jobs and run the full decision as today.
2. No job is stopped twice, and the full decision still sees the stopped jobs' records (no lost
   update: one writer, the same `_update` path).
3. A tick in an open window behaves exactly as today.
4. The stated bound stays 50 s; the spec, guide and CLAUDE.md say why it now holds (the queue's
   reads come after the close-time stops), and `P1_LATENESS_S` stays 50 s.

**Tests** (fail on the current code): with many queued jobs whose record reads are counted (or
slowed) in a fake store, a close-time tick sends the active segment's delete before reading any
queued job's `state.json`/`spec.json`; an open-window tick's order is unchanged; nothing is
stopped twice.

### Task 3: S-5 -- `/healthz` reports the bounded budgets; P5 judges the tick net of them

**Finding.** S3's tick p95 (10.36 s / 11.11 s) was just over P5's 10 s, mostly because of two
documented, bounded per-tick budgets: finished jobs' workspace removal (`WORKSPACE_BUDGET_S`,
10 s a tick) and first-release waits (`release_wait_s`, 10 s each, shared 20 s per tick).

**Option taken:** (a) `/healthz` reports the time the last tick spent in each budget (additive
fields), and the stress runner's P5 judges the tick's p95 net of it.

**Requirements.**
1. The controller measures, per tick, the seconds spent in workspace removal and in release
   waits, and `tick_stats` (served additively by `/healthz`) gains
   `last_tick_workspace_s` and `last_tick_release_wait_s` (floats, 3 decimals; `None` before the
   first tick). Existing fields are unchanged.
2. The runner's P5 judges p95 and max of `last_tick_duration_s - last_tick_workspace_s -
   last_tick_release_wait_s` per sample (a sample without the new fields counts gross, so an old
   controller is judged as before), and reports both the gross and the net figures in `measured`.
   The threshold text says "net of the bounded workspace and release-wait budgets".
3. The tick log's `slow_tick` line carries the two figures too.

**Tests** (fail on the current code): the controller's tick stats carry the two budget times
when a tick removes a workspace / waits on a release (fake clock); P5 passes on samples whose
gross p95 is over 10 s but whose net p95 is under, and fails when the net is over; a sample
without the fields is judged gross.

### Task 4: S-4 -- `lab wait` reads OpenShift jobs in one call per refresh

**Finding.** A `lab wait` refresh costs ~0.84 s per OpenShift job (252 s at 300 jobs, against
P6's 60 s): one portforward tunnel per request (`PortForwardTransport`) and one status call per
job. The controller already serves `list_jobs` (`GET v1/jobs`).

**Option taken:** (a) resolve every OpenShift job of a refresh with one `list_jobs` call per
cluster target.

**Requirements.**
1. Each `lab wait` refresh gathers the OpenShift jobs it is about to read, groups them by the
   cluster target recorded at submit, and makes one `list_jobs` call per target; each job's
   status is then computed from that listing exactly as the per-job read computes it today
   (same state mapping, same `gpu_release`, same finalisation of the local manifest).
2. A job missing from the listing, or a listing that fails, falls back to today's per-job read
   for that job (never "no news" turned into an exception; never a job silently skipped). An
   auth error keeps today's behaviour.
3. Non-OpenShift jobs and the order of resolution (local `runs/` first, then the mirror) are
   unchanged; `backend.status` semantics for a single job (`lab status`) are unchanged.
4. Measure: a test with N fake OpenShift jobs asserts one listing call per refresh, not N
   status calls.

**Tests** (fail on the current code): one `list_jobs` per refresh for N jobs on one target, two
for two targets; a job absent from the listing falls back to a per-job read; a failing listing
falls back for every job; the wait's summary and done-file are unchanged for the same states.

### Task 5: S-8 -- a job's `uv run` agrees with the setup sync's groups

**Finding.** A segment's setup runs `uv sync --frozen --no-default-groups`
(`src/lab/openshift/wrapper.py`), then the job command `uv run ...` syncs the default groups
again: a project with a dev group uninstalls and reinstalls it every segment (18 packages seen
live; seconds on network storage), and H2's first-line times include it.

**Option taken:** (a) the job's environment carries `UV_NO_DEFAULT_GROUPS=1` (uv's env setting
for `--no-default-groups`, honoured by `uv run`), so `uv run` agrees with the setup sync.

**Requirements.**
1. The segment's job command runs with `UV_NO_DEFAULT_GROUPS=1` in its environment, unless the
   job's own env (the spec's `env`, from `lab submit --env` or the like) sets
   `UV_NO_DEFAULT_GROUPS` itself, which wins.
2. The setup sync is unchanged.
3. Behaviour change, stated in the CHANGELOG and the guide: dev-group packages are not available
   to a job's `uv run` (they never were meant to be: the setup sync excludes them); a job that
   needs one moves it to the project's dependencies or sets `UV_NO_DEFAULT_GROUPS=0`.

**Tests** (fail on the current code): the job command's environment has
`UV_NO_DEFAULT_GROUPS=1`; a spec env that sets it keeps its value.

### Task 6: R24 and S-7 -- an accurate CHANGELOG line, and small or quota-bound GPU nodes documented

**R24.** The CHANGELOG's "Fixed (final review, before release)" entry for `window set`/`show`
says "A controller client the cluster refuses to build (no right to read its token Secret) no
longer fails `window set`/`show`" -- but the widened `except` is inert in production (the client
maps API errors to `LabError` subclasses; `OcpAuthError` was already handled), and
`test_window_commands_work_without_a_controller_client_the_cluster_refuses`
(`tests/test_openshift_admin.py`) pins a shape production never produces.
**Requirements:** drop that sentence; retarget the test to the shape production does produce
(the controller-client build raising `OcpAuthError`, which `window set`/`show` must treat as no
controller); keep the rest of the entry.

**S-7** (corrected): a GPU pod that cannot fit (lab's default 4 CPUs and 16Gi per GPU, requests =
limits, on a node or namespace without that much free) stays `Pending` and holds its cap slot.
The controller already says why in the job's `waiting_reason` (`lab status`), and submit already
prints the default on stderr, so no controller change. **Requirements:** the guide gains a short
note under GPU jobs: the default per-GPU request, that on small GPU nodes or quota-bound
namespaces jobs should pass `--cpus`/`--memory`, and that a pod waiting for capacity holds its
place under the cap with the reason in `lab status`'s `waiting_reason`.

### Task 7: merge and live stress (controller, not an implementer)

After both lanes, the whole-branch review and its fix wave, and the local merge into `main`:
redeploy the controller on the stand-in GPU cluster (the sandbox's login has expired) from a
wheel at the merged head, then run, on that cluster: preflight; S2, S4, S1 (P6 now judged with
the bulk read); an S3 chaos soak (P5 net of the budgets); H2 with a cleared cache (S-8, R37);
H1; H5 and H3 (`--gpu-cpus 3 --gpu-memory 12`; P4 with the settle loop). Results go into the
results doc as a "Tier 3 stand-in, after the fixes" section. The VM is stopped at the end.
