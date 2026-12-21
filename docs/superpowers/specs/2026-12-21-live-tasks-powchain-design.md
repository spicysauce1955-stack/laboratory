# Live tasks and the multiply-hash-XOR proof-of-work chain: design

Status: draft for the user's approval (2026-12-21). Builds on the merged fleet work (Vast, RunPod,
SaladCloud fleets and the fleet watcher, PRs #26 and #27).

## 1. Intent

The user wants a benchmark that combines the two existing ones, the 2048-bit modular
multiplication benchmark (`experiments/modmult`) and the SHA-1 proof-of-work benchmark
(`experiments/sha1pow`), into one blockchain-like proof of work. In their words: "multiply then
hash ... lets also xor the results and only then check for zeros. the xored value will change once
in a while. this way we can check for non static tasks."

The point is the last sentence. Today every fleet task is **static**: it gets its inputs once at
start and reports once at its end. This benchmark needs tasks that **change while they run**: a
value every running task uses (the XOR value) changes whenever any task finds a hit, like a new
block in a blockchain. So the work is two things:

1. **A lab feature: live tasks.** Two live paths for a running fleet task: messages up from the
   task to the run's control loop, mid-task; and a shared value down from the loop to every running
   task. The decision of what a message means is the experiment's, supplied as a **referee**
   function, the way a run already supplies a verifier.
2. **A benchmark: `experiments/powchain`**, the first user of live tasks, and a live evaluation run
   on the fleet.

Decided by the user in conversation: the multiply-hash-XOR-check rule; the XOR value changes **on
every accepted hit, like a blockchain** (not on a clock); the referee runs in the **control loop
on the computer that starts the run** (approach A below); **$10 budget** for all live spending of
this work.

"The laptop" below means the computer the run is started from, where the fleet's control loop
runs in the background (`python -m lab.fleet.loop <run_id>`).

## 2. The benchmark, formally

### 2.1 Fixed for a run

| Symbol | Meaning |
|---|---|
| m | 2048-bit odd modulus. With a the multiplier, `(m, a) = derive_modulus_and_multiplier(modulus_seed, 2048)` from `experiments/modmult/derive.py` (the same m and a the modmult benchmark uses). |
| a | the multiplier, 2 <= a < m |
| R | 2^2048 (the Montgomery radix) |
| ⟨y⟩ | y in [0, m) written as exactly 256 bytes, big-endian |
| H | SHA-1, output read as a 160-bit big-endian integer (the usual hex digest, read as a number) |
| d | difficulty in bits; "the last x bytes are zero" is d = 8x. 1 <= d <= 64. |
| E | the number of blocks that ends the run (the goal) |
| K_e | the XOR value at chain height e (160 bits) |

### 2.2 Work: chains of multiplications

Chain j (a global index over the whole run) starts at s_j and multiplies by a at each step:

    y(j, 0)   = s_j                     s_j derived from (number_seed, j), uniform in [2, m)
    y(j, n+1) = a · y(j, n) mod m       so  y(j, n) = s_j · a^n mod m

A **try** is one pair (j, n). It costs one 2048-bit modular multiplication and one SHA-1 of 256
bytes (4 message blocks plus 1 padding block = 5 compression calls; the whole message changes
every try, so no midstate is reusable, unlike `sha1pow`).

### 2.3 Check: hash, XOR, zeros

    D(j, n, e) = H(⟨y(j, n)⟩) ⊕ K_e
    hit  ⇔  D(j, n, e) mod 2^d = 0          (the last d bits of D are zero)

Each try is checked against the K the task holds at the moment the try is checked.

### 2.4 The chain of blocks

    K_0      = H("powchain-genesis:" ‖ modulus_seed ‖ ":" ‖ number_seed)      (ASCII decimal)
    K_{e+1}  = H(K_e ‖ j ‖ n ‖ H(⟨y(j, n)⟩))
               K_e and the digest as 20 bytes, j and n as 8 bytes each, big-endian (56 bytes)
               where (j, n) is the hit accepted as block e+1

- The referee (section 3) accepts, as block e+1, the first hit it receives that is valid under
  K_e. "First" is by arrival at the laptop; hits that arrive in the same poll pass (section 3.4)
  count as simultaneous and are taken in (j, n) order.
- A hit valid under an older K_f (f < e) when it arrives is a **stale block**: recorded, not part
  of the chain. A hit valid under no K the run has published is **invalid**: recorded.
- The run's goal: E accepted blocks. Then the run ends `succeeded` (section 3.6).
- Anyone can re-check the whole chain from K_0 and (m, a, number_seed): block e+1 is valid iff
  its (j, n) gives a hit under K_e and K_{e+1} follows from it.

### 2.5 Properties the design relies on

1. **Difficulty does not depend on K.** Modelling SHA-1 as random, P(hit) = 2^-d per try for any
   K_e; a hit means the last d bits of H equal the last d bits of K_e. Expected tries per block
   2^d; block time is exponential with mean T = 2^d / Λ, where Λ is the whole fleet's tries/s.
2. **A change invalidates in-flight work.** A hit under K_e is a hit under K_{e+1} with
   probability 2^-d, so a task that is slow to pick up a new K wastes its tries. With reaction
   time L (a change published -> a machine checking against it), each change wastes about Λ·L
   tries, and a block comes out stale with probability about L / T.
3. **No try is repeated, except on a retry.** Chains do not depend on K, so a change moves only
   the target; tasks never recompute. Each (j, n) is checked once, against one K, unless its task
   is retried: the retry re-checks its tries against the K current then, which is still a fresh
   2^-d chance per check. A retry can re-find a hit an earlier attempt reported; the referee treats
   that as a duplicate (section 4).
4. **Cheap to check on the laptop.** y(j, n) = s_j · pow(a, n, m) mod m: one `pow` with an
   exponent of about 22 bits per checked try; the chain is never replayed.
5. **Known weakness, accepted (non-goal):** because K enters only at the end, saved hashes could
   be re-checked against a new K for free. Harmless for a cooperative benchmark; real proof of
   work would feed K into the input.

### 2.6 Expected cost (from measured rates)

- Measured: RTX 4080 / 4080S 0.70 Gmodmult/s at $0.22-0.25/h; Titan Xp 0.08 at $0.048/h
  (`research/18-vast-fleet/report.md`). SHA-1 over 5 blocks is estimated from `sha1pow`'s measured
  146-round rates at about 2.7x their cost: about 1.8 G/s on a Titan Xp (the multiply is ~95% of a
  try) and roughly 7-10x the multiply rate on Ada cards (estimate; the probe measures it). So tries/s ≈ the modmult rate, a little lower.
- d = 40: 2^40 = 1.1e12 tries per block: about 2.6 min on 10 RTX 4080s and about $0.10 per block
  on 4080s ($0.18 on Titan Xps: the multiply makes the Ada cards the better value, the opposite
  of `sha1pow`).
- E = 20 blocks: about 1 hour and about $2 on such a fleet, plus boot and billing tails.

## 3. The lab feature: live tasks

Approach A, chosen: **the referee runs inside the laptop's control loop**, and both live paths go
through R2, polled. Approaches considered: section 6.

### 3.1 How a run asks for it

- `lab sweep --embarrassingly-parallel … --referee FILE.py:FUNC` (CLI and MCP, parity test). A run
  with a referee is a **live run**; without one, nothing in this section exists (3.8).
- The referee file is loaded on the laptop like `--verifier`: from the run's code bundle, by path
  and function name, and it must be importable with the standard library alone (it runs inside
  the lab's process; the experiment's own dependencies are not installed there).
- Run-level constants (here d and E) reach the referee as the run's **single-valued grid keys**
  (a key with one value across the whole grid), passed as a `params` dict, so the task and the
  referee read the same values from one place. (The builder may pick another mechanism if it keeps
  that property; see 7.)

### 3.2 The referee contract

    def referee(state: dict | None, messages: list[dict], params: dict) -> dict

- Called once at run start with `state=None, messages=[]`: returns the initial state (K_0, height
  0). Then called with each batch of new messages, in arrival order, and the current state.
- Each message: `{"task_id", "attempt", "machine", "seq", "received_at", "payload"}`. `payload` is
  whatever the task wrote (a JSON object); everything else is the lab's.
- Returns `{"state": dict, "public": dict, "verdicts": [...], "done": bool, "reason": str,
  "summary": dict}`:
  - `state`: the referee's whole state (JSON), kept by the laptop and handed back on the next
    call; never sent to machines;
  - `public`: the part tasks see. **Only a change to `public` makes a new version** and is
    published (3.4); a call that changes only `state` (a stale hit counted, say) publishes
    nothing;
  - `verdicts`: one short JSON object per input message (for the log, e.g. accepted / stale /
    invalid and why);
  - `done` + `reason`: the goal is met; the run ends (3.6);
  - `summary`: a small JSON object shown in `lab status` (e.g. height, stale count).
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
3. The loop reads the outbox of every attempt in flight in the same **5 s poll** that already reads
   result records (`RESULT_POLL_S`), skipping unchanged ones (ETag). New messages, identified by
   (task_id, attempt, seq), go to the referee **at once**, in a hand-off-style tick that never
   calls a provider. One poll pass is one batch.
4. Each message is given to the referee **exactly once** across the run, restarts included (3.7).
   A message's identity is (task_id, attempt, seq), where **seq is its line number in
   `LAB_LIVE_OUT`**. That file sits in `LAB_RUN_DIR`, so it also comes back in the result archive;
   at a result the loop reads it from there with the same numbering, which delivers any message the
   outbox missed and never one twice. Messages that mean the same thing across attempts (a retried
   task re-finding a hit) are the referee's to recognise, not the lab's.

### 3.4 Down: the live state from the referee to every running task

1. When the referee's `public` part changes, the loop assigns it the next **version** (0, 1, 2,
   ...) and writes `fleet/<run>/live/state.json` = `{"version", "public", "published_at"}`, before
   it does anything else that tick. The initial state (version 0) is written before the first machine is
   rented.
2. Every worker of a live run reads that object through a pre-signed GET link in its assignment
   **every 2 s while a task runs** (`--live-poll-s`), and once right before starting a task.
3. When the version is newer than the one it holds, the worker atomically replaces the file named
   by **`LAB_LIVE_IN`** (write a temporary file, then rename) with the same JSON. A task starts with
   that file already present.
4. The task reads `LAB_LIVE_IN` between its own units of work (for powchain: between kernel
   launches of about 0.5 s). How often is the experiment's choice; the guide recommends <= 1 s.

Expected reaction time with these numbers: about 5 s typical, under 10 s at worst (worker file
check 1 s + upload + up to 5 s poll + referee + PUT + up to 2 s worker poll + up to 0.5 s launch).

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
- `lab status` gains a `live` block: version, messages received, the referee's `summary`, and the
  latency figures.
- The goal-based end gives the lab the "stop at the first hit" it lacked (G3 report): a referee
  that returns `done` on the first valid hit.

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
  evaluation redeploys it (section 5). A live run whose loop is down simply stops making blocks;
  machines keep working on the last K until their dead-man ends them.

### 3.8 Static runs are untouched

A run without `--referee` makes no extra R2 calls, writes no live files, and its decisions are
**byte-identical** to today's (pinned by a test, like the priors feature). Tasks of a static run see
neither `LAB_LIVE_IN` nor `LAB_LIVE_OUT`.

### 3.9 Trust

- Machines still hold only pre-signed links: one GET for the live state, one PUT for their own
  outbox per attempt. They cannot write the live state or another attempt's outbox.
- Messages are untrusted input: size limits (3.3), parsed as JSON objects only, and redacted and
  sanitised before any log, like every other text the loop logs. The referee checks every claim
  itself (for powchain: it recomputes the hit).
- The referee is the experiment's code running on the laptop, the same trust as `--verifier`.

## 4. `experiments/powchain`

Its own uv project, like the other two (does not depend on `laboratory` or on the other
experiments). It carries its own copy of modmult's `derive.py` (the referee and verifier must
import it from inside `experiments/powchain/`), with a test pinning that the copy gives the same
(m, a) as modmult's for a few seeds.

- **Entrypoint** `powchain.py`, keys: `work` (tries per task), `chains` (J), `difficulty` (d),
  `blocks` (E; read by the referee, accepted and ignored by the task), `modulus_seed`,
  `number_seed`, `backend=gpu|cpu`. Task seed s covers chains j in [s·J, (s+1)·J) for steps
  n in [0, N), N = work / J.
- **Live:** reads K and the height from `LAB_LIVE_IN` (`public` = `{"height": e, "K": hex}`); without
  `LAB_LIVE_IN` (a static run, a probe, a test) it uses K_0, so it also runs as an ordinary task.
  It re-reads the file between kernel launches and switches K at a step boundary. On each hit it
  appends `{"type": "hit", "j", "n", "height", "digest"}` (plus its found time) to `LAB_LIVE_OUT`
  and keeps scanning.
- **GPU kernel**, combining `montmul.cu` and `sha1pow.cu`:
  - the multiplier is kept in Montgomery form, â = a·R mod m, and the chain value in normal form:
    MonPro(y, â) = y·â·R^-1 = y·a mod m, so one Montgomery product per step gives the next normal
    value directly; it must be fully reduced to [0, m) before hashing;
  - SHA-1 message word i is limb 63 - i of the 64 little-endian 32-bit limbs (no byte swaps); the
    fifth block is the constant padding block (0x80000000, zeros, length 2048), so its message
    schedule is a constant;
  - the hit test compares the low d bits of (h3, h4) with K's; K's low 64 bits are a launch
    argument.
- **CPU reference** (`backend=cpu`) in Python: the local tests and the verifier's ground truth.
  GPU code runs only on rented machines; local runs use tiny `work`.
- **Result and verification** (commit-then-sample, as in `sha1pow`): `result.json` carries
  `digest_xor` (XOR of every try's H, independent of K), 64 sampled tries chosen from
  (seed, `digest_xor`) with their digests, every hit with its height, and the switch log (height ->
  first step checked under it). `verify.py:check` (stdlib) recomputes the samples and the hits
  (one `pow` each), checks each hit is a hit under the K of its claimed height and that the
  height matches the switch log at that step.
- **Referee** `referee.py:referee` (stdlib): implements 2.4. `public` = `{"height", "K"}`; `state`
  adds `"chain": [blocks]`, the set of (j, n) hits already seen (accepted or stale), and counts of
  stale, invalid and duplicate hits. A hit whose (j, n) it has seen before is a **duplicate**:
  recorded, no effect. `done` at height E. Plus a stand-alone `check_chain.py`
  that re-checks a finished run's chain from K_0.

## 5. The evaluation run

- Providers `vast,runpod`, image `nvidia/cuda:12.8.1-base-ubuntu24.04` (needed for RunPod, see
  the multi-provider findings), `--optimize --max-machines 10`, `--budget 8`.
- d = 40, E = 20. Total work **2x the expected** 20 · 2^40 tries, in tasks of about 2^38 tries
  (about 6.5 min on an RTX 4080): about 160 tasks. The chance that 2x is not enough for 20 blocks
  is about 0.05%. The optimiser plans for finishing every task (about $4 at 4080 prices), which
  keeps it inside the budget and lets it choose fast cards.
- Before it: one short probe run per backend path to check the GPU kernel against the CPU
  reference and measure the rate (about $0.20).
- Report (`research/20-live-tasks/`): the chain; block times against the exponential with mean
  2^d / Λ; stale and invalid blocks; up and down latency per machine and provider; tries/s and $
  per try per card; $ per block; the whole spend.
- If money is left, one repeat at d = 38 (T about 40 s, so L/T about 12%) to see staleness clearly.
- **Hard cap: $10 for all live spending of this work**, probes and the watcher droplet included.
  Stop and report if the next step would pass it.
- The live runs are part of this work: the user's $10 budget is the go-ahead, and no further
  approval is needed to spend inside it. If a run hits its budget before E blocks, it ends as
  budget runs do today; the report covers what it got, and there is no automatic retry.
- The fleet watcher is redeployed from this version (`deploy/fleet-watcher/deploy.sh`, about 2 min)
  before the main run and deleted after it, as in the multi-provider live test.

## 6. Approaches considered

- **A. The referee in the laptop's loop (chosen).** Reuses the hand-off path and pre-signed links;
  the laptop stays the only judge and the only holder of keys. Reaction time about 5-10 s, set by
  polling. The chain pauses while the loop is down.
- **B. Machines referee each other through R2** (compare-and-swap on a shared "latest block"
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
powchain as its first user; a live run on Vast + RunPod with measured block times, staleness and
reaction times; a written report.

**Non-goals:**
- reaction times below the polling floor (no push connections, no sockets to the laptop);
- referees anywhere but the laptop (B, C);
- a goal-aware cost projection in the optimiser (it still plans for every task; the evaluation
  sizes the work so that is harmless);
- protection against cheating machines beyond the referee re-checking claims (2.5.5);
- a live SaladCloud test (no credit; the paths are provider-independent but unverified there);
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
- Live spending: $10 hard, all of this work. Do not touch other people's rentals, droplets or runs;
  Vast API calls at least 2 s apart.
- An older lab cannot read a live run's new spec fields: upgrade laptop and watcher together
  (as with the multi-provider fields).

## 9. Left to the builder

File and module layout; message and file field names beyond those fixed above; the exact retry and
back-off of the new R2 calls (follow the existing reads and PUTs); how timings are computed from the
`Date` headers; the kernel's launch geometry and autotune; the CPU reference's speed; the task size
within "about 2^38 tries"; the referee `params` mechanism if a simpler one keeps the task and the
referee reading the same values.
