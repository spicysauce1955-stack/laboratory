# OpenShift GPU-window backend (`--backend openshift`)

Run lab jobs on an OpenShift/Kubernetes cluster's GPUs that you may use only **inside daily
windows** (say, weeknights and weekends). Jobs are checkpointed and paused when a window closes and
resumed in the next one; nothing runs, and no GPU is held, outside a window. There is no per-hour
bill: the cost is cluster time, bounded by `--timeout` (running time) and `--expires` (calendar).

```bash
uv add "laboratory[openshift] @ git+https://github.com/spicysauce1955-stack/laboratory@vX.Y.Z"

# One time, per namespace (needs namespaced rights only):
uv run lab openshift setup --storage-class <an-RWX-class> --size 200Gi
uv run lab openshift window set "sun,mon-fri 20:00-08:00, sat,sun 00:00-24:00" \
    --tz Europe/Berlin --gpus H100=4,A100=2 --grace 10m
uv run lab doctor --cloud openshift --gpu H100:1

# Every job:
uv run lab submit --backend openshift --accelerators H100:2 --timeout 6h \
    -c "uv run python experiments/train.py" --seed 0
uv run lab wait <job_id>          # paused is non-terminal: wait keeps waiting through windows
```

**Thousands of small items that keep arriving?** Use a **workload** instead of one job each: one
ID for a growing set of work items, run by long-lived workers inside these same windows, with
replay-safe appends, pause/resume/cancel/retry and verified results. See the
[workloads guide](workloads.md).

## Pin the cluster

The kubeconfig's `current-context` is **machine-global**: any other tool or session that runs
`oc login`/`oc config use-context` switches it under you. Set `LAB_OCP_CONTEXT` (and
`LAB_OCP_NAMESPACE`) in `.env`. Operator commands print the target first on stderr, so check it:

```
[lab] target: context <name> (<api host>), namespace <ns>
```

A job remembers where it went: `submit` records the context, its API host and the namespace
(`openshift.context` / `api_host` / `namespace` in the manifest), and the job's `status`, `logs`,
`metrics`, `fetch` and `cancel` go back there whatever the current context says now. If the
kubeconfig no longer reaches that cluster -- the context is gone, or now points at another API
host -- they refuse, naming both hosts, rather than ask (or cancel on) the wrong one: fix the
kubeconfig, or set `LAB_OCP_CONTEXT` to a context that points at the recorded host.

Settings (all optional except as noted; `lab init` scaffolds them into `.env.example`):

| Variable | Meaning |
|---|---|
| `LAB_OCP_CONTEXT` | kubeconfig context to use (default: the current one, read once per command) |
| `LAB_OCP_NAMESPACE` | namespace (default: the context's own) |
| `LAB_OCP_STORAGE_CLASS` | the ReadWriteMany class for `setup` |
| `LAB_OCP_IMAGE` | job and controller image; default `ghcr.io/astral-sh/uv:python3.12-bookworm` pinned to the digest `sha256:85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248` (a re-tag upstream changes nothing). Override with any image reference, e.g. a mirror of it or a newer digest (`<registry>/<image>:<tag>@sha256:...`), then re-run `lab openshift setup`: the controller and every job pod use the image setup was given. Not the `-slim` one: projects pin `laboratory` via `git+https`, which needs `git` |
| `LAB_OCP_LAB_SPEC` | the pip spec the controller installs (default: this lab's own version from GitHub). Rendered as plain env into the controller's Deployment: no credentials -- `setup` refuses a URL in it with `user@`/`user:password@` or a token in its query (PEP 508's ` @ ` and a git `@ref` are fine). For a private lab repo use `--lab-wheel` |
| `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` | package index mirror / egress proxy for the controller and every job pod, for clusters without direct internet; read by `setup` (re-run it after a change). Rendered as plain pod env: no credentials in them -- `setup` refuses a URL with `user@` or `user:password@` (an unencoded `/` in the password included) or a `token=`/`access_token=`/`password=` query parameter (see *Quotas and egress*) |
| `LAB_OCP_POD_OVERRIDES` | a JSON object of allow-listed additions to every segment Job and pod (Kueue labels, tolerations, a priority class, the GPU product labels...); read by `setup`, which refuses anything else -- see *Pod overrides* |
| `LAB_OCP_CA_BUNDLE_CONFIGMAP` | a ConfigMap in the namespace whose `ca-bundle.crt` is the whole trust bundle, for an egress path that intercepts TLS: mounted into the controller and every segment pod, which trust it; read by `setup` -- see *Quotas and egress* |
| `LAB_OCP_TRANSPORT` | `portforward` (default) or `proxy`; see below |
| `LAB_OCP_FETCH_CONCURRENCY` | how many results `lab workload results --to` downloads at once (default 8, at most 32; `1`: one at a time); read on the laptop at each call |
| `LAB_OCP_CHECKPOINT_TTL_DAYS` | days a finished job's checkpoints stay on the volume (default 7; a number from 0 to 3650, or `setup` refuses it -- a controller given another value some other way logs it and uses 3650 for a larger number, 7 for anything else); read by `setup`, which hands it to the controller |

`LAB_OCP_IMAGE`, `LAB_OCP_LAB_SPEC`, `LAB_OCP_STORAGE_CLASS`, `LAB_OCP_INDEX_URL`,
`LAB_OCP_HTTPS_PROXY`, `LAB_OCP_CHECKPOINT_TTL_DAYS`, `LAB_OCP_POD_OVERRIDES` and
`LAB_OCP_CA_BUNDLE_CONFIGMAP` act only through `lab openshift setup`, which writes them into the controller's Deployment: a value set on
the laptop afterwards changes nothing on the cluster until setup is re-run.

## First run on a new cluster

Everything here was live-tested on a CPU-only test cluster with open internet. Before the first
GPU job on a new cluster, check what that cluster does differently (most likely first):

1. **GPU nodes:** `oc get nodes -L nvidia.com/gpu.product,nvidia.com/gpu.count` and the GPU
   nodes' taints (`oc describe node <gpu node>`). Time-slicing adds `-SHARED` to the product,
   MIG relabels it: use the raw label in `--accelerators` and `--gpus`, and put extra
   tolerations / a `nodeSelector` in `LAB_OCP_POD_OVERRIDES` (see *Pod overrides*).
2. **Kueue / admission:** `oc get localqueue` and the namespace's labels. If Jobs need a queue,
   set `kueue.x-k8s.io/queue-name` through `LAB_OCP_POD_OVERRIDES`; a Job held `suspend: true`
   reads as waiting, with the reason.
3. **Pod sizing:** `oc get limitrange,resourcequota -o yaml`. GPU pods default to 4 CPUs and
   16 GiB per GPU; a LimitRange maximum or a limits-only quota refuses them (the job fails with
   the reason after four ticks), so pass `--cpus/--memory` to fit.
4. **Storage:** the RWX class must be writable by the pod's random UID with GID 0, support file
   locking (uv locks its shared cache) and have room for the shared uv cache (a CUDA stack is
   several GB per version). `lab openshift setup` names a volume it cannot write.
5. **Egress:** run `lab doctor --cloud openshift` from the project you will submit: it probes,
   from the cluster, every host your `uv.lock` downloads from. Mirror-only clusters need the
   project locked against the mirror; TLS-intercepting proxies need
   `LAB_OCP_CA_BUNDLE_CONFIGMAP`; no GitHub means `--lab-wheel` for the controller and a lab
   wheel served from your index (or vendored) for the jobs.
6. **Image:** set `LAB_OCP_IMAGE` to the internal registry's copy if the cluster mirrors images.
7. **Rights:** setup needs project-admin in the namespace (it creates a Role and RoleBinding).
8. **A first GPU job:** a short `--accelerators <model>:1` job in an open window, then
   `lab status` (watch `waiting_reason`), `lab logs`, and a cancel to see the GPU release
   confirmed. Then the real work.

## Setup

`lab openshift setup [--namespace] [--storage-class] [--size 200Gi] [--lab-wheel PATH]` creates the
shared volume, RBAC, a token Secret, the **controller** Deployment and its Service, and waits up to
5 minutes for `/healthz` -- watching the controller's pod meanwhile, and stopping early when the
cluster says it will not come up (see *When the controller does not come up*). It is re-runnable:
objects are created or patched; a re-run keeps the token, never touches the volume, the schedule or
the cancel list, and resets the controller to one replica.

- **Storage:** one ReadWriteMany claim, `lab-data` (EFS, CephFS, NFS). Job files, each job's venv
  and checkpoints live on it. A job's venv is built once and reused on resume (the first
  `uv sync` onto EFS took about 2 minutes). Venvs are hardlinked from the shared uv cache on the
  same volume, not copied; a finished job's `venv/` and `code/` are removed automatically (its
  results, logs and checkpoint stay), and so is a code bundle whose spec never arrived (a submit
  that died midway) once it is a day old. On an *elastic* class (EFS) free space reads about
  8 EiB, so the `storage_full` guard never triggers; watch usage yourself and run `lab openshift gc`.
  **The volume must be writable by the pod's UID/GID 0.** OpenShift runs the controller and every
  job pod as a random UID whose group is 0, so an NFS export (or a pre-made directory) owned by
  another user and closed to group 0 refuses it. The controller checks before it installs
  anything and, if it cannot write, stops with one line as the last of its log -- `cannot write
  to /lab-data (Permission denied): the RWX volume must be writable by the pod's UID/GID 0 ...
  (uid <n>, gid 0)` -- and crash-loops; `lab openshift setup` shows that line under
  `controller_problem` (see *When the controller does not come up*). Fix the export's ownership
  or mode (writable by group 0, e.g. `chgrp 0` and `chmod g+rwX` on its root), or pick a class
  whose provisioner makes each volume writable by the pod, then re-run setup. Any other error
  writing it -- an NFS mount's `EIO` or `ESTALE`, a read-only or full volume -- reads `cannot
  write to /lab-data: the volume is not usable (<error>)` instead: no ownership fix cures that;
  the container restarts (with back-off) and checks again.
  **A volume that shows every file as one fixed owner is fine too** (an EFS access point: files
  read as uid 1076 while the pod runs as its namespace's uid; NFS `all_squash` likewise). git
  refuses repositories owned by another user ("dubious ownership"), and uv keeps a git
  dependency's checkout in its cache on the volume -- the controller's default install (the
  lab's `git+https` tag) and any job whose project pins a git dependency. So the controller's
  command and every job pod write `$HOME/.gitconfig` (`/tmp/home`, the pod's own) trusting all
  repositories (`safe.directory = *`) before uv runs: the volume is this namespace's, written
  only by its pods. It is the global file, so an image's own `/etc/gitconfig` still applies.
  Before v0.15.1 such a volume crash-looped a controller installing from GitHub (the log ends
  in git's `detected dubious ownership`) and failed every git-dependency job's setup; re-run
  `setup` to pick up the fix.
- **`--lab-wheel PATH`** ships a locally built wheel (at most 900 KiB) to the controller as a
  ConfigMap: for unreleased lab code, clusters without GitHub egress, and a **private lab repo**
  -- never a token in `LAB_OCP_LAB_SPEC` (`git+https://<token>@github.com/...`), which would sit
  in the Deployment for anyone in the namespace to read; `setup` refuses one. It covers the
  controller's install only; jobs install the lab from your project's lock (see *Quotas and
  egress*). A changed wheel or wrapper rolls the controller automatically (checksum annotation).
- **The image, index and proxy given at setup are what every job pod uses.** `setup` writes
  `LAB_OCP_IMAGE` (the resolved image, a mirror included), `LAB_OCP_INDEX_URL` and
  `LAB_OCP_HTTPS_PROXY` into the controller's Deployment, and the controller builds each
  segment's pod from them, not from anything on the laptop at submit. Changing one means
  re-running `lab openshift setup`: the Deployment is replaced, so a setting left unset on the
  re-run is removed from the cluster too, and the controller restarts with the new values. A
  running segment keeps the pod it started with; the next segment gets the new settings.
- **Keep the controller at the same lab version as the laptop.** An older controller silently drops
  job fields it does not know (it dropped `LAB_SEED` once). `setup` re-run after upgrading.
- **The controller's install is not locked.** It runs `uv tool install "$LAB_OCP_LAB_SPEC"`, which
  resolves `laboratory[openshift]`'s dependencies (the `kubernetes` client among them) from the
  package index when it installs -- the newest the lab's bounds allow, not the versions in the
  lab's `uv.lock` that its tests ran with. The `openshift` extra therefore caps `kubernetes` at
  the last major tested (`>=29,<38`): kubernetes 37 began validating every call client-side and,
  before the lab sent its quantities as strings, refused every GPU segment Job. To pin what the
  controller installs, set `LAB_OCP_LAB_SPEC` before `setup` to an exact release
  (`laboratory[openshift] @ git+https://github.com/spicysauce1955-stack/laboratory@vX.Y.Z`, the
  default being the laptop's own version) or ship a wheel with `--lab-wheel`; the spec cannot pin
  a dependency tighter than the extra does -- for that, point `LAB_OCP_INDEX_URL` at a mirror
  that serves only the versions you allow (it is every job pod's `UV_DEFAULT_INDEX` too).
- **A stalled controller restarts itself.** Every Kubernetes call it makes is bounded (5 s
  connect, 30 s read), and `/healthz` answers 503 once no tick has completed for ten tick
  intervals (5 minutes; before the first tick, 5 minutes after start); the Deployment's liveness
  probe restarts the container after 5 more minutes of that. `lab doctor`'s `ocp_controller`
  warns once the last tick is three ticks old -- and, past ten, "the controller is up but has not
  completed a tick since ..." (it reads the NotReady pod's 503 itself) -- and `lab status` shows
  `controller_last_tick_at`.
  Meanwhile nothing starts or stops, but the wrapper and the deadlines still end every running
  segment by the close.
- **A controller that ticks but cannot work says so.** A tick that cannot read the schedule or
  the cancel list, or list its Jobs, still completes -- so it is counted instead: `/healthz`
  carries `consecutive_failed_ticks` and `last_tick_error` (and stays 200: a restart would not
  fix an unreachable API server). From three in a row `ocp_controller` warns with the error, and
  `lab status` of a live job shows it as `controller_problem` (plus one stderr line). An error
  that is a failed proxy connection ("Unable to connect to proxy", `ProxyError`, "Tunnel
  connection failed") means the controller's API calls are going through the egress proxy: see
  `LAB_OCP_HTTPS_PROXY` / `NO_PROXY` under *Quotas and egress* (a controller at this version
  never proxies its own API calls; re-run `lab openshift setup`). "schedule unreadable" with a
  parse error means `lab-schedule` was edited into something that is not a schedule: check it
  with `lab openshift window show` and rewrite it with `window set` (meanwhile a job's
  `next_window_at` reads `null`: unknown). Otherwise `kubectl logs deploy/lab-controller` has
  every tick's errors. The error is masked before it is shown or stored.

### When the controller does not come up

`setup` exits **0** once the controller answers, **2** when it refused or failed before or while
applying, and **5** when everything was applied but the controller is not ready. Then its JSON
carries `controller_problem` -- `reason`, `message`, `log_tail` (the controller's last 20 log
lines, masked), `pod_phase`, `container_state`, `exit_code` -- and stderr says the same. What was
applied stays applied: fix the cause and re-run `setup`. It stops waiting early on:

| `reason` | What the cluster says | What to check |
|---|---|---|
| `cannot_start` | the container waits in `ImagePullBackOff`, `InvalidImageName` or `CreateContainerConfigError` -- or in `ErrImagePull` / `CreateContainerError` for a minute | `LAB_OCP_IMAGE` (a mirror, behind a registry proxy), the namespace's pull secret |
| `crash_loop` | `CrashLoopBackOff`, or a non-zero exit more than once, while the container is not running -- or, running but not Ready after two or more non-zero exits (it runs a while, then crashes: `uv tool install` against an index it cannot reach), for a minute; `exit_code` and `log_tail` (then the *previous* run's log, the crash's) say why | the log tail: an unwritable volume (`cannot write to /lab-data ...`, see *Storage*), a `LAB_OCP_LAB_SPEC` or index the install cannot resolve, a proxy |
| `unschedulable` | the pod is Pending and the scheduler cannot place it (for a minute when it says `Insufficient <resource>`) | a namespace quota, a node selector or taint: `oc describe pod <pod>` |
| `volume_not_mounted` | the pod waits in `ContainerCreating` and its Events have said `FailedMount` / `FailedAttachVolume` for a minute | claim `lab-data` must be ReadWriteMany and mountable on the node (an NFS export may refuse it): `oc describe pod <pod>`, `oc describe pvc lab-data` |
| `volume_not_provisioned` | claim `lab-data` is not bound and its provisioner says `ProvisioningFailed` | `--storage-class` must name a ReadWriteMany class; a claim's class cannot change, so delete a wrongly made, still empty `lab-data` before re-running |
| `pod_not_created` | the Deployment reports `ReplicaFailure` (no pod could be created), set since this setup applied | a quota (`exceeded quota: ...`) or a security policy refusing the pod |

**Some of these clear on their own**, so they end the wait only once the cluster has said them on
two reads at least 60 s apart, with no gap of a minute between sightings -- a shorter break (the
kubelet's retry showing `ContainerCreating` in between, a read that failed) does not restart the
minute, a longer one does: `ErrImagePull` (a registry blip; the kubelet's first reading of any
failed pull), `CreateContainerError` (a slow node), `Insufficient cpu/memory/...` (pods finishing,
an autoscaler adding a node), a volume that cannot be mounted, and a container running again after
two crashes. The rest end it at the first read. A Ready container is never a crash loop, whatever
its restart count says about its past -- nor is a running one whose last crash ended before this
setup applied (its previous log is then old news: the current one is shown). A `ReplicaFailure` set before this setup applied is not
judged: after a quota fix it stays until the ReplicaSet retries (on its own back-off), so a re-run
right after the fix waits for the pod, and at the deadline the message names the condition as
possibly stale. "Before" compares the laptop's clock with the cluster's, allowing 10 s: keep the
laptop's clock synchronised (NTP) -- one ahead by more delays a fresh failure to the deadline, one
behind by more can take a stale one for fresh.

A pod that is merely starting -- no pod yet, `ContainerCreating`, `uv tool install` running
(Running, not Ready) -- is waited for to the 5-minute deadline as before; then `reason` is
`timeout` and the message names the pod's phase, its container's state, the last health check's
error and any condition seen for less than a minute, with the log tail (the previous run's, when
the container is running or restarting after a non-zero exit). An install on a slow index
can outlast the deadline: `lab doctor --cloud openshift` says when the controller answers. Only
the pod made from the template setup just applied is judged, so an older pod still crash-looping
on its way out is not reported after a fix. Setup reads with namespaced, read-only calls (the
Deployment, the controller's pods and their log, the claim and its Events, and a pod's own Events
while it waits to start); one it may not make leaves that part unknown and is named in the
timeout message. Every message and log line is masked, each line cut before it is masked.

## Pod overrides

Clusters differ in what a pod needs to be scheduled at all: a Kueue queue label, a toleration for
the GPU pool's own taint, a priority class, a runtime class, the product label a time-sliced or
MIG GPU really carries. `LAB_OCP_POD_OVERRIDES` -- a JSON object, read by `lab openshift setup`
like the other settings, written into the controller's Deployment, merged into every segment Job
and pod -- covers those, and only those. The allow-list:

| Key | Effect |
|---|---|
| `labels`, `annotations` | added to the Job and its pod template (merged: the lab's own `app.kubernetes.io/managed-by` wins). Refused at setup: keys Kubernetes owns -- `job-name`, `controller-uid`, the `kubernetes.io/` and `k8s.io/` prefixes and their subdomains (`batch.kubernetes.io/job-name`: a Job whose pod carries another value is refused, and so would every segment's be) -- except `app.kubernetes.io/*` and `cluster-autoscaler.kubernetes.io/*`; and `lab-*`, the lab's own. `kueue.x-k8s.io/queue-name` and your own prefixes are fine |
| `nodeSelector` | merged into the pod's |
| `tolerations` | appended after the lab's own (`nvidia.com/gpu` on a GPU pod) |
| `imagePullSecrets` | appended (`["name"]` or `[{"name": "name"}]`) |
| `priorityClassName`, `runtimeClassName`, `schedulerName` | set on the pod |
| `gpuProductLabelValues` | per model as in `--accelerators` (`{"H100": [...]}`): the `nvidia.com/gpu.product` values a GPU pod of that model may land on, instead of the lab's table |
| `nodeAffinity` | a Kubernetes `NodeAffinity` that replaces the lab's GPU affinity wholesale (GPU pods only; not with `gpuProductLabelValues`). It applies to **every** model: an `A100:1` job may then land on an H100 node -- the caps still count per model as submitted, but which GPU a job gets is the override's choice, not the model's. Prefer `gpuProductLabelValues`, which keeps the choice per model (it works for the families in the lab's table: an unknown model is refused at submit) |

Anything else is refused at setup (exit 2, nothing applied), naming the allowed keys -- above all
what bounds a segment by the window's close (`activeDeadlineSeconds`,
`terminationGracePeriodSeconds`, `restartPolicy`, `backoffLimit`) and what the pod runs
(containers, command, resources, env, volumes, security context, service account): no override
can make a segment outlive its window. A label key or value, a toleration's shape and the names
are checked at setup too; a `nodeAffinity` is checked only for its two top-level keys, so the API
server judges the rest (a Job it refuses is a definitive create refusal: the job fails with the
server's words after four ticks). A `priorityClassName` or `runtimeClassName` that names no class
is refused at setup when setup may read the (cluster-scoped) classes, and skipped silently when it
may not; a segment pod admission then refuses for it (`no PriorityClass with name ... was found`,
`RuntimeClass "..." not found`) fails its job after four ticks with a hint naming this setting. A
`schedulerName` nothing serves leaves the pod Pending with no scheduling verdict at all: it reads
`no scheduler has picked the pod up yet: is schedulerName '...' served on this cluster?` and keeps
waiting (whether that scheduler exists cannot be seen, and one being restarted comes back). Re-run
`setup` after a change; a re-run without it removes it.
`lab doctor`'s `ocp_gpu` reads the same variable from this machine's environment, so a
`gpuProductLabelValues` mapping is checked against the nodes' labels (with `nodeAffinity` the
check skips). The value is plain env in the Deployment: no secrets in it.

```bash
# Kueue manages the namespace: name the LocalQueue (`oc get localqueue`)
LAB_OCP_POD_OVERRIDES='{"labels": {"kueue.x-k8s.io/queue-name": "gpu-queue"}}'

# Time-sliced H100s are labelled NVIDIA-H100-80GB-HBM3-SHARED (`oc get nodes -L nvidia.com/gpu.product`)
LAB_OCP_POD_OVERRIDES='{"gpuProductLabelValues": {"H100": ["NVIDIA-H100-80GB-HBM3-SHARED"]}}'

# The GPU pool carries its own taint (`oc describe node <gpu node> | grep -A3 Taints`)
LAB_OCP_POD_OVERRIDES='{"tolerations": [{"key": "dedicated", "operator": "Equal", "value": "gpu", "effect": "NoSchedule"}]}'
```

## Windows

```bash
uv run lab openshift window set "<ranges>" --tz <IANA> --gpus H100=4[,A100=2] [--grace 10m]
uv run lab openshift window show      # the stored windows, open now?, GPUs in use
```

`window show` reads `lab-schedule` itself, and also asks the controller: when the controller
cannot read or parse the schedule (its API calls failing, or an older controller), its JSON
carries the controller's `schedule_error` (masked) and stderr warns -- that controller starts and
stops nothing until it can, however good the schedule looks from the laptop.

- **A range belongs to the day it starts on.** "Weeknights plus all weekend", running into Monday
  morning, is `sun,mon-fri 20:00-08:00, sat,sun 00:00-24:00` (Sunday night's 20:00-08:00 ends
  Monday). `00:00-24:00` is all day. Windows follow DST in `--tz`.
- **The GPU cap is required, per model.** A model with no cap gets 0. Cap names are
  case-insensitive: a raw product label (`--gpus NVIDIA-A100-80GB-PCIe=2`) matches a job asking
  for it whatever its case. Pending pods count toward
  the cap. Admission is strictly oldest-first per model, with no backfill: a big job at the head
  of the line is not starved by small ones behind it.
- `--grace` (default 10m) is how long a running job gets to checkpoint before a close.
- **A segment starts only with at least `grace + 10 min` of the window left** (the minimum
  slice). `window set` warns (stderr, and `warnings` in its JSON) about every range shorter than
  that -- no job can ever start in it, unless it joins a neighbouring range -- and `lab doctor`'s
  `ocp_schedule` warns when no window in the next 7 days is long enough.
- **Shortening a window under a running segment is enforced by the controller alone.** A
  segment's close is fixed in its pod when it starts (the wrapper's stop, the Job's and the pod's
  deadlines), so only the controller's delete at the new `close - grace` stops it earlier.
  `window set` lists those segments (`segments_past_new_close`, and a warning on stderr).
- No `--accelerators` means a **CPU-only job**, which is still windowed.

## Submitting

```bash
uv run lab submit  --backend openshift [--accelerators H100:2] [--mount pvc:/path[:ro]] \
    [--secret-env NAME] [--expires 7d] --timeout 6h -c "..."
uv run lab sweep   --backend openshift ...   # same flags; every shard is its own job
```

- **Pod size.** `--cpus`/`--memory` set the segment pod's requests (= limits). Without them a GPU
  job's pod asks for **4 CPUs and 16 GiB per GPU** (`H100:2` -> 8 CPUs, 32 GiB; `submit` says so
  once on stderr) and a CPU-only job's for 1 CPU and 2 GiB. `ocp_quota` checks what the pod will
  really ask for and fails a submit that exceeds a quota's hard limit (pass a smaller
  `--cpus`/`--memory`).
- **Small GPU nodes and quota-bound namespaces.** The default request (4 CPUs and 16 GiB per
  GPU, requests = limits) must fit on a node and in the namespace's quota. On a small GPU node or
  a tight quota pass `--cpus`/`--memory` sized to fit. A pod that cannot be scheduled stays
  `Pending` and **holds its place under the GPU cap** while it waits; the scheduler's reason is in
  `lab status`'s `waiting_reason`.
- **`/dev/shm` is memory-backed and as large as the pod's memory limit** (the container
  runtime's default is 64 MiB, on which torch DDP's NCCL and a `DataLoader` with workers die).
  What the job keeps in it counts against `--memory`: a job that fills it is OOM-killed like
  one that allocates too much -- raise `--memory`.
- `--mount PVC:/abs/path[:ro]` mounts an existing claim (repeatable), e.g. a dataset volume
  (not at `/lab-data`, `/lab-wrapper` or `/dev/shm`, which the lab mounts itself).
- `--secret-env NAME` exposes a Kubernetes Secret's keys as env vars. `lab doctor`'s
  `ocp_secrets` check (also run at submit) refuses a Secret that does not exist.
- `--timeout` counts **running time only**, summed over segments. `--expires` (default **7d**) is
  the calendar limit from submit; a job that has not finished by then is failed ("expired before
  finishing"). A segment running at the expiry finishes its slice first; one no pod of which ever
  ran (refused by a quota, unschedulable, an image that won't pull) is stopped at once.
- `lab register` refuses `openshift`: a plain `submit` already waits for the window.
- `lab fetch <job> --include-checkpoints` also copies `checkpoint/` (warns above 5 GiB).
- **Keep data out of the code bundle.** A submit ships what git would hand over, untracked
  (not ignored) files included, and the bundle crosses a slow tunnel (live: 150 MB took 255 s).
  Above 50 MiB, `submit` names the bundle's size and its three largest files on stderr: git-ignore
  data, or read it from a `--mount`. Over 512 MiB it is refused.
- `lab status`, `lab wait`, `lab cancel` (works without the controller), `lab reconcile` behave as
  for other backends; see the sections below for what differs.

## Making an entrypoint pausable

```python
import json
import os

from lab.experiment import checkpoint_dir, exit_paused, is_resume, stop_requested
from lab.metrics import log_metric

N = 1000
state = checkpoint_dir() / "state.json"          # on the shared volume; survives a pause
i = json.loads(state.read_text())["i"] if is_resume() and state.exists() else 0
while i < N:
    if stop_requested():                         # the window is closing (or the job was cancelled)
        exit_paused()                            # exit 75: "saved, pause me"
    i += 1
    log_metric("count", i, i)
    tmp = state.with_name(".state.json.tmp")     # save at every safe point -- atomically:
    tmp.write_text(json.dumps({"i": i}))
    os.replace(tmp, state)                       # the old checkpoint stays whole until this
```

**Write every checkpoint atomically** -- a temp file in the same directory, then `os.replace` it
over the old one (`torch.save(obj, tmp); os.replace(tmp, path)` for a model). The wrapper's
SIGKILL at the close, a node loss or a full disk can land mid-write; a checkpoint written in place
is then torn, and the next segment resumes from garbage or not at all. The full fixture is
`experiments/example_checkpoint.py`.

**`--grace` (the window setting) must cover one full checkpoint write after the stop is
noticed.** Measured on the test cluster's EFS: a 1 GiB checkpoint (write + fsync + `os.replace`)
took 10.5 s, about 100 MiB/s -- so the default 10 min covers roughly 50 GB, and a 60 s grace about
5 GB. Measure your own on the real cluster's volume before relying on it, and checkpoint
periodically, not only when the stop arrives.

How a segment's exit is read:

| What the entrypoint did | Recorded as |
|---|---|
| exit 75 (`exit_paused()`) | paused, resumes next window |
| exit 0 after only the stop file appeared | **finished** (it noticed the stop and was done) |
| exit 0 after the wrapper's SIGTERM | **paused**, not success: the results are likely partial |
| still running at the close (SIGKILL) | paused; resumes from whatever it last saved, if it ever saved |
| the `--timeout` running-time cap hit | `timed_out`, whatever the exit code |
| killed by the kernel's OOM killer | `failed`, "out of memory: segment N was OOM-killed at its <limit> memory limit -- raise --memory" (exit 137) |
| non-zero exit | `failed` |

**Out of memory?** An OOM kill reads "out of memory", not "pod lost": raise `--memory` (a GPU job
gets 16 GiB per GPU by default, a CPU-only job 2 GiB). Any other way the pod ended without a
record is named too, e.g. `pod lost: failed (Error, exit 2)`.

**Runaway guard:** a job paused twice without ever saving a checkpoint fails with "cannot resume:
no checkpoint after 2 windows" rather than starting from zero forever.

## What pause and resume look like

`lab status <job>` shows `state: paused` and an `openshift` block (`null` on other backends):
`segments`, `run_seconds`, `gpu_seconds`, `paused_reason` (`window_closed`), `next_window_at`,
`volume_free_bytes`, `gpu_release_problems` and `waiting_reason`. `paused` is **non-terminal**:
`lab wait` lists it under `pending` and keeps waiting. `gpu_seconds` is each segment's container
time x its GPUs: from the start of its container (its setup included) to its end. Time a segment
waited for quota, scheduling or its image is not in it.

**A `lab wait` refresh reads each cluster's jobs in one request** (`GET /v1/jobs?records=1`,
which carries every job's full record) instead of one request -- one port-forward, about 0.84 s --
per job (300 jobs took 252 s). Each job is then refreshed from its record exactly as `lab status`
refreshes it, so the wait's summary, `--done-file` and the jobs' manifests are what per-job reads
give. A job is read on its own, as before, when it is missing from the listing, when it is the
only job of its cluster in the wait, or when the listing fails or the controller is older than
this lab (said once per 10 minutes; re-run `lab openshift setup` to update an old controller). An
expired login is reported by each job's own read.

`waiting_reason` says why a `running` job has no running pod yet, summarised from the cluster's
message (at most 300 characters, the useful part first): a quota refusal reads `exceeded quota
compute: requests.nvidia.com/gpu requested 2, used 3/4`; an unschedulable pod, the scheduler's
`0/12 nodes are available: 12 Insufficient nvidia.com/gpu`; a stuck container, `ImagePullBackOff:
...`. A pod stuck on a missing Secret (`CreateContainerConfigError`) on four consecutive ticks of
the controller (about two minutes: the kubelet's retry can lag a Secret created just after the
submit; a restarted controller starts counting again) is failed so it does not hold GPUs until the
close. A segment Job the cluster refuses to create shows as `cannot create the segment Job:
<status> <reason>: <message>`; a definitive refusal (an admission webhook, RBAC, an invalid
object, a request over a quota's hard limit) seen on four consecutive ticks fails the job with
that reason, while a 5xx, no answer, throttling or a quota that is only full now (`...
(retrying): exceeded quota ...`) is retried for as long as it lasts.

**A pod the cluster can never run as specified fails the same way** -- `waiting_reason`
meanwhile, then `failed` with `can never start as specified -- <hint>: <the cluster's words>` and
its GPUs and cap freed (otherwise it would hold its model's cap, and the head of that model's
queue, every window until `--expires`). An admission refusal (quota hard limit, LimitRange) fails
after four consecutive ticks: it cannot change by itself. A refusal **by the nodes** (labels, a
taint) is held for **15 minutes of consecutive ticks**, because a node that fits can still
arrive: an autoscaled GPU pool growing from zero (a pod that fits a node already being added for
*another* pod gets no `TriggeredScaleUp` of its own), a node being replaced (a MachineHealthCheck,
a remediation), or a new node the GPU operator has not labelled yet. Meanwhile it reads `no node
can take it now; the lab gives up in N min unless one arrives -- <hint>: ...`; any
`TriggeredScaleUp` in the namespace's Events of the last 15 minutes (on any pod), an Event list
the controller cannot read, or a passing node condition (a joining node's not-ready taint)
restarts the clock; the end reason then reads `can never start as specified (no node took it for
15 min) -- ...`. A node pool that takes longer than that to boot and label a node is not
supported by this rule.

| The cluster says | Hint |
|---|---|
| every node rejected only for its labels (`didn't match Pod's node affinity/selector`) | the GPU product label: `oc get nodes -L nvidia.com/gpu.product`; time-slicing adds `-SHARED`, MIG relabels, `H100-NVL` is its own family -- pass the raw label in `--accelerators`, or `gpuProductLabelValues` in `LAB_OCP_POD_OVERRIDES` |
| every node rejected only for a taint the pod does not tolerate | a toleration in `LAB_OCP_POD_OVERRIDES` |
| a quota whose **hard** limit is below the request (`requested 8, used 0/4`) | lower `--cpus`/`--memory`/`--accelerators`, or ask for more quota |
| a quota that requires a limit the lab does not set (`must specify limits.ephemeral-storage`) | ask for a LimitRange default |
| a LimitRange's per-container/pod maximum, minimum or ratio | `oc get limitrange -o yaml`; set `--cpus`/`--memory` within it |

What keeps a job waiting instead, for as long as it lasts (R36): a node rejected for capacity
(`Insufficient nvidia.com/gpu`, `Too many pods`) -- even one, beside others that mismatch; a node
under a passing condition (not ready, cordoned, under pressure, being drained by the autoscaler);
a quota full only now; a refusal in a shape the lab does not recognise; and a scale-up under way:
when the cluster autoscaler has said in the namespace's last 15 minutes of Events that it is
adding a node (`TriggeredScaleUp`, on any pod), the reason says so and nothing is counted. A Job an admission controller holds (`spec.suspend`,
Kueue's way: no pod exists) reads `the Job is suspended by the cluster's admission (Kueue?): set a
queue label via LAB_OCP_POD_OVERRIDES` -- or, once it carries `kueue.x-k8s.io/queue-name`,
`... waiting for its queue '<name>' to admit it` -- and waits like any waiting segment, holding
its place under its model's cap (see *Pod overrides*). `last_log_line` of a running job is read
from the controller's log tail (best effort: `null` when the controller cannot answer).

A segment's outcome comes from the record the in-pod wrapper appends to the shared volume. On an
NFS-like volume (EFS, CephFS) that file can take up to a minute to show on the controller's node,
so a segment that has ended with no record visible is given two minutes for it (the job reads
`running` meanwhile, and its GPUs count toward the cap), then the copy the wrapper printed to the
pod log; only then is it judged by how the pod ended (e.g. `pod lost: ...`). A finished verdict
can therefore land up to two minutes after the pod ended. The entrypoint shares the pod's stdout
with the wrapper, so it could print a forged `[lab-wrapper] record:` line; that is the same trust
boundary as the entrypoint writing `segments.jsonl` itself (it runs as the job, with the volume
mounted), not a new one: a job can misreport only its own outcome.

## How a window close is enforced

Several layers, so that no single failed component leaves a pod holding a GPU -- but not every
one of them stops a pod *by* the close:

- **The in-pod wrapper** (once the pod runs) writes the stop file at `close - grace`, sends
  SIGTERM to the entrypoint's process group 30 s before the close and SIGKILL 10 s before it
  (both offsets scale down when the stop window is short): a running segment is over by the close.
- **The Job's `activeDeadlineSeconds`** (`close - grace`, counted from the Job's creation): the
  Job controller ends its pod then, running or still pending, and the pod's grace runs out by the
  close.
- **The controller** deletes the segment Job at `close - grace`, but it ticks every 30 s: the
  delete can come up to a tick late -- and, when many segments end at one close, up to 20 s more
  (a tick's waits for released pods share that budget; past it the remaining deletes go out
  without waiting) -- and the pod then gets its whole grace: up to a tick and 20 s past the
  close. That holds however many jobs are queued, as long as a tick fits its 30 s interval: a
  tick at or after `close - grace` first reads only the jobs the list of segment Jobs shows
  holding a live segment and sends their deletes, and only then reads the rest of the queue (a
  `state.json` stat and two reads per job -- about 19 s at 2000 jobs on an EFS-like volume --
  which used to come before the first delete). But ticks run at a fixed rate and a longer one
  delays the next, and every tick reads every unsettled job: past about 3,000 unsettled jobs on
  such a volume (fewer when the tick before the close also spends its 10 s workspace-removal
  and 20 s release-wait budgets) the close tick itself starts late by the overrun.
- **The pod's own `activeDeadlineSeconds`** (the same seconds, counted from the pod's start): a
  backstop should the Job controller lag; it fires later by the pod's scheduling wait.

So a running segment is stopped by the close by the wrapper and by the Job's deadline; a pod that
is scheduled but not running yet (pulling its image, waiting on a Secret) has only the controller
and the Job's deadline. **Under Kueue** (or another admission controller that creates Jobs
suspended), the Job's deadline counts from when it is admitted, not created -- resuming a
suspended Job resets it -- so a segment admitted late in a window has a Job deadline past the
close: the wrapper (once its pod runs) and the controller's delete still bound it, and the pod's
own deadline counts from its start. Live-verified: with the controller scaled to 0 before the close, an
entrypoint that ignored SIGTERM and never saved was gone before the close. (It then resumes from
nothing, so the signals and deadlines are the backstop, not the plan: write `stop_requested()`
checks.) A GPU that cannot be confirmed released
after a close is recorded per segment as `gpu_release` (`confirmed` | `failed` | `unknown`, or
`in_progress` while a cancelled segment's pod is inside its grace) and
surfaced as `gpu_release_problems` on `lab status` and in `lab wait`'s summary (openshift jobs
only). An unrecognised outcome reads as `unknown`, never `confirmed`. A segment whose release is
not confirmed keeps counting toward its model's cap -- except when its delete was refused (or
got no answer for the whole release allowance) and its Job is finished with no pod Pending or
Running: nothing of it can hold a GPU then, so it stops counting and the queue moves on, instead
of waiting for the Job's TTL (an hour after it finished). A delete that gets no answer once (a
5xx, a timeout) is just retried the next tick, with no record and no alarm, like any release in
progress -- even on the allowance's last tick; and a delete refused or unanswered for a Job that
is gone (not listed, no pods) confirms the release. Its release stays `failed`/`unknown`, the detail ending `the Job is finished (<phase>)
with no pod pending or running, so its GPUs are free`, and the `LabGpuReleaseUnconfirmed` Event
on the Job is still the alarm: the Job object lingers, the controller cannot delete it (check its
RBAC or the admission policy). The controller retries the delete every tick and confirms the
release in place once nothing of the Job is left: a 404 with no pods, or -- while the delete is
still refused, since RBAC answers 403 even for a Job that is gone -- a tick whose listing no
longer shows the Job and finds no pod of it, i.e. once its TTL has removed it, about an hour
after it finished. Fixing the cause sooner (for RBAC, re-run `lab openshift setup`) lets the
next retry's delete through. Until it confirms, `lab openshift gc` leaves the job alone (409).

## Cancel, reconcile, gc

- `lab cancel <job>` puts the job on the `lab-cancel` list (so the controller never starts it
  again), then deletes the segment Job and records the cancel; it works through the Kubernetes API
  if the controller is down. It waits up to 60 s for the pod to go; a pod still saving (or
  ignoring SIGTERM) gets the schedule's whole grace, so a release not done by then is recorded
  `in_progress` with an `expected_by` (cancel time + grace + 60 s), not as a problem. Later
  `lab status`/`lab wait` reads of the cancelled job ask the controller until its own release
  confirms it -- at most once a minute while inside that allowance, once every ten minutes after
  (`releases_checked_at`) -- and only past `expected_by` does an unconfirmed one show in
  `gpu_release_problems`. The same holds for any job whose terminal read found the controller
  still holding its segment (it saves the job's end before it deletes the Job and records the
  release): that segment's release reads `in_progress` until a later read confirms it.
  For a job already finished *here* it still asks the controller: if the
  controller's own record is not finished (e.g. `paused`), that record is cancelled too, said on
  stderr; the local verdict does not change. If the controller cannot be asked (10 s), that is
  said on stderr too: cancel again once it is back (or after `oc login`).
- `lab reconcile [--apply]` has an OpenShift pass (`openshift_*` keys): segment Jobs still holding
  GPUs for a terminal job (`openshift_orphans`: a Pending or Running pod, pods that cannot be
  listed, or a Job not finished yet, which can still make one). A finished segment Job with no
  live pod holds nothing: it is listed under `openshift_leftovers`, cleaned by `--apply` like an
  orphan, and never a dry run's exit 3. Ownership is **proved** (label `lab-runs-dir` plus this
  job store or the user-global index); other projects' and unprovable Jobs are reported under
  `openshift_other_projects` / `openshift_unattributed` and never destroyed. A workload's worker
  Jobs are proved by their `lab-workload` label naming a workload this project created (its
  pointer under `runs/workloads/`, or the user-global index): they are listed under
  `openshift_workload_workers` and never destroyed -- the workload controller stops them. A
  login problem skips
  the pass and says so. Each destroy first puts the job on the `lab-cancel` list: otherwise the
  controller, whose record may still be live, would start it again next window. If that mark
  fails the Job is still deleted (the GPUs first), but the destroy is reported `unknown`
  ("controller not told; it may restart the job") and the command exits 5. `lab reconcile` also
  runs the other providers' passes this machine is set up for; there is no OpenShift-only filter
  yet.
- `lab openshift gc [--yes]` deletes *this project's* finished jobs' files (results, logs,
  checkpoints) from the volume. It **sees** every job in the namespace but **deletes** only a job
  whose spec carries this `runs/`'s hash *and* whose outputs this machine has fetched since the
  controller ended it and confirmed its pods gone (the terminal `lab status` read does that; when
  the release was still pending then -- a cancel, or a read between the controller's two saves --
  a later `lab status`/`lab wait` read fetches what is new or changed and marks them once the
  release is confirmed -- asking the controller once a minute while the release is inside its
  allowance and every ten minutes after, and saying first how many files and how much, up to
  200 MiB (more is left to `lab fetch <job>`, which does it at once)). Everything
  else is listed, never deleted: `other_projects` (another runs dir: another project, or a
  colleague's laptop), `unattributed` (no owner recorded), `unfetched` (ours, but the volume
  holds the only copy of its outputs, with what to run first). It lists
  first, with each candidate's size (sizing walks their files, which takes a while on EFS: the
  listing waits up to 5 minutes), and asks; with no tty and no `--yes` it exits 4. Unfinished
  jobs, and finished ones whose GPU release the controller has not confirmed yet, are never
  touched (the controller refuses them, 409).

## Quotas and egress

Segment pods are `Terminating` (they carry a pod-level `activeDeadlineSeconds`) and are not
BestEffort, so they must fit the namespace's quota for those scopes. `lab doctor --cloud openshift
[--gpu H100:1]` runs `ocp_login`, `ocp_rights`, `ocp_controller`, `ocp_schedule`, `ocp_quota`,
`ocp_storage`, `ocp_gpu`, `ocp_mounts`, `ocp_secrets` and `ocp_egress`. All but `ocp_rights` also
run on submit (`--no-preflight` opts out). `ocp_quota` FAILs only a GPU request over an applicable
quota's *hard* limit (it can never fit); GPUs other jobs use right now only WARN, since the job
just waits for them. The same goes for the Job and pod counts a segment needs one of each
(`count/jobs.batch`, `count/pods`): a quota of 0 fails, every slot in use now warns. `ocp_gpu`
skips, rather than fails, when a matching node reports GPU capacity 0 (its device plugin
restarting).

Pods need the image registry, PyPI and (for a `git+https` pin) GitHub. Where they are not
reachable set `LAB_OCP_IMAGE` (a mirror), `LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` before
`lab openshift setup`: the image, index and proxy given at setup are what the controller and every
job pod use, and changing them means re-running setup.

**A job's `uv run` uses the same dependency groups as the setup sync.** The segment's command runs
with `UV_NO_DEFAULT_GROUPS=true`, so dev-group packages are not installed for it (they are excluded
by the setup sync too). The sharpest case: a project that has `laboratory` only in a dependency
group gets `ImportError` for `lab.*` inside a GPU window -- move it to the project's
dependencies. A job that needs another dev-group package moves it too, or asks for the groups in
its command, since an OpenShift job's env carries only `LAB_SEED`/`LAB_RUN_ID` and `lab submit`
has no `--env`: `-c 'UV_NO_DEFAULT_GROUPS=false uv run ...'` (the values are `true`/`false`, the only ones every uv accepts, so
`false` turns it off) or `-c 'uv run --group dev ...'`.

**A job installs from the URLs in its `uv.lock`, not from `LAB_OCP_INDEX_URL`.** Each segment runs
`uv sync --frozen --no-default-groups`, and a frozen sync downloads every package from the URL the
lock recorded. Measured (uv 0.11, empty cache, `UV_DEFAULT_INDEX` set to a mirror): a project
locked against PyPI sent 136 requests to `https://files.pythonhosted.org` -- its lock's wheel URLs
-- and 12 to the mirror (building an sdist, which then failed there too). So:

- **Behind an egress proxy** (`LAB_OCP_HTTPS_PROXY`) nothing more is needed: the proxy reaches the
  hosts the lock names.
- **On a cluster that reaches only a package mirror**, lock the project against the mirror, so that
  `uv.lock` records the mirror's URLs -- in the project's `pyproject.toml`:

  ```toml
  [[tool.uv.index]]
  name = "mirror"
  url = "https://<mirror>/simple"
  default = true
  ```

  then `uv lock` (somewhere that reaches the mirror) and commit `uv.lock`. A `git+https`
  dependency is still fetched from its own host (GitHub for the lab itself; see `--lab-wheel`
  below).

`lab doctor`'s `ocp_egress` -- also run on submit -- asks the controller, from inside the cluster
and through its proxy, for the index it was set up with (`LAB_OCP_INDEX_URL`, else
`https://pypi.org/simple/`; one `GET`, 10 s) and for every host the project's `uv.lock` downloads
from: every `sdist`/`wheels` URL, each `url` or `git` source and each package's `registry`, at
most 10 hosts (those a frozen sync downloads from first, the most used first), one `HEAD` of each
host's root with a 5 s timeout. Redirects are not followed: any HTTP answer from the host itself
counts as reached (a mirror whose root redirects to a login page the cluster cannot reach still
answered), except a `407`, which only a proxy sends.

Only a **definitive** negative fails the check on submit -- an answer the job would meet the same
way:

| The controller saw | Counts as | Way out the check names |
|---|---|---|
| the name does not exist (NXDOMAIN / no data), the connection refused | definitive | lock the project against the mirror (or, for the index, `LAB_OCP_INDEX_URL`), or an egress proxy |
| the proxy refused the tunnel (`CONNECT` answered 403 or 407) | definitive | ask the proxy's owners to allow the host: the lab carries no proxy credentials |
| the certificate did not verify (a TLS-intercepting proxy) | definitive | `LAB_OCP_CA_BUNDLE_CONFIGMAP` (below) |
| the index answered 401/403 (or 404) | definitive | a mirror the controller reads without credentials (or the right URL) |
| a timeout, a DNS failure that may pass (`EAI_AGAIN`), a reset, no route, a proxy 5xx, an index 5xx or 429, anything unclassified | indeterminate | -- |

An indeterminate answer is asked once more, 2 s later (the whole probe answers within 25 s); if
it stays indeterminate the check **warns** -- on submit the job goes ahead, and the warning is
not cached, so the next submit asks again. An explicit `lab doctor` fails on one where nothing
answered on both attempts (a timeout, a reset, no route: a firewall that drops packets silently
looks exactly like that), and says so; a submit never does, because it may be transient. A host
`uv.lock` names only as a package `registry` (pypi.org for a PyPI-locked project) is probed and
reported, never failed: a frozen sync does not download from it. Without a `uv.lock` -- or with a
controller older than this probe, which ignores the hosts (re-run `setup`) -- only the index is
checked, and the detail says so; an older controller's negatives carry no classification and
only warn. A pass is cached for that `uv.lock` (an hour); re-locking asks again.

**A proxy that intercepts TLS** (it re-signs every certificate with its own CA) makes every
download fail certificate verification -- `ocp_egress` says `tls` and names this setting.
Give the cluster's trust bundle to the lab: a ConfigMap in the namespace whose `ca-bundle.crt`
holds every CA to trust (the system roots *and* the proxy's: it replaces the image's own store),
named in `LAB_OCP_CA_BUNDLE_CONFIGMAP` before `lab openshift setup`. On OpenShift the cluster
fills one in for you:

```bash
oc create configmap trusted-ca
oc label configmap trusted-ca config.openshift.io/inject-trusted-cabundle=true
LAB_OCP_CA_BUNDLE_CONFIGMAP=trusted-ca uv run lab openshift setup
```

Setup refuses a ConfigMap that does not exist or has no `ca-bundle.crt` yet (the injection
fills it within seconds). The controller and every segment pod mount it read-only at `/lab-ca`
and get `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` and `GIT_SSL_CAINFO` pointing at it, plus
`UV_NATIVE_TLS=true`: Python's `ssl` (the egress probe), uv, `requests` and git trust it. A tool
that keeps its own store (a JVM, conda) needs it configured by the job itself. The mount is
optional: if the ConfigMap is deleted after setup, pods still start (rather than wait in
`ContainerCreating`, holding their GPUs, with nothing said) and their TLS fails loudly; the
controller checks it every tick, a segment waiting to start reads `LAB_OCP_CA_BUNDLE_CONFIGMAP
<name> is missing ...`, and `lab doctor`'s `ocp_controller` warns with the same words until it is
re-created.

With `LAB_OCP_HTTPS_PROXY` the pods also get
`NO_PROXY=localhost,127.0.0.1,.svc,.cluster.local,kubernetes.default.svc,kubernetes.default`; the
controller's own Kubernetes API calls bypass the proxy by design (in-cluster they dial the API
server's service IP, `$KUBERNETES_SERVICE_HOST`, which no `NO_PROXY` entry matches), and anything
else in a pod that calls the API by that IP needs it added to `NO_PROXY`.

**Keep credentials out of those two.** Their values are rendered as plain environment variables
(`UV_DEFAULT_INDEX`, `HTTPS_PROXY`; on the controller also `LAB_OCP_INDEX_URL`,
`LAB_OCP_HTTPS_PROXY`) into the controller's Deployment and every segment Job, where
anyone who can read those objects in the namespace sees them; `setup` refuses a URL that carries
`user@` or `user:password@` (an unencoded `/` in the password included) or a token-like query
parameter (`token=`, `access_token=`, `password=`), never repeating the value -- and the same in
`LAB_OCP_LAB_SPEC`. A job that needs credentials gets them from a Secret
(`--secret-env NAME`, rendered as the pod's `envFrom`), and two rules decide what works:

- **A pod's `env` wins over its `envFrom`.** On a cluster set up with `LAB_OCP_INDEX_URL`, every
  job pod carries the lab's `UV_DEFAULT_INDEX`, and a Secret's `UV_DEFAULT_INDEX` is ignored
  without a word; with `LAB_OCP_HTTPS_PROXY`, so are a Secret's `HTTPS_PROXY` and `NO_PROXY`. Only
  a name the lab does not set reaches the job from a Secret.
- **Packages come from the URLs in `uv.lock`** (above): a private index must be in the lock, not
  only in the environment. And a job's own command cannot map a variable for the install: the
  wrapper's `uv sync` runs before it, with the pod's environment.

The recipe that works beside setup's index -- and the only one on a cluster without internet:

1. Declare the private index **by name** in the project's `pyproject.toml` and lock against it:

   ```toml
   [[tool.uv.index]]
   name = "private"
   url = "https://<private-index>/simple"
   ```

   (`default = true` if it serves every package; or `explicit = true` plus `[tool.uv.sources]`
   entries for the packages only it serves), then `uv lock` and commit `uv.lock`, which records
   the index's URLs and never a credential.
2. Put that index's credentials in a Secret under the names uv reads for a named index,
   `UV_INDEX_<NAME>_USERNAME` and `UV_INDEX_<NAME>_PASSWORD` (`<NAME>` is the index's name in
   upper case, every other character `_`), and pass it to the job:

   ```bash
   oc create secret generic pip-auth \
       --from-literal=UV_INDEX_PRIVATE_USERNAME=<user> \
       --from-literal=UV_INDEX_PRIVATE_PASSWORD=<token>
   uv run lab submit --backend openshift --secret-env pip-auth ...
   ```

   The lab never sets those names, so nothing overrides them, and the wrapper's `uv sync` sees
   them.

The other way is a cluster set up **without** `LAB_OCP_INDEX_URL` (or `LAB_OCP_HTTPS_PROXY`):
re-run `lab openshift setup` with it unset, which removes it from the controller and every pod,
and a Secret's `UV_DEFAULT_INDEX` (or `HTTPS_PROXY`, with your own `NO_PROXY`) reaches the job.
The controller's own install then goes without it too, so this works only where the cluster
reaches PyPI (and GitHub, for the default `LAB_OCP_LAB_SPEC`) directly -- and a
`UV_DEFAULT_INDEX` still does not change where `uv sync --frozen` downloads from.

`--secret-env` delivers environment variables only, never files (no `pip.conf`, no `.netrc`).
The controller's own `uv tool install` of the lab gets no `--secret-env` at all: it uses only
`LAB_OCP_INDEX_URL` / `LAB_OCP_HTTPS_PROXY` as `setup` rendered them (and `--lab-wheel` for the lab
itself), so give the controller a mirror it can read without credentials. (`lab doctor`'s egress
probe never echoes a URL's `user:password@`.)

**`--lab-wheel` covers only the controller's install.** Each job's pod runs `uv sync` on your
project's own lock, and a project that installed the lab as the README says pins `laboratory @
git+https://github.com/...`: without GitHub egress every job's setup fails, whatever the controller
has. Two ways out: publish the lab's wheel to the cluster's package index and depend on the lab
from there, or vendor the wheel in the project -- `[tool.uv.sources] laboratory = { path =
"wheels/<wheel>" }`, with the wheel committed. `uv build --out-dir wheels` also writes a
`wheels/.gitignore` that ignores everything in it: delete it, or the wheel is never committed and
the job's `uv sync` cannot find it. `lab doctor`'s `ocp_egress` probes GitHub when `uv.lock` has a
git dependency there.

## Laptop to controller

The laptop talks to the controller's HTTP API with the lab token (from the `lab-controller-token`
Secret). The default transport is a **`pods/portforward` tunnel** to the controller pod, because on
hosted-control-plane clusters the API server's service proxy cannot reach pod IPs
(`dial tcp <podIP>:8080: i/o timeout`, live-verified). Each call opens a tunnel (about 1 s).
`LAB_OCP_TRANSPORT=proxy` uses the service proxy instead. The laptop's login needs, in the
namespace: `get` on secrets, `patch` and `create` on configmaps, `list` and `delete` on jobs,
`list` on pods and `create` on `pods/portforward` (`get`/`create` on `services/proxy` for
`proxy`); `lab doctor`'s `ocp_rights` checks them. An expired `oc login` is reported as such, never as a dead controller.

## Limitations

- **Single node per job**: no multi-node training.
- **The deferred R2 queue is not used**: the cluster's own controller does the waiting.
- The schedule is one set of windows and one cap per model for the namespace.
- No spot/price logic and no dollar figure: these jobs are never flagged `teardown_unconfirmed` and
  are not counted as a paid machine in `lab list`'s `spend`.
- **`log_metric` is a network write**: `$LAB_RUN_DIR` is on the shared volume, and each call opens,
  appends to and closes `metrics.jsonl`. On the test cluster's EFS that cost about 10 ms per call
  (30,000 points took 292 s), so in a tight training loop log every N steps rather than every step.
- **Setup is namespace-wide, and the last writer wins.** The image, index, proxy, checkpoint TTL,
  pod overrides and controller version come from whichever machine ran `lab openshift setup`
  last; a colleague's re-run that leaves one unset removes it for every project in the namespace
  (setup does not yet compare against the live Deployment). Keep one shared `.env` for the
  `LAB_OCP_*` settings, or one person who runs setup.
- **A status read may download a finished job's late outputs**: up to 200 MiB inside a `lab
  status` / `lab wait` (or MCP `status`) call, which at the ~0.6 MB/s a port-forward measured is
  minutes -- longer than some MCP clients wait. Run `lab fetch <job>` yourself for a job with large
  outputs.
- **A project that pins a Python other than the image's 3.12** makes every segment's `uv sync`
  download a managed Python from GitHub into the pod's ephemeral home (the venv on the volume then
  points at a vanished interpreter and is rebuilt each segment) -- and fails without GitHub
  egress, which `ocp_egress` does not probe. Use 3.12 (`.python-version`, `requires-python`), or an
  image (`LAB_OCP_IMAGE`) with the Python the project needs.
- **The controller's `DELETE /v1/jobs/{id}` trusts its caller about ownership**: `lab openshift
  gc` proves it on the laptop (this runs dir, fetched), but a pre-0.14 laptop's gc against this
  controller can still delete other projects' finished jobs. Keep every laptop that uses the
  namespace at this version.
- **Hardlink limits**: venvs hardlink files from the shared uv cache. Some NFS servers cap the
  links one file can have (EFS's cap is reportedly about 177, unverified). uv falls back to copying
  when it cannot hardlink, which should cost space and time, not correctness (not tested at that
  scale: a sweep of hundreds of live jobs sharing one cache is where it would show).
