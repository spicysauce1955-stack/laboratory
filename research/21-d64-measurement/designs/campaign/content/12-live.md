# Live tasks {#live}

A live task is a fleet task that exchanges messages with the run's control loop while it runs. Before phase 1 every fleet task was static: it received its inputs once, at its start, and reported once, at its end. The benchmark needs tasks whose input changes while they run, so phase 1 added a two-way channel to the lab's fleet runner: messages go up from each running task to a judge, the referee, and a shared value comes down from the referee to every running task. This section describes the channel as built, the two ways the benchmark used it (chain mode and rotate mode), and the models that predict, for each mode, how long a run takes and how many tries and messages it costs. Every model here rests on the law of matches ([[sec:bm-matches]]) and of solved groups ([[sec:bm-solved]], [[sec:bm-fraction]]); the measurements that test the models are in [[sec:p1]].

## The channel {#live-channel}

The control loop runs as a background process on the laptop that starts the run. Machines never talk to it directly: both directions go through the object store (Cloudflare R2) by polling, and each machine holds only pre-signed links, one to read the shared state and one to write its own outbox for each task attempt. Every time is put on R2's clock: the laptop and each worker take the median offset of their last 15 R2 `Date` headers. <!-- facts: p1.cfg.r2_dates -->

The up path carries a task's messages to the referee. The task appends one line per message to a local outbox file, at most 4,096 bytes a line and 1,000 messages an attempt. The worker on the machine scans that file every second and, when it has grown, uploads the attempt's whole outbox. A pass thread in the loop reads the outbox of every attempt in flight every 2 s, eight reads at a time, skipping unchanged objects; it gives all new messages to the referee in one call and commits the result. The 2 s pass period was the owner's choice. The result archive of a finished task also carries the outbox file; the loop's 5 s result poll queues those lines for the next pass with the same numbering, so a message the outbox missed is still delivered and none is delivered twice. <!-- facts: p1.cfg.line_bytes, p1.cfg.max_messages, p1.cfg.scan_s, p1.cfg.pass_s, p1.cfg.io_workers, p1.cfg.poll_owner, p1.cfg.result_poll_s -->

The down path carries the referee's public value to every task. When the value changes, the pass thread publishes it as the next numbered version. Every worker reads the published state every 2 s and, when the version is newer than its copy, replaces the task's local copy atomically. The benchmark reads that copy once per kernel launch, about every 0.5 s. <!-- facts: p1.cfg.state_poll_s, p1.cfg.launch_s -->

<!-- table: P1-T1 | The stages of the live channel and their configured periods. A message waits on average half of each period it crosses. -->
| Stage | Runs on | Period (s) | Path |
|---|---|---:|---|
| Task writes a match to its outbox file | machine (GPU host loop) | 0.5 | up |
| Worker scans the file and uploads the outbox | machine | 1 | up |
| Loop's live pass reads outboxes, calls the referee, publishes | laptop | 2 | up and down |
| Loop's result poll (outbox lines inside result archives) | laptop | 5 | up (fallback) |
| Worker reads the published state | machine | 2 | down |
| Task reads its local copy of the state | machine | 0.5 | down |
| Loop's scheduled tick (rent, assign, heartbeats) | laptop | 30 | neither |
| Rotate-mode epoch (a new value of v) | each machine's clock | 30 | neither |
<!-- source: configured values (code defaults), facts/build/architecture.md section 5; the 2 s pass and poll are recorded in every phase-1 run's fleet_spec.json (live_poll_s). -->
<!-- facts: p1.cfg.launch_s, p1.cfg.scan_s, p1.cfg.pass_s, p1.cfg.result_poll_s, p1.cfg.state_poll_s, p1.cfg.tick_s, p1.cfg.epoch_s -->

The lab records two latencies. Up latency runs from the worker reading a message line to the referee committing its verdict; it leaves out the time from the match to the worker's read, measured at a median of 0.42 s (RunPod) to 1.10 s (Vast) in run 0. Down latency runs from the publish of a version to the worker writing it into the task's copy; it leaves out the task's next read, at most one launch. <!-- facts: p1.run0.b1_runpod, p1.run0.b1_vast -->

## The referee and exactly-once judging {#live-referee}

The referee is a function the experiment supplies, as it supplies a task verifier. It is pure and uses only the standard library: given its previous state, a batch of new messages and the run's parameters, it returns a new state, a public value, one verdict per message, and whether the goal is reached. It has 10 s per call. A referee that raises, times out or returns a malformed reply stops the run as failed, with no machine blamed. When the referee reports the goal, the loop destroys every machine at once without waiting for running tasks, and the run ends as succeeded, "goal reached". <!-- facts: p1.cfg.referee_budget_s -->

Each message reaches the referee exactly once over the whole run, restarts of the loop included. The laptop's local state file is the commit point: it is written, carrying the new call, before the call is appended to the log. A restarted loop rebuilds the set of delivered messages from the log and refuses to continue if the state and the log disagree, if the referee's file changed, or if machines were rented and the live files are gone. In phase 1 a message's identity was its task, attempt and line number. A worker restarted in the middle of a task reruns the attempt and numbers its lines from 1 again, and the loop skipped those lines as already delivered; this was found and fixed in phase 2, and in P1-D56 it cost 9 visible matches on open groups and no run time. A message's identity now also carries a digest of its content. <!-- facts: p1.d56.lost_hits, p1.d56.lost_hits_cost_s -->

The benchmark's referee recomputes every claim before it accepts it: one modular exponentiation and one hash. A wrong match from a faulty card therefore cannot become an accepted solution; it is judged invalid. The verdicts are defined in [[tab:P1-T2]].

<!-- table: P1-T2 | Referee verdicts. A message claims a match (value of v or epoch, exponent b, group i, key j); the referee recomputes it before judging. -->
| Verdict | Chain mode | Rotate mode |
|---|---|---|
| accepted | first valid match under the current v on an open group; v is replaced | first valid claim on an open group, in the order of the referee's batch |
| stale | valid under a v that has already been replaced | does not occur |
| already solved | valid under the current v, on a group already solved | valid, on a group already solved |
| duplicate | the same match seen before | the same claim seen before |
| invalid | not a match under the v it names | not a match under its epoch's v, or out of range |
<!-- source: live-tasks worktree, docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md section 2.3 and 2026-12-21-powchain-rotating-v-design.md (Referee). -->

## Chain mode and rotate mode {#live-modes}

The two modes differ only in where the value v that enters every try comes from. A try is one 2048-bit modular multiplication, then a hash, then a lookup in a table of K keys; v fixes which numbers are multiplied, so tries under different values of v are different tries.

Chain mode is the owner's original rule. One value of v is in use at a time. The first match on an open group is accepted as the next solution, and v is replaced by the matched number, $v_{k+1} = v_k^{\,b} \bmod p$. From that moment every try under the old value is worthless, and every machine has to learn the new value before its work counts again. A stale match is a match found under a value that has already been replaced: it is recorded and ignored, even when its group is still open. A chain-mode task cannot tell open groups from solved ones, so it reports every match it finds.

Rotate mode was the owner's decision at about 16:30 UTC, amended at about 16:45 UTC: v must never repeat. Time is cut into 30 s epochs, and the value for epoch e is derived from the key seed and e alone. Each machine switches to the next epoch's value on its own clock. A claim names its epoch and is valid for that epoch's value whenever it arrives, so no match makes anyone's work worthless and nothing waits on a round trip. The referee only records the first claim on each group and publishes the set of solved groups; tasks use it to stop reporting matches on solved groups, while still testing every key. A machine whose clock is wrong switches at the wrong moment but its claims stay valid: run 1's machine m07 ran 234 s behind and would have lost nothing in rotate mode. <!-- facts: p1.time.decide_rotate, p1.time.decide_norepeat, p1.cfg.epoch_s, p1.mid.m07_offset_s -->

The modes measure different things. A chain-mode run is timed mostly by the channel's reaction to each match; a rotate-mode run is timed by the fleet's search rate. Ruling R-L15 recorded that trade when rotate mode was chosen: the benchmark no longer measures reaction time.

## The latency-bound model of chain mode {#live-chain-model}

Let N be the number of groups, $m_k$ the number of keys in groups still open before the k-th solution, L the fleet's rate in tries per second, and R the round trip: the time from a winning match being found to every machine searching under the new value. Once the new value is running, the law of matches makes the search for the next accepted match exponential, with rate $L\,m_k/2^D$. The next match can only be searched for after the round trip, so the k-th interval between accepted solutions is

<!-- eq: live-interval -->
$$
\Delta_k = R + X_k, \qquad X_k \sim \operatorname{Exp}, \qquad \mathbb{E}\,X_k = \frac{2^{D}}{L\,m_k}.
$$

Summed over the run, with $t_1$ the time to the first solution and $\mathbb{E}\,W$ (written E[W] in the tables) the law's mean number of tries to solve every group,

<!-- eq: live-chain-time -->
$$
\mathbb{E}\,T_{\text{chain}} = t_1 + \sum_{k=2}^{N}\left(R + \mathbb{E}\,X_k\right) \;\approx\; N R + \frac{\mathbb{E}\,W}{L},
$$

because $\sum_k \mathbb{E}\,X_k = (2^D/L)\,\mathbb{E}\sum_k 1/m_k = \mathbb{E}\,W/L$, the search-alone time. A swap is latency-bound when its expected search is shorter than the round trip, that is while

<!-- eq: live-crossover -->
$$
m_k > \frac{2^{D}}{L\,R}.
$$

At D=52 with run 1's fleet that holds until about 64 groups remain, so the run advances one swap per round trip for almost all of its 1,024 solutions ([[sec:p1-run1]]). <!-- facts: p1.run1.crossover_open -->

The fleet searches at full rate whether or not its work will count, so the tries a chain run consumes are

<!-- eq: live-chain-work -->
$$
\mathbb{E}\,W_{\text{chain}} = L\,\mathbb{E}\,T_{\text{chain}} \approx \mathbb{E}\,W + L N R .
$$

The second term is the stale work: tries made under a value already replaced.

Messages follow the law of matches directly. A chain-mode task reports every match, so the expected number of messages after T tries is $T K / 2^D$, the mean of [[eq:bm-mean]]. Of these, N are accepted. The matches found while a round trip is in progress arrive under a replaced value, so with $\lambda = L K / 2^D$ the fleet's match rate over all keys,

<!-- eq: live-stale -->
$$
\mathbb{E}\,[\text{stale}] = \sum_{k=2}^{N} \lambda\,R \approx (N-1)\,\lambda R ,
$$

and the remainder, matches under the current value on groups already solved, are judged already solved.

The design first stated the interval as an overlap, $\max(R, X_k)$, on the reading that a match could be found while the previous round trip was still in flight. Its mean is

<!-- eq: live-overlap -->
$$
\mathbb{E}\,\max(R, X_k) = R + \mathbb{E}\,X_k\, e^{-R/\mathbb{E}X_k}.
$$

The two forms differ most when $\mathbb{E}\,X_k$ is comparable to R; run 1's swaps decide between them ([[fig:P1-F2]]).

The round trip itself is a sum of parts: the match waits for the end of its launch and the worker's next scan, the outbox upload and the loop's next pass, the referee call, the publish and the worker's next read of the state, and the switch of the task's chains at its next launch. Each poll on that path adds on average half its period, so the configured periods alone put 3.0 s of waiting into every round trip on average and up to 6.0 s at most; transfers and the referee add the rest. The design expected a round trip of 6–7 s, under 10 s at worst. [[tab:P1-T3]] gives the parts as measured in run 0, the first live run, on one machine each. <!-- facts: p1.cfg.rtt_poll_wait, p1.cfg.rtt_poll_wait_max, p1.proj.spec_rtt, p1.proj.spec_rtt_worst -->

<!-- table: P1-T3 | Parts of one chain-mode swap in run 0 (D=40, one machine, code before the live pass moved to its own thread): medians over swaps 2–64. The round trip is the time from a match being found to the machine running the new value's chains. -->
| Part | Vast RTX 4080 (s) | RunPod RTX 5080 (s) |
|---|---:|---:|
| Search on the GPU, switch to match found | 1.53 | 1.53 |
| Up, file: match found to worker reads it | 1.10 | 0.42 |
| Up, transport: worker reads to loop has it | 2.40 | 1.50 |
| Referee call | 0.17 | 0.17 |
| Down: publish to first sighting | 2.45 | 2.36 |
| Switch: sighting to new chains running | 0.14 | 0.42 |
| Round trip, median (found to new chains running) | 6.5 | 5.0 |
| Swap interval, median (publish to publish) | 8.95 | 6.71 |
<!-- source: research/20-live-tasks/run0.md section 1 (measured on the R2 clock; medians of parts do not add up to the median of the whole). -->
<!-- facts: p1.run0.search_vast, p1.run0.search_runpod, p1.run0.b1_vast, p1.run0.b1_runpod, p1.run0.b2_vast, p1.run0.b2_runpod, p1.run0.ref_vast, p1.run0.ref_runpod, p1.run0.down_vast, p1.run0.down_runpod, p1.run0.switch_vast, p1.run0.switch_runpod, p1.run0.rtt_vast, p1.run0.rtt_runpod, p1.run0.interval_vast, p1.run0.interval_runpod -->

## Rotate mode: time, work and messages {#live-rotate-model}

In rotate mode no solution waits on a round trip, so a run takes the search-alone time plus the fleet's ramp, the time machines spend booting before they search:

<!-- eq: live-rotate-time -->
$$
\mathbb{E}\,T_{\text{rotate}} \approx t_{\text{ramp}} + \frac{\mathbb{E}\,W}{L}, \qquad \mathbb{E}\,W = c\,2^{D}.
$$

For the phase-1 key table the constant c and the run-to-run spread of the tries needed come from [[eq:bm-ew]] and are given in [[sec:bm-fraction]] (c = 1.9858 × 10^−3). Every try counts towards the law, so rotate mode spends no stale work. <!-- facts: p1.law.coef_e3 -->

A rotate-mode run sends one accepted message per group, plus races: a match on a group that is already solved but not yet in the finder's copy of the solved set. A group of $M_g$ keys is matched at rate $\lambda_g = L\,M_g/2^D$; if w is the feedback window, from a solution being found to every task having the new solved set (up path, referee, publish, down path, next launch), the expected number of such messages is

<!-- eq: live-rotate-races -->
$$
\mathbb{E}\,[\text{already solved}] \approx \sum_{g=1}^{N} \lambda_g\, w .
$$

With w taken as 5 s (an assumption read off the measured medians of the two paths), this gives about 23 to 37 races per run at D=52 for the phase-1 fleets and about 3 at D=56: at a given fleet rate each group is matched 2^4 = 16 times less often at D=56, and P1-D56's fleet was faster than the D=52 fleets. <!-- facts: p1.race.w_s, p1.r1.race_expected, p1.run3.race_expected, p1.d56.race_expected -->

Rotation has two costs of its own, both estimated rather than measured. Each epoch switch restarts every chain from the new value, about 16 ms per switch, or 0.05% of a 30 s epoch; and a switch waits for the current kernel launch to end, on average at most half a launch, 0.8% of the epoch, when an epoch edge cuts a launch. <!-- facts: p1.mid.epoch_switch_ms, p1.mid.epoch_switch_pct, p1.cfg.epoch_s, p1.mid.launch_edge_pct -->
