# Workloads: the team's acceptance test (2026-12)

These are the results of the acceptance test the team asked for in "Laboratory requirements for a
growing batch workload" (plan `docs/superpowers/plans/2026-12-07-workloads-3-acceptance.md`).

**Verdict: passed, in-process and live.** Every number that must be zero is zero in both:
no missing results, no duplicates, no wrong values, no time over the worker cap, and never two jobs in
one group at once.

- **In-process, full size.** The real controller, worker library and worker processes run on one
  machine. Only the cluster is simulated. It runs in the test suite (`tests/test_workload_acceptance.py`,
  about 15 s).
- **Live, on the OpenShift Developer Sandbox** (`--context ocp`: 3 CPUs, no GPU, an EFS volume). The
  runner is `scripts/acceptance/workload_acceptance.py`.
- **Not run: a GPU cluster.** The single-node GPU cluster costs money to start, and no one was
  available to approve that during this unattended build. Nothing in the workload path is
  GPU-specific: workers are ordinary lab jobs, inside the existing windows and caps. But workloads
  have not run on GPUs yet.

## What the test does

1. Create a workload with a small worker cap. Add 2,000 groups of 1,000 records, each with one
   parameter set.
2. While items run, add more:
   - 100 new groups;
   - a second parameter set for 200 groups;
   - two items that crash on purpose, one mid-computation and one right after it saves its result.

   One more item waits behind each crash, in the same group. It checks that the group stays fenced
   until the crashed worker is confirmed gone.
3. Send one batch twice; the second send must change nothing. Then send a batch whose reply the
   client never reads (the client is killed), and resend it; that must change nothing either.
4. Kill one worker's pod while it is working on an item. Live, this is a dedicated long item, so the
   kill is sure to land mid-item.
5. Restart the client and carry on with nothing but the workload ID.
6. Wait until caught up, add a final batch, seal, and wait until finished.
7. Download every result through `lab workload results --to`, which checks each one against its
   recorded checksum. Then compare every value with an independently computed list
   (`scripts/acceptance/oracle.py`, which imports none of the lab's code). Finally, audit the
   workload's own record (`ledger.jsonl`).

## Results

| | In-process | Live, run 4 (final) | Live, run 3 |
|---|---|---|---|
| Checks | 26 of 26 | **24 of 24** | verdict recovered by hand (below) |
| Items | 2,314 | 2,315 | 2,314 |
| Worker cap | 4 | 2 | 2 |
| Missing / duplicate / wrong values | 0 / 0 / 0 | **0 / 0 / 0** | 0 / 0 / 0 |
| Worker cap exceeded | 0 (at most 4 out) | **0** (at most 2 out; at most 2 pods running in 58 samples) | 0 (at most 2) |
| Two jobs in one group at once | 0 | **0** | 0 |
| Crash fences held until the worker was gone | yes | **yes** | yes |
| Rate, whole run | 201.7 items/s | **4.89 items/s** | 4.86 items/s (compute only) |
| Waiting before pickup, p50 / p95 / max | 3.9 / 6.3 / 10.4 s | 190 / 324 / 402 s | 232 / 430 / 493 s |
| Recovery after a killed worker (death to accepted result) | 4.6 s (10 s test lease) | 287.6 s | (kill did not land, L-6) |
| Client restart, ID only | 0.001 s | 2.1 s | -- |
| Controller peak memory | 96 MiB (upper bound: shares the test process) | 129 MiB (`/healthz`) | 115 MiB |
| One worker's peak memory | 25 MiB | not measured (nothing in the product records it) | -- |
| Downloading every result | -- | **511.5 s, 4.53 results/s** (8 at once) | ~0.62 results/s (one at a time) |
| Whole test | 13.2 s | 1,101 s | -- |

**How to read the live numbers.**
- **Waiting times measure the queue, not the system.** 2,314 items share 2 workers.
- **The rate measures the lab's own overhead per item.** Each item is near-instant (a 0.002 s pause),
  so the live rate is what two workers on the sandbox's EFS volume reach: about 0.4 s per item for
  claim, commit, verify and accept. Real GPU items run for minutes or hours, so this overhead
  disappears into them.

**Recovery after a lost worker takes about 5 minutes live, and that is by design.** A pod that is
killed leaves no end-of-run record behind. Two waits follow, one after the other:
1. The controller waits up to 2 minutes for that record to appear on the network volume
   (`RECORD_GRACE_S`, unchanged since v0.14.0) before it treats the worker as gone. Run 4: 159 s.
2. Its group then stays fenced for the 2-minute verification grace (ruling P2-R25), in case the
   volume shows a saved result late.

The second wait is the price of "a saved result is never thrown away". The two waits could overlap,
since both cover the same volume lag; that is ticketed (L-8). For GPU items that run for hours, 5
minutes per lost worker is small.

**Not exercised live: a lost reply.** In run 4 the append client had already read its reply when it
was killed. Its resend was still a replay, so it passed, but the reply wasn't actually lost. The
in-process test does exercise it, with a raw socket that sends the request and closes without
reading.

## Findings from the live runs

| Finding | What | Status |
|---|---|---|
| L-1 | The sandbox scales the controller to 0 when idle. The runner then failed after 60 s with "cannot read the cluster's clock", which hides the cause. | Open (runner message). Workaround: `kubectl --context ocp scale deploy/lab-controller --replicas=1`. |
| L-2 | The runner sent `wait --until caught_up`; the CLI takes `caught-up`. | Fixed (3f871fd), pinned against `lab.workloads.wait_args`. |
| L-3 | The runner added `items.accepted` (the total) to the per-state counts, so every item counted twice. The lost-reply check could not see its batch land. | Fixed (3f871fd). |
| L-4 | The runner rolls the controller forward without printing that it did. | Open (minor). `acceptance.json` now records whether it deployed. |
| L-5 | `lab workload results --to` downloaded about 0.62 results/s. Every request opens a new port-forward tunnel (about 0.8 s), and each result takes at least two requests. 2,314 results took about an hour, four times as long as computing them. | **Fixed.** Results download 8 at a time (`LAB_OCP_FETCH_CONCURRENCY`, 1 to 32; `1` = one at a time). Run 4: 4.53 results/s, 7.3x faster. Two results whose folders differ only by letter case still go one after the other, so they cannot overwrite each other on macOS. |
| L-6 | In run 3, the live "kill a worker mid-item" did nothing. Items last well under a second, so the item finished before the pod delete landed (the record shows no lost lease). | Fixed (793a3b9). The kill now targets a dedicated 600 s item, and the ledger must show the lease it cost. |
| L-7 | A failed run's clean-up printed `could not cancel workload ...: }`. | Fixed (793a3b9). |
| L-8 | A killed worker's group waits about 5 minutes before its item runs again: the record grace and then the verification grace (see above). | By design; making them overlap is ticketed. |
| C1 (review) | The runner gave the whole download one hour and lost the verdict of a run that had passed (run 3). | Fixed (00a194f): the ledger is audited first, and the download goes in resumable pages, each with its own timeout. `--judge WID` re-judges a finished workload. |

Merging L-5 with the runner's new end-to-end test also exposed a test-only defect. Closing a response
that had no tunnel waited 5 s per file on the main thread. It was fixed in 8167bd0, and production
responses always carry a real tunnel.

## Runs

- **Run 1** (02:33Z): refused before doing anything (L-1).
- **Run 2** (02:36Z, `w-20261208-023633-7b61e5`): aborted after 264 s on L-2 and L-3, with 843 items
  succeeded. The runner cancelled the workload.
- **Run 3** (02:41Z, `w-20261208-024213-a02a6c`, controller at 3f871fd): every item succeeded
  (2,314 of 2,314). The runner's one-hour download limit then cut it off with 2,226 results fetched
  (C1). Its verdict was recovered by hand (ruling P3-R11):
  - the download was finished by re-running `lab workload results --to` into the same folder (81
    fetched, 2,233 already there, all verified);
  - the manifest and the ledger were each read once;
  - the oracle, as of 3a90eec, judged them: all five counts 0, both crash fences held.
- **Run 4** (04:47Z, `w-20261208-044725-1298ef`, controller at 8167bd0): **passed, 24 of 24.**

After run 4, the sandbox controller was put back on v0.14.0: its installed files match the v0.14.0
wheel's, and it is healthy. The four test workloads and their worker jobs stay on the sandbox's
volume. v0.14.0 ignores them.
