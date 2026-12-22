# Live tasks and powchain Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fleet tasks that change while they run (a referee on the laptop judges messages from
running tasks and publishes a shared value back to them), the powchain benchmark as their first
user, and the proof-of-concept series of live runs with a report.

**Architecture:** Approach A of the spec: the referee runs inside the laptop's fleet loop. Up:
task -> `LAB_LIVE_OUT` file -> worker PUTs the attempt's outbox to R2 -> the loop reads outboxes
every `live_poll_s` -> referee. Down: the loop PUTs `fleet/<run>/live/state.json` -> workers GET it
every `live_poll_s` -> `LAB_LIVE_IN` file -> task. A pure module `lab.fleet.live` owns parsing,
the referee call, versions, persistence and timings; `loop.py` and `worker.py` only move bytes.
`experiments/powchain` is its own uv project (stdlib referee/verifier, CuPy/NVRTC kernel).

**Tech Stack:** Python 3.12 (lab), stdlib-only worker (3.10+), pydantic models, boto3-shaped
R2 store, CuPy 14 + NVRTC for the kernel, pytest.

**Spec:** `docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md` (approved 2026-12-21,
bf1353d). Read sections 2-5 before any task; section numbers below refer to it.

## Global Constraints

- `ruff check` (line length 100) and `mypy --strict` on `src/lab` pass; **never run `ruff format`**.
- Tests never touch real infrastructure (fakes for R2 and providers; conftest refusals). No local
  GPU computation: kernels run only on rented machines; local tests use the CPU reference.
- CLI and MCP are thin shells over `lab.core.Lab`; `tests/test_cli_mcp_parity.py` must pass.
- A run without `--referee` makes no extra R2 calls, writes no live files, its assignments and
  spec digest are byte-identical to today's, and its tasks see neither `LAB_LIVE_IN` nor
  `LAB_LIVE_OUT` (3.8).
- `lab/fleet/worker.py` stays standard-library only, Python >= 3.10.
- Every log line and error text the loop writes goes through the existing `_log`/`_err`/`scrub`
  path; message payloads are untrusted (3.9).
- Secrets never in repo, logs or manifests; machines get only pre-signed links.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Live spending: $100 hard for the whole phase. Never touch rentals, droplets or runs this work
  did not create (`lab-scheduler-scheduler`, `barak-sim-do-*` and other experiments are not ours);
  Vast API calls at least 2 s apart; no `lab reconcile --apply`; no SkyPilot server restart; no
  push, merge or release.
- Never read `.env`, credential files, `install/auth/`, `pull-secret.json`; API key files only
  inside scripts via `*_API_KEY_FILE`.

## Review Focus

1. **A malformed, huge or hostile outbox** (not JSON, a non-object payload, 10,000 lines, a 6 MB
   body, lines over 4 KB) must never crash the loop or reach a log raw: it is truncated or
   dropped and counted. Test in Task 3 (`test_parse_outbox_hostile_inputs`) and Task 5.
2. **The same message arriving twice** (outbox re-read after an ETag miss, then again from the
   result archive, then again after a loop restart) is given to the referee exactly once. Tests
   in Task 3 (`test_deliver_is_exactly_once_across_restart`) and Task 5.
3. **The referee hanging or raising** stops the run `failed` with the fault named, without a
   strike, and leaves no machine running. Tests in Task 3 and Task 5.
4. **A static run** is untouched: no `live/` key in R2, no `live_` field in any assignment, the
   pin of decisions unchanged. Test in Task 5 (`test_static_run_is_byte_identical`).
5. **A task started after many swaps** must start on the current v, not v_0 (the worker writes
   `LAB_LIVE_IN` before starting it), and the verifier must not reject it for not starting at
   v_0. Tests in Task 4 and Task 9.

---

## Rulings made while planning (spec silent or ambiguous)

- R-P1 `params` = every override key whose value is the same in every task of the run
  (`run_params(spec.tasks)`), values as strings. No new spec field (3.1 allows this).
- R-P2 Down latency in `lab status` is publish -> the worker wrote `LAB_LIVE_IN` (the lab's
  part); the task's own switch time (<= one kernel launch) is in powchain's result switch log and
  added by the report. Up latency is the worker reading the line -> the referee's verdict; the
  task's write -> read part (<= 1 s) is in the payload's `found_at`.
- R-P3 Outbox reads use a conditional GET (`If-None-Match` with the last ETag): a 304 is
  "unchanged". The loop's R2 clock offset comes from the `Date` header of those reads and of the
  state PUT.
- R-P4 Result-archive messages (3.3.4) are read inside the result check after the files match
  their sha256, before the verifier, and delivered on the next live pass whatever the verdict
  (the referee re-checks every claim).
- R-P5 The verifier cannot know the chain, so it checks the switch log starts at v_0 only for a
  task that started without `LAB_LIVE_IN`; membership of every v in the chain is checked by
  `check_chain.py` after the run (it reads the solutions and every result's switch log).
- R-P6 powchain numbers groups i = 1..N and keys j = 1..M_i (the spec's notation).
- R-P7 The worker does not start a live task until it has read the live state once (retrying
  while the assignment is still its own).
- R-P8 The goal stop is `_Stop(JobState.succeeded, "goal reached: <reason>")`; `_record_end`
  formats `goal reached: <reason>; k/n tasks verified, the rest not needed`.

## File Structure

| File | Responsibility |
|---|---|
| `src/lab/storage.py` (modify) | `CondRead`, `R2Store.get_if_changed`, `R2Store.put_bytes_dated` |
| `tests/fakes/fake_s3.py` (modify) | ETags, `IfNoneMatch` -> 304, `Date` header from an injectable clock |
| `src/lab/fleet/coord.py` (modify) | live keys and reads/writes on `FleetStore` |
| `src/lab/fleet/model.py` (modify) | `FleetSpec.referee/live_poll_s`, `Assignment` live fields, `LiveRuntime` |
| `src/lab/fleet/live.py` (create) | messages, limits, params, referee call, versions, persistence, timings, R2 clock |
| `src/lab/fleet/worker.py` (modify) | `LiveChannel`: live files, outbox PUT, state GET, Date offset |
| `src/lab/fleet/loop.py` (modify) | load referee, publish v0, live pass, archive messages, goal/fault ends, persist, live block |
| `src/lab/core.py`, `cli.py`, `mcp_server.py` (modify) | `--referee`, `--live-poll-s` |
| `experiments/powchain/` (create) | `derive.py`, `powchain.py`, `referee.py`, `verify.py`, `check_chain.py`, `keytable.py`, `powchain.cu`, `gpu_powchain.py`, `gpu_probe.py`, tests |
| `scripts/powchain_report.py` (create) | turns a run's files into the report tables |
| `docs/guides/fleet.md`, `CHANGELOG.md`, `CLAUDE.md` (modify) | live tasks docs |
| `research/20-live-tasks/` (create) | per-run analyses and `report.md` |

---

## Phase A: build

### Task 1: R2 conditional reads, dated writes and the live keys

**Files:**
- Modify: `src/lab/storage.py`, `tests/fakes/fake_s3.py`, `src/lab/fleet/coord.py`
- Test: `tests/test_storage.py` (or the existing storage test module), `tests/test_fleet_coord.py`

**Interfaces:**
- Produces:
  - `lab.storage.CondRead` (frozen dataclass): `status: Literal["missing", "unchanged", "changed"]`,
    `data: bytes | None`, `etag: str | None`, `server_time: datetime | None` (the response's
    `Date`, UTC-aware).
  - `R2Store.get_if_changed(key: str, etag: str | None, *, max_bytes: int) -> CondRead`
    (boto3 `get_object(IfNoneMatch=etag)`; a 304/`NotModified` error -> `unchanged`; NoSuchKey ->
    `missing`; over `max_bytes` raises `ObjectTooLarge` like `get_bytes`).
  - `R2Store.put_bytes_dated(key: str, data: bytes) -> datetime | None` (the PUT response's
    `Date`).
  - `lab.fleet.coord.LIVE_OUTBOX_MAX_BYTES = 6 << 20`.
  - `FleetStore.live_state_key() -> "fleet/<run>/live/state.json"`,
    `live_outbox_key(task_id, attempt) -> "fleet/<run>/live/out/<task_id>/<attempt>.json"`,
    `live_referee_key() -> "fleet/<run>/live/referee.json"`,
    `live_log_key() -> "fleet/<run>/live/log.jsonl"`.
  - `FleetStore.write_live_state(doc: Mapping[str, Any]) -> datetime | None` (JSON, sorted keys).
  - `FleetStore.read_outbox(task_id: str, attempt: int, etag: str | None) -> CondRead`.
  - `FleetStore.write_live_referee(text: str) -> None`,
    `FleetStore.append_live_log(lines: Sequence[str]) -> None` (read-modify-write like
    `append_decisions`; the loop is the sole writer).
  - `FakeS3(now: Callable[[], float] | None = None)`: every object gets an ETag (quoted md5 hex);
    `get_object(..., IfNoneMatch=...)` raises an error whose code is `"304"` when it matches;
    responses carry `ResponseMetadata.HTTPHeaders.date` (RFC 7231, from `now`, default
    `time.time`) and `ETag`.

- [ ] **Step 1: Write failing tests**

```python
def test_get_if_changed_missing_changed_unchanged(fake_r2):
    r = fake_r2.get_if_changed("a", None, max_bytes=100)
    assert r.status == "missing" and r.data is None
    fake_r2.put_bytes("a", b"one")
    r1 = fake_r2.get_if_changed("a", None, max_bytes=100)
    assert (r1.status, r1.data) == ("changed", b"one") and r1.etag
    assert fake_r2.get_if_changed("a", r1.etag, max_bytes=100).status == "unchanged"
    fake_r2.put_bytes("a", b"two")
    assert fake_r2.get_if_changed("a", r1.etag, max_bytes=100).data == b"two"

def test_get_if_changed_caps_size(fake_r2):
    fake_r2.put_bytes("big", b"x" * 101)
    with pytest.raises(ObjectTooLarge):
        fake_r2.get_if_changed("big", None, max_bytes=100)

def test_server_time_comes_from_the_date_header():  # FakeS3(now=lambda: 1_800_000_000.0)
    ...  # put_bytes_dated(...) == datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc); get_if_changed(...).server_time equal

def test_live_keys_and_outbox_read(fake_fleet_store):
    assert fake_fleet_store.live_outbox_key("t0001", 2) == f"fleet/{RUN}/live/out/t0001/2.json"
    ...  # write via r2.put_bytes, read_outbox returns changed then unchanged with its etag
```

- [ ] **Step 2: Run them and see them fail** — `uv run pytest tests/test_fleet_coord.py -k live -q`
  plus the storage tests: FAIL (attributes missing).
- [ ] **Step 3: Implement** the interfaces above. Parse `Date` with
  `email.utils.parsedate_to_datetime`; a missing or unparsable header is `None`.
- [ ] **Step 4: Run** `uv run pytest tests/test_fleet_coord.py tests/test_storage.py -q` (and any
  test module that builds `FakeS3`): PASS. `uv run mypy --strict src/lab` and `uv run ruff check
  src tests`: clean.
- [ ] **Step 5: Commit** `feat(fleet): conditional R2 reads, dated writes and live keys`.

### Task 2: Wire models for live runs

**Files:**
- Modify: `src/lab/fleet/model.py`
- Test: `tests/test_fleet_model.py`

**Interfaces:**
- Produces:
  - `FleetSpec.referee: str | None = None`; `FleetSpec.live_poll_s: float = Field(2.0, ge=1.0,
    le=60.0)`; both added to `DIGEST_DEFAULTS` (`"referee": None, "live_poll_s": 2.0`).
  - `Assignment.live_state_url: str | None = None`, `Assignment.live_outbox_put_url: str | None =
    None`, `Assignment.live_poll_s: float | None = None`; a wrap serializer leaves each of the
    three out while `None` (same pattern as `FleetRuntime._omit_empty_providers`).
  - `LiveLatency(BaseModel)`: `n: int = 0`, `median_s: float | None = None`,
    `max_s: float | None = None`.
  - `LiveRuntime(BaseModel)`: `version: int = 0`, `messages: int = 0`, `dropped: int = 0`,
    `done: bool = False`, `reason: str | None = None`, `summary: dict[str, Any] = {}`,
    `down_s: LiveLatency`, `up_s: LiveLatency`, `pass_s: LiveLatency` (each defaulting empty).
  - `FleetRuntime.live: LiveRuntime | None = None`, left out of the serialised form while `None`
    (extend `_omit_empty_providers`).

- [ ] **Step 1: Write failing tests**

```python
def test_static_spec_digest_unchanged():
    # PINNED_DIGEST: this exact spec's digest computed BEFORE the change (run it on HEAD first)
    assert _spec().digest() == PINNED_DIGEST

def test_live_spec_digest_differs():
    assert _spec(referee="experiments/powchain/referee.py:referee").digest() != _spec().digest()

def test_live_poll_bounds():
    with pytest.raises(ValidationError): _spec(live_poll_s=0.5)
    with pytest.raises(ValidationError): _spec(live_poll_s=61)

def test_static_assignment_has_no_live_fields():
    assert not any(k.startswith("live_") for k in json.loads(_assignment().model_dump_json()))

def test_live_assignment_round_trips():
    a = _assignment(live_state_url="u1", live_outbox_put_url="u2", live_poll_s=2.0)
    assert Assignment.model_validate_json(a.model_dump_json()) == a

def test_fleet_runtime_omits_live_when_none_and_shows_it_when_set(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fleet_model.py -q`: the new tests FAIL.
- [ ] **Step 3: Implement** the fields and serializers.
- [ ] **Step 4: Run** `uv run pytest tests/test_fleet_model.py tests/test_fleet_loop.py
  tests/test_fleet_worker.py -q`, mypy, ruff: PASS/clean (the worker test pins that what the worker
  writes validates as these models; it must still pass).
- [ ] **Step 5: Commit** `feat(fleet): live fields on the spec, assignment and runtime`.

### Task 3: `lab.fleet.live`, the pure core

**Files:**
- Create: `src/lab/fleet/live.py`
- Test: `tests/test_fleet_live.py`

**Interfaces:**
- Consumes: `FleetTask` (Task 2 models), `LiveRuntime`, `LiveLatency`.
- Produces (all in `lab.fleet.live`):
  - Constants: `LIVE_LINE_MAX_BYTES = 4096`, `LIVE_MAX_MESSAGES = 1000`,
    `REFEREE_TIMEOUT_S = 10.0`, `LIVE_IN_NAME = "live_in.json"`, `LIVE_OUT_NAME =
    "live_out.jsonl"`, `GOAL_PREFIX = "goal reached"`.
  - `@dataclass(frozen=True) class Message`: `task_id: str`, `attempt: int`, `machine: str`,
    `seq: int` (1-based line number in `LAB_LIVE_OUT`), `read_at: datetime | None` (R2 clock),
    `received_at: datetime` (R2 clock), `payload: dict[str, Any]`; `ident -> tuple[str, int,
    int]`; `to_referee() -> dict` = `{"task_id", "attempt", "machine", "seq", "received_at"
    (ISO), "payload"}`.
  - `@dataclass(frozen=True) class Outbox`: `messages: list[Message]`, `seen: list[tuple[int,
    datetime]]` (version, when the worker wrote it, R2 clock), `dropped: int`,
    `clock_offset_s: float | None`.
  - `parse_outbox(raw: bytes, *, task_id: str, attempt: int, machine: str, received_at:
    datetime) -> Outbox` — never raises. Wire format (written by Task 4's worker):
    `{"task_id", "attempt", "machine", "clock_offset_s", "messages": [{"seq", "read_at",
    "payload"}], "seen": [{"version", "at"}], "dropped", "final"}`. An outbox whose
    `task_id`/`attempt` differ from the key's is empty with `dropped` = its message count.
    Messages with a non-object payload, a seq < 1 or > `LIVE_MAX_MESSAGES`, a payload whose
    compact JSON is over `LIVE_LINE_MAX_BYTES`, or a duplicate seq are dropped and counted.
  - `parse_live_lines(data: bytes, *, task_id, attempt, machine, received_at) -> tuple[list[Message],
    int]` — the archive's `live_out.jsonl` under the same rules and numbering (only complete
    lines; line n -> seq n; at most the first `LIVE_MAX_MESSAGES` lines), `read_at=None`.
  - `run_params(tasks: Sequence[FleetTask]) -> dict[str, str]` (R-P1).
  - `class RefereeFault(Exception)`.
  - `@dataclass(frozen=True) class RefereeReply`: `state: dict`, `public: dict`, `verdicts:
    list[dict]`, `done: bool`, `reason: str`, `summary: dict`.
  - `call_referee(fn: Callable[..., Any], state: dict | None, messages: list[dict], params:
    dict[str, str], *, timeout_s: float = REFEREE_TIMEOUT_S) -> RefereeReply` — runs `fn` in a
    daemon thread, joins with the timeout; raises `RefereeFault` naming the cause when `fn`
    raises, times out, or returns anything but a dict with exactly those six keys of those types,
    with `len(verdicts) == len(messages)`, each value JSON-serialisable.
  - `class R2Clock`: `observe(server_time: datetime | None, local: datetime) -> None` (keeps the
    median offset of the last 15 samples), `to_r2(local: datetime) -> datetime`,
    `offset_s: float | None`.
  - `@dataclass(frozen=True) class PassResult`: `published: dict[str, Any] | None` (the new R2
    `state.json` doc when the public part changed), `done: bool`, `reason: str`.
  - `class LiveRun`:
    - `@classmethod open(job_dir: Path, fn: Callable[..., Any], params: dict[str, str], now:
      datetime) -> LiveRun` — loads `job_dir/live/state.json` if present, rebuilding the
      delivered-id set from `job_dir/live/log.jsonl`; otherwise calls the referee with
      `(None, [], params)` and starts at version 0. Raises `RefereeFault` on a bad initial call.
    - attributes `version: int`, `public: dict`, `done: bool`, `reason: str`, `summary: dict`.
    - `state_doc(published_at: datetime) -> dict` = `{"version", "public", "published_at"}`
      (ISO); records `published_at` per version for the latency figures.
    - `deliver(messages: list[Message], now: datetime) -> PassResult` — drops ids already
      delivered, orders the rest by `(received_at, task_id, attempt, seq)`, calls the referee once
      (none when nothing is new), bumps `version` only when `public` changed, writes
      `live/state.json` (atomic: `lab._util.atomic_write_text`) and appends one line to
      `live/log.jsonl`: `{"at", "version", "ids", "verdicts", "read_at", "received_at", "done",
      "reason"}`. Raises `RefereeFault` (state unchanged, nothing logged). After `done` it
      delivers nothing more.
    - `note_seen(machine: str, seen: list[tuple[int, datetime]]) -> None` (down latency per
      (machine, version), first sighting only) and `note_pass(seconds: float) -> None`.
    - `log_lines_since(n: int) -> list[str]` (for the R2 mirror) and `referee_json() -> str`.
    - `runtime() -> LiveRuntime` (medians and maxima over all samples so far).

- [ ] **Step 1: Write failing tests** (a tiny counting referee defined in the test module:
  `public = {"n": count of messages with payload {"bump": true}}`, `done` when n reaches 3):

```python
def test_open_starts_at_version_zero_and_persists(tmp_path): ...
def test_deliver_bumps_version_only_when_public_changes(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0)
    assert run.deliver([msg(seq=1, payload={"bump": False})], T1).published is None
    res = run.deliver([msg(seq=2, payload={"bump": True})], T2)
    assert res.published["version"] == 1 and run.version == 1
def test_deliver_is_exactly_once_across_restart(tmp_path):
    run = LiveRun.open(tmp_path, counting, {}, T0); run.deliver([msg(seq=1)], T1)
    again = LiveRun.open(tmp_path, counting, {}, T2)
    assert again.deliver([msg(seq=1), msg(seq=2)], T3)  # the referee sees only seq 2 (spy)
def test_done_stops_delivery(tmp_path): ...
def test_referee_faults(tmp_path):  # raises / returns None / missing key / wrong verdict count / sleeps 0.5 s with timeout_s=0.1
    for fn in (raiser, returns_none, missing_key, short_verdicts):
        with pytest.raises(RefereeFault): call_referee(fn, None, [], {})
def test_parse_outbox_hostile_inputs():
    for raw in (b"not json", b"[]", b'{"messages": 5}', json.dumps(big_outbox(10_000)).encode()):
        out = parse_outbox(raw, task_id="t1", attempt=1, machine="m1", received_at=T0)
        assert len(out.messages) <= LIVE_MAX_MESSAGES
    # a payload over 4 KB, a list payload, seq 0 and a repeated seq are dropped and counted
def test_parse_live_lines_numbering_matches_the_outbox():  # a partial last line is ignored
def test_run_params_keeps_single_valued_keys():
    tasks = [FleetTask(task_id="a", overrides=["difficulty=52", "seed_x=1"], seed=0, cycles=1),
             FleetTask(task_id="b", overrides=["difficulty=52", "seed_x=2"], seed=1, cycles=1)]
    assert run_params(tasks) == {"difficulty": "52"}
def test_r2_clock_median_offset(): ...
def test_runtime_latencies(tmp_path):  # note_seen against state_doc published_at -> down_s; deliver -> up_s
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fleet_live.py -q`: FAIL (module missing).
- [ ] **Step 3: Implement** `src/lab/fleet/live.py` (no `boto3`, no provider imports).
- [ ] **Step 4: Run** the tests, mypy, ruff: PASS/clean.
- [ ] **Step 5: Commit** `feat(fleet): live-run core (messages, referee, versions, timings)`.

### Task 4: The worker's live paths

**Files:**
- Modify: `src/lab/fleet/worker.py`
- Test: `tests/test_fleet_worker.py` (its local HTTP server stands in for R2: extend it to send a
  `Date` header and record request times)

**Interfaces:**
- Consumes: the Assignment live fields (Task 2); the outbox wire format (Task 3's `parse_outbox`
  is the reader; a test pins that what the worker writes parses into the expected `Outbox`).
- Produces (worker module, stdlib only):
  - Constants equal to Task 3's: `LIVE_LINE_MAX_BYTES = 4096`, `LIVE_MAX_MESSAGES = 1000`,
    `LIVE_IN_NAME = "live_in.json"`, `LIVE_OUT_NAME = "live_out.jsonl"` (a test asserts they
    equal `lab.fleet.live`'s).
  - `http_call_dated(method, url, *, data=None, headers=None, timeout=HTTP_TIMEOUT_S) ->
    tuple[int, bytes, str | None]` (the `Date` header).
  - `Assign` parses optional `live_state_url`, `live_outbox_put_url`, `live_poll_s`; property
    `live -> bool`.
  - `class LiveChannel` (one per live attempt): `__init__(worker, a: Assign, run_dir: Path)`;
    `prime() -> bool` (GET the state, write `run_dir/LIVE_IN_NAME` atomically; retry with
    `IO_DELAYS` then every `live_poll_s` while the assignment is still `a` and the machine is not
    ending; `False` if it gave up for those reasons); `start()`; `stop(final: bool = True)`
    (joins the thread, then one last outbox PUT with `"final": true`, retried with `IO_DELAYS`; a
    failure is logged, not fatal: the archive carries the lines).
  - The channel's thread: every `min(1.0, live_poll_s / 2)` s it reads complete new lines of
    `run_dir/LIVE_OUT_NAME` from its byte offset, numbering lines from 1; lines over
    `LIVE_LINE_MAX_BYTES`, not a JSON object, or past `LIVE_MAX_MESSAGES` are dropped and counted;
    when anything new was read it PUTs the whole outbox (wire format of Task 3; `read_at` on R2's
    clock). Every `live_poll_s` s it GETs the state; a newer `version` replaces `LIVE_IN_NAME`
    atomically (temp file + `os.replace`) and is recorded in `seen` with its R2-clock time. The
    clock offset is `Date - midpoint(local send, local receive)`, median of the last 15 samples.
  - `_run_task`: for a live assignment, `prime()` before `Popen` (not primed -> no start, R-P7),
    env adds `LAB_LIVE_IN` and `LAB_LIVE_OUT` (absolute paths in `run_dir`), the channel runs
    while the task runs and is stopped (final upload) before `_deliver`. A static assignment does
    exactly what it does today.

- [ ] **Step 1: Write failing tests** (real subprocess worker, as the module's other tests; the
  fake task is a small Python script that writes lines to `$LAB_LIVE_OUT` and copies
  `$LAB_LIVE_IN` to its run dir each time it changes):

```python
def test_live_task_gets_live_in_before_start_and_outbox_is_uploaded(tmp_path, server, boxes): ...
    # state.json v0 served; task sees LAB_LIVE_IN with version 0 at its first line; writes 3 lines;
    # outbox at the live_outbox_put_url parses (lab.fleet.live.parse_outbox) into 3 messages, seq 1..3
def test_new_version_reaches_the_running_task(tmp_path, server, boxes):
    # server swaps state.json to version 1; within 2 * live_poll_s the task's copy shows version 1;
    # outbox "seen" names version 1
def test_live_limits_drop_and_count(tmp_path, server, boxes):  # a 5 KB line and a non-object line -> dropped 2
def test_final_outbox_is_uploaded_before_the_result(tmp_path, server, boxes):  # request order
def test_static_task_sees_no_live_env(tmp_path, server, boxes):
    # no LAB_LIVE_* in the task env, no request to any live URL
def test_task_waits_for_the_first_live_state(tmp_path, server, boxes):  # state 404 for 2 s, then served
def test_worker_live_constants_match_the_lab(): ...
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fleet_worker.py -q -k live`: FAIL.
- [ ] **Step 3: Implement** in `worker.py` (keep it importable on Python 3.10: no 3.11+ syntax).
- [ ] **Step 4: Run** `uv run pytest tests/test_fleet_worker.py -q`, mypy, ruff: PASS/clean.
- [ ] **Step 5: Commit** `feat(fleet): worker live paths (LAB_LIVE_IN/OUT, outbox, state polls)`.

### Task 5: The loop runs live runs

**Files:**
- Modify: `src/lab/fleet/loop.py`
- Test: `tests/test_fleet_loop.py` (extend `SimWorker`/`World`: a live `SimWorker` reads
  `state.json` through its assignment's URL every `live_poll_s` of simulated time, and a scripted
  task writes outbox messages at given simulated times), `tests/fleet_pin.py` if the pin lives there

**Interfaces:**
- Consumes: Tasks 1-3 (`FleetStore` live methods, `CondRead`, `LiveRun`, `parse_outbox`,
  `parse_live_lines`, `run_params`, `RefereeFault`, `R2Clock`, `GOAL_PREFIX`, `LIVE_OUT_NAME`).
- Produces (inside `FleetLoop`; names are binding for later tasks only where marked):
  - `_load_verifier` generalised to `_load_function(repo: Path, ref: str, kind: str)` (kind in
    messages: "verifier" / "referee"); `_load_verifier` stays as a thin alias if tests use it.
  - `run()`: with `spec.referee`, after the verifier: load the referee, `LiveRun.open(...)`,
    `fs.write_live_state(live.state_doc(...))` **before the first tick**; any failure ->
    `self._refuse("referee ...: <cause>")` (nothing rented).
  - `_assignment(...)`: for a live run's `run` assignment, `live_state_url` (GET, `_url_ttl_s`),
    `live_outbox_put_url` (PUT of `live_outbox_key(task, attempt)`), `live_poll_s`.
  - `_live_pass(now: datetime) -> None`: reads (through `poll_fs`, `_gather`, `io_workers` at
    once) the outbox of every attempt in flight with its last ETag; folds in `seen`; adds the
    messages queued from result archives; `live.deliver(...)`; on `published`, PUTs it (a failed
    PUT is retried at the next pass; the version stays pending); `note_pass(...)`. On
    `RefereeFault`: `self._local_stop = _Stop(JobState.failed, "referee fault: <cause>")`. On
    `done`: `self._local_stop = _Stop(JobState.succeeded, f"{GOAL_PREFIX}: {reason}")`.
    Nothing it reads is logged raw.
  - `_until_next_tick`: on a live run it wakes every `spec.live_poll_s` for a live pass, keeps the
    result poll at `result_poll_s`, and returns at once when `_local_stop` is set (the next tick
    applies the stop: machines destroyed at once).
  - `_tick`: a live pass right after `_fold_watcher_log` while not stopping.
  - `_Outcome.live: bytes | None`: `_verify` reads `files/LIVE_OUT_NAME` (if present) after
    `_files_match` passes and before the verifier (R-P4); the main thread turns it into messages
    (`parse_live_lines`, machine = the attempt's machine) queued for the next pass. No check
    starts once the live run is done.
  - `_record_end`: goal stop -> `succeeded`, `end_reason` per R-P8; a live run whose every task
    verified without `done` -> `failed`, `"goal not reached: all n tasks verified; <summary as
    compact JSON>"`.
  - `_runtime`: `live=self.live.runtime()` on a live run, else `None`.
  - `_persist(mirror=True)`: on a live run also `write_live_referee` and `append_live_log` of the
    lines not yet mirrored (scheduled ticks only).

- [ ] **Step 1: Write failing tests** (simulated world; a counting referee file written into the
  test repo; `live_poll_s=2`, `tick_s=30`):

```python
def test_live_run_publishes_v0_before_the_first_rent(...): # first create_instance after state.json exists
def test_message_to_new_version_round_trip(...):
    # a task writes a bump at t; the loop publishes version 1 within <= live_poll_s + pass time;
    # the SimWorker sees it within <= live_poll_s more; live_log has the message id once
def test_goal_ends_the_run_succeeded_and_destroys_at_once(...):
    # done at t -> stop applied on the tick that follows at once; status succeeded;
    # end_reason startswith "goal reached: " and endswith "tasks verified, the rest not needed"
def test_all_tasks_verified_without_goal_is_failed(...):
    # end_reason startswith "goal not reached: all 3 tasks verified; "
def test_referee_fault_stops_failed_without_strike(...):  # referee raises on the 2nd call
def test_archive_messages_delivered_once(...):  # outbox PUTs fail; the result's live_out.jsonl delivers them; no duplicate when the outbox later reads
def test_restarted_loop_keeps_versions_and_delivers_nothing_twice(...):
def test_hostile_outbox_does_not_crash_the_loop(...):  # 6 MB outbox, invalid JSON
def test_static_run_is_byte_identical(...):
    # a run without referee: no R2 key under fleet/<run>/live/, no "live_" in any assignment,
    # and the decisions transcript equals the existing pin (tests/fleet_pin.py)
def test_lab_status_live_block(...):  # manifest.fleet.live has version, messages, summary, latencies
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fleet_loop.py -q -k live`: FAIL.
- [ ] **Step 3: Implement** the changes above. Keep the hand-off tick and result poll behaviour
  unchanged for static runs (their tests must pass unmodified).
- [ ] **Step 4: Run** `uv run pytest tests/test_fleet_loop.py tests/test_fleet_multi.py
  tests/test_fleet_backend.py tests/test_fleet_eval.py -q`, mypy, ruff: PASS/clean.
- [ ] **Step 5: Commit** `feat(fleet): live runs in the loop (referee, publish, goal end)`.

### Task 6: `--referee` and `--live-poll-s` on sweep, CLI and MCP

**Files:**
- Modify: `src/lab/core.py` (`refuse_fleet_only_flags`, `_validate_verifier` -> also referee,
  `Lab.sweep`, `Lab._sweep_fleet`), `src/lab/cli.py` (sweep options), `src/lab/mcp_server.py`
  (sweep parameters and docstring)
- Test: `tests/test_fleet_cli.py`, `tests/test_cli_mcp_parity.py` (should pass unchanged)

**Interfaces:**
- Produces: `Lab.sweep(..., referee: str | None = None, live_poll_s: float | None = None)`;
  CLI `--referee FILE.py:FUNC` (help: "a live run: this function on this machine judges messages
  from running tasks and publishes the value they share (docs/guides/fleet.md, Live tasks)") and
  `--live-poll-s SECONDS` (default unset = 2); MCP `referee: str | None = None`,
  `live_poll_s: float | None = None`. The spec gets `referee=referee`,
  `live_poll_s=live_poll_s or 2.0`.
- Refusals (LabError, before any run id is claimed): `--referee`/`--live-poll-s` without
  `--embarrassingly-parallel` (in `refuse_fleet_only_flags`); `--live-poll-s` without
  `--referee` ("--live-poll-s only applies with --referee"); `--live-poll-s` outside [1, 60];
  a referee ref not shaped `path/to/file.py:func` or not a file in the repo (same check as
  `--verifier`, message names `--referee`).

- [ ] **Step 1: Write failing tests**

```python
def test_sweep_referee_reaches_the_spec(...):  # spec.referee == "experiments/x.py:referee", spec.live_poll_s == 2.0
def test_live_poll_s_reaches_the_spec(...):    # --live-poll-s 1 -> 1.0
def test_referee_refused_without_embarrassingly_parallel(...):
def test_live_poll_s_refused_without_referee(...):
def test_live_poll_s_bounds(...):               # 0.5 and 61 refused
def test_referee_must_be_a_file_in_the_repo(...):
```

- [ ] **Step 2: Run** `uv run pytest tests/test_fleet_cli.py -q -k "referee or live_poll"`: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest tests/test_fleet_cli.py tests/test_cli_mcp_parity.py -q`,
  mypy, ruff: PASS/clean.
- [ ] **Step 5: Commit** `feat(fleet): --referee and --live-poll-s on lab sweep (CLI and MCP)`.

### Task 7: powchain derivations and CPU reference

**Files:**
- Create: `experiments/powchain/pyproject.toml` (copy `experiments/sha1pow/pyproject.toml`'s shape:
  name `powchain`, same cupy/nvrtc/runtime dependencies, `dev = ["pytest>=8"]`), `uv.lock`
  (`uv lock` inside the directory), `README.md`, `derive.py`, `powchain.py`, `tests/test_derive.py`,
  `tests/test_powchain_cpu.py`

**Interfaces:**
- Produces, `derive.py` (stdlib only; imported by the task, referee, verifier and checker):
  - `MR_BASES = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)`; trial division by the primes < 2000.
  - `derive_prime(prime_seed: int, bits: int = 2048) -> int`: n =
    `int.from_bytes(hashlib.shake_256(b"powchain-p:%d" % prime_seed).digest(bits // 8))
    | (1 << (bits - 1)) | 1`, then the first probable prime >= n stepping by 2.
  - `derive_v0(key_seed: int, p: int) -> int`: `2 + int.from_bytes(shake_256(b"powchain-v0:%d" %
    key_seed).digest(256)) % (p - 3)`.
  - `group_sizes(key_seed: int, groups: int, spec: str) -> list[int]`: `"M"` -> M for all;
    `"lo-hi"` -> size of group i (1-based) = `lo + int.from_bytes(sha256(b"powchain-size:%d:%d" %
    (key_seed, i)).digest()) % (hi - lo + 1)`.
  - `key(key_seed: int, i: int, j: int) -> int`: `int.from_bytes(sha1(b"powchain-key:%d:%d:%d" %
    (key_seed, i, j)).digest())` (i, j 1-based, R-P6).
  - `to_bytes256(y: int) -> bytes`; `digest(y: int) -> int` (SHA-1 of `to_bytes256(y)` as a
    160-bit int); `low(x: int, d: int) -> int` (`x & ((1 << d) - 1)`).
  - `chain_start(seed: int, work: int, chains: int, c: int) -> int` (b of chain c's first try:
    `1 + seed * work + c * (work // chains)`); `work % chains == 0` is required.
  - `@functools.lru_cache class/func params(...)`-style cache: `Run(prime_seed, key_seed, groups,
    group_size, difficulty)` with `p`, `v0`, `sizes`, and `index: dict[int, list[tuple[int,
    int]]]` (low D bits -> keys), built once per process.
- Produces, `powchain.py` (entrypoint; `key=value` argv like `sha1pow.py`): keys `work`,
  `chains`, `difficulty`, `groups`, `group_size`, `prime_seed`, `key_seed`, `backend=gpu|cpu`
  (`auto` -> gpu when usable), `launch_s` (target seconds per GPU launch, default `0.5`). Env
  `LAB_SEED`, `LAB_RUN_DIR`, optional `LAB_LIVE_IN`, `LAB_LIVE_OUT`. It:
  - starts on the v in `LAB_LIVE_IN` (`public = {"swaps": e, "v": hex}`), else v_0;
  - walks the tries in steps t = 0..work/chains-1, each step trying b = chain_start(c) + t for
    every chain c; between units of work (a GPU launch; on CPU every 2^10 steps) re-reads
    `LAB_LIVE_IN` and on a higher `swaps` switches v (recording `{"swaps", "v", "first_step",
    "at"}` in the switch log);
  - on each match appends to `LAB_LIVE_OUT` one line `{"type": "hit", "swaps": e, "b": b,
    "group": i, "key": j, "digest": "<40 hex>", "found_at": <epoch float>}` and keeps going;
  - writes `$LAB_RUN_DIR/result.json`: `{"seed", "work", "chains", "difficulty", "groups",
    "group_size", "prime_seed", "key_seed", "tries", "digest_xor" (40 hex, XOR of every h),
    "samples": [{"index", "b", "swaps", "digest"}] (64, indices from `sample_indices(seed,
    digest_xor, work)` = sha256-counter draws over [0, work), as `sha1pow/verify.py`),
    "matches": [...the hit objects...], "switches": [...], "started_live": bool}`,
    `metrics.jsonl` (cumulative `tries`, final `tries_per_s`), `effective_config.json`;
  - exits 1 on a bad config before any work.
  - The CPU backend is the ground truth: pure Python (`pow`, `hashlib`), used by tests with tiny
    work (e.g. work=256, chains=4, difficulty=8, groups=4, group_size=8).

- [ ] **Step 1: Write failing tests**

```python
def test_prime_is_prime_and_2048_bits(): p = derive_prime(0); assert p.bit_length() == 2048 and _mr(p)
def test_known_answers():  # pin derive_prime(0) % 10**12, derive_v0(0, p) % 10**12, key(0,1,1) hex,
                            # group_sizes(0, 4, "3072-5120") -- values computed once and pinned
def test_group_sizes_spec_forms(): assert group_sizes(0, 3, "7") == [7, 7, 7]
def test_cpu_run_finds_and_reports_matches(tmp_path):  # every match re-checks with derive
def test_cpu_run_switches_on_a_new_live_in(tmp_path):  # LAB_LIVE_IN rewritten mid-run by a thread
def test_static_run_starts_at_v0(tmp_path): ...
def test_bad_config_exits_1_before_work(tmp_path): ...
```

- [ ] **Step 2: Run** `cd experiments/powchain && uv run pytest -q`: FAIL.
- [ ] **Step 3: Implement** `derive.py` and `powchain.py` (CPU path; the GPU path is imported
  lazily from `gpu_powchain` in Task 9).
- [ ] **Step 4: Run** `cd experiments/powchain && uv run pytest -q`: PASS. Time `derive_prime` for
  seeds 0..4 and note it in the README.
- [ ] **Step 5: Commit** `feat(powchain): derivations and the CPU reference`.

### Task 8: powchain referee, verifier and chain checker

**Files:**
- Create: `experiments/powchain/referee.py`, `verify.py`, `check_chain.py`,
  `tests/test_referee.py`, `tests/test_verify.py`

**Interfaces:**
- Consumes: `derive.py` (Task 7).
- Produces:
  - `referee.referee(state: dict | None, messages: list[dict], params: dict[str, str]) -> dict`
    implementing spec 2.3 and 3.2. `params` keys used: `difficulty`, `groups`, `group_size`,
    `prime_seed`, `key_seed`. `public = {"swaps": e, "v": "<hex>"}`. `state` =
    `{"swaps", "v", "open": [sorted group numbers], "vs": [hex v_0..v_e], "solutions": [{"n",
    "group", "key", "b", "v_before", "y", "digest", "task_id", "attempt", "machine",
    "received_at"}], "seen": [[b, i, j], ...] (current v only), "counts": {"accepted", "stale",
    "already_solved", "invalid", "duplicate", "ignored"}}`. Verdicts: `{"verdict":
    "accepted"|"stale"|"already_solved"|"invalid"|"duplicate"|"ignored", "why": str}`.
    Rules: a payload that is not a `hit` -> ignored; `swaps` > current or not valid under the v
    it names (recompute `y = pow(v_swaps, b, p)`, `h = digest(y)`, check `h == digest` and
    `low(h ^ key(i, j), D) == 0`, `1 <= j <= size_i`, `b >= 1`) -> invalid; valid under an older
    v -> stale; within one call the current-v valid matches are taken in `(b, i, j)` order: a
    duplicate `(b, i, j)` -> duplicate, a closed group -> already_solved, the first for an open
    group -> accepted (swap: v <- y, `seen` reset), and every later current-v match of the same
    call -> stale. `done` when `open` is empty, `reason = "all N groups solved"`. `summary =
    {"solved", "groups", "stale", "already_solved", "invalid", "duplicate"}`. May cache p, v_0
    and key sizes per params in a module-level dict; outputs depend only on inputs.
  - `verify.check(result_dir: Path) -> bool` (stdlib): recomputes the 64 samples (index ->
    chain c = index // steps, t = index % steps, b, the v whose `first_step <= t` is last in the
    switch log) and every match; the `digest_xor` indices; and, when `started_live` is false, that
    the first switch entry is v_0 (R-P5).
  - `python check_chain.py <runs/<run_id> dir>` -> prints JSON `{"ok", "solutions", "errors",
    "foreign_v": [...]}`, exit 0/1: re-derives every solution from v_0 (`v_{e+1} = pow(v_e, b,
    p)`, each digest and key match, each group once, N solutions iff done) from
    `live/state.json`'s referee state, and checks every v in every verified task's switch log
    (`tasks/<task>/result.json`) is one of the chain's v's.

- [ ] **Step 1: Write failing tests** (small params: D=8, groups=4, group_size=6; matches found by
  brute force with `derive` in the test):

```python
def test_initial_call(): r = referee(None, [], P); assert r["public"]["swaps"] == 0 and r["state"]["open"] == [1, 2, 3, 4]
def test_first_valid_match_swaps_and_rest_of_batch_is_stale(): ...
def test_order_within_a_batch_is_b_i_j(): ...
def test_match_on_a_solved_group_is_already_solved(): ...
def test_forged_digest_or_key_out_of_range_is_invalid(): ...
def test_duplicate_under_current_v(): ...
def test_done_after_last_group(): ...
def test_referee_is_pure(): same inputs twice -> equal outputs; input state not mutated
def test_verify_accepts_cpu_run_and_rejects_tampering(tmp_path):  # flip a sample digest / a match b / digest_xor
def test_verify_live_started_task_not_held_to_v0(tmp_path): ...
def test_check_chain_on_a_simulated_run(tmp_path): ...
```

- [ ] **Step 2: Run** `cd experiments/powchain && uv run pytest -q`: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `cd experiments/powchain && uv run pytest -q`: PASS. Also time one referee
  call with 64 hit messages at the POC params (2048-bit p, D=52; random messages are invalid, so
  build 64 valid ones by brute force at D=8 instead and time those): must be well under the 10 s
  budget; record the figure in the README.
- [ ] **Step 5: Commit** `feat(powchain): referee, verifier and chain checker`.

### Task 9: powchain GPU kernel, key table and probe

**Files:**
- Create: `experiments/powchain/keytable.py`, `powchain.cu`, `gpu_powchain.py`, `gpu_probe.py`,
  `tests/test_keytable.py`, `tests/test_gpu_source.py`
- Read first: `experiments/modmult/montmul.cu` + `gpu_own.py` (Montgomery multiply, limb layout,
  NVRTC loading), `experiments/sha1pow/sha1pow.cu` + `gpu_sha1.py` (SHA-1 rounds, autotune cache)

**Interfaces:**
- Consumes: `derive.py`; called from `powchain.py`'s gpu backend.
- Produces:
  - `keytable.build(run: derive.Run) -> KeyTable` (numpy on the CPU): `lows: np.ndarray[uint64]`
    (sorted low-D bits of every key), `owners` (row -> (i, j)), and a pre-filter (a bitmap over
    `F` low bits of h, F chosen so the bitmap holds at most 1/32 ones at 2^22 keys) with
    `false_positive_rate(sample: int) -> float` measured by random draws. Test: at 2^22 keys,
    D=52, the measured rate is <= 0.05.
  - `powchain.cu`, compiled with NVRTC through CuPy: chain values in normal form, multiplier
    v̂ = v·R mod p, step `y = MonPro(y, v̂)` fully reduced to [0, p) (spec 4); SHA-1 of the 256
    bytes with message word i = limb 63 - i and the fifth block the constant padding block;
    per-thread XOR of every h; candidates (pre-filter hit) -> binary search in `lows` -> exact
    hits appended (b offset, h) to a bounded device buffer with an overflow counter (overflow
    is a task failure, exit 1, never a silent drop); a pow kernel recomputing every chain's
    `y = v^b` at a swap. Kernel variants selectable by a define for the probe: `MUL_ONLY`,
    `HASH_ONLY`, `NO_LOOKUP`, full.
  - `gpu_powchain.run(...)` mirrors the CPU path's contract (same result.json, same messages,
    same switch log) with launches sized to `launch_s`; autotune cached like `gpu_sha1.py`.
  - `gpu_probe.py` (run as a fleet task on a rented card, writes `$LAB_RUN_DIR/probe.json`):
    (1) GPU vs CPU reference over a small range at D=16 with a forced swap mid-range: every
    match, the digest XOR and 64 samples equal; (2) tries/s at the POC table (D=52, 1024 groups,
    3072-5120) for each kernel variant; (3) the key-table pre-filter's measured false-positive
    rate; (4) device name, clocks, launch config. Exit 1 if (1) fails.
- Local tests run **no GPU code**: `test_keytable.py` (pure numpy), `test_gpu_source.py` (the
  rendered source contains the expected constants and defines for each variant; `nvrtc` is not
  called).

- [ ] **Step 1: Write failing tests** (`test_keytable_matches_derive_index`,
  `test_keytable_false_positive_rate_at_poc_size` (build 2^22 keys once, may take ~1 min; mark
  `slow` if the suite has such a marker), `test_source_renders_each_variant`).
- [ ] **Step 2: Run** `cd experiments/powchain && uv run pytest -q`: FAIL.
- [ ] **Step 3: Implement.** The kernel cannot be run locally; review it line by line against
  `montmul.cu` and `sha1pow.cu`, and make `gpu_probe.py`'s check (1) the gate.
- [ ] **Step 4: Run** `cd experiments/powchain && uv run pytest -q`: PASS.
- [ ] **Step 5: Commit** `feat(powchain): GPU kernel, key table and probe`.

### Task 10: Docs and the report tooling

**Files:**
- Modify: `docs/guides/fleet.md` (a "Live tasks" section: the referee contract of 3.2, the two
  env vars and their limits, `--referee`, `--live-poll-s`, the timing figures, how a live run
  ends, restart, trust), `CHANGELOG.md` (Unreleased), `CLAUDE.md` (one short paragraph under the
  Fleets fact: live runs, `lab.fleet.live`, upgrade laptop and watcher together),
  `experiments/powchain/README.md` (the rule, keys, how to run the series' commands)
- Create: `scripts/powchain_report.py`, `tests/test_powchain_report.py`

**Interfaces:**
- `python scripts/powchain_report.py runs/<run_id> [--out research/20-live-tasks/<label>.md]`:
  reads the run's manifest, `fleet_state.json`, `fleet_decisions.jsonl`, `live/log.jsonl`,
  `live/state.json` and `tasks/*/result.json`, and writes markdown tables: tries/s per card and
  provider (from verified results' `tries` / task time and the in-task rates), $ per 10^12 tries,
  swap times (inter-solution intervals vs. the exponential of rate Λ·Σ_open M_i/2^D), round trip
  per swap split into up (read -> verdict), referee, down (publish -> `seen`) and task switch
  (from switch logs), stale/already-solved/invalid/duplicate counts, outbox pass times, spend.
  Pure read; no network.

- [ ] **Step 1: Write a failing test** on a synthetic run directory (a few log lines, two task
  results) asserting the computed medians and counts.
- [ ] **Step 2: Run** `uv run pytest tests/test_powchain_report.py -q`: FAIL.
- [ ] **Step 3: Implement** the script and write the docs.
- [ ] **Step 4: Run** the full suite `uv run pytest -q -m "not packaging"`, then `uv run pytest -m
  packaging -q`, mypy, ruff: PASS/clean.
- [ ] **Step 5: Commit** `docs(fleet): live tasks; feat(scripts): powchain report`.

---

## Phase B: the proof-of-concept series (live spend, $100 hard cap)

Run by the controller. Every command from the worktree. Before each run: sum spend so far
(`lab list` spend block + the watcher droplet's hours x its price) and check the run's `--budget`
fits what is left of $100 (minus $3 kept for the watcher); if not, stop and report. Keep a ledger
in `research/20-live-tasks/spend.md`.

Common flags (`$COMMON`):
`lab sweep -c "python experiments/powchain/powchain.py" --embarrassingly-parallel --image nvidia/cuda:12.8.1-base-ubuntu24.04 --accelerators RTX4080:1
--uv-project experiments/powchain --work-key work --cycles-metric tries
--verifier experiments/powchain/verify.py:check --referee experiments/powchain/referee.py:referee
--yes` and the grid `--grid groups=1024 --grid group_size=3072-5120 --grid prime_seed=1
--grid key_seed=1 --grid backend=gpu --grid chains=<from the probe>`.

### Task 11: Run 0, probes and first live use per provider

- [ ] Deploy the fleet watcher from this branch: `deploy/fleet-watcher/deploy.sh` (doctl: the
  official 1.x binary, not the snap). Confirm its heartbeat covers vast, runpod, salad.
- [ ] Probe on Vast: `lab sweep -c "python experiments/powchain/gpu_probe.py" --seeds 0-0 --machines 1 --providers
  vast --budget 1 --timeout 20m` (+ image/accelerators/uv-project flags; no referee). Read
  `probe.json`: check (1) passed; tries/s per variant; pre-filter rate. If (1) failed: fix
  (Task 9 fix loop), re-probe.
- [ ] Tiny live run per provider (vast, runpod, salad at `--salad-priority batch`), one at a time
  or together: `--machines 1 --budget 1`, D=40, `--grid groups=64 --grid group_size=64`,
  `--grid work=68719476736` (2^36), `--seeds 0-9`, `--timeout 20m`. Check: succeeded with "goal
  reached", `check_chain.py` ok, latencies present, teardown confirmed; Salad's billing start/stop
  and restart behaviour recorded.
- [ ] Write `research/20-live-tasks/run0.md`; fix what broke (fix tasks through the
  subagent-driven fix loop, each with a test), commit.

### Task 12: Runs 1-5

| Run | Flags beyond `$COMMON` | Budget |
|---|---|---|
| 1 | `--machines 12 --providers vast,runpod --grid difficulty=52 --grid work=274877906944 --seeds 0-399 --timeout 30m` | 10 |
| 2 | as run 1, after run 1's fixes | 10 |
| 3 | `--machines 30 --providers vast,runpod,salad --salad-priority batch`, else as run 1 (seeds 0-999) | 22 |
| 4 | as run 1 with `--live-poll-s 1` | 9 |
| 5 | `--machines 12 --providers vast,runpod --grid difficulty=56 --grid work=549755813888 --seeds 0-699 --timeout 45m` | 32 |

For each run:
- [ ] Spend check (above). Launch. Record the run id in `spend.md`.
- [ ] While it runs, dispatch analysis agents (read-only: they read `runs/<id>/`, `lab status`,
  `lab logs`; they never cancel, never call providers, never write outside
  `research/20-live-tasks/`): (a) rates and kernel efficiency per card and provider against
  2.5's predictions; (b) the round trip per swap split into its parts, and the loop's pass times;
  (c) stale/duplicate/invalid patterns and the referee's cost. Each writes
  `research/20-live-tasks/run<k>-<topic>.md` with findings and ranked optimisation proposals
  (expected gain, cost, risk).
- [ ] After it ends: `lab status`, teardown confirmed (exit 3/6 -> verify on the provider and
  stop the series), `check_chain.py`, `scripts/powchain_report.py runs/<id> --out
  research/20-live-tasks/run<k>.md`.
- [ ] Between runs: bugs found become fix tasks (test first), reviewed, committed. Optimisations
  that are small and safe may go in before the next run; the rest are listed for D = 64.

### Task 13: The report and wrap-up

- [ ] `research/20-live-tasks/report.md`: each prediction of spec section 5 against its
  measurement, run by run; the solutions; where a swap's time goes; tries/s and $ per try per
  card and provider; the whole spend; bugs found and fixed; ranked changes for D = 64 (including
  the user's idea of rotating a set of v values).
- [ ] Delete the watcher droplet this work deployed (only ours: `lab-fleet-watcher-*` created by
  this deploy). Confirm no rental of ours is left on Vast, RunPod or Salad (`lab reconcile`
  dry run, read-only).
- [ ] Final full test suite, mypy, ruff. Commit. Do not push.
