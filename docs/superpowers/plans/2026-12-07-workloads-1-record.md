# Workloads, Plan 1: the record — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A workload exists in the OpenShift controller with one stable ID: it can be created,
appended to safely (request IDs, replays, conflicts, concurrent clients), sealed, and read back
(status, items, manifest) from any machine — without running anything yet (Plan 2 runs items).

**Architecture:** A new pure package `lab.openshift.workload` holds the model (ids, specs,
append requests, events, the folded state and its views) and a durable append-only ledger on the
controller's shared volume. A `WorkloadService` owns every workload in memory under locks and is
the only writer. New `/v1/workloads/...` routes on the controller's existing HTTP server expose
it. On the laptop, `ControllerClient` gains one method per route, `lab.workloads.Workloads`
carries the logic (code capture, bundle, preflight, pointer file, retries, wait), and
`lab workload ...` / MCP `workload_*` are thin shells over it.

**Tech Stack:** Python 3.12, pydantic v2, stdlib `http.server`, typer, FastMCP, pytest. uv.

**Spec:** `docs/superpowers/specs/2026-12-07-openshift-workloads-design.md`

## Global Constraints

- `uv run ruff check src tests` (line length 100) and `uv run mypy --strict src/lab` must pass.
  **Never run `ruff format`.**
- Tests never touch real infrastructure: no real kube, R2, DO or Vast client (the conftest
  refuses them). Use real-shaped ids: workload `w-YYYYMMDD-HHMMSS-xxxxxx`, job
  `YYYYMMDD-HHMMSS-xxxxxx`.
- CLI and MCP are thin shells over the library; `tests/test_cli_mcp_parity.py` must pass with
  every new command paired.
- stdout carries only JSON; diagnostics go to stderr.
- Nothing in `lab.openshift.workload` imports `kubernetes` (the package must import without the
  `openshift` extra; `uv run pytest -m packaging` pins this).
- Secrets (tokens) never appear in a spec, a ledger, a log line or an error message (FR-J1).
- **Durable before acknowledged:** every ledger event is written and `os.fsync`ed before the HTTP
  reply that reports it.
- Names: group IDs, parameter IDs and request IDs match `[A-Za-z0-9][A-Za-z0-9._:@+-]{0,127}`
  (no `/`, which separates the item key `<group_id>/<param_id>`).
- Defaults from the spec: `max_attempts` 3; `wait` poll floor 30 s.
- Run the suite with `uv run pytest -q -x -p no:cacheprovider` (the full suite takes minutes; run
  the task's own test file while iterating, the full suite before each commit).

## Review Focus

1. **A lost reply followed by a resend** must return the stored receipt with `replayed: true`
   and add nothing — including after a controller restart between the two (ledger reload).
   Pinned in Task 3 (`test_replay_after_reload_returns_original_receipt`).
2. **Two clients appending overlapping items at the same instant** must yield each logical item
   exactly once, and both receipts must account for every item they named. Pinned in Task 3
   (`test_concurrent_overlapping_appends_never_duplicate`).
3. **A torn last line in `ledger.jsonl`** (the controller killed mid-write) must not lose the
   workload: the torn tail is dropped, everything before it loads. A malformed line *in the
   middle* must refuse to load that workload (reported, never silently skipped). Pinned in
   Task 2.
4. **An id that could become a path** (`../x`, an absolute path, a NUL) in a workload id, group,
   parameter or request id must be refused with 400 before touching the filesystem. Pinned in
   Task 4 (`test_path_like_ids_are_refused`).
5. **A workload the controller cannot load** (unreadable `workload.json`, a ledger from a newer
   format) must not stop the controller or the other workloads; it shows as `broken` with the
   reason in `GET /v1/workloads`. Pinned in Task 3 (`test_one_broken_workload_does_not_block_others`).

---

## File Structure

| File | Responsibility |
|---|---|
| `src/lab/openshift/workload/__init__.py` | package docstring only |
| `src/lab/openshift/workload/model.py` | pure: ids/names, `WorkloadSpec`, `AppendRequest`, `Receipt`, `Item`, `Event`, `WorkloadState`, `plan_append`, `apply`, views |
| `src/lab/openshift/workload/ledger.py` | durable per-workload files: spec, events (fsync), snapshot, torn-tail repair, load |
| `src/lab/openshift/workload/service.py` | `WorkloadService`: registry, locks, create/bundle/append/seal/reads |
| `src/lab/openshift/workload/routes.py` | `/v1/workloads/...` request handling over the service |
| `src/lab/openshift/server.py` | modify: `POST` support, delegate `/v1/workloads` to `routes` |
| `src/lab/openshift/controller.py` (or wherever `make_server(` is called in production) | modify: build and load the service, pass it to `make_server` |
| `src/lab/openshift/client.py` | modify: `ControllerClient.workload_*` methods |
| `src/lab/backends/openshift.py` | modify: extract `build_ocp_bundle(...)` from `_bundle` |
| `src/lab/workloads.py` | laptop library: `Workloads` (create, append, reads, seal, list, wait), pointer files |
| `src/lab/core.py` | modify: `Lab.workloads` property |
| `src/lab/cli.py` | modify: `lab workload ...` typer group |
| `src/lab/mcp_server.py` | modify: `workload_*` tools |
| `src/lab/events/record.py` | modify: read-only actions gain `workload status/items/manifest/list` |
| `tests/test_workload_model.py`, `tests/test_workload_ledger.py`, `tests/test_workload_service.py`, `tests/test_workload_routes.py`, `tests/test_workloads_laptop.py`, `tests/test_workload_cli.py` | tests |
| `CHANGELOG.md` | an "Unreleased" entry |

---

### Task 1: The workload model (pure)

**Files:**
- Create: `src/lab/openshift/workload/__init__.py`, `src/lab/openshift/workload/model.py`
- Test: `tests/test_workload_model.py`

**Interfaces:**
- Consumes: `lab.openshift.gpus.GpuChoice`, `lab.models.CodeRef`.
- Produces (all in `lab.openshift.workload.model`):
  - `FORMAT: int = 1`; `WORKLOAD_ID_RE = re.compile(r"w-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")`;
    `NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,127}")`;
    `RECEIPT_KEYS_MAX = 1000`.
  - `check_name(value: str, what: str) -> str` (raises `ValueError(f"{what} {value!r} is not a valid name ...")`), `check_workload_id(value: str) -> str` (raises `ValueError`), `new_workload_id(at: datetime) -> str`.
  - `canonical_json(obj: Any) -> bytes` (`json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()`), `sha256_hex(data: bytes) -> str`.
  - `class ItemState(StrEnum)`: `queued`, `running`, `succeeded`, `failed`, `cancelled`; `TERMINAL_ITEM_STATES = frozenset({succeeded, failed, cancelled})`.
  - `class WorkloadPhase(StrEnum)`: `open`, `sealed`, `cancelled` (stored); `finished` is derived (below).
  - `class WorkloadSpec(BaseModel)`: `format: int = FORMAT`, `workload_id: str`, `name: str | None = None`, `project: str | None = None`, `runs_dir_hash: str`, `command: str`, `gpu: GpuChoice`, `cpus: int | None = None`, `memory: str | None = None`, `mounts: list[str] = []`, `secret_env: list[str] = []`, `max_workers: int` (≥1), `max_attempts: int = 3` (≥1), `code: CodeRef`, `uv_lock_sha256: str | None = None`, `lab_version: str`, `created_at: datetime`, `request_id: str | None = None`; method `digest() -> str` = `sha256_hex(canonical_json(model_dump(mode="json", exclude={"workload_id", "created_at"})))`. Validators: `workload_id` via `check_workload_id`, `request_id` via `check_name`.
  - `class ParamSet(BaseModel)`: `id: str`, `values: dict[str, Any]`; `values_digest() -> str` = `sha256_hex(canonical_json(values))`.
  - `class ItemsEntry(BaseModel)`: `group: str`, `params: list[str]` (non-empty, no duplicates).
  - `class AppendRequest(BaseModel)`: `request_id: str`, `params: list[ParamSet] = []`, `items: list[ItemsEntry] = []`; a validator refuses an empty request (no params and no items) and two `params` entries with the same id. `digest() -> str` = `sha256_hex(canonical_json(model_dump(mode="json")))`.
  - `class Receipt(BaseModel)`: `workload_id: str`, `request_id: str`, `digest: str`, `seq: int`, `accepted_at: datetime`, `groups_new: list[str]`, `groups_touched: int`, `params_new: list[str]`, `items_added: int`, `items_already_present: int`, `added: list[str]`, `added_truncated: bool`, `already_present: list[str]`, `already_present_truncated: bool`, `replayed: bool = False`.
  - `class Item(BaseModel)`: `key: str`, `group: str`, `param_id: str`, `state: ItemState = queued`, `added_seq: int`, `attempts: int = 0`, `last_reason: str | None = None`, `has_checkpoint: bool = False`, `accepted_attempt: int | None = None`.
  - `class Event(BaseModel)`: `format: int = FORMAT`, `seq: int`, `at: datetime`, `kind: str`, `data: dict[str, Any] = {}`.
  - `class WorkloadState(BaseModel)`: `spec: WorkloadSpec`, `phase: WorkloadPhase = open`, `paused: bool = False`, `last_seq: int = 0`, `params: dict[str, dict[str, Any]] = {}`, `groups: dict[str, int] = {}` (group → seq it first appeared), `items: dict[str, Item] = {}` (insertion order = acceptance order), `requests: dict[str, Receipt] = {}`, `sealed_at: datetime | None = None`.
  - `class AppendRefused(Exception)`: `status: int`, `message: str`.
  - `class AppendPlan(NamedTuple)`: `receipt: Receipt`, `new_params: dict[str, dict[str, Any]]`, `new_items: list[tuple[str, str]]` (group, param_id).
  - `plan_append(state: WorkloadState, req: AppendRequest, *, seq: int, at: datetime) -> AppendPlan` — pure; raises `AppendRefused`.
  - `apply(state: WorkloadState, ev: Event) -> None` — mutates; kinds `created`, `appended`, `sealed`; any other kind raises `ValueError(f"unknown event kind {kind!r} (written by a newer lab?)")`; `ev.seq != state.last_seq + 1` raises `ValueError`.
  - `item_key(group: str, param_id: str) -> str` → `f"{group}/{param_id}"`.
  - `counts(state) -> dict[str, int]` with keys `accepted, queued, running, succeeded, failed, cancelled`.
  - `effective_phase(state) -> str`: `"finished"` when phase is `sealed` and every item is terminal (a sealed workload with no items is finished), else `phase.value`.
  - `progress(state) -> str`: `"cancelled"` | `"finished"` | `"working"` (any item queued/running) | `"caught_up"`.
  - `status_view(state) -> dict[str, Any]`: keys `workload_id, name, phase` (effective), `paused, progress, intake` (`"open"` iff phase open) `, items` (counts) `, workers` (`{"limit": max_workers, "running": 0}`) `, last_event_seq, created_at, sealed_at, max_attempts, code` (CodeRef dump) `, lab_version`.
  - `item_view(state, item) -> dict[str, Any]`: `key, group, param_id, params_digest, state, attempts, last_reason, has_checkpoint, accepted_attempt, added_seq`.
  - `manifest_view(state) -> dict[str, Any]`: `workload_id, phase` (effective) `, complete` (effective phase `finished` and every item `succeeded`) `, code, uv_lock_sha256, item_count, items` (list of `item_view` plus `params: values`).

- [ ] **Step 1: Write the failing tests** in `tests/test_workload_model.py`:

```python
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
WID = "w-20261207-120000-abc123"

def spec(**kw) -> WorkloadSpec:  # helper used by later test files too (import it from here)
    base = dict(workload_id=WID, runs_dir_hash="h" * 16, command="uv run python w.py",
                gpu=GpuChoice("CPU", (), 0), max_workers=2,
                code=CodeRef(git_commit="a" * 40), lab_version="0.15.0.dev0", created_at=NOW)
    return WorkloadSpec(**(base | kw))

def fresh() -> WorkloadState:
    st = WorkloadState(spec=spec())
    apply(st, Event(seq=1, at=NOW, kind="created"))
    return st

def test_names_refuse_slashes_dots_and_empty():
    for bad in ["", "a/b", "../x", ".hidden", "a b", "x" * 129, "a\x00"]:
        with pytest.raises(ValueError):
            check_name(bad, "group")
    assert check_name("g-01.v2:x@y+z", "group") == "g-01.v2:x@y+z"

def test_workload_id_shape():
    assert check_workload_id(WID) == WID
    for bad in ["w-2026-1", "20261207-120000-abc123", "w-20261207-120000-ABC123"]:
        with pytest.raises(ValueError):
            check_workload_id(bad)
    assert WORKLOAD_ID_RE.fullmatch(new_workload_id(NOW))

def test_spec_digest_ignores_id_and_time_only():
    assert spec().digest() == spec(workload_id="w-20261207-120001-000000",
                                   created_at=NOW + timedelta(1)).digest()
    assert spec().digest() != spec(max_workers=3).digest()

def test_append_request_validation():
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1")  # empty
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", params=[ParamSet(id="p", values={"k": 1}),
                                               ParamSet(id="p", values={"k": 2})])
    with pytest.raises(ValidationError):
        AppendRequest(request_id="r1", items=[ItemsEntry(group="g", params=["p", "p"])])

def test_plan_append_adds_items_in_order_and_reports_new_groups_and_params():
    st = fresh()
    req = AppendRequest(request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
                        items=[ItemsEntry(group="g2", params=["p1"]),
                               ItemsEntry(group="g1", params=["p1"])])
    plan = plan_append(st, req, seq=2, at=NOW)
    assert plan.new_items == [("g2", "p1"), ("g1", "p1")]
    assert plan.receipt.groups_new == ["g2", "g1"] and plan.receipt.params_new == ["p1"]
    assert plan.receipt.items_added == 2 and plan.receipt.added == ["g2/p1", "g1/p1"]
    assert plan.receipt.digest == req.digest() and not plan.receipt.replayed

def test_existing_item_is_already_present_not_duplicated():
    st = fresh()
    r1 = AppendRequest(request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
                       items=[ItemsEntry(group="g1", params=["p1"])])
    apply_plan(st, plan_append(st, r1, seq=2, at=NOW))   # test helper: wraps the plan in an
                                                         # "appended" Event and applies it
    r2 = AppendRequest(request_id="r2", params=[ParamSet(id="p2", values={"k": 2})],
                       items=[ItemsEntry(group="g1", params=["p1", "p2"])])
    plan = plan_append(st, r2, seq=3, at=NOW)
    assert plan.new_items == [("g1", "p2")]
    assert plan.receipt.already_present == ["g1/p1"] and plan.receipt.groups_new == []

def test_param_value_conflict_and_unknown_param_are_refused():
    st = fresh()
    apply_plan(st, plan_append(st, AppendRequest(
        request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
        items=[ItemsEntry(group="g1", params=["p1"])]), seq=2, at=NOW))
    with pytest.raises(AppendRefused) as e:
        plan_append(st, AppendRequest(request_id="r2",
                                      params=[ParamSet(id="p1", values={"k": 9})]),
                    seq=3, at=NOW)
    assert e.value.status == 409 and "p1" in e.value.message
    with pytest.raises(AppendRefused) as e:
        plan_append(st, AppendRequest(request_id="r3",
                                      items=[ItemsEntry(group="g1", params=["nope"])]),
                    seq=3, at=NOW)
    assert e.value.status == 400 and "nope" in e.value.message

def test_sealed_workload_refuses_appends_and_seal_finishes_empty():
    st = fresh()
    apply(st, Event(seq=2, at=NOW, kind="sealed"))
    assert effective_phase(st) == "finished" and progress(st) == "finished"
    with pytest.raises(AppendRefused) as e:
        plan_append(st, AppendRequest(request_id="r1",
                                      params=[ParamSet(id="p", values={})]), seq=3, at=NOW)
    assert e.value.status == 409 and "sealed" in e.value.message

def test_receipt_key_lists_are_capped():
    st = fresh()
    items = [ItemsEntry(group=f"g{i}", params=["p"]) for i in range(RECEIPT_KEYS_MAX + 5)]
    plan = plan_append(st, AppendRequest(request_id="r", params=[ParamSet(id="p", values={})],
                                         items=items), seq=2, at=NOW)
    assert plan.receipt.items_added == RECEIPT_KEYS_MAX + 5
    assert len(plan.receipt.added) == RECEIPT_KEYS_MAX and plan.receipt.added_truncated

def test_apply_rejects_gaps_and_unknown_kinds():
    st = fresh()
    with pytest.raises(ValueError):
        apply(st, Event(seq=5, at=NOW, kind="sealed"))
    with pytest.raises(ValueError, match="newer lab"):
        apply(st, Event(seq=2, at=NOW, kind="teleported"))

def test_status_view_counts_and_progress():
    st = fresh()
    apply_plan(st, plan_append(st, AppendRequest(
        request_id="r1", params=[ParamSet(id="p1", values={"k": 1})],
        items=[ItemsEntry(group="g1", params=["p1"])]), seq=2, at=NOW))
    v = status_view(st)
    assert v["items"] == {"accepted": 1, "queued": 1, "running": 0, "succeeded": 0,
                          "failed": 0, "cancelled": 0}
    assert v["progress"] == "working" and v["intake"] == "open" and v["phase"] == "open"
    assert v["workers"] == {"limit": 2, "running": 0} and v["last_event_seq"] == 2
    m = manifest_view(st)
    assert m["complete"] is False and m["items"][0]["params"] == {"k": 1}
```

`apply_plan(st, plan)` is a test helper: `apply(st, Event(seq=plan.receipt.seq, at=plan.receipt.accepted_at, kind="appended", data=appended_data(plan)))`, where `appended_data(plan: AppendPlan) -> dict[str, Any]` is a **public** function in `model.py` (the service uses it too): `{"receipt": receipt.model_dump(mode="json"), "params": new_params, "items": [[g, p] for g, p in new_items]}`.

- [ ] **Step 2: Run** `uv run pytest tests/test_workload_model.py -q` — expect ImportError failures.
- [ ] **Step 3: Implement `model.py`** to the interfaces above. `apply("appended")` adds `data["params"]` to `state.params`, each `[group, param]` as an `Item` (group added to `state.groups` with this seq if new), and stores `Receipt.model_validate(data["receipt"])` in `state.requests` under its `request_id`. `apply("sealed")` sets `phase = sealed`, `sealed_at = ev.at`. `apply("created")` only advances `last_seq`. Every `apply` ends with `state.last_seq = ev.seq`. `plan_append` checks, in order: phase `sealed` → 409 `"workload {id} is sealed: it accepts no more work"`, phase `cancelled` → 409 `"... is cancelled ..."`; every `ParamSet` whose id is known with different `values` → 409 naming the id; every item's param id must be known or declared in this request → 400 naming it; items de-duplicated within the request (first occurrence wins).
- [ ] **Step 4: Run** `uv run pytest tests/test_workload_model.py -q` — all pass; `uv run mypy --strict src/lab/openshift/workload` and `uv run ruff check src/lab/openshift/workload tests/test_workload_model.py` clean.
- [ ] **Step 5: Commit** `feat(workload): the workload model -- ids, appends, events, views (pure)`.

---

### Task 2: The ledger on the volume

**Files:**
- Create: `src/lab/openshift/workload/ledger.py`
- Test: `tests/test_workload_ledger.py`

**Interfaces:**
- Consumes: Task 1's `WorkloadSpec`, `WorkloadState`, `Event`, `apply`, `FORMAT`; `lab._util.atomic_write_text`.
- Produces: `class LedgerError(Exception)`; `class Ledger` with:
  - `__init__(self, wdir: Path)`; attributes `spec_path` (`workload.json`), `events_path` (`ledger.jsonl`), `snapshot_path` (`snapshot.json`), `bundle_path` (`code.tar.gz`).
  - `write_spec(self, spec: WorkloadSpec) -> None` — exclusive create (`FileExistsError` if present), fsynced, via a temp file + `os.link`/`os.replace` so a reader never sees a torn spec.
  - `read_spec(self) -> WorkloadSpec` — `LedgerError` on unreadable/invalid, or `format > FORMAT` (`"written by a newer lab (format N)"`).
  - `append(self, ev: Event) -> None` — one JSON line + `\n`, `flush`, `os.fsync`; opens with `O_APPEND`.
  - `repair_tail(self) -> bool` — if the file's last byte is not `\n`, truncate to just after the last `\n` (fsync); returns whether it truncated.
  - `read_events(self, after_seq: int = 0) -> list[Event]` — every complete line parsed; a line that fails to parse **before** the last line → `LedgerError(f"ledger.jsonl line {n} is unreadable")`; an unterminated last line is ignored.
  - `write_snapshot(self, state: WorkloadState) -> None` — `atomic_write_text(snapshot_path, state.model_dump_json())`.
  - `load(self) -> WorkloadState` — `repair_tail()`; spec from `read_spec()`; start from the snapshot if it parses and its `spec.workload_id` matches (else from `WorkloadState(spec=spec)`, and a corrupt snapshot is ignored, never fatal); replay `read_events(after_seq=state.last_seq)` through `apply` (any `ValueError` → `LedgerError`).

- [ ] **Step 1: Write the failing tests:**
  - `test_events_roundtrip_and_fsync` — append three events, `read_events()` returns them in order; monkeypatch `os.fsync` to count calls: one per `append`.
  - `test_torn_tail_is_dropped_on_load` — write events 1–2, then raw-append `'{"seq": 3, "at"'` with no newline; `load()` gives `last_seq == 2`, `repair_tail()` already ran (the file now ends with `\n` and has two lines), and a following `append` of seq 3 loads cleanly.
  - `test_corrupt_middle_line_refuses_to_load` — lines 1, garbage, 3 → `LedgerError` mentioning `line 2`.
  - `test_snapshot_then_replay` — 5 events, snapshot after 3, 2 more appended; `load()` equals a full replay (compare `model_dump()`); a garbage `snapshot.json` still loads by full replay.
  - `test_newer_format_is_refused` — `workload.json` with `"format": 2` → `LedgerError` with `newer lab`.
  - `test_write_spec_is_exclusive` — second `write_spec` raises `FileExistsError`.
- [ ] **Step 2: Run** `uv run pytest tests/test_workload_ledger.py -q` — fail.
- [ ] **Step 3: Implement `ledger.py`.**
- [ ] **Step 4: Run** the file's tests, mypy, ruff — clean.
- [ ] **Step 5: Commit** `feat(workload): durable ledger -- fsynced events, snapshots, torn-tail repair`.

---

### Task 3: `WorkloadService` — the single writer

**Files:**
- Create: `src/lab/openshift/workload/service.py`
- Test: `tests/test_workload_service.py`

**Interfaces:**
- Consumes: Tasks 1–2.
- Produces: `SNAPSHOT_EVERY = 500`; `ITEMS_PAGE_MAX = 5000`; `ITEMS_PAGE_DEFAULT = 500`;
  `class WorkloadError(Exception)` with `status: int`, `message: str`;
  `class WorkloadService`:
  - `__init__(self, root: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC))` — workloads live under `root / "workloads" / <wid>`.
  - `load_all(self) -> None` — loads every subdirectory holding `workload.json`; a `LedgerError`/`OSError` for one records `self.broken[wid] = reason` and continues.
  - `put_bundle(self, wid: str, chunks: Iterable[bytes]) -> None` — 409 if the workload exists; streams to a temp file in the workload dir, fsync, rename to `code.tar.gz` (replacing an earlier, unclaimed upload).
  - `create(self, spec: WorkloadSpec) -> tuple[int, dict[str, Any]]` — returns `(201, {"workload_id": wid, "replayed": False})`; same `workload_id` already created with the same `spec.digest()` → `(200, {..., "replayed": True})`, different → `409`; `spec.request_id` already used by another workload with the same digest → `(200, {"workload_id": <that one>, "replayed": True})`, different digest → `409`; no bundle → `412` (`"upload the code bundle first"`). On success: `Ledger.write_spec`, append `Event(seq=1, kind="created")`, register in memory.
  - `append(self, wid: str, req: AppendRequest, *, client_digest: str | None) -> tuple[int, Receipt]` — `client_digest` given and `!= req.digest()` → `400`; `request_id` known: same digest → `(200, receipt with replayed=True)`, else `409` naming both digests; otherwise `plan_append` (`AppendRefused` → `WorkloadError(status, message)`), `Ledger.append` the `appended` event (data `appended_data(plan)`), `apply`, snapshot every `SNAPSHOT_EVERY` events, `(201, receipt)`.
  - `seal(self, wid: str) -> tuple[int, dict[str, Any]]` — `(200, {"workload_id", "phase", "already_sealed": bool})`; cancelled → 409.
  - `status(self, wid) -> dict[str, Any]` (`status_view`), `manifest(self, wid) -> dict[str, Any]`, `items(self, wid, *, states: set[ItemState] | None = None, group: str | None = None, limit: int = ITEMS_PAGE_DEFAULT, cursor: str | None = None) -> dict[str, Any]` → `{"items": [item_view...], "next_cursor": str | None, "total": <matching count>}`; the cursor is the decimal position in acceptance order after which to continue; `limit` outside `1..ITEMS_PAGE_MAX` → 400; a bad cursor → 400.
  - `list(self) -> list[dict[str, Any]]` — per workload `{"workload_id", "name", "phase", "progress", "items": counts}`, plus `{"workload_id", "broken": reason}` for each broken one.
  - Unknown wid → `WorkloadError(404, "no such workload")`; a broken wid → `WorkloadError(503, f"workload {wid} cannot be loaded: {reason}")`.
  - Locking: one `threading.Lock` for the registry (create, list, request-id map) and one per workload for its ledger and state; reads take the per-workload lock and return plain dicts (no shared mutable state escapes).

- [ ] **Step 1: Write the failing tests** (use `tmp_path`; the `spec()` helper from `test_workload_model`):
  - `test_create_requires_bundle_then_is_idempotent` — create before bundle → 412; after `put_bundle`, 201; same spec again → 200 replayed; same wid, different `max_workers` → 409; a different wid with the same `request_id` and same content → 200 with the *first* wid.
  - `test_append_replay_conflict_and_digest_check` — 201 then 200 `replayed=True` with an identical receipt apart from `replayed`; same `request_id` different content → 409 whose message contains both digests' first 12 chars; wrong `client_digest` → 400.
  - `test_replay_after_reload_returns_original_receipt` — append, build a **new** `WorkloadService` on the same root, `load_all()`, resend → 200 replayed, item count unchanged.
  - `test_concurrent_overlapping_appends_never_duplicate` — 8 threads, each appending a different `request_id` naming groups `g0..g49` × param `p` (all overlapping), started on a `threading.Barrier`; afterwards exactly 50 items, `sum(items_added) == 50`, and every receipt's `items_added + items_already_present == 50`.
  - `test_snapshot_written_every_n_events` — monkeypatch `SNAPSHOT_EVERY = 3`; after 7 events `snapshot.json` exists with `last_seq` 6; a reload equals the in-memory state.
  - `test_items_paging_and_filters` — 12 items over groups `a`, `b`; `limit=5` pages through with `next_cursor` until `None`, keys in acceptance order, no repeats; `group="a"` filters; `limit=0` → 400; `cursor="x"` → 400.
  - `test_one_broken_workload_does_not_block_others` — two workloads; corrupt one's `ledger.jsonl` middle line; a new service's `load_all()` loads the other; `list()` shows the broken one with a reason; `status(broken)` → 503.
  - `test_seal_then_append_refused` — seal → 200; seal again → 200 `already_sealed=True`; append → 409 mentioning sealed.
- [ ] **Step 2: Run** — fail.
- [ ] **Step 3: Implement `service.py`.**
- [ ] **Step 4: Run** the file's tests (the concurrency test loops its body 5 times on fresh roots, so one run exercises it repeatedly), mypy, ruff — clean.
- [ ] **Step 5: Commit** `feat(workload): WorkloadService -- idempotent create/append, seal, paged reads`.

---

### Task 4: Controller routes

**Files:**
- Create: `src/lab/openshift/workload/routes.py`
- Modify: `src/lab/openshift/server.py` (`make_server`: new keyword `workloads: WorkloadService | None = None`; `do_POST` dispatches to a new `_post`; `_get`, `_put`, `_post` first offer `parts` starting `["v1", "workloads"]` to `routes.handle`), the production caller of `make_server` (build `WorkloadService(<volume root>)`, `load_all()`, pass it; find it with `grep -n "make_server(" src/lab`).
- Test: `tests/test_workload_routes.py`

**Interfaces:**
- Consumes: Task 3's service; server internals `_Refuse`, `_json`, `_body`, `_chunks`, `_length`, `MAX_BUNDLE_BYTES`.
- Produces: `MAX_APPEND_BYTES = 64 << 20`; `handle(service: WorkloadService | None, method: str, parts: list[str], query: dict[str, list[str]], *, body: Callable[[int], bytes], chunks: Callable[[int], Iterator[bytes]], respond: Callable[[int, Any], None]) -> None` raising `WorkloadError` for refusals (the server maps it to `_Refuse(status, message)`), `pydantic.ValidationError` mapped to 400 with the field paths (same text shape as the jobs route's `invalid spec: ...`).
  Routes (paths after `/v1/workloads`):
  - `GET ` → `{"workloads": service.list()}`
  - `PUT /<wid>/bundle` (octet-stream, ≤ `MAX_BUNDLE_BYTES`) → 204
  - `PUT /<wid>` (JSON `WorkloadSpec`; `workload_id` must equal `<wid>` else 400) → create's status/body
  - `POST /<wid>/append` (JSON `{"request": AppendRequest, "digest": str}`, ≤ `MAX_APPEND_BYTES`) → `(status, receipt)`
  - `POST /<wid>/seal` → seal's status/body
  - `GET /<wid>` → status; `GET /<wid>/items?state=queued,failed&group=g&limit=N&cursor=C`; `GET /<wid>/manifest`
  - `service is None` → 404 `"this controller does not serve workloads"`; a `<wid>` failing `check_workload_id` → 400 before any filesystem access.

- [ ] **Step 1: Write the failing tests** — reuse the real-server rig pattern of `tests/test_openshift_server.py` (ephemeral port, urllib, token header) with `workloads=WorkloadService(tmp_path)`:
  - `test_full_flow_over_http` — PUT bundle (204), PUT spec (201), POST append (201), resend (200, `replayed`), GET status (`items.accepted == n`), GET items, POST seal, GET manifest.
  - `test_token_required` — every workload route without the token → 401.
  - `test_path_like_ids_are_refused` — `GET /v1/workloads/..%2Fx`, `PUT /v1/workloads/w-1/bundle`, an append whose group is `"../x"` or whose request id contains `/` → 400, and nothing is created under `tmp_path`.
  - `test_append_body_limit` — monkeypatch `routes.MAX_APPEND_BYTES = 100`; a larger body → 413.
  - `test_post_on_job_routes_still_405` — `POST /v1/jobs/<JID>/spec` → 405 (the new `do_POST` must not change the jobs API).
  - `test_server_without_service_answers_404` — `make_server(..., workloads=None)`; `GET /v1/workloads` → 404 with the message above.
- [ ] **Step 2: Run** — fail.
- [ ] **Step 3: Implement `routes.py` and wire `server.py` + the controller entry point.**
- [ ] **Step 4: Run** `uv run pytest tests/test_workload_routes.py tests/test_openshift_server.py tests/test_openshift_controller.py -q`, mypy, ruff — clean.
- [ ] **Step 5: Commit** `feat(workload): controller routes under /v1/workloads`.

---

### Task 5: The laptop library

**Files:**
- Modify: `src/lab/openshift/client.py` (`ControllerClient` methods), `src/lab/backends/openshift.py` (extract the bundle builder), `src/lab/core.py` (`Lab.workloads`)
- Create: `src/lab/workloads.py`
- Test: `tests/test_workloads_laptop.py`

**Interfaces:**
- Consumes: routes (Task 4), model (Task 1).
- Produces:
  - `ControllerClient.workload_upload_bundle(wid: str, data: bytes) -> None`, `workload_create(spec: WorkloadSpec) -> dict[str, Any]`, `workload_append(wid: str, request: dict[str, Any], digest: str) -> dict[str, Any]`, `workload_seal(wid: str) -> dict[str, Any]`, `workload_status(wid: str) -> dict[str, Any]`, `workload_items(wid: str, *, states: list[str] | None = None, group: str | None = None, limit: int | None = None, cursor: str | None = None) -> dict[str, Any]`, `workload_manifest(wid: str) -> dict[str, Any]`, `workload_list() -> list[dict[str, Any]]`. The client's `_json` must use `POST` for append/seal (the transport passes any method through).
  - `lab.backends.openshift.build_ocp_bundle(repo: Path, home: Path, *, git_commit: str, git_dirty: bool, label: str) -> bytes` — the body of today's `OpenShiftBackend._bundle`, which now calls it (`label` replaces `manifest.job_id` in messages). Behaviour of `_bundle` unchanged.
  - `lab.workloads`:
    - `class WorkloadPointer(BaseModel)`: `workload_id`, `context: str | None`, `namespace: str`, `api_host: str | None`, `name: str | None`, `created_at: datetime`. Stored at `<home>/workloads/<wid>.json`.
    - `class WaitTimeout(LabError)` carrying `status: dict[str, Any]`.
    - `class Workloads`:
      - `__init__(self, backend: OpenShiftBackend, *, preflight: Callable[[str, ResourceRequest], None] | None = None, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic)`.
      - `create(self, *, command: str, resources: ResourceRequest, max_workers: int, max_attempts: int = 3, name: str | None = None, request_id: str | None = None, allow_dirty: bool = True, preflight: bool = True) -> dict[str, Any]` — returns `{"workload_id", "replayed", "context", "namespace"}`.
      - `append(self, wid: str, request: dict[str, Any]) -> dict[str, Any]` — validates with `AppendRequest.model_validate` (a `ValidationError` becomes a `LabError` naming the fields), sends `digest`, retries **once** on `ControllerUnavailable` (safe: same request id), returns the receipt dict.
      - `status`, `items`, `manifest`, `seal` (same signatures as the client methods, minus nothing), `list(self) -> list[dict[str, Any]]` (the controller's list; each row gains `"local": True` when a pointer exists here).
      - `wait(self, wid: str, *, until: Literal["caught_up", "finished"], timeout_s: float | None = None, poll_s: float = 30.0) -> dict[str, Any]` — polls `status` every `max(poll_s, 30.0)` seconds until `progress == until` (`finished` also accepts `cancelled`, returning it; `caught_up` also accepts `finished`); a `ControllerUnavailable` during a poll is "no news yet" (stderr note, keep waiting); past `timeout_s` raises `WaitTimeout` with the last status.
    - Client resolution: a pointer → `ocp_client.client_for_job(wid, JobTarget(context, namespace, api_host))`; no pointer → the backend's own client (`LAB_OCP_CONTEXT`/current context). **The ID alone is enough** to read a workload created elsewhere.
  - `create` steps: validate `max_workers >= 1`, `max_attempts >= 1`; run `preflight("openshift", resources)` unless `preflight=False` (a refusal propagates); capture code like `Lab.submit` (`is_dirty`; dirty and `not allow_dirty` → `LabError`; dirty → `capture_diff(repo, <home>/workloads/<wid>/)` gives `diff_ref`; `CodeRef(...).assert_fail_closed()`); `uv_lock_sha256` from `uv_lock_sha256(repo / "uv.lock")` (missing → `LabError` with the same wording as submit); `wid = new_workload_id(now())`; build `WorkloadSpec` (gpu via `lab.openshift.gpus.resolve(resources.accelerators)`, mounts/secret_env from `resources.openshift`, `project=current_project() or ""`, `runs_dir_hash=runs_dir_hash(home)`); `workload_upload_bundle` then `workload_create`; write the pointer for the wid the controller answers with; `lab.attribution.record_job(wid, project=..., runs_dir=home)`.
  - `Lab.workloads` (property in `core.py`): builds `Workloads(self.backend, preflight=<calls lab.doctor.preflight with the backend's context_pin, raising LabError on blocking results exactly like Lab.preflight>)` when `self.backend.name == "openshift"`, else raises `LabError("workloads run on --backend openshift only")`.

- [ ] **Step 1: Write the failing tests** with a `ServiceClient` fake implementing the `workload_*` methods by calling a real `WorkloadService(tmp_path / "vol")` directly (status/receipt passthrough, `WorkloadError` → `ControllerError(status, message)`), injected via `OpenShiftBackend(home, repo, client_factory=lambda: fake)`; use `core_fixtures.make_repo` for a committed repo with `uv.lock`:
  - `test_create_writes_pointer_and_index_and_uploads_bundle` — returns a `w-...` id; `<home>/workloads/<wid>.json` exists; the service has the bundle and spec; `record_job` was called (monkeypatch it).
  - `test_dirty_tree_refused_with_no_dirty` — dirty repo + `allow_dirty=False` → `LabError`.
  - `test_append_retries_once_on_lost_reply` — fake raises `ControllerUnavailable` *after* the service applied the first call; the retry returns `replayed=True`; items counted once.
  - `test_append_validation_error_names_fields` — a request with a group `"a/b"` → `LabError` containing `group`.
  - `test_reads_work_from_id_alone` — delete the pointer file; `status(wid)` still works through the default client.
  - `test_wait_until_caught_up_and_timeout` — fake clock/sleep; a status sequence `working, working, caught_up` returns after two sleeps of 30 s each; `poll_s=1` is floored to 30; a `ControllerUnavailable` mid-way is skipped; never reaching it raises `WaitTimeout` with the last status.
  - `test_preflight_refusal_blocks_create` — a preflight that raises `LabError("quota 0")` → nothing uploaded.
  - `test_build_ocp_bundle_is_what_submit_uploads` — the existing `tests/test_openshift_backend.py` bundle tests still pass unchanged (run them).
- [ ] **Step 2: Run** — fail.
- [ ] **Step 3: Implement** the client methods, `build_ocp_bundle`, `lab/workloads.py`, `Lab.workloads`.
- [ ] **Step 4: Run** `uv run pytest tests/test_workloads_laptop.py tests/test_openshift_backend.py -q`, mypy, ruff — clean.
- [ ] **Step 5: Commit** `feat(workload): laptop library -- create, append with replay-safe retry, reads, wait`.

---

### Task 6: CLI and MCP surface

**Files:**
- Modify: `src/lab/cli.py`, `src/lab/mcp_server.py`, `src/lab/events/record.py`, `tests/test_cli_mcp_parity.py`, `CHANGELOG.md`
- Test: `tests/test_workload_cli.py`

**Interfaces:**
- Consumes: `Lab.workloads` (Task 5).
- Produces — CLI group `workload_app = typer.Typer(help="Growing, tracked sets of work items on OpenShift.", no_args_is_help=True)`, `app.add_typer(workload_app, name="workload")`, each command building `_lab("openshift")` and emitting JSON via `_emit`:
  - `create --command/-c TEXT (required) --max-workers INT (required) [--accelerators] [--cpus INT] [--memory TEXT] [--mount TEXT (repeatable)] [--secret-env TEXT (repeatable)] [--max-attempts INT=3] [--name] [--request-id] [--no-dirty] [--no-preflight]` (resources resolved through `resolve_backend_profile("openshift", ResourceRequest(...))` exactly as `submit` does for these flags)
  - `append WID --file PATH [--request-id TEXT]` (`--request-id` fills or must equal the file's `request_id`; mismatch → exit 2)
  - `status WID`, `items WID [--state TEXT] [--group TEXT] [--limit INT] [--cursor TEXT]`, `manifest WID`, `seal WID`, `list`
  - `wait WID --until caught-up|finished [--timeout DURATION] [--poll DURATION=30s]` — exit 0 reached, **1** on timeout (prints the last status JSON), 2 bad args; durations parsed with the existing duration parser `lab wait` uses.
  - Errors: `LabError` → stderr message + `_fail(1, ...)` the way existing commands do; a 409 conflict exits 1 with `{"error": ...}` on stdout.
- MCP tools (same parameter names/defaults as the CLI options, underscores): `workload_create`, `workload_append(workload_id, request: dict)` *(the MCP tool takes the request object; the CLI takes `--file` — list this difference on the parity test's allow-list with that reason)*, `workload_status`, `workload_items`, `workload_manifest`, `workload_seal`, `workload_list`, `workload_wait`.
- `PAIRS` gains each `workload_x: "workload x"`.
- `_READ_ONLY_ACTIONS` gains `"workload status"`, `"workload items"`, `"workload manifest"`, `"workload list"`.

- [ ] **Step 1: Write the failing tests** — `tests/test_workload_cli.py` using typer's `CliRunner` with `cli._lab` monkeypatched to return a `Lab` over the Task 5 fake: `create` emits the id JSON; `append --file` with a request file; resend prints `"replayed": true`; `--request-id` mismatch exits 2; `wait --until caught-up --timeout 1s` on a working workload exits 1 with the status JSON on stdout (fake clock); `status` output parses as JSON and nothing else is on stdout. Parity test passes with the new pairs.
- [ ] **Step 2: Run** — fail.
- [ ] **Step 3: Implement** the CLI group, MCP tools, read-only actions, parity entries; add a `CHANGELOG.md` "Unreleased" entry: *Workloads (OpenShift): `lab workload create/append/status/items/manifest/seal/list/wait` — one ID for a growing set of work items, replay-safe appends; execution lands in the next change.*
- [ ] **Step 4: Run** the whole suite `uv run pytest -q -x -p no:cacheprovider`, `uv run pytest -m packaging -q`, mypy, ruff — clean.
- [ ] **Step 5: Commit** `feat(workload): lab workload CLI and MCP tools`.
