# Workloads, Plan 3: the acceptance harness — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The requesting team's acceptance test, runnable two ways: in-process at full size (2,000
groups × 1,000 records) in CI with real worker processes, and live on an OpenShift cluster —
reporting missing items, duplicate accepted results, wrong values, concurrency-limit violations
and same-group overlaps (each must be 0), plus peak memory, queue latency, processing rate and
recovery time.

**Architecture:** A fixture entrypoint (`experiments/example_workload.py`) runs the SDK loop;
its group data is derived deterministically from the group ID and written by the group's first
job into its group folder. An independent oracle (`scripts/acceptance/oracle.py`) computes
every expected value from the group ID and `k` alone and audits the ledger. In-process, a
`ProcessKube` (a `FakeKube` whose worker Jobs start real subprocesses with the Job's env, pointed
at the controller's HTTP server on localhost) runs the real controller, service and SDK. Live,
a runner drives a cluster through `lab` with the stress runner's safety rules.

**Tech Stack:** Python 3.12 stdlib, pytest, the lab package; kubectl for the live runner.

**Spec:** `docs/superpowers/specs/2026-12-07-openshift-workloads-design.md` (*Acceptance test*)
**Builds on:** Plans 1 and 2 (all tasks merged).

## Global Constraints

- `ruff check` (100) and `mypy --strict src/lab` pass; **never `ruff format`**. Tests never touch
  real infrastructure; the live runner is a script, never collected by pytest.
- The oracle must not import the fixture or any `lab.openshift.workload` code: it re-derives
  values from the documented formula and reads `ledger.jsonl` as plain JSON lines.
- Group data formula (the fixture and the oracle each implement it): record `i` of group `g`
  (`i` in `0..999`) is `int.from_bytes(hashlib.sha256(f"{g}:{i}".encode()).digest()[:4], "big") % 1000`;
  an item's value is `sum(x * k for x in records)`.
- Faults are parameters, applied only on attempt 1: `{"k": K, "fault": "die_mid"}` exits the
  process (`os._exit(9)`) mid-computation; `{"k": K, "fault": "die_after_commit"}` calls
  `item.commit()` then `os._exit(9)` before `ack`. Their expected value is still `sum(x * K)`.
- Live runner safety (copied from `scripts/stress/ocp_stress.py`): `--context` required and
  passed to every kubectl/lab call; a busy namespace is refused; the schedule is changed only
  with `--manage-schedule`, backed up first and restored on every exit; no token is printed or
  written; outputs are scrubbed of context/host names.

## Review Focus

1. **The die-after-commit item** must end `succeeded` with exactly one accepted attempt and the
   right value, and its group must not run a second job before the dead worker is gone. Pinned in
   Task 3's assertions.
2. **The replayed append and the lost-ack append** must add nothing (receipts `replayed: true`,
   item count unchanged). Pinned in Task 3.
3. **The client restart** (a new `Lab`/`Workloads` built from the workload ID alone, no pointer)
   must read the same status. Pinned in Task 3.
4. **Concurrency:** the oracle's ledger audit must count leases out at once ≤ `max_workers` (a lease
   stops counting at `completion_claimed`, ruling P2-R13; activity on it after that is flagged) and
   zero same-group overlaps, computed from `claimed` and the attempt-ending events
   (`accepted`/`released`/`attempt_failed`/`lease_expired`/`superseded`). Pinned in Task 1.
5. **A fixture crash that is not a planned fault** must show up as a failed item with its
   reason, not hang the run: the scenario has a wall-clock budget and fails with the stuck items
   named. Pinned in Task 3.

---

### Task 1: The fixture and the independent oracle

**Files:** Create `experiments/example_workload.py`, `scripts/acceptance/__init__.py` (empty), `scripts/acceptance/oracle.py`; Test `tests/test_workload_oracle.py`

**Interfaces:**
- `experiments/example_workload.py`: the SDK loop from the guide (`for item in items(): with item: ...`), group data written once per group into `item.group_dir / "data.json"` via a temp file + `os.replace`, the value written to `item.output_dir / "value.json"` as `{"group", "param_id", "k", "value"}`, faults as in Global Constraints. Also honours `LAB_FIXTURE_ITEM_SLEEP_S` (float, default 0) slept per item so work stays in flight.
- `scripts/acceptance/oracle.py`:
  - `records(group: str) -> list[int]`; `expected_value(group: str, k: int) -> int`.
  - `class Audit(NamedTuple)`: `max_leases_out: int`, `same_group_overlaps: int`, `duplicate_accepts: int`, `accepted: dict[str, int]` (key → accepted attempt), `queue_latency_s: list[float]` (`appended` event time → item's first `claimed`), `recovery_s: list[float]` (for each `lease_expired`: claim time of the lost attempt → the next `accepted` of that item).
  - `audit_ledger(path: Path) -> Audit` — reads JSON lines; tolerates a torn last line.
  - `compare(manifest: dict[str, Any], expected: dict[str, int], read_value: Callable[[str, dict[str, Any]], int | None]) -> dict[str, Any]` → `{"missing": [...], "unexpected": [...], "wrong_values": [...], "not_succeeded": [...], "counts": {...}}`; `expected` maps item key → value.
- [ ] **Step 1: Failing tests:** `records("g1")` has 1,000 ints in `0..999` and is stable (pin the first three values); `audit_ledger` on a hand-written ledger with two overlapping leases of one group → `same_group_overlaps == 1`, three leases out at once → `max_leases_out == 3`, two `accepted` for one key → `duplicate_accepts == 1`; `compare` reports a missing key, a wrong value and an unexpected key; an `ast` check that `oracle.py` imports neither `lab` nor `experiments`.
- [ ] **Step 2–4:** run (fail), implement, run + ruff (scripts and experiments are outside the mypy gate; keep them typed anyway).
- [ ] **Step 5: Commit** `test(workload): acceptance fixture and independent oracle`.

---

### Task 2: `ProcessKube` — real worker processes against the real controller

**Files:** Create `tests/fakes/workload_world.py`; Test `tests/test_workload_world.py`

**Interfaces:**
- `class ProcessKube(FakeKube)`: on `create_job(manifest)` for a Job whose spec has `workload_id` (read `<root>/jobs/<job_id>/spec.json` via the job-id label), it starts `subprocess.Popen([sys.executable, <repo>/experiments/example_workload.py], env=...)` with the container's env from the manifest, `LAB_CONTROLLER_URL` rewritten to the local server, `LAB_WORKER_TOKEN_FILE` and `LAB_DATA` rewritten from `/lab-data` to the temp volume root, `LAB_STOP_FILE` set to `<job dir>/.stop-s<N>`, and `PYTHONPATH` = the repo's `src`; marks the Job `running`; a reaper thread, on exit, appends the segment record the wrapper writes (`record_segment` from `ocp_world`, outcome `finished` with the exit code) and sets the Job's phase (`succeeded` for 0, else `failed`). `delete_job` sends SIGTERM, then SIGKILL after 5 s. `kill_worker(job_id: str) -> None` SIGKILLs the process and drops its record (an abrupt pod loss). `peak_rss_kib() -> int` from `resource.getrusage(RUSAGE_CHILDREN)`.
- `class WorkloadWorld`: `__init__(self, root: Path, *, lease_ttl_s: float = 3.0, tick_s: float = 0.5)` builds a `VolumeStore`, `WorkloadService`, `ProcessKube`, `Controller` (all-day schedule `00:00-24:00`, caps `CPU=0`) and the HTTP server on `127.0.0.1:0`; monkeypatch-free: the decide constants are passed in or set on the module by the world (document which); `start()` runs a tick thread (`now = datetime.now(UTC)`), `stop()` stops ticks, kills workers, shuts the server. `client()` returns an object implementing `ControllerClient`'s `workload_*` methods over HTTP to the local server (use `urllib`, the admin token).
- [ ] **Step 1: Failing test:** a small world (`max_workers=2`, 6 groups × `k=1`) completes within 60 s; every item `succeeded`; values match the oracle; workers exit after idle (`LAB_WORKLOAD_IDLE_S=2`) and no subprocess is left.
- [ ] **Step 2–4:** run (fail), implement, run + ruff + mypy for any `src` change (none expected).
- [ ] **Step 5: Commit** `test(workload): ProcessKube world -- real workers against the real controller`.

---

### Task 3: The acceptance scenario, in-process at full size

**Files:** Create `tests/test_workload_acceptance.py` (marker `acceptance`, registered in `pyproject.toml`'s pytest markers; also run by default in CI only if it finishes under 10 minutes on the developer machine — record the measured time in the commit message; if slower, keep it opt-in with `-m acceptance` and run a 200-group variant by default); Create `scripts/acceptance/report.py` (renders the scenario's JSON result to markdown).

**Interfaces:** the scenario writes `<tmp>/acceptance.json` with `{"counts": {"missing", "duplicate_accepts", "wrong_values", "limit_violations", "same_group_overlaps"}, "peak_rss_kib": {"controller_process", "workers"}, "queue_latency_s": {"p50", "p95", "max"}, "items_per_s", "recovery_s": [...], "wall_s"}`.

Steps of the scenario (the requesting team's five):
1. `max_workers=4`; append 2,000 groups × `p1 = {"k": 1}` (one append, request `load-1`); `LAB_FIXTURE_ITEM_SLEEP_S=0.002`.
2. While items run: append 100 new groups × `p1` (request `add-groups`), and `p2 = {"k": 2}` for groups `g0000..g0199` (request `add-p2`); send `add-p2` again (expect `replayed`); send `add-groups` with the HTTP connection dropped before the response is read (a raw socket that closes after sending), then resend (expect `replayed`, item count unchanged). Include one `die_mid` and one `die_after_commit` parameter (`p3m = {"k": 3, "fault": "die_mid"}` on `g0300`, `p3c = {"k": 3, "fault": "die_after_commit"}` on `g0301`).
3. Kill one worker mid-item with `kill_worker` (the first worker seen running after step 2), and let the two faults fire; drop the client and build a fresh one from the workload ID only.
4. Wait for `caught_up`; append `final` (10 new groups × `p1`); `seal`; wait for `finished` (budget: 15 minutes; on expiry, fail naming the unresolved items).
5. Oracle: expected keys and values; `compare` with the manifest (values read from each accepted attempt's `value.json`); `audit_ledger`. Assert `missing == unexpected == wrong_values == []`, `duplicate_accepts == 0`, `max_leases_out <= 4`, `same_group_overlaps == 0`; write `acceptance.json`; print the markdown report.
- [ ] **Step 1: Write the test.** **Step 2:** run it; fix only *harness* problems here — a product defect it finds is reported as BLOCKED/DONE_WITH_CONCERNS with the failing evidence, never patched inside this task. **Step 3: Commit** `test(workload): the team's acceptance test, in-process at full size`.

---

### Task 4: The live runner

**Files:** Create `scripts/acceptance/workload_acceptance.py`

**Interfaces:** `uv run python scripts/acceptance/workload_acceptance.py --context CTX --out DIR [--manage-schedule] [--groups 2000] [--max-workers 2] [--kill-pods 1]`. It builds a scratch project under `DIR/project` locked to a wheel built from this checkout (as the stress runner does), copies the fixture, deploys the controller with `lab openshift setup --lab-wheel <wheel>` when the running controller's `lab_version` differs (asks nothing: refuses with exit 3 unless `--deploy` is given), sets an all-day window with `--manage-schedule` (backup + restore), runs the five steps through `lab workload ...` (subprocess, JSON stdout), kills worker pods with `kubectl delete pod --grace-period=0 --force`, reads the ledger through `kubectl exec <controller pod> -- cat <root>/workloads/<wid>/ledger.jsonl`, runs the oracle, writes `DIR/acceptance.json` and `DIR/report.md`. Exit codes as the stress runner's (0 pass, 1 fail, 2 usage, 3 refused, 4 restore unconfirmed, 130 interrupted).
- [ ] **Step 1:** implement; `--dry-run` prints the plan of actions without touching the cluster; a unit test runs `--dry-run` and `--help` only.
- [ ] **Step 2: Commit** `feat(acceptance): live runner for the workload acceptance test`.

### Task 5 (controller-run, not a subagent task): run it live and write the results

Run Task 4 on the sandbox (`--context ocp`, CPU, `--max-workers 2`, 3-CPU quota) and, if
time allows, a GPU smoke on the `gcp-gpu` stand-in (stopped again afterwards). Write
`docs/superpowers/stress/2026-12-workloads-acceptance.md` with both runs' numbers and every
finding.
