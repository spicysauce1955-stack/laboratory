# Run 0 analysis: the first two live runs (Vast RTX 4080, RunPod RTX 5080)

Runs (code at 0562dd8, D=40, 64 groups x 64 keys, 1 machine, 2 s polls):
Vast `20261221-151043-bb854f`, RunPod `20261221-151055-198eb3`, both in
`.worktrees/powchain-probe/runs/`. Scripts: `/tmp/claude-1000/s/351547249423/scratchpad/analysis-run0/`
(`swaps.py` split, `rt.py` round trip and blackout cost, `gaps.py` blackouts, `rates.py`,
`stale.py`, `drop.py`, `handoff.py`, `shares.py`). **M** = measured, **E** = estimated/inferred.

How the split is built (M): for each accepted solution (swap N) take the winning message and join
`found_at` (task `live_out.jsonl`/`result.json`), the call's `read_at` (worker read the line),
`received_at` (loop read the object), `at` (= the publish time of version N, identical to
`published_at[N]`), the machine's `seen` record (down) and the task's `switches[].at`. All of these
sit on one clock (R2's). Residual clock error is small: switch-before-sighting and
read-before-found come out at most -0.3 s. Swaps of the last task (killed at the goal, no result
files; Vast swaps 58-64 partly, RunPod 62-64) lack `found_at`: they are in the totals but not in the
search/up_file split (n is shown).

## 1. Where one swap's time goes

Swap interval = publish N-1 to publish N = down(N-1) + switch(N-1) + search + up_file + up_put + referee.
`up_file` = found -> worker reads the line; `up_put` = worker read -> loop has the object
(worker PUT + wait for the loop's next pass + GET); `referee` = loop has it -> call finishes.

Medians / p90 / max in seconds, swaps 2-64 (swap 1 contains the boot: 137 s / 171 s):

| part | Vast med | p90 | max | RunPod med | p90 | max |
|---|---|---|---|---|---|---|
| swap interval (total) | 8.95 | 23.0 | 48.9 | 6.71 | 11.9 | 58.1 |
| (d) down: publish -> first sighting | 2.45 | 3.45 | 3.96 | 2.36 | 3.14 | 3.33 |
| (e) switch: sighting -> new chains running | 0.14 | 0.32 | 0.44 | 0.42 | 0.63 | 32 (a hand-off) |
| (a) search on the GPU (switch -> found) | 1.53 | 6.0 | 27 | 1.53 | 4.9 | 47.6 |
| (b1) up, file: found -> worker reads | 1.10 | 2.26 | 3.12 | 0.42 | 0.82 | 1.15 |
| (b2) up, transport: read -> loop has it | 2.40 | 3.93 | 32.3 | 1.50 | 2.61 | 7.16 |
| (c) referee | 0.17 | 0.23 | 0.70 | 0.17 | 0.23 | 0.29 |

n = 56-64 per cell (down 61/62).

**The round trip proper** (found -> the machine runs the new chains = b1 + b2 + c + d + e), swaps
where the task kept running (Vast n=56, RunPod n=61; excludes swaps hit by a hand-off or a
task-end blackout):

| | median | p90 | max |
|---|---|---|---|
| Vast | **6.5 s** | 8.0 | 9.0 |
| RunPod | **5.0 s** | 6.5 | 38 (one hand-off) |

Spec 3.4 assumed "about 6-7 s typical, under 10 s at worst". Vast matches it; RunPod is 1.5 s
better (smaller b1 and b2). **The prediction holds when nothing else is happening on the loop**;
the tail is not the protocol, it is the loop (section 2) and the hand-offs.

Share of the run (v1 -> v64: Vast 737 s, RunPod 604 s; shares over the swaps with a full split,
Vast 58/63, RunPod 61/63) (M):

| | Vast | RunPod |
|---|---|---|
| search (GPU waiting for a useful match) | 28% | 32% |
| up (b1+b2) | 41% (12 + 29) | 24% (5 + 19) |
| referee | 2% | 2% |
| down + switch, normal | 25% | 29% |
| down + switch inflated by a hand-off (machine idle, `pre` > 10 s) | 5% | 13% |

**What dominates:** transport. Up + down = 66% of the Vast run and 53% of RunPod's, and the
referee is 2%. The floor is not the protocol's polling but the R2 request time:
down is 1.3-1.4 s at best (min 1.39 / 1.32 over 61/62 sightings) and then uniform over the 2 s poll
(median 2.4, p90 3.4, max 4.0): a fixed ~1.4 s plus U(0, 2). The log line "version N published" is
about 0.8-1 s after the `published_at` stamp, so the fixed part is mostly the laptop's PUT of
`state.json`, which the stamp precedes (E). Up has the same shape (worker PUT + loop poll U(0, 2) +
GET). Search is the only part that is "useful" waiting, and it is measured at 1.6x the model's
1/(rate x open groups x 64 / 2^40) (167 s vs 109 s Vast, 169 vs 100 RunPod, E for the model): both
runs high by the same factor, n small and dominated by the last 6 swaps (one to six groups open, 8-48 s
each), so I read it as noise plus the tail, not a bug. Not checked further.

Vast b1 is odd (M): found -> read median 1.10 s with p90 2.3 and max 3.1 s, while the worker
promises a check every `min(1 s, poll/2)`. RunPod meets it (max 1.15). Hypothesis (E): the worker's
up thread PUTs the whole outbox (a growing file, 40 KB by the end of a task) and only then checks
again, so on Vast's slower PUT a match waits out the PUT in flight. Worth one look at the worker's
loop; it would be worth about 0.6 s per swap on Vast.

## 2. Tick blackouts (Vast up_s max 35 s)

Sorting the loop's receive times (`received_at`, one value per pass that had messages, a pass every
2.1 s while nothing else runs, median gap 2.10 / 2.02 s) and lining them up with `fleet_loop.log`,
`fleet_decisions.jsonl` and the task end times (box mtime of `result.json`) gives three kinds of gap (M):

| kind | Vast | RunPod | what the loop was doing |
|---|---|---|---|
| **task-end blackouts**, 17-35 s | 15:15:56-16:31 (34.7 s, then 14.7 s more), 15:19:45-20:07 (22.0), 15:23:06-23:30 (24.4) | 15:16:02-16:34 (31.9), 15:18:41-18:58 (16.8), 15:21:02-21:20 (18.0), 15:23:24-41 (17.3) | each starts 1-6 s after a task ended (s0 15:16:05.8, s1 15:19:39.8, s2 15:23:02.5; RunPod 15:15:59, 15:18:36.7, 15:21:00, 15:23:21): the result check + verification + hand-off/scheduled tick + assignment writes + (Vast) the offer search at 15:16:29 and 15:23:06 run on the main thread |
| **periodic tick**, 4.5-8 s | 13 gaps, at :00 and :30 of each minute | 10 gaps (4.9-8.0 s), at :07 and :37 | the scheduled 30 s tick (status reads, heartbeat writes, state mirror) |
| nothing | all other gaps are 2-2.6 s | | |

Messages waiting in R2 during a gap show up as up_put in the tens of seconds: at 15:15:55-16:08
Vast had 5 batches of matches read by the worker 23-35 s before the loop saw them.

**Cost in run time.** A blackout only costs when the winning match is waiting in it. Per swap, the
excess of the winner's up_put over the median up_put (2.40 s Vast, 1.50 s RunPod) summed (M):

| | Vast | RunPod |
|---|---|---|
| sum of excess | **54 s of 737 s (7.4%)** | **28 s of 604 s (4.6%)** |
| of which the single worst swap | swap 23: 30 s | swap 35: 5.7 s |
| swaps with excess > 1.5 s | 7 | 4 |

The loop's raw dead time (sum of receive gaps above 2.2 s) is larger, 239 s Vast and 153 s RunPod
(upper bound: it counts gaps where no winner was waiting), of which 87 s / 75 s are the 4 + 4
task-end blackouts. Gaps like these also delay the hand-off itself (section 4). With the live pass
on its own thread I expect the up_put tail to disappear and the median to move little, so the gain is
about 54 s / 28 s (5-7%) plus a smaller hand-off delay (E).

## 3. Stale and already_solved

| | Vast | RunPod |
|---|---|---|
| messages | 906 | 1071 |
| accepted | 64 | 64 |
| stale: found under an older version | 456 | 568 |
| stale: current version but not first in the batch | 154 | 183 |
| already_solved | 232 | 256 |
| invalid / duplicate | 0 / 0 | 0 / 0 |

(M) **Expected at this shape.** A try matches some key with probability 4096 / 2^40 whether or not the
group is already solved, because the task does not know which groups are solved: 2^36 tries give 256
matches, and each task delivered 254, 246, 240 (Vast), 271, 269, 241, 249 (RunPod). That is
1.43 matches/s (Vast, at 0.385 G/s) and 2.0 matches/s (RunPod). A swap leaves about
rate x round trip of old-version matches: 1.43 x 6.5 = 9.3 per swap against 9.5 observed (610/64) on
Vast; 2.0 x 5.0 = 10 against 11.7 (751/64) on RunPod. So stale is simply the round trip times the match
rate, and the spec's "almost all stale or on solved groups" is confirmed: 7% (Vast) and 6% (RunPod) of
messages carry a solution. No invalid, no duplicate; a few (group, key) pairs match two or three
times across tasks (62 repeated of 740 matches on Vast), which is expected: matches of different
tasks are not deduplicated by the task and the referee turns them into already_solved/stale.

**Wasteful, yes, but cheap here.** (a) 232-256 messages are for solved groups: the public state is
only `{swaps, v}`, so the task cannot filter them. Putting the solved set into `public` (64 bits here, 1024
at D=52) lets the task drop them locally and also lets the GPU keep fewer keys. That removes
25% of messages at D=40 (more at the end of a run: the share of messages for solved groups grows
with swaps) but no GPU work, since the hash is the cost and not the lookup. (b) 126 of 610 (Vast) and
143 of 751 (RunPod) stale messages (21% / 19%) were read by the worker after it had already
seen the newer version, so the worker can drop them without any new information (a message under an
old version is worthless: v is inside every hashed number). Both together would remove roughly 40%
of the traffic. The referee takes 0.17 s per call, so at one machine it costs nothing; at 30
machines the loop's pass time is the scarce thing (spec 3.3: about 1.5 s of 2 s).
Also, the outbox is re-PUT whole and re-GET whole each pass (40 KB at the end of one task, E).

## 4. Rates, hand-offs, boot, teardown

**Rate (M).** Within a task, from `first_step x chains` between switches over the switch times (Vast
56 intervals, RunPod 60):

| | steady rate | probe | ratio | metric `tries_per_s` (incl. start-up) | per-switch cost |
|---|---|---|---|---|---|
| Vast 4080 | 0.385 G/s (p10-p90 0.383-0.386) | 0.393 | 98% | 0.375-0.385 | 0.005 s (fit intercept) |
| RunPod 5080 | 0.550 G/s (0.549-0.551) | 0.561 | 98% | 0.518-0.550 | 0.020 s |

A task takes 179 s (Vast) or 125 s (RunPod) of wall time. The first task is 4.5 s slower
(0.375 / 0.518 G/s): kernel compile 1.9 s + autotune 2.4 s. **The swap itself costs nothing
measurable**: the pow at every switch for all 4096 chains is below 0.02 s (the fit's intercept; no
interval is shorter than 3 s, so it is not resolved better). The 2% under the probe is
the rate, not the switches. Both cards are far under the spec's range: spec 2.5 expected 0.49-0.62 G/s for a 4080
(CGBN 0.62, own multiply 0.49); measured 0.385 is 21% under even the low end (E: the spec's own
number; I did not check which multiply the run used). Tries per dollar (E, billed price): 4080
$0.214/h -> 6.5e12 tries/$; 5080 $0.39/h -> 5.1e12 tries/$; the 4080 on Vast is 27% cheaper per try.

**Hand-offs (M).** The GPU is idle between the end of one task and the first try of the next:

| | Vast s0->s1 | s1->s2 | s2->s3 | RunPod s0->s1 | s1->s2 | s2->s3 |
|---|---|---|---|---|---|---|
| idle (task end to first try) | 35.4 s | 24.2 s | not measured (s3 killed) | 32.4 s | 18.5 s | 16.5 s |
| of which end -> assign | 23.8 / 16.5 | | | 6.9 / 10 / 5.9 | | |
| of which assign -> first try | 11.7 / 7.7 | | | 25.5 / 8.5 / 10.6 | | |

Against a 125-180 s task that is **11-19% of the GPU's time idle**, 16-35 s per task: 59.6 s over two
hand-offs on Vast, 67.4 s over three on RunPod, 8% and 11% of the run. The scheduled-tick hand-offs
(Vast s0->s1, RunPod s0->s1) are the slow ones (35 s, 32 s); the hand-off ticks are 16-24 s.
Assign -> first try (8-26 s) includes Python start, the 1.9 s compile and 2.4 s autotune, and (RunPod
s1) a 25 s outlier I cannot explain from these files. These idle windows are also swap-time
windows: no match can be found during them, so a swap that falls into one takes 24-48 s (Vast 46: 24
s; RunPod swap 21: 38 s, swap 58: 34 s).

**Boot (M).** Rent -> first try: Vast 132 s, RunPod 168 s. The state file's `ready_at` is rented + 120 s
(Vast) / + 150 s (RunPod), exactly, so it is a planned allowance, not a measurement.

**Teardown (M).** Goal -> run finished: Vast 15:25:29 -> 15:26:07 (37 s), RunPod 15:24:01 -> 15:24:38
(35 s); the destroy itself accounts for nearly all of it. Machine alive: Vast 15.2 min (about $0.054 at
$0.214/h, E), RunPod 13.5 min (about $0.088 at $0.39/h, E); the runs' own accounting was $0.09 / $0.12
(includes the billing tail). 81% (Vast, 742 of 912 s) and 75% (RunPod, about 10:07 of 13:30) of the paid time was
searching, 15-21% was boot, 4-5% teardown.

## 5. Proposals

Estimates are for a latency-bound run like these two; D=52 numbers rescale the spec's 2.0-2.2 h.

### Before run 1 (small, safe)

| # | change | expected gain | cost / risk |
|---|---|---|---|
| 1 | **Live pass on its own thread** (in progress). Task-end result checks, verification, hand-off ticks, offer searches and the 30 s tick must not stand between a message and its publish | removes the 17-35 s blackouts and the 4.5-8 s periodic ones: **5-7% of run time** (54 s / 28 s here), and a bounded tail for run 1's 400 tasks (one blackout per task end, about 4 per 15 min at 3 min tasks, fewer at 7.4 min tasks) | low; the thread needs its own R2 client and a lock on `LiveRun` |
| 2 | **Longer tasks, and a cheaper hand-off.** Size tasks by time, at least 10 min (run 1's 2^38 is about 7 min at 0.55 G/s on a 5080; the plan's 7.4 min assumed 0.62). Cache the compiled kernel and autotune between tasks on a machine (about 4.3 s per task) | idle 16-35 s per task is 5-8% at 7 min tasks, 3% at 12 min; the cache is 4 s of the 8-26 s assign -> first try | none for size; the cache is a small change in the experiment, keyed by `source_hash`/device |
| 3 | **Drop stale messages in the worker** (a message under a version older than the one already seen) and **put the solved set into `public`** so the task skips solved groups | about 40% fewer messages (21% + 25% here) -> pass time at 12 and 30 machines; no run-time gain at 1 machine | low; both are filters on the sending side, nothing the referee relies on. Needs the referee to keep judging them stale anyway |
| 4 | **`--live-poll-s 1`** (planned run 4; try it earlier, after 1) | up and down each have a U(0, poll) part, so 1 s polls cut about 1 s from the 6.5 s round trip (E) = **about -15% of the interval**, which agrees with the spec's simulation (2.04 h -> 1.81 h, -11%) | more R2 requests (about 2x GETs per machine, cheap); wants #1 first, because a 1 s pass on the main thread would be blocked even more |
| 5 | **Look at the worker's up thread** (Vast b1 1.1 s median vs the promised <= 1 s check) | about 0.6 s of a 6.5 s round trip on Vast (E) (-9%) | low; a PUT must not block the next file check |
| 6 | Measure the PUT times: log the duration of the worker's outbox PUT and of the loop's state PUT, and stamp `published_at` after the PUT | turns "fixed ~1.4 s of down" from inference into a number; decides #7 | trivial |

### For D=64 (not latency-bound; first swap after about 12 min)

At D=64 the round trip stops mattering (a swap every hour or more) and only the **rate per
dollar** counts, plus never losing a long task.

| # | change | expected gain | cost / risk |
|---|---|---|---|
| 7 | **Raise the per-card rate**: the 4080 runs at 0.385 G/s, 21% under the spec's low estimate (0.49) and 38% under CGBN's 0.62. Check which multiply the runs used; if it is our own, race CGBN again at the real try (multiply + SHA-1 together), look at the pc_pow register spill (256 B local) and the 194-register pc_chain | every 10% is about $530 at D=64 (E: 3.4e16 tries / 6.5e12 tries per $ = about $5,260 at the measured rate, against the spec's $3,700) | engineering days; risk is a kernel that is faster but wrong, caught by the verifier |
| 8 | **Move the referee off the laptop** onto the always-on watcher droplet (same R2 region), if D=56 / D=64 runs need sleep-proof hours | PUT/GET to R2 from a datacenter: maybe -1 to -2 s of round trip (E, depends on #6) | medium; the laptop dependency of run 5 (7 h awake) goes away |
| 9 | **Tasks of 30-60 min**, at most one or two per machine per hour, and `_partial` rows for a lost task | hand-off idle < 1%; fewer verifications on the loop thread | a lost task costs more; mitigated by the retry and the partial results |
| 10 | Dedup per task: a task keeps a set of (group, key) it has sent | drops the 62 repeated (group, key) pairs of 740 matches on Vast (8%) | trivial, but only useful if #3 is not done |

## 6. Open questions I could not answer from these files

- What exactly the loop does for 17-35 s at a task end: the log has no tick timings. Only the
  coincidence with task ends, hand-off assigns and offer searches is measured. A `tick took N s, of
  which result check / verify / offers` line per tick would settle it.
- The 25 s assign -> first try on RunPod s1.
- The 1.6x search excess against the model (small n; the 6 tail swaps dominate).
- Vast b1 (see section 1).
- The last task's matches (Vast s3 / RunPod s4 were killed) have no `found_at`: the split for 6 and 3
  swaps is up/referee only.
