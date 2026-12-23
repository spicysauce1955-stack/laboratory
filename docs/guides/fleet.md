# Fleets: Vast, RunPod, SaladCloud (`lab sweep --embarrassingly-parallel`)

Run every (grid cell, seed) of a sweep as an independent **task** of **one fleet run**. The lab
rents machines directly (no SkyPilot) from **Vast** (the default), and optionally **RunPod** and
**SaladCloud**, hands each machine one task at a time through R2,
checks every result, and stops everything at a hard **budget**. One run id holds the whole
sweep. Use it when the tasks are independent and the number of tasks dwarfs the number of
machines, so a few machines can work through thousands of tasks.

```bash
# a fixed fleet: 4 x RTX 4090, $12 hard cap, 30 min per task
uv run lab sweep -c "python experiments/capacity.py" \
  --grid alpha=0.5,1.0,2.0 --seeds 0-199 \
  --embarrassingly-parallel --accelerators RTX4090 --machines 4 \
  --budget 12 --timeout 30m --verifier checks/capacity.py:check

# the loop decides the fleet: rents/releases live to finish soonest within the budget
uv run lab sweep -c "python experiments/capacity.py" --seeds 0-999 \
  --embarrassingly-parallel --optimize --max-machines 20 --budget 40 --work-key K
```

The sweep prints the budget to stderr and asks. With no terminal it exits **4** unless you pass
`--yes`; the MCP `sweep` tool needs `yes=True`. Output: `{sweep_id, count: 1, job_ids: [run_id]}`,
and `sweep_id` equals the run id. A preflight finding that does not block (a stale or missing
fleet watcher on a RunPod run, a key file readable by others) is printed to stderr before the
budget question and added to the output as `warnings` (a list of short lines); with none, the
output has no `warnings` key. Watch the run like any job: `lab status`, `lab wait` (and
`lab wait --sweep <id>`), `lab list`, `lab logs`, `lab cancel`, `lab fetch`. `lab status` carries
the run's `fleet` block (`tasks_verified`/`tasks_total`, `spent_usd`, `committed_usd`,
`machines_live`), and while the run is live its `estimated_running_usd` is `fleet.spent_usd`.

Prerequisites: the `fleet` extra, an API key for every provider you use, and R2 configured,
because every byte between the laptop and the machines goes through the bucket.
`lab doctor --cloud fleet` checks them (add `--providers vast,runpod,salad` to check the others).

The rest of this guide was written for Vast and is still exact for it; the provider-specific
parts for RunPod and Salad, and the watcher, are in [Providers](#providers) and
[The fleet watcher](#the-fleet-watcher) below.

## Providers

```bash
# several providers at once (the optimiser splits the work across them by measured price)
uv run lab sweep -c "python experiments/capacity.py" --seeds 0-999 \
  --embarrassingly-parallel --optimize --max-machines 20 --budget 40 \
  --providers vast,runpod,salad --salad-priority batch

uv run lab doctor --cloud fleet --providers vast,runpod,salad
```

| Flag | Meaning |
|------|---------|
| `--providers vast,runpod,salad` | Comma list, default `vast`. Valid **only** with `--embarrassingly-parallel`. |
| `--salad-priority batch\|low\|medium\|high` | Salad's price tier, default `batch` (cheapest). Valid only with `salad` in `--providers`. |
| `--vast-interruptible` | Rent Vast machines as interruptible (bid) rentals where the bid saves enough (below). Off by default; valid only with `vast` in `--providers`. |
| `--vast-unverified` | Search unverified Vast hosts too (`verified=any`, below). Off by default; valid only with `vast` in `--providers`. |

Submit refuses, renting nothing: a provider whose key is missing (the message names the
variable), a `*_API_KEY_FILE` that is empty or missing, and `salad` without `SALAD_ORG` and
`SALAD_PROJECT`. When Salad is used the run **pins** `SALAD_ORG`/`SALAD_PROJECT` at submit, and
the loop refuses to run if the environment later names a different org or project.

**One provider down.** Each provider is read on its own. One whose offer
search or listing fails is left out while it fails: nothing is rented there, since a create
whose outcome is unknown could not be found again on a provider that cannot be listed, and its
machines are *no news*: never taken for gone, never ended because a listing missed them. The
other providers keep renting meanwhile. Only when every provider's listing fails is the run's
listing unreadable as a whole. At the end, a provider that still cannot be listed keeps
`teardown_status` at `unknown` if the run ever rented there; one the run never rented on holds
nothing of it and does not (the teardown detail names it under `unlisted_never_rented`).

### Interruptible Vast rentals (`--vast-interruptible`)

Vast sells the same machines a second way: as **interruptible** rentals at a price you bid. The
highest bid runs; an on-demand renter or a higher bid stops yours ("outbid": its processes are
killed, the instance is kept and **keeps billing its storage** until destroyed). Fleet tasks are
short and handed out again, and live messages are sent as they are found, so a preemption costs
a boot and the unfinished part of one task. With the flag, each offer search also asks Vast for
the interruptible pool (`search_offers(type="bid")`, the same filters) and, per machine:

- **the bid** is the offer's current minimum bid (`min_bid`) x **1.10** (`BID_MARGIN`), so a
  renter bidding exactly the minimum does not outbid us. A larger margin buys little: an
  on-demand renter outbids any bid.
- **it is taken only when it saves:** bid + storage (what Vast bills while it runs) must be at
  most **0.85 x** the on-demand price (`MAX_BID_FRACTION`) of the same machine, else of the
  model's cheapest on-demand offer in the same search. With no on-demand price to hold it to it
  is never taken; where it does not save enough the machine's on-demand offer stays. So a bid
  is never above the on-demand price. Where the bid is taken, the machine's on-demand offer
  stays in the list too, after it: if the bid is refused at create, the next tick can still rent
  the machine on demand. (About a third of machines list the bid under its own ask id; where the
  two share one, a refusal holds out both, as a refused ask always has.)
- the create sends `price=<bid>` and, as always, `cancel_unavail=true`: a bid that does not win
  at create is an error with nothing rented, never a stopped instance.

**Preemption.** A listing that shows an interruptible machine's contract stopped (`cur_state`
stopped; read past the first 60 s of its life) ends it in the decision
core: its attempts in flight become `preempted` (they do **not** count towards
the spec's `max_attempts`, 3, and blame no host), the machine goes to `releasing` and the same tick destroys
it by id with **no strike** (the host did nothing wrong; it is still never rented again in the
run, like any host the run has used). The task goes back to the queue; its next assign names
the attempt that was not counted (`attempt 2 of at most 4 (1 preempted, not counted)`). The
reason logged carries `intended_status`: `running` with `cur_state` stopped is Vast stopping
the rental, `stopped` a stop someone sent. A running bid rental lists `cur_state` running, so
this is not its normal state. A machine whose worker goes silent without the listing showing it
stopped is handled as on-demand ones are, and so is one whose container exited on a contract
still running (`actual_status` exited, `cur_state` running): that is a crash, so it takes a strike
and the attempt counts.

Seen live (2026-12-21, run `20261221-185833-fa0e9b`, 4 x RTX 4090 bids): one rental stopped
with the API's `stop_instance` (standing in for an outbid) and one stopped with no action of
ours 90 s after it was rented (most likely outbid; that build did not yet log
`intended_status`) both listed `actual_status=running, cur_state=stopped` within 30 s, were
destroyed in that tick, gone from the listing in the next, and the task went to the next idle
machine. Billed `dph_total` was exactly bid + storage on every bid rental (9 of them over
three runs, 18-34 % below the cheapest on-demand offer of the model). 4 of 13 bid creates were
refused (three `410 Gone`, one `400`), each costing a tick and nothing else; the one on-demand
create in those runs was not.

**Money is unchanged.** The offer's price is bid + storage, counted x 1.10 until a listing shows
the billed `dph_total` (R39), and every slice, extension, budget check and the 10-minute billing
tail apply as to on-demand machines. A stopped instance bills only storage, but the loop keeps
charging it at its billed price until it is seen gone: an over-count of at most a tick or two,
never an under-count.

Measured 2026-12-21 (`scripts/vast_supply_filters.py`, same machines in both searches,
medians): bid + storage was 0.42-0.90 of on-demand by model (RTX 3090 0.50, RTX 5090 0.71,
RTX 4090 0.72, RTX 4080 0.72, RTX 4070S Ti 0.74, RTX 5080 0.90), and about half the
interruptible pool sits on machines whose on-demand ask is not rentable at that moment.
Vast's own "50-80 % cheaper" is the top of that range, not the typical saving. How often a
machine is outbid is not measured yet.

**Host speed in the log.** Every Vast rent logs the host's listed `inet_down`/`inet_up`
(Mb/s), `disk_bw` (MB/s), DLPerf, reliability and location (`fleet_loop.log`, `mNN rented on
Vast: host …`), so boot times can be joined against them later. Joined over 262 past boots
(`scripts/vast_boot_join.py`) no floor on these separates slow boots (>= 500 s or never ready)
from fast ones: slow boots happen at 56-5,036 Mb/s down. What predicts a slow boot is the
**host** itself: after a slow or failed boot, the same host's next boot was slow 8 times in 18;
after a fast one, 1 in 80.

### Unverified Vast hosts (`--vast-unverified`)

Vast's search returns only *verified* hosts unless asked otherwise. With the flag every query
(on-demand and, with `--vast-interruptible`, bid) names `verified=any`. Measured 2026-12-21
(`scripts/vast_supply_filters.py`), that is the one filter that costs a lot of single-GPU supply:
169 -> 273 offers (+62 %) over RTX 5080/4090/4080/5090/4070S Ti/3090 (RTX 5080 18 -> 32, RTX 5090
50 -> 85, RTX 3090 38 -> 65), at about the same median price. How often an unverified host is a
dead launch or a slow boot is **not measured yet**: the rent log line says `UNVERIFIED host` for
each one (Vast's own `verification` field: `verified`, `unverified` or `deverified`), so a run's `fleet_loop.log` and `fleet_state.json` give
boot time and dead launches per host kind. Everything else (the money rules, the dead-launch
handling, the host memo below) is the same as for verified hosts.

### The host memo: slow hosts ranked last across runs

A host's own history predicts a slow boot: joined over 262 past Vast boots
(`scripts/vast_boot_join.py`), after a boot of 500 s or more (or none) the same host's next boot
took 500 s or more 8 times in 18; after a faster one, 1 time in 80. No floor on listed speeds
(`inet_down`, `disk_bw`) separated them. So every run records, in a **user-global** memo
(`~/.lab/fleet/host_memo.json`, `$LAB_FLEET_HOST_MEMO_FILE`; `LAB_FLEET_HOST_MEMO=0` turns it off
both ways; module `lab.fleet.hostmemo`):

- a host whose machine was *provably* still booting **500 s or more** after its rental (a status
  read that late showed it not yet ready; a late first ready status alone, after a loop gap or a
  status outage, proves nothing), or was a dead launch whose status reads all worked, for
  **24 h**. A host already marked is not stamped again, so a restarted loop does not extend it. 500 s is about 4x the median boot (122 s); every threshold from
  240 s to 600 s flagged the same 8 of 9 next-slow hosts, and 500 s sits inside that range
  rather than at its edge. It marks about 14 % of boots;
- an offer whose create was answered **410 Gone**, for **30 min** (Vast listed one such ask for at
  least 11 minutes, and each new run spent a tick on it).

When a run chooses offers, a marked one is ranked **after every unmarked one** in fixed mode. In
optimise mode it only breaks a tie of price (an equal-priced unmarked offer goes first): that
mode's paths take a model's first offer as its cheapest, so a mark must never move a cheaper
model behind a dearer one. Its
rent decision says `ranked last: its host ... booted slowly ...`. The memo is advisory like
the others: it orders and never removes, so a marked offer is still taken when nothing else is
left, and a missing, corrupt or unwritable memo is ignored. With nothing marked, decisions are
byte-identical. It is a `DeadHostMemo` (the same file format and lock) with a TTL per key kind.
It has its own file because the run's dead-host strikes (`runs/dead_host_memo.json`) live in
each checkout's `runs/` directory and are not shared between worktrees.

### Keys

| Provider | Key |
|----------|-----|
| Vast | As before: `~/.config/vastai/vast_api_key` (or `VAST_API_KEY`). |
| RunPod | `RUNPOD_API_KEY`, or `RUNPOD_API_KEY_FILE` (a path). The key needs pods read/write, catalog read and billing read; `lab doctor` probes the scopes and reports exactly which is missing (billing read is only a scope probe: there is no RunPod balance check). |
| Salad | `SALAD_API_KEY` or `SALAD_API_KEY_FILE`, plus `SALAD_ORG` and `SALAD_PROJECT`. |

A key file that is readable by group or others is a `lab doctor` warning (`chmod 600`). Key
values never go in `.env.example`, a manifest or a log line.

### RunPod

Pods are created through RunPod's v2 API with a **lease**: each pod carries a `stopAt` the loop
renews every tick, so a laptop that goes silent lets the lease run out and the pod stops by
itself. When its worker ends, a pod also **deletes itself through the API**. A create that gets
**403 from two distinct pools** stops RunPod for that run (the key most likely lacks pods write);
the other providers carry on. There is **no pre-launch RunPod balance check**: an empty balance shows up only as a create refusal (402), which stops RunPod for the run.

Each search line names every card a cloud offers, with its stock and list price (`COMMUNITY: 48 GPU types, 1 in stock and wanted -> 1 offers (RTX 5080 LOW at $0.39/h)`), so a run's log says why a RunPod card was or was not rented: a fixed fleet rents the cheapest offers first, across every provider.

**Use a small image with RunPod** (measured 2026-12-20, `research/19-multi-provider-fleet/`). The
default image is 8.2 GB: Vast hosts keep it cached, but RunPod pulls it cold, and two of three
Community pods sent nothing within the 15 min boot allowance. With `--image
nvidia/cuda:12.8.1-base-ubuntu24.04` (0.1 GB) RunPod pods were working in 1-1.5 min, and Vast
boxes in 1-6.5 min instead of about 1.5. That image has no curl or wget: the worker then fetches
`uv`'s release tarball through Python itself, at once (it used to run the official installer
first, which needs curl or wget and so only cost about 7 s there). Both ways install one pinned
uv (`UV_VERSION` in `lab.fleet.worker`, 0.11.8), and the tarball must hash to astral's
published sha256 for it, pinned beside the version; one that does not is never unpacked. On such an image the onstart supervisor's backstop
DELETE (curl or wget only) cannot run: a box whose worker cannot end it is then ended only by the
fleet watcher (and, on RunPod, by the pod's lease).

### SaladCloud (live-verified up to 32 machines at batch; parts still provisional)

**One live run has been verified** (2026-12-21, run `20261221-162131-84dc16`): one RTX 4080 at
`low` priority, image `nvidia/cuda:12.8.1-base-ubuntu24.04`, a live powchain run (D=40, 64
groups) that reached its goal in 759 s. What it measured:

| Step | Measured |
|---|---|
| create accepted -> the instance `running` (Salad's listing) | 15 s (16:21:49.8 -> 16:22:05.2 UTC) |
| `running` -> the worker's status in R2 | at most 26 s (heartbeat 16:22:30.9; the loop saw it on its next tick, 16:22:42.5) |
| first assignment -> first solution found (bundle, uv, `uv sync` of CuPy, NVRTC compile included) | 12.5 s |
| live round trip, median (max) | up 1.54 s (5.57 s, n=917), down 2.95 s (3.49 s, n=62) |
| container restarts | none (one instance, version 1, for the whole run) |
| goal reached -> destroy | stop + delete confirmed in the loop's first round; the group was gone from Salad's listing by 16:34:25, under 6 s after the goal (16:34:19.8) |
| spend (the loop's accounting) | $0.120: $0.036 of machine time at $0.163/h plus $0.084 of the provisional billing tail |

**Many machines at `batch`** have been verified since: run `20261221-180908-dacfb4` rented 32 x
RTX 5080 at batch (over 14.5 min, before the change below), and run `20261221-190516-18c2fe`
(D=40, `--machines 8`) rented all 8 in its first tick from one search (67 available -> 32
offers), 7 of them ready 60-103 s after the rent and the 8th not before the goal, 111 s in.
Spend $0.673, of which about $0.62 is the provisional billing tail (8 x 1,860 s at $0.15/h).

**Still provisional** (not seen live): the restart policy (`never`; the run above ended by a
delete while its worker ran, so a container that exits on its own was never observed -- the
worker's exit 3 and the boot script's exit 1 after it were run only locally, in docker), the
billing tail (900 s + 960 s; Salad has no spend API, so when billing actually stops after the
delete is not measured, and it is 70 % of the run's spend above), GPU classes other than the
RTX 4080 and 5080, a class hold (see below) on a real capacity stall, the $0 balance stop, and
the watcher ending a Salad run's machines. Salad cannot filter hosts by
CUDA version, so a host whose driver is older than the image needs fails at launch (the one host
above reported a CUDA 13.3 driver, `13030`).

**Images.** Salad's container command is `bash -c <script> lab-fleet-boot <pre-signed URL>`:
the URL is an element of its own, so the script's element (853 bytes) and the URL each stay
under Salad's 1,000 bytes per element. The script fetches the boot script with curl, then wget,
then python3. When curl and wget fail, the image has **no python3** and `apt-get` is there, it
installs `python3` and `ca-certificates` and fetches with python3 at once (the CUDA base images
have none of the three; the first live Salad run, before this, retried its fetch for 16 minutes
and never started a worker). It installs once; each apt-get runs under `timeout 300` (bare on an
image without `timeout`), and a failed install -- not root, no network, a hung mirror or a held
dpkg lock -- is logged as `lab-fleet: apt-get failed (not root? ...)` and tried again the next
round. An image that has python3 never installs anything: a fetch that fails there (a 403, an
expired URL, R2 down) is only retried, on a backoff capped at 60 s. An image with `bash` but none of the fetchers and no `apt-get` cannot boot: the command
logs `boot fetch failed` and retries, and the loop destroys the machine as a dead launch once
Salad's 45 min boot allowance has passed. After the fetch, everything the box prints goes to
`/var/log/lab-worker.log` inside the container, not to Salad's container log.

**Offers per search, and how fast a fleet fills.** Salad's availability is "an estimate, not a
reservation": other customers can take those nodes first, and it counts nodes where your
workload exited non-zero, which Salad will not give you again (Salad's troubleshooting page). So
a search offers **half** of a class's estimate at the run's priority, rounded up
(`ESTIMATE_SHARE`), at most **32** a search (`MAX_OFFERS_PER_CLASS`) and never more than the
replica quota left. Each search mints fresh offer ids (`salad:<class>:<priority>@<stamp>#<k>`),
so these are per search, not per run. The estimate is read at most once per class every 300 s
(`AVAILABILITY_TTL_S`: Salad asks not to poll it continuously) and lowered by one for each
create meanwhile. A fixed fleet of up to 32 on a class whose estimate shows at least twice that
rents **in one search, on the run's first tick**. Before this the cap was 4 a search and a search
comes at most every 120 s: live run `20261221-180908-dacfb4` (32 x RTX 5080 at batch, 46-82
available) took 14.5 of its 18 minutes to rent its 32.

**A create that fails for capacity holds its class.** Salad answers a create `201` whatever the
supply; with no node free, the instance just stays `allocating` ("Instances stay in Allocating
until a node that meets every requirement picks them up"). So a group the loop created that
was **never seen placed** and still waits for a node **180 s** after its create
(`ALLOCATE_STALL_S`; the one measured create took 15 s to `running`, and 8 creates at batch were
all placed within 62 s) holds its GPU class: no search offers it, and a rent of an offer made
earlier is refused without being sent (nor is its boot script uploaded), **while such a group
is listed and for 600 s after** the last listing that saw one (`CLASS_HOLD_S`). The search log
says what it saw (`RTX 5080 (16 GB): held 540 s more: 3 of this run's groups on it were never
placed, still allocating 180 s or more after their create: no offer`), not why.

What is **not** a stall: a group a node took (`downloading`, `creating`, `running`) that Salad
later reallocates -- its node interrupted, its instance `allocating` again long after the
create; a group in Salad's image-preparing phase (`pending` with no instance yet); a stopped,
succeeded or failed group; a group a restarted loop did not create (it cannot know whether the
group was ever placed). The stalled groups themselves stay: they bill nothing while allocating
and may still get a node; one that never does is destroyed as a dead launch at Salad's 45 min
boot allowance. Other classes, and other providers, rent as before.

**Calls and caching.** Calls are spaced at least **0.30 s** apart (Salad allows 240 a minute per
key, one per 0.25 s; spacing exactly at the limit left no margin). Every group is created with
`container.image_caching: true` (a boolean in Salad's create-container-group schema,
<https://docs.salad.com/reference/saladcloud-api/container-groups/create-container-group>; Salad's
own recipes set it; its default is not documented, so it is sent explicitly).

Salad has **no on-box self-delete and no lease**: a worker cannot end its own billing. So Salad
is **gated on the watcher**: a run uses Salad only while a fresh (under 300 s) watcher
heartbeat covers this bucket **and** the run's org/project. Without one the loop does not use
Salad at all. The watcher is its only backstop when the laptop sleeps.

The gate acts at two points (controller ruling R24 of the multi-provider build):

- **At submit**, a run that names `salad` with no covering watcher is **refused whole**: the
  `fleet_watcher` preflight check fails and nothing is rented on any provider, not even on the
  run's other providers. Deploy the watcher, or leave `salad` out of `--providers`. (A
  heartbeat that cannot be read at all, e.g. R2 timing out, does not block, as no preflight
  check that cannot answer does; the loop's own gate then keeps Salad out.)
- **Mid-run**, a watcher that goes stale (or stops covering the run) only drops **Salad's
  offers**: nothing more is rented on Salad until a fresh heartbeat covers the run again, while
  the other providers keep renting and Salad machines already rented keep working (their loop
  is alive).

**A small prepaid balance may help cap the money at Salad, but treat it as a hint, not a proven
hard cap.** Fund the org with about what the budget allows and leave auto-recharge off. Salad's
documentation says usage is shut down "as soon as possible" at $0 balance; that is inferred from
the docs, not verified live (Salad is provisional, see above), and "as soon as possible" is not
instant. The money bound is the run's own `--budget`, and it is enforced by the **loop**, while
the loop runs: at the cap every machine is destroyed (see [Flags](#flags)). The watcher is **not
a money cap**: it ends a run's machines only once that run's loop has been silent for 15
minutes. It bounds how long a dead loop's machines keep billing, not what a live run spends.

## The fleet watcher

The loop lives on the laptop. If it sleeps, Vast and RunPod workers end themselves (Vast's
dead-man, RunPod's lease), but Salad cannot, and a failed self-delete leaves a machine
billing. The **watcher** is an always-on small DigitalOcean droplet (about $6/month) that closes
that gap:

```bash
deploy/fleet-watcher/deploy.sh [--dry-run]     # see deploy/fleet-watcher/README.md
```

It runs `lab fleet watch --once --providers vast,runpod,salad` every 60 s and writes
`fleet/_watcher/heartbeat.json` to the bucket. It ends the billing machines of a run whose loop
has been **silent for more than 15 minutes**. It never touches a machine created in the last 15
minutes, and only machines whose label proves they belong to a fleet run with a `spec.json` in
**this bucket**. What it did goes to `fleet/<run>/watcher_log.jsonl`, which the restarted loop
folds into its own state. `lab doctor` (`fleet_watcher`) reports the heartbeat.

The heartbeat's `providers` names only the providers the watcher's **last pass listed whole**
(`configured` names every one it holds keys for): a provider it could not list is one it could
end nothing on, so it does not vouch for it. A Salad listing that fails for a minute therefore
leaves Salad's offers out of every run for that minute, and no Salad machine is rented under a
watcher that could not end it.

**Laptop-on caveat.** Keep the laptop awake anyway: a sleeping laptop stops the *work*; the
workers (Vast, RunPod) end themselves and the watcher ends anything left after 15 minutes.

**Version skew.** A fleet spec or state written by this version carries fields (`providers`,
`salad_*`, `host_id`, and others) that an older lab cannot read. Upgrade **every machine that
runs `lab`**, the laptop and the watcher droplet, together.

`lab reconcile` has `runpod_pass` and `salad_pass` beside the Vast one. They use the same
ownership proof as every other pass: they destroy only what is provably this job store's, and
list the rest (`other_projects`, `unattributed`) without touching it. A dry run that could not
read a provider's listing exits 2.

## Flags

| Flag | Meaning |
|------|---------|
| `--embarrassingly-parallel` | Run this sweep as one fleet run. |
| `--budget USD` | **Required.** Hard cap for the whole run. At the cap every machine is destroyed and unfinished tasks are reported. |
| `--accelerators M` | One GPU model, count 1 (fixed mode requires it). |
| `--machines N` | Fixed-fleet size (required without `--optimize`). The fleet tops up to N whatever `--max-machines` says: that is optimise mode's ceiling, and in a fixed fleet it only adds room above N for a replacement while a destroy is unconfirmed. (Before this, the default 20 silently held a larger fixed fleet at 20.) |
| `--optimize` / `--max-machines N` | The decision core rents and releases live; at most N machines at once (default 20). See [Optimise mode](#optimise-mode---optimize). It never holds a fixed fleet below `--machines`. |
| `--timeout` | **Per task.** |
| `--disk-size` | **Per machine**, in GB. |
| `--image` | Machines' container image (default `vastai/base-image:cuda-12.8.1-auto`). Its CUDA version also sets the minimum CUDA a host must offer. |
| `--uv-project DIR` | uv project (relative to the repo) each task runs in (default `.`). |
| `--work-key K` | Grid key whose value is a task's work in cycles, used to plan (default: 1 cycle per task). |
| `--cycles-metric NAME` | Metric the entrypoint logs as cycles done, for live per-machine rates. |
| `--verifier file.py:func` | `func(result_dir: Path) -> bool`, run **on the laptop** for every result. |
| `--yes` / `-y` | Accept the budget without a prompt. |

Flags that mean nothing here are **refused**, never dropped. That covers `--price-cap`,
`--region`, `--spot`, `--shard-size`, `--sweep-max-cost`, `--backend` and `--cloud` other than
`vast`, and a GPU count above 1. A silently dropped cap is the 2026-08 failure shape.

**GPU names.** Vast spells models with a space (`RTX 4090`, `H100 SXM`). `RTX4090`, `RTX_4090`,
`rtx_4090` and `"RTX 4090"` all reach Vast as `RTX 4090`: underscores become spaces, a missing
space after `RTX`/`GTX` is inserted, and a `:1` count is dropped. Any other model must be given
in Vast's own spelling. A name Vast does not know matches **no offer**. The run then rents
nothing, notes `no rentable offer` in its decision log (`lab logs`), and spends $0. After **30
minutes** with work pending and no machine alive or committed it ends `failed` / `no matching
offers for 30m (…)`, with the cause in the parentheses: nothing matched, every offer was
refused, or the offer search or listing kept failing.

**An offer Vast refused is not tried again** (either mode). A create Vast refused with an HTTP
4xx other than 429 (nothing was created, and Vast said so of the offer: run 2's `410 Gone`)
records the offer in the state's `refused_offer_ids`, and no later tick chooses it. Before
Task 14 a refusal recorded no machine and the offer was dropped only from the cached search, so
the next search (2 minutes later) listed it again, and it was chosen and refused again. A
**429** is a rate limit, not an answer about the offer: nothing was created and its slice is
released, but the offer comes back at the next search as before. An error reply with no HTTP
status (such as `no_such_ask`) is treated the same way: fail open, one more try at worst. The
`rent` decision says which (`never chosen again in this run`, or `stays eligible`) and carries
`http_status` when there was one. A create whose outcome is unknown is not a refusal: its
slice stays committed and the rental is adopted by label, as before.

## What a task is

Each task runs on a machine as

```
uv run --frozen --no-default-groups --project <uv_project> <command> <key=value overrides…>
```

from the root of the run's code bundle (the committed tree at submit, plus the dirty diff,
exactly as for other backends). The bundle is a `git archive` of that commit, so paths marked
`export-ignore` in `.gitattributes` are not shipped, Git LFS files arrive as their pointers, and
submodules arrive as empty directories: a task that needs any of them must fetch it itself. It runs in its own process group with `LAB_RUN_DIR`,
`LAB_RUN_ID`, `LAB_TASK_ID`, `LAB_SEED` and `LAB_ATTEMPT` set; the seed travels as `LAB_SEED`,
not as an override. The Experiment Contract is unchanged: write outputs to `$LAB_RUN_DIR`, log
metrics through `log_metric`, and exit non-zero on failure. `--timeout` ends a task with exit 124.

- **Do not prefix the command with `uv run`.** The worker adds its own; one leading `uv run` is
  stripped if you write it anyway.
- `--frozen` means `uv.lock` must be committed and current. `--no-default-groups` means
  dependency groups (`dev`, …) are **not** installed; anything a task imports must be a real
  dependency.
- A task's whole `$LAB_RUN_DIR` comes back. Keep it small: every byte crosses Vast's network and
  R2.

## Results and verification

A machine uploads `result.tar.gz`, then `result.json`, which carries a sha256 for every file.
The JSON is written last, so its presence means the tar is complete. The loop checks each new
result once:

1. it accepts only exit code 0 from the run it assigned (same task, attempt and machine);
2. it streams the archive to disk, stopping at the size its record allows (the listed files plus
   tar and gzip overhead). An archive bigger than that is a wrong result;
3. it checks every listed file against its sha256 (always);
4. it runs `--verifier` when one is given. The verifier is loaded from the repo with
   `importlib`, must be stdlib-only, and gets the extracted result directory.

**Writing a verifier.** It must answer with an actual `True` or `False`. Return `False` for
output it cannot parse or does not like: that is how the result is judged wrong. Anything else
ends the run `failed` as a fault in the verifier, with no machine struck. That covers an
exception (`verifier raised: …`) and a value that is not a bool, such as `None` from a
forgotten `return` (`verifier returned NoneType, not a bool`). The distinction matters: a
verifier that said "no" for its own bug would destroy and strike every healthy machine in turn.

A check runs in its own thread, at most two at a time. A tick waits up to `min(60 s, lease/5)`
for the checks **it started**, and only polls checks started by earlier ticks, so one slow
result does not hold every tick. A check that takes longer is **not restarted**: it keeps
running and a later tick collects its verdict. A result JSON that cannot be read for a tick is
no news: the check in flight is kept. A result that cannot be decided on this side is retried
on a later tick, for example because R2 or the local disk keeps failing. If it is still undecided 30
minutes after its first check, the run ends `failed` / `result of <task> attempt <n> could not
be verified for 30m (…)`: that fault is on this side, so renting more machines would not fix it.
On a stop, no new check starts, so the destroys go out first.

A **wrong** result (an oversized archive, a checksum mismatch, or a verifier returning `False`)
is never kept. The machine that produced it is destroyed and **struck** in the dead-host memo,
keyed by Vast's physical `machine_id` so a re-rent of the same box is skipped. The task is
retried elsewhere, up to 3 attempts. A **verifier that raises or returns a non-bool** is a fault
in the verifier, not the machine: no machine is struck or destroyed for it, and the run ends
`failed`. A verified result is moved to `runs/<run_id>/tasks/<task_id>/`, which is what
`lab fetch` returns. A task id that is not a safe directory name gets a short hash suffix
(`a_b~1f2e…`). A move that fails is retried, and the output is never deleted until it has
arrived.

## Between ticks: hand-off

The loop's scheduled tick comes every 30 s: it reads the run's listing and every machine's
status and result, decides, and may refresh the offers. Between two of them, a machine that
delivers a result does not wait for the next one. Every **5 s** (`RESULT_POLL_S`) the loop reads
the result JSON of each attempt in flight. When one has landed, it runs a **hand-off tick** at
once: it verifies the result with the same checks, reads the status of the machine that
delivered it, and hands that machine its next task. An idle worker reads its assignment every
**2 s** (`--idle-poll-s`; every 10 s while a task runs), and going idle wakes its poll at once.
The first live run measured 9-33 s (mean 21 s) between a result and the machine's next task.
With hand-off ticks the gap is at most one poll, plus the tick's work, plus one idle poll
(about 3 s on average in simulation, 7 s at most). The tick's work includes **checking the
result**: the hand-off tick downloads the archive and runs the verifier before it decides, and
waits for them up to the check budget (`min(60 s, lease / 5)`, never past the next scheduled
tick). A small result adds a second or two. A large archive or a slow verifier adds its whole
download and verify time to the gap. If the check is still running when the scheduled tick is
due, the machine waits for that tick, as it did before hand-off ticks.

**A machine that has just booted** gets its first task the same way. The poll also reads the
status of every machine still booting (rented, never seen ready), and one whose status reads
ready (`idle`) is handed its first task by a hand-off tick within one poll. Before this, every
machine was first seen ready on a scheduled tick: all 110 first assignments of the earlier live
runs on Vast, RunPod and Salad were made on one, so each machine lost half a tick on average,
up to a whole one, between its boot and its first task. The reads cost one R2 GET per booting
machine per poll, 8 at once.

A hand-off tick **never calls Vast**. It treats the tick as one whose listing could not be read,
so the decision core ends no machine because it is missing from a listing, and still enforces
deadlines. It decides with the offers the last scheduled tick holds (it never searches), because
the moment a machine goes idle is the only moment optimise mode may release it for an upgrade
(rule 6 below): a hand-off tick that handed the slowest machine its next task without weighing
the swap would spend that moment for good, and with most results caught by hand-off ticks the
swap would almost never be made (found live in Task 9). It carries out only what needs no Vast
call: assignments, extends and releases. An extend is written to that machine's assignment at
once. A rent, a destroy or a stop is left to the next scheduled tick, which decides again from
the listing; so after an upgrade release, the faster offer is rented by a scheduled tick once
the released machine is gone.

The end of an optimise run (rules 7 and 8 below) happens mostly on hand-off ticks, since each
is a machine going idle. A hand-off tick may hold a task for a faster machine and release the
idle one, or hand the idle machine a backup: both are assignments and releases. When the result
it reads is a backup's (or the original's) first verified attempt, the other attempt of that
task is superseded in the same tick, and its machine is idle for that tick's decision: it is
released or handed a task there, and that assignment is written at once. If every task is then
verified, the stop waits for the next scheduled tick, as every stop does.

Hand-off ticks give way to the scheduled tick. At most one runs per 5 s. The poll stops
reading once a scheduled tick is due, and stops at its first failed read. No hand-off tick
starts once the scheduled tick is due, or after a poll read failed. One already running reads
statuses and waits for checks only until then. So every scheduled tick, and with it every
destroy and every stop, comes on the 30 s schedule. It is late only by what a hand-off tick
still had under way when the tick fell due. On a healthy store that is well under a second.

On a store that hangs, the poll and a hand-off tick's status reads go through their own R2
client with short limits (3 s to connect, 5 s to read, one attempt). A hung read of either
delays the scheduled tick by about 8 s at most. After a failed status read, a hand-off tick
decides and writes nothing. Result downloads cannot delay the scheduled tick: checks run in
their own threads, and a hand-off tick waits for them only until the tick is due. One case
remains. If R2 starts hanging after a hand-off tick's reads succeeded, that tick's assignment
write still goes through the loop's client (10 s to connect, 30 s to read, 3 attempts), because
a write needs a definite outcome. It can then hold the scheduled tick for up to about
3 x (10 + 30) s = 120 s, once: after a failed write, a hand-off tick writes nothing more.

**A tick's R2 calls go several at once** (8, `R2_IO_WORKERS`, or `LAB_FLEET_IO_WORKERS`: see
[Large fleets](#large-fleets-and-loops-side-by-side)): the status and result reads,
the scheduled tick's heartbeat rewrite of every machine's assignment, the state and
decision-log mirrors, and the poll's result reads. An assignment that hands out a task is still
written on its own, before it is applied: an Assign whose write failed is never applied, so
the state never holds a task its worker was not told. What they
return is folded in on the loop's own thread in the same order as before, so a run decides
exactly as it would with one call after another. This matters because the first live optimise
run (Task 9) measured R2 from the laptop at about 0.3-0.5 s a read and 1.5 s an assignment PUT:
one after another, a scheduled tick took about 21 s of its 30 s with 8 machines (about 30 s
when it also searched offers), so the poll had only a few seconds of each interval and a result
waited 14-33 s for its next task. With 20 machines a tick would have taken about 55 s. A
hand-off tick's own status reads and writes stay one after another, because each stops at the
first failure; the poll starts no read after one has failed or once the scheduled tick is due.

On a slow store, hand-off ticks drop out: when the scheduled tick's own calls fill most of the
interval, the bounded poll never reaches a hand-off, and the loop is back to scheduled ticks only.

A hand-off tick reads only a few machines' statuses, so it does not count as an observation for
the loop's absence accounting. Time the loop is away (more than two ticks between observations)
is credited to every machine's silence, lease and boot clock from the last *scheduled* tick,
exactly as without hand-off ticks. When the loop has been away (scheduled ticks failed, or the
laptop slept), no hand-off tick runs until a scheduled tick has credited the absence, so it is
never credited twice. Likewise a hand-off tick's status reads do not count as evidence that
status reads work for the next scheduled tick: a silent machine is destroyed only when that
tick's own reads work.

### Large fleets and loops side by side

**`LAB_FLEET_IO_WORKERS`** (a whole number from 1 to 64; unset or blank: 8) sets how many R2
calls a loop makes at once: the scheduled tick's reads and its rewrite of every assignment, the
mirrors, the result poll, the live pass's outbox reads, and the connection pools of the loop's
R2 clients. Set it in the environment the loop is spawned from (or the repo's `.env`); it is
read once, when the loop starts. A value that is not a whole number from 1 to 64 stops the loop
before it rents anything: the run ends `fleet loop never started: LAB_FLEET_IO_WORKERS must be
...`. It matters from about 100 machines: the scheduled tick rewrites every machine's assignment,
and at about 1.5 s a PUT, 160 machines 8 at a time is about 30 s, a whole tick, before any read.
`scripts/fleet_load_harness.py` measures a setting against real R2 with simulated workers and
nothing rented (below).

What the knob does **not** speed up: an assignment that hands out a task is still written on
its own, one at a time, before it is applied (see above). A fleet whose machines all boot at
once therefore gets its first tasks at about one PUT each, in turn: about 1.5 s x N, some 6 min
for 256 machines, whatever `LAB_FLEET_IO_WORKERS` is; and every result that lands costs one
such write in a hand-off tick.

**Vast's 2 s spacing holds across processes on this machine.** Every laptop-side Vast client
paces its calls through one file, `~/.lab/fleet/vast_pace.lock` (`LAB_FLEET_VAST_PACE_FILE`
names another): the fleet loops, the backend's cleanup rounds for a dead loop (`lab status`/
`lab wait`), `lab fleet watch` run here, and `lab reconcile`'s Vast pass (its whole listing is
one turn, and each destroy another). A call takes an `fcntl.flock` on the file, reads the last
call's end time, waits until 2 s after that, makes the call and writes its own end time before
releasing. So this machine sends Vast one such call at a time, each at least 2 s after the
previous one ended, as each loop always did on its own; the cost is that they all share that one
rate (a listing, a search, each create and destroy). A file that cannot be opened, locked or
written never fails a call: that call is spaced within its own process only, and a loop's log
says so once (and again when the file works). A call waits at most 120 s for another process's
turn (a turn is the spacing plus one call, bounded at 60 s; a cleanup round waits no longer than
its own deadline), so only a stuck process is ever passed. **Not paced through the file:** the
fleet watcher on its DigitalOcean droplet (another machine: a file lock cannot pace it against
the laptop), the SkyPilot backend's Vast calls (`robust_teardown`'s Vast fallback and its
rental checks, which space their own pages only), the deferred scheduler's price trigger (on its
own host) and the research scripts under `scripts/`.

**The load harness** (`scripts/fleet_load_harness.py`; not a test, and the only script that
writes to the real bucket for this): `--machines N --minutes M --io-workers W [--loops L]` runs
the real loop, a live run with a counting referee, against real R2 under
`fleet/_harness/<id>/` (deleted at the end; its client refuses any other key), with
`tests/fakes/fake_vast.py` as the provider (nothing is rented, no provider is called) and
simulated workers that use only the pre-signed URLs, at the real worker's cadences, a
measure-mode-sized stat line every `--msg-every-s`. It prints p50/p95/max of the scheduled tick
(and inside it the reads and the assignment rewrite), the gap between scheduled ticks, the
hand-off tick, the live pass, and the up and down latencies, over the whole run and after the
ramp (once every machine has a task).

**Measured (2026-12-22, this laptop to R2; the simulated workers share its uplink, so high-N
latencies are if anything pessimistic).** A PUT took about 1.4 s and a GET 0.35-0.9 s, at up to
64 at once. So the assignment rewrite costs about `ceil(N / W) x 1.4 s`: at 256 machines 30 s at
W=8, 15 s at 16, 8 s at 32 and 7 s at 64. With 20-minute tasks (no result landing in the
window), 256 machines at `LAB_FLEET_IO_WORKERS=64` ran **13-15 s scheduled ticks** (p95 14.8 s:
reads 3-4 s, rewrite 6-7 s, the rest about 4 s), a live pass p95 of 3.7 s, up p50/p95 4.4/11.6 s
and down 2.9/5.4 s. The live pass stays under 10 s (p95) from W=16 at every N tried; at W=8 and
256 machines it was 11.2 s. Use **`LAB_FLEET_IO_WORKERS=64` from about 100 machines** (32 is
the least that keeps the rewrite under 10 s at 256).

What no setting fixes, measured with 4-minute tasks:
- **The ramp.** Machines that all boot at once get their first tasks one PUT apart: about 130 s
  for 64 machines, 260 s for 160, 395-420 s for 256. It runs in one tick (hand-off or
  scheduled), which holds every other tick for that long.
- **Results landing.** Each landed result costs one Assign written on its own (about 1.4 s;
  that is at most about 0.7 a second), and its check runs two at a time (`MAX_CHECKS`). At 160
  machines on 4-minute tasks (0.67 results a second) scheduled ticks ran 55-60 s (p50), most
  of it Assigns. At 256 they ran 150-210 s. Keep `N / task length` well under 0.5 a second:
  at 256 machines, tasks of at least about 10 minutes, and 20 is better.

If the machine's status still reads `uploading` (the worker PUTs `idle` just after the result),
the machine is retried on the next poll, until the next scheduled tick.

The cost is R2 reads. With 20 machines busy on ~2.3-minute tasks, the loop makes about 300 GETs a
minute (about 5 a second): 240 result-JSON reads, 40 + 1 per result status reads, and 1 archive
download per result. Without hand-off ticks it made about 90. Its PUTs grow by one assignment per
result handed off, from 44 to about 50 a minute. A hand-off tick saves the state and decision
log locally and updates the manifest; the R2 copies of both wait for the scheduled tick. The
decisions a hand-off tick makes carry `"tick": "handoff"` in `fleet_decisions.jsonl`.

## Boot: from rent to first task

A worker sends its boot timeline in its status (`MachineStatus.boot`) and the loop logs it once
per machine, when it is first seen ready, in seconds after the rent (the box's clock against
the loop's: a few seconds of skew either way):

```
boot of m04 on Salad: seen ready 78 s after its rent: container start +32 s, worker start +47 s,
gpu +47 s, assignment +49 s, bundle +51 s, uv +61 s, synced +82 s, (the box's clock)
```

`container start` is the container's PID 1 (from `/proc`); before it is the provider's part
(placing the machine, pulling the image, starting it). `worker start` follows the boot command:
on an image with no python3, `apt-get install python3 ca-certificates`, then the boot script
and the worker fetched from R2. Then the GPU read, the first assignment read, the bundle, `uv`
and `uv sync`, after which the worker reads `idle` (ready).

Measured on `nvidia/cuda:12.8.1-base-ubuntu24.04`, one D=40 powchain run per provider
(2026-12-21: Vast `20261221-190532-ad1870`, RunPod `20261221-190544-685efd`, Salad batch
`20261221-190516-18c2fe`, 7 machines), seconds:

| Step | Vast | RunPod | Salad (median, range) |
|---|---|---|---|
| rent -> container start (the provider's part) | 35 | 7 | 32 (28-62) |
| -> worker start (apt python3, boot script, worker) | 4 | 13 | 13 (12-17) |
| -> first assignment read (incl. the GPU read and the first status PUT) | 4 | 2 | 3 (2-4) |
| -> bundle | 3 | 2 | 2 (1-2) |
| -> uv | 3 | 9 | 9 (8-11) |
| -> `uv sync` (CuPy wheels from PyPI) | 13 | 16 | 5 (3-21) |
| rent -> seen ready by the loop | 70 | 51 | 78 (60-103) |
| ready -> first task | 0 (hand-off) | 0 (hand-off) | 0 (3 on the 60 s tick, 3 by hand-off) |
| first task -> its first solution (start, NVRTC compile, 2.3 s autotune, the first hit) | 10 | 13 | (not fetched) |

Before the hand-off on boot, every machine of the earlier runs was first seen ready on a 30 s
tick (Vast median 101 s, n=72; Salad 90 s, n=40; RunPod 60 and 150 s). The uv step on RunPod
and Salad (no curl or wget there) is now about 3 s: the worker no longer runs the official
installer, which needs one of them. Vast's 3 s says its boxes have curl.

**Choosing the image.** The provider's part (pulling and starting) is the biggest share, and a
small image keeps it small; Salad creates every group with image caching on. An image that
already has python3 and curl skips the apt step (about 10-13 s on Salad and RunPod) and runs
the official uv installer; one that also has uv skips that too. `uv sync` fetches CuPy's wheels
(about 170 MB) whatever the image. Two options were measured and not taken: caching the venv or
the wheels in R2 moves the same bytes (`uv sync` took 3-21 s on Salad, median 5 s), and
narrowing apt to Ubuntu `main` (no CUDA repo, 9 MB of indexes instead of 58 MB) saved 2 of 39 s
in docker and does not fit in Salad's 1,000-byte command element. The lab never publishes an
image of its own.

## Money

`--budget` is a **hard cap on what the run commits**. Each machine holds a *slice* of the budget
that pays for its time up to its deadline **plus Vast's billing tail** (Vast keeps billing after
a delete: 1-4.3 min in the spike, 6.1 min in the first live run; 10 min is reserved, ruling
R37). Until a listing shows what a machine is billed, its money (slice, extensions, spend and
tail) is counted at **its offer's price x 1.10** (ruling R39): every direct rental observed so
far billed exactly its offer, but the cap is meant to be hard. Once the billed price is seen it
is used as is. Slices come only from the uncommitted budget, so no rent or extension can take
the committed total past the cap. A machine billing above the price its slice was sized at gets
a shorter deadline instead of overspending, and one billing its offer gets the 10% back as run
time. The run stops when what it has spent (ended machines with their tail, live ones up to
now) reaches the budget, or when committed money exceeds it (evidence that a machine outlived
its slice).

**The one path past the cap.** A machine billed more than 1.10x its offer, whose price the
loop has not seen, overspends by `(billed - 1.10 x offer) x (its life + 10 min)` without the
loop being able to see it. Its price stays unseen while listings are unreadable or the loop is
away, and also while listings show the machine in a row with no usable `dph_total` (missing,
unparseable or 0). The loop logs that once per machine (`... listed row has no usable
dph_total ...`). This is the only way past `--budget`, and it is bounded:
- the first row that does carry the price ends it (any excess after that is evidence, and the
  run stops on it);
- two readable listings in a row that miss the machine end it;
- the machine lives at most to its deadline, which was set at the 1.10x price. The loop
  destroys a listed machine ahead of it, and a machine whose worker runs deletes itself there.

**What `spent_usd` counts:** Vast's billed hourly price (`dph_total`, read from the live
instance) times each machine's time, plus the billing tail. It is the run's single money figure:
`manifest.fleet.spent_usd`, `lab status`'s `fleet` block, `lab list`'s spend block and the
decision log all read the same `FleetState`.

**What it does not count: bandwidth.** Vast bills internet transfer per GB separately, and the
lab does not meter it, so **bandwidth is excluded from `spent_usd`** and from the budget.
Instead, offers are filtered to at most **$0.02/GB upload and $0.02/GB download**
(`MAX_INET_COST_PER_GB`), which bounds it: per machine, roughly (bundle size + image layers it
pulls + everything it uploads) x $0.02. The cap is `VastFleet.search`'s default
(`max_inet_up_cost_per_gb`/`max_inet_down_cost_per_gb`), applied both in Vast's query and again
locally.

## Optimise mode (`--optimize`)

With `--optimize` the run does not fix the GPU model or the machine count. It measures **dollars
per cycle** on every machine it rents, rents the Vast offers with the best predicted value while
the projected total fits the budget, releases poor value when it does not, and stops renting when
a new machine could no longer pay back its boot. The aim is the earliest finish of the fixed task
set without ever exceeding `--budget`. The decisions are made by `lab.fleet.decide` (pure, no
IO), from rates and projections in `lab.fleet.predict`.

Every money rule of a fixed fleet still holds: slices come only from the uncommitted budget, a
machine's deadline follows its billed price, never-ready boxes live only to their boot window,
and the hard cap stops everything. Optimise mode changes only *what* is rented, which machine
takes which task, adds three kinds of release (worst value, the upgrade at the cap, and an idle
machine whose every pending task is held for a faster one), and adds backup attempts at the end
of the run.

### How it measures

- **A machine's rate** is *measured* once it has a verified task: its verified cycles divided by
  the seconds from its first ready status to the end of its latest verified task. Per-task
  start-up, waits for a task and failed attempts count against it. Boot does not.
- Before that, the worker's **in-task rate** is used. This is the `--cycles-metric` value between
  its first and latest points inside the running task, so it is *provisional*: it leaves out
  start-up and reads high. It is therefore planned at **0.8x** its reading, in ranking and in
  the projection alike, until the first verified task replaces it. An entrypoint that never
  logs the metric is measured only by finished tasks. A point is timed by its `wall_time`
  (`lab.experiment.log_metric` writes one). A line without one is dated by the worker's read,
  every 15 s, and only the latest line of a read is the value at that moment. So the first
  point is the latest line of the first read: dating the earliest line at the read made a
  task's first readings up to 1.6x high in Task 9. When the log interval does not divide those
  15 s, the latest line can be older than its read by up to one log interval, so an undated rate
  can be off by up to about ±(log interval / time since the first read); lines with `wall_time`
  avoid this.
- **A GPU model's rate** is the median over this run's machines of that model, ended machines
  included. Measured machines count; provisional ones count only while none is measured.
- **An offer's prediction** is its own hourly price divided by its model's rate. A model no
  machine of the run has measured predicts **nothing** (`unmeasured`). Vast's DLPerf and the
  modmult kernel race (`research/18-vast-fleet/kernel-race.md`) measure other work, so they are
  not used as priors. The run measures by exploring instead. Earlier runs of the *same*
  workload do steer which models it explores first, and nothing else (see
  [Priors from earlier runs](#priors-from-earlier-runs)).
- `$ per cycle` of a machine *as realised* (`machine_usd_per_cycle`) is its whole rental (boot,
  idle and, once ended, the billing tail) over its verified cycles. Plans use the *forward*
  figure (price over rate) instead, because the sunk boot is already in `spent`.

### How it decides (each tick with tasks pending)

**Which offers it weighs.** The loop searches Vast at most every 2 minutes. Ordered by price, the
300 cheapest single-GPU rows can be two or three popular cheap models, which would starve the
spread and exploration of everything dearer. So in optimise mode the search goes on in price
bands: each further query (2 s apart, at most 8 in all) asks for the 300 cheapest rows at or above
a floor. The floor is the dearest row seen so far, or twice the previous floor if that is higher
(twice the cheapest price, for the first), so it at least doubles each time. The search stops at
the first band that returns fewer than 300 rows, because that band held everything above its
floor. A band that fails ends the search with what was already seen; only a failing first query
means "no offers this tick". No band starts more than 20 s after the first. A dense run of rows
between bands (more offers of models already seen) is skipped rather than paged through. A fixed
fleet makes the one query, as before. The loop's log has one `offer search:` line per search:
each band's rows, distinct models and price range (plus how many rows Vast served below the
band's floor, if any), why it stopped, and how many offers of how many models passed the filters.

A tick decides on the offers it already holds and refreshes them **after** its destroys,
extends and assignments, for the next tick, so a search never delays a destroy. Only a tick with
no live machine searches first. With machines live, the tick right after a loop restart or a
failed search therefore rents nothing, and the one after it can.

1. **Opening spread.** With nothing rented yet, it rents one machine of each of
   `explore_models` GPU models (only `--accelerators` models if given), chosen to **span the
   price range** of the offers, the best-priced offer of each:
   - **The cheapest model per hour, always.** It is rented at any budget the run can afford at
     all. This is the baseline's own choice, so it is a **normal rent**: not exploration, never
     counted in `explore_usd`. Its reason starts with `baseline`.
   - The most expensive model whose first slice fits the per-model share,
     `explore_frac x budget / (explore_models + 2)`.
   - The rest are the models nearest to prices evenly spaced between those two.
   - **With priors** for this workload, up to `explore_models - 2` of those slots go first to
     the models earlier runs measured as the best value (see
     [Priors from earlier runs](#priors-from-earlier-runs)); the price rule fills the rest
     from the models no prior names.

   The members other than the cheapest are exploration. They use at most
   `(explore_models - 1) / (explore_models + 2)` of the exploration allowance, which leaves
   room for two more models, and they commit at most `budget x (1 - reserve_frac)`. On a small
   budget few or none of them fit the share, roughly below `34 x` a model's hourly price with
   the default slice and boot window. The run then opens with the cheapest model alone.

   **Warm start.** Besides the spread, the cheapest model is rented up to
   `open_n = min(max_machines // 2, floor(0.25 x budget / its first slice))` machines in all,
   the spread's one counted, cheapest offer first. Its first slice is the best offer's price
   x 1.10 (R39) over the first slice's length (slice or boot window, plus the billing tail:
   1860 s by default). An optimise run therefore never opens slower than the fixed fleet it is
   compared with. These are normal rents (`warm start: ...`), not exploration. The warm start
   skips per-model price outliers (the price guard below), as every optimise path does: on a
   small budget it used to take the cheapest model's offers in price order into one at 12x
   the model's usual price.
2. **Rent by the binding constraint.** Offers of measured models are rented only while all of
   these hold:
   - the projected total **with** the offer (its boot included, rule 3) is at most
     `budget x (1 - reserve_frac)`;
   - the remaining work at the planned fleet's rate takes longer than **twice the median boot**
     (near the end a new machine cannot pay back its boot);
   - fewer than `--max-machines` machines are live, and no more are rented than there are
     pending tasks that booting machines will not take.

   Which offers go first depends on what limits the fleet this tick. It fills the open slots
   best predicted `$/cycle` first:
   - If the **money** runs out before the slots, the tick is **budget-bound**: it ranks by
     predicted `$/cycle`, which buys the most cycles per dollar. An offer within 10% of the
     best `$/cycle` that is faster goes first.
   - If the **slots** run out first with headroom left (`--max-machines`, or no more tasks to
     add machines for), the tick is **cap-bound**: it ranks by predicted speed. One more cheap
     machine cannot be added, so a faster one finishes sooner. Each offer must still fit.

   **The value ceiling (cap-bound only).** Ranking by speed alone has no upper limit on price:
   in Task 13-live's run 2 three offers of one model (a GTX 1660 S) were rented at $0.064,
   $0.175 and $1.478/h, the last at 23x the first's `$/cycle`. So in a cap-bound tick an offer
   is ranked only if its predicted `$/cycle` is at most **3x** (`CAP_VALUE_MULT`) the planned
   fleet's: the billed $/h of the machines in the plan that have a rate, summed, over their
   cycles/s, summed (an unseen price at the offer x 1.10, R39, as the plan counts it). While no
   machine in the plan has a rate, the reference is the best predicted `$/cycle` among the
   tick's offers. A slot may stay empty rather than take an offer over the ceiling. When the
   ceiling keeps out an offer the ranking would have rented, the tick logs one `skip` naming
   it (`cap_value_*` numbers below), and every cap-bound rent carries the reference and the
   multiple it was checked against. The diversify rule below applies as before, to the offers
   within the ceiling. The ceiling does not apply budget-bound (that ranking is by `$/cycle`
   already), nor to the opening spread, the warm start, exploration or the never-stalled rent.
   On the simulated markets 3x never binds without price outliers (2x, 3x and 4x all leave
   the 40 clean markets exactly as with no ceiling); with outliers, it brings the cap-bound
   markets' median bill back to the clean markets' own.

   **The per-model price guard (every optimise path).** An offer priced over **3x**
   (`MODEL_PRICE_MULT`) its model's reference price is not eligible at all. The reference is
   the lowest `dph_total` among that model's offers in the tick's listing that this run may
   rent (not refused by Vast, not already rented by it, not on a host it rented) and this
   run's **live** machines of the model, at the offer price they were rented at. So while the
   cheap machines run, an outlier left alone in the listing is still out. An ended machine
   anchors nothing, and neither does an offer the run cannot rent (a refused offer Vast keeps
   listing, or an ended rental's host listed again at its old price): the cheapest offer of a
   model the run may rent always passes its own guard, so the guard alone never leaves a run
   with nothing to rent, even one allowed a single model whose market has moved up. What that
   gives up is an outlier rented after its model's cheap machines have ended; the value
   ceiling still bounds that cap-bound, and the `$/cycle` order budget-bound. It applies where
   the eligible offers are built, so the opening spread, the warm start, both regimes, the
   upgrade, held tasks' rents, exploration and the never-stalled rent all inherit it; fixed
   mode has no such guard. It composes with the value ceiling: the ceiling bounds an offer's `$/cycle` against
   the fleet's, the guard its price against its own model's (in run 2 the guard alone keeps
   the $1.478 offer out, at 23x, and the $0.175 one, at 2.7x, stays eligible). When it keeps
   offers out of a path that weighed them, the tick logs one `skip` (`model_price_*` numbers
   below). On the 40 simulated markets with outliers it rents none of them, and every market
   runs exactly as its clean market does.

   **Diversify until there is evidence.** While fewer than two models have a verified rate and
   a machine of the opening is still inside its boot window, no model takes more than half of
   the free slots. The free slots are those free now plus those rented since the opening, so
   the half holds across ticks rather than halving again each tick. The rest wait for a second
   model's evidence. The rule lapses as soon as the opening's machines are ready or dead, so it
   lasts at most one boot window.
3. **Dead launches are priced.** An addition costs its median boot plus `p / (1 - p)` boot
   windows, at its price. The **median boot** (here and in rules 2, 6 and 7) is over the boots
   that finished, raised by the machines still booting for longer than that median: such a
   machine has booted for at least its age, so it joins the sample at its age (a machine
   still booting for less says nothing yet and is left out, so the estimate never drops below
   the finished boots' median). In Task 13-live's run 2 the finished boots read 90 s while
   five machines had been booting for 8-14 minutes; two of them then took 1,140 s and 630 s. A dead launch bills its whole boot window: the boot allowance plus
   the destroy lead, 1260 s by default. Here `p` is the model's dead-launch rate in this run:
   `(dead + 2 x 0.42) / (launches + 2)`. `0.42` is the measured Vast rate (240 of 571 launches,
   2026-09). A launch counts as dead if it never sent a ready status within the boot
   allowance. A model whose launches keep dying gets an ever larger boot cost, and stops being
   chosen once that cost no longer fits. At equal rank, the model whose launches live goes
   first.
4. **Exploration.** One model at a time is explored, cheapest per hour first (models with a
   prior first, by prior value: see below), and only a model no machine in the fleet runs. A new one starts only when no machine rented to measure a model
   is still without a rate; the cheapest model's rent is not one of those. It is rented only
   while the first slices of all exploration rentals, the spread's included, stay within
   `explore_frac x budget`, and only if the projection still fits with its whole slice counted
   as spent.
5. **Release worst value.** When the projected total exceeds the **budget**, machines are dropped
   from the plan worst forward `$/cycle` first, for as long as each drop lowers the projection
   and until it fits. The last **ready** machine with a rate is never dropped (a booting one is
   rated through its model, but works only once it is ready and may be a dead launch).
   - An **idle** machine is released at once, so no task is lost.
   - A **busy** machine is never interrupted. It keeps its current task (the plan counts that
     task at its rate) and nothing marks it: at the first tick it is idle the rule is applied
     afresh. If the projection still exceeds the budget and it is still the worst it is released
     then; otherwise (the projection now fits, or another machine is now worse) it is handed the
     next task like any other. A nearly finished task is therefore never thrown away.
6. **Upgrade at the cap.** At `--max-machines` with headroom, the slowest **idle** measured
   machine is released for an offer predicted at least **1.5x** faster when all of these hold:
   - the projection with the swap fits `budget x (1 - reserve_frac)`;
   - the work left takes longer than twice the median boot plus one task on the offer;
   - more tasks are pending than the other idle machines will take, so one is left for the
     offer;
   - nothing in the fleet is booting, so only one swap is ever in flight.

   A busy machine is never interrupted and never weighed: it is weighed at its next idle
   moment, which a hand-off tick catches as well as a scheduled one. (Before Task 13 the
   slowest machine of the whole fleet was weighed, so a busy slow machine blocked the swap of
   an idle one that was only a little faster.) The offer is rented once the released machine
   is gone and its slot frees, so `--max-machines` is never exceeded. The swap is never to an
   offer over the value ceiling (rule 2, the reference taken before the swap): the next
   fastest offer that qualifies is weighed instead, and the ones passed over are logged in
   one `skip` (on a hand-off tick too).
7. **Hand-out by predicted end.** An idle machine with no rate at all takes a pending task
   first: it must be measured. The other pending tasks are handed out in spec order by a short
   simulation. Each goes to the machine predicted to **end** it first, counting a busy machine
   from the predicted end of the attempt it runs, and never to a machine the task failed or was
   lost on while another can take it. So near the end a slow idle machine does not start a
   task that a fast machine, busy for a few more seconds, would end long before it. A busy
   machine whose attempt has run past its predicted end is slower than its rate says, by an
   unknown amount, so no task is ever held for it: the run never waits on a straggler. Nor is
   a task held for a busy machine whose **paid life** (its deadline less the destroy lead,
   counting this tick's extend if it gets one) ends before it would end the task -- unless the
   extend that would cover it, priced at its dph, fits the projection's **headroom**:
   `budget x (1 - reserve_frac)` less the projected total, the figure rents and backups are
   gated on, less what this tick's other holds and backups already counted on it. Raw unspent
   budget never counts, since the plan needs it. Such a machine must also have more than two
   ticks of paid life left past its destroy lead: money a release frees reaches its extend two
   ticks later at the soonest (the release, then its destroy confirmed). Without all that, a
   machine the budget cannot extend is destroyed first, and the idle machine released for it
   would have been released for nothing. Rents share that headroom with the holds: the rent
   rules are not told what a hold counted. A task queued behind the fleet's other tasks counts
   as held too, so reserving those extends from rents starved mid-run rents (measured: a later
   median finish, and one market 40% slower).
   - A task whose best machine is busy is **held** for it only when that machine ends it sooner
     than the best idle one by the **hold margin**, `max(0.25 x the idle machine's task time,
     2 x tick)` (60 s by default). Otherwise the idle machine takes it, and its assign reason
     says by how much the other would have been sooner.
   - An idle machine left with every pending task held is **released**. Its reason names the
     held tasks, the machine each waits for and when it would end them, against its own end
     and the margin. The last ready machine with a rate is never released this way, and
     neither is one whose release would leave a held task with no machine.
   - Held tasks still count as pending for the rent rules (rule 2). But a rent with a predicted
     rate is kept only if a machine of that rate, ready after the median boot, would itself
     take a held task by the same margin (one task per rent, latest-ending first). Otherwise it
     would boot, find its task held for a faster machine, and be released at once. Rents with
     no predicted rate (the spread, exploration) keep their own rules, but only up to the first
     rent that is not kept: the kept rents are a prefix of the list, so every rent after that
     one is dropped too, one with no predicted rate included. (Each rent records the money
     committed with it and the ones before it; a prefix keeps that true.)
8. **Tail: backups.** With nothing pending, a task still running may get a **backup**
   attempt on another machine. The attempts in flight are weighed latest predicted end first;
   an attempt already past its predicted end comes first of all, since its end is unknown.
   Each backup goes to the machine predicted to **end** it first, as rule 7 places a task:
   an idle machine with a rate from now, a busy one from the predicted end of what it runs.
   A machine qualifies if it would end the task sooner than the running attempt by the hold
   margin of its own task time; for an attempt past due, whose end is unknown but whose
   machine's predicted task time is known, only a machine whose own task time is below it
   qualifies. A busy machine also needs the paid life to do it (as for a held task, rule 7)
   and a backup cost that would fit (below).
   - **It starts now only on an idle machine** -- and not when a busy machine would end it
     sooner than the best idle one by the hold margin, `max(0.25 x the idle machine's task
     time, 2 x tick)`. Then no backup starts this tick and nothing is reserved for it: the
     next tick decides again, and the busy machine takes it once it is idle. The idle machine
     is released, and its reason says which backup it gave way to and to which machine, with
     both predicted ends and the margin. (Task 13-live, s31: a backup went to the first idle
     machine that qualified, a 1660 S, 40 s before a faster machine went idle.) A busy machine
     sooner by less than the margin is named in the backup's reason.
   - Each task gets at most one backup in its life, never on a machine it failed or was lost
     on, never a third attempt in flight, and only within `max_attempts`. Its assign reason
     starts `backup of <task> attempt <n> on <machine>`, and its numbers carry both predicted
     ends (or, for one past due, how late it is).
   - **A backup is money-gated.** It costs its machine for its own task time plus the billing
     tail, and is granted only while the projected total with that cost (and any other backup
     granted the same tick) stays within `budget x (1 - reserve_frac)`, the limit every rent is
     held to. If the best idle machine is refused for money, the next idle one is weighed. An
     idle machine that starts no backup is released, and if it was refused one for money its
     reason names the backup and the projected total it would have reached.
   - **Backups are extended last.** Extends share one running total of uncommitted money. A
     machine running a backup is extended after every other machine, so a backup can never take
     the extend money of an attempt the run depends on. That holds only while another attempt
     of its task is in flight: once that one has ended without verifying, the backup is the
     attempt the run depends on, and is extended in key order like any other.
   - The measured rate (verified cycles over the time since ready) leaves out time spent on an
     attempt that was later superseded: that time measures nothing about the machine's speed.
     The cost: if the attempt lost because its machine had slowed down, the slowdown is left
     out too, so a straggler can keep reading as fast as it was before.
   - The first attempt to verify wins. Every other attempt of that task still running is
     **superseded**: it ends now, with no strike, no failure, no rate sample and no verified
     cycles. Its machine is idle at once and takes the next decision like any idle machine
     (often a release, at the end of a run). The loop logs it once as a `skip` decision naming
     the attempt that won.
   - A superseded attempt's result, if its worker still uploads one, is never read: the loop
     reads only attempts still running. The worker drops the attempt as soon as it reads an
     assignment that no longer names it.
   - A wrong or failed first result leaves the backup running, as any other attempt.
   - Neither a superseded attempt nor a backup that did not verify counts towards
     `max_attempts`, so a backup can never push a task to failed. A task whose backup failed
     can therefore run to attempt `max_attempts + 1`; its assign reason says so.
9. **Never stalled.** With no working machine and tasks pending, one machine is rented whatever
   the projection says: the best predicted value, else the cheapest offer (a normal rent, like
   the cheapest model in the spread). Like a fixed fleet, the run works until the budget itself
   stops it, rather than waiting at $0.

**The projection.** With `W` cycles left and working machines at prices `p_i` ($/s) and rates
`r_i`, each machine does its share `W r_i / R` (where `R = sum r_i`) at `p_i / r_i`. So:

```
projected total = spent + W x (sum p_i) / R      # the work, at each machine's forward $/cycle
                + sum p_i x billing tail         # every machine pays its tail when it ends
                + slice left of machines with no rate yet   # taken as spent, doing no work
                + lead + tail of machines on their way out
                + boot of the offer being added  # (median boot + p/(1-p) x boot window) x price
remaining work time = W / R
```

The reserve (`budget x reserve_frac`) sits between renting (`<= budget x (1 - reserve)`) and
releasing (`> budget`). That band stops the fleet flapping between rent and release.

`manifest.fleet.projected_total_usd` carries this projection as of each tick, before that tick's
decisions (`lab.fleet.decide.projected_total`). It is unset while no machine has a rate, and once
every task is settled and every machine has ended it equals what was spent. A fixed fleet leaves
it unset.

### Priors from earlier runs

The opening spread picks models by price position and exploration takes the cheapest
unmeasured model first, so with no measurement a run can spend its life on a mediocre card
while a better one is listed. That happened in pair 3 of the evaluation
(`research/18-vast-fleet/eval/pair-3/notes.md`): no RTX 4080-class card entered the spread,
and the fleet ran on RTX PRO 4000s at 0.46 Gmodmult/s. RTX 4080S offers were listed from
$0.170/h 2.5 min after the run, and pairs 1-2 had measured the RTX 4080 and 4080S at 0.70 and
0.71 Gmodmult/s on the same workload. An earlier run of the same workload is a real measurement
of that work, so the lab remembers it.

- **What is remembered.** When a run ends through its loop (either mode, any end status), the
  loop appends one line to a user-global memo. A run whose loop died, so the backend finalised
  it, is not recorded; the backfill below can add it. Per GPU model, the line holds the median
  *measured* cycles/s of the run's machines (verified tasks only; in-task rates read high and
  are never kept) and how many machines that is. Lines are keyed by a **workload key**, a hash
  of the spec's `project`, `command`, `uv_project`, `cycles_metric` and `image`; tasks, seeds,
  budget and mode are not in it. A run is recorded once. No prices, hosts or secrets are stored.
- **Where.** `~/.lab/fleet/rates.jsonl`, or the file `LAB_FLEET_PRIORS_FILE` names.
  `LAB_FLEET_PRIORS=0` turns it off both ways: nothing is read or written.
- **What is read.** At its start an optimise run reads the lines for its workload key from the
  last 30 days and, for each model, takes the median over the newest 5 runs **that measured
  that model**. The cap is per model, so a few fixed fleets, each measuring one model, never
  push another model's measurements out. The loop logs one line: the models with their rates
  (`Gmodmult/s` when the cycles metric is modmults) and run counts, or `no priors for this
  workload`.
- **What it influences.** Only *which models are tried first*. In the opening, after the
  cheapest model's baseline rent, up to `explore_models - 2` slots go to models with a prior,
  best prior `$/cycle` first (the model's best offer's price over its prior rate), each still
  under the spread's share and limit (one that does not fit is skipped). At least one slot is
  left to the price spread, which picks by price position among the models **no prior names**,
  so one of them is tried whenever one fits the share; a model with a prior that did not get a
  prior slot is not tried in its place. Only when every model that fits has a prior does the
  spread fall back to the models not yet picked. In-run exploration takes models with a prior
  first, by the same value, then the rest cheapest per hour. Their reasons say `(prior)` and
  give the prior's rate and run count.
- **What it does not influence.** Everything else. A model chosen by a prior is still
  unmeasured in this run: it is rented as exploration, inside the allowance, and ranked by its
  own measured rate from then on. Money, projections, the regime rankings, the value ceiling,
  the price guard, releases, upgrades, holds, backups, the hand-out and fixed mode never read a
  prior, so a stale one costs at most one exploration slot. With no prior for the workload,
  every decision is what it was before.
- **Advisory.** Like the lab's other memos, a missing, unreadable or corrupt file reads as "no
  priors" and a failed write is logged and ignored. It never changes how a run ends.
- **Seeding it.** `python -m lab.fleet.priors backfill RUN_DIR [RUN_DIR ...]` records finished
  runs from their `fleet_spec.json` and `fleet_state.json` (a run already recorded is skipped).
  It prints one JSON object (per directory: recorded or skipped, and why) and exits 0 even when
  some are skipped. It is not a `lab` command.

### Knobs

| Knob | Default | Where | Meaning |
|------|---------|-------|---------|
| `--max-machines N` | 20 | flag | Most machines live at once (a safety ceiling). |
| `explore_models` | 4 | `fleet_spec.json` | Models in the opening spread. |
| `explore_frac` | 0.10 | `fleet_spec.json` | Exploration allowance: first slices of exploration rentals, as a fraction of the budget. |
| `reserve_frac` | 0.10 | `fleet_spec.json` | Budget fraction never planned for; renting stops at `budget x (1 - reserve_frac)`. |

`explore_models`, `explore_frac` and `reserve_frac` are spec fields with these defaults. v1 has
no flags for them.

### What the decision log shows

Every optimise `rent` and `release` in `fleet_decisions.jsonl` carries a reason in words and
the figures it used in `numbers`, and so do a backup `assign`, a supersede `skip`, a value
ceiling `skip` and every `destroy`. Unknown figures are left out, never written as 0. `fleet_eval` reads a key
containing `eta`, `finish`, `remaining_time` or `remaining_work_time` as a predicted finish and
one containing `projected_total` as the projection, so the tail's keys (Task 13) avoid those
words: their predicted ends are `..._end_s`.

| Key | On | Meaning |
|-----|----|---------|
| `regime_code` | rent, release | `0` budget-bound, `1` cap-bound; the reason says it in words. Before anything is measured there is no headroom to show, so it reads `0`. A worst-value release is always `0`, an upgrade always `1`. |
| `predicted_usd_per_cycle`, `predicted_cps` | rent | The offer's prediction. Absent when its model is unmeasured. |
| `basis_code` | rent, release | `2` measured, `1` provisional, `0` unmeasured. |
| `prediction_n` | rent | How many machines the model's median is of. |
| `projected_total_usd` | rent, release | The projection *with* the rent / *without* the released machine. This is the one key `scripts/fleet_eval.py` reads as the run's projection. |
| `projection_before_usd` | rent, release | The projection before the decision. |
| `remaining_work_time_s` | rent, release | `W / R` after the decision. `fleet_eval` reads it as the predicted finish. |
| `budget_usd` | rent, release | The budget. |
| `limit_usd` | rent | `budget x (1 - reserve_frac)`. |
| `remaining_cycles` | rent, release | Cycles of tasks not yet verified or failed. |
| `slice_usd`, `dph`, `committed_usd` | rent | Its slice, price, and what is committed with it. |
| `boot_usd`, `median_boot_s`, `p_dead` | rent, upgrade | The boot cost added to the projection (median boot plus `p/(1-p)` boot windows, at its price), the boot time it assumes, and the model's dead-launch rate. |
| `spread_share_usd`, `spread_cap_usd` | spread rent | The per-model share, and the most the spread may use. |
| `warm_start_n` | warm-start rent | `open_n`: how many machines of the cheapest model the opening rents in all. |
| `diversify_half_slots` | rent | While the diversify rule holds: the most free slots one model may take. |
| `released_cps`, `candidate_cps`, `speedup`, `candidate_offer_id`, `candidate_dph`, `candidate_task_s`, `candidate_usd_per_cycle`, `work_time_before_s` | upgrade | The swap: the released machine's measured rate, the offer it makes room for (and its predicted `$/cycle`, Task 14), and the work time it was weighed against. |
| `explore_usd`, `explore_cap_usd` | rent | Exploration spend so far (with this rent) and the allowance. |
| `prior_cps`, `prior_runs` | exploration rent | Only on a model chosen by a prior: its rate on this workload in earlier runs (cycles/s, the median over `prior_runs` runs). The run's own figures (`basis_code` 0, no `predicted_*`) are unchanged: the model is still unmeasured in this run. |
| `usd_per_cycle`, `cps`, `whole_usd_per_cycle` | release | The released machine's forward and realised `$/cycle` and its rate. |
| `held_tasks`, `held_end_s`, `own_end_s`, `hold_margin_s` | held release | How many pending tasks are held for faster machines, when (seconds from now) the first of them would end on the machine it waits for, when the released machine would end it, and the hold margin. |
| `held_extend_usd`, `headroom_usd` | held release | Only when a hold counted on a target's extend: what those extends take (each target's shortfall in paid life, at its price), and the projection's headroom they were counted against. |
| `attempt` | assign, skip | The attempt number. |
| `backup`, `backup_end_s`, `running_end_s`, `hold_margin_s`, `overdue_s` | backup assign | `1` on a backup; when (seconds from now) the backup is predicted to end the task, when the attempt it backs up is, and the margin between them it had to beat. For an attempt past its predicted end, `running_end_s` is left out (unknown) and `overdue_s` says how far past it is. |
| `closer_end_s` | backup assign | Only when a busy machine would end the task sooner than the backup's machine, but by less than the hold margin: when (seconds from now) it would. |
| `backup_wait_end_s`, `own_end_s`, `hold_margin_s`, `running_end_s`, `overdue_s` | release | An idle machine that gave way to a busy one for a backup: when the busy one would end the task, when this one would, the margin, and when the attempt in flight would end (or how far past due it is). |
| `cap_value_ref_upc`, `cap_value_mult` | cap-bound rent, upgrade, skip | The value ceiling: the reference `$/cycle` (the planned fleet's, or the best candidate's) and the multiple; an offer is within the ceiling when its `predicted_usd_per_cycle` (an upgrade's `candidate_usd_per_cycle`) is at most their product. |
| `model_price_skipped`, `model_price_mult`, `model_price_skipped_ratio` | skip | The per-model price guard (optimise): how many offers it kept out of a path that weighed them this tick, the multiple, and the highest price-to-reference ratio among them. At most one such line a tick; its reason names the offers, their prices and references. |
| `http_status` | rent | A create that failed with an HTTP status: 429 leaves the offer eligible, any other 4xx keeps it out for the run. |
| `cap_value_skipped`, `cap_value_skipped_upc` | skip | How many offers the value ceiling kept out this tick that the cap-bound ranking (or an upgrade) would have taken, and the cheapest one's predicted `$/cycle`. At most one such line a tick, after the rents; its reason names the offers. |
| `backup_usd`, `projection_with_backup_usd`, `limit_usd` | backup assign | What the backup costs (its machine for its task time, plus the billing tail), the projected total with it (and any backup granted before it that tick), and the limit that total had to stay within, `budget x (1 - reserve_frac)`. |
| `superseded` | skip | `1` on the line that logs an attempt superseded by another attempt of its task that verified first. Logged once per attempt. |
| `dead_launch` | destroy | `1` when the destroy strikes a machine that never became ready (a dead launch), else `0`. `fleet_eval` counts dead launches by this key, never by the reason's words. |

A decision made on a hand-off tick (see [Between ticks: hand-off](#between-ticks-hand-off))
carries `"tick": "handoff"`. Lines from scheduled ticks have no `tick` key. A hand-off tick only
ever logs `assign`, `extend`, `release` and `skip` (a supersede, or an upgrade's `skip` from
the value ceiling or the price guard; a rent's is left to the scheduled tick, which rents).

Reasons that start with `opening spread` or name an `unmeasured` model are the exploration
rents. `fleet_eval` counts them by those words, so a value rent never uses them, and neither do
the normal rents of the cheapest model (`baseline: ...`, `warm start: ...`, and the
never-stalled rent).

## Live tasks (`--referee`)

A static fleet task gets its inputs at start and reports at its end. A **live** run adds two paths
while tasks run: messages **up** from a task to a *referee* function on the laptop, and a shared
value **down** from the referee to every running task. What a message means is the experiment's:
the referee is a function it supplies, the way a run supplies a verifier. Without `--referee`
nothing here exists: no extra R2 calls, no live files, decisions byte-identical to a static run's
(pinned by a test), and tasks see neither env var.

    lab sweep -c "python experiments/powchain/powchain.py" --embarrassingly-parallel ... \
        --verifier experiments/powchain/verify.py:check \
        --referee experiments/powchain/referee.py:referee [--live-poll-s 2]

The referee file is loaded on the laptop like `--verifier` (by path and function name, from the
**working tree the loop runs in**, read once at the loop's start: do not edit it during a run. The
state records its sha256 and a restarted loop whose file differs refuses, naming the file; a state
from before this check records none and is accepted) and must import with the **standard library only**: it runs in the lab's own
process, not in the experiment's uv environment. It is the experiment's code on your machine, the
same trust as a verifier. Run-level constants reach it as `params`: every **single-valued grid
key** (one value across the whole grid; values are strings as written), so the task and the
referee read one source.

### The referee contract

    def referee(state: dict | None, messages: list[dict], params: dict[str, str]) -> dict

Called once at start with `state=None, messages=[]` (return the initial state), then once per
batch of new messages, in arrival order, with the state it returned last. A message is
`{"task_id", "attempt", "machine", "seq", "received_at", "payload"}`; `payload` is the JSON object
the task wrote. **`(task_id, attempt, seq)` is not unique:** a worker that restarts before its
result is delivered runs the attempt again from seq 1, so a later message can carry the same
`(task_id, attempt, seq)` with a different payload (each message still comes once). Never
deduplicate on that key alone; deduplicate on what a message claims, as powchain does on
`(e, b, i, j)`. Return exactly these keys:

| key | meaning |
|---|---|
| `state` | the referee's whole state (JSON); kept on the laptop, never sent to machines |
| `public` | what tasks see. **Only a change to `public` makes a new version** (0, 1, 2, ...) and is published; a call that changes only `state` publishes nothing |
| `verdicts` | one JSON object per input message, for the log (accepted / stale / invalid ...) |
| `done`, `reason` | the goal is met: the run ends (below) |
| `summary` | a small JSON object shown in `lab status`'s `live` block |

It must be **pure and deterministic** (same inputs, same outputs, no state of its own): that is what
lets a restarted loop carry on and anyone replay the log. A referee that raises, returns a
malformed value, or takes longer than **10 s** is a local fault: no strike against any machine,
and the run stops, on the safe side. Messages are untrusted input: the referee checks every
claim itself.

### What a task does

- **Up: `LAB_LIVE_OUT`**: the task appends one JSON object per line to this file (in its
  `LAB_RUN_DIR`). Limits: **4 KB a line**, **1000 messages an attempt**; the worker drops the
  excess and counts it (the task is not killed). The worker checks the file at least once a second
  (at most half the poll interval) and uploads the attempt's outbox through a pre-signed PUT, once more
  at the end of the task, before the result. A message's identity is `(task_id, attempt, seq)`,
  `seq` = its line number, plus its payload; each goes to the referee **exactly once** across the
  run, restarts included. The payload is part of it because a worker that restarts before its
  result is delivered runs the attempt again from scratch and numbers its lines from 1 again: the
  re-run's lines under seqs already delivered are new messages (the referee may see a
  `(task_id, attempt, seq)` twice, with different payloads), counted as `rerun_messages` in
  `live/state.json` and logged by the loop; the same payload again is a re-read and never goes
  twice. The file also comes back in the result archive, so a message the outbox missed is
  delivered at the result.
- **Down: `LAB_LIVE_IN`**: a JSON file `{"version", "public", "published_at"}`, present before
  the task starts and atomically replaced whenever the worker sees a newer version (it polls a
  pre-signed GET every `--live-poll-s`). The task reads it between its own units of work; the
  recommendation is at most 1 s apart (powchain: between kernel launches of about 0.5 s).
- A task that finds neither variable is an ordinary task: powchain uses its initial value, so it also
  runs as a static task or a probe.

`--live-poll-s` (default 2, 1 to 60) sets the loop's outbox pass and the worker's state poll. The
loop reads every in-flight attempt's outbox each interval (skipping unchanged ones by ETag, 8
reads at once, or `LAB_FLEET_IO_WORKERS`), in a live-only pass beside the 5 s result poll (it runs on its own thread, every `--live-poll-s`, with its
own R2 client, so tick work such as offer searches, result checks and hand-offs never delays a referee call
or a publish); at about 0.4 s a read that holds up
to about 30 machines.

### Timing

A restarted loop's **first referee call** also pays the referee's one-time setup (powchain derives
p: 0.4-4.3 s) plus the whole backlog of the attempts in flight, all inside the 10 s call budget; a
timeout is fatal (the run stops `failed`). After a long loop outage with many machines the margin
is under about 2x.

Everything is put on **R2's clock** (the laptop and each worker keep their offset to R2's `Date`
header; one second resolution). Expected round trip, swap found to every machine working under
the new value: about 6-7 s typical, under 10 s at worst (file check up to 1 s, PUT about 1.5 s, loop
poll up to 2 s, referee, PUT about 1.5 s, worker poll up to 2 s, a launch up to 0.5 s). The figures
are measured and kept: `manifest.fleet.live` (`version`, `messages`, `dropped`, `done`, `summary`,
`up_s`, `down_s`, `pass_s`, each `{n, median_s, max_s}`) and `lab status`'s `live` block; per
sample in `live/log.jsonl`. **Down** = publish to the worker writing the version; **up** = the
worker reading a line to the referee's verdict. `scripts/powchain_report.py` turns a run's files
into tables.

### How a live run ends

- `done: true`: the run stops the way a cancel does (every live machine destroyed at once, the same
  teardown and confirmations), but ends **`succeeded`** with `end_reason`
  `goal reached: <reason>; k/n tasks verified, the rest not needed`. Unfinished tasks stay
  unverified and are neither failed nor retried; results arriving after `done` are not verified.
  Billing up to destruction counts as usual, inside the budget. `scripts/fleet_eval.py` reads this
  as a completed run.
- Every task verified but no `done` (the planned work ran out first): **`failed`**,
  `goal not reached: all n tasks verified; <the referee's summary>`.
- Budget and a referee fault end it as for a static run: `failed`, the fault named (a referee
  fault reads `referee fault: <cause>: k/n tasks verified`). A cancel ends it `cancelled`.
- `--live-poll-s` without `--referee` is refused (it only means something to a live run).
- A loop restart refuses when machines were rented but `runs/<run>/live/state.json` is missing
  (starting fresh would publish version 0 under workers holding a later one).

### Restart and trust

`runs/<run>/live/state.json` (keys `format`, `version`, `public`, `referee_state` (the referee's
whole state), `done`, `reason`, `summary`, `params`, `published_at`, `calls`, `messages`, `dropped`,
`tail`; rewritten atomically after every call) and `live/log.jsonl` (one `call` line per referee call: message ids, each payload's
`payload_sha256` and the payload itself (`payloads`, aligned with `ids`, each at most 4,096 bytes; a line
from an older lab lacks it and still reads), verdicts, version, read/received times; one `seen` line per batch of first sightings of a version) are
mirrored to R2 (the log as chunk objects `fleet/<run_id>/live/log/NNNNNN.jsonl`, read in key order,
only the open chunk rewritten, on scheduled ticks and at the end; the local file stays one
`live/log.jsonl`; R2's `referee.json` copy can lag up to about 5 min during a run and is exact at the
end). A restarted loop loads them, rebuilds the set of delivered messages from the log,
re-reads the outboxes and carries on; a crash between the two writes is repaired on load, and a
log written for other `params` is refused. Readers of `log.jsonl` must filter `kind == "call"`. A
live run whose loop is down simply stops swapping; machines keep working on the last value until
their dead-man ends them. The watcher needs no change, but a live run's spec carries a new field:
**upgrade the laptop and the watcher together**. Machines hold only pre-signed links: one GET for
the live state, one PUT for their own outbox; they cannot write the state or another attempt's
outbox.

## How a run ends

| `status` | `end_reason` (examples) |
|----------|-------------------------|
| `succeeded` | `all 600 tasks verified`: only when **every** task verified (a live run: also `goal reached: ...`, see [Live tasks](#live-tasks---referee)) |
| `failed` | `budget exhausted: 412/600 tasks verified (spent $40.0000 … reached the $40.00 budget)` |
| `failed` | `tasks failed: 598/600 tasks verified (all 600 tasks terminal: 598 verified, 2 failed)` |
| `failed` | `stopped to protect the budget: …` (committed money exceeded the cap) |
| `failed` | `fleet loop stopped by SIGTERM: 37/600 tasks verified` |
| `failed` | `no matching offers for 30m (…): 0/600 tasks verified` |
| `failed` | `verifier raised: ValueError: …: 37/600 tasks verified` |
| `failed` | `verifier returned NoneType, not a bool: 0/600 tasks verified` |
| `failed` | `fleet loop never started: could not record its pid (…)`: refused, nothing rented |
| `cancelled` | `cancelled by user: 37/600 tasks verified` |

A loop that refuses to start rents nothing. Its `end_reason` leads with the backend's
never-started marker, which the evaluation harness reads as "measured nothing". Refusal causes
include an unreadable spec, a pid that cannot be recorded, a verifier that cannot be loaded,
and clients that cannot be built. Another is an onstart script that cannot be built: the loop
builds the longest one the run can need before its first rent, and refuses one over its
12,000-byte budget (Vast's own limit is 16 KB, per its CLI docs). A loop restarted under a newer
lab refuses the state its earlier loop saved (`fleet_state.json belongs to a different spec`):
the state is tied to a digest of the spec as the lab that wrote it modelled it.

Every end goes through the same teardown. The loop destroys every rental of the run, then
re-reads the run's own listing (up to 5 rounds, 30 s apart, re-destroying whatever is still
listed). The spacing holds even after a signal, because Vast's listing lags a destroy. A machine
whose destroy reply was lost is closed by a second empty listing, with its billing tail counted,
so the final `spent_usd` and `machines_live` are right.
`teardown_status` is written **in the same manifest update** as the terminal status:

- `succeeded`: a readable listing showed none of the run's rentals.
- `failed`: Vast definitively refused a destroy. Check Vast, then `lab reconcile`.
- `unknown`: the outcome could not be read (a destroy timed out, or the listing was unreadable
  or still showed a rental after 5 rounds). The machine may be gone or may be billing; verify on
  Vast. `lab wait` exits 6.

`teardown_detail.via` is `fleet loop teardown` (or `fleet loop: nothing was rented`) when the
loop ended the run itself. If the loop process **dies**, the next `lab status`/`lab wait`/
`lab cancel` runs the backend's own anchored destroy round and finalizes `failed` /
`fleet loop died` with `via` `fleet destroy round (…)`. These markers are distinct on purpose:
the evaluation harness reads the backend's as "this run measured nothing". That round keeps the
loop's rule for an empty listing: it confirms nothing while the dead loop's `fleet_state.json`
holds a rental under 60 s old (a new instance may not be listed yet). A create whose outcome was
unknown needs a second empty listing in a later round (rounds are 30 s apart), and a state file
that cannot be read needs a second empty listing at least 60 s after the first. Until then the
run stays `running`.

**Stopping.** `lab cancel <run_id>` writes `runs/<run_id>/fleet_stop`. The loop honours it on its
next tick (30 s), and also before its first rent, so a cancel right after submit rents nothing.
It then tears down as above and ends `cancelled`. A manifest made terminal elsewhere also stops
the loop.

## Machines bound their own lives

The laptop is not the only safeguard. Each machine's worker arms a watchdog before anything else
and **deletes its own rental**:

- at its `deadline_at`, which the loop rewrites every tick (extended as slices are extended,
  shortened when the billed price is above the offer), even mid-task; and
- when the loop looks dead: the loop's heartbeat in the assignment is older than `deadman_s`
  (600 s) by the box's clock, *or* the box has not seen it advance for that long.

So a laptop that sleeps, loses its network or crashes stops paying within about 10 minutes, at
the cost of the run. **Keep the laptop awake for the run's duration** (`caffeinate`,
`systemd-inhibit`). **Keep its clock right, too:** the heartbeat and the deadline are the
laptop's times read by the box's clock, so a laptop clock more than about 10 minutes behind the
boxes' makes every box end itself at its first assignment (its dead-man reads the loop's
heartbeat as already stale). Check with `timedatectl` (NTP synchronized: yes).

The loop's clock is the wall time at start plus elapsed time (`CLOCK_BOOTTIME` on Linux, so a
suspend counts). A wall-clock jump (NTP, a manual change) is logged to the decision log and
stderr and moves no deadline. Every R2 call the loop makes is bounded (connect 10 s, read 30 s,
2 retries), so no single call hangs. One call can still take about 120 s, and a tick makes
several, so a slow or failing bucket can stretch a tick well past a machine's lease. A long R2
outage is covered by the workers' dead-man on the loop's heartbeat (above), at the cost of the
run. If the loop process itself crashes, the error is logged redacted to `fleet_loop.log`, and
the next `lab status`/`lab wait`/`lab cancel` cleans up as for a dead loop. Rentals are never
sent secrets: the create call's `env` is empty.
A machine gets pre-signed R2 URLs scoped to this run's keys, valid for `max_run_s + 1 h` and
capped at R2's 7-day maximum. A run therefore cannot outlive its URLs: every machine's deadline
is capped at its rent time plus `max_run_s` (default 7 days minus 1 hour).

## The run's own machines, and nothing else

The loop sees only instances labelled with **this run's** label (`VastFleet.instances_for_run`,
an anchored match). Other runs, other projects and anything else on the shared Vast account never
enter its state and are never destroyed by it. A listing that cannot be read whole (a failed page,
a repeated page token, the page cap) is an error, never a shorter list. In that case the loop
rents nothing that tick and destroys nothing on the listing's say-so. A rent whose outcome is
unknown (timeout, 5xx) keeps its slice committed and is **adopted** when the label sweep finds the
instance; only Vast's explicit refusal counts as "nothing was rented". An instance carrying this
run's label that no machine of the run holds is destroyed on sight.

`lab reconcile` protects a running fleet run's machines while its loop is alive. Once the loop is
dead they are this store's orphans, and `--apply` finalizes the run through the same anchored
destroy round.

## Files

Under `runs/<run_id>/`:

| File | What |
|------|------|
| `manifest.json` | `fleet` block: `loop_pid`, `tasks_total`/`tasks_verified`, `spent_usd`, `committed_usd`, `machines_live`, `stopped_reason`; in optimise mode also `projected_total_usd` |
| `fleet_spec.json` | The run's spec (tasks, budget, mode, timings) |
| `fleet_state.json` | `FleetState`: every machine and task attempt; the source of truth for money |
| `fleet_decisions.jsonl` | Every rent/assign/extend/release/destroy/stop with its reason (`lab logs`) and, in `numbers`, the figures it used (optimise mode: see [What the decision log shows](#what-the-decision-log-shows)); `"tick": "handoff"` on a hand-off tick's decisions |
| `fleet_loop.log` | The loop process's stderr, redacted: credentials such as the `api_key` vastai-sdk puts in its URLs, and pre-signed query strings |
| `fleet_stop` | The cancel marker |
| `live/state.json`, `live/log.jsonl` | A live run only: the referee's state and its call log ([Live tasks](#live-tasks---referee)) |
| `tasks/<task_id>/` | Verified outputs |

In R2, under `fleet/<run_id>/`: `spec.json`, `state.json`, `decisions.jsonl`, `bundle.tar.gz`,
`worker.py`, `machines/<mNN>/{assignment,status}.json` and
`results/<task_id>/<attempt>/result.{tar.gz,json}`.
