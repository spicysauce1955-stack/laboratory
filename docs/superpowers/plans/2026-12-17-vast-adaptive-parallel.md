# Vast fleet: embarrassingly parallel runs with live cost/time optimisation — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `lab sweep --embarrassingly-parallel [--optimize] --budget USD` runs a fixed set of independent tasks on Vast machines rented directly, measuring $ per cycle per machine and (with `--optimize`) renting/releasing in real time to finish soonest without ever exceeding the budget; plus a 2048-bit modmult test experiment and a measured optimiser-vs-baseline evaluation.

**Architecture:** A new `lab.fleet` package. Pure modules (`model`, `decide`, `predict`) hold all policy; IO modules (`vast`, `coord`, `bundle`, `loop`) talk to the Vast SDK and R2; `worker.py` is a stdlib-only program shipped to each machine. Coordination is through R2 with one writer per key and pre-signed URLs only on the machines. A detached loop process on the laptop runs each run; a `FleetBackend` makes the run an ordinary lab job (`status`/`wait`/`cancel`/`list`/`reconcile`).

**Tech Stack:** Python 3.12, pydantic v2, typer, FastMCP, vastai-sdk ≥1.0, boto3 (R2), pytest. Test experiment: its own uv project with gmpy2 (CPU) and CuPy/NVRTC + CGBN (GPU).

**Spec:** `docs/superpowers/specs/2026-12-17-vast-adaptive-parallel-design.md` (approved 2026-12-17).

## Global Constraints

- **Hard budget cap:** spend never exceeds `--budget`; at the cap everything stops and unfinished tasks are reported. Never overshoot to finish.
- **Committed-budget invariant:** Σ(spent of ended machines) + Σ(slice of live machines) ≤ budget, at all times, in the pure decision code.
- **No long-lived credentials on rented hosts:** machines receive only pre-signed R2 URLs (≤ 7 days); the Vast API key and R2 keys never leave the laptop. FR-J1: no secrets in repo, manifests, logs.
- **Never touch another project's rentals:** fleet listing/destroy matches labels by the anchored pattern `^lab-<slug>-<run_id>-m\d{2,}$` only. The live account currently holds `lab-break-hashes-…` RTX 5090 rentals of another project; tests must include instances labelled like that and prove they are never selected.
- **Teardown outcomes are three-state:** `confirmed` / `failed` / `unknown`; `unknown` is never success; run `teardown_status` is `ok` only when every rental of the run is confirmed gone.
- **Tests never touch real infrastructure:** Vast and R2 are faked; `tests/conftest.py` refuses real clients; anything live is marked `live_cloud` and needs `LAB_TEST_LIVE=1`.
- CLI and MCP are thin shells over `lab.core.Lab`; `tests/test_cli_mcp_parity.py` must pass (new flags on both).
- `ruff check` (line length 100) and `mypy --strict src/lab` are the gates. **Never run `ruff format`.**
- Diagnostics to stderr; stdout carries JSON only.
- New runtime deps go in a new extra `fleet = ["vastai-sdk>=1.0", "boto3>=1.34"]`; everything under `lab.fleet` must import without it (lazy imports inside functions), pinned by `-m packaging`.
- `lab/fleet/worker.py` imports **only the standard library** (it runs on the machine before any env exists).
- Unattended: nothing waits on a prompt; budget confirmation has `--yes`, and with no tty and no `--yes` the command refuses with exit 4.
- Vast API politeness (shared account): ≥ 2 s between our Vast API calls per process; offer search at most every 120 s.
- **Experiment computation runs only on remote machines.** Local test runs use tiny sizes purely to check correctness.
- Labels: `lab-<slug>-<run_id>-mNN`, built from `cluster_name_for(run_id)` + `-m` + 2-digit index.
- Offer filters always on: `num_gpus=1`, `rentable=true`, `rented=false`, `reliability>=0.95`, disk ≥ requested, not struck out in `DeadHostMemo`.

## Review Focus

1. **The laptop loop dies mid-run** (crash, sleep): every machine must end its own rental within the dead-man period (600 s) and never outlive its budget slice. Test: worker with a frozen assignment heartbeat calls its end-rental hook within `deadman_s`; worker past `deadline_at` ends itself even while a task is running.
2. **Vast API misbehaves** (429, timeout, malformed offer dicts, `create_instance` returning an error dict, `destroy` raising): no crash, no new rentals while it fails, destroys retried and recorded `unknown`, never `confirmed`. Test in `test_fleet_vast.py` and `test_fleet_loop.py`.
3. **Another project's rentals on the same account**: `instances_for_run` and the loop's final sweep never select `lab-break-hashes-20261216-161551-f8f88d-…` or `lab-laboratory-<other_run>-m01`; `lab reconcile` protects a running fleet run's machines. Test with exactly those labels.
4. **Billed price differs from the offer** (Vast `dph_total` on the instance > offer's): slices, deadlines and spent use the instance's billed `dph_total`, not the offer's. Test: offer $0.30, instance bills $0.45 → deadline computed at $0.45.
5. **Failure attribution**: a task that fails on 2 different machines is the task's fault (no more attempts after `max_attempts`=3, never blamed on hosts); a machine that fails 2 different tasks in a row is the host's fault (released, `machine_id` struck in `DeadHostMemo`). Test both, plus a result failing verification → machine destroyed, all its unverified results redone.

## Tracks, parallelism and money

- **Track L** (lab feature, branch `feat/vast-fleet`, this worktree): Tasks 1–9, sequential.
- **Track F** (test experiment, branch `feat/modmult-fixture` in worktree `.worktrees/modmult`): Tasks F1–F3, sequential, may run in parallel with Track L (disjoint files: `experiments/modmult/**` only). Merged into `feat/vast-fleet` before Task 7.
- **Track E** (evaluation): Tasks 10–11, after Tasks 9 and F3.
- **Paid steps** (each records expected/actual spend in the ledger's money table before/after): Task 1 ≤ $2; F2 ≤ $6; F3 ≤ $8; Task 7 ≤ $4; Task 9 ≤ $8; Task 11 ≤ $48 (6 runs × B=$8); reserve $24. **Hard total $100.** Remote GPU work before the fleet exists (F2, F3) uses the existing path: `uv run lab submit --backend skypilot --cloud vast --accelerators <GPU>:1 --timeout 30m --price-cap <cap>`.
- **Never** run `lab reconcile --apply`, restart/upgrade the SkyPilot API server, or change the scheduler queue/control.

---

### Task 1: Spike — a direct Vast rental's lifecycle (PAID ≤ $2)

**Files:**
- Create: `scripts/fleet_spike.py` (operator script, not part of the package)
- Create: `research/18-vast-fleet/spike.md` (findings)

**Interfaces:**
- Produces (in `spike.md`, consumed by Tasks 3–4): the **end-rental method** that stops billing (one of: per-instance API via `CONTAINER_API_KEY`/`CONTAINER_ID` env + `DELETE /api/v0/instances/{id}/`; `poweroff`; other), the exact `create_instance` kwargs that set label/onstart/env/disk/image, whether pre-signed R2 GET/PUT work from inside, boot time to first onstart line for images `vastai/base-image` (or the cheapest-to-boot image found) and a CUDA *devel* image, and billed `dph_total` on the instance vs the offer.

- [ ] **Step 1:** Write `scripts/fleet_spike.py`: search the cheapest single-GPU offer with `reliability>=0.95` (`vastai_sdk.VastAI().search_offers`), rent it with label `lab-laboratory-<spike_job_id>-m01` (real-shaped job id), an onstart that (a) prints `env | grep -c CONTAINER_` (names only, never values), (b) GETs a pre-signed R2 object and PUTs a pre-signed status object, (c) after 60 s tries the per-instance self-destroy if the env vars exist, else `poweroff`. The script polls `show_instances` every 15 s (≥ 2 s spacing), records timestamps, and **always** destroys the instance by id in a `finally` with up to 3 retries, printing the outcome.
- [ ] **Step 2:** Run it once per image (2 images). Verify after each run that `show_instances` holds no rental with the spike label and that the `lab-break-hashes-*` rentals are untouched.
- [ ] **Step 3:** Write `research/18-vast-fleet/spike.md` with the measured answers and the cost. Commit both files.

### Task 2: Fleet models, `fleet` extra, R2 coordination

**Files:**
- Create: `src/lab/fleet/__init__.py`, `src/lab/fleet/model.py`, `src/lab/fleet/coord.py`
- Modify: `src/lab/storage.py` (add `presigned_url`, `get_bytes`), `pyproject.toml` (extra `fleet`), `src/lab/models.py` (`JobManifest.fleet: FleetRuntime | None = None`)
- Test: `tests/test_fleet_model.py`, `tests/test_fleet_coord.py`; extend the existing `FakeS3` pattern (`tests/test_scheduler_r2queue.py`) into `tests/fakes/fake_s3.py` with `generate_presigned_url`

**Interfaces (Produces):**
- `model.py` (pydantic, `extra="forbid"` on wire models):
  - `FleetMode(StrEnum)`: `fixed`, `optimize`
  - `FleetTask(task_id: str, overrides: list[str], seed: int, cycles: float)`
  - `FleetSpec(run_id, project, command, uv_project: str = ".", tasks: list[FleetTask], budget_usd: float, mode: FleetMode, accelerators: list[str] | None, machines: int | None, max_machines: int = 20, reserve_frac: float = 0.10, explore_models: int = 4, explore_frac: float = 0.10, image: str, disk_gb: int = 30, cycles_metric: str | None, task_timeout_s: int | None, verifier: str | None, max_attempts: int = 3, lease_s: int = 300, deadman_s: int = 600, boot_allowance_s: int = 1200, slice_s: int = 1200, max_run_s: int = 601200, tick_s: int = 30)`
  - `MachinePhase(StrEnum)`: `requested, booting, idle, running, releasing, ended`
  - `MachineRecord(key: str, instance_id: int | None, offer_id: int, vast_machine_id: int, gpu_name: str, offer_dph: float, billed_dph: float | None, rented_at: datetime, ready_at: datetime | None, ended_at: datetime | None, end_reason: str | None, slice_usd: float, deadline_at: datetime, phase: MachinePhase, consecutive_task_failures: int = 0, cycles_verified: float = 0.0, destroy_outcome: Literal["confirmed","failed","unknown"] | None = None)` with `spent_usd(now) -> float` = `(billed_dph or offer_dph) × hours(rented_at → ended_at or now)`
  - `TaskState(StrEnum)`: `pending, assigned, verified, failed`
  - `Attempt(n: int, machine_key: str, started_at, ended_at: datetime | None, outcome: Literal["running","ok","failed","lost","wrong"] | None, cycles: float | None, exit_code: int | None)`
  - `TaskRecord(task_id, state: TaskState, attempts: list[Attempt])`
  - `Assignment(seq: int, action: Literal["run","idle","release"], task: FleetTask | None, attempt: int | None, result_tar_put_url: str | None, result_json_put_url: str | None, bundle_url: str, command: str, uv_project: str, cycles_metric: str | None, task_timeout_s: int | None, loop_heartbeat_at: datetime, deadline_at: datetime)` (static per-run fields included so the worker needs nothing else — ruling R1)
  - `MachineStatus(machine_key, seq_seen: int, phase: Literal["booting","syncing","idle","running","uploading","ending"], task_id: str | None, attempt: int | None, cycles_done: float | None, rate_cps: float | None, last_log_line: str | None, heartbeat_at: datetime, error: str | None)`
  - `ResultRecord(task_id, attempt, machine_key, exit_code, cycles: float | None, started_at, ended_at, files: dict[str, FileDigest], self_check: Literal["passed","failed","none"])`, `FileDigest(bytes: int, sha256: str)`
  - `Decision(at, kind: Literal["rent","release","assign","extend","destroy","stop_all","skip"], target: str | None, reason: str, numbers: dict[str, float])`
  - `FleetState(spec_digest: str, machines: dict[str, MachineRecord], tasks: dict[str, TaskRecord], next_machine_index: int, stopped_reason: str | None)` with `spent_usd(now)`, `committed_usd(now)` (= Σ spent of ended + Σ slice of live), `verified_cycles()`.
  - `FleetRuntime` (manifest summary): `tasks_total, tasks_verified, tasks_failed, cycles_verified, spent_usd, committed_usd, projected_total_usd | None, machines_live, machines_total, loop_pid | None, loop_heartbeat_at | None, stopped_reason | None`.
- `R2Store.presigned_url(key: str, method: Literal["get_object","put_object"], expires_s: int) -> str`; `R2Store.get_bytes(key: str) -> bytes | None`.
- `coord.py`: `class FleetStore(r2: R2Store, run_id: str)` with key helpers `spec_key()`, `state_key()`, `decisions_key()`, `bundle_key()`, `worker_key()`, `assign_key(m)`, `status_key(m)`, `result_tar_key(task_id, attempt)`, `result_json_key(task_id, attempt)` (all under `fleet/<run_id>/`); `presign_get(key, expires_s)`, `presign_put(key, expires_s)`; `write_assignment(m, Assignment)`, `read_status(m) -> MachineStatus | None` (missing or malformed → `None`, malformed also `events.note`), `read_result(task_id, attempt) -> ResultRecord | None`, `fetch_result_tar(task_id, attempt, dest: Path) -> Path | None`, `write_state(FleetState)`, `read_state() -> FleetState | None`, `append_decisions(list[Decision])`.

- [ ] **Step 1: Write failing tests:** `test_committed_never_counts_ended_slice` (ended machine contributes its spent, live machine its slice); `test_spent_uses_billed_dph_over_offer` (offer 0.30, billed 0.45, 2 h → 0.90); `test_wire_models_refuse_unknown_fields`; `test_fleetstore_keys_are_under_run_prefix`; `test_read_status_malformed_is_none`; `test_presign_put_then_fake_put_roundtrip`; `test_fleet_imports_without_extra` (import `lab.fleet.model`, `lab.fleet.coord` with `boto3`/`vastai` blocked in `sys.modules`).
- [ ] **Step 2:** Run `uv run pytest tests/test_fleet_model.py tests/test_fleet_coord.py -q` → FAIL.
- [ ] **Step 3:** Implement the interfaces above; add the `fleet` extra; add `fleet: FleetRuntime | None = None` to `JobManifest` (legacy manifests still read).
- [ ] **Step 4:** Run tests → PASS; `uv run ruff check src tests`; `uv run mypy --strict src/lab`.
- [ ] **Step 5:** Commit `feat(fleet): models, fleet extra and R2 coordination store`.

### Task 3: Vast offer source

**Files:**
- Create: `src/lab/fleet/vast.py`, `tests/fakes/fake_vast.py`
- Test: `tests/test_fleet_vast.py`

**Interfaces:**
- Consumes: Task 1 findings (create kwargs, end-rental method); `placement.DeadHostMemo`, `placement.machine_key`; `cluster_name_for`, `_get_vast_client` (lazy).
- Produces:
  - `Offer` (frozen dataclass): `offer_id: int, machine_id: int, gpu_name: str, num_gpus: int, dph_total: float, reliability: float, cpu_cores: float | None, compute_cap: int | None, cuda_max_good: float | None, disk_gb: float | None, inet_down_cost_per_gb: float | None, geolocation: str | None, dlperf: float | None`; `Offer.from_vast(d: dict) -> Offer | None` (malformed → None).
  - `fleet_label(run_id: str, index: int, *, project: str | None = None) -> str`; `run_label_re(run_id, project) -> re.Pattern` (anchored).
  - `class VastFleet(client: Any | None = None, *, min_interval_s: float = 2.0, clock=time.monotonic, sleep=time.sleep)`:
    - `search(*, gpu_names: list[str] | None, disk_gb: int, min_reliability: float = 0.95, max_inet_cost_per_gb: float = 0.02, limit: int = 300, dead: DeadHostMemo | None = None) -> list[Offer]` — filters always applied; sorted by `dph_total`.
    - `rent(offer: Offer, *, label: str, image: str, disk_gb: int, onstart: str, env: dict[str, str]) -> RentResult(instance_id: int | None, error: str | None)`
    - `destroy(instance_id: int) -> Literal["confirmed","failed","unknown"]` (raising → `unknown`; error dict → `failed`; confirmed only on explicit success **and** absence on the next `instances_for_run`/`show` check by the caller).
    - `instances_for_run(run_id: str, project: str) -> list[dict]` (anchored label match; uses `show_instances_v1` when available, else `show_instances`).
    - `billed_dph(instance: dict) -> float | None`.
- [ ] **Step 1: Failing tests:** `test_search_applies_filters_and_sorts`; `test_search_skips_struck_machine_ids`; `test_offer_from_malformed_dict_is_none`; `test_rent_error_dict_is_error_not_id`; `test_destroy_raise_is_unknown`; `test_instances_for_run_never_matches_other_projects` (fake account holds `lab-break-hashes-20261216-161551-f8f88d-head`, `sky-lab-laboratory-<run>-x`, `lab-laboratory-<other_run>-m01`, and ours `lab-laboratory-<run>-m01`/`-m12`; only ours return); `test_calls_are_spaced_min_interval` (fake clock).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS + ruff + mypy. **Step 5:** Commit `feat(fleet): direct Vast offer source with anchored run ownership`.

### Task 4: Code bundle, worker program, onstart

**Files:**
- Create: `src/lab/fleet/bundle.py`, `src/lab/fleet/worker.py`, `src/lab/fleet/onstart.py`
- Test: `tests/test_fleet_bundle.py`, `tests/test_fleet_worker.py` (a local `http.server` thread serving GET/PUT on an in-memory dict stands in for pre-signed URLs)

**Interfaces:**
- Consumes: Task 1 end-rental method; Task 2 wire models (the worker re-declares the JSON shapes with stdlib only; a test pins worker output parses as `MachineStatus`/`ResultRecord`).
- Produces:
  - `build_bundle(repo: Path, code: CodeRef, dest_dir: Path) -> Path` — a `.tar.gz` of the tree exactly as `(git_commit, diff_ref)` reproduces it (git archive of the commit + `lab.manifest.apply_diff` when dirty), excluding `runs/`.
  - `worker.py` CLI: `python3 worker.py --machine-key m01 --assign-url URL --status-url URL --deadline-epoch N --deadman-s 600` (the deadline can be extended by later assignments). Behaviour: arms a watchdog thread first (ends the rental at `deadline_at` or when the assignment's `loop_heartbeat_at` is older than `deadman_s`); downloads + extracts the bundle; installs uv if missing; `uv sync --frozen --no-default-groups --project <uv_project>`; then loops: poll assignment every 10 s; on `run` executes `uv run --frozen --project <uv_project> <command> <overrides…>` from the bundle root with env `LAB_RUN_ID, LAB_TASK_ID, LAB_SEED, LAB_RUN_DIR=<work>/tasks/<task>/<attempt>`; tails `metrics.jsonl` for `cycles_metric`; heartbeats status every 15 s; enforces `task_timeout_s`; on exit tars the run dir → PUT, writes `ResultRecord` JSON (sha256 per file; `self_check` from `$LAB_RUN_DIR/verification.json` `{"passed": bool}` if present) → PUT; on `release` ends its rental.
  - `end_rental()` in worker (ruling R8, from the spike): `DELETE https://console.vast.ai/api/v0/instances/$CONTAINER_ID/` with `Authorization: Bearer $CONTAINER_API_KEY`, body `{}`, via `urllib.request`, retried with backoff; HTTP 200 `success: true` or 404 `no_such_instance` = done. **No `poweroff` fallback — it is a no-op in Vast containers.** If it keeps failing, report `ending` with the error in status (the laptop destroys by id). The worker reads both variables from its own environment (inherited from the onstart), and **removes `CONTAINER_API_KEY` from every task's environment**. Overridable by `LAB_FLEET_END_CMD` for tests.
  - `onstart.py`: `build_onstart(worker_url: str, args: list[str]) -> str` — a short POSIX sh script (≤ 3,500 chars) that fetches `worker.py` via the pre-signed URL with `curl`/`wget`/`python3` fallback and execs it with `nohup`, logging to `/var/log/lab-worker.log`.
- [ ] **Step 1: Failing tests:** `test_bundle_reproduces_dirty_tree` (tmp git repo with a modified + untracked file); `test_worker_runs_task_and_uploads_result` (trivial entrypoint writing a file and two metric lines; result JSON parses as `ResultRecord`, checksums match); `test_worker_status_parses_as_machinestatus`; `test_worker_deadman_ends_rental` (assignment heartbeat frozen; `LAB_FLEET_END_CMD` touches a marker within `deadman_s` + 15 s using a small `deadman_s`); `test_worker_deadline_ends_rental_mid_task`; `test_worker_task_timeout_fails_attempt`; `test_worker_is_stdlib_only` (AST scan of imports); `test_onstart_under_size_limit_and_has_no_secret_shapes`.
- [ ] **Step 2–4:** Run → FAIL; implement; run → PASS + ruff + mypy. **Step 5:** Commit `feat(fleet): code bundle, stdlib worker and onstart`.

### Task 5: Pure decisions — fixed mode, hand-out, leases, failures, budget slices

**Files:**
- Create: `src/lab/fleet/decide.py`
- Test: `tests/test_fleet_decide.py`

**Interfaces:**
- Consumes: Task 2 models, Task 3 `Offer`.
- Produces:
  - Actions (frozen dataclasses, each with `reason: str`): `Rent(offer: Offer, slice_usd: float)`, `Release(machine_key)`, `Destroy(machine_key)` (dead launch / wrong answers / deadline), `Assign(machine_key, task_id, attempt)`, `Extend(machine_key, add_usd: float)`, `StopAll()`.
  - `Observation(statuses: dict[str, MachineStatus | None], results: dict[tuple[str,int], ResultRecord | None], verified: dict[tuple[str,int], bool], instances_alive: set[int] | None)` — what the loop read this tick (`instances_alive=None` = Vast unreadable).
  - `apply_observation(state: FleetState, obs: Observation, spec: FleetSpec, now) -> FleetState` (pure): updates phases, attempts (ok/failed/lost/wrong), `cycles_verified`, `consecutive_task_failures`.
  - `decide(spec: FleetSpec, state: FleetState, offers: list[Offer] | None, now: datetime) -> list[Action]` (Task 8 adds `predictor: Predictor | None = None` — ruling R2) — `offers=None` means Vast unreadable → no `Rent`. Fixed mode: keep `spec.machines` live machines of `spec.accelerators[0]`, cheapest offers first.
  - Rules (all modes): lease expiry → attempt `lost`, task back to `pending`; `max_attempts` reached → task `failed`; same task failed on 2 machines → no host blame; a machine failing 2 different tasks consecutively → `Release` + strike; `wrong` → `Destroy`, its other unverified attempts re-queued; machine not `idle` within `boot_allowance_s` → `Destroy` (dead launch); no pending tasks → `Release` idle machines; slices: initial `slice_usd = min(billed_or_offer_dph × slice_s/3600, uncommitted)`, `Extend` when < `slice_s/2` remains and tasks remain, never past `budget − committed`; `StopAll` when `spent ≥ budget` or all tasks terminal.
- [ ] **Step 1: Failing tests:** `test_committed_invariant_holds_under_random_ticks` (property-style loop over 200 seeded random observation sequences: assert `committed_usd ≤ budget` after every applied decision); `test_fixed_mode_rents_cheapest_offers_of_model_up_to_n`; `test_no_rent_when_offers_none`; `test_lease_expiry_requeues_task`; `test_task_failed_on_two_machines_is_tasks_fault`; `test_machine_failing_two_tasks_is_released`; `test_wrong_result_destroys_machine_and_requeues`; `test_dead_launch_destroyed_after_boot_allowance`; `test_idle_machines_released_when_queue_empty`; `test_stop_all_at_budget`; `test_extend_never_exceeds_budget`; `test_slice_deadline_uses_billed_dph` (offer $0.30, instance bills $0.45 → deadline at $0.45; ruling R4).
- [ ] **Step 2–4:** FAIL → implement → PASS + ruff + mypy. **Step 5:** Commit `feat(fleet): pure decision core for fixed fleets with hard budget slices`.

### Task 6: Loop process, FleetBackend, CLI/MCP wiring, reconcile and spend

**Files:**
- Create: `src/lab/fleet/loop.py`, `src/lab/backends/fleet.py`
- Modify: `src/lab/core.py` (`build_backend`, `validate_backend`, `Lab.sweep` fleet path, reconcile `protected` set, spend), `src/lab/pricing.py` (`realized_spend` reads `manifest.fleet.spent_usd` for fleet runs), `src/lab/cli.py` + `src/lab/mcp_server.py` (sweep flags), `src/lab/doctor.py` (fleet preflight: vastai key present, R2 enabled, `fleet` extra importable), `docs/guides/vast-fleet.md` (new guide), `CLAUDE.md` (Key facts entry), `src/lab/_scaffold/project/skills/laboratory/SKILL.md` (usage)
- Test: `tests/test_fleet_loop.py`, `tests/test_fleet_backend.py`, `tests/test_fleet_cli.py`; parity test passes

**Interfaces:**
- Consumes: Tasks 2–5.
- Produces:
  - `loop.run_loop(run_id: str, *, home: Path, repo: Path, vast: VastFleet, store: FleetStore, clock, sleep, max_ticks: int | None = None) -> None` — each tick: read statuses/results (`FleetStore`), verify (checksums + optional `spec.verifier` = `path/to/file.py:func(result_dir: Path) -> bool`, loaded with `importlib.util.spec_from_file_location`, stdlib-only), `apply_observation`, refresh offers (≤ every 120 s), `decide`, apply actions (rent with `build_onstart` + pre-signed URLs; write assignments with `loop_heartbeat_at=now`; destroy/release), persist `FleetState` (local `runs/<id>/fleet_state.json` + R2), append decisions (`runs/<id>/fleet_decisions.jsonl` + R2), update `manifest.fleet` (`FleetRuntime`). On `StopAll`: release/destroy all, then confirm via `instances_for_run` == [] (retry destroy up to 5×, 30 s apart); set `teardown_status` `ok`/`failed`/`unknown`, status `succeeded` iff every task verified, else `failed` with `end_reason` naming verified/total and why (e.g. `budget exhausted: 412/600 tasks verified`). Downloads verified result tars into `runs/<id>/tasks/<task_id>/`.
  - `FleetBackend(Backend)`: name `"fleet"`; `submit` builds bundle, uploads bundle + `worker.py` to R2, writes spec, spawns `python -m lab.fleet.loop <run_id>` detached (`start_new_session=True`), records pid; `status` reads manifest (dead loop pid while non-terminal → finalize as `failed`, `end_reason="fleet loop died"`, and attempt a final `instances_for_run` destroy pass); `cancel` writes a stop marker the loop honours next tick (and destroys directly if the loop is dead); `tail_logs` returns the decision log tail; `collect_artifacts` copies `runs/<id>/tasks/**`; `read_metrics` returns per-task cycles.
  - `Lab.sweep(..., embarrassingly_parallel: bool = False, optimize: bool = False, budget_usd: float | None = None, machines: int | None = None, max_machines: int = 20, work_key: str | None = None, cycles_metric: str | None = None, image: str | None = None, uv_project: str = ".", verifier: str | None = None, yes: bool = False)` → for the fleet path returns `(run_id, [run_id])`. Validation: `--embarrassingly-parallel` requires `--budget`; `--optimize` requires `--embarrassingly-parallel`; fixed mode requires `--accelerators <one model>` and `--machines`; `--cloud` must be unset or `vast`; tasks = expanded grid × seeds, `cycles` from `work_key` (× nothing else) else 1.0; budget confirmation printed to stderr and requires `yes` without a tty (exit 4).
  - CLI flags on `lab sweep`: `--embarrassingly-parallel`, `--optimize`, `--budget`, `--machines`, `--max-machines`, `--work-key`, `--cycles-metric`, `--image`, `--uv-project`, `--verifier`, `--yes`; MCP `sweep` gains the same parameters.
  - Reconcile: a non-terminal fleet run with a live loop pid adds `cluster_name_for(run_id)` to `protected`.
- [ ] **Step 1: Failing tests:** `test_loop_end_to_end_fixed_fleet_with_fakes` (FakeVast + fake S3 + simulated workers advancing statuses/results; run completes, all tasks verified, every instance destroyed, `teardown_status="ok"`); `test_loop_unknown_destroy_sets_teardown_unknown`; `test_loop_vast_unreadable_rents_nothing`; `test_loop_stop_at_budget_reports_partial`; `test_status_finalizes_dead_loop`; `test_cancel_destroys_when_loop_dead`; `test_reconcile_protects_running_fleet_machines` (fake account with ours + `lab-break-hashes-…`: neither is an orphan while the run is running; ours become orphans after the loop dies); `test_realized_spend_uses_fleet_spent`; `test_sweep_fleet_validation_errors`; `test_budget_confirmation_refuses_without_tty_or_yes` (exit 4); `test_mcp_sweep_has_fleet_params` (parity).
- [ ] **Step 2–4:** FAIL → implement → PASS; full suite `uv run pytest -q`; `uv run pytest -m packaging -q`; ruff; mypy. **Step 5:** Commit `feat(fleet): loop process, fleet backend and sweep flags`.

### Task 7: Live fixed-fleet smoke (PAID ≤ $4)

**Files:**
- Create: `research/18-vast-fleet/smoke-fixed.md`
- Modify: whatever the smoke exposes (bugs fixed with a test each)

- [ ] **Step 1:** Merge `feat/modmult-fixture` into `feat/vast-fleet` (needs F1).
- [ ] **Step 2:** Run `uv run lab sweep --embarrassingly-parallel --budget 3 --accelerators <cheapest single-GPU model> --machines 2 --seeds 0-7 --grid work=20000000 --work-key work --cycles-metric modmults --uv-project experiments/modmult --command "python experiments/modmult/modmult.py" --verifier experiments/modmult/verify.py:check --yes`, then `uv run lab wait <run_id> --timeout 90m`.
- [ ] **Step 3:** Verify: every task verified; `show_instances` holds none of our labels; `lab-break-hashes-*` untouched; spend recorded vs Vast billed. Fix anything found (each fix with a regression test). Record findings + cost. Commit.

### Task 8: Predictor and optimise mode

**Files:**
- Create: `src/lab/fleet/predict.py`
- Modify: `src/lab/fleet/decide.py` (optimize branch), `src/lab/fleet/loop.py` (pass predictor, offer refresh)
- Test: `tests/test_fleet_predict.py`, `tests/test_fleet_optimize.py` (a seeded simulated market: offers with hidden true rates per GPU model ± 20% per host, dead-launch probability per model, price drift)

**Interfaces:**
- Produces:
  - `machine_rate_cps(m: MachineRecord, state: FleetState, now) -> float | None` (verified cycles ÷ productive seconds since `ready_at`); `machine_usd_per_cycle(m, now) -> float | None` (spent ÷ verified cycles, whole rental counted).
  - `class Predictor`: `from_state(state, now, *, in_task_rates: dict[str, float]) -> Predictor`; `predict(offer: Offer) -> Prediction(usd_per_cycle: float | None, cps: float | None, basis: Literal["measured","provisional","unmeasured"], n: int)` — per-GPU-model median of measured machines (provisional = in-task `rate_cps` before the first verified task), scaled by price; unmeasured → `None`.
  - Optimise rules in `decide`: opening spread = best-priced offer of each of the `explore_models` cheapest-per-hour distinct GPU models (restricted to `spec.accelerators` if given); exploration of unmeasured models only while exploration spend < `explore_frac × budget`; then rent the best predicted `usd_per_cycle` offer while `projected_total(with it) ≤ budget × (1 − reserve_frac)` and `remaining_work_time > 2 × median_boot_s` and live < `max_machines`; when the projected total exceeds budget, `Release` the worst-value machine first; `projected_total = spent + Σ_live(remaining cycles share × machine usd_per_cycle) + boot cost of additions`; every `Decision.numbers` carries the figures used.
- [ ] **Step 1: Failing tests:** `test_predict_uses_model_median_scaled_by_price`; `test_unmeasured_model_predicts_none`; `test_opening_spread_one_per_model`; `test_exploration_capped_by_explore_frac`; `test_rents_best_value_not_cheapest_hourly` (model A $0.2/h at 1 Mc/s vs B $0.5/h at 4 Mc/s → B); `test_no_rent_near_end`; `test_releases_worst_value_when_projection_over_budget`; `test_simulated_market_finishes_within_budget` (20 seeded markets: never over budget; optimise finishes no later than fixed-cheapest-hourly on ≥ 15/20 — a regression guard, not a claim); `test_committed_invariant_optimize_mode`.
- [ ] **Step 2–4:** FAIL → implement → PASS + full suite + ruff + mypy. **Step 5:** Commit `feat(fleet): $/cycle predictor and live optimisation`.

### Task 9: Live optimise smoke (PAID ≤ $8)

**Files:** Create `research/18-vast-fleet/smoke-optimize.md`; modify as needed.
- [ ] **Step 1:** `uv run lab sweep --embarrassingly-parallel --optimize --budget 6 --seeds 0-39 --grid work=<sized for ~25 min> --work-key work --cycles-metric modmults --uv-project experiments/modmult --command "python experiments/modmult/modmult.py" --verifier experiments/modmult/verify.py:check --max-machines 8 --yes`; `lab wait`.
- [ ] **Step 2:** Check decisions log is explainable, budget never exceeded, all rentals gone, others untouched. Fix findings with tests. Record + commit.

### Task F1: modmult test experiment — CPU path (`.worktrees/modmult`, branch `feat/modmult-fixture`)

**Files:**
- Create: `experiments/modmult/pyproject.toml` (own uv project; deps: `gmpy2`; optional group `gpu`: `cupy-cuda12x`), `experiments/modmult/uv.lock`, `experiments/modmult/modmult.py`, `experiments/modmult/verify.py`, `experiments/modmult/README.md`
- Test: `experiments/modmult/tests/test_modmult.py` (tiny sizes only)

**Interfaces (Produces):**
- Task parameters (Hydra-style `key=value` argv): `work` (total modmults in the task = the task's size in cycles, so `--work-key work`), `batch` (independent chains per task, default 1024; chain length `x = work // batch`, and `work` must be a multiple of `batch`), `bits=2048`, `backend=auto|cpu|gpu-own|gpu-cgbn`; seed from `LAB_SEED`. Modulus `m` and multiplier `a` derive from a fixed run seed (`modulus_seed`, default 0) so every task shares them; chain starts `r0_i` derive from `LAB_SEED` and `i`.
- Cycles: `work` (= `batch × x`) modmults; logs cumulative `modmults` via the metrics file convention (`$LAB_RUN_DIR/metrics.jsonl`, `{"name","value","step"}`) at least every 10 s, and `modmults_per_s`.
- Outputs: `$LAB_RUN_DIR/result.json` (`{"bits","x","batch","modulus_seed","seed","backend","device","results_hex": [...] }`), `$LAB_RUN_DIR/verification.json` (`{"passed": bool, "checked": k}` — self-check of `k=min(16,B)` random chains against `r0·pow(a,x,m) mod m`), `$LAB_RUN_DIR/effective_config.json` (consumed keys).
- `verify.py: check(result_dir: Path) -> bool` — stdlib only; re-derives `m, a, r0_i` and checks 8 random chains with `pow`.
- CPU path: `gmpy2` with one process per core (`os.sched_getaffinity`), chains split across processes.
- [ ] **Step 1: Failing tests** (tiny: `bits=2048, work=400, batch=8`): `test_cpu_results_match_pow`; `test_verification_json_written`; `test_verify_check_accepts_correct_and_rejects_tampered`; `test_metrics_lines_have_modmults`; `test_task_determined_by_seed`.
- [ ] **Step 2–4:** FAIL → implement → PASS (`uv run --project experiments/modmult pytest experiments/modmult/tests -q`). **Step 5:** Commit `feat(experiments): 2048-bit modmult benchmark fixture (CPU path)`.

### Task F2: modmult — our own CUDA kernel (PAID ≤ $6)

**Files:** Create `experiments/modmult/gpu_own.py` (+ `.cu` source string or file), `experiments/modmult/autotune.py`; modify `modmult.py` (`backend=gpu-own`); tests in `experiments/modmult/tests/test_gpu_own.py` (skipped without a GPU).

**Requirements:** CuPy `RawModule` compiled with NVRTC for the device's own `compute_capability` (`-arch=sm_XY` from the device); Montgomery multiplication (CIOS or FIOS) on 32-bit limbs (64 limbs for 2048 bits) with explicit carry chains (`add.cc`/`addc`/`mad.lo.cc`/`madc.hi` PTX via inline asm); no division inside the loop; operands kept in Montgomery form for the whole chain; **start-up autotune** over threads-per-number ∈ {1, 4, 8, 16, 32} (cooperative: limbs split across a thread group, with warp shuffles for carries) and block size ∈ {64, 128, 256, 512}, ~2 s budget, result cached in `~/.cache/lab-modmult/<device-name>-<cc>.json`; results converted back from Montgomery form and checked against `pow()` before reporting.
- [ ] **Step 1:** Write the kernel + autotune + tests (correctness vs `pow` at x ∈ {1, 2, 1000}, batch ∈ {1, 33, 4096}).
- [ ] **Step 2:** Run the tests and a 2-minute throughput probe **on Vast** via `uv run lab submit --backend skypilot --cloud vast --accelerators RTX4090:1 --timeout 30m --price-cap 0.6 --command "..."` (and fix until correct). Record modmults/s.
- [ ] **Step 3:** Commit `feat(experiments): own 2048-bit Montgomery CUDA kernel with per-device autotune`.

### Task F3: modmult — CGBN path and the race (PAID ≤ $8)

**Files:** Create `experiments/modmult/gpu_cgbn/` (CGBN-based CUDA source + build script compiled with `nvcc` at task start on a CUDA *devel* image), modify `modmult.py` (`backend=gpu-cgbn`), `experiments/modmult/race.py` (runs both on the current machine for a fixed time each, prints JSON), `research/18-vast-fleet/kernel-race.md`.

- [ ] **Step 1:** CGBN path: vendored or fetched at a pinned commit, fixed for current CUDA if needed; correctness vs `pow()`.
- [ ] **Step 2:** Race on four generations — T4 (sm_75), RTX 3090 (sm_86), RTX 4090 (sm_89), RTX 5090 (sm_120) — one `lab submit` each running `race.py` (both kernels, 3 × 60 s each, correctness checked). Record modmults/s and $/Gmodmult per card.
- [ ] **Step 3:** Decide per the spec: one winner everywhere → `backend=auto` uses it; split → `auto` picks by compute capability. Write `kernel-race.md`. Commit.
- **Fallback (recorded as a ruling if needed):** if CGBN cannot be built on current CUDA within ~3 hours of effort, the race is "own kernel vs CPU path" and `kernel-race.md` says why. If our own kernel cannot be completed, CGBN alone is the GPU path.

### Task 10: Evaluation harness

**Files:** Create `scripts/fleet_eval.py`, `research/18-vast-fleet/eval-protocol.md`
**Interfaces:** `fleet_eval.py pair --budget 8 --tasks <spec> --out research/18-vast-fleet/eval/pair-N/` runs the optimised run, waits, then computes the baseline (cheapest-per-hour single-GPU model among filtered offers at that moment; `N = max(1, floor(B / (dph_cheapest × T_opt_hours)))`, capped at 20) and runs it immediately; `fleet_eval.py report` aggregates all pairs into tables (time to last verified task, spend, achieved $/Gmodmult, modmults/s over time, dead launches, GPU models used).
- [ ] **Step 1:** Write the protocol (workload sized from Task 9 + F3 rates so the optimised run needs ~60% of B and 30–60 min; fixed before the first pair). **Step 2:** Implement with unit tests for the baseline rule and the aggregation (fake manifests). **Step 3:** Commit.

### Task 11: Run the evaluation and write the report (PAID ≤ $48)

**Files:** Create `research/18-vast-fleet/report.md` (+ `eval/` data)
- [ ] **Step 1:** Run 3 pairs back to back (optimised first in each), checking between runs that no rental of ours survives and the money table stays under $100 total.
- [ ] **Step 2:** `fleet_eval.py report`; write `report.md`: rates achieved per GPU model and kernel (modmults/s, $/Gmodmult), kernel race, each pair and the spread, how well the optimiser did (and where it did not), cost accounting vs Vast's billing, bugs found and fixed, conclusions, limits. Commit.

### Task B1: Fix the existing Vast on-box backstop (bug found by the Task 1 spike; PAID ≤ $1)

**Why:** `research/18-vast-fleet/spike.md` (on branch `feat/fleet-spike`) measured that `poweroff`/`shutdown` are no-ops inside Vast containers (no systemd, no `CAP_SYS_BOOT`). The SkyPilot path's on-box lifetime bound (`SELF_DESTRUCT_CMD` in `src/lab/backends/skypilot.py`, used by `build_boot_watchdog` and the `poweroff` backstop in `build_run_script`) therefore never ends a Vast rental; CLAUDE.md's "`poweroff` … ends a Vast rental" is wrong. A box can end its own rental with `DELETE https://console.vast.ai/api/v0/instances/$CONTAINER_ID/` + `Authorization: Bearer $CONTAINER_API_KEY` (HTTP 200 `success: true`; 404 `no_such_instance` = already gone). Vast puts those two variables in the onstart's and PID 1's environment only; SkyPilot runs setup/run through ssh sessions that may not inherit them, so the backstop must read them from `/proc/1/environ` when absent from its own env.

**Files:** Modify `src/lab/backends/skypilot.py` (the self-destruct command and its docstrings/comments), `CLAUDE.md` (the "what `poweroff` is worth per cloud" sentence), tests in `tests/test_skypilot_*.py` (whichever file pins `SELF_DESTRUCT_CMD`/watchdog lines).

- [ ] **Step 1: Failing tests:** the generated self-destruct shell (a) tries the Vast per-instance DELETE first when `CONTAINER_ID`/`CONTAINER_API_KEY` are available from env or `/proc/1/environ`, (b) falls back to the existing poweroff chain (still right for GCP), (c) never echoes the key (no `set -x`, key only in the header), (d) is a no-op error-wise on non-Vast boxes (missing vars → skip to poweroff). Run the shell in a test with a fake `curl` on PATH and a fake environ file (env override for the `/proc/1/environ` path) to assert the request line.
- [ ] **Step 2:** Implement; ruff, mypy, full suite.
- [ ] **Step 3 (PAID ≤ $1):** One live check on the cheapest Vast GPU via `uv run lab submit --backend skypilot --cloud vast --accelerators <cheapest>:1 --timeout 3m --command "sleep 600"`: the job's wall cap fires the backstop; verify from the laptop (read-only `show_instances`) that the rental disappears by ~wall+margin **without** the supervisor's teardown being needed (record whether teardown or the backstop got there first; if the supervisor always wins, test the backstop directly by running the generated command inside the box via the job's own command instead). Record cost and timings in `research/18-vast-fleet/backstop-fix.md`. Never touch other rentals.
- [ ] **Step 4:** Correct CLAUDE.md and the docstring table. Commit `fix(skypilot): Vast on-box backstop ends the rental via the per-instance API`.
