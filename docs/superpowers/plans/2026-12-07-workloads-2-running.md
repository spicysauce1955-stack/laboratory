# Workloads, Plan 2: running items — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Workers pull a workload's items from the controller, compute them, and publish exactly
one accepted result per item — under the workload's limit, one job per group at a time, inside
the GPU windows — with leases, attempts, per-item checkpoints, recovery from lost workers and a
lost acknowledgement, and the operator controls pause/resume/cancel/retry.

**Architecture:** Plan 1's model gains item leases, attempts and fences, folded from new ledger
events. A pure `workload.decide` turns a workload's state, its worker jobs and the time into
actions (start/cancel worker jobs, expire leases, verify results, clear fences). The controller
runs that once per workload per tick and creates each worker as an ordinary controller-owned
job (an `OcpJobSpec` with `workload_id`), so windows, GPU caps, quota diagnosis and GPU release
are the existing code. Workers reach the controller's Service over the cluster network with a
per-workload token and run the application's loop through the experiment-side SDK
`lab.workload`. Results are committed on the volume by an atomic rename and verified by the
controller before acceptance.

**Tech Stack:** Python 3.12, pydantic v2, stdlib `http.server`/`urllib`/`threading`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-openshift-workloads-design.md`
**Builds on:** `docs/superpowers/plans/2026-12-07-workloads-1-record.md` (all six tasks merged:
`lab.openshift.workload.{model,ledger,service,routes}`, `lab.workloads`, `lab workload ...`).

## Global Constraints

- `uv run ruff check src tests` (line length 100) and `uv run mypy --strict src/lab` pass.
  **Never run `ruff format`.** Tests never touch real infrastructure; real-shaped ids.
- CLI/MCP thin shells; `tests/test_cli_mcp_parity.py` passes. stdout only JSON.
- `lab.workload` (the SDK) imports only the standard library and `lab.experiment` — it runs
  inside the job's own environment, where only the project's pinned lab is installed. It must
  never import `lab.store`, `lab.core`, `lab.openshift.*` or `kubernetes`.
- Nothing in `lab.openshift.workload` imports `kubernetes`.
- **Durable before acknowledged** (every event fsynced before the reply that reports it).
- **Exactly one accepted result per item; a partial result is never accepted; a completed
  result is never lost** through any operation.
- **One job per group at a time** (researcher's decision): a group is busy while any of its items
  is running, and stays busy after a lease expires until that worker job is confirmed gone.
- The admin token never enters a job pod.
- Defaults (spec): heartbeat 20 s; lease 120 s; no lease expires until 120 s after the
  controller started; verification grace 120 s; worker idle exit 300 s; claim long-poll ≤ 30 s
  server-side; `max_attempts` 3; an item released twice at a window close without ever
  committing a checkpoint fails with `"cannot resume: no checkpoint after 2 windows"`; an item
  with no checkpoint is not handed out when less than the schedule's `min_slice_s` remains.
- Workers never resume: a worker job whose segment ends (any reason) becomes terminal; new
  worker jobs are started as needed.

## Rulings carried in this plan (design deviations, recorded)

- **Worker credential on the volume, not a Secret** (design said a `lab-worker-token` Secret
  created by setup). The controller has no rights on Secrets; it generates a random secret once
  at `<root>/workloads/.worker-secret`, derives each workload's token as
  `hmac_sha256(secret, workload_id)` and writes it to `<root>/workloads/<wid>/worker.token`;
  worker pods read it through `LAB_WORKER_TOKEN_FILE`. Only this namespace's pods mount the
  volume, which is the same boundary as a namespace Secret; the admin token never enters a pod,
  and a token authorises only its own workload's worker routes. No setup or RBAC change.
- **Per-worker workspace in v1** (design asked for a shared one). Each worker job extracts the
  bundle and builds its venv in its own job directory, exactly as every job does today (the uv
  cache is shared). Workers are long-lived, so this is paid once per worker; a shared workspace
  is a later optimisation, noted in the guide.

## Review Focus

1. **A worker killed between `commit` and `ack`** — the controller must accept the committed
   result at lease expiry, never re-run the item, and the item's group must be freed once the
   worker job is gone. Pinned in Task 3 and Task 4.
2. **A worker cut off from the controller that keeps running** — no second job of its group may
   start until its worker job is confirmed gone; the SDK must end its own process after a full
   lease period without renewal. Pinned in Task 2 (decide) and Task 5 (SDK).
3. **A controller restart with leases out** — no lease may expire for 120 s after the start,
   and leases in the ledger must survive the restart. Pinned in Task 2 and Task 3.
4. **A result that is not yet visible on an NFS-like volume** when `complete` arrives — it must
   be re-checked within the grace, accepted when it appears, and failed (attempt) only after the
   grace. Pinned in Task 3.
5. **Cancel/pause while items run** — completed results stay; a result committed after a cancel
   is still accepted; queued items become `cancelled`; no worker job is left queued for a
   paused or cancelled workload. Pinned in Task 2 and Task 3.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/lab/openshift/workload/model.py` | modify: leases, attempts, fences, new event kinds, `claimable`, item/status views |
| `src/lab/openshift/workload/decide.py` | create: pure per-workload decision for the controller tick |
| `src/lab/openshift/workload/results.py` | create: commit layout, `verify_committed`, paths |
| `src/lab/openshift/workload/service.py` | modify: claim/heartbeat/checkpoint/release/complete/fail, pause/resume/cancel/retry, tokens, `tick` |
| `src/lab/openshift/workload/routes.py` | modify: worker routes (worker token), operator routes |
| `src/lab/openshift/objects.py` | modify: `OcpJobSpec.workload_id`; allowed `LAB_*` env for workers |
| `src/lab/openshift/controller.py` | modify: run the workload pass each tick; worker jobs never resume |
| `src/lab/workload.py` | create: the SDK (experiment-side) |
| `src/lab/openshift/client.py`, `src/lab/workloads.py`, `src/lab/cli.py`, `src/lab/mcp_server.py` | modify: pause/resume/cancel/retry/results on the laptop |
| `docs/guides/workloads.md` | create: the guide |
| tests | `tests/test_workload_model_running.py`, `tests/test_workload_decide.py`, `tests/test_workload_results.py`, `tests/test_workload_service_running.py`, `tests/test_workload_controller.py`, `tests/test_workload_sdk.py`, `tests/test_workload_cli_ops.py` |

---

### Task 1: Leases, attempts and fences in the model (pure)

**Files:** Modify `src/lab/openshift/workload/model.py`; Test `tests/test_workload_model_running.py`

**Interfaces:**
- Consumes: Plan 1's model (`WorkloadState`, `Item`, `Event`, `apply`, views).
- Produces (in `model.py`):
  - `class Attempt(BaseModel)`: `n: int`, `worker_id: str`, `lease_id: str`, `claimed_at: datetime`, `ended_at: datetime | None = None`, `outcome: str | None = None` (one of `"accepted"`, `"failed"`, `"lost"`, `"released"`, `"superseded"`, `"completion_claimed"`), `reason: str | None = None`, `from_checkpoint: bool = False`, `checksums: dict[str, str] | None = None`.
  - `Item` gains: `history: list[Attempt] = []`, `lease_id: str | None = None` (the open lease), `failures: int = 0` (failed + lost attempts since the last retry), `unsaved_releases: int = 0`, `ever_checkpointed: bool = False`, `fence_worker: str | None = None` (set when a lease expired: the group stays busy until that worker job is gone).
  - `WorkloadState` gains `cancelled_at: datetime | None = None`.
  - New event kinds handled by `apply` (data keys in parentheses): `claimed` (`key`, `worker_id`, `lease_id`, `from_checkpoint`), `released` (`key`, `lease_id`, `checkpointed: bool`), `checkpointed` (`key`, `lease_id`), `completion_claimed` (`key`, `lease_id`, `checksums`), `accepted` (`key`, `lease_id`), `attempt_failed` (`key`, `lease_id`, `reason`), `lease_expired` (`key`, `lease_id`, `worker_id`), `fence_cleared` (`key`), `superseded` (`key`, `lease_id`), `paused`, `resumed`, `cancelled`, `retried` (`keys`). Effects:
    - `claimed`: item `queued` → `running`; `attempts += 1`; append `Attempt(n=attempts, ...)`; `lease_id` set.
    - `released`: attempt outcome `released`; item → `queued`; `lease_id = None`; if not `checkpointed` and not `ever_checkpointed`: `unsaved_releases += 1`, and at 2 the item becomes `failed` with `last_reason = "cannot resume: no checkpoint after 2 windows"`. A release of a running item in a cancelled workload makes it `cancelled`.
    - `checkpointed`: `has_checkpoint = ever_checkpointed = True`.
    - `completion_claimed`: attempt outcome `completion_claimed`, checksums stored; item stays `running` (lease kept) until `accepted`/`attempt_failed`.
    - `accepted`: attempt outcome `accepted`; item → `succeeded`; `accepted_attempt = n`; `lease_id = None`; `has_checkpoint = False`. If the item already has an accepted attempt, `apply` raises `ValueError` (the service must emit `superseded` instead).
    - `attempt_failed`: outcome `failed`, `reason`; `failures += 1`; `last_reason = reason`; `lease_id = None`; item → `failed` if `failures >= spec.max_attempts` else `queued` (or `cancelled` if the workload is cancelled).
    - `lease_expired`: outcome `lost`, reason `"worker lost (no heartbeat)"`; `failures += 1`; `fence_worker = worker_id`; item → `failed`/`queued`/`cancelled` as above.
    - `fence_cleared`: `fence_worker = None`.
    - `superseded`: the named attempt's outcome `superseded` (item state unchanged).
    - `paused`/`resumed`: `paused` flag. `cancelled`: `phase = cancelled`, `cancelled_at`; every `queued` item → `cancelled` (running items keep running).
    - `retried`: each named item that is `failed` → `queued`, `failures = 0`, `unsaved_releases = 0`.
  - `busy_groups(state: WorkloadState) -> set[str]`: groups with a `running` item or an item whose `fence_worker` is set.
  - `claimable(state: WorkloadState, *, window_left_s: float | None, min_slice_s: float) -> Item | None`: `None` when `paused` or phase `cancelled`; else the first `queued` item in acceptance order whose group is not busy and which is not (no `has_checkpoint` and `window_left_s is not None and window_left_s < min_slice_s`).
  - `item_view` gains `attempts_used` (= `failures`), `history` (list of attempt dumps), `fenced` (bool); `status_view`'s `workers` stays `{"limit", "running": <items running>}` here (the controller adds real worker counts in Task 4).

- [ ] **Step 1: Write the failing tests** — table-style over event sequences, each starting from a workload with items `g1/p`, `g1/q`, `g2/p` (Plan 1 helpers `spec`, `fresh`, `apply_plan`):
  - `test_claim_then_accept` — after `claimed`+`accepted`: state `succeeded`, `accepted_attempt == 1`, `history[0].outcome == "accepted"`.
  - `test_group_busy_blocks_second_item_of_group` — claim `g1/p`; `claimable` returns `g2/p`, never `g1/q`; after `accepted`, `g1/q` is claimable.
  - `test_lease_expiry_fences_group_until_cleared` — claim `g1/p`, `lease_expired`: item `queued`, `failures == 1`, `fenced`; `claimable` skips both `g1` items until `fence_cleared`.
  - `test_failures_reach_max_attempts` — three `claimed`/`attempt_failed` rounds → `failed`, `last_reason` the third reason; `retried` → `queued`, `failures == 0`, history kept (3 attempts).
  - `test_unsaved_releases_fail_after_two_windows` — two `claimed`/`released(checkpointed=False)` → `failed` with the exact reason text; with a `checkpointed` event in between → stays `queued`, `has_checkpoint`.
  - `test_no_checkpoint_item_not_handed_out_short_window` — `claimable(..., window_left_s=100, min_slice_s=600)` skips an item without a checkpoint and returns one that has one.
  - `test_pause_and_cancel` — `paused` → `claimable` is `None`; `cancelled` → queued items `cancelled`, running item still `running`; its later `accepted` makes it `succeeded`; `progress` is `"cancelled"`.
  - `test_second_accept_raises` — `accepted` twice for the same item raises `ValueError`.
  - `test_snapshot_roundtrip_keeps_leases` — `WorkloadState.model_validate_json(state.model_dump_json())` equals the state with a lease out and a fence set.
- [ ] **Step 2: Run** `uv run pytest tests/test_workload_model_running.py -q` — fail.
- [ ] **Step 3: Implement** in `model.py`.
- [ ] **Step 4: Run** this file and Plan 1's `tests/test_workload_model.py`, mypy, ruff — clean.
- [ ] **Step 5: Commit** `feat(workload): leases, attempts and group fences in the model`.

---

### Task 2: The per-workload decision (pure)

**Files:** Create `src/lab/openshift/workload/decide.py`; Test `tests/test_workload_decide.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `LEASE_TTL_S = 120.0`; `RESTART_GRACE_S = 120.0`; `VERIFY_GRACE_S = 120.0`; `CANCEL_RUNNING_AFTER_S = 120.0`.
  - `class WorkerView(NamedTuple)`: `job_id: str`, `started: bool` (a segment has been created), `terminal: bool`, `gone: bool` (terminal and no active segment: its pods are confirmed gone or let go), `submitted_at: datetime`.
  - `class LeaseView(NamedTuple)`: `key: str`, `lease_id: str`, `worker_id: str`, `last_seen: datetime` (last heartbeat, or claim time, or the controller's start if later), `completion_claimed_at: datetime | None`.
  - `class WorkloadDecision(BaseModel)`: `start_workers: int`, `cancel_workers: list[str]`, `expire: list[str]` (lease ids), `verify: list[str]` (lease ids with a claimed completion to check now), `fail_unverified: list[str]` (lease ids whose completion stayed unverifiable past `VERIFY_GRACE_S`), `clear_fences: list[str]` (item keys), `waiting: str | None` (`"paused"`, `"worker_limit"`, `"group_busy"`, `"window_closed"`, or `None`).
  - `decide_workload(state: WorkloadState, now: datetime, *, workers: list[WorkerView], leases: list[LeaseView], started_at: datetime, window_open: bool) -> WorkloadDecision`.
  Rules:
  - **Target workers** = `0` when paused or phase cancelled or effective phase finished; else `min(spec.max_workers, running_items + free_groups_with_queued)` where `free_groups_with_queued` counts distinct groups that have a `queued` item and are not busy. `live = [w for w in workers if not w.terminal]`. `start_workers = max(0, target - len(live))`.
  - **Cancel**: when `target < len(live)`, cancel unstarted live workers (newest `submitted_at` first) down to the target; started ones are never cancelled for a lower target (they exit on their own when idle) **except** when the workload is cancelled: then every started live worker is cancelled once `now - state.cancelled_at >= CANCEL_RUNNING_AFTER_S` (they were told `stop` by heartbeat first).
  - **Expire**: a lease with no `completion_claimed_at` whose `last_seen` is older than `LEASE_TTL_S`, and only if `now >= started_at + RESTART_GRACE_S`.
  - **Verify**: every lease with `completion_claimed_at` set; `fail_unverified` for those whose `now - completion_claimed_at > VERIFY_GRACE_S` (the service tries verification first and only fails what still does not verify).
  - **Clear fences**: an item with `fence_worker` set whose worker is in `workers` with `gone=True`, or is absent from `workers` altogether (its record is gone).
  - **Waiting**: `"paused"` if paused; else when there are queued items but nothing claimable: `"group_busy"` if every queued item's group is busy, `"window_closed"` if not `window_open`, `"worker_limit"` if `len(live) >= spec.max_workers`; else `None`.

- [ ] **Step 1: Write the failing tests** — each builds a state with Task 1's events:
  - `test_target_counts_free_groups_not_items` — 10 queued items in one group + 1 in another, `max_workers=4` → `start_workers == 2`.
  - `test_limit_caps_workers` — 50 groups queued, `max_workers=3`, 1 live worker → `start_workers == 2`.
  - `test_pause_cancels_unstarted_only` — paused, workers `[unstarted A (newer), started B]` → `cancel_workers == ["A"]`, `waiting == "paused"`.
  - `test_cancelled_workload_stops_started_workers_after_grace` — cancelled at `now-60s` → started not cancelled; at `now-121s` → cancelled.
  - `test_no_expiry_during_restart_grace` — lease `last_seen` 500 s ago, `started_at = now - 60s` → `expire == []`; `started_at = now - 200s` → expired.
  - `test_completion_claimed_is_verified_not_expired` — a claimed completion 500 s old appears in `verify` and `fail_unverified`, never in `expire`.
  - `test_fence_cleared_only_when_worker_gone` — fenced item whose worker is `terminal` but not `gone` → not cleared; `gone` → cleared; worker missing → cleared.
  - `test_waiting_reasons` — group busy / window closed / limit each produce their reason.
- [ ] **Step 2–4:** run (fail), implement, run + mypy + ruff (clean).
- [ ] **Step 5: Commit** `feat(workload): pure per-workload decision (workers, leases, fences)`.

---

### Task 3: Results, tokens and the worker operations in the service

**Files:** Create `src/lab/openshift/workload/results.py`; Modify `src/lab/openshift/workload/service.py`, `src/lab/openshift/workload/routes.py`; Tests `tests/test_workload_results.py`, `tests/test_workload_service_running.py`

**Interfaces:**
- Consumes: Tasks 1–2; Plan 1's `WorkloadService`, `routes.handle`.
- Produces:
  - `results.py`: `item_dir_name(key: str) -> str` (`f"{sha256_hex(key.encode())[:16]}-{sanitised}"`, sanitised = key with every char outside `[A-Za-z0-9._-]` → `_`, cut to 80); `group_dir_name(group: str) -> str` (same scheme); `attempt_dir(wdir: Path, key: str, n: int) -> Path` = `wdir/"items"/item_dir_name(key)/"attempts"/str(n)`; `STAGING = "staging"`, `COMMITTED = "committed"`, `RESULT_JSON = "result.json"`; `class Verdict(NamedTuple)`: `ok: bool`, `visible: bool`, `reason: str | None`; `verify_committed(adir: Path, checksums: dict[str, str]) -> Verdict` — `committed/` missing → `Verdict(False, False, "not visible yet")`; `result.json` must list exactly `checksums`' names with equal sha256 and every file must hash to it → `Verdict(True, True, None)`; any mismatch → `Verdict(False, True, "<what differs>")`. `commit_staging(adir: Path) -> dict[str, str]` (used by the SDK's tests and the SDK — duplicate its ~20 lines into `lab/workload.py` since the SDK cannot import this module; a test pins that both produce the same layout).
  - `WorkloadService.__init__` gains `started_at: datetime | None = None` (default `now()`), `window: Callable[[], tuple[bool, float | None, float]] = lambda: (True, None, 0.0)` (`(window_open, window_left_s, min_slice_s)`), `data_mount: str = "/lab-data"`.
  - Tokens: `worker_token(wid: str) -> str` (secret at `root/workloads/.worker-secret`, created once with `secrets.token_hex(32)`, mode 0o600 — only the controller reads it; the derived token is written on create, and on load for workloads that lack it, to `workloads/<wid>/worker.token` with mode 0o644, since job pods may run under a different UID than the controller and the volume is mounted only in this namespace); `check_worker(wid: str, token: str, worker_id: str) -> None` (403 unless `hmac.compare_digest(token, worker_token(wid))`; 403 unless `worker_id` is registered as a live worker of `wid` via `register_worker`).
  - `register_worker(wid: str, job_id: str) -> None` / `forget_worker(wid: str, job_id: str) -> None` (in memory; the controller calls them; rebuilt from job specs on start by the controller).
  - Worker operations (each validates the lease belongs to `worker_id` and is the item's open lease, else 409 `"lease is not yours or no longer open"`):
    - `claim(wid, worker_id, *, wait_s: float = 30.0) -> dict[str, Any]` → `{"item": None, "stop": bool, "reason": str | None}` or `{"item": {"key", "group", "param_id", "params", "attempt", "lease_id", "lease_ttl_s", "heartbeat_s", "group_dir", "checkpoint_dir", "has_checkpoint", "attempt_dir"}, "stop": False}` (dirs relative to the volume root). Holds the per-workload `threading.Condition` up to `wait_s` while nothing is claimable and the workload is open/sealed and unpaused; `stop: true` when paused/cancelled/finished. Enforces `max_workers` (409 if granting would put more leases out than `max_workers`; amended by ruling P2-R13: a `completion_claimed` lease does not count). Emits `claimed` (`from_checkpoint = has_checkpoint`), creates the attempt's `staging/` dir and the group dir.
    - `heartbeat(wid, worker_id, lease_id) -> dict[str, Any]` → `{"action": "continue" | "stop", "lease_ttl_s": ...}` (`stop` when paused or cancelled); records `last_seen` in memory.
    - `checkpoint(wid, worker_id, lease_id) -> dict[str, Any]` → emits `checkpointed`.
    - `release(wid, worker_id, lease_id, *, checkpointed: bool) -> dict[str, Any]` → emits `released`; notifies the condition.
    - `complete(wid, worker_id, lease_id, checksums: dict[str, str]) -> dict[str, Any]` → emits `completion_claimed`, then tries `verify_committed` immediately: ok → `accepted` (or `superseded` when the item already has an accepted attempt); visible-but-wrong → `attempt_failed` with the reason; not visible → left for the tick. Returns `{"accepted": bool, "pending": bool}`.
    - `fail(wid, worker_id, lease_id, reason: str) -> dict[str, Any]` → `attempt_failed` with `reason` cut to 500 chars and passed through `lab.events.sanitize.mask_text`.
  - Operator operations: `pause(wid)`, `resume(wid)`, `cancel(wid)`, `retry(wid, keys: list[str] | None)` (None = every failed item; an unknown or non-failed key → 400 naming it) — each idempotent, returning `{"workload_id", ...,"already": bool}`.
  - `tick(wid: str, now: datetime, workers: list[WorkerView]) -> WorkloadDecision` — builds `LeaseView`s (last_seen = max(claim time, last heartbeat, `started_at`)), calls `decide_workload` with `window_open` from `self.window()`, then **applies** `expire` (emit `lease_expired`), `verify` (re-run verification: ok → `accepted`/`superseded`), `fail_unverified` (still not ok → `attempt_failed` `"result not found or invalid after 120s: <reason>"`), `clear_fences` (emit `fence_cleared`), and returns the decision (the controller acts on `start_workers`/`cancel_workers`). **A lease expiry first checks the attempt dir:** a committed result that verifies against its own `result.json` is accepted instead of expired (the wrote-but-did-not-acknowledge case); the item's group is still fenced until its worker is gone (emit `lease_expired`-free path: `accepted` then set the fence via a `fence_set` event — add `fence_set` (`key`, `worker_id`) to Task 1's kinds in this task's commit, with a model test).
  - Routes (Task 4 of Plan 1's `routes.handle`): worker routes `POST /v1/workloads/<wid>/{claim,heartbeat,checkpoint,release,complete,fail}` authenticated by header `X-Lab-Worker-Token` **instead of** the admin token (the server's `_dispatch` must let these six paths through to `routes.handle` without the admin check, and `routes.handle` calls `check_worker`); operator routes `POST /v1/workloads/<wid>/{pause,resume,cancel,retry}` (admin token; retry body `{"keys": [...] | null}`). The admin token on a worker route → 403 (it is not a worker token).

- [ ] **Step 1: Write the failing tests:**
  - `test_results.py`: commit/verify round trip; a truncated file → not ok with the file named; missing `committed/` → `visible=False`; extra file not in checksums → not ok; `item_dir_name` is stable, unique for `a/b` vs `a_b`, and path-safe for `../x`.
  - `test_workload_service_running.py` (service on `tmp_path`, items over 3 groups, a fake window callable, `now` injectable):
    - `test_claim_is_group_exclusive_and_limit_bound` — `max_workers=2`: two claims from two workers get items from different groups; a third claim → 409 (limit).
    - `test_long_poll_wakes_on_append` — a claim with `wait_s=5` in a thread returns the item appended 0.2 s later, well before 5 s.
    - `test_complete_accepts_once_and_supersedes_late_duplicate` — complete → accepted; a stale second attempt's complete (made by forcing an expiry then a new claim) → `superseded`, manifest names the first attempt.
    - `test_killed_after_commit_before_ack_is_accepted_at_expiry` — claim, commit files into the attempt dir (using `commit_staging`), no `complete`; advance time past lease TTL and restart grace; `tick` with the worker listed `terminal=False` → item `succeeded`, group still fenced; `tick` with worker `gone=True` → fence cleared.
    - `test_not_visible_then_visible_within_grace` — `complete` before files exist → pending; files appear; next `tick` accepts. Another item whose files never appear → after 121 s `tick` fails the attempt with the "result not found" reason.
    - `test_restart_keeps_leases_and_grace` — claim; new service on the same root with `started_at=now`; `tick` at `now+60s` expires nothing; at `now+130s` the silent lease expires.
    - `test_worker_token_scoping` — a token for workload A is refused (403) on workload B; an unregistered `worker_id` is refused; the admin path never accepts a worker token (routes test).
    - `test_cancel_preserves_results_and_accepts_late_result` — one succeeded, one running, one queued; `cancel` → queued `cancelled`; the running one's `complete` → `succeeded`; manifest still lists the first result.
    - `test_retry_selected_and_all_failed` — two failed items; `retry(["k1"])` requeues only k1; `retry(None)` the rest; `retry(["k-succeeded"])` → 400.
- [ ] **Step 2–4:** run (fail), implement, run these + all `tests/test_workload_*.py` + mypy + ruff (clean).
- [ ] **Step 5: Commit** `feat(workload): worker leases, verified results, tokens and operator controls`.

---

### Task 4: The controller runs workloads

**Files:** Modify `src/lab/openshift/objects.py`, `src/lab/openshift/controller.py`, the controller entry point that builds `WorkloadService` (Plan 1 Task 4); Test `tests/test_workload_controller.py`

**Interfaces:**
- Consumes: Task 3's `WorkloadService.tick/register_worker/forget_worker/worker_token`; existing `Controller`, `VolumeStore.put_bundle_stream/put_spec`, `segment_job`, `tests/fakes/fake_kube.py`.
- Produces:
  - `OcpJobSpec.workload_id: str | None = None`. `SPEC_ENV_LAB` gains `LAB_WORKLOAD_ID`, `LAB_WORKER_ID`, `LAB_CONTROLLER_URL`, `LAB_WORKER_TOKEN_FILE` (only the controller sets them; a laptop spec carrying them is still refused because the laptop path builds `env` itself and the submit route rejects a spec with `workload_id` set — add that 400 to the jobs `PUT .../spec` route).
  - `Controller.__init__` gains `workloads: WorkloadService | None = None`.
  - In `Controller._tick`, after `_read_ca_bundle` and **before** the close-time pass, `self._workload_pass(sched, t)` when `workloads` is set and the schedule and cancel list were read (`decides`): for each loaded workload: collect its worker jobs (`spec.workload_id == wid`, from `store.job_ids()`/records read this tick — read worker records with `store.record`/`store.spec`, they are few), map each to a `WorkerView` (`started = rec.segments > 0`, `terminal = rec.state in TERMINAL`, `gone = terminal and rec.active_job is None`), call `workloads.tick(wid, now, views)`, then **create** `start_workers` worker jobs (new job id drawn like the laptop's, unique against `store.job_ids()`; bundle hard-linked from `workloads/<wid>/code.tar.gz` (fall back to a copy); `OcpJobSpec(job_id, project, runs_dir_hash, command, gpu, cpus, memory, timeout_s=None, expires_at=now + 7 days, mounts, secret_env, submitted_at=now, lab_version=lab.__version__, workload_id=wid, env={"LAB_WORKLOAD_ID": wid, "LAB_WORKER_ID": job_id, "LAB_CONTROLLER_URL": f"http://lab-controller.{settings.namespace}.svc:{CONTROLLER_PORT}", "LAB_WORKER_TOKEN_FILE": f"{DATA_MOUNT}/workloads/{wid}/worker.token", "LAB_SEED": "0", "LAB_RUN_ID": job_id})`, `store.put_spec`, `workloads.register_worker`), and **cancel** `cancel_workers` by adding them to this tick's cancel set (`t.cancel`), so the existing decide path stops and finishes them. Not during `stops_due` (no creates at or after `close - grace`).
  - Worker jobs never resume: in `_decide_and_apply`, a worker job (`spec.workload_id` set) that is `paused` gets `Finish(job_id, JobState.succeeded, "worker ended (window closed)")` instead of being a start candidate — implement by mapping it before `decide()` (a worker that ended for any non-terminal reason is finished).
  - `register_worker` is called for every non-terminal worker job found at controller start (rebuild) and `forget_worker` when one becomes terminal.
  - `/healthz` and workload status gain real worker counts: `status_view`'s `workers` becomes `{"limit", "running": <started live workers>, "starting": <unstarted live workers>}` via a `workers_reader` the controller hands the service (`Callable[[str], dict[str, int]]`).

- [ ] **Step 1: Write the failing tests** with the existing fake kube and a real `VolumeStore` + `WorkloadService` on `tmp_path`, an always-open schedule (`00:00-24:00`, `gpu_caps={"CPU": 0}` irrelevant for CPU) — follow the setup helpers in `tests/test_openshift_controller.py`:
  - `test_tick_starts_workers_up_to_limit_and_free_groups` — workload `max_workers=3`, items in 2 groups → after one tick 2 worker job dirs exist with `spec.workload_id`, and segment Jobs were created for them in the fake kube; their pod env carries the four `LAB_*` names and no admin token.
  - `test_paused_workload_cancels_queued_workers` — pause before the worker jobs start (window closed) → next tick their records are `cancelled`.
  - `test_worker_segment_end_finishes_worker` — a worker's segment record `paused` → its job is terminal `succeeded` with reason "worker ended (window closed)", never restarted; the workload then gets a fresh worker if items remain.
  - `test_lost_worker_lease_expires_and_group_freed_after_release` — worker claims, its pod vanishes (fake kube marks the Job failed, no record), ticks advance past grace and TTL: the item is requeued, its group fenced until the worker job's release is confirmed, then a new worker gets the item.
  - `test_laptop_spec_with_workload_id_is_refused` — `PUT /v1/jobs/<id>/spec` with `workload_id` → 400 (server test).
  - Existing `tests/test_openshift_controller.py`, `tests/test_openshift_decide.py`, `tests/test_openshift_sim.py` pass unchanged.
- [ ] **Step 2–4:** run (fail), implement, run + the existing OpenShift suites + mypy + ruff (clean).
- [ ] **Step 5: Commit** `feat(workload): the controller starts, stops and finishes worker jobs per workload`.

---

### Task 5: The worker SDK `lab.workload`

**Files:** Create `src/lab/workload.py`; Test `tests/test_workload_sdk.py`

**Interfaces:**
- Consumes: Task 3's worker routes (HTTP JSON), env `LAB_CONTROLLER_URL`, `LAB_WORKLOAD_ID`, `LAB_WORKER_ID`, `LAB_WORKER_TOKEN_FILE`, `LAB_DATA` (the volume root in the pod; default `/lab-data`), `LAB_STOP_FILE` (via `lab.experiment.stop_requested`).
- Produces:
  - `IDLE_EXIT_S = 300.0` (env `LAB_WORKLOAD_IDLE_S` overrides); `SELF_FENCE_EXIT_CODE = 70`.
  - `class WorkloadUnavailable(RuntimeError)`.
  - `class Item`: properties `key`, `group`, `param_id`, `params: dict[str, Any]`, `attempt: int`, `group_dir: Path`, `checkpoint_dir: Path` (a staging dir; `save_checkpoint()` commits it), `has_checkpoint: bool`, `checkpoint_path: Path` (the committed checkpoint, read-only use), `output_dir: Path` (the attempt's `staging/`); methods `stop_requested() -> bool` (heartbeat said stop, or `lab.experiment.stop_requested()`), `save_checkpoint() -> None` (fsync files; rename `checkpoint.staging` over `checkpoint` keeping the previous until the rename; then `POST checkpoint`), `release() -> None`, `commit() -> dict[str, str]` (fsync files, write `result.json`, rename `staging` → `committed`; returns checksums), `ack(checksums: dict[str, str]) -> None` (`POST complete`), `complete() -> None` (= `ack(commit())`), `fail(reason: str) -> None`; context manager: `__exit__` with an exception → `fail(f"{type(e).__name__}: {e}")` and **suppress** it (the loop continues); without an exception and the item unresolved → `fail("the worker ended the item without complete() or release()")`.
  - `items(*, idle_exit_s: float | None = None) -> Iterator[Item]` — claims one item at a time (long-poll), starts one daemon heartbeat thread per item (every `heartbeat_s` from the claim), yields it; before the next claim, an unresolved previous item is failed as above; stops when the controller answers `stop: true`, when `lab.experiment.stop_requested()`, or after `idle_exit_s` with nothing to claim.
  - HTTP: `urllib.request` with header `X-Lab-Worker-Token`; every call retried with backoff (0.5 s doubling, cap 10 s) on connection errors and 5xx for up to `lease_ttl_s`; 4xx raise `WorkloadUnavailable` with the server's message.
  - **Self-fence:** the heartbeat thread tracks the last successful heartbeat; once `lease_ttl_s` passes without one it writes one line to stderr and calls `os._exit(SELF_FENCE_EXIT_CODE)`.
- [ ] **Step 1: Write the failing tests** against a real controller HTTP server on an ephemeral port (Plan 1's route rig + Task 3's service), with the SDK's env pointed at it and `LAB_DATA` at the service root:
  - `test_loop_processes_items_and_results_are_accepted` — append 6 items over 3 groups; run `for item in items(idle_exit_s=1): with item: (item.output_dir / "r.txt").write_text(str(item.params["k"])); item.complete()` → all 6 `succeeded`, each `result.json` lists `r.txt`.
  - `test_exception_in_body_fails_item_and_loop_continues` — the body raises for one key → that item's attempt `failed` with the exception text, the others succeed.
  - `test_stop_answer_ends_loop_and_release_keeps_checkpoint` — pause the workload mid-loop: `stop_requested()` turns true via heartbeat; the body saves a checkpoint and calls `release()`; the item is `queued` with `has_checkpoint`; the loop ends.
  - `test_commit_then_die_is_accepted` — run `commit()` only, then stop the SDK (simulate death: stop the heartbeat thread by a test hook `item._stop_heartbeat()`), advance the service clock past TTL + grace, `tick` → `succeeded`.
  - `test_self_fence_exits_after_ttl_without_heartbeat` — monkeypatch `os._exit` to record the code; shut the server down mid-item with `lease_ttl_s=1` → `_exit(70)` recorded within ~2 s.
  - `test_sdk_imports_only_stdlib_and_experiment` — parse `src/lab/workload.py`'s imports with `ast`: every module is stdlib (`sys.stdlib_module_names`), `lab.experiment` or `__future__`.
  - `test_commit_layout_matches_results_module` — `commit()` output verifies with `results.verify_committed`.
- [ ] **Step 2–4:** run (fail), implement, run + mypy + ruff (clean).
- [ ] **Step 5: Commit** `feat(workload): the worker SDK (lab.workload)`.

---

### Task 6: Operator controls and results on the laptop

**Files:** Modify `src/lab/openshift/client.py`, `src/lab/workloads.py`, `src/lab/cli.py`, `src/lab/mcp_server.py`, `tests/test_cli_mcp_parity.py`; Create `docs/guides/workloads.md`; Modify `CHANGELOG.md`, `docs/guides/openshift-backend.md` (a pointer), `src/lab/_scaffold` skill text if it lists commands (grep `lab queue` in `src/lab/_scaffold` and mirror); Test `tests/test_workload_cli_ops.py`

**Interfaces:**
- Produces: `ControllerClient.workload_pause/resume/cancel(wid) -> dict`, `workload_retry(wid, keys: list[str] | None) -> dict`, `workload_file(wid, rel_path: str, dest: Path) -> None` (a new admin route `GET /v1/workloads/<wid>/files/<rel>` confined to `items/*/attempts/*/committed/` of **accepted** attempts — 404 otherwise; add it in this task with a confinement test). `Workloads.pause/resume/cancel/retry(...)`, `Workloads.results(wid, *, to: Path | None = None, limit: int | None = None, cursor: str | None = None) -> dict` (`{"results": [{"key", "group", "param_id", "params", "attempt", "files": {name: sha256}}], "next_cursor"}` from the manifest's succeeded items; with `to`, downloads each accepted file to `to/<group>/<param_id>/<name>` and verifies its sha256, refusing (LabError) on a mismatch). CLI `lab workload pause|resume|cancel WORKLOAD_ID`, `retry WORKLOAD_ID [--items KEY ...]`, `results WORKLOAD_ID [--to DIR] [--limit N] [--cursor C]`; MCP `workload_pause/resume/cancel/retry/results`; parity pairs; `_READ_ONLY_ACTIONS` gains `"workload results"`.
  - `manifest_view` items gain `result` (`{"attempt", "files"}` for succeeded items, else `None`) — done in Task 3 if natural, else here.
- [ ] **Step 1: Write the failing tests** (Plan 1's fake-client pattern): pause/resume/cancel/retry round trips through the CLI emit JSON; `results --to` writes files and a corrupted download (fake returns wrong bytes) exits 1 naming the file; the files route refuses `../`, a non-accepted attempt, and anything outside `committed/` (404).
- [ ] **Step 2–4:** run (fail), implement, full suite + `-m packaging` + mypy + ruff (clean).
- [ ] **Step 5: Write `docs/guides/workloads.md`** — what a workload is; create/append/seal/wait; the append file format; the SDK loop with `with item:`; checkpoints per item; **"what the lab does not undo: a job's writes to its group folder"**; one job per group; pause/resume/cancel/retry; results and manifest; windows and GPU caps; the worker token; the per-worker workspace cost; limits (a controller restart's 120 s lease grace). Link it from `docs/guides/openshift-backend.md`. CHANGELOG entry extended.
- [ ] **Step 6: Commit** `feat(workload): pause/resume/cancel/retry and results on the laptop; guide`.
