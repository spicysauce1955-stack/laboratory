# OpenShift GPU Backend with Daily Windows Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `lab submit --backend openshift --accelerators H100:N` runs a job on an internal OpenShift cluster only inside the researcher's daily GPU windows. At window close the job saves its progress and stops, and it resumes at the next window, all enforced in-cluster.

**Architecture:** The laptop uploads a code bundle and a job spec to a small **controller** (a 1-replica Deployment in the namespace, reached through the API server's service proxy). The controller owns every Kubernetes object that runs code. Each run segment is its own `batch/v1` Job, created only inside a window, under a per-model GPU cap. Each segment Job carries `activeDeadlineSeconds` that ends it at `close − grace`. A stdlib-only **pod wrapper** runs the entrypoint, asks it to save via a stop file, and records the segment's outcome on a shared ReadWriteMany volume. The laptop's `OpenShiftBackend` reads state, logs, metrics and files back through the controller.

**Tech Stack:** Python 3.12, `kubernetes` Python client (new `openshift` extra), stdlib `http.server` for the controller API, pydantic v2, typer/FastMCP (existing), pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-openshift-gpu-windows-design.md`

## Decisions this plan makes (within what the spec left to the builder)

- **One Kubernetes Job per segment, created by the controller.** The laptop never creates Jobs. A job submitted outside a window simply has no Job until one opens. This is the spec's "created suspended" behaviour without a suspended object.
- **The three window-close layers become:**
  1. The controller deletes the segment Job (foreground) at `close − grace`.
  2. The wrapper starts the stop itself at `close − grace`, kills the entrypoint at `close − 10s` and exits 75. `backoffLimit: 0` means no replacement pod.
  3. Every segment Job is *created* with `activeDeadlineSeconds = (close − grace) − now`.

  Layer 3 needs no field mutation, so the spec's "is it mutable" check is moot.
- **Cancel goes through the Kubernetes API, not the controller.** The cancel adds the job id to ConfigMap `lab-cancel` and deletes the job's Jobs directly. A cancel therefore works with the controller down, and a cancelled job can never be restarted later.
- **Doctor is spelled `lab doctor --cloud openshift`**, the way doctor already accepts `local`, rather than adding a `--backend` flag to doctor.
- **GPU cap admission is strict oldest-first per model, with no backfill**, so a large job is never starved by smaller ones.
- **The project venv lives at `jobs/<id>/venv` on the shared volume** and is reused on every resume. The uv cache lives at `/lab-data/uv-cache`.
- **The controller pod installs the lab at start:** `uv tool install "$LAB_OCP_LAB_SPEC"` into `/lab-data/tools`. Job pods run the wrapper from ConfigMap `lab-wrapper` with the image's own Python.

## Global Constraints

- Gates: `uv run ruff check` (line length 100) and `uv run mypy --strict src/lab` must pass. **Never run `ruff format`.**
- CLI and MCP are thin shells over `lab.core.Lab`. `tests/test_cli_mcp_parity.py` must pass; CLI-only commands go on `CLI_ONLY_COMMANDS` with a reason.
- Tests never touch real infrastructure. Anything that talks to a real cluster is marked `live_cloud`. Use real-shaped job ids (`YYYYMMDD-HHMMSS-xxxxxx`).
- stdout carries only JSON; diagnostics go to stderr.
- `kubernetes` is imported **lazily**, only inside `lab/openshift/kube.py` and `lab/openshift/client.py` function bodies. Every other module imports without the extra.
- `src/lab/openshift/wrapper.py` imports **only the standard library** (it runs before the project env exists).
- Secrets never reach a manifest, a log or a bundle (FR-J1). That covers the controller token, `--secret-env` values and `.env`.
- Defaults pinned by the spec:
  - grace **600 s**
  - minimum useful slice **grace + 600 s**
  - controller loop **30 s**
  - `--expires` default **7d**
  - runaway guard **2** pauses without any save
  - checkpoint TTL **7 days** (`LAB_OCP_CHECKPOINT_TTL_DAYS`)
  - volume default **200Gi**
- The GPU cap is **required**: `window set` refuses without `--gpus`, and a model with no cap gets 0.
- `JobState.paused` is new and non-terminal. This is a MINOR release (0.14.0): update `docs/COMPATIBILITY.md` and `CHANGELOG.md`.
- An unrecognised GPU-release outcome reads as `unknown`, never as `confirmed`.
- Settings (all optional, read from env / `.env`):

  | Variable | Default |
  |---|---|
  | `LAB_OCP_CONTEXT` | current kubeconfig context |
  | `LAB_OCP_NAMESPACE` | the context's namespace |
  | `LAB_OCP_IMAGE` | `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`, pinned to a digest in Task 0 |
  | `LAB_OCP_LAB_SPEC` | `laboratory[openshift] @ git+https://github.com/spicysauce1955-stack/laboratory@v{__version__}` |
  | `LAB_OCP_STORAGE_CLASS` | — |
  | `LAB_OCP_INDEX_URL` | — (passed to pods as `UV_DEFAULT_INDEX`) |
  | `LAB_OCP_HTTPS_PROXY` | — |

## Review Focus

1. **Overlapping or adjacent windows** (e.g. weekdays `20:00-08:00` plus weekends all day). Expected: they merge into one open interval, so a job is **not** paused at Saturday 00:00 or Monday 00:00. Pinned in Task 2 (`test_adjacent_ranges_merge_across_weekend`).
2. **A job asking for more GPUs of a model than its cap** (`H100:8` with `H100=4`) would wait forever. Expected: refused at submit by preflight, with the cap named. Pinned in Task 10 (`test_schedule_check_fails_when_request_exceeds_cap`) and in Task 3 (`test_job_larger_than_cap_is_never_started_and_reported`).
3. **An entrypoint that ignores the stop request** (never calls `stop_requested()`). Expected: it is killed by `close − 10s`, the segment is `paused` without a save, and after 2 such pauses with no save ever, the job fails with the runaway reason. Pinned in Task 5 (`test_uncooperative_entrypoint_killed_before_close`) and Task 3 (`test_runaway_guard_fails_after_two_unsaved_pauses`).
4. **A path-traversal or foreign job id on the controller API** (`../`, an absolute path, a non-job-id). Expected: 400 or 404, never a file outside `jobs/<id>/`. Pinned in Task 7 (`test_file_paths_cannot_escape_job_dir`).
5. **A laptop token expiring during a long `lab wait`.** Expected: the wait keeps waiting and warns on stderr; it never exits early and never misreports state. A one-shot `lab status` prints "log in again". Pinned in Task 8 (`test_wait_survives_auth_expiry`).

---

### Task 0: Cluster recon (gate, needs the researcher)

No product code. This records the facts the spec's *Verify on the cluster first* section asks for. It **stops the plan** if a gate fails.

**Files:**
- Modify: this plan's *Cluster facts* section (at the end). Record no hostnames, IPs or user names. The real context, namespace and storage class go in the git-ignored `.env`.

- [ ] **Step 1: Ask the researcher to log in from this machine.** They run `! oc login --token=… --server=…`, copied from the web console's "Copy login command". If `oc` is missing, install the official `oc` client binary first. Then check `kubectl config current-context` and `kubectl config view --minify -o jsonpath='{..namespace}'`.
- [ ] **Step 2: Run the read-only probes and record the answers.**

  | Check | Command | Gate |
  |---|---|---|
  | Kubernetes version | `kubectl version -o json` | must be ≥ 1.24 |
  | ReadWriteMany storage class | `kubectl get storageclass -o wide` (look for CephFS, NFS or `*-rwx`) | **none → STOP and revise the design** |
  | Namespace rights | `kubectl auth can-i --list -n <ns>` | must cover jobs, pods, pods/log, configmaps, secrets, services, services/proxy, deployments, serviceaccounts, roles, rolebindings, persistentvolumeclaims |
  | GPU node labels | `kubectl get nodes -L nvidia.com/gpu.product,nvidia.com/gpu.count,nvidia.com/mig.strategy` | forbidden is OK (record it) |
  | GPU node taints | `kubectl describe nodes -l nvidia.com/gpu.present=true \| grep -i taint` | forbidden is OK |
  | Kueue present | `kubectl api-resources \| grep -i kueue` | — |
  | Token lifetime | `kubectl config view --raw` → token type; ask the researcher their cluster's session length | — |
  | Default `restricted-v2` | `kubectl get scc` (may be forbidden) | — |
- [ ] **Step 3: Egress probe, with the researcher's OK** (it creates one small CPU pod and deletes it). Run `kubectl run lab-egress --rm -i --restart=Never --image=ghcr.io/astral-sh/uv:python3.12-bookworm-slim -- sh -c 'uv pip index versions numpy && python -c "import urllib.request;urllib.request.urlopen(\"https://github.com\",timeout=10)"'`. Record the image pull and PyPI/GitHub reachability. **If nothing is reachable and no internal mirror exists, STOP.** If mirrors exist, record the URLs for `LAB_OCP_IMAGE` / `LAB_OCP_INDEX_URL`.
- [ ] **Step 4: Pin `LAB_OCP_IMAGE`'s default to the digest that pulled** (`kubectl get pod … -o jsonpath='{..imageID}'` from Step 3).
- [ ] **Step 5: Commit the facts.**

```bash
git add docs/superpowers/plans/2026-12-02-openshift-gpu-windows.md
git commit -m "docs(openshift): record cluster facts for the build"
```

---

### Task 1: Models: `paused`, the OpenShift request and the runtime record

**Files:**
- Modify: `src/lab/models.py` (JobState, ResourceRequest, JobManifest)
- Modify: `src/lab/core.py` (add `has_paid_teardown`, use it at the `!= "local"` teardown sites ~2781, ~2851 and the `cloud` field ~3253; status view `openshift` block)
- Modify: `src/lab/pricing.py:154,279` (treat `openshift` like `local`: unbilled)
- Modify: `docs/COMPATIBILITY.md`, `CHANGELOG.md`
- Test: `tests/test_openshift_models.py`

**Interfaces:**
- Produces:
  - `JobState.paused = "paused"`
  - `class OpenShiftRequest(BaseModel)` with fields `mounts: list[str] = []`, `secret_env: list[str] = []`, `expires: str | None = None`
  - `ResourceRequest.openshift: OpenShiftRequest | None = None`
  - `class GpuRelease(BaseModel)` with fields `segment: int`, `at: datetime`, `outcome: Literal["confirmed","failed","unknown"]`, `detail: str | None = None`. A validator coerces any other `outcome` value to `"unknown"`.
  - `class OpenShiftRuntime(BaseModel)` with fields `namespace: str`, `segments: int = 0`, `run_seconds: float = 0.0`, `gpu_seconds: float = 0.0`, `paused_reason: str | None = None`, `next_window_at: datetime | None = None`, `checkpoint_bytes: int | None = None`, `volume_free_bytes: int | None = None`, `gpu_release: list[GpuRelease] = []`
  - `JobManifest.openshift: OpenShiftRuntime | None = None`
  - `lab.core.has_paid_teardown(m: JobManifest) -> bool` (True only for `provisioner == "skypilot"`)
  - `lab.pricing.is_unbilled(m: JobManifest) -> bool` (`local` or `openshift`)
  - The status view gains `"openshift": {segments, run_seconds, gpu_seconds, paused_reason, next_window_at, volume_free_bytes, gpu_release_problems}` or `None`, where `gpu_release_problems` lists the `gpu_release` entries whose outcome ≠ `confirmed`.

- [ ] **Step 1: Write failing tests**

```python
def test_paused_is_not_terminal():
    from lab.core import _TERMINAL_STATES
    assert JobState("paused") is JobState.paused
    assert JobState.paused not in _TERMINAL_STATES

def test_legacy_manifest_without_openshift_fields_loads(tmp_path): ...  # existing fixture manifest JSON → .openshift is None, .resources.openshift is None

def test_unknown_release_outcome_reads_as_unknown():
    assert GpuRelease(segment=1, at=NOW, outcome="weird").outcome == "unknown"

def test_openshift_job_has_no_paid_teardown_and_is_unbilled():
    m = manifest_fixture(provisioner="openshift")
    assert has_paid_teardown(m) is False and is_unbilled(m) is True

def test_wait_summary_does_not_flag_openshift_teardown_unconfirmed(tmp_path):
    # a terminal openshift manifest with teardown_status=None
    assert summary["teardown_unconfirmed"] == []

def test_status_view_reports_release_problems():
    # gpu_release=[confirmed, failed] → openshift.gpu_release_problems has exactly the failed one

def test_paused_job_listed_pending_in_done_file(tmp_path):
    # wait --done-file over one paused + one succeeded job → paused id under "pending"
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_models.py -v`. Expected: FAIL (`paused`, `OpenShiftRequest` and friends are undefined).
- [ ] **Step 3: Implement the models, `has_paid_teardown`, `is_unbilled` and the status block.** In `core.py`, replace every teardown check spelled `provisioner != "local"` with `has_paid_teardown(m)`. The status `cloud` field becomes `None` unless `has_paid_teardown`. Then:
  - Add a `COMPATIBILITY.md` paragraph saying `paused` is non-terminal, that a caller enumerating states must learn it, and that an unrecognised state should be treated as non-terminal.
  - Add a `CHANGELOG.md` entry under `## 0.14.0 (unreleased)` marked **BREAKING (additive state)**.
- [ ] **Step 4: Run** `uv run pytest tests/test_openshift_models.py tests/ -q -x`. Expected: PASS, with no regressions in the existing wait/status/spend tests.
- [ ] **Step 5: Commit**: `feat(models): paused state and OpenShift request/runtime records`

---

### Task 2: Window schedule (pure)

**Files:**
- Create: `src/lab/openshift/__init__.py` (empty docstring)
- Create: `src/lab/openshift/schedule.py`
- Test: `tests/test_openshift_schedule.py`

**Interfaces:**
- Consumes: nothing. Semantics match `lab.scheduler.models.DailyWindow`: tz-aware, may cross midnight, end-exclusive.
- Produces:
  - `class WindowRange(BaseModel)` with fields `start: time`, `end: time`, `days: list[int] | None = None`. Days use 0=Mon, and a range belongs to the day it **starts** on.
  - `class Schedule(BaseModel)` with fields `tz: str`, `ranges: list[WindowRange]`, `gpu_caps: dict[str, int]`, `grace_s: int = 600`
  - `Schedule.min_slice_s` property: `grace_s + 600`
  - `class Interval(NamedTuple)` with fields `open_at: datetime`, `close_at: datetime` (UTC)
  - `open_interval(s: Schedule, now: datetime) -> Interval | None`: the merged interval containing `now`
  - `next_open(s: Schedule, now: datetime) -> datetime | None`: `None` when there are no ranges
  - `parse_ranges(text: str) -> list[WindowRange]`: comma-separated items, each `HH:MM-HH:MM` with an optional day prefix `mon-fri ` / `sat,sun `. `00:00-24:00` means all day.
  - `parse_caps(text: str) -> dict[str, int]`: `"H100=4,A100=2"`. Keys are upper-cased. Counts must be ≥ 0.
  - `schedule_to_configmap(s) -> dict[str, str]` and `schedule_from_configmap(data: dict[str, str]) -> Schedule | None`. A missing or empty ConfigMap returns `None`, which means "never open".
- Algorithm (not determined by the signature): expand every range into concrete UTC intervals for the days `[now − 8d, now + 8d]`, building local datetimes with `zoneinfo` in the schedule tz. A wall time that falls in a DST gap moves forward to the first valid instant. Sort the intervals and merge any that overlap **or touch** (`next.open_at <= cur.close_at`), then search.

- [ ] **Step 1: Write failing tests** (all values in `Europe/Berlin` unless noted)

```python
def test_crossing_midnight_contains_both_sides(): ...      # 20:00-08:00 → 23:00 and 07:59 open, 08:00 closed (end-exclusive)
def test_close_at_is_next_morning(): ...                   # at 21:00 Mon → close_at == Tue 08:00 local, in UTC
def test_adjacent_ranges_merge_across_weekend():
    s = Schedule(tz="Europe/Berlin", ranges=parse_ranges("mon-fri 20:00-08:00, sat,sun 00:00-24:00"), gpu_caps={"H100": 4})
    iv = open_interval(s, berlin(2026, 12, 4, 21, 0))       # Friday 21:00
    assert iv.close_at == berlin(2026, 12, 7, 8, 0)          # Monday 08:00, one interval
def test_dst_spring_forward_gap(): ...                     # 02:30-06:00 on 2027-03-28 opens at 03:00 local
def test_dst_fall_back_interval_length(): ...              # 20:00-08:00 over 2026-10-25 is 13h long
def test_day_filter_uses_start_day(): ...                  # "fri 20:00-08:00": Sat 07:00 open, Sat 21:00 closed
def test_next_open_when_closed(): ...
def test_no_ranges_never_open():
    s = Schedule(tz="UTC", ranges=[], gpu_caps={})
    assert open_interval(s, NOW) is None and next_open(s, NOW) is None
def test_parse_caps_rejects_negative_and_garbage(): ...    # "H100=-1", "H100" → ValueError
def test_configmap_roundtrip_and_missing_is_none(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_schedule.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `schedule.py`** using the algorithm above.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): daily window schedule with merging and DST handling`

---

### Task 3: Controller decisions (pure)

**Files:**
- Create: `src/lab/openshift/decide.py`
- Test: `tests/test_openshift_decide.py`

**Interfaces:**
- Consumes: `Schedule`, `open_interval`, `next_open` (Task 2).
- Produces:

```python
@dataclass(frozen=True)
class JobView:
    job_id: str
    state: JobState                 # queued | running | paused (non-terminal only)
    cap_key: str                    # "H100"
    gpu_count: int
    submitted_at: datetime
    active: bool                    # a segment Job exists (any phase, incl. Pending)
    timeout_remaining_s: float | None
    expires_at: datetime
    unsaved_pauses: int             # paused segments while no checkpoint was EVER saved
    last_checkpoint_bytes: int
    cancel_requested: bool

@dataclass(frozen=True)
class Start:  job_id: str; deadline_s: int          # activeDeadlineSeconds for the new segment
@dataclass(frozen=True)
class Stop:   job_id: str; reason: str              # delete the active segment Job now
@dataclass(frozen=True)
class Finish: job_id: str; state: JobState; reason: str
Action = Start | Stop | Finish

@dataclass(frozen=True)
class Decision:
    actions: list[Action]
    paused_reasons: dict[str, str]   # waiting_for_window | window_closed | gpu_cap | storage_full | over_cap
    next_window_at: datetime | None

STORAGE_MARGIN_BYTES = 1 << 30
RUNAWAY_UNSAVED_PAUSES = 2

def decide(s: Schedule | None, now: datetime, jobs: list[JobView], *, free_bytes: int | None) -> Decision
```

- Rules, in this order per job:
  1. `cancel_requested` → `Stop` if active, then `Finish(cancelled, "cancelled by user")`.
  2. Not active and `now >= expires_at` → `Finish(failed, "expired before finishing")`.
  3. Not active and `timeout_remaining_s is not None and <= 0` → `Finish(timed_out, "timed out after Ns run-time cap")`.
  4. Not active and `unsaved_pauses >= 2` → `Finish(failed, "cannot resume: no checkpoint after 2 windows")`.
  5. Active and (no open interval, or `now >= close − grace`) → `Stop(job, "window_closed")`.
  6. Admission, only when an interval is open and `(close − grace) − now >= 600`: inactive jobs sorted by `submitted_at`, grouped by `cap_key`.
     - A job with `gpu_count > cap` gets `over_cap` and is skipped (it can never fit).
     - Otherwise it is admitted while `used + gpu_count <= cap`. Pending pods count as used.
     - The first job of a model that doesn't fit stops admission for that model (no backfill); it and every later job of that model get `gpu_cap`.
     - A job whose `free_bytes is not None and free_bytes < last_checkpoint_bytes + STORAGE_MARGIN_BYTES` gets `storage_full` and is skipped. It doesn't block others, and it isn't counted.
     - `Start.deadline_s = int((close − grace − now).total_seconds())`.
  7. Every inactive, unfinished job not started gets a reason: `waiting_for_window` (queued) or `window_closed` (paused) when no slice is available.
- `s is None` means never open.

- [ ] **Step 1: Write failing tests**

```python
def test_starts_oldest_first_within_cap(): ...              # cap H100=4, jobs 2,2,2 GPUs → first two Start, third gpu_cap
def test_pending_active_jobs_count_toward_cap(): ...        # one active (Pending) 4-GPU job, cap 4 → nothing starts
def test_no_backfill_behind_blocked_job(): ...              # cap 4, used 2, queue [4-GPU, 1-GPU] → neither starts
def test_job_larger_than_cap_is_never_started_and_reported():
    d = decide(sched(caps={"H100": 4}), IN_WINDOW, [view(gpu_count=8)], free_bytes=None)
    assert d.actions == [] and d.paused_reasons["J1"] == "over_cap"
def test_uncapped_model_never_starts(): ...                 # A100 not in caps → over_cap (cap 0)
def test_stop_at_close_minus_grace(): ...                   # active, now = close-600s → Stop
def test_stop_when_schedule_removed_mid_window(): ...       # s=None, active → Stop
def test_no_start_with_less_than_min_slice(): ...           # close-grace-now = 599s → no Start, reason window_closed/waiting_for_window
def test_deadline_is_close_minus_grace(): ...
def test_storage_full_skips_but_does_not_block_others(): ...
def test_runaway_guard_fails_after_two_unsaved_pauses(): ...
def test_cancel_stops_then_finishes(): ...
def test_expiry_and_timeout_finish_only_inactive_jobs(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_decide.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `decide.py`** to the rules above.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): pure controller decision function with GPU cap`

---

### Task 4: GPU resolution and Kubernetes object rendering (pure)

**Files:**
- Create: `src/lab/openshift/gpus.py`
- Create: `src/lab/openshift/objects.py`
- Test: `tests/test_openshift_objects.py`

**Interfaces:**
- Consumes: `lab.backends.skypilot.cluster_name_for`, `project_labels`, `_JOB_ID_PATTERN` (they import without sky). `Schedule` and `schedule_to_configmap` (Task 2).
- Produces:
  - `gpus.FAMILY_PRODUCTS: dict[str, tuple[str, ...]]`, which maps `H100`, `H100-NVL`, `H200`, `A100`, `A100-80GB`, `L40S`, `L4`, `A10`, `T4` to their `nvidia.com/gpu.product` values (e.g. `H100 → ("NVIDIA-H100-80GB-HBM3", "NVIDIA-H100-PCIe", "NVIDIA-H100-SXM5-80GB")`).
  - `gpus.resolve(accelerators: str, known_products: set[str] | None = None) -> GpuChoice`, where `GpuChoice` is a NamedTuple with fields `cap_key: str`, `products: tuple[str, ...]`, `count: int`.
    - A raw product label is accepted when it isn't a family.
    - With `known_products`, the products are narrowed to those present, and a family with none present raises `ValueError` naming the ones that are.
  - `objects.runs_dir_hash(runs_dir: Path) -> str`: `sha256(str(runs_dir.resolve()))[:16]`
  - `objects.segment_job_name(job_id: str, segment: int, project: str | None) -> str`: `f"{cluster_name_for(job_id, project=project)}-s{segment}"`, at most 63 characters.
  - `class OcpJobSpec(BaseModel)`: the laptop → controller contract, stored as `jobs/<id>/spec.json`. Fields:
    - `job_id`, `project: str | None`, `runs_dir_hash: str`, `command: str`
    - `gpu: GpuChoice`
    - `cpus: int | None`, `memory: str | None`
    - `timeout_s: int | None`, `expires_at: datetime`
    - `mounts: list[str]`, `secret_env: list[str]`
    - `submitted_at: datetime`, `lab_version: str`
  - `class OcpSettings(BaseModel)`: `namespace`, `image`, `lab_spec`, `storage_class: str | None`, `volume_size: str = "200Gi"`, `index_url: str | None`, `https_proxy: str | None`, `grace_s: int = 600`. Built with `OcpSettings.from_env(namespace: str)`.
  - `objects.segment_job(spec: OcpJobSpec, segment: int, deadline_s: int, close_at: datetime, timeout_remaining_s: int | None, settings: OcpSettings) -> dict[str, Any]`: a `batch/v1` Job manifest dict.
  - `objects.namespace_objects(settings: OcpSettings, *, token: str, wrapper_source: str) -> list[dict[str, Any]]`: PVC `lab-data` (ReadWriteMany), ServiceAccount, Role, RoleBinding, Secret `lab-controller-token`, ConfigMaps `lab-wrapper` and `lab-cancel`, Deployment `lab-controller` (Recreate strategy, readiness on `/healthz`) and Service `lab-controller` (port 8080). No Route, no Ingress.
  - `parse_mount(text: str) -> tuple[str, str, bool]`: parses `pvc:/abs/path[:ro]` into (pvc, path, read_only). It raises `ValueError` on a relative path or a path under `/lab-data`.

- [ ] **Step 1: Write failing tests**

```python
def test_resolve_family_and_raw_label_and_unknown(): ...   # "H100:2" → cap_key H100, count 2; "NVIDIA-H100-80GB-HBM3:1" → cap_key == that label; "Z9:1" → ValueError
def test_resolve_narrows_to_known_products(): ...
def test_segment_job_enforces_window_and_gpu():
    job = segment_job(SPEC, segment=3, deadline_s=3600, close_at=CLOSE, timeout_remaining_s=None, settings=S)
    pod = job["spec"]["template"]["spec"]
    assert job["spec"]["activeDeadlineSeconds"] == 3600
    assert job["spec"]["backoffLimit"] == 0 and pod["restartPolicy"] == "Never"
    assert pod["terminationGracePeriodSeconds"] == 600
    c = pod["containers"][0]
    assert c["resources"]["limits"]["nvidia.com/gpu"] == 2
    assert {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"} in pod["tolerations"]
    terms = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    assert terms["nodeSelectorTerms"][0]["matchExpressions"][0]["values"] == list(SPEC.gpu.products)
    assert "runAsUser" not in json.dumps(pod)                    # restricted-v2 assigns the UID
    env = {e["name"]: e.get("value") for e in c["env"]}
    assert env["LAB_WINDOW_CLOSE_AT"] == CLOSE.isoformat() and env["LAB_SEGMENT"] == "3"
def test_labels_prove_ownership(): ...                     # lab-job-id, lab-project, lab-runs-dir == runs_dir_hash, lab-segment, app.kubernetes.io/managed-by=laboratory
def test_job_name_fits_63(): ...
def test_secret_env_uses_envfrom_not_values(): ...         # secretRef names only; no secret value anywhere in the dict
def test_extra_mounts_rendered_and_lab_data_reserved(): ...
def test_namespace_objects_have_no_route_and_pvc_is_rwx(): ...
def test_role_grants_only_namespaced_resources(): ...      # Role (not ClusterRole); resources ⊆ {jobs, pods, pods/log, configmaps, events}
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_objects.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `gpus.py` and `objects.py`.**
  - Pod env: `LAB_JOB_ID`, `LAB_SEGMENT`, `LAB_DATA=/lab-data`, `LAB_WINDOW_CLOSE_AT`, `LAB_GRACE_S`, `LAB_TIMEOUT_REMAINING_S` (omitted when `None`), `LAB_COMMAND`, `HOME=/tmp/home`, `UV_CACHE_DIR=/lab-data/uv-cache`, `UV_LINK_MODE=copy`, plus `UV_DEFAULT_INDEX` / `HTTPS_PROXY` when set.
  - The container command is `python /lab-wrapper/wrapper.py`.
  - The controller Deployment runs `sh -c 'uv tool install --tool-dir /lab-data/tools "$LAB_OCP_LAB_SPEC" && exec /lab-data/tools/bin/lab openshift controller --namespace <ns>'`. Its token comes from the Secret via `secretKeyRef`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): GPU resolution and segment/namespace object rendering`

---

### Task 5: Pod wrapper (stdlib only) and the checkpoint helper

**Files:**
- Create: `src/lab/openshift/wrapper.py`
- Modify: `src/lab/experiment.py` (add the helpers)
- Test: `tests/test_openshift_wrapper.py`, `tests/test_experiment_checkpoint.py`

**Interfaces:**
- Produces (the wrapper's file contract under `$LAB_DATA/jobs/<id>/`):
  - `code/`: the extracted bundle (once)
  - `venv/`: `UV_PROJECT_ENVIRONMENT`
  - `run/`: `$LAB_RUN_DIR`, shared by all segments
  - `checkpoint/`: `$LAB_CHECKPOINT_DIR`
  - `.stop-s<N>`: `$LAB_STOP_FILE`
  - `logs.txt`: appended, with a `== lab segment N (<iso>) ==` banner
  - `segments.jsonl`: one JSON object per segment with keys `segment, started_at, entry_started_at, ended_at, outcome ∈ {finished, paused, timed_out, setup_failed}, exit_code, saved_checkpoint, checkpoint_bytes, run_seconds, disk_full`
- Exit codes: `finished` → the entrypoint's rc; `paused` → **75**; `timed_out` → **124**; `setup_failed` → **1**. On a finished rc 0 the wrapper writes `run/.lab_success`, and on a timeout `run/.lab_timed_out` (the same names as `lab.backends.skypilot.SUCCESS_SENTINEL` / `TIMEOUT_SENTINEL`; duplicate the literals, since the wrapper imports only stdlib).
- `wrapper.main(argv: list[str] | None = None, *, clock: Callable[[], float] = time.time) -> int`
- `lab.experiment`:
  - `PAUSED_EXIT_CODE = 75`
  - `checkpoint_dir() -> Path`: `$LAB_CHECKPOINT_DIR`, else `$LAB_RUN_DIR/checkpoint`; created if missing
  - `stop_requested() -> bool`: `$LAB_STOP_FILE` set and the file exists
  - `is_resume() -> bool`: `$LAB_RESUME == "1"`
  - `exit_paused() -> NoReturn`: `sys.exit(75)`
- Behaviour:
  - Setup: extract `code.tar.gz` into `code/` if `code/` is absent, then `uv sync --frozen --no-default-groups` with cwd `code/`. A setup failure records `setup_failed`.
  - Run: start `bash -c "$LAB_COMMAND"` in a new session (`start_new_session=True`) with cwd `code/` and `LAB_RESUME=1` iff `checkpoint/` holds any file. Tee its output to `logs.txt` and to the wrapper's stdout.
  - **Stop:** begins at `close − grace` or on SIGTERM, whichever is first. The wrapper touches the stop file, sends SIGTERM to the group at `stop_end − 30s` and SIGKILL at `stop_end − 10s`, where `stop_end = min(close_at, sigterm_at + grace)`.
  - **Timeout:** SIGTERM to the group at `timeout_remaining`, then SIGKILL 30 s later.
  - **Outcome:**
    - rc 0 → `finished`
    - rc 75 → `paused` with `saved_checkpoint=True`
    - stop begun and any other exit → `paused`, with `saved_checkpoint` = whether any file in `checkpoint/` has mtime ≥ `entry_started_at`
    - timeout fired → `timed_out`
    - otherwise → `finished` with that rc
  - `disk_full = statvfs free < 1 GiB`. Each record is fsynced.

- [ ] **Step 1: Write failing tests.** Run `wrapper.main` in-process against a `tmp_path` "volume". Fake `uv` with a `PATH` shim script that exits 0. Use real subprocess entrypoints and short windows (`grace=3s`, close in 6 s).

```python
def test_cooperative_entrypoint_saves_and_pauses(tmp_path): ...     # entrypoint loops; on stop file writes checkpoint/x and exits 75 → rc 75, record paused saved_checkpoint True
def test_uncooperative_entrypoint_killed_before_close(tmp_path):
    rc = run_wrapper(tmp_path, command="trap '' TERM; sleep 600", close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert rc == 75 and rec["outcome"] == "paused" and rec["saved_checkpoint"] is False
    assert parse(rec["ended_at"]) <= CLOSE                         # done before the window closed
def test_sigterm_starts_stop_early(tmp_path): ...
def test_finished_rc0_writes_success_sentinel_and_appends_logs(tmp_path): ...  # two segments → two banners in logs.txt, one metrics.jsonl
def test_timeout_remaining_kills_and_marks_timed_out(tmp_path): ...  # rc 124, run/.lab_timed_out
def test_resume_flag_set_iff_checkpoint_present(tmp_path): ...
def test_setup_failure_recorded(tmp_path): ...
def test_wrapper_imports_only_stdlib():
    tree = ast.parse(Path(wrapper.__file__).read_text())
    mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | \
           {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert mods <= sys.stdlib_module_names
# tests/test_experiment_checkpoint.py
def test_helpers_outside_openshift(monkeypatch, tmp_path): ...       # no LAB_STOP_FILE → stop_requested False; checkpoint_dir under LAB_RUN_DIR
def test_stop_requested_follows_file(monkeypatch, tmp_path): ...
def test_exit_paused_exits_75(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_wrapper.py tests/test_experiment_checkpoint.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement the wrapper and the helpers.** The wrapper's main loop polls `proc.poll()` every 0.5 s against its deadlines; no threads. Signal handling only sets a flag.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): pod wrapper with window stop, timeout and segment records; checkpoint helpers`

---

### Task 6: Controller state and tick (against a fake cluster)

**Files:**
- Create: `src/lab/openshift/state.py`
- Create: `src/lab/openshift/kube.py`
- Create: `src/lab/openshift/controller.py`
- Test: `tests/test_openshift_controller.py`, `tests/fakes/fake_kube.py`

**Interfaces:**
- Consumes: `decide`, `JobView`, `Start`, `Stop`, `Finish` (Task 3); `segment_job`, `OcpJobSpec`, `OcpSettings` (Task 4); the segment record keys (Task 5); `Schedule` and `schedule_from_configmap` (Task 2).
- Produces:
  - `state.JobRecord(BaseModel)`: `job_id`, `state: JobState`, `paused_reason: str | None`, `end_reason: str | None`, `exit_code: int | None`, `segments: int`, `active_job: str | None`, `active_started_at: datetime | None`, `run_seconds: float`, `gpu_seconds: float`, `ever_saved: bool`, `unsaved_pauses: int`, `last_checkpoint_bytes: int`, `started_at`, `ended_at`, `gpu_release: list[GpuRelease]`, `terminal_at: datetime | None`. Stored at `jobs/<id>/state.json`.
  - `state.VolumeStore(root: Path)`, with methods:
    - `spec(job_id) -> OcpJobSpec`
    - `record(job_id) -> JobRecord`
    - `write_record(rec)` (atomic: tmp + `os.replace`)
    - `segments(job_id) -> list[dict]`
    - `job_ids() -> list[str]`
    - `free_bytes() -> int`
    - `put_bundle(job_id, data: bytes)`
    - `put_spec(spec)` (refuses if the bundle is missing or the record exists)
  - `kube.KubeOps` (Protocol):
    - `list_lab_jobs() -> list[KJob]`
    - `create_job(manifest: dict) -> None`
    - `delete_job(name: str) -> None` (foreground propagation)
    - `pods_for(job_name: str) -> list[KPod]`
    - `read_configmap(name: str) -> dict[str, str] | None`
    - `emit_event(job_name: str, reason: str, message: str) -> None`
  - `KJob(name, job_id, segment, phase)` and `KPod(name, phase)`. `phase` is one of `pending | running | succeeded | failed | deadline_exceeded | missing`.
  - `kube.real_kube_ops(namespace: str, *, in_cluster: bool) -> KubeOps` is the only place `kubernetes` is imported. The conftest refuses to call it in tests (Task 8).
  - `controller.Controller(store: VolumeStore, kube: KubeOps, settings: OcpSettings)` with `tick(now: datetime) -> TickSummary`. `TickSummary` has fields `started, stopped, finished, released, errors: list[str]`.
  - `controller.release(kube, job_name, *, wait_s: float = 60, poll_s: float = 2) -> Literal["confirmed","failed","unknown"]`: delete the Job, then poll `pods_for` until it is empty.
    - `confirmed` → the pods are gone.
    - `failed` → the delete raised a definitive API error (403, or 4xx other than 404).
    - `unknown` → pods are still present after `wait_s`, or the read errored. The next tick retries an unconfirmed release.
- `tick` order:
  1. Read the schedule and `lab-cancel`.
  2. **Ingest.** For each record with `active_job`, read the Job phase and the last segment record. Update `run_seconds`, `gpu_seconds` (`run_seconds × gpu_count`), `ever_saved`, `unsaved_pauses` (not incremented when `disk_full`) and `last_checkpoint_bytes`. Map the outcome:
     - finished rc 0 → `succeeded`; finished otherwise → `failed` with `exit_code`
     - `paused` → `paused`
     - `timed_out` → `timed_out`
     - `setup_failed` → `failed`
     - no record and `deadline_exceeded` → `paused`
     - no record and Job failed/missing → `failed` with "pod lost: <phase>"

     Once a segment is done, run `release()` and append a `GpuRelease`.
  3. `decide(...)`, then apply: `Start` → `segment_job(...)` and `create_job`, then the record goes to `running`; `Stop` → `release()`; `Finish` → write the terminal record.
  4. Write `paused_reasons`. When a release outcome is not `confirmed`, also `emit_event(job_name, "LabGpuReleaseUnconfirmed", <detail>)` so the problem is visible in-cluster.
  5. GC: delete `checkpoint/` of jobs terminal for more than `LAB_OCP_CHECKPOINT_TTL_DAYS` (default 7).

  Every API error is caught per job into `errors`; one bad job never stops the others.
- `controller.run_forever(controller: Controller, server: ThreadingHTTPServer, *, interval_s: float = 30.0) -> NoReturn` serves the HTTP API (Task 7) in a daemon thread and loops `tick(now())` every `interval_s`. A tick that raises is logged to stdout and the loop continues.

- [ ] **Step 1: Write failing tests** against `FakeKube`, an in-memory cluster whose test helpers can set phases, drop pods and fail deletes.

```python
def test_submit_outside_window_creates_no_job(): ...
def test_window_open_creates_segment_job_with_deadline(): ...
def test_close_stops_and_confirms_release(): ...             # pods vanish → GpuRelease confirmed
def test_release_unknown_when_pods_linger_and_retried_next_tick(): ...
def test_release_failed_on_403(): ...
def test_unconfirmed_release_emits_event(): ...
def test_paused_segment_resumes_next_window_as_segment_2(): ...
def test_deadline_exceeded_without_record_is_paused(): ...
def test_pod_lost_is_failed(): ...
def test_finished_rc0_succeeds_and_sums_gpu_seconds(): ...
def test_cancel_configmap_finishes_job(): ...
def test_one_job_api_error_does_not_block_others(): ...
def test_state_write_is_atomic(): ...                         # crash between tmp write and replace leaves previous record readable
def test_checkpoint_gc_after_ttl(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_controller.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `state.py`, `kube.py` and `controller.py`.** In `kube.py`, map a Job's conditions to `phase`: condition `Failed` with reason `DeadlineExceeded` → `deadline_exceeded`, and a 404 → `missing`. Add the mypy override `[[tool.mypy.overrides]] module = ["kubernetes.*"] ignore_missing_imports = true` to `pyproject.toml`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): controller tick — segments, releases, cancel, GC`

---

### Task 7: Controller HTTP API

**Files:**
- Create: `src/lab/openshift/server.py`
- Test: `tests/test_openshift_server.py`

**Interfaces:**
- Consumes: `VolumeStore` and `JobRecord` (Task 6), `Schedule`, `open_interval`, `next_open` (Task 2), `lab.metrics.read_points`, `lab.backends.local.tail_lines`.
- Produces: `server.make_server(store: VolumeStore, *, token: str, schedule_reader: Callable[[], Schedule | None], port: int = 8080) -> ThreadingHTTPServer`. Every route except `/healthz` requires the header `X-Lab-Token` (`hmac.compare_digest`; 401 otherwise). Job ids must match `_JOB_ID_PATTERN` (400 otherwise).

  | Method | Path | Body / query | Returns |
  |---|---|---|---|
  | GET | `/healthz` | — | `{"ok": true, "lab_version", "last_tick_at"}` |
  | PUT | `/v1/jobs/{id}/bundle` | tar.gz bytes, ≤ 512 MiB | 204 |
  | PUT | `/v1/jobs/{id}/spec` | `OcpJobSpec` JSON | 201; 409 if it exists; 412 if no bundle |
  | GET | `/v1/jobs/{id}` | — | `JobRecord` + `next_window_at` + `volume_free_bytes` |
  | GET | `/v1/jobs/{id}/logs` | `tail=N` | `{"lines": [...]}` |
  | GET | `/v1/jobs/{id}/metrics` | `since_step`, `names=a,b` | `{"points": [...]}` |
  | GET | `/v1/jobs/{id}/files` | `include_checkpoints=0\|1` | `[{path, bytes, sha256}]` under `run/` (and `checkpoint/`) |
  | GET | `/v1/jobs/{id}/files/{path}` | — | streamed bytes |
  | GET | `/v1/schedule` | — | schedule + open interval + `next_open` + per-cap GPUs in use |
  | GET | `/v1/storage` | — | `{"free_bytes", "total_bytes"}` |
  | GET | `/v1/probe/egress` | — | `{"index": bool, "detail": str}`: an HTTP GET of the configured index (or `https://pypi.org/simple/`), 10 s timeout |

- [ ] **Step 1: Write failing tests** (a real server on an ephemeral port, with `urllib`)

```python
def test_auth_required_except_healthz(): ...
def test_upload_then_spec_creates_queued_record(): ...
def test_spec_without_bundle_412_and_duplicate_409(): ...
def test_bad_job_id_400(): ...
def test_file_paths_cannot_escape_job_dir():
    for p in ["../x", "%2e%2e/x", "/etc/passwd", "run/../../other/run/a"]:
        assert get(f"/v1/jobs/{JID}/files/{p}").status in (400, 404)
def test_files_exclude_checkpoints_by_default(): ...
def test_logs_tail_and_metrics_since_step(): ...
def test_bundle_size_limit_413(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_server.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `server.py`.** Resolve every file path with `Path.resolve()` and check `is_relative_to(job_dir / "run")` (or `checkpoint/` when allowed). Reject anything else.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): controller HTTP API behind a token, path-confined`

---

### Task 8: Laptop client, `OpenShiftBackend`, and wiring into submit/status/wait/cancel/fetch

**Files:**
- Create: `src/lab/openshift/client.py`
- Create: `src/lab/backends/openshift.py`
- Modify:
  - `src/lab/core.py`: `SUPPORTED_BACKENDS`, `build_backend`, `resolve_backend_profile`, `Lab.preflight`, `Lab.fetch_artifacts(..., include_checkpoints: bool = False)`, `lab ps` (`supervised = "cluster"` for openshift)
  - `src/lab/cli.py` and `src/lab/mcp_server.py`: submit, sweep, fetch
- Modify: `pyproject.toml` (`openshift = ["kubernetes>=29"]` extra)
- Modify: `tests/conftest.py`: add `KUBECONFIG` and `LAB_OCP_CONTEXT` / `LAB_OCP_NAMESPACE` to `_CLOUD_ENV`, and refuse `lab.openshift.kube.real_kube_ops` and `lab.openshift.client.default_client`, in both `pytest_configure` and the autouse fixture
- Modify: `tests/test_cli_mcp_parity.py` (only if a rename or CLI-only entry is needed)
- Test: `tests/test_openshift_backend.py`

**Interfaces:**
- Consumes: Tasks 1, 2, 4, 6, 7; `lab.scheduler.bundle.create_bundle`; `lab.manifest.git_work_tree`.
- Produces:
  - `client.ControllerClient(api: Any, namespace: str, token: str)`, with one method per Task 7 route:
    - `upload_bundle(job_id, data)`
    - `put_spec(spec)`
    - `record(job_id) -> dict`
    - `logs(job_id, tail) -> list[str]`
    - `metrics(job_id, names, since_step) -> list[dict]`
    - `files(job_id, include_checkpoints) -> list[dict]`
    - `download(job_id, path, dest: Path)`
    - `schedule() -> dict`
    - `storage() -> dict`
    - `egress() -> dict`
    - `healthz() -> dict`

    Requests go through `api.call_api(f"/api/v1/namespaces/{ns}/services/http:lab-controller:8080/proxy/{path}", method, body=..., header_params={"X-Lab-Token": token}, auth_settings=["BearerToken"], _preload_content=False)`. The generated `connect_*_service_proxy` methods can't carry a request body.
  - Errors: `client.OcpAuthError(LabError)` for 401/403 from the API server ("log in again: oc login"), and `client.ControllerUnavailable(LabError)` for 502/503 or a connection error.
  - `client.default_client() -> ControllerClient`: loads kubeconfig (`LAB_OCP_CONTEXT`) and reads the Secret `lab-controller-token`. The token is cached per process and never logged.
  - `client.cancel_via_api(job_id: str) -> Literal["confirmed","failed","unknown"]`: patches ConfigMap `lab-cancel` (key = job id), deletes Jobs labelled `lab-job-id=<id>` (foreground), and waits ≤ 60 s for their pods to go.
  - `OpenShiftBackend(home: Path, repo: Path | None = None, *, client_factory: Callable[[], ControllerClient] = default_client)`, with `name = "openshift"`:
    - `submit`: bundle (`create_bundle(repo, tmp, include_dirty=m.code.git_dirty)` for a git work tree, else a tar of the snapshot directory; `.env` must never be included), upload, `put_spec`, then set `manifest.openshift = OpenShiftRuntime(namespace=…)` and `cost = CostInfo(hourly_usd=0.0, compute_hourly_usd=0.0, hourly_basis="openshift internal (not billed)")`.
    - `status`: read the record and map it into the manifest (`openshift` block, `started_at`). On a terminal state, **first** `collect_artifacts` into `output/`, **then** `update_manifest(status=…, ended_at, exit_code, end_reason)`, so the effective-config audit and the success-sentinel check (`confirm_success`, `promote_timeout`) see the files. `ControllerUnavailable` returns the recorded state with one stderr line. `OcpAuthError` propagates.
    - `tail_logs`, `read_metrics`: through the client.
    - `cancel`: `cancel_via_api`, recording `cancelled` plus a `GpuRelease`.
    - `collect_artifacts(job_id, dest, *, include_checkpoints=False)`: download, verify sha256, build `ArtifactRecord`s.
  - `resolve_backend_profile("openshift", res)` returns `("openshift", res')`:
    - It refuses `cloud`, `region`, `zone`, `use_spot`, `max_hourly_usd`, `price_cap_strict`, `accelerator_pool`, `max_launch_attempts`, `provision_timeout`, `disk_size`, and `gpus` without `accelerators`, each naming the flag.
    - It requires `accelerators` to resolve via `gpus.resolve`, and validates `mounts` via `parse_mount`.
    - It defaults `openshift.expires` to `"7d"`.
    - Any other backend refuses a non-empty `res.openshift`.
  - New submit/sweep parameters, with the **same names on CLI and MCP**: `mount: list[str]` (`--mount`, repeatable), `secret_env: list[str]` (`--secret-env`, repeatable), `expires: str | None` (`--expires`). Fetch gains `include_checkpoints: bool` (`--include-checkpoints`). Other backends refuse it with a `LabError`, and above 5 GiB it warns on stderr.
  - The `--backend` help strings become `local | skypilot | cpu | openshift`.

- [ ] **Step 1: Write failing tests** with a `FakeControllerClient` (in-memory) injected via `client_factory`, and in-process CLI/MCP calls.

```python
def test_submit_uploads_bundle_without_dotenv_and_records_zero_cost(tmp_repo): ...
def test_paused_record_maps_to_paused_manifest_with_reason_and_next_window(): ...
def test_terminal_fetches_outputs_before_writing_status(): ...  # effective_config.json with an unconsumed key → succeeded flips to failed
def test_controller_unavailable_keeps_recorded_state(capsys): ...
def test_status_auth_expiry_says_log_in_again(): ...            # CLI `lab status` exit 1, stderr contains "oc login"
def test_wait_survives_auth_expiry(capsys): ...                 # Lab.wait over an openshift job whose status raises OcpAuthError for 2 polls then returns succeeded → wait returns 0; stderr warned
def test_cancel_records_release_outcome(): ...
def test_profile_refuses_cloud_flags_for_openshift(): ...       # one parametrized case per refused field
def test_profile_refuses_openshift_flags_for_other_backends(): ...
def test_fetch_include_checkpoints_only_on_openshift(): ...
def test_openshift_modules_import_without_kubernetes(monkeypatch): ...  # sys.modules["kubernetes"]=None; import lab.backends.openshift, lab.openshift.{schedule,decide,objects,state,server,controller}
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_backend.py tests/test_cli_mcp_parity.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** For the wait behaviour: wherever `Lab.wait`/`_resolve_manifest` refreshes through the backend, treat `OcpAuthError` like a mirror read failure ("no news yet") and warn on stderr at most once per 10 minutes per job. One-shot `status` still raises.
- [ ] **Step 4: Run** `uv run pytest -q` (the full suite) **and** `uv run mypy --strict src/lab && uv run ruff check`. Expected: all green.
- [ ] **Step 5: Commit**: `feat(openshift): OpenShiftBackend and CLI/MCP wiring for submit, status, wait, cancel, fetch`

---

### Task 9: Admin commands: `lab openshift setup | window set | window show | controller | gc`

**Files:**
- Create: `src/lab/openshift/admin.py` (Lab-independent functions the CLI calls)
- Modify: `src/lab/cli.py` (`openshift_app = typer.Typer(...)`, `app.add_typer(openshift_app, name="openshift")`)
- Modify: `tests/test_cli_mcp_parity.py` (`CLI_ONLY_COMMANDS` entries with reasons: setup/controller/gc are operator actions; `window set` is a human's cap on agents, the same reason as `queue budget`; `window show` because the agent sees `next_window_at` in `status`)
- Modify: `src/lab/_scaffold/.env.example` (placeholders `LAB_OCP_CONTEXT=`, `LAB_OCP_NAMESPACE=`, `LAB_OCP_STORAGE_CLASS=`)
- Test: `tests/test_openshift_admin.py`

**Interfaces:**
- Consumes: `namespace_objects`, `OcpSettings` (Task 4); `schedule_to_configmap`, `parse_ranges`, `parse_caps` (Task 2); `real_kube_ops` (Task 6); `make_server`, `Controller` (Tasks 6–7).
- Produces:
  - `admin.setup(api: Any, settings: OcpSettings, *, size: str) -> dict`: a server-side apply of every object, idempotent.
    - The **token Secret is created once and never replaced** on re-run.
    - It refuses without a storage class when the cluster has no default RWX class: `--storage-class` names it.
    - It waits ≤ 5 min for the controller's `/healthz`, and returns `{applied: [...], controller: "ready" | "not ready"}`.
  - `admin.set_window(api, namespace, *, ranges: str, tz: str, gpus: str, grace: str | None) -> dict`: requires `gpus`, writes ConfigMap `lab-schedule`, and returns the schedule plus the next open/close.
  - `admin.show_window(client) -> dict`
  - `admin.gc(client, *, yes: bool) -> dict`: lists terminal jobs' results/logs on the volume and deletes only after a confirmation. No tty and no `--yes` → refuse, exit 4 (the same convention as `reconcile`).
  - CLI:
    - `lab openshift setup [--namespace] [--storage-class] [--size 200Gi]`
    - `lab openshift window set "20:00-08:00" --tz Europe/Berlin --gpus H100=4 [--grace 10m]`
    - `lab openshift window show`
    - `lab openshift controller --namespace NS` (in-cluster entry: loads the in-cluster config and calls `run_forever`)
    - `lab openshift gc [--yes]`

- [ ] **Step 1: Write failing tests** (fake API and fake client)

```python
def test_setup_is_idempotent_and_never_rotates_token(): ...
def test_setup_refuses_without_rwx_storage_class(): ...
def test_window_set_requires_gpus(): ...                       # CLI exit 2, message names --gpus
def test_window_set_writes_configmap_and_reports_next_open(): ...
def test_gc_refuses_without_tty_or_yes(): ...                  # exit 4, nothing deleted
def test_cli_only_commands_listed(): ...                       # parity test passes with the new entries
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_admin.py tests/test_cli_mcp_parity.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `admin.py` and the CLI group.** `setup` builds `wrapper_source` with `importlib.resources.files("lab.openshift").joinpath("wrapper.py").read_text()`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(openshift): setup, window, controller and gc commands`

---

### Task 10: Doctor checks and preflight

**Files:**
- Modify: `src/lab/doctor.py` (register `_REGISTRY["openshift"]`, add to `QUICK_CHECKS`; `validate_doctor_cloud` accepts `"openshift"`)
- Create: `src/lab/openshift/checks.py` (the check functions; doctor imports them)
- Test: `tests/test_openshift_doctor.py`

**Interfaces:**
- Consumes: `CheckResult`, `_ok`, `_fail`, `_warn`, `_skip` (doctor); `ControllerClient` (Task 8); `gpus.resolve` (Task 4); `schedule_from_configmap` (Task 2).
- Produces: checks with signature `(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult`, run in this order:

  | Check | Passes when | Fails when | Quick? |
  |---|---|---|---|
  | `ocp_login` | the kubeconfig loads and a SelfSubjectReview answers | an auth error ("log in again: oc login") | yes |
  | `ocp_rights` | every SelfSubjectAccessReview the laptop needs passes: get secrets, patch configmaps, delete jobs, list pods, create services/proxy | a review answers "denied", naming the verb and resource | no |
  | `ocp_controller` | `/healthz` answers | — (warns when its `lab_version` ≠ the local one; **skip** when unreachable, with the fix `lab openshift setup`) | yes |
  | `ocp_schedule` | a schedule exists and the requested model has a cap ≥ the requested count | no schedule, or **the request exceeds the cap** (both name `lab openshift window set … --gpus H100=N`) | yes |
  | `ocp_storage` | — | — (warns below 10% free; quick) | yes |
  | `ocp_gpu` | — | nodes are listable and the model is absent, **or** the count exceeds the largest node's `nvidia.com/gpu` capacity (when not listable: **skip**, "cannot list nodes; trusting the family table") | yes |
  | `ocp_mounts` | every `--mount` PVC exists and is Bound | a PVC is missing or not Bound (warns when it is ReadWriteOnce: it can attach to only one node) | yes |
  | `ocp_egress` | the controller probe succeeds | the probe answers false (with the fix: set `LAB_OCP_INDEX_URL`) | no |

  `Lab.preflight` calls `preflight("openshift", spec.resources, home=…)` when `self.backend.name == "openshift"`.

- [ ] **Step 1: Write failing tests**

```python
def test_schedule_check_fails_when_request_exceeds_cap(): ...  # H100:8 with cap 4 → fail, detail names cap 4
def test_schedule_check_fails_without_schedule(): ...
def test_controller_unreachable_is_skip_not_fail(): ...
def test_auth_error_is_fail_with_oc_login_fix(): ...
def test_gpu_check_skips_when_nodes_forbidden(): ...
def test_gpu_check_fails_when_count_exceeds_largest_node(): ...
def test_mount_check_fails_for_missing_pvc_and_warns_rwo(): ...
def test_submit_preflight_blocks_over_cap_request(): ...       # lab submit --backend openshift --accelerators H100:8 → exit 1, nothing uploaded
def test_doctor_cli_accepts_openshift(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_doctor.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `checks.py` and the registration.
- [ ] **Step 4: Run** `uv run pytest tests/test_openshift_doctor.py tests/test_doctor*.py -q`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(doctor): openshift checks; preflight refuses over-cap requests`

---

### Task 11: Reconcile pass for OpenShift

**Files:**
- Create: `src/lab/openshift/reconcile.py`
- Modify: `src/lab/core.py` (`Lab.reconcile` runs the pass and merges its report and destroy outcomes)
- Test: `tests/test_openshift_reconcile.py`

**Interfaces:**
- Consumes: `real_kube_ops`/`KubeOps` (Task 6), `runs_dir_hash` (Task 4), `lab.attribution.attribute_jobs`, `JobStore`, `client.cancel_via_api` semantics (Task 8).
- Produces: `reconcile.openshift_pass(kube: KubeOps | None, store: JobStore, runs_dir: Path, *, apply: bool) -> dict`. Keys:
  - `openshift_pass`: `"ran" | "skipped: <why>"`. It is skipped when no kube config or namespace is set; an API error raises, never reports clean.
  - `openshift_orphans`: lab Jobs/pods whose job is **provably ours** (label `lab-runs-dir` == our hash **and** the job id is in this `runs/` or the index names this runs_dir) **and** whose local manifest is terminal.
  - `openshift_other_projects`, `openshift_unattributed`: reported, never touched.
  - `destroy_outcomes`: entries of `confirmed | failed | unknown`, through the same release semantics as `controller.release`.

  `Lab.reconcile`'s existing exit-code rules apply unchanged: orphans in a dry run → 3, a destroy not confirmed → 5.

- [ ] **Step 1: Write failing tests**

```python
def test_terminal_ours_with_live_pod_is_orphan_and_destroyed_on_apply(): ...
def test_label_hash_match_without_store_proof_is_unattributed(): ...  # incident 2026-08-20 rule
def test_other_runs_dir_is_other_project_never_destroyed(): ...
def test_active_job_is_not_orphan(): ...
def test_unconfirmed_destroy_exits_5(): ...
def test_skipped_without_kube_config(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_openshift_reconcile.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the pass and the merge.
- [ ] **Step 4: Run** `uv run pytest tests/test_openshift_reconcile.py tests/test_reconcile*.py -q`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(reconcile): OpenShift pass with ownership proof`

---

### Task 12: Docs, skill, packaging check, live test

**Files:**
- Create: `docs/guides/openshift-backend.md`. It covers setup, `window set`, submit, the checkpoint helper with a 15-line example, what pause and resume look like in `lab status`, the three close layers, cancel/reconcile, egress and mirrors, and limitations (single node; the deferred R2 queue isn't used).
- Modify: the skill under `src/lab/_scaffold/` (OpenShift triggers + usage)
- Modify: `CLAUDE.md` (*Key facts*: a short OpenShift entry)
- Modify: `docs/COMPATIBILITY.md` (new commands and flags; the `openshift` block in status; `gpu_release` outcome values may grow)
- Create: `tests/live/test_openshift_live.py` (`@pytest.mark.live_cloud`)
- Modify: `tests/test_packaging.py` (or wherever `-m packaging` builds the wheel): assert the wheel contains `lab/openshift/wrapper.py`, and that `import lab.backends.openshift` works in the clean venv **without** the extra

- [ ] **Step 1: Write the live test.**
  - Set a window that closes 25 minutes from now with `grace=5m` and `--gpus <model>=1`.
  - Submit `experiments/example_checkpoint.py`, created in this step: it counts to N, saves `{"i": i}` to `checkpoint_dir()` every second, honours `stop_requested()` → `exit_paused()`, and on `is_resume()` continues from the saved `i`.
  - Assert, in order:
    1. `running`
    2. `paused` with `paused_reason == "window_closed"` by close, and no lab pods in the namespace at close
    3. reopen the window → `running` with segment 2 resuming from the saved `i`
    4. `succeeded`, with `segments == 2` and `gpu_release_problems == []`
  - Then repeat with the controller scaled to 0 replicas before close: the pods are still gone by close (layers 2 and 3).
- [ ] **Step 2: Run** `uv run pytest -m packaging -q`. Expected: PASS. Then run `LAB_TEST_LIVE=1 uv run pytest tests/live/test_openshift_live.py -v` with the researcher logged in. Expected: PASS.
- [ ] **Step 3: Write the guide, skill, CLAUDE.md and COMPATIBILITY updates.**
- [ ] **Step 4: Run the full gates:** `uv run pytest -q && uv run mypy --strict src/lab && uv run ruff check`. Expected: all green.
- [ ] **Step 5: Commit**: `docs(openshift): guide, skill, compatibility; live and packaging tests`

---

## Cluster facts

*(Task 0, run 2026-12-02 against a **test** cluster: a Red Hat Developer Sandbox namespace. The researcher's internal H100 cluster has not been checked yet; re-run Task 0 there before the live GPU test. No hostnames, IPs or user names here.)*

- Kubernetes / OpenShift version: k8s 1.35 / OpenShift 4.22 (on AWS)
- RWX storage class available: yes, an EFS CSI class (name in `.env`); default class is EBS (RWO)
- Namespace rights gaps: none for the plan's needs; nodes not listable; only the `restricted-v2` SCC (no `anyuid`)
- GPU products and per-node counts: nodes not listable; **namespace GPU quota is 0** (sandbox), so GPU jobs cannot run here
- GPU node taints: not visible
- MIG in use: unknown
- Kueue installed: operator CRD present, no LocalQueue in the namespace
- Quotas (sandbox): requests.cpu 3, memory 14Gi for Terminating pods / 30Gi for long-running, PVC storage 80Gi, 10 PVCs, ephemeral 15Gi; pods must set cpu/memory limits
- Egress: ghcr.io image pull OK; PyPI, GitHub and download.pytorch.org reachable; no mirror needed here
- Pods run as an arbitrary UID with gid 0 (`restricted-v2`); `HOME` must be set to a writable path
- Image: `ghcr.io/astral-sh/uv:python3.12-bookworm-slim` (uv 0.9.30 at probe time); digest not pinned yet
- Login token lifetime: not checked (sandbox)
