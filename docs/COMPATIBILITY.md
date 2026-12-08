# Compatibility

The lab is released as tagged versions you install into your own project. This page says what a
release promises, so you know what a version bump can and cannot do to you.

## Versioning

0.x. **PATCH** (0.5.0 → 0.5.1) never breaks anything below. **MINOR** (0.5.x → 0.6.0) may, and
when it does the [`CHANGELOG.md`](../CHANGELOG.md) entry is marked **BREAKING** and carries an
upgrade note.

## Frozen at a release

- **CLI** — command names, flag names and their meaning, including `lab init`, `lab mcp` and
  `lab --version`, and these documented exit codes:

  | Command | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
  |---|---|---|---|---|---|---|---|
  | `lab wait` | clean | gave up on `--timeout` | bad args | teardown leaked — a paid machine may still be billing | `--fail-fast` tripped | — | teardown outcome **unknown** — verify against the provider |
  | `lab reconcile` | nothing to do | — | error | orphans found in dry-run (re-run with `--apply`) | declined the prompt, or no tty and no `--yes` — **nothing was destroyed** | a destroy did not confirm success | — |
  | `lab openshift setup` | applied, controller ready | — | refused, or failed before/while applying | — | — | applied, but the controller is **not ready** (`controller_problem` says why; re-runnable) | — |

  `lab submit`/`lab sweep` gained a refusal path in v0.8.0: with `--price-cap` on Vast, a cap
  below the cheapest live offer fails the submit (exit 1) instead of launching a job that
  would bill over it. A price feed that cannot answer never blocks, so this does not fail
  closed on a Vast API outage.

  On `lab wait`, 3 outranks 6 outranks 4 outranks 1: a *confirmed* leak is the most urgent
  signal, an unverifiable one is still a money signal, and both outrank the fail-fast notice and
  the `--timeout` give-up — a job that already finished with a leaked teardown is billing whether
  or not another job in the same wait is still running (that case used to exit 1). `--fail-fast`
  trips (exit 4, `failed_fast: true`) whenever any job in the wait failed or timed out, including
  when every job had already finished by the time it was seen; it used to require a still-running
  survivor, so a lone failing job exited 0 and a multi-job verdict depended on poll timing.
  Without `--fail-fast` a failed job is still exit 0: the code describes the wait and the
  teardown, and the experiment's outcome is `jobs[].state`. Exit 5 and 6
  were added in v0.7.0; a caller that treats "non-zero" as failure is unaffected, one that
  enumerates codes must learn them.

  **Job state `paused` (v0.14.0)** is new and **non-terminal**: an OpenShift job outside its GPU
  window is checkpointed and alive, and `lab wait` reports it under `pending`. A caller that
  enumerates job states must learn it; treat any unrecognised state as non-terminal, never as
  finished. The `openshift` block on `lab status` and the `openshift` manifest fields are additive
  (`null` / absent on other backends and on older manifests). Its `waiting_reason` says why a
  `running` job's segment has no running pod yet, summarised from the cluster's message (a quota
  refusal as `exceeded quota NAME: RESOURCE requested X, used Y/LIMIT`, an unschedulable pod's
  `… Insufficient nvidia.com/gpu`, or a container stuck in `ImagePullBackOff: …`); free text for
  people, not a format to parse. It is `null` once the pod runs, and from a controller that
  predates the field. A pod that cannot start as specified — `CreateContainerConfigError`, e.g. a
  `--secret-env` Secret that does not exist — on four consecutive controller ticks (about two
  minutes) fails the job (`end_reason` is that reason and message) instead of holding its GPUs
  until the window closes, and so does a segment Job the cluster definitively refuses to create
  (`cannot create the segment Job: <status> <reason>: <message>`; a passing refusal is shown with
  `(retrying)` and never fails the job); `lab doctor`'s new `ocp_secrets` check (also run at submit) refuses
  such a job up front. A segment that ends with no outcome record visible on the shared volume is
  given two minutes for it (then the pod log's copy) before it is judged, so an openshift job's
  terminal state can arrive up to two minutes after its pod ended. A job past its `--expires`
  whose segment never got a running pod (none, or all still Pending) is now stopped and failed
  ("expired before finishing") instead of staying `running` until the segment's deadline (close -
  grace); one whose segment ran still finishes its slice. `gpu_seconds` never includes a segment's
  wait for a pod. `last_log_line` on `lab status` is now filled for a running openshift job (from
  the controller; `null` when it cannot answer).

  **OpenShift backend (v0.14.0), all additive.** New commands `lab openshift setup | window set |
  window show | gc | controller`; new flags `--mount`, `--secret-env`, `--expires` on `submit` and
  `sweep` (and the MCP tools), `--include-checkpoints` on `fetch`; `lab doctor --cloud openshift`
  and its `ocp_*` checks (`ocp_login`, `ocp_rights`, `ocp_controller`, `ocp_schedule`,
  `ocp_quota`, `ocp_storage`, `ocp_gpu`, `ocp_mounts`, `ocp_secrets`, `ocp_egress`); `lab reconcile`
  keys `openshift_orphans`, `openshift_destroyed`, `openshift_other_projects`,
  `openshift_unattributed`, `openshift_pass`; `gpu_release_problems` on the `lab status` `openshift`
  block and in `lab wait`'s summary (openshift jobs only). `gpu_release` outcomes may grow:
  treat an unrecognised one as `unknown`. `lab register` refuses `--backend openshift`. The
  `openshift` extra (`kubernetes`) is optional: everything imports without it. `OcpJobSpec.env` is
  new, and an older in-cluster controller silently drops it (and with it `LAB_SEED`): keep the
  controller at the same lab version as the laptop. `lab.experiment` gained `checkpoint_dir`,
  `stop_requested`, `is_resume`, `exit_paused` (exit code 75 = "saved, pause me").
  `lab openshift gc` deletes only this project's jobs whose outputs were fetched here after the
  controller ended them and confirmed their pods gone (`OpenShiftRuntime.outputs_fetched_at`,
  additive) and reports the rest under the additive keys
  `other_projects`, `unattributed` and `unfetched`; the controller's `GET /v1/jobs` items carry
  `runs_dir_hash` and `project` (`null` when unreadable), and its `DELETE /v1/jobs/{id}` answers
  409 for a finished job whose segment's GPU release is not confirmed yet. The controller's
  `/healthz` answers 503 (`{"ok": false, "reason": "tick stale", ...}`) once its tick loop has
  stalled; the `lab status` `openshift` block gains `controller_last_tick_at` (`null` from an
  older controller).
  `/healthz` also carries `consecutive_failed_ticks` (ticks in a row whose schedule or cancel list
  could not be read, or whose Jobs could not be listed) and `last_tick_error` (that tick's first
  such error, masked, at most 300 characters; `null` when the last tick was clean), and stays 200
  for them; a job's `GET /v1/jobs/{id}` record carries the same as
  `controller_consecutive_failed_ticks` / `controller_last_tick_error`. From three such ticks
  `lab doctor`'s `ocp_controller` warns and the `lab status` `openshift` block's additive
  `controller_problem` (`OpenShiftRuntime.controller_problem`) holds that error -- `null`
  otherwise, from an older controller, and on a finished job; free text for people, not a format
  to parse.
  `/healthz` also carries `last_tick_duration_s` (the last tick's seconds, a failed tick
  included; `null` before the first), `max_tick_duration_s` (the most since the controller
  started) and `peak_rss_bytes` (the process's peak RSS; absent where Python's `resource` module
  is not available) -- in memory, so they restart with the pod. It also carries
  `last_tick_workspace_s` and `last_tick_release_wait_s` (the last tick's seconds in the two
  bounded budgets -- finished workspaces' removal, and first-release waits (only the time slept
  waiting for released pods to go, at most 20 s a tick: the DELETEs and pod listings count as the
  tick's own work); `null` before the first tick) and `max_tick_net_s` (the most a tick took net of both since the controller started),
  which the stress runner uses to judge the tick net of them. The controller's
  pod log gains `slow_tick` lines (`duration_s`, `workspace_s`, `release_wait_s`; a tick over
  half the tick interval) and its `tick_failed` lines a `duration_s`: additive JSON keys in a log for people, not a format to parse.
  `ocp_egress` (v0.14.0) is part of the submit preflight, and it also probes, from the cluster,
  every host the project's `uv.lock` downloads from. On submit only a *definitive* negative is a
  `fail` (a blocking preflight finding): a name that does not exist, a refused connection, a
  proxy that refused the tunnel (403/407), a certificate that does not verify, an index answering
  401/403/404 -- for a host the lock downloads from (`wheel`/`sdist`/`url`/`git`); a host named
  only as a `registry` never blocks. Anything else warns; an explicit `lab doctor` also fails on
  a probe where nothing answered on both attempts. The controller's `GET /v1/probe/egress` takes
  an optional, repeatable `host` query parameter (`scheme://host[:port]`, at most 10, else 400)
  and then adds `hosts: [{host, reachable, detail, definitive, kind, attempts}]`; the index
  answer carries the same three additive fields beside `{index, detail}` (`kind` is a short
  word, e.g. `dns`, `refused`, `proxy_refused`, `tls`, `http_denied`, `timeout`; treat an
  unrecognised one as indeterminate). A reply without `definitive` (an older controller) is read
  as indeterminate. The probe does not follow redirects.
  `lab openshift setup` refuses (exit 2, nothing applied, the value never repeated) a
  `LAB_OCP_INDEX_URL`, `LAB_OCP_HTTPS_PROXY` or `LAB_OCP_LAB_SPEC` that carries credentials: a
  URL with `user@`/`user:password@` or a token-like query parameter (`token=`, `access_token=`,
  `password=`).
  A segment the cluster can never run as specified (a request over a quota's hard limit, a
  LimitRange) now ends its job `failed` after four consecutive ticks; one every node rejects only
  for its labels or an untolerated taint after 15 minutes of consecutive ticks with no
  autoscaler scale-up in its namespace (`waiting_reason` `no node can take it now; the lab gives
  up in N min ...` meanwhile). `end_reason` begins `can never start as specified` (free text);
  capacity and a quota full only now still wait. The controller's job record gains
  `definitive_since` (additive; ignored by an older laptop). Every segment pod mounts a memory-backed
  `emptyDir` at `/dev/shm` (sized to its memory limit), and `--mount` refuses that path.
  `LAB_OCP_POD_OVERRIDES` (v0.14.0, additive setting): a JSON object whose allowed keys are
  `labels`, `annotations`, `nodeSelector`, `tolerations`, `priorityClassName`,
  `runtimeClassName`, `schedulerName`, `imagePullSecrets`, `gpuProductLabelValues`,
  `nodeAffinity`; setup refuses any other key, a malformed value, and a `labels`/`annotations`
  key Kubernetes or the lab owns (`job-name`, `controller-uid`, `kubernetes.io/`/`k8s.io/` and
  subdomains but `app.kubernetes.io/` and `cluster-autoscaler.kubernetes.io/`, `lab-*`) (exit 2). The list may grow;
  it never takes a field that bounds a segment by the window's close. A controller older than
  the setting ignores it (its Deployment env carries it unread).
  `lab openshift window set`'s `segments_past_new_close` is `null` (unknown) when the controller
  sends `active_close_at` on no row (an older controller). `lab openshift gc`'s `unattributed`
  entries may carry an additive `reason`. `lab.openshift.client.OcpContextError` (a `LabError`
  subclass) is what a job-scoped command raises when the kubeconfig no longer reaches the job's
  cluster; `lab wait` keeps waiting through it.
  `LAB_OCP_CA_BUNDLE_CONFIGMAP` (v0.14.0, additive setting): the named ConfigMap's
  `ca-bundle.crt` is mounted at `/lab-ca` in the controller and every segment pod, with
  `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE`/`GIT_SSL_CAINFO` and `UV_NATIVE_TLS=true`; `--mount`
  refuses `/lab-ca` (and `/dev/shm`) besides `/lab-data` and `/lab-wrapper`. The mount is
  `optional`; the controller's `/healthz` gains an additive `ca_bundle_missing` (the ConfigMap's
  name, present only while it is missing), which an older laptop ignores.
  A schedule the controller cannot read or parse is "unknown" on its HTTP API, never a 500: a
  job's record carries `next_window_at: null`, and `GET /v1/schedule` answers `schedule: null`
  with an additive `schedule_error` (masked, at most 300 characters; absent otherwise); `lab
  openshift window show` repeats it as an additive `schedule_error` (`null` when the controller
  reads the schedule, or does not answer) and warns on stderr.
  `OpenShiftRuntime.context` / `api_host` (additive, `null` on older manifests) record the
  kubeconfig context and API host a job was submitted through; that job's `status`, `logs`,
  `metrics`, `fetch` and `cancel` use them, and refuse (an error naming both hosts) when the
  kubeconfig no longer reaches that cluster. Older manifests keep using the current context.
  `GpuRelease.outcome` gained `in_progress` (a cancelled segment's pod still inside its grace)
  with an additive `expected_by`; it counts in `gpu_release_problems` only once `expected_by`
  has passed. An unrecognised outcome still reads `unknown`. `OpenShiftRuntime.releases_checked_at`
  (additive) records when a finished job was last asked about. A terminal read that finds the
  controller's record still holding its segment records that segment's release `in_progress`;
  later status/wait reads of a finished job settle it and, once released, download the outputs
  again and set `outputs_fetched_at` (at most once per quiet window; above 200 MiB of new or
  changed files they only say to run `lab fetch`). `OpenShiftRuntime.controller_record_gone_at`
  (additive) records that the controller no longer has the job's record; it is not asked again.
  A segment killed by the kernel's OOM killer ends `failed` with `end_reason` "out of memory:
  segment N was OOM-killed at its <limit> memory limit -- raise --memory (...)" and exit code
  137 (was "pod lost: failed" or "exit code 137"); another pod end without a record names its
  reason (`pod lost: failed (Error, exit 2)`). The wrapper's segment record gains `oom_killed`
  (additive; only true on the cgroup's own OOM-kill count).
  The controller's `GET /v1/jobs/{id}/metrics` answers in pages (`max_points`, default 5000,
  at most 20000; `offset`), adding `truncated` and, when it is true, `next_offset` and
  `next_since_step`; the laptop's client follows them, so `lab metrics`' output is unchanged. An
  older laptop that does not page sees only the first 5000 points of a running job.
  A GPU job with no `--cpus`/`--memory` now gets 4 CPUs and 16 GiB per GPU per pod (was 1 CPU and
  2 GiB, still a CPU-only job's), and `ocp_quota` fails a CPU or memory request over a quota's hard
  limit as it does a GPU one; it also fails a `count/jobs.batch` or `count/pods` quota of 0 and
  warns when every such slot is in use.
  `GET /v1/jobs` items also carry `active_close_at` (the close a running segment was started
  for), and `lab openshift window set` reports `segments_past_new_close` (`null` when the
  controller cannot be asked). With `GET /v1/jobs?records=1` each row also carries `record`,
  identical to `GET /v1/jobs/{id}`; an older controller ignores the parameter, and `lab wait`
  then reads job by job.
  `lab reconcile` gains `openshift_leftovers` (finished segment Jobs with no live pod; cleaned by
  `--apply`, listed in its confirmation, never a dry-run exit 3): `openshift_orphans` now means a
  Job with a Pending/Running pod, pods that cannot be listed, or a Job not finished yet.
  `lab openshift window set` adds `warnings` (only when non-empty) naming each range shorter
  than the minimum slice (grace + 10 min); `ocp_schedule` warns when no window in the next 7 days
  is that long, and fails a CPU-only job when no hours are set (it is windowed too).
  The `openshift` extra is `kubernetes>=29,<38`: bounded above by the last major tested, because
  the in-cluster controller installs `laboratory[openshift]` without a lock (`uv tool install`),
  so whatever the bound allows is what it runs. A release may raise the bound (after testing the
  new major); a project that needs kubernetes 38 alongside the lab gets a resolver conflict until
  then. A segment Job the controller's client refuses to send now fails its job after four
  consecutive ticks with `end_reason` "cannot create the segment Job: the request was invalid:
  ..." (it used to retry as "no answer" until the job expired).
  `lab openshift setup` writes the `LAB_OCP_*` settings the controller reads (`LAB_OCP_IMAGE`,
  `LAB_OCP_LAB_SPEC`, `LAB_OCP_STORAGE_CLASS`, and `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` /
  `LAB_OCP_CHECKPOINT_TTL_DAYS` when set) into the controller's Deployment, which builds every job
  pod from them: they take effect on the cluster only through setup, and a re-run removes one no
  longer set. `setup` refuses (exit 2) a `LAB_OCP_CHECKPOINT_TTL_DAYS` that is not a number of
  days from 0 to 3650, and a `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` whose URL carries
  `user@` or `user:password@` (rendered as plain pod env).
  `lab openshift setup` exits **5** (v0.14.0) when it applied everything but the controller did
  not become ready -- it used to exit 0 with `"controller": "not ready"` -- and its JSON gains
  `controller_problem`: `null` when ready, else `{reason, message, log_tail, pod_phase,
  container_state, exit_code}` (`reason` one of `cannot_start`, `crash_loop`, `unschedulable`,
  `volume_not_mounted`, `volume_not_provisioned`, `pod_not_created`, `timeout`; treat another as
  `timeout`; `message` and `log_tail` are masked free text for people). A definitive cause ends
  its wait early -- one that can clear on its own only once seen for a minute. The
  controller pod template's `laboratory/config-sha256` annotation now digests the whole template
  (it digested the wrapper and wheel only): unchanged settings still roll nothing.

  The console script's target changed from `lab.cli:app` to `lab.cli:main` (event-ledger work):
  `main()` wraps the typer `app` to record usage errors and crashes to the event ledger before
  exiting. Frozen means the `lab` command's names, flags and exit codes — not this import path.
  It's invisible to anyone invoking `lab` on the command line; it matters only to code that
  imported `lab.cli:app` directly instead of going through the console script (`app` itself
  still exists and is unchanged — only what `pyproject.toml`'s `[project.scripts]` points at
  moved).

  `lab ps` / `mcp__lab__ps` (v0.10.0) is new, not a change to an existing command — every
  non-terminal job on the machine, across every project, not just this repo's `runs/`.
  `lab reconcile`'s `ghosts` list (shape unchanged, still `list[str]`) gained a same-version
  sibling field, `ghost_reasons: dict[str, str]`, naming why each entry was flagged; like every
  additive field here, a caller that ignores it is unaffected. `lab queue list` gained `host`,
  `heartbeat_paused` and `tick_count`, all additive.

  `lab status` / `mcp__lab__status` (v0.12.0) gained three additive derived fields, all computed
  from data the manifest already carried — nothing existing changed meaning:

  | Field | Meaning |
  |---|---|
  | `is_failed_launch` | the job reached a terminal state without ever really running |
  | `failed_launch_reason` | `null`, or one of `never_reached_up` / `transient_launch_error` / `price_cap_destroyed` — the value set may grow, so treat an unrecognised one as "some failed launch", never as `null` |
  | `age_s` | seconds alive: counting up while running, **frozen at the final lifetime** once terminal, and `null` before the job starts or when no `ended_at` was ever recorded |

  A failed launch cost a slot and no money; it is deliberately *not* the same question as
  `cost` being `null`, which means "not known" and never `$0` (the local backend's `hourly_usd:
  0.0` is a real zero, and a job that ran at a price we could not read is a real failure).

  The pre-existing `estimated_running_usd` **changed meaning** in v0.12.0: it is now bounded by the
  same ceiling as `lab list`'s spend block (the job's own `--timeout` plus slack, or a 24 h horizon
  when it declares none) instead of growing without limit. A manifest a dead supervisor left at
  `running` no longer reports a number that climbs on every read. For a healthy job inside its cap
  the value is unchanged; for a stale one it stops rising, and is a **lower** bound.

  `lab list` / `mcp__lab__list` (v0.12.0) gained a `spend` block beside the existing `jobs` list
  (`realized_usd`, `jobs_counted`, `running_usd`, `running_jobs`, `unknown_cost_jobs`,
  `unsupervised_suspect_jobs`, `scope`, `alert`), and a `--spend-alert <usd>` flag / `spend_alert`
  argument. It is **derived** from the
  job manifests on every read — there is no meter and no new state on disk — and it covers this
  project's own `runs/` only; `scope` states that in the payload, and jobs whose rate was never
  readable are named in `unknown_cost_jobs` rather than counted as free. Below the threshold (or
  with none set) `alert` is `null`; on a crossing the CLI additionally warns on **stderr**, so
  stdout stays the JSON a caller parses. The `jobs` rows are unchanged.

  A still-`running` job's contribution is **bounded** by its own `--timeout` (plus 30 minutes of
  provisioning/teardown slack, which `started_at` also charges), or by a **24 h** horizon when the
  job declares no timeout. `realized_usd` therefore never grows on a manifest a dead supervisor
  left at `running` — the shape ~40% of the 2026-08 DigitalOcean supervisors produced, and which
  unbounded added ~$67 of money nobody spent to a $0.40/hr job abandoned for a week, climbing on
  every read. Jobs that hit the bound are named in the additive `unsupervised_suspect_jobs`, the
  total is a **lower** bound for those, and `alert.message` says so and points at `lab reconcile`
  (whose `unsupervised` list is the authority on a dead supervisor). Terminal jobs are unaffected:
  their recorded elapsed time is a fact and is never capped. `scope` carries this wording in every
  payload; if you quote `realized_usd`, quote `scope` with it.

  `lab wait` / `mcp__lab__wait` (v0.12.0) accept a **scheduler-launched (deferred)** job id,
  which they used to reject with exit 2 — a loosening, not a change: every id that worked before
  still works, with the same exit codes. The summary (and each `--done-file` snapshot) gained an
  additive `mirrored: list[str]` naming the ids read from the scheduler's queue mirror rather
  than local `runs/`, whose state can be one scheduler tick stale; a caller that ignores it is
  unaffected. A wait whose *every* job is mirrored polls no faster than every 30s regardless of
  `--interval`, since the mirror cannot refresh faster than the scheduler's tick.

  `lab queue list` (v0.12.0) gained an additive `scheduler_skew` block (`verdict`, `host_version`,
  `client_version`, `detail`), and the scheduler's heartbeat now carries its own `lab_version`. The
  verdict is one of `same` / `host_older` / `host_newer` / `unknown` / `no_heartbeat`, and the set
  may grow — treat an unrecognised value as `unknown`. `host_older` and `unknown` also warn on
  **stderr**: an older
  host deserialises registrations with *its* models and silently drops fields it does not know,
  which is how `--price-cap` was once lost on the deferred path. It is a diagnostic, never a gate;
  nothing refuses to register because of it.

  The MCP `register` / `register_sweep` tools gained the deferred-path arguments `lab register` /
  `lab register-sweep` already had — `price_cap`, `price_cap_strict`, `region`, `zone`,
  `use_spot`, `spot_fallback`, `accelerator_pool`, `max_launch_attempts`, `gpus`, plus `hold`
  (register) and `with_pkg` (register_sweep) — and the MCP `doctor` tool gained `use_cache`
  (`lab doctor --no-cache`). All additive with the CLI's defaults; a test now diffs every
  CLI command against its MCP tool so the two cannot drift silently again.

  `lab queue list` and the MCP `queue_list` tool now return one shared view (`lab.queue_view`):
  the MCP tool gained the `scheduler_skew` block and each entry's `cancel_requested`, both
  additive. The CLI's `entries[].expires_at` is now ISO-8601 with a `T` separator, the form the
  MCP tool always returned, instead of Python's `str()` form with a space; both parse with
  `datetime.fromisoformat`.

  The same change now covers **every** timestamp the CLI prints as JSON (`lab list`'s
  `created_at`, `lab status`'s `started_at`/`ended_at`, `--done-file` snapshots, …): ISO-8601
  with a `T`, identical to the MCP tools. And CLI JSON is now **strict**: a non-finite float (a
  diverged loss logged as `NaN`/`Infinity`) prints as `null`, as the MCP tools always returned it,
  instead of the bare `NaN`/`Infinity` tokens a strict parser (`jq`, `JSON.parse`) rejects along
  with the whole payload. Neither is a frozen surface — the CLI's frozen part is its names, flags
  and exit codes — and a caller using `datetime.fromisoformat` / Python's `json` is unaffected.
  `lab logs` still prints the log tail as plain text (the MCP tool wraps the same lines in
  `{"lines": […]}`); that has always been the command's documented behaviour.

  `no_heartbeat` means the queue holds **no heartbeat object at all** — no tick has ever completed
  against it — and is deliberately **silent**: with nothing published there is no host to call
  old, and the absence is already reported as `heartbeat_age_s: null`. It replaces the `unknown` a
  heartbeat-less queue used to report *together with* a stderr warning claiming the host predated
  the `lab_version` field; a queue whose heartbeat exists but carries no version still reports
  `unknown` and still warns, which is the case that is genuinely evidence of an old host.

  **Durations are a loosening, not a change** (v0.12.0): everywhere `--timeout`-style durations are
  accepted, a compound form (`3h30m`, `1d2h`) now parses alongside the existing `2h` / `30m` /
  plain-seconds forms. Units must be largest-first and appear at most once; `3h30` is still
  rejected, deliberately, because "3h30m" and "3h and 30s" are both plausible readings and this
  value caps billing on a rented machine. `--since` on `lab history` / `lab report` additionally
  accepts an absolute **UTC** date or ISO-8601 datetime (`2026-09-06`, `2026-09-06T14:30`); a bare
  date means the start of that day in UTC, never local time. Durations are still tried first, so
  `--since 20260906` keeps its old meaning of 20,260,906 seconds.

  **Agent-facing reads are bounded by default** (after v0.12.0). One unbounded read measured
  27.7 MB over MCP and 199 MB on the CLI, which no agent context survives:

  | Command / tool | New flag / argument | Default | Opt out | Payload |
  |---|---|---|---|---|
  | `lab metrics` / `metrics` | `--max-points N` / `max_points` | `200` per series, the **newest** | `0` = every point | `series` unchanged; gained `max_points` and `truncated: {name: {returned, omitted}}` (`{}` when nothing was cut) |
  | `lab metrics` / `metrics` | `--downsample` / `downsample` | off | — | the cap spread evenly over the whole series, newest point always kept |
  | `lab list` / `list` | `--limit N` (`-n`) / `limit` | the **newest** `100` jobs, rows still oldest-to-newest | `0` = every job | gained `jobs_total`, `jobs_omitted`, `limit`; `spend` still covers every job |

  This **changes a default**: a caller that read every point from `series` now gets the newest
  200 of each series, and `truncated` says so — check it, or pass `--max-points 0` /
  `max_points=0` for the old behaviour. Likewise `jobs` holds at most 100 rows unless you pass
  `--limit 0` / `limit=0`; `jobs_omitted` is non-zero whenever rows were left out.
  `since_step` keeps its meaning (points with a larger step) and composes with the cap; it is
  now answered from the end of the file, stopping a series at its first step at or below
  `since_step`. That is exact for a series whose steps never go backwards; a series the reader
  sees go backwards is read in full, and a counter reset far back in the file (a restarted run)
  yields the newest run's points past `since_step`.

  Also additive, CLI-only: `lab dashboard --limit N` (`-n`; the most recent 40 jobs by default,
  `0` = all); `lab lint --seeds SPEC`, which checks the `seeds=` key a sharded sweep appends, and
  two new output fields — `check` (`"declared"` when the entrypoint's `get_overrides(known=…)`
  could be read and was checked against, `"heuristic"` for the old grep) and `declared_keys`.
  `lab lint` can now exit 1 where it used to pass: a key the entrypoint does not declare is a
  finding even when its name appears in the source, because the job would refuse it at runtime.
  `lab init`'s report gained `skyignore_uploads` (see *What `lab init` owns*).

  `lab submit` / `lab sweep` / `lab register` / `lab register-sweep` and the `submit`/`sweep` MCP
  tools (v0.12.0) gained additive `--accelerator-pool` / `--max-launch-attempts`. Both default to
  off, so launch behaviour is unchanged unless you pass them, and rotation never raises
  `--price-cap`. `--backend cpu` refuses a pool the same way it already refuses `--accelerators`.
- **Workloads (OpenShift, from the release after v0.14.0)** — `lab workload create | append |
  status | items | manifest | seal | list | wait | pause | resume | cancel | retry | results`
  and the `workload_*` MCP tools follow the CLI and MCP rules here. Also frozen:
  - **The controller's workload API**, under `/v1/workloads`. Admin routes (the controller's
    token, `X-Lab-Token`): `GET /v1/workloads`; for `/v1/workloads/<id>`: `PUT …/bundle`,
    `PUT` (create), `GET` (status), `GET …/items`, `GET …/manifest`, `POST …/append | seal |
    pause | resume | cancel | retry`, and `GET …/files/items/<item>/attempts/<n>/committed/
    <name>` (an accepted result's files, `result.json` included). Worker routes (the workload's
    own token, `X-Lab-Worker-Token`; the admin token never enters a pod): `POST
    /v1/workloads/<id>/claim | heartbeat | checkpoint | release | complete | fail`. Bodies and
    answers can gain fields; existing ones keep their meaning. The commands that change a
    workload refuse a controller of another major version or older than the client; read-only
    commands never check.
  - **The worker SDK `lab.workload`**: `items()`, `Item` (`key`, `group`, `param_id`, `params`,
    `attempt`, `group_dir`, `output_dir`, `checkpoint_dir`, `checkpoint_path`,
    `has_checkpoint`, `stop_requested()`, `save_checkpoint()`, `complete()`, `commit()`,
    `ack()`, `release()`, `fail()`), `WorkloadUnavailable`, `IDLE_EXIT_S` (and
    `LAB_WORKLOAD_IDLE_S`), and `SELF_FENCE_EXIT_CODE` (70). It imports only the standard
    library and `lab.experiment`, so it runs in any worker environment. **The two result
    limits**: a result holds at most 10,000 files (`RESULT_FILES_MAX`), and its `complete`
    request -- the list of the files' names, sizes and SHA-256s -- is at most 4 MiB
    (`MAX_WORKER_BYTES`); `commit()` refuses a result over either before anything is
    committed, and the controller refuses one on every path that accepts a result.
    `result.json` is `{"format": 1, "files": {<name>: {"sha256": …, "bytes": …}}}`, and the
    ledger keeps only its SHA-256 (`result_sha256`) and file count.
  - **On the volume**: a workload's `workloads/<id>/workload.json` (the spec), `ledger.jsonl`
    (the events) and `snapshot.json` (a cache of the fold) each carry `format`, currently
    `1`. A lab reads every format up to its own and refuses a newer one ("written by a newer
    lab") rather than guess; events can gain fields within a format.
- **MCP** — tool names, argument names, and the shape of returned JSON. After v0.12.0 the
  server's `serverInfo.version` is the lab's version (it reported FastMCP's), and `lab mcp`
  starts without FastMCP's banner or its PyPI update check — no network call on start.
  `doctor(cloud="local")` / `lab doctor --cloud local` now return a one-check ok report instead
  of refusing `local` as an unknown cloud (a loosening).
- **Notes** — `lab note` / `lab notes`, their flags, and the record shape in
  `runs/<job_id>/notes.jsonl` and `~/.lab/notes/index.jsonl` (every line carries `v`, currently
  `1`). The per-job file is part of the `runs/<job_id>/` layout below and is copied into
  `lab export` bundles. `lab status` gained a `notes` count; like every other field here it is
  additive, and a caller that ignores it is unaffected. A note whose text cannot be masked is
  never written silently — the ledger's deny-list applies (FR-J1).
  **BREAKING (v0.11.0):** `--agent` is no longer a boolean flag — a bare, value-less `--agent`
  (e.g. `lab note <job_id> --agent -m "..."`) is now a usage error. It takes a value: `--agent=`
  records author `"agent"` (the old bare-flag behavior), `--agent=NAME` / `--agent NAME` records
  `NAME` as the author. Three rounds of guessing whether a stray token after `--agent` was really
  a name or the job id (by shape-matching against today's job-id format) kept finding new
  misfiles — including silently discarding a real, non-standard-shaped job id. A value-bearing
  option removes the guessing entirely; the one-character `=` is the migration.
- **Experiment Contract** — `$LAB_RUN_ID`, `$LAB_RUN_DIR`, `$LAB_SEED`;
  `log_metric(name, value, step)`; `effective_config.json`; non-zero exit on failure.
- **On disk** — the layout of `runs/<job_id>/` and the manifest schema. Field *values* can gain
  members the same way fields can be added: `teardown_status` grew a third non-null value,
  `"unknown"` (v0.7.0), meaning the destroy's outcome could not be read and nothing could verify
  it. `CostInfo` grew `cap_hourly_usd` and `over_cap` (v0.8.0), the cap a job was submitted under and whether the rental honoured it; `over_cap` is three-state, where `null` means the check did not run (no cap, or no price readable) and is not the same as `false`. **Treat an unrecognised value as `unknown`, never as success** — that rule is what makes
  adding one safe. After v0.12.0 an artifact record's `type` for a `*.jsonl` file (`hits.jsonl`,
  `metrics.jsonl`) reads `"table"` where it read `"other"`, in the manifest's `artifacts` and in
  `fetch_artifacts` output (an older manifest keeps `"other"` until its artifacts are next
  collected by `lab fetch`, `lab export` or `sweep-aggregate`). A
  `lab export` bundle therefore now carries those files under `output/`, under the same
  `--max-file-mb` cap as any table. A sweep plan's cells (and the `sweep-aggregate` /
  `sweep-retry` cell view) gained `hits_ref` and `hits`, the cell's concatenated `lab.search`
  `hits.jsonl` and its count; both are `null` on a plan written before them or when no shard
  searched. v0.13.0 adds, all optional: a manifest's `teardown_detail` (how the teardown was
  verified: attempts, destroyed ids, DigitalOcean volumes known / verified gone / refused /
  unverified), `RunSpec.config_overrides` (the keys the config audit judges), a cell's
  `inputs_fingerprint`, and `lab reconcile`'s `pass_errors`, `unreadable_manifests` and
  `other_projects[].runs_dir`. `logs.txt` gained a leading UTC timestamp per line in v0.7.0
  (`LAB_LOG_TIMESTAMPS=0` restores the old format); its *content* has never been frozen, but
  anything parsing it should expect the prefix. A newer lab always reads
  manifests written by an older one; new fields are optional. Every manifest records
  `lab_version`, the release that produced the run, which is what makes that guarantee checkable
  (it reads as `null` on anything written before v0.5.0).

## Free to change at any time

Everything under `lab.*` that is not the above — module layout, internal signatures, the
`lab.core.Lab` Python API — plus the test suite, `research/`, `docs/`, the field reports, and
this repo's own `.claude/` and `experiments/`. Import from `lab.experiment`, `lab.metrics`,
`lab.search` and `lab.workload` (the experiment-side helpers) and drive everything else through
the CLI or MCP.

## What `lab init` owns

`lab init` records a hash of each file it writes in `.lab-scaffold.json`. On re-run it refreshes
files you have not edited, merges `.mcp.json` and the ignore files, and never overwrites anything
you changed — it writes `<file>.new` beside it and warns. It never touches `pyproject.toml`.

Commit `.lab-scaffold.json`: without it, `lab init` cannot tell a file it wrote from one you
edited, and treats everything as yours.

`.skyignore` is special because SkyPilot reads **only** it once it exists, so anything git-ignored
but missing from it is rsynced to the remote box. A `.skyignore` that `lab init` created starts
with a `# lab-init: managed …` line; while that line is there, `lab init` adds whatever the
project has git-ignored since (patterns, plus anchored paths for what only a nested
`.gitignore` hides), and `lab init --check` reports the file as stale until it has. Delete the
line to manage the file by hand — `.lab-scaffold.json` then records it as yours (`"skyignore":
"user"`) and `lab init` never edits it again. A `.skyignore` you wrote yourself is never
rewritten: it is often there precisely to upload git-ignored data, so `lab init` warns on stderr
and lists what it uploads in the report's `skyignore_uploads`, but does not fail `--check` for it.
A `.skyignore` created by an earlier `lab init` (no marker, no ownership recorded) is recognised
by the header it carries and gets the marker on the next run.

## Upgrading

```bash
uv add "laboratory[...] @ git+https://github.com/spicysauce1955-stack/laboratory@v0.6.0"
uv run lab init          # refresh the scaffold for the new version
uv run lab init --check  # in CI: fail if the scaffold is stale
```

Read the CHANGELOG entry for anything marked **BREAKING** before upgrading a project with runs in
flight.

`lab init` reports `from_version`, `to_version` and `skill_changed`, and prints a stderr note when
the skill itself moved. Take that note seriously: the skill is the only scaffold file whose content
is *instructions*, and a capability that ships without being read has not been delivered. Its
"Corrections — things that are no longer true" section is the fastest way to find a workaround you
no longer need.
