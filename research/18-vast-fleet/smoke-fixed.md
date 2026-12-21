# Task 7: live fixed-fleet smoke (`lab sweep --embarrassingly-parallel`)

Date: 2026-12-17. First paid run of the Vast fleet. Cap $4; budget passed to the run $3.
**Result: `succeeded`, 8/8 tasks verified, teardown `succeeded`, nothing of ours left on the
account, the other experiments' rentals untouched.** Vast billed **$0.038** for the run (gpu +
disk + bandwidth, settled: unchanged between the 20:31 and 20:41 UTC reads), against **$0.0396**
recorded by the lab. One paid smoke only. Two bugs found and fixed (one before the rent, one by
the run), and one open question for a ruling: the billing tail ran past its 5-minute reserve.

Evidence: `smoke-fixed-evidence.json` (the run's files projected to ids, labels, times and
amounts; the account listings; the offer search; Vast's own charges and contract times, read
three times). It holds no secrets and no pre-signed URLs (the builder refuses any URL-shaped text).

## What ran

```bash
uv run lab sweep --embarrassingly-parallel --budget 3 --accelerators "GTX 1080" --machines 2 \
  --seeds 0-7 --grid work=17179869184 --grid batch=65536 --grid backend=auto \
  --work-key work --cycles-metric modmults --uv-project experiments/modmult \
  --command "python experiments/modmult/modmult.py" \
  --verifier experiments/modmult/verify.py:check --yes
uv run lab wait 20261217-195340-e552d1 --timeout 90m      # one call; exit 0
```

- **Run id `20261217-195340-e552d1`**, code `92df69d` (clean tree; it includes the verifier fix
  below), lab 0.15.1. Image `vastai/base-image:cuda-12.8.1-auto` (default), disk 30 GB
  (default), no per-task timeout.
- Workload per the brief's controller additions: 8 tasks (seeds 0-7), each `work=2^34`
  modmults as 65,536 chains of x = 262,144 steps, `backend=auto`. The plan's `work=20000000`
  is not a multiple of the batch.
- Fixed grid values are single-valued `--grid` keys; they reach the task as `key=value`
  overrides, and the seed travels as `LAB_SEED`.

**Accelerator choice** (one read-only `VastFleet.search`, 19:53:12 UTC, the loop's own filters:
single GPU, reliability >= 0.95, disk >= 30 GB, `cuda_max_good >= 12.8`, bandwidth <= $0.02/GB
each way, dead-host memo applied; 300 offers returned, the call's limit):

| model | offers | cheapest $/h | next |
|---|---|---|---|
| GTX 1080 | 6 | 0.0483 | 0.0483 |
| GTX 1070 Ti | 2 | 0.0483 | 0.0483 |
| Titan Xp | 3 | 0.0483 | 0.0483 |
| GTX 1070 | 4 | 0.0550 | 0.0550 |
| RTX 3060 | 26 | 0.0656 | 0.0656 |

Three models tied at the cheapest price, all with >= 2 offers (all Pascal, sm_61, South Korea).
I took **GTX 1080 at $0.0483/h**, the tie with the most offers, so a dead launch has a spare.

## Per machine

| | m01 | m02 |
|---|---|---|
| Vast instance / host (`machine_id`) | 66478733 / 43213 | 66478746 / 45110 |
| GPU | GTX 1080 (sm_61, 20 SMs, driver 13.0) | same |
| offer `dph_total` / billed `dph_total` | $0.048333 / $0.048333 | $0.048333 / $0.048333 |
| Vast's split (charges API) | GPU $0.040/h + 30 GB disk $0.008/h | same |
| rented (loop) / contract `start_date` (Vast) | 19:53:48.4 / 19:53:54.6 | 19:53:48.4 / 19:53:57.4 |
| ready (first worker status seen by a loop tick) | 19:55:18, **boot <= 90 s** (<= 84 s from Vast's start) | 19:55:18, <= 90 s (<= 81 s) |
| tasks | s0, s2, s5, s7 | s1, s3, s4, s6 |
| kernel | **gpu-cgbn**, built on the box by the image's `nvcc 12.8.93` (`/usr/local/cuda/bin/nvcc`) in 2.2 s; autotuned TPI=8, block 64 | same, built in 2.6 s; TPI=8, block 64 |
| modmults/s, kernel-only | 7.52-7.62 x 10^7 | 8.16-8.21 x 10^7 |
| modmults/s, end to end (task's own metric) | 7.45-7.50 x 10^7 | 8.00-8.15 x 10^7 |
| task wall (assignment to result) | 244-251 s | 223-237 s |
| how it ended | the loop's stop destroy, 20:13:22.3 (`deleted_at`) | worker self-DELETE on `release`, 20:12:07.7 |
| life, Vast contract (`deleted_at - start_date`) | 1167.7 s | 1090.3 s |
| life, as the loop counts it (`ended_at - rented_at`) | 1209.1 s (+41 s) | 1140.0 s (+50 s) |

CGBN on Pascal had never been raced (the kernel race covered sm_75/86/89/120). It compiled with no
spills at any TPI. Every result passed both the task's own 16-chain self-check and the laptop's
`verify.check` (64 sampled chains against `pow`). `auto` never fell back to gpu-own. Same
model, same price, and still 8 % apart: the two hosts differ in clock or power limit.

Per work: kernel-only, a GTX 1080 at $0.0483/h costs **$0.170 per 10^12 modmults**, level with the
4090 in the race ($0.173). All in, the run cost $0.288 per 10^12 by the lab's figure and $0.276
by Vast's settled bill (gpu + disk + bandwidth). That is boot, idle gaps, the end of the run and
the billing tail on 0.137 x 10^12 modmults.

## Tasks verified: 8/8

| task | machine | attempt | assigned | result | wall s | outcome |
|---|---|---|---|---|---|---|
| 42c5b7e8-s0 | m01 | 1 | 19:55:18 | 19:59:30 | 251 | ok, verified |
| 42c5b7e8-s1 | m02 | 1 | 19:55:18 | 19:59:15 | 237 | ok, verified |
| 42c5b7e8-s2 | m01 | 1 | 19:59:48 | 20:03:53 | 245 | ok, verified |
| 42c5b7e8-s3 | m02 | 1 | 19:59:48 | 20:03:39 | 231 | ok, verified |
| 42c5b7e8-s4 | m02 | 1 | 20:03:48 | 20:07:31 | 223 | ok, verified |
| 42c5b7e8-s5 | m01 | 1 | 20:04:18 | 20:08:23 | 245 | ok, verified |
| 42c5b7e8-s6 | m02 | 1 | 20:07:48 | 20:11:34 | 226 | ok, verified |
| 42c5b7e8-s7 | m01 | 1 | 20:08:48 | 20:12:52 | 244 | ok, verified |

No retries, no wrong results, no strikes. Outputs (~60 KB a task) are in
`runs/20261217-195340-e552d1/tasks/<task_id>/`. End reason `all 8 tasks verified`; run wall
1,210 s (20 min 10 s).

The decision log (`lab logs`), complete, in order: 2 `rent` (each the cheapest eligible GTX 1080
offer, a slice of $0.0209 = 1,260 s + 300 s tail), 8 `assign`, 2 `extend` at 20:04:48 (each slice
had 600 s left with work to do: +$0.0161 = 1,200 s; committed $0.0741 of $3), `release` m02 at
20:11:48 (idle, nothing pending), `destroy` m02 at 20:12:18 (still listed, so destroyed by id:
"confirmed", which can only have been the 404 of an instance its worker had deleted 10 s
earlier: the contract's `deleted_at` is 20:12:07.7), `stop_all` at 20:13:18 (all 8 terminal), `destroy` m01 (confirmed). Every line is
explained by its reason text.

## Cost

| | m01 | m02 | total |
|---|---|---|---|
| lab: billed dph x loop life | $0.016233 | $0.015306 | $0.031539 |
| lab: + 5 min billing tail each | $0.004028 | $0.004028 | $0.008056 |
| **lab `spent_usd` (= `committed_usd`)** | $0.020261 | $0.019334 | **$0.039594** |
| Vast: dph x contract life | $0.015677 | $0.014638 | $0.030315 |
| Vast: billed hours, settled (gpu = disk) | 0.426 h | 0.303 h | |
| Vast: billing tail (billed - contract life) | **366 s** | **1 s** | |
| Vast: gpu + disk, from billed hours x $0.048/h | $0.020448 | $0.014544 | $0.034992 |
| Vast: bandwidth (0.3 GB down each at $0.003/GB) | $0.001 | $0.001 | $0.002 |
| **Vast: instance charge (its own rounded lines)** | $0.022 | $0.016 | **$0.038** |

**The billing tail, settled.** Vast's charges for m01 kept growing after the rental had left
every listing:

| read (UTC) | m01 billed h | m02 billed h |
|---|---|---|
| 20:18:02 | 0.390 | 0.303 |
| 20:31:09 | 0.426 | 0.303 |
| 20:41:19 | 0.426 (settled) | 0.303 |

m01 was deleted at 20:13:22 but billed until about 20:19:28: a tail of **366 s (6.1 min)** past
`deleted_at`. m02's tail is **1 s**, and its billed hours never moved. Add the spike's three
(64 s after a laptop destroy; 204 s and 256 s after a self-DELETE) and there are five samples: 1,
64, 204, 256 and 366 s. They show no consistent link to how the rental was ended.

**The billing-tail assumption** is the lab's: every machine's slice, and every ended machine's
spend, carries a fixed `billing_tail_s` = 300 s x billed dph (ruling R10, sized from the spike's
worst 4.3 min). **This run exceeded it once.** For m01 alone, Vast billed $0.020448 (gpu + disk)
against the $0.020261 the lab recorded, $0.0002 more. The recorded total still covered the bill,
for two reasons: the loop counts each life 41-50 s longer than Vast does, and m02 used none of
its reserved tail.
See finding 3.

- **The lab's recorded figure stayed above Vast's bill in total** ($0.0396 against $0.037 gpu +
  disk + bandwidth from the billed hours; Vast's own rounded lines sum to $0.038). It has two
  cushions. The loop counts each machine from just before its create call to the tick that
  confirms it gone from the listing, which adds 41-50 s over Vast's contract life. It also adds
  the fixed 5-minute tail.
- **Bandwidth is not in `spent_usd`, as designed.** Here it was 0.3 GB down per machine (the
  wheel downloads of `uv sync`: cupy and the NVIDIA wheels), $0.001 each. Uploads were $0. The
  $0.02/GB offer cap bounded it, as intended.
- Abort rule: the run never came near it. The lab's spend peaked at $0.0396 and the committed
  money at $0.0741, against $3.20. Nothing of ours was listed after the run. *But* the rule's
  instrument was broken: `lab status` showed no spend at all for a fleet run (fix 2 below).
  During the run, `manifest.fleet` and `lab list` carried the money.
- **T7 total: $0.038 Vast-billed** (GPU, disk and bandwidth), against a cap of $4. R2 requests
  are negligible. Money for the plan so far: about $1.22 before T7 (worst case $1.54), so about
  **$1.26** now (worst case $1.58).

## Teardown

- `teardown_status: "succeeded"`, `teardown_detail: {via: "fleet loop teardown", rounds: 0,
  outcomes: {}, remaining: []}`, written in the same manifest update as `succeeded`.
  `rounds: 0` means that the first re-list, 30 s after the stopping tick's destroys, was already
  empty, so no re-destroy round was needed.
- `lab wait` exited 0 with `teardown_leaks`, `teardown_unknown` and `teardown_unconfirmed` all
  empty.
- `instances_for_run`, read in the 20:14:19 account listing below: nothing labelled
  `lab-vast-fleet-20261217-195340-e552d1-m*`. Vast's contract records hold `deleted_at` for both
  rentals. At 20:31:44 a `show_instance` by id on both of our ids returned no instance (the SDK
  then fails on its own `None`).
- Each machine was ended exactly once by an end call that worked. m02's worker deleted its own
  rental 19 s after the `release`: it polls every 10 s, then sends the DELETE through the
  per-instance API. The laptop's by-id destroy 10 s later found it already gone. m01 was
  destroyed by the laptop at the stop. Its worker read the stop's `release` and wrote its final
  status to R2 at **20:13:34, by R2's own `LastModified`. That is 11.7 s after Vast's
  `deleted_at`**, so after a laptop destroy the container keeps running, with network, for at
  least ~12 s. This is a partial answer to the spike's open question (spike §5, *Billing tail*).

## Account listing, before and after (read-only; ids + labels only)

Before (19:53:00 UTC) and after (20:14:19 UTC), identical:

| id | label |
|---|---|
| 66245048 | lab-break-hashes-20261216-161551-f8f88d-3dd12990-head |
| 66245156 | lab-break-hashes-20261216-161639-e091ec-3dd12990-head |
| 66245271 | lab-break-hashes-20261216-161728-10cebd-3dd12990-head |
| 66245402 | lab-break-hashes-20261216-161816-568d3b-3dd12990-head |

Our two rentals (66478733 `lab-vast-fleet-20261217-195340-e552d1-m01`, 66478746 `…-m02`)
existed only between the two reads. Nothing else on the account was created, destroyed or
relabelled by this task, and nothing here acted on any instance not created by this run. The
loop's only destroys were by id, on its own two instances. No `lab reconcile --apply`, no SkyPilot
server action and no queue writes. Every Vast call this task made from its own scripts was
spaced at least 2 s apart. The loop spaces its own calls the same way.

## `loop_failure()` check

`scripts/fleet_eval.py` run on `runs/20261217-195340-e552d1`: `load_run` reports nothing missing
and no problems; **`loop_failure(rf)` returns `None`**: a healthy run does not read as VOID.
`via` is `fleet loop teardown`, not a dead-loop marker, and `end_reason` is `all 8 tasks
verified`. `conservative_spend(rf, 3.0)` returns $0.039594 ("max of fleet_state,
manifest.fleet.committed_usd, manifest.fleet.spent_usd"). `summarize_run` agrees with the tables
above:

- 8/8 verified, 0 wrong results;
- `kernels: {gpu-cgbn: 8}`, median task rate 0.0775 Gmodmult/s;
- median boot 90 s, no dead launches;
- `usd_per_gmodmult` $0.000288 (the lab's figure).

## Other measurements

- **Worker onstart: 3,231 characters** for m01, and 3,242 for the longest one this run could
  need (machine key `m9999`, deadline at the capped life). The budget is 3,500 and Vast's limit
  16 KB. The contract records do not carry the onstart, so these were rebuilt locally with the
  loop's own builder and real-length pre-signed URLs, and only the lengths were printed.
  **Headroom is 258 characters.** The three pre-signed URLs make up most of the script and grow
  with the R2 endpoint and bucket name. A longer endpoint could cross 3,500. The loop then
  refuses to start, so it fails safe at $0, but loudly.
- **Machine time spent on tasks: 84 %** (1,902 s of task wall in 2,258 s of contract life). The
  rest is:
  - boot, <= 90 s per machine;
  - the gap between a result and the next assignment, 9-33 s and 21 s on average, about 9 % of a
    4-minute task: the next assignment goes out on the next 30 s tick after the result is
    verified;
  - the tail of the run, 30-34 s per machine.
- **Vast rate-limited the shared account twice.** The listing at 19:57:19 and 19:57:49 got
  `HTTP 429 Too Many Requests`, redacted correctly in `fleet_loop.log` (`?<query-redacted>`). The
  loop's own calls are at least 2 s apart; the account is shared with the four SkyPilot-managed
  `lab-break-hashes-*` jobs, which poll Vast too. As designed, an unreadable listing meant no
  rent and no destroy on its say-so. The machines kept working: the assignments carried the loop
  heartbeat from that tick. The run lost nothing.

## Findings and fixes

1. **Fixed (`92df69d`), found before any rent: the smoke's own verifier could not be loaded.**
   `experiments/modmult/verify.py` does `from derive import …` (a sibling module), but
   `lab.fleet.loop._load_verifier` executed the file with `spec_from_file_location` alone, so the
   import failed (`ModuleNotFoundError: No module named 'derive'`). The loop would have refused to
   start: `fleet loop never started`, $0. The verifier's directory now leads `sys.path` while the
   file executes, as for `python file.py`, and `sys.path` is restored afterwards. Regression
   tests: a synthetic sibling import, and the real modmult verifier loading through the loop's
   loader. Both fail on the old loader.
2. **Fixed (`99834e9`), found by the run: `lab status` showed no money for a fleet run.** `cost`
   and `estimated_running_usd` were `null` (a fleet run has no single-machine `CostInfo`), and
   `manifest.fleet` was not in the view. The guide says to watch a fleet run with `lab status`,
   and this task's abort rule ("if `lab status` ever shows spend above $3.20") could never have
   fired. The status view (CLI and MCP, one function) now carries the `fleet` block (tasks
   verified/total, spent/committed USD, machines live). A live run's `estimated_running_usd` is
   `fleet.spent_usd`, the figure `lab list` already counts: no new meter. Regression test:
   live, terminal and non-fleet views. The guide, the scaffolded skill and CLAUDE.md now say so.
3. **Open, needs a ruling: the billing tail.** m01's tail settled at 366 s, past the 300 s that
`FleetSpec.billing_tail_s` reserves in every slice and every ended machine's spend. Across the
five measured rentals the tail ranged from 1 to 366 s. In this run the total stayed covered
(recorded $0.0396 against Vast's $0.037 gpu + disk + bandwidth) but one machine did not. The guide
documents `--budget` as a hard cap: a run that ends at its cap can overshoot by (tail - 300 s) x
dph for each machine. At 6.1 min and $0.78/h (an RTX 5090) that is about $0.014 a machine, about
$0.29 for a 20-machine fleet. **Not changed here:** the constant feeds decide's slice and commit
math and the T8 simulations being calibrated in parallel, so it needs a controller ruling.
Suggested: 600 s (about 1.6x the worst sample so far), and keep reading Vast's charges for a few
more runs (the evidence file has the three reads; settling took between 5 and 18 min).
4. *Minor, not fixed:* `teardown_detail.outcomes` holds only the re-destroy rounds, so a clean run
   reads `outcomes: {}` even though the stopping tick destroyed m01 (that destroy is in the
   decision log). The verdict is right; the detail undersells what happened.
5. *Minor, not fixed:* the 30 s tick costs about 9 % of machine time on 4-minute tasks (above).
   Assigning on the tick that verifies the result, or keeping one task queued on the box, would
   remove most of it. That is a design change for later, not a bug.
6. *Minor, fixture:* modmult logs the final `modmults` value twice (two steps, same value).
   Harmless to `--cycles-metric`, which reads the last value.

Full suite after both fixes: **4,886 passed, 10 skipped** (run in the background after fix 1;
fix 2's focused tests, ruff and `mypy --strict` pass).
