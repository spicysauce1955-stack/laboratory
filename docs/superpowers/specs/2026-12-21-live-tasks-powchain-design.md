# Live tasks and the key-group proof of work (powchain): design

Status: **approved by the user 2026-12-21** ("looks good, go ahead"), after the benchmark was
reformulated by the user, the proof-of-concept sizes set, and the budget raised to $100 for a
series of runs.
Builds on the merged fleet work (Vast, RunPod, SaladCloud fleets and the fleet watcher, PRs #26
and #27).

## 1. Intent

The user wants a benchmark that combines the two existing ones, the 2048-bit modular
multiplication benchmark (`experiments/modmult`) and the SHA-1 proof-of-work benchmark
(`experiments/sha1pow`), into one blockchain-like proof of work, "this way we can check for non
static tasks".

That last point is the reason for the lab work. Today every fleet task is **static**: it gets its
inputs once at start and reports once at its end. This benchmark needs tasks that **change while
they run**: a value every running task uses changes whenever any task finds a solution. So the
work is two things:

1. **A lab feature: live tasks.** Two live paths for a running fleet task: messages up from the
   task to the run's control loop, mid-task; and a shared value down from the loop to every running
   task. The decision of what a message means is the experiment's, supplied as a **referee**
   function, the way a run already supplies a verifier.
2. **A benchmark: `experiments/powchain`**, the first user of live tasks, and a live evaluation run
   on the fleet.

The rule is the user's own, given on review of a first draft (which multiplied fixed chains and
XORed a changing value into the hash). In their words:

> there are N groups s.t. ∀ i ∈ [N]: K_i = {K^i_1, ..., K^i_{M_i}}, M_i = |K_i|; P is prime;
> v = some initial value. for each K_i we want to find a k ∈ K_i : (SHA1(v^b mod p) XOR k)[:-D]
> are all zeros for some value b. once we find one we swap v and log the successful parameters
> and values for the group (we dont need to find multiple matches for the same group).

and, asked whether groups are searched together or one after another: "all at once. all keys count
at all times".

Decided by the user: that rule; every group searched at once, every key counting at all times; the
referee runs in the **control loop on the computer that starts the run** (approach A below); a
**$100 budget** for all live spending of this phase (first $10 for one run, raised by the user to
$100 for the series in section 5); SaladCloud may be used ("there's now budget on salad you can
use").

**Phases, set by the user.** First a **proof of concept**: "D = 52 on 4080s with 2 s check is the
POC for our code and will serve us to validate our estimations and learn how to improve and make
our runs faster and more efficient (and find and fix bugs along the way)", with 2^10 groups of
about 2^12 keys and "as much concurrent rtx 4080 as you can with 10$ budget". Then: "improve, fix
and publish this feature and run this benchmark with D=64 on a slightly different setup and
checks". This document covers the first phase; the D = 64 run gets its own design after it.
With the budget raised to $100, the first phase is a **series of runs** that each answer one
question (section 5), because adding money to one run buys no speed (2.4.5). The user also raised,
for the D = 64 talk, "a set of v values" rotated "on every match or every x epochs"; not in this
phase.

My calls, stated to the user with the reformulation and not objected to: `[:-D]` means the **last**
D bits; the new v is **the winning number**, v ← v^b mod p, so each solution chains to the one
before; p, the initial v and the keys are **derived from seeds**.

"The laptop" below means the computer the run is started from, where the fleet's control loop
runs in the background (`python -m lab.fleet.loop <run_id>`).

## 2. The benchmark, formally

### 2.1 Fixed for a run

| Symbol | Meaning |
|---|---|
| p | a 2048-bit prime: the first prime at or above a 2048-bit odd number derived from `prime_seed` (top bit set; trial division, then Miller-Rabin with fixed bases). Measured: 0.4-4.3 s in plain Python. |
| v_0 | the initial value, derived from `key_seed`, 2 <= v_0 <= p - 2 |
| N | the number of groups |
| K_i | group i = {K^i_1, ..., K^i_{M_i}}, i in [N], M_i = \|K_i\|. Each key is 160 bits (a SHA-1's size): K^i_j = H("powchain-key:" ‖ key_seed ‖ ":" ‖ i ‖ ":" ‖ j), ASCII decimal |
| D | difficulty in bits; "the last x bytes are zero" is D = 8x. 1 <= D <= 64 |
| ⟨y⟩ | y in [0, p) written as exactly 256 bytes, big-endian |
| H | SHA-1, output read as a 160-bit big-endian integer (the usual hex digest, read as a number) |

### 2.2 One try

With current value v and exponent b >= 1 (b = 0 would give y = 1 under every v):

    y = v^b mod p
    h = H(⟨y⟩)
    match (i, j)  ⇔  (h ⊕ K^i_j) mod 2^D = 0        (h and K^i_j agree in their last D bits)

**Every key of every group is checked on every try**, solved groups included ("all keys count at
all times"); one try can match several keys.

**How tries are laid out.** Task seed s covers the exponents b in [1 + s·W, 1 + (s+1)·W), W = the
task's `work`. The task splits its range into J contiguous chains; chain c starts at y = v^{b_c}
(one `pow`) and then steps with

    y ← y · v mod p          (v^(b+1) = v^b · v)

so a try costs one 2048-bit modular multiplication, one SHA-1 of 256 bytes (4 message blocks plus 1
padding block = 5 compression calls; the whole message changes every try, so no midstate is
reusable, unlike `sha1pow`) and one lookup of h's last D bits in a table of every key's last D bits.

### 2.3 The run: solutions and swaps

    e = 0,  v_0 as above,  S = {1, ..., N}  (open groups)
    a match (i, j, b) found under v_e, with i in S, is accepted as solution e+1:
        log (e+1, i, j, b, v_e, y, h)
        S       ← S \ {i}
        v_{e+1} = y = v_e^b mod p              (the swap)
    the run's goal: S empty, i.e. N solutions

- The referee (section 3) accepts the first match it receives that is valid under the current v
  for an open group. "First" is by arrival at the laptop; messages that arrive in the same poll
  pass (section 3.3) count as simultaneous and are taken in (b, i, j) order. Once one is accepted, v
  has changed, so the rest of that pass's matches under the old v are stale.
- A match valid under an older v_f (f < e) is **stale**: recorded, never a solution, even when its
  group is still open (the chain moves one v at a time).
- A match valid under the current v for a solved group is **already solved**: recorded, ignored.
- A claimed match that is not a match under the v it names is **invalid**: recorded.
- A match (e, b, i, j) seen before is a **duplicate** (a retried task re-finding it): recorded, no
  effect.
- Anyone can re-check a finished run from (p, v_0, the keys): solution e+1 is valid iff (i, j, b)
  matches under v_e, group i was open, and v_{e+1} = v_e^b mod p.

### 2.4 Properties the design relies on

1. **Difficulty does not depend on v.** Modelling SHA-1 as random, a try matches a given key with
   probability 2^-D, and some key of group i with probability about M_i·2^-D. With Λ the whole
   fleet's tries/s, the open groups produce solutions at rate Λ·Σ_{i in S} M_i / 2^D, so the time to
   the next swap is exponential with that rate, and swaps slow down as groups close. With equal sizes M
   the whole run needs about (2^D/M)·(1 + 1/2 + ... + 1/N) tries; searching all groups at once costs
   H_N/N of searching them one after another (7.5/1024 for N = 1024).
2. **A swap makes in-flight work obsolete.** v is inside every hashed number, so every try after a
   swap is a new number and saved hashes are worthless (the first draft's weakness is gone). A
   machine that is slow to hear of a swap wastes its tries: with reaction time L, each swap wastes
   about Λ·L tries, and the next solution comes out stale with probability about
   1 - exp(-L·rate), rate as in 1.
3. **No try is repeated under one v.** Tasks cover disjoint exponent ranges and a task keeps its
   position across a swap (it carries on with its range under the new v). A retried task re-covers
   its range under the v current then: new numbers, unless v has not changed, in which case a
   re-found match is a duplicate.
4. **Cheap to check on the laptop.** y = pow(v_e, b, p) with b of about 47 bits, and one SHA-1.
5. **One swap per round trip.** The referee accepts at most one solution per batch, and a new v
   reaches every machine only after a round trip RTT (match found -> referee -> machines working
   under the new v). With u groups open, the next match comes after about 2^D/(Λ·Σ_{i in S} M_i)
   seconds of search; while that is shorter than RTT, the run advances one swap per round trip
   and every other match found meanwhile is stale. So the run takes about
   Σ_u max(RTT, search time with u groups open), not just the search time: a cheap D makes the
   run **latency-bound**, and adding machines then buys stale matches, not speed. Tries are
   consumed at the full fleet rate either way, so a run's planned work is sized by time x fleet
   rate, not by the expected useful work.

### 2.5 Expected rates and sizes

- **Per-card rate, from the last two benchmarks.** A try is one multiply plus one 5-block SHA-1
  (400 rounds; a `sha1pow` hash is 146), so tries/s = 1 / (1/modmult rate + 1/(sha1pow rate x
  146/400)). RTX 4080: 0.70 Gmodmult/s measured with NVIDIA's CGBN library
  (`research/18-vast-fleet/report.md`; our own Montgomery kernel measured 20-26% slower on the
  cards raced), SHA-1 not measured on a 4080 (scaled from the 4090's 23.7 GH/s by SM count: about
  14 GH/s) -> **about 0.62 G tries/s** (0.49 with our own multiply), at $0.24-0.25/h. The multiply
  is about 88% of a try. RTX 5090 (kernel race, one card): 1.20 Gmodmult/s at $0.78/h -> about
  1.08 G tries/s, 1.8x a 4080's cost per try.
- **The proof of concept (D = 52, N = 1024, M_i about 4096, 2^22 keys in all):** about 2^40·H_1024
  ≈ 8·10^12 useful tries (+9% for sizes spread 3,072-5,120), about 20 minutes of search on twelve
  4080s. The search for the next match is shorter than a round trip until fewer than about 25
  groups are open, so the run is latency-bound (2.4.5): simulated at **about 2.0-2.2 h** with 2 s
  polls on 10-40 machines (10: 2.1 h, 20: 1.9 h, 40: 1.8 h), about **$7.2** for twelve 4080s in
  the lab's own accounting (billed price x 1.10 until listed, boot, 10 min tail per machine). About
  7 matches/s reach the referee, about 50,000 in all, almost all stale or on solved groups.
- **The later D = 64 run, for scale:** 2^52·H_1024 ≈ 3.4·10^16 tries: about 64 days and $3,700 on
  ten 4080s, 36 days and $6,700 on ten 5090s. Not latency-bound (first swap after about 12 min).

## 3. The lab feature: live tasks

Approach A, chosen: **the referee runs inside the laptop's control loop**, and both live paths go
through R2, polled. Approaches considered: section 6.

### 3.1 How a run asks for it

- `lab sweep --embarrassingly-parallel … --referee FILE.py:FUNC` (CLI and MCP, parity test). A run
  with a referee is a **live run**; without one, nothing in this section exists (3.8).
- The referee file is loaded on the laptop like `--verifier`: from the run's code bundle, by path
  and function name, and it must be importable with the standard library alone (it runs inside
  the lab's process; the experiment's own dependencies are not installed there).
- Run-level constants (here D, the groups, the keys and the seeds) reach the referee as the run's **single-valued grid keys**
  (a key with one value across the whole grid), passed as a `params` dict, so the task and the
  referee read the same values from one place. (The builder may pick another mechanism if it keeps
  that property; see 7.)

### 3.2 The referee contract

    def referee(state: dict | None, messages: list[dict], params: dict) -> dict

- Called once at run start with `state=None, messages=[]`: returns the initial state (v_0, every
  group open). Then called with each batch of new messages, in arrival order, and the current state.
- Each message: `{"task_id", "attempt", "machine", "seq", "received_at", "payload"}`. `payload` is
  whatever the task wrote (a JSON object); everything else is the lab's.
- Returns `{"state": dict, "public": dict, "verdicts": [...], "done": bool, "reason": str,
  "summary": dict}`:
  - `state`: the referee's whole state (JSON), kept by the laptop and handed back on the next
    call; never sent to machines;
  - `public`: the part tasks see. **Only a change to `public` makes a new version** and is
    published (3.4); a call that changes only `state` (a stale match counted, say) publishes
    nothing;
  - `verdicts`: one short JSON object per input message (for the log, e.g. accepted / stale /
    invalid and why);
  - `done` + `reason`: the goal is met; the run ends (3.6);
  - `summary`: a small JSON object shown in `lab status` (e.g. groups solved, stale count).
- Must be **pure and deterministic**: same inputs, same outputs; it keeps no state of its own.
  This is what lets a restarted loop carry on (3.7) and anyone replay the log.
- A referee that raises, returns a malformed value or takes longer than its budget (10 s per call)
  is a **local fault**, handled like a verifier fault today: no strike against any machine, and
  the run stops (on the safe side).

### 3.3 Up: a message from a running task to the referee

1. The task appends one JSON object per line to the file named by **`LAB_LIVE_OUT`** (inside its
   `LAB_RUN_DIR`). Limits: each line <= 4 KB, at most 1000 messages per attempt; over a limit, the
   worker drops the excess and notes it (the task is not killed).
2. The worker, while the task runs, checks that file at least once a second. When it has new
   complete lines, it uploads the attempt's **outbox** (all of that attempt's messages so far, with
   sequence numbers) to `fleet/<run>/live/out/<task_id>/<attempt>.json` through a pre-signed PUT
   link carried in the assignment, overwriting the previous one. It uploads once more when the
   task ends, before the result.
3. The loop reads the outbox of every attempt in flight **every 2 s** (decided by the user), in a
   live-only pass beside the 5 s result poll (`RESULT_POLL_S`), skipping unchanged ones (ETag); with
   8 concurrent reads at about 0.4 s, that holds up to about 30 machines. New messages, identified by
   (task_id, attempt, seq) and payload (3.3.4), go to the referee **at once**, in a hand-off-style
   tick that never calls a provider. One poll pass is one batch.
4. Each message is given to the referee **exactly once** across the run, restarts included (3.7).
   A message's identity is (task_id, attempt, seq), where **seq is its line number in
   `LAB_LIVE_OUT`**. That file sits in `LAB_RUN_DIR`, so it also comes back in the result archive;
   at a result the loop reads it from there with the same numbering, which delivers any message the
   outbox missed and never one twice. Messages that mean the same thing across attempts (a retried
   task re-finding a match) are the referee's to recognise, not the lab's.
   **Amended 2026-12-22 (re-run seq reuse):** a worker that restarts before its result is
   delivered runs the same (task, attempt) again from scratch and numbers its lines from 1 again,
   and its outbox replaces the first run's. So (task_id, attempt, seq) alone is not unique: a
   message's identity is (task_id, attempt, seq) **plus the SHA-256 of its payload's canonical
   JSON** (recorded as `payload_sha256` in each `call` line of `live/log.jsonl`). The same ident
   with the same payload is a re-read and never goes twice; the same ident with another payload
   is a new message, delivered once and counted (`rerun_messages` in `live/state.json`). A
   referee may therefore see one (task_id, attempt, seq) twice with different payloads and must
   not deduplicate on that key alone: it deduplicates on what a message claims (powchain:
   (e, b, i, j)). A `call` line from before the amendment (no digests) keeps its idents delivered
   whatever the payload.

### 3.4 Down: the live state from the referee to every running task

1. When the referee's `public` part changes, the loop assigns it the next **version** (0, 1, 2,
   ...) and writes `fleet/<run>/live/state.json` = `{"version", "public", "published_at"}`, before
   it does anything else that tick. The initial state (version 0) is written before the first machine is
   rented.
2. Every worker of a live run reads that object through a pre-signed GET link in its assignment
   **every 2 s while a task runs**, and once right before starting a task. `--live-poll-s`
   (default 2, at least 1) sets both this interval and the loop's outbox pass (3.3); the worker's
   own file check stays at most 1 s, and at most half the interval.
3. When the version is newer than the one it holds, the worker atomically replaces the file named
   by **`LAB_LIVE_IN`** (write a temporary file, then rename) with the same JSON. A task starts with
   that file already present.
4. The task reads `LAB_LIVE_IN` between its own units of work (for powchain: between kernel
   launches of about 0.5 s). How often is the experiment's choice; the guide recommends <= 1 s.

Expected round trip with these numbers: about 6-7 s typical, under 10 s at worst (worker file check
up to 1 s + PUT about 1.5 s + up to 2 s loop poll + referee + PUT about 1.5 s + up to 2 s worker poll
+ up to 0.5 s launch).

### 3.5 Timing is measured, on one clock

The point of the benchmark is to measure the live paths, so they must be timed:

- **Down latency** per (machine, version): from the laptop's publish to the task's first try under
  the new state.
- **Up latency** per message: from the task writing it to the referee's verdict.
- Machines' and the laptop's clocks differ. All times are put on **R2's clock**: every R2 response
  carries a `Date` header; the laptop and each worker record the offset between their clock and
  R2's, and report times on R2's clock. One-second resolution is enough at these scales.
- The worker records when it saw each version; the task reports when it switched (as a message
  or in its result). The lab writes the timings to the run's `live_log.jsonl` (3.7) and reports
  per-machine and per-provider medians and maxima in `lab status` (`live` block) and in the run
  files.

### 3.6 How a live run ends

- `done: true` from the referee: the run stops the way a cancel does today (every live machine
  destroyed at once, without waiting for running tasks; the same teardown and confirmations), but
  ends **`succeeded`** with `end_reason` "goal reached: <reason>; k/n tasks verified, the rest not
  needed". Unfinished tasks stay unverified in the run state and are reported as not needed;
  they are neither failed nor retried. Results that arrive after `done` are not verified. The
  machines' billing up to their destruction is counted as usual (billing tail included), inside the
  budget.
- Every other end stays as today: budget, cancel, a referee fault (`failed`, with the fault named).
- Every task verified but no `done` (the planned work ran out first): `failed`, `end_reason`
  "goal not reached: all n tasks verified; <the referee's summary>". My call: `succeeded` would
  read as "every group solved".
- `lab status` gains a `live` block: version, messages received, the referee's `summary`, and the
  latency figures.
- The goal-based end gives the lab the "stop at the first hit" it lacked (G3 report): a referee
  that returns `done` on the first valid match.

### 3.7 Persistence and restarts

- The laptop keeps `runs/<run>/live/state.json` (current version) and `runs/<run>/live/log.jsonl`
  (one line per referee call: the message ids, verdicts, the new version and the timings), and
  mirrors both to R2 like the run's other state.
- A restarted loop loads the current state and the set of message ids already given to the
  referee, re-reads the outboxes, and carries on. Because the referee is pure, the log can be
  replayed to check it.
- The watcher needs no code change: it ends machines of a silent loop as today, and live runs
  follow the same watcher rules as static ones (required only when the run includes Salad). It
  must run this lab version, since a live run's spec carries a new field (section 8); the
  evaluation redeploys it (section 5). A live run whose loop is down simply stops swapping;
  machines keep working on the last v until their dead-man ends them.

### 3.8 Static runs are untouched

A run without `--referee` makes no extra R2 calls, writes no live files, and its decisions are
**byte-identical** to today's (pinned by a test, like the priors feature). Tasks of a static run see
neither `LAB_LIVE_IN` nor `LAB_LIVE_OUT`.

### 3.9 Trust

- Machines still hold only pre-signed links: one GET for the live state, one PUT for their own
  outbox per attempt. They cannot write the live state or another attempt's outbox.
- Messages are untrusted input: size limits (3.3), parsed as JSON objects only, and redacted and
  sanitised before any *human* log, like every other text the loop logs. `live/log.jsonl` (and its
  R2 chunks, `state.json`'s tail and `referee.json`) is a data record, not a human log: each call
  line keeps the delivered payloads verbatim (`payloads`, JSON, ASCII-escaped, each at most 4,096
  bytes), so a message the referee ignores (powchain's per-epoch `stat` lines) can still be read
  after the run. The same bytes are already in the R2 outboxes and archives. The referee checks
  every claim itself (for powchain: it recomputes the match).
- The referee is the experiment's code running on the laptop, the same trust as `--verifier`.

## 4. `experiments/powchain`

Its own uv project, like the other two (does not depend on `laboratory` or on the other
experiments). Its `derive.py` (stdlib only, imported by the task, the referee and the verifier)
derives p, v_0 and the keys; tests pin that p is prime and a known answer for one seed.

- **Entrypoint** `powchain.py`, keys: `work` (W, tries per task), `chains` (J), `difficulty` (D),
  `groups` (N), `group_size` (one M for every group, or `lo-hi`: each group's size drawn from
  `key_seed`, uniform in [lo, hi]),
  `prime_seed`, `key_seed`, `backend=gpu|cpu`. Task seed s covers b in [1 + s·W, 1 + (s+1)·W).
- **Live:** reads `public` = `{"swaps": e, "v": <hex>}` from `LAB_LIVE_IN`; without `LAB_LIVE_IN`
  (a static run, a probe, a test) it uses v_0, so it also runs as an ordinary task. It re-reads
  the file between kernel launches; on a newer v it recomputes every chain's y = v^b at the
  chain's current exponent (one `pow` per chain, on the GPU) and carries on. On each match it
  appends `{"type": "hit", "swaps": e, "b", "group": i, "key": j, "digest"}` (plus its found time)
  to `LAB_LIVE_OUT` and keeps scanning.
- **GPU kernel**, combining `montmul.cu` and `sha1pow.cu`:
  - the multiplier is kept in Montgomery form, v̂ = v·R mod p (R = 2^2048), and the chain value in
    normal form: MonPro(y, v̂) = y·v̂·R^-1 = y·v mod p, so one Montgomery product per step gives
    the next normal value directly; it must be fully reduced to [0, p) before hashing; v̂ is
    recomputed at every swap;
  - SHA-1 message word i is limb 63 - i of the 64 little-endian 32-bit limbs (no byte swaps); the
    fifth block is the constant padding block (0x80000000, zeros, length 2048), so its message
    schedule is a constant;
  - the match test looks up h's last D bits (from h3, h4) in a table of every key's last D bits:
    2^22 entries in the proof of concept, 32 MB, too big for shared memory. It lives in global
    memory (a 4080's L2 is 64 MB) behind a cheap pre-filter, such as a bitmap indexed by low bits
    of h; the table never changes during a run. Its cost per try is measured by the probe;
  - the multiply is our own Montgomery kernel or CGBN, whichever the builder can fuse with the
    hash; the probe measures both rates against 2.5.
- **CPU reference** (`backend=cpu`) in Python: the local tests and the verifier's ground truth.
  GPU code runs only on rented machines; local runs use tiny `work`.
- **Result and verification** (commit-then-sample, as in `sha1pow`): `result.json` carries
  `digest_xor` (XOR of every try's h), 64 sampled tries chosen from (seed, `digest_xor`) with their
  digests, every match, and the switch log (swap number e, v_e, the first step checked under it).
  `verify.py:check` (stdlib) recomputes the samples and the matches (one `pow` each) under the v the
  switch log gives for their step, and checks the log starts at v_0.
- **Referee** `referee.py:referee` (stdlib): implements 2.3. `public` = `{"swaps", "v"}`; `state`
  adds the solutions log, the open groups, every v so far, the matches already seen **under the
  current v** (a duplicate under an older v is stale anyway, so the set resets at each swap and
  the state stays small at 50,000 messages) and counts of stale, already-solved, invalid and
  duplicate matches. It computes a key from its seed when it needs it rather than holding 2^22. `done` when no group is open. It may cache
  p and the keys in memory between calls, as long as its outputs depend only on its inputs. Plus a
  stand-alone `check_chain.py` that re-checks a finished run's solutions from v_0.

## 5. The proof-of-concept series

**Purpose (the user's):** prove the code end to end, check the estimates of 2.5 against
measurements, find and fix bugs, and learn what makes runs faster and cheaper, as input to the
D = 64 phase. Each run answers one question; fixes go in between runs.

Common to every run unless it says otherwise: image `nvidia/cuda:12.8.1-base-ubuntu24.04` (needed
for RunPod, see the multi-provider findings); a fixed fleet, `--accelerators RTX4080:1` (fixed mode
takes one model; the 4080 SUPER measured the same rate, so if 4080 offers are short at launch a run
may name `RTX4080S` instead); N = 1024, `group_size=3072-5120` (mean 4096); 2 s live polls; tasks
sized by time, about twice what the fleet consumes in the predicted run time (unused tasks cost
nothing); at a goal the machines stop at once (3.6). Run budgets are about 1.4x the expected spend,
so a budget stop means the estimates were badly wrong.

| # | Run | Question it answers | Expected | `--budget` |
|---|---|---|---|---|
| 0 | One RTX 4080 each on Vast, RunPod and Salad, short live runs at a tiny scale | the GPU kernel against the CPU reference; the try rate; the key lookup's cost; our multiply against CGBN; the live paths and the timing on each provider; Salad's first live use (billing start and stop, restarts, its $0 stop) | about $1.50 | $1 each |
| 1 | **The baseline:** D = 52, `--machines 12`, `vast,runpod`, 400 tasks of 2^38 tries (about 7.4 min each) | every prediction below, and the bugs | 2.0-2.2 h, about $7.2 | $10 |
| 2 | Run 1 again after its fixes | whether the fixes worked | about $7 | $10 |
| 3 | D = 52, `--machines 30`, `vast,runpod,salad` (Salad at `batch` priority) | the loop at 2.5x the message traffic, near the outbox pass's limit (3.3); Salad in a live run; mixed providers | 1.8-1.9 h, about $16 | $22 |
| 4 | Run 1 with `--live-poll-s 1` | what faster polling buys (simulated 2.04 h -> 1.81 h) | about $6.5 | $9 |
| 5 | **D = 56**, `--machines 12`, `vast,runpod`, about 700 tasks of 2^39 tries | hashing becomes most of the cost (74% of tries useful, against 17% at D = 52), as it will be at D = 64; the rate and the tail of the swap times over a 7 h run | about 7.3 h, $24 | $32 |

About $62 expected; what is left pays for repeats after fixes. Run 5 needs the laptop awake for
about 7 hours (the referee runs there). If Salad fails run 0, run 3 goes ahead on Vast and RunPod
and the report says why. The order after run 2 may change with what runs 1-2 teach; the questions
stay.

- **Predictions the report checks (run 1, and the others where they apply):** tries/s per card
  (0.49-0.62 G on a 4080); round trip per swap and its parts (up about 3 s, referee, down about
  3 s); run time; spend in the lab's accounting; matches (about 50,000 at D = 52: 1,024 solutions,
  the rest stale or on solved groups); the loop's outbox pass time (about 0.6 s of 2 s at 12
  machines, about 1.5 s at 30).
- **Report** (`research/20-live-tasks/`): each prediction against its measurement, run by run; the
  solutions logs; where a swap's time goes; tries/s and $ per try per card and provider; the whole
  spend; bugs found and fixed; what to change for D = 64.
- **Hard cap: $100 for all live spending of this phase**, the probes and the watcher droplet
  included. Before each run, its `--budget` must fit what is left of the cap; stop and report if
  the next step would pass it. The budget is the go-ahead: no further approval is needed to spend
  inside it.
- The fleet watcher is redeployed from this version (`deploy/fleet-watcher/deploy.sh`, about 2 min)
  before the first run that needs it (Salad requires a fresh watcher heartbeat; every run uses it)
  and deleted after the last one, as in the multi-provider live test.

## 6. Approaches considered

- **A. The referee in the laptop's loop (chosen).** Reuses the hand-off path and pre-signed links;
  the laptop stays the only judge and the only holder of keys. Round trip about 6-7 s with 2 s
  polls. The chain pauses while the loop is down.
- **B. Machines referee each other through R2** (compare-and-swap on a shared "latest v"
  object). About 1-3 s and no laptop in the hot path, but machines would need write access to a
  shared object, one bad box could break the chain, and forks need handling: a change in how the
  lab trusts machines.
- **C. The referee on the watcher droplet.** Survives a sleeping laptop, but turns a once-a-minute
  safety net into a second controller (two deciders for one run), needs the experiment's code on
  the droplet, and makes the droplet mandatory.

A's two poll intervals can be shortened if its reaction time turns out to matter; B or C remain
possible later.

## 7. Goals, non-goals, anti-goals

**Goals:** live tasks as a general fleet feature (any experiment, any provider the fleet supports);
powchain as its first user; the proof-of-concept series on Vast, RunPod and SaladCloud with
measured swap times, staleness and round trips; a report that checks every estimate and says what
to change.

**Non-goals:**
- reaction times below the polling floor (no push connections, no sockets to the laptop);
- referees anywhere but the laptop (B, C);
- the D = 64 run and the changes it needs (the next phase, its own design);
- a goal-aware cost projection in the optimiser (the proof of concept uses a fixed fleet, which rents
  `--machines` and works until the goal or the budget);
- protection against cheating machines beyond the referee and verifier re-checking claims (a
  task could, for instance, claim work under a v it was never sent);
- rotating a set of v values (the user's idea for the D = 64 phase);
- live state shared between runs.

**Anti-goals (it fails even if it works):**
- a live run that weakens teardown, the budget, the dead-man or the watcher;
- any change to a static run's behaviour or R2 traffic;
- a message from a machine that can crash the loop or reach a log unredacted;
- a referee fault that leaves the run running blind.

## 8. Constraints

- Tests never touch real infrastructure (fakes for R2 and providers; conftest refusals). No local
  GPU computation: kernels run only on rented machines; local tests use the CPU reference.
- `ruff check` and `mypy --strict` on `src/lab`; never `ruff format`. CLI/MCP parity.
- Secrets never in the repo, logs or manifests; machines get only pre-signed links.
- Live spending: $100 hard, all of this phase. Do not touch other people's rentals, droplets or runs;
  Vast API calls at least 2 s apart.
- An older lab cannot read a live run's new spec fields: upgrade laptop and watcher together
  (as with the multi-provider fields).

## 9. Left to the builder

File and module layout; message and file field names beyond those fixed above; the exact retry and
back-off of the new R2 calls (follow the existing reads and PUTs); how timings are computed from the
`Date` headers; the kernel's launch geometry and autotune; how the key table is searched; the CPU reference's
speed; the task size within "about 2^38 tries"; the referee `params` mechanism if a simpler one keeps the task and the
referee reading the same values.
