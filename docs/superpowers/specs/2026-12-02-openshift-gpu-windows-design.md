# OpenShift GPU backend with daily windows — design

Status: draft, 2026-12-02.

## Intent

The researcher has access to an internal **Red Hat OpenShift** cluster with **H100s** (and other
NVIDIA GPUs). The GPUs are shared: the researcher chooses daily hours when they are theirs, and
**other people use them outside those hours**. They want to run lab jobs there with the usual lab
experience (submit / sweep / status / wait / logs / metrics / fetch, CLI and MCP), with one new
behaviour: a job still running when its window closes **saves its progress and stops**, freeing the
GPUs, and **resumes from that saved progress when the next window opens** — automatically, with the
laptop closed.

## Goals

- `lab submit --backend openshift --accelerators H100:1 ...` (any NVIDIA model the cluster has, any
  count that fits on one node), and `lab sweep --backend openshift`.
- Daily windows, set by the researcher, during which lab jobs may hold GPUs. Nothing of theirs holds
  a GPU outside a window.
- At window close: the job is told to save, given a grace period, then stopped. **GPUs are free by
  the close time even if the laptop is offline and even if the lab's controller is down.**
- At window open: paused jobs resume automatically from their saved progress.
- All enforcement and resumption runs **inside the cluster**. The laptop submits and reads; it is
  never required for a job to pause or resume.
- The Experiment Contract (§7) is unchanged. Saving and resuming is a small opt-in helper in
  `lab.experiment`.

## Non-goals (v1)

- SkyPilot on Kubernetes / `--cloud ocp` (approach 2, below).
- Multi-node or distributed jobs. One job = one pod on one node.
- The R2 deferred queue on OpenShift (`lab register`, price triggers, `--after`). A job submitted
  outside a window already waits for the window; that covers the "run tonight" case.
- Money accounting. These GPUs are internal; cost is a real zero (like `local`). GPU-hours are
  recorded instead.
- Kueue / OpenShift AI integration (later: one queue label on the Job).
- Freezing a process in place (CRIU, CUDA checkpoint). Resume is application-level.
- Automating anything that needs cluster-admin rights.

## Anti-goals (failure even if it "works")

- **A job of the researcher's holding GPUs after the window closes.** This costs someone else's
  time and they find out first. It is this backend's equivalent of the cost-critical teardown path
  (FR-C2) and gets the same care: more than one independent mechanism, and an outcome that can't be
  read is reported as unknown, never as fine.
- Needing cluster-admin privileges (`anyuid`/`privileged` SCC, cluster roles) for normal use.
- A job that never saves progress silently restarting from scratch every window, forever.
- The cluster having to reach the public internet for the lab's own control plane (R2, the
  DigitalOcean scheduler). Package and image downloads are a separate constraint (below).
- Deleting a Job or pod that is not provably this job store's (incident 2026-08-20 rule:
  ownership is proved, never assumed).

## Constraints

- **Namespace-scoped rights only.** The researcher can create what they need inside their
  namespace: Jobs, Pods, PVCs, Deployments, Services, ServiceAccounts, Roles/RoleBindings,
  ConfigMaps. (To be verified on the cluster.)
- **OpenShift's default `restricted-v2` security rules:** pods run as an arbitrary non-root UID with
  no sudo. The runtime image and wrapper must work under that: writable `HOME`/cache directories,
  nothing that needs root.
- **GPUs come from the NVIDIA GPU Operator:** resource `nvidia.com/gpu`, node label
  `nvidia.com/gpu.product` (e.g. `NVIDIA-H100-80GB-HBM3`). MIG slices may exist. (To be verified.)
- **Shared storage:** the controller and job pods on GPU nodes must see the same files. That needs
  a ReadWriteMany storage class (e.g. CephFS from OpenShift Data Foundation, or NFS). (To be verified;
  see *Verify on the cluster first*.)
- **Egress is unknown.** Image pulls (ghcr.io / Docker Hub) and `uv sync` (PyPI) may need an
  internal registry mirror or package index. The image and the package index URL must be
  configurable.
- **Laptop access is via kubeconfig** (`oc login`). OpenShift tokens expire (often 24 h). An expired
  token must produce "log in again", never a wrong job state.
- **Lab conventions:** CLI and MCP are thin shells over `lab.core.Lab` (`test_cli_mcp_parity.py`);
  `mypy --strict` + `ruff` gate; tests never touch real infrastructure (`live_cloud` marker); stdout
  carries only JSON; the `kubernetes` client is a new **`openshift` extra** (the packaging test must
  pass with it).
- **`JobState` gains `paused`.** Additive, but callers that enumerate states must learn it: MINOR
  release, `docs/COMPATIBILITY.md` + `CHANGELOG.md`.

## Approaches

1. **Native OpenShift backend — chosen.** The lab creates standard Kubernetes Jobs directly, and a
   small lab controller in the namespace pauses and resumes them on the schedule. Kubernetes' own
   Job **suspend** is the pause primitive: suspending a Job sends its pods SIGTERM, waits the grace
   period, removes them (freeing the GPUs), and resuming recreates them. Runs as an ordinary user.
   Cost: new code (a backend about the size of `local`, plus the controller) and a runtime image.
2. **SkyPilot's Kubernetes support + the existing scheduler inside the cluster.** Most reuse on
   paper, but needs the admin `anyuid` exception, a SkyPilot API server in-cluster, and R2
   reachable from the cluster. SkyPilot has no pause, so every window is a full teardown and
   re-setup (minutes of GPU time per window). Much of that machinery is about billing leaks on rented
   machines, which don't apply. Rejected.
3. **Kueue / OpenShift AI as the queue.** Not on every cluster, and has no notion of daily windows,
   so the controller would still be needed. Dropped; approach 1 can join a Kueue queue later with
   one label.

The researcher picked **1**.

## Design

### Components

1. **`OpenShiftBackend`** (`src/lab/backends/openshift.py`) implementing the existing `Backend`
   protocol (`submit`, `status`, `tail_logs`, `cancel`, `collect_artifacts`, `read_metrics`). It
   uses the researcher's kubeconfig context; namespace from a flag or `.env`
   (`LAB_OCP_CONTEXT`, `LAB_OCP_NAMESPACE`). Registered in `SUPPORTED_BACKENDS`.
2. **Controller** — `lab openshift controller`, a long-running process in a 1-replica Deployment in
   the namespace, with a namespace-scoped ServiceAccount. It owns the window schedule, suspends and
   resumes lab Jobs, and serves job files (logs, metrics, artifacts) from shared storage to the
   laptop. Kubernetes restarts it if it dies.
3. **Shared volume** — one PVC (`lab-data`) mounted by the controller and every job pod:
   `jobs/<job_id>/{code.tar.gz, logs.txt, metrics.jsonl, checkpoint/, run/, segments.jsonl}` plus a
   shared uv cache, so a resume doesn't re-download packages.
4. **Runtime image** — default: a public Python 3.12 + uv image; overridable. CUDA user-space comes
   from the project's own wheels (e.g. torch ships its CUDA runtime); the driver comes from the node.
5. **Pod wrapper** — the pod's entry process (part of the lab package): unpacks the bundle,
   `uv sync`s against the shared cache, runs the entrypoint under the wall-clock cap, appends logs
   and metrics to the shared volume, forwards SIGTERM, and enforces the window end itself (see
   *Window close*).
6. **Checkpoint helper** in `lab.experiment`: `checkpoint_dir()` (a directory that survives pauses),
   `stop_requested()` (true once the lab has asked the job to stop), `is_resume()`. An entrypoint
   that wants to survive a pause checks `stop_requested()` at safe points, saves into
   `checkpoint_dir()` and exits; on start it loads from there if `is_resume()`.
7. **Setup and preflight** — `lab openshift setup` idempotently applies the namespace objects (PVC,
   ServiceAccount + Role/RoleBinding, controller Deployment + Service, schedule ConfigMap).
   `lab doctor --backend openshift` checks login, namespace rights, GPU models and free counts,
   the RWX storage class, that pods run under `restricted-v2`, and egress to the image registry and
   package index.

### The schedule

The windows are the researcher's share of the cluster, so there is **one schedule per namespace**,
not per job: `lab openshift window set "20:00-08:00" --tz Europe/Berlin --gpus H100=4`.

**The share is a fixed number of GPUs (researcher's answer), so the GPU cap is required**, not
optional: `window set` refuses without `--gpus`. The cap is per GPU model (`H100=4,A100=2`), and a
model with no cap gets 0. The controller never has more GPUs of a model in running or starting pods
than its cap. It resumes jobs oldest-first until the next one would not fit, and leaves the rest
`paused` with `paused_reason = gpu_cap`. Job pods that are Pending (waiting for a node) count toward
the cap, so jobs that can't fit never sit in the cluster's queue picking up GPUs as other people's
work finishes. *Builder's call (marked): one set of hours for every model, because the researcher
didn't ask for per-model hours; the ConfigMap format should leave room for per-model hours later.*

A schedule may hold
several ranges and day-of-week filters (e.g. weekends all day). It is stored in a ConfigMap that the
controller reads every loop. `lab openshift window show` prints it and the next open/close.
Changing it takes effect on the next controller loop; a job running in a window that has just been
removed is stopped like any window close. Window math reuses the semantics of the existing
`DailyWindow` (tz-aware, may cross midnight, end-exclusive) and must handle DST transitions.

### As built (v0.14.0) -- where this design was superseded

The sections below are the design as proposed. Where the build differs, this is what is true (the
guide, `docs/guides/openshift-backend.md`, is the reference):

- **One Job per segment, created by the in-cluster controller, never suspended.** The laptop
  uploads the code bundle and an `OcpJobSpec` through the controller's HTTP API; at a window's
  open the controller creates the segment's `batch/v1` Job (`lab-<slug>-<job_id>-s<N>`) with its
  close and deadline fixed at creation. Nothing suspends or resumes a Job; the next segment is a
  new Job. (An admission controller such as Kueue may create it suspended: that is reported as
  the segment's `waiting_reason`, and resuming resets the Job's deadline.)
- **The pod has no API access.** `automountServiceAccountToken: false`: the wrapper never patches
  its own Job. It enforces the close inside the pod (stop file at `close - grace`, SIGTERM 30 s
  and SIGKILL 10 s before the close).
- **The window close, as enforced:** the wrapper and the Job's `activeDeadlineSeconds`
  (`close - grace`, from the Job's creation) stop a *running* segment by the close; the
  controller's delete at `close - grace` may come a tick (30 s) late, plus up to 20 s of a tick's
  shared release waits, and the pod then gets its grace; the pod's own `activeDeadlineSeconds`
  counts from the pod's start. A pod scheduled but not running has only the controller and the
  Job deadline. Not "three independent layers, each alone by the close".
- **The close-delete bound holds at any queue length while a tick fits its 30 s interval**
  (S-3). A tick reads every unsettled job's `state.json` and `spec.json` (and stats every
  `state.json` to list them): ~5 s at 500 jobs and ~19 s at 2000 on an EFS-like volume, which the
  bound above leaves out -- and which used to come before the first close delete. So a tick at or after `close - grace` (whenever no window is
  open) first reads only the jobs the segment-Job listing shows holding a live segment (a Job
  pending, running or past its deadline), observes them, decides over just them, and sends their
  stops -- the window's close, a cancel, an expiry -- with the finishes they come with; only then
  does it read the rest and run the full decision as before, over every job, on those records as
  written. decide() decides each stop and finish from its job alone, so the early ones are the
  full decision's own: none is made twice.
  - What still comes before the first delete is bounded by the listed live Jobs (so by the GPU
    caps), not by the queue: the tick's API reads (the schedule, the cancel list and the Job
    listing, plus the CA bundle ConfigMap when `LAB_OCP_CA_BUNDLE_CONFIGMAP` is set) and the
    volume's `free_bytes` (a statvfs); then, for each listed live Job, four file operations (its
    record, its spec, and its segment records: a listing of the job's directory, then the read),
    the API calls its observe makes (a pod listing for a Job that ended with no record readable
    yet, the retries of the job's older unconfirmed releases, the release of a stray segment
    Job), and before each stop the record write that saves `release_started_at`. Modelled, with
    running pods: ~0.45 s at 30 live segments, against ~18.5 s before at 2000 queued jobs.
  - It holds only while the tick before the close fits its interval. Ticks run at a fixed rate
    (`run_forever` waits out what is left of the 30 s), so a longer tick delays the next one, and
    every tick reads every unsettled job (~9.5 ms a job on the modelled volume, ~19 s at 2000).
    Past ~3,000 unsettled jobs -- fewer when that tick also spends its workspace (10 s) and
    release-wait (20 s) budgets: up to ~49 s at 2,000 -- the close tick itself starts late by the
    overrun.
  - Without the listing the live jobs are unknown, and the tick stops them after the reads, as
    before. An open-window tick is unchanged.
- **GPU release is four-state:** `confirmed` / `failed` / `unknown` / `in_progress` -- the last for
  a cancelled segment's pod still inside its grace, and for a terminal read that finds the
  controller's record still holding its segment (settled by later reads). An unrecognised outcome
  reads `unknown`.
- **A refused delete holds the cap only while the segment may still hold a GPU** (S-1). A delete
  the cluster refuses (or that gets no answer for the whole release allowance) never confirms the
  release -- the Job object stays until its `ttlSecondsAfterFinished: 3600`, and it used to keep
  its model's cap slot, and under strict oldest-first the model's whole queue, all that time (for
  good if the TTL's delete is refused too). Once that Job is finished (`Complete`/`Failed`: it
  makes no new pod) with no pod Pending or Running, the controller lets the segment go as after a
  confirmed release; the release stays `failed`/`unknown`, its detail saying the GPUs are free,
  the `LabGpuReleaseUnconfirmed` Event still fires (the Job lingers, the delete is broken), and
  every tick retries the delete. A delete that gets no answer is a blip far more often than not,
  and every segment end deletes a Job, so inside the allowance it is retried with no record and no
  alarm, as before S-1, and one alone past it -- it may land on the allowance's last tick, after
  a pod saved through its grace -- is retried once more before it is reported (R10); a later
  no-answer never downgrades a recorded `failed` (one Event per refusal, not one per flap). A
  release confirms once nothing of the Job is left: a 404 with no pods, or -- since RBAC answers
  403 before it looks the object up, so a delete it refuses never reads that 404 -- a tick whose
  listing succeeded without the Job and finds no pod of it. So a let-go segment's confirms in
  place once the TTL removes the Job, whatever the cause, and the retries (and gc's 409) end with
  it.
- **A segment that can never run fails** after four consecutive ticks (no node takes its labels
  or taints, a quota's hard limit or a LimitRange below its request); capacity in use waits.
- **Cluster-specific pod needs** (Kueue labels, tolerations, priority/runtime class, the GPU
  product labels) are an allow-listed `LAB_OCP_POD_OVERRIDES` given at setup; segment pods get a
  memory-backed `/dev/shm`.

### Job lifecycle

**Submit (laptop).**
- Build the code bundle with the existing `create_bundle` (provenance rules FR-B1 apply unchanged)
  and upload it to `jobs/<job_id>/code.tar.gz` through the controller.
- Create a Kubernetes Job named from the lab job id, labelled with the job id, the project slug and a
  hash of this job store's `runs_dir` (ownership proof). It has `restartPolicy: Never`, requests
  `nvidia.com/gpu: N` + CPU/memory, a node selector for the GPU model, the PVC mount,
  `terminationGracePeriodSeconds` = the grace period, and the window end in its environment.
- Created **suspended** if no window is open (or too little of it is left to be useful); unsuspended
  if one is. *(Superseded: see* As built *-- the controller creates one Job per segment.)*
- Write the local manifest (`runs/<job_id>/manifest.json`, `backend.provisioner = "openshift"`).

**Window close — three independent layers.** Each layer alone frees the GPUs by the close time.
*(Superseded: see* As built *for the layers as enforced, and which of them act by the close.)*
1. *Controller (primary):* at `close − grace`, suspend every running lab Job it owns. Kubernetes
   sends SIGTERM; the wrapper sets `stop_requested()`; the entrypoint saves and exits; anything
   left is killed when the grace period ends, which is at the close time.
2. *Pod wrapper (secondary, no controller needed):* the wrapper knows the window end from its
   environment. At `close − grace` it starts the same stop itself. At close it kills the entrypoint,
   suspends its own Job through the API (the pod's ServiceAccount may patch Jobs) so that no
   replacement pod starts, and exits.
3. *Cluster-enforced (backstop, no lab code needed):* when the controller resumes a Job it sets the
   Job's `activeDeadlineSeconds` to the time left until close. Kubernetes resets that timer on each
   suspend/resume and kills the Job's pods when it runs out. A Job that ends this way is treated as
   paused, and its next segment is started as a new Job for the same lab job. **Verify** on the
   cluster's Kubernetes version that `activeDeadlineSeconds` can be updated on a suspended Job; if
   it can't, layers 1–2 are the guarantee and the docs say so plainly.

**Window open (controller).** Resume paused lab Jobs, oldest first, up to the GPU cap (see *The
schedule*). Don't start a job when less than `grace + 10 min` of the window is left. On start the wrapper
sees an existing checkpoint, so `is_resume()` is true.

**Status.** `queued` until the first segment starts; `running`; **`paused`** between segments
(non-terminal); then the usual terminal states. `lab status` gains `segments`, `gpu_seconds`,
`next_window_at`, `paused_reason` (`window_closed` / `waiting_for_window` / `gpu_cap` /
`storage_full`; the set may grow) and `gpu_release_problems`.
`lab wait` waits through `paused`, and `--done-file` lists paused jobs under `pending`.

**Timeouts and runaway guards (proposals).**
- `--timeout` counts **running time only**, summed across segments. Paused time doesn't count.
- A calendar deadline (`--expires`, default 7 days): a job not finished by then fails with
  `end_reason` "expired before finishing".
- A job paused twice without ever writing to `checkpoint_dir()` is failed with "cannot resume: no
  checkpoint after 2 windows", so a job that can't save progress doesn't restart from scratch
  forever. A job that fits inside one window never needs the helper.

**Cancel.** `lab cancel` deletes the Job (foreground propagation) and confirms its pods are gone.
The pods-released outcome is three-state (confirmed / failed / unknown), like `teardown_status`.
*(As built: four-state, with `in_progress` -- see* As built*.)*

**Reconcile.** `lab reconcile` gains an OpenShift pass: lab-labelled Jobs and pods in the namespace.
Ownership is proved the same way as on the clouds (this `runs/`, or the user-global job index naming
this `runs_dir`; the label hash supports this). Anything provably ours whose manifest is terminal but
whose pods still exist is deleted with `--apply`. Anything else is reported and never touched.

### GPUs

`--accelerators H100:2` → `nvidia.com/gpu: 2` + node affinity on `nvidia.com/gpu.product`. Family
names (`H100`, `H200`, `A100`, `A100-80GB`, `L40S`, `L4`, …) resolve to whichever product labels
the cluster actually has, read live by `lab doctor` and at submit. A raw product label is accepted
too. A count larger than any single node has is refused at submit. The cloud-only flags (`--cloud`,
`--region`, `--zone`, `--spot`, `--price-cap`, `--max-hourly`, `--offer-query`, `--disk-size`) are
rejected with `--backend openshift`, the same way the cpu profile rejects `--accelerators`.

### Logs, metrics, artifacts

Everything lives on the shared volume under `jobs/<job_id>/`, appended across segments, so a resumed
job's logs and metrics read as one run. The laptop reads them through the controller's small
read-only HTTP API, reached through the API server with the researcher's own login -- a
`pods/portforward` tunnel by default (see *Left to the builder*): no Route or Ingress, and nothing
new exposed. `lab metrics` keeps its incremental read; `lab fetch`
copies to `runs/<job_id>/` as today.

### Input data and checkpoint size

The researcher's answer was "flexible": jobs may download data and weights at runtime, or read them
from storage already in the cluster, and checkpoints can be any size. So:
- **Data already in the cluster:** `--mount <pvc-name>:<path>[:ro]` (repeatable) mounts an existing
  PVC in the namespace into the job pod. `lab doctor` / submit check that the PVC exists and that its
  access mode allows mounting on a GPU node.
- **Downloaded data:** that's the entrypoint's own business. It needs egress (checked by `lab doctor`)
  and passes credentials through environment variables or Kubernetes Secrets mounted with
  `--secret-env <secret-name>`. Secret values never reach a manifest or a log (FR-J1).
- **Volume size:** `lab openshift setup --size 500Gi` (default 200Gi) sizes `lab-data`. `lab doctor`
  and `lab status` report free space. Before resuming a job, the controller checks there is room for
  another checkpoint at least as large as the job's last one. If there isn't, the job stays `paused`
  with `paused_reason = storage_full` instead of failing on a full disk. A job that fails *because*
  the disk filled up doesn't count toward the "no checkpoint after 2 windows" rule.
- **Fetching:** `lab fetch` copies results, logs and metrics but **not** `checkpoint/` by default.
  `--include-checkpoints` opts in, and warns above a size threshold because the copy goes through
  the API proxy.
- **Retention:** the shared volume is the only copy until fetched (the cluster doesn't reach R2).
  A job's `checkpoint/` is deleted 7 days after the job reaches a terminal state
  (`LAB_OCP_CHECKPOINT_TTL_DAYS`). Results, logs and metrics are kept until the researcher deletes
  them (`lab openshift gc` lists what's there and asks first). *Builder's calls (marked).*

### When GPU release can't be confirmed

At a window close or a cancel, the release of each pod's GPUs is recorded per segment as
`confirmed` / `failed` / `unknown` (an unrecognised value reads as `unknown`, never as success).
This does **not** reuse `lab wait`'s frozen exit codes 3/6, which mean "a paid machine may still be
billing". Instead `lab status` and `lab wait` carry a `gpu_release_problems` list and warn on stderr.
The controller keeps retrying until the pods are gone and records a Kubernetes Event on the Job, and
layer 3 is the backstop. (As built, a segment whose delete is refused stops counting toward the
cap once its Job is finished with no live pod -- see *As built*.) A problem at one close doesn't
change the job's final outcome. No out-of-band alerting (email etc.) in v1. *Builder's calls
(marked).*

### Cost

`CostInfo.hourly_usd = 0.0` with `hourly_basis = "openshift internal (not billed)"`, a real zero
like `local`, plus `gpu_seconds` on the manifest. `lab list`'s spend block is unaffected.

## Testing

- Pure, table-tested functions for window math (midnight crossing, DST, day-of-week, "too little
  time left") and for the controller's decision (`schedule, now, jobs → actions`).
- Backend and controller against a fake Kubernetes client; no test touches a real cluster unless
  marked `live_cloud`.
- One live test on the real cluster: a 1-GPU job across a short artificial window that pauses and
  resumes from a checkpoint, then the same with the controller scaled to 0, checking that the GPUs
  are free by the close time.
- CLI/MCP parity test updated; packaging test with the `openshift` extra.

## Delivery

MINOR release (new `paused` state). New guide `docs/guides/openshift-backend.md`; updates to the
skill, `COMPATIBILITY.md`, `CHANGELOG.md` and CLAUDE.md's key facts.

## Verify on the cluster first (before planning in detail)

These are facts, not decisions, and some change the plan:
- A ReadWriteMany storage class exists. If not, fall back to a per-job ReadWriteOnce PVC read through
  a short-lived helper pod on the same node.
- The GPU node labels and products, and whether MIG is in use.
- The namespace rights listed under Constraints; pods run fine under `restricted-v2`.
- Egress to the image registry and PyPI, or the internal mirrors to use instead.
- Kubernetes version (Job suspend is GA from 1.24 / OpenShift 4.11), and whether `activeDeadlineSeconds`
  is mutable on a suspended Job.
- Whether Kueue is installed (it may already manage GPU Jobs in the namespace).
- Token lifetime for the laptop's login.

## Left to the builder

- How the laptop uploads the bundle and reads files. **Decided (R30, after a live test on a
  hosted-control-plane cluster):** the controller's HTTP API, reached over a `pods/portforward`
  tunnel to the Running `app=lab-controller` pod by default; `LAB_OCP_TRANSPORT=proxy` uses the API
  server's service proxy instead. The service proxy was the first choice, but on a hosted control
  plane the API server cannot reach pod IPs (`dial tcp <podIP>:8080: i/o timeout`, NetworkPolicy
  ruled out), while a port-forward goes API server -> kubelet and does not depend on that route.
  The laptop's login therefore needs, in the namespace: `get` on secrets (the controller token),
  `patch` on configmaps (`lab-cancel`), `delete` on jobs (cancel without the controller), `list` on
  pods (to find the controller pod) and `create` on `pods/portforward` (`get`/`create` on
  `services/proxy` instead with `LAB_OCP_TRANSPORT=proxy`). `lab doctor --cloud openshift` checks
  these.
- Whether one lab job is one Kubernetes Job (suspend/resume) or one Job per segment. Layer 3 forces
  a new Job after a hard stop either way.
- The exact default image and how the wrapper is packaged into it.
- The controller loop interval (around 30 s) and the default grace period (10 min, configurable).
