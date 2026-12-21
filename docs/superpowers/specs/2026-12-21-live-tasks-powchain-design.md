# Live tasks and the key-group proof of work (powchain): design

Status: draft for the user's approval (2026-12-21; benchmark reformulated by the user on review).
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
referee runs in the **control loop on the computer that starts the run** (approach A below); **$10
budget** for all live spending of this work.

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
   H_N/N of searching them one after another (4.5/50 for N = 50).
2. **A swap makes in-flight work obsolete.** v is inside every hashed number, so every try after a
   swap is a new number and saved hashes are worthless (the first draft's weakness is gone). A
   machine that is slow to hear of a swap wastes its tries: with reaction time L, each swap wastes
   about Λ·L tries, and the next solution comes out stale with probability about
   1 - exp(-L·rate), rate as in 1.
3. **No try is repeated under one v.** Tasks cover disjoint exponent ranges and a task keeps its
   position across a swap (it carries on with its range under the new v). A retried task re-covers
   its range under the v current then: new numbers, unless v has not changed, in which case a
   re-found match is a duplicate.
4. **Cheap to check on the laptop.** y = pow(v_e, b, p) with b of about 30 bits, and one SHA-1.

### 2.5 Expected cost (from measured rates)

- Measured: RTX 4080 / 4080S 0.70 Gmodmult/s at $0.22-0.25/h; Titan Xp 0.08 at $0.048/h
  (`research/18-vast-fleet/report.md`). SHA-1 over 5 blocks is estimated from `sha1pow`'s measured
  146-round rates at about 2.7x their cost: roughly 7-10x the multiply rate on Ada cards (estimate;
  the probe measures it), and the key lookup is a few shared-memory reads. So tries/s ≈ the modmult
  rate, a little lower: Λ ≈ 7·10^9 on 10 RTX 4080s.
- D = 48, M = 64: one open group yields a solution every 2^42 tries, about 10.5 min on that fleet.
- N = 50 (the review page's pick; 20 is the alternative): first swap after about 13 s, the last
  group alone about 10.5 min; the whole run 2^42·H_50 ≈ 2.0·10^13 tries, about 47 min and $1.90 of
  4080 time, plus boot and billing tails. About 225 reported matches (every key counts, so most are
  on solved groups), about 5-10 stale with a 5 s poll. With N = 20: about 38 min and $1.50, but only
  about 1-2 stale expected and an 18-41% chance of none, so the stale path might go unmeasured.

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
3. The loop reads the outbox of every attempt in flight in the same **5 s poll** that already reads
   result records (`RESULT_POLL_S`), skipping unchanged ones (ETag). New messages, identified by
   (task_id, attempt, seq), go to the referee **at once**, in a hand-off-style tick that never
   calls a provider. One poll pass is one batch.
4. Each message is given to the referee **exactly once** across the run, restarts included (3.7).
   A message's identity is (task_id, attempt, seq), where **seq is its line number in
   `LAB_LIVE_OUT`**. That file sits in `LAB_RUN_DIR`, so it also comes back in the result archive;
   at a result the loop reads it from there with the same numbering, which delivers any message the
   outbox missed and never one twice. Messages that mean the same thing across attempts (a retried
   task re-finding a match) are the referee's to recognise, not the lab's.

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
  sanitised before any log, like every other text the loop logs. The referee checks every claim
  itself (for powchain: it recomputes the match).
- The referee is the experiment's code running on the laptop, the same trust as `--verifier`.

## 4. `experiments/powchain`

Its own uv project, like the other two (does not depend on `laboratory` or on the other
experiments). Its `derive.py` (stdlib only, imported by the task, the referee and the verifier)
derives p, v_0 and the keys; tests pin that p is prime and a known answer for one seed.

- **Entrypoint** `powchain.py`, keys: `work` (W, tries per task), `chains` (J), `difficulty` (D),
  `groups` (N), `group_size` (M for every group, or a comma-separated list of N sizes),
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
  - the match test looks up h's last D bits (from h3, h4) in a table of every key's last D bits,
    N·M entries (3,200 in the evaluation), held in shared memory; the table never changes during a
    run.
- **CPU reference** (`backend=cpu`) in Python: the local tests and the verifier's ground truth.
  GPU code runs only on rented machines; local runs use tiny `work`.
- **Result and verification** (commit-then-sample, as in `sha1pow`): `result.json` carries
  `digest_xor` (XOR of every try's h), 64 sampled tries chosen from (seed, `digest_xor`) with their
  digests, every match, and the switch log (swap number e, v_e, the first step checked under it).
  `verify.py:check` (stdlib) recomputes the samples and the matches (one `pow` each) under the v the
  switch log gives for their step, and checks the log starts at v_0.
- **Referee** `referee.py:referee` (stdlib): implements 2.3. `public` = `{"swaps", "v"}`; `state`
  adds the solutions log, the open groups, every v so far, the matches already seen and counts of
  stale, already-solved, invalid and duplicate matches. `done` when no group is open. It may cache
  p and the keys in memory between calls, as long as its outputs depend only on its inputs. Plus a
  stand-alone `check_chain.py` that re-checks a finished run's solutions from v_0.

## 5. The evaluation run

- Providers `vast,runpod`, image `nvidia/cuda:12.8.1-base-ubuntu24.04` (needed for RunPod, see
  the multi-provider findings), `--optimize --max-machines 10`, `--budget 8`.
- D = 48, N = 50 groups of M = 64 keys. Total work **3x the expected** 2^42·H_50 tries, in tasks of
  about 2^38 tries (about 6.5 min on an RTX 4080): about 216 tasks. The chance that 3x is not enough
  is under 0.01% (simulated; 2x would miss 0.5% of the time). The optimiser plans for finishing
  every task (about $5.70 at 4080 prices), which keeps it inside the budget and lets it choose fast
  cards.
- Before it: one short probe run per backend path to check the GPU kernel against the CPU
  reference and measure the rate (about $0.20).
- Report (`research/20-live-tasks/`): the solutions log; swap times against the exponential with
  rate Λ·M·|S|/2^D; stale, already-solved, invalid and duplicate matches; up and down latency per
  machine and provider; tries/s and $ per try per card; $ per solution; the whole spend.
- **Hard cap: $10 for all live spending of this work**, probes and the watcher droplet included.
  Stop and report if the next step would pass it.
- The live runs are part of this work: the user's $10 budget is the go-ahead, and no further
  approval is needed to spend inside it. If a run hits its budget before every group is solved, it
  ends as budget runs do today; the report covers what it got, and there is no automatic retry.
- The fleet watcher is redeployed from this version (`deploy/fleet-watcher/deploy.sh`, about 2 min)
  before the main run and deleted after it, as in the multi-provider live test.

## 6. Approaches considered

- **A. The referee in the laptop's loop (chosen).** Reuses the hand-off path and pre-signed links;
  the laptop stays the only judge and the only holder of keys. Reaction time about 5-10 s, set by
  polling. The chain pauses while the loop is down.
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
powchain as its first user; a live run on Vast + RunPod with measured swap times, staleness and
reaction times; a written report.

**Non-goals:**
- reaction times below the polling floor (no push connections, no sockets to the laptop);
- referees anywhere but the laptop (B, C);
- a goal-aware cost projection in the optimiser (it still plans for every task; the evaluation
  sizes the work so that is harmless);
- protection against cheating machines beyond the referee and verifier re-checking claims (a
  task could, for instance, claim work under a v it was never sent);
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
`Date` headers; the kernel's launch geometry and autotune; how the key table is searched; the CPU reference's
speed; the task size within "about 2^38 tries"; the referee `params` mechanism if a simpler one keeps the task and the
referee reading the same values.
