# OpenShift workloads: a growing, tracked set of work items — design

Status: draft, 2026-12-07.

## Intent

A team wants to run a long computation on OpenShift with Laboratory. The work is **thousands of
groups, each with hundreds to thousands of records**, computed under one or more **parameter
values** per group. New groups, and new parameter values for existing groups, keep arriving while
earlier work runs. They need to know, at any moment and after any failure: what was accepted,
what finished, what remains, and exactly which inputs produced each result.

Ordinary lab jobs and sweeps are fixed once submitted, and that stays true. What is missing is a
**workload**: one stable ID for a changing collection of work items, appended to safely by
several submissions, executed under one concurrency limit, and verifiable as complete once
intake is closed.

**The real workload** (researcher, 2026-12-07): it needs **GPUs**, and is **thousands of items,
each with its own parameters and a long computation**. Both **people** (their own `oc login`) and
**automated processes** add work.

Their requirements (P0 unless marked) and their acceptance test are the source of this design;
both are summarised in *Goals* and *Acceptance test*. What they already verified on the existing
lab: a timed-out local job's completed rows survived and only the missing row was retried; one
OpenShift CPU job checkpointed, resumed in a second segment and returned a verified artifact.

## Goals

1. **One workload ID across submissions.** Create a workload, append to it, query it and fetch
   its results by one ID. Restarting (or replacing) the submitting client loses nothing: the
   workload and its history live in the cluster.
2. **Safe, repeatable appends.** Every append carries a caller-chosen request ID. Resending the
   same request returns the original receipt; the same ID with different content is a clear
   conflict.
3. **Explicit identity.** A work item is *(group ID, parameter ID)*, and a parameter set never
   changes once accepted. New groups, and new parameters on existing groups, are new items; every
   result names the group and parameters it used. *(The original requirements also versioned each
   group's input data. The researcher confirmed that nothing outside the job changes a group's
   data, so data versioning is dropped; see Non-goals.)*
4. **Defined behaviour for additions mid-run.** A receipt names the groups and parameters the
   append covers. Running work is untouched while new items queue. Two clients appending at once never lose an append and never create a duplicate
   logical item.
5. **Durable progress and one accepted result per item.** An item may take several attempts but
   has at most one accepted result. A worker that dies after writing its result and before
   acknowledging it is reconciled. A partial result is never accepted.
6. **Operator controls at the workload level:** pause, resume, cancel, retry (all failed items,
   or chosen ones). A paused item says whether it has a usable checkpoint or will restart.
   Completed results survive every operation.
7. **Accurate completion status:** counts of accepted, queued, running, succeeded, failed and
   cancelled items; unresolved items listable by ID; **caught up** (nothing queued or running,
   intake still open) distinguished from **finished** (sealed, every item terminal). An explicit
   **seal** closes intake and makes completeness checkable.
8. **Bounded resources.** One workload-wide limit on items in flight, across all appends and
   retries. The namespace's effective quota is shown, each waiting item says why it waits, and a
   GPU workload in a namespace whose GPU quota is zero is refused with an actionable message
   before anything is created.
9. *(P1)* "What changed since this cursor" on items and results. (Pagination itself is P0 here,
   see *Status*. Data already in the cluster is read through the existing `--mount`, from the
   first release; P1 records the mounts in each result's provenance.)
10. *(P1)* Per-result diagnostics: group and parameter IDs, code revision, environment,
    attempt history, checkpoint used, artifact checksum; queue time, run time and failure reason
    reported separately.

## Non-goals

- **Versioning group data.** The original requirements tracked a version of each group's input
  data. The researcher: each job is fully described by its parameters, which never change, and a
  group's data is changed only by the jobs that run on it. So the lab tracks no data versions and
  holds no input data; it gives each group a folder the jobs own (below).
- **Any backend but OpenShift** (decided by the researcher). Local, SkyPilot and the R2
  scheduler are untouched. Tests run the controller in-process against the existing fake
  Kubernetes client.
- **Changing code inside a workload.** The code bundle is fixed when the workload is created;
  appends add data and parameters only. A code change is a new workload. *(Builder's call, shown
  to the researcher, not objected to.)*
- Dependencies between items, DAGs, or any ordering promise beyond "older work first".
- Laboratory interpreting group data or results. Both are opaque bytes; the application owns
  their format, the computation and its checkpoint format.
- Different resources per item. Every worker of a workload has the same CPU/memory/GPU request.
- Per-item metrics streams. `log_metric` inside a worker still writes to that worker's
  `metrics.jsonl`; an item's output is its result files.
- Kueue, multi-cluster, mirroring results to R2.

## Anti-goals (failure even if it "works")

- **An item counted twice, a partial result accepted, or a completed result lost** through any
  failure or operator action.
- **A worker holding GPUs after the window closes.** Workers are segments and get exactly the
  window enforcement segments have today (wrapper, `activeDeadlineSeconds`, controller delete),
  not a second implementation of it.
- **The controller's admin token inside a job pod.** Workers get a narrower credential (below).
- **Per-item cost in the controller's tick.** The tick reads every unsettled *job* (~9.5 ms each
  on an EFS-like volume; past ~3,000 the close-time tick overruns, finding S-3). Items must never
  become jobs or enter that per-job path.
- **A silent, unbounded retry loop.** Every item has an attempt limit; exhausting it fails the
  item with the attempts' reasons.
- **No wait primitive.** Without `lab workload wait`, callers write polling loops (the
  98,654-poll incident). The wait command ships with the status command.

## Constraints (facts of the existing system)

- **The controller** (`lab openshift controller`) is a 1-replica Deployment with
  `strategy: Recreate`, ticking every 30 s, serving a stdlib `ThreadingHTTPServer` on port 8080
  behind a ClusterIP Service. Every route but `/healthz` needs the shared admin token
  (`X-Lab-Token`). The laptop reaches it over a `pods/portforward` tunnel. Its pod is limited to
  500m CPU and 512 MiB, and an upload through the tunnel is capped at 512 MiB
  (`MAX_BUNDLE_BYTES`); the workload ledger lives in that memory.
- **The shared volume** (`lab-data`, RWX, EFS/CephFS-like) is the controller's only source of
  truth. On such volumes a freshly written file can stay invisible to another client for up to
  a minute; the controller already waits `RECORD_GRACE_S` (120 s) for segment records for this
  reason.
- **Job pods** run under `restricted-v2`, with `automountServiceAccountToken: false`. They can
  reach the controller's Service over the cluster network (the server's docstring already treats
  this as an attack surface). The segment pod env sets `NO_PROXY` to include `.svc`.
- **The controller's Role** has no rights on Secrets; `lab openshift setup` (the researcher's
  login) does.
- **Every OpenShift job runs only inside a schedule window**, CPU jobs included. The real
  workload needs GPUs, so its workers simply follow the GPU windows; no separate CPU schedule is
  needed.
- **Today's cap counts GPUs only:** a CPU job counts 0 and is bounded only by the namespace quota.
- **Conventions:** CLI and MCP are thin shells over `lab.core.Lab` (parity test);
  `mypy --strict` and `ruff` gate; tests never touch real infrastructure; stdout carries only
  JSON; the controller must match the laptop's lab version; secrets never reach a manifest or a
  log (FR-J1).
- **Ownership is proved, never assumed** (incident 2026-08-20): anything the lab deletes or
  reports as its own carries the `lab-runs-dir` label and is matched against the job store or
  the user-global index.

## Approaches

**Where the workload's record lives** (researcher: OpenShift-only, record in the controller).
- *In the controller, on the shared volume — chosen.* The controller is the only always-on
  piece and a single writer, so appends from several clients serialise there, a restarted client
  recovers by ID alone, and the limit holds with the laptop closed.
- *In the laptop's `runs/`* — rejected: per-machine, so two clients see two workloads, and
  nothing enforces the limit while the laptop is closed.
- *In R2* — rejected: the OpenShift design rules out the cluster depending on R2.

**How workers get items** (researcher picked B against the proposer's recommendation of A).
- *A. The controller hands out fixed chunks.* It packs waiting items into a chunk and starts an
  ordinary segment Job per chunk; the worker computes its list and exits. Reuses everything,
  but pays a pod start (~12 s warm) per chunk, and additions wait for the next chunk.
- *B. Long-running workers pull items — chosen.* The controller keeps up to N worker pods
  running; each loops "claim an item, compute it, publish the result, report it done" until
  nothing is left. Additions are picked up at once, and the pod start is paid once per worker.
  Cost: a new, authenticated channel from pods to the controller, item leases with heartbeats,
  and a way to hand items back at a window close or a pause. That machinery is this design's
  core.
- *Packing items into fixed jobs at append time* — dropped: it binds items to jobs before
  anyone knows which will fail, so retries become one-item jobs.

## Design

### Vocabulary

| Term | Meaning |
|---|---|
| **workload** | One ID (`w-YYYYMMDD-HHMMSS-xxxxxx`), one fixed code bundle and entrypoint, one worker resource request, one limit, and a growing set of items. States: `open` → `sealed` → `finished`; or `cancelled`. Orthogonally `paused`. |
| **group** | A caller-named set of items (`group_id`). Groups can be added at any time. Each has a **group folder** on the volume that its jobs read and write; the lab never interprets it. |
| **parameter** | A caller-named parameter set (`param_id` → a JSON object). Immutable: the same ID with different values is a conflict. |
| **item** | One `(group_id, param_id)`: one job, in the researcher's words. Its key is `<group_id>/<param_id>`. The unit of tracking, retry and results. |
| **attempt** | One claim of an item by a worker. Numbered from 1; each has its own result staging directory. |
| **worker** | A pod running the workload's entrypoint, which pulls items through the SDK. To the controller it is a segment Job of a controller-owned job, so it inherits windows, caps and GPU-release accounting. |
| **append** | One request adding groups, parameters and items, with a caller-chosen `request_id`. Its durable answer is a **receipt**. |

### Components

1. **Workload ledger** (`src/lab/openshift/workload/ledger.py`, pure model + file I/O): the
   workload's state on the volume, held in memory by the controller and rebuilt from disk on
   start.
2. **Workload decision** (`…/workload/decide.py`, pure, table-tested like `decide.py`): given a
   workload's state, the time, the schedule and the cap, which workers to start or stop, which
   leases have expired, which items to requeue or fail, and each waiting item's reason.
3. **Controller integration:** the tick runs the workload decision once per workload (cost
   proportional to *workloads*, not items) and hands worker starts and stops to the existing
   segment machinery. The HTTP server gains `/v1/workloads/…` routes: admin routes for the laptop,
   and worker routes for pods.
4. **Worker SDK** (`src/lab/workload.py`, experiment-side like `lab.experiment` and `lab.search`:
   no imports from `lab.store`/`lab.core`, stdlib HTTP only), the loop the application writes
   its computation into.
5. **Laptop surface:** `Lab.workload_*` methods in `lab.core`, `lab workload …` CLI commands and
   the matching MCP tools, plus a local pointer file per workload.
6. **Setup and preflight:** `lab openshift setup` creates the worker credential Secret; `lab doctor
   --backend openshift` gains a check that a pod can reach the controller's Service.

### The ledger on the volume

```
<root>/workloads/<wid>/
  workload.json          # immutable: entrypoint, resources, limit, attempt limit, code ref, owner labels
  code.tar.gz            # the bundle (FR-B1 provenance rules unchanged)
  ledger.jsonl           # append-only events, each with a sequence number; fsynced before any reply
  snapshot.json          # the folded state at some sequence number (written whole, os.replace)
  requests/<request_id>.json  # the receipt and the request's content digest
  groups/<group_dir>/    # the group folder: written only by the group's jobs, never read by the lab
  items/<item_dir>/
    checkpoint/          # the item's last committed checkpoint (survives attempts)
    attempts/<n>/        # staging, then the committed result of attempt n
```

- **The controller is the only writer** of `ledger.jsonl`, `snapshot.json`, `requests/` and the
  folded state, under one lock shared by the tick and the HTTP threads. Workers write only inside
  their own attempt's directory, their item's checkpoint staging (see *Results*) and their
  group's folder.
- **Durable before acknowledged:** an event is appended and fsynced before the HTTP reply that
  reports it. That is what makes a lost response safe to resend.
- Events (indicative): `created`, `appended` (carries the whole receipt), `claimed`, `released`,
  `checkpointed`, `completion_claimed`, `accepted`, `attempt_failed`, `lease_expired`,
  `item_failed`, `retried`, `paused`, `resumed`, `cancelled`, `sealed`, `finished`. Heartbeats are
  in memory only, never logged.
- On start the controller loads `snapshot.json` and replays later events. A snapshot is written
  every N events (builder's N). The sequence number doubles as the P1 cursor.
- `item_dir` and `group_dir` are filesystem-safe encodings of the keys (builder's call: e.g. a
  hash prefix plus a sanitised key), since group and parameter IDs are caller text.

### Item identity and what an append creates

An append is one small JSON document; nothing is uploaded with it:

```json
{
  "request_id": "2026-12-07-batch-0042",
  "params": [{"id": "p2", "values": {"scale": 2}}],
  "items":  [{"group": "g00017", "params": ["p2"]},
             {"group": "g01999", "params": ["p1", "p2"]}]
}
```

- `params` declares parameter sets. A known ID with identical values is a no-op; different values
  are a conflict, and the whole append is refused. A parameter set declared in an earlier append
  can be used again by ID.
- `items` is **explicit**: each entry pairs a group with the listed parameters. A group that does
  not exist yet is created by its first item. Nothing fans out implicitly.
- An item that already exists (same group and parameter ID) is reported in the receipt as
  `already_present` with its current state, and not duplicated.
- The **receipt** lists the groups it touched (and which of them are new), the parameters,
  `items_added`, `items_already_present`, the event sequence number and `accepted_at`. For large
  appends the item lists are counts plus a cursor into `lab workload items`.

### Appends: idempotency, conflicts and concurrent clients

- The **request digest** is SHA-256 over the canonical JSON of the append. The client computes
  it and sends it; the controller recomputes it.
- Under the lock: if `requests/<request_id>.json` exists with the same digest, the stored receipt
  is returned (`200`, `"replayed": true`). With a different digest: `409` naming both digests.
  Otherwise the append is validated and a single `appended` event commits the whole of it. The receipt file is written after the event; on replay, the
  event is the truth if the two disagree.
- Concurrent appends from different clients serialise on the lock. Each one either adds an item
  or finds it already present, so none is lost and none is duplicated.
- An append to a sealed or cancelled workload is refused (`409`, saying which).
- `create` also takes an optional `request_id`, so a lost create response does not leave an
  orphan workload.
- An append travels through the existing tunnel as one request. Thousands of items is a few
  hundred KB of JSON, far inside the tunnel's 512 MiB limit.

### Workers: how many, when, and their lifecycle

- **The limit** (`--max-workers N`, required at create) is the workload's concurrency: at most N
  items in flight at once, across all appends and retries. Each worker holds at most one item at
  a time *(builder's call; `max_items` is in the claim API from the start, fixed at 1 in v1)*. It
  is enforced twice: the controller never runs more than N workers for the workload, and the
  claim route refuses a claim that would put more than N leases out. *(Amended 2026-12-08,
  ruling P2-R13: a lease whose worker has already handed in its result -- `completion_claimed`,
  waiting only for the controller to verify it -- does not count, because nothing is computing
  under it; checkpoints and heartbeats on such a lease are refused, and worker jobs stay at N.)*
- **One job per group at a time** (researcher's decision, 2026-12-07: jobs change their group's
  data, so two of one group must never run together). The claim route hands out the oldest queued
  item **whose group has no item in flight**. A group is free again only when its item's attempt
  has ended cleanly (`complete`, `fail`, `release`), or, after its lease expired, once the worker
  that held it is **confirmed gone** (its segment's pod no longer pending or running, as the
  existing release accounting already establishes). An expired lease alone does not free the
  group: a worker cut off from the controller may still be writing. As a second fence, the SDK
  ends its own process once it has gone a full lease period without renewing its lease.
- The controller's target is `min(N, running items + groups that are free and have a queued
  item)` while the workload is open or sealed and not paused, and 0 otherwise. So a single new
  item gets one worker, not N, and a backlog inside one group gets one worker.
- A worker is a controller-owned job whose segment Job is created by the existing segment code,
  so it gets the window (start only with `min_slice` left; stop at `close - grace`), the per-model
  GPU cap (a GPU workload's workers are also bounded by it), `waiting_reason`, quota and
  never-fits detection, and GPU-release accounting. **A worker never resumes:** when its segment
  ends for any reason, that worker job is finished, and the workload decision starts new ones as
  needed. Items carry the resumable state, not workers.
- A worker with nothing to claim long-polls the claim route (up to ~60 s per call) and exits
  0 after an idle period (default 5 min, builder's call).
- **Long items and GPU windows.** One item can outlast a window, so the per-item checkpoint is
  the normal path, not an edge case. *(Builder's calls, mirroring the rules ordinary jobs have
  today:)* an item released at a window close twice without ever committing a checkpoint is
  failed with "cannot resume: no checkpoint after 2 windows"; and the claim route does not hand
  out an item **with no checkpoint** when less than the schedule's `min_slice` is left in the
  window (an item with one may still resume).
- Workers take the existing `--mount <pvc>:<path>[:ro]` and `--secret-env` options at `create`,
  so they can read data already in the cluster from the first release.
- **Ordering against ordinary GPU jobs** *(builder's call)*: a worker queues under the per-model
  cap like any job, by the time the workload *asked for that worker*, not by the workload's
  creation time (a weeks-long workload would starve every later job) and not by the worker job's
  creation (the same as asking time here). No preemption. Workers end at every window close, idle
  exit and pause, so a long workload's workers fall in behind jobs submitted meanwhile, which is
  the fairness the strict oldest-first cap already gives. A workload's own limit is its only
  bound inside the cap; it may take the whole cap if nothing older is waiting.
- Worker jobs are labelled with the workload ID and the creator's `lab-runs-dir` hash. Finished
  worker jobs are garbage collected with the workload's retention.
- **Reconcile** *(builder's call)*. The existing ownership proof does *not* cover workers by
  itself: their IDs are the controller's, in no `runs/` and no index. So `create` writes the
  workload ID and this `runs_dir` into the user-global index, and a worker Job is this store's
  iff its workload label names a workload that is. `lab reconcile` reports such workers; with
  `--apply` it deletes a worker Job only when the controller confirms the workload is cancelled or
  finished, or the worker job itself is finished. With the controller unreachable it reports and
  deletes nothing (the wrapper and the Job deadline still end every worker by its window's close).
  Workers of a workload that is not provably this store's land in `openshift_unattributed` as
  today.
- **Shared workspace** *(left to the builder, with a constraint)*: building a venv per worker on
  an NFS-like volume costs thousands of small-file round trips (finding S-5), so workers of one
  workload should share one extracted `code/` and one `venv/`, built once under a guard that
  survives a pod killed mid-build.

### The worker channel

- **Credential.** `lab openshift setup` creates a second Secret, `lab-worker-token`, mounted into
  worker pods via `secretKeyRef`. It authorises **only the worker routes**, and only for a
  `worker_id` that is a live worker job of that workload. The admin token never enters a job pod.
  *(Builder's call: the exact scoping, e.g. an HMAC of the workload ID, as long as a worker cannot
  call an admin route or act on another workload.)*
- **Address.** `LAB_CONTROLLER_URL=http://lab-controller.<ns>.svc:8080`, plus `LAB_WORKLOAD_ID`
  and `LAB_WORKER_ID` in the worker's env. `lab doctor` gains a check that a pod can reach it (a
  NetworkPolicy may block pod-to-pod traffic in some namespaces).
- **This channel has never been exercised.** Nothing in the system sends traffic from a pod to the
  controller today (the wrapper only writes to the volume), and the researcher's rights may not
  include changing a default-deny NetworkPolicy. **Plan 2 starts with a live probe** (a pod in the
  namespace calling `/healthz` on the Service) on the sandbox and the `gcp-gpu` stand-in, and the
  same check runs on the team's cluster before anything else is built on it. If the team's
  cluster blocks it, approach B cannot work there: the build stops and goes back to the
  researcher. There is no silent fallback to A.
- **Routes** (all `POST`, JSON, under `/v1/workloads/<wid>/`):
  - `claim {worker_id, max_items}` → zero or one item: key, attempt number, `lease_id`,
    `lease_expires_at`, the group ID, parameter values, the group folder's path, the checkpoint
    path and whether a
    committed checkpoint exists, and the attempt's staging path. Long-polls while nothing is
    claimable.
  - `heartbeat {lease_id}` → extends the lease and tells the worker whether to `continue` or
    `stop` (workload paused or cancelled, item cancelled).
  - `checkpoint {lease_id}` → after the SDK has committed a checkpoint (below), records it.
  - `release {lease_id, reason}` → the item goes back to `queued` without using up an attempt
    (window closing, pause), with or without a checkpoint.
  - `complete {lease_id, files: {name: sha256}}` → see *Results*.
  - `fail {lease_id, reason}` → the attempt failed; the item is requeued or, at the attempt limit,
    failed.
- **Leases.** Heartbeat every 20 s; a lease expires 120 s after the last one *(builder's numbers;
  they must exceed a controller restart plus the volume's visibility lag)*. **After the
  controller starts, no lease expires until a full lease period has passed**, since it could not
  hear heartbeats while it was down. An expired lease is handled like a silent worker loss (see
  *Results*).
- **Controller down.** The SDK retries every call with backoff for up to a lease period, then
  stops claiming, leaves the result committed on the volume if it got that far, and exits
  non-zero (the self-fence above). The controller reconciles from the volume when it returns.
- **Load.** One fsynced ledger append per state change (claim, complete, accept, …), about four
  per item; heartbeats cost no I/O. On an EFS-like volume (single-digit ms per fsync) that is tens
  of items per second, far above the expected rate of real items. The acceptance test measures it.

### Results: commit, verification, acceptance

- The SDK gives each attempt a staging directory, `attempts/<n>/staging/`. The application writes
  its result files there. **Commit** = fsync the files, write `result.json` (the file names,
  sizes and SHA-256s), then rename `staging/` to `committed/`, a single atomic rename in one
  directory. Nothing outside `committed/` is ever read as a result, so a partial write is never a
  result.
- **`complete`** carries the same checksums. The controller records `completion_claimed`, checks
  `committed/` against them, and records **`accepted`** for that attempt if the item has no
  accepted result yet. If the files are not yet visible (the volume's lag), it keeps checking
  within a grace like `RECORD_GRACE_S`; the worker does not wait for this.
- **Exactly one accepted result:** the first committed, verified attempt wins. Any later one
  (a worker that kept running after its lease expired) is recorded as `superseded`, kept for
  diagnosis and never reported as the result. Its heartbeat already told it to `stop`.
- **The wrote-but-did-not-acknowledge case:** when a lease expires, the controller looks at that
  attempt's directory. A `committed/` whose `result.json` checksums verify is accepted, exactly as
  if `complete` had arrived. Anything else (`staging/` only, or checksums that fail) marks the
  attempt `lost`, and the item is requeued. A lost attempt counts toward the attempt limit
  *(builder's call; a separate, larger limit for losses is acceptable)*.
- The accepted result's `result.json` (with checksums) is what `lab workload results` returns, and
  what the final manifest lists.

### Attempts, failure and retry

- `--max-attempts` (default 3) per item. An application error (`fail`, or an exception escaping
  the SDK loop body) and a lost worker both consume an attempt; a release for a window close or a
  pause does not.
- At the limit the item is `failed`, keeping every attempt's reason. `lab workload retry <wid>`
  requeues all failed items, or `--items K1 K2 …` only those, with a fresh attempt budget;
  attempt numbers continue, so history is never overwritten. Succeeded items are never retried.
- Queue order is acceptance order; a retried or released item keeps its original place, so older
  work finishes first *(builder's call)*.

### Checkpoints per item

- `item.checkpoint_dir` is a staging directory; `item.save_checkpoint()` commits it the same way
  as results (fsync, then rename over `checkpoint/`, keeping the previous one until the rename),
  then calls `checkpoint`. A claim reports `has_checkpoint`; the application loads from it.
- Status reports each queued item with a committed checkpoint as `resumes_from_checkpoint`, and
  the rest as `restarts`. That is the "usable checkpoint or will restart" answer for a pause.
- An item's checkpoint is deleted once its result is accepted (and with the workload's retention).

### Operator controls

| Command | Effect | Completed results |
|---|---|---|
| `pause` | No new claims; heartbeats answer `stop`; the SDK sets `stop_requested()` for the item in flight, the application saves a checkpoint (or not) and the SDK releases it; workers then exit. | kept |
| `resume` | Clears the pause; the workload decision starts workers again. | kept |
| `cancel` | Every unresolved item becomes `cancelled`; workers are stopped as by a pause; the workload is `cancelled` and accepts nothing more. | kept and retrievable |
| `retry` | Failed (or listed) items back to `queued` (above). | untouched |
| `seal` | Closes intake. Further appends are refused. When every item is terminal the workload becomes `finished`. | untouched |

Every control is an event in the ledger. Control requests are idempotent (pausing a paused
workload is a no-op that says so).

### Status and completeness

`lab workload status <wid>` (JSON on stdout):

```json
{
  "workload_id": "w-20261207-141500-3fa2c1",
  "state": "open", "paused": false, "progress": "caught_up",
  "items": {"accepted": 4200, "queued": 0, "running": 0, "succeeded": 4180, "failed": 20,
            "cancelled": 0},
  "workers": {"limit": 4, "running": 0, "waiting": {}},
  "waiting_reasons": {},
  "quota": {"cpu": {"hard": "3", "used": "0"}, "pods": {"hard": "10", "used": "1"},
            "nvidia.com/gpu": null, "effective_workers": 2},
  "last_event_seq": 18734, "intake": "open"
}
```

- `progress`: `working` (something queued or running), `caught_up` (nothing queued or running,
  intake open), `finished` (sealed, every item terminal), `blocked` (nothing can start; see
  below). The researcher-facing distinction is caught up versus finished.
- `failed` items do not stop `caught_up`/`finished`; completeness is judged on the manifest.
- `lab workload items <wid> [--state queued,running,failed] [--group G] [--limit/--cursor]` lists
  items by ID with their state, group, attempts, last reason and checkpoint status. It is
  paginated from the start, because a workload has thousands of items and every response goes
  through the tunnel.
- **Waiting reasons**, per workload and per queued item: `paused`, `window_closed` /
  `waiting_for_window`, `worker_limit` (all N busy), `group_busy` (another job of its group is
  running), `gpu_cap`, `quota` (the segment's own
  `waiting_reason`, e.g. "exceeded quota"), `starting` (a worker is being created), `blocked:`
  plus the preflight's reason.
- **Effective quota:** the namespace quotas that apply to a worker (the existing
  `check_ocp_quota` arithmetic), and `effective_workers` = how many workers the quota leaves room
  for, when that is fewer than the limit.
- **The final manifest** (`lab workload manifest <wid>`): every item key with its state, its
  parameter values (and their digest), the accepted attempt and its `result.json` checksums, plus
  the workload's code revision. Once the workload is `finished` this is the complete, checkable
  answer.

### Preflight: blocked before anything is created

`create` (and every `append`) runs the cheap preflight: the controller is reachable and the same
version, the worker token Secret exists, and the namespace quota can hold one worker. **A GPU
workload in a namespace whose GPU quota is a hard 0** (or below one worker's request) is refused
at `create` with the quota's name, its numbers and what to ask the cluster admin for. A schedule
with no window, or a GPU model with no cap, is reported the same way. A quota that changes after
creation shows up as `progress: blocked` with the same message. As everywhere in `lab doctor`,
only definitive negatives refuse; a check that cannot answer is reported and does not block.

### The laptop surface

```
lab workload create   --entrypoint "uv run python worker.py" --max-workers 4
                      [--accelerators L4:1] [--cpus N --memory M] [--max-attempts 3]
                      [--request-id ID] [--name NAME] [--no-dirty]
lab workload append   <wid> --request-id ID --file append.json [--data-dir DIR]
lab workload status   <wid>
lab workload items    <wid> [--state ...] [--group G] [--limit N] [--cursor C]
lab workload results  <wid> [--to DIR] [--since SEQ] [--limit N]
lab workload manifest <wid>
lab workload pause|resume|cancel|seal <wid>
lab workload retry    <wid> [--items KEY ...]
lab workload wait     <wid> --until caught-up|finished [--timeout 6h]
lab workload list
```

- Each is a thin shell over a `Lab.workload_*` method; the MCP server gets the matching tools, and
  `test_cli_mcp_parity.py` covers them.
- **Automated appenders** (researcher: both people and automated processes add work). People use
  their own login and the admin path, as for every lab command. An automated process gets
  `lab-appender-token`, a third Secret created by `lab openshift setup`, which authorises
  `append` and the read-only commands (`status`, `items`, `results`, `manifest`, `wait`) and
  nothing else: no create, pause, resume, cancel, retry or seal *(builder's call)*. Inside the
  cluster it calls the Service directly. Outside, it also needs a Kubernetes identity allowed to
  port-forward: setup can create an optional `lab-appender` ServiceAccount with only `list` on
  pods and `create` on `pods/portforward`, and a long-lived token for the pipeline's kubeconfig.
  Both tokens are rotatable by re-running setup with `--rotate-appender-token`. Neither token ever
  reaches a manifest or a log (FR-J1).
- The laptop keeps a pointer, `runs/workloads/<wid>.json` (context, namespace, controller host,
  created_at), and an entry in the user-global index. **The ID alone is enough to recover:**
  without a pointer, `LAB_OCP_CONTEXT`/`LAB_OCP_NAMESPACE` locate the controller and the workload
  is read from it. A replaced laptop loses nothing.
- `create` builds the code bundle with the existing `create_bundle` (FR-B1: a dirty tree is
  snapshotted, or refused with `--no-dirty`).
- `status`, `items`, `results` and `manifest` are read-only, so the event ledger rate-limits their
  successful calls like `lab status`. `wait` polls the controller at a floor of 30 s and writes
  nothing per poll.

### The worker SDK

```python
from lab.workload import items

for item in items():                      # claims one at a time; heartbeats in a thread
    group = open_group(item.group_dir)    # the group folder, in the application's own format
    state = load(item.checkpoint_dir) if item.has_checkpoint else None
    for chunk in work(rows, item.params, state):
        if item.stop_requested():          # window closing, pause, or cancel
            save(chunk.state, item.checkpoint_dir)
            item.save_checkpoint()
            item.release()                 # back to the queue, no attempt used
            break
    else:
        write_result(item.output_dir / "result.csv")
        item.complete()                    # commit, then acknowledge
```

- `items()` stops when the controller says the workload is paused, cancelled, or idle past the
  idle period, or when the window's stop file appears. An exception escaping the loop body is
  reported as `fail` with its message (masked by `lab.events.sanitize`), and the loop goes on to
  the next item.
- `item.commit()` and `item.ack()` are also public, separately (`complete()` is both), so the
  acceptance test can die between them.
- New parameters reach running workers as data on the next claim; no worker changes.
- **What the lab does not undo:** a job's writes to its group folder. A failed or lost attempt
  leaves whatever it wrote there, and the next job of that group (a retry, or another parameter)
  sees it. The application must make its group writes safe to repeat, or keep them in the item's
  checkpoint until it commits. Laboratory guarantees only that no two jobs of a group write at
  once. The guide says so prominently.

### Upgrades while a workload is open

*(Builder's call.)* A workload is meant to run for days or weeks, so it must outlive a lab release.
Workers import `lab.workload` from the workload's fixed code bundle, so after an upgrade the
controller is newer than the SDK talking to it, and it replays a ledger an older version wrote.

- `ledger.jsonl` events, `snapshot.json` and `workload.json` carry a format version from the first
  release. The controller reads every older format; it never rewrites history in a newer one
  except through a snapshot.
- The worker routes are versioned (`/v1/workloads/...`; the SDK sends its version). A controller
  serves at least the previous MINOR's worker API. Older than that, a claim is refused with a
  message naming the versions, and the workload shows `progress: blocked`.
- The laptop's workload commands check API compatibility (the controller is the same version or
  newer within the same major), not exact equality, so appending clients don't all have to
  upgrade at once. The existing exact-match rule for ordinary jobs is unchanged.
- `lab openshift setup` lists open workloads whose bundles pin an SDK it no longer serves, and
  asks before upgrading (refuses without a tty, like `reconcile --apply`).
- Tests replay a ledger written by the previous format and drive an older SDK against the new
  controller.

### Provenance and diagnostics

P0 records, per item: the group ID, the parameter ID and values digest, the workload's code revision (bundle SHA and diff reference), every attempt (worker
ID, claimed/ended times, outcome, reason, whether it started from a checkpoint and which attempt
wrote that checkpoint), and the accepted result's checksums. P1 adds: the environment (image
digest, `uv.lock` hash) in `workload.json`; queue time (accepted → first claim), run time
(summed attempt durations) and failure reason as separate fields in `items` and `manifest`; and
`--since <seq>` on `items` and `results` for "what changed since this cursor".

### Failure cases

| What happens | Outcome |
|---|---|
| Append accepted, response lost; client resends | The same receipt, `"replayed": true`; no duplicate items. |
| Same `request_id`, different content | `409` with both digests; nothing applied. |
| Two clients append overlapping items at once | Serialised; the second receipt lists the overlap as `already_present`. |
| Worker pod killed mid-item | Lease expires; attempt `lost`; item requeued (from its checkpoint if it committed one); its group is held until the pod is confirmed gone. |
| Worker cut off from the controller but still running | Its lease expires; the group stays held (pod not confirmed gone); the SDK ends the process after a lease period without renewal; then the group is freed. |
| Worker killed after `commit`, before `ack` | Lease expires; `committed/` verifies; attempt accepted. |
| Worker's lease expired but it later completes | First verified result wins; the other is `superseded`. |
| Controller restarts | Ledger replayed; no lease expires for a lease period; workers' calls retry through the gap. |
| Window closes | The SDK's `stop_requested()`; items released with or without a checkpoint; workers end like any segment. |
| Submitting client replaced | `lab workload status <wid>` from anywhere with the context. |
| Item fails every attempt | `failed` with every reason; `retry` brings it back with history intact. |
| Volume full | Claims stop (`progress: blocked`, `storage_full`), as segments do today. |

## Testing

- Pure, table-tested: ledger folding and replay (including a torn last line), append validation,
  digest canonicalisation, conflict rules, the workload decision (targets, lease
  expiry, restart grace, waiting reasons), lease and attempt accounting.
- The controller in-process against `tests/fakes/fake_kube.py`, with real HTTP routes and a temp
  volume: concurrent appends from threads, replays, kills between commit and ack, restarts
  mid-run, windows closing mid-item, pause/resume/cancel/retry/seal.
- The SDK against an in-process controller.
- An NFS-like visibility simulation for the verification grace (files hidden from the controller
  for a configurable time).
- CLI/MCP parity; the packaging test with the `openshift` extra (the SDK must import without it).

## Acceptance test (the requesting team's), as a runnable harness

`scripts/acceptance/workload_acceptance.py --context <ctx>` with a fixture entrypoint
`experiments/example_workload.py`: each group's 1,000 integers are derived from its group ID
(a seeded generator), and the first job of a group writes them into its group folder; parameter
`p` with values `{"k": k}` computes `sum(x * k for x in data)`. The harness computes the expected
value of every item independently, from the group ID and `k` alone.

1. Create with a small limit (e.g. 2 on the sandbox's 3-CPU quota). Append 2,000 groups × `p1`.
2. While workers are active: append new groups, and `p2` for a subset of the original groups. Send
   one append twice, and once with the connection dropped before the response is read, then
   resent.
3. Kill one worker pod mid-item (`kubectl delete pod --grace-period=0`); make another die
   between `commit` and `ack` (a fixture flag). Kill the harness's own client process and continue
   from a new process holding only the workload ID.
4. Wait until `caught_up`; append one final batch; seal; wait until `finished`.
5. Compare the manifest with the expected list and values. Report **missing items, duplicate
   accepted results, wrong values, concurrency-limit violations** (from the ledger's claim and
   release times: the maximum number of leases out at once, counted until each attempt hands in
   its result (`completion_claimed`, P2-R13), must not exceed the limit; and sampled
   running worker pods) **and same-group overlaps** (two items of one group in flight at once,
   from the same times), each of which must be zero. The fixture adds a `p2` to many groups, so
   overlaps would be possible if the rule were broken. Also report peak memory (the controller's,
   from `/healthz`, and each worker's cgroup `memory.peak`, written into its segment record),
   queue latency (accepted → first claim), processing rate (items per second), and recovery time
   (kill → the item's next claim → its acceptance).

It runs in CI in-process at full size, and live on the sandbox (CPU) and, for the GPU path, on the
`gcp-gpu` stand-in.

## Delivery

Three plans, one MINOR release (v0.15.0) at the end:

1. **The record:** the ledger, item identity, create/append with request IDs and
   conflicts, status/items/manifest, seal, preflight, the laptop surface (without execution).
2. **Running items:** the worker credential and routes, the SDK, worker jobs under the limit and
   windows, leases, commit and verification, attempts and retry, pause/resume/cancel, per-item
   checkpoints, waiting reasons and quota, `wait`.
3. **The acceptance harness** and its live runs, with results in a doc next to the OpenShift
   stress results.

P1 (the `--since` cursor, mounts in provenance, the full diagnostics) follows as its own plan;
the ledger sequence number is shaped for it from the start.
`COMPATIBILITY.md` gains the controller's workload API and the SDK; `CHANGELOG.md`, the
OpenShift guide, a new `docs/guides/workloads.md`, the skill and CLAUDE.md's key facts are
updated.

## Left to the builder

- The ledger's on-disk encoding, the snapshot interval, and `item_dir`'s encoding.
- How worker jobs plug into the controller's segment machinery, as long as windows, caps,
  waiting reasons and GPU release are the existing code, and workers never enter the per-job
  decision as resumable jobs.
- The shared workspace for a workload's workers, and its build guard.
- The worker token's exact scoping.
- Lease and heartbeat timings, the verification grace, and the idle period (stated above as
  starting points).
- Retention and GC of finished workloads, worker jobs, superseded attempts and group folders.
