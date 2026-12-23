# powchain

Multiply-hash-XOR proof-of-work chain, the workload of the live-tasks proof of concept (spec:
`docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md`, sections 2 and 4). Own uv project
(does not depend on `laboratory` or the other experiments).

One try: `y = v^b mod p` (p a 2048-bit prime from `prime_seed`), `h = SHA-1(y as 256 bytes)`; a
match is `h` agreeing with some key `K^i_j` in its last `difficulty` bits. The shared value `v`
arrives in the file named by `LAB_LIVE_IN` (`{"public": {"swaps": e, "v": "<hex>"}}`) and changes
while tasks run; matches go out as `hit` lines appended to `LAB_LIVE_OUT`. Without `LAB_LIVE_IN`
the task runs on v_0, as an ordinary task.

    LAB_RUN_DIR=/tmp/out LAB_SEED=0 uv run python powchain.py \
        work=256 chains=4 difficulty=8 groups=4 group_size=8 backend=cpu

Keys: `work`, `chains` (work % chains == 0), `difficulty` (1..64), `groups`, `group_size` (`M` or
`lo-hi`), `prime_seed`, `key_seed`, `backend=auto|cpu|gpu`, `launch_s`, `v_mode=chain|rotate`, `rotate_s`,
`mul_impl` and `lookup` (GPU schedules, below; neither changes any output), `stat_every`, `mode=search|measure`
and the measure stop-rule keys `measure_target_matches`, `measure_max_s`, `measure_max_tries` (see
"Measure mode" below). Anything else, or a bad value, exits 1 before any work. `backend=gpu` needs CuPy and a CUDA device (`gpu_powchain.py` + `powchain.cu`, compiled by NVRTC
at start-up); `auto` falls back to the pure-Python CPU path, which is the ground truth. Outputs: `result.json`
(`digest_xor`, 64 samples, matches, switch log), `metrics.jsonl`, `effective_config.json`.

`derive.py` (stdlib only) holds every derivation; `derive_prime` takes 1.1-2.9 s per seed in plain
Python (seeds 0..4: 1.46, 1.18, 2.89, 1.11, 1.13 s). Tests: `uv run pytest -q`; the known-answer
values are self-pinned regression values, not independent references.

GPU path: one thread per internal chain (each user chain is cut into `split` interleaved
sub-chains, so `chains=4096` still fills a card), a 2048-bit modular multiply (`mul_impl`, below), SHA-1 of the 256
bytes, a pre-filter bitmap and a binary search over `keytable.py`'s sorted low-D-bits array. Same
hits, digest_xor and switch semantics as the CPU path (a switch lands on a launch boundary).
The multiplication is selectable (`mul_impl=`, see `gpu_powchain.IMPLS`; default `auto`: `shoup` from sm_86 up, `eo` below): `mont32` (one 64-limb
Montgomery product, the original), `eo`/`eo16` (the same arithmetic with the accumulator in two
pair-aligned lanes, which removes ~300 register moves per row), `r28` (74 x 28-bit limbs, 64-bit
lazy accumulators). `shoup` is a fixed-multiplier product: the per-epoch multiplier w and floor(w*R/p) are precomputed and a step costs about 6,300 wide multiply-adds instead of 8,192, with the q-error corrected by one conditional subtraction (a second only when a warp vote says it may be needed); `shoupf` fuses its two low products (fewer instructions on sm_89, heavy spills on sm_120) and `shoupl` runs them as one two-pass loop (half the code; faster than `shoup` on the 3090 full step, 0.364 vs 0.340 G/s, slower on the Ada and Blackwell cards). On the RTX 3090 (sm_86) shoup's full step lost to eo with the original lookup (0.334 vs 0.395 G/s) and wins with `lookup=pipe_csb_fence` (0.585), so `auto` picks shoup from sm_86 (below that, unmeasured, eo; on sm_86 a task that pins `lookup=plain` or `lookup=fence` keeps eo, which wins there: 0.395 vs 0.334). The choice is a **measurement on a few card models only** (RTX 4080 =
sm_89: +75% on the full step against `mont32`, +22% against `eo`; RTX 5080 = sm_120: +50% / +15%); on any other card
model run `gpu_probe.py` (it compares every impl with `mont32`, check 1 + `check2.impls`) before
relying on it, and pass `mul_impl=mont32` if it is not faster there. All of them return the identical canonical `y*w mod p`; `gpu_probe.py` checks each
against the CPU path and measures each at its own tuned launch config.
`powchain.cu` is also compiled as host C++ in the tests (`tests/host_pc.cpp`, no GPU needed).
The key-table check has its own schedule (`lookup=`, `gpu_powchain.LOOKUPS`; default `auto`, per
architecture and impl in `resolve_lookup`). Every schedule reports the same (chain, step, h):
`plain` (the original: test the pre-filter bit, then multiply); `pipe` (load step k's pre-filter
word before step k's multiply and test it after: the load hides behind the multiply, and ptxas
compiles the step to the no_lookup shape, ~1,150 fewer instructions on sm_86/89); `cs` / `csb`
(evict-first loads of the pre-filter word and the binary search / of the pre-filter word only, so
the random 32 MB table does not displace the step's own lines from a small L2); `fence` (the
binary search starts from a 2^16-row index of the table, `keytable.fence`: ~7 steps in one
512-byte stretch instead of 22 across 32 MB); and their `_` combinations. `auto` for shoup, all
measured in interleaved probe runs (G tries/s, plain -> auto): RTX 3090 (sm_86) `pipe_csb_fence`
0.334 -> 0.585, its no_lookup ceiling (each part alone gives 0.46-0.48; eo's plain 0.395, so
`mul_impl=auto` is shoup from sm_86); RTX 4090 (sm_89) `pipe_fence`
1.156 -> 1.347; RTX 5080 (sm_120) `pipe` 0.807 -> 0.845 (the fence is unmeasured there). eo keeps
`plain` (its lookup costs ~1%). Evict-first costs up to 25% where L2 holds the pre-filter (RTX
4090). `gpu_probe.py` times the schedules (`check2.lookup`, interleaved) and runs check 1 under
each (`check1_lookups`, on a table whose fence buckets hold ~8 rows). Since this change
`check2.impls` times each impl at its own `lookup=auto` schedule (its `lookup` field), so its
speedups over `mont32` include the lookup gain; the per-impl figures above were measured at `plain`.
`gpu_probe.py` is the first run on a rented card: it checks the kernel against the CPU path
(strict equality), then times each variant (`MUL_ONLY`, `HASH_ONLY`, `NO_LOOKUP`, full) at D=52.

Live run, laptop side (all stdlib; `referee.py` and `verify.py` load their own `derive.py` by path
even if another workload's `derive` is already imported in the lab's process):

- `referee.py:referee` (`--referee`): spec 2.3. Recomputes every hit (one `pow`, two SHA-1s) and
  judges it `accepted` / `stale` / `already_solved` / `invalid` / `duplicate` / `ignored`; the
  current-v matches of one batch are taken in `(b, i, j)` order, the first on an open group swaps
  v, the rest of the batch is stale. `public = {"swaps", "v"}`; `done` when every group is solved.
- `verify.py:check` (`--verifier`): recomputes the 64 samples and every match under the v the
  switch log puts in force at their step, the sample indices from `digest_xor`, and holds a task
  that started without `LAB_LIVE_IN` to v_0 (R-P5). When the run's `fleet_spec.json` is within 4
  directories above the result (the loop's `.staging/<task>-<attempt>-<uuid8>/files`, or
  `tasks/<task>`), the result must also be its task's: same seed, and `work`, `chains`,
  `difficulty`, `groups`, `group_size`, `prime_seed`, `key_seed` as that task's overrides (else
  the defaults); without a spec it checks self-consistency only. Every number is bounded before
  any work (`MAX_*`: 2^16 groups of <= 2^16 keys, 2^20 chains, 2^16 matches) and at most 4 runs'
  p are cached.
- `python check_chain.py runs/<run_id> [key=value ...]`: after the run, re-derives every solution
  from v_0 (each group once, N solutions iff done) and checks every v in every task's switch log
  is the chain's (`foreign_v`). Params come from the task results unless given. Exit 0/1.

Referee cost at the POC parameters (2048-bit p, 1024 groups of 3072-5120 keys, b ~ 2^47; D=8 so
64 valid hits could be built by brute force; this laptop, 2026-12-21): the first call (deriving p)
1.46 s; a call with 64 hits 25 ms (0.44 ms per `pow`); the same with 1023 groups solved 29 ms, its
state then 1.8 MB of JSON. The budget is 10 s per call; the POC delivers about 7 hits/s.

## Rotate mode (`v_mode=rotate`)

The default (`v_mode=chain`) is the chain above: each accepted match changes v for everyone, and
the new v reaches the machines a round trip later (work done in that window is `stale`). Rotate
mode removes that: every epoch has its own v, derived from the epoch number alone, and each
machine switches on its own clock. Epoch `e = floor(unix_time / rotate_s)` and
`v_e = 2 + SHAKE-256("powchain-v:<key_seed>:<e>", 256 bytes) mod (p - 3)`, so a v never repeats
(user decision 2026-12-21). Nothing a match does changes what anyone searches, and nothing waits
on the round trip.

- Param: `rotate_s` (seconds, default 30). `v_mode` defaults to `chain`; chain-mode outputs are
  unchanged byte for byte.
- Tasks read the epoch where they re-read `LAB_LIVE_IN` (CPU every 1024 steps, GPU once per launch);
  a higher epoch is a switch (record `{"epoch", "v", "first_step", "at"}`, every chain restarts at
  its current exponent via the existing `pc_pow` path, no kernel change). Hits carry `epoch`
  instead of `swaps`. The task reads `public.solved_hex` from `LAB_LIVE_IN` only to skip writing
  hits on groups already solved; every key is still checked.
- Referee: recomputes each claim under `v_e` and answers `accepted` / `already_solved` /
  `duplicate` / `invalid` (including a real match claimed under the wrong epoch) / `ignored`;
  there is no `stale`. Claims of one call are taken in `(e, b, i, j)` order.
  `public = {"mode": "rotate", "solved": n, "solved_hex": ...}`.
- `verify.py` re-derives samples and hits under the epoch the switch log puts in force; the
  result carries `v_mode`/`rotate_s` (the run spec's overrides must agree). `check_chain.py`
  re-derives every solution under its epoch's v and checks every v in each task's switch log (its
  output then has `"mode": "rotate"`). `scripts/powchain_report.py` prints per-solution intervals,
  verdict counts, messages per solution and the search-alone expected time instead of the swap and
  round-trip tables.

**Stat lines (rotate mode).** Every task also appends one `{"type": "stat", ...}` line to
`LAB_LIVE_OUT` per epoch it searched in (written on moving to a higher epoch, and once at the end):
`tries` (exact; launch-granular on the GPU), `rows` (kernel hit rows / matching tries), `owners`
(the (i, j) they resolved to), `owners_open` (those written as hit lines), `solved_view` (popcount of
the solved mask the task used), `solved_hits` (`[b, i, j]` of owners skipped because that mask said
solved, at most 60 listed) with the exact `solved_hits_n`, and `t` (worker wall clock). The referee
judges them `ignored`; the lab logs every delivered payload in `live/log.jsonl`'s call lines
(`payloads`), so the lines are there after the run. It exists to tell a wrong solved mask or a
detection shortfall from bad luck, and to replace the estimate of the tries of attempts that never
return a result. `stat_every=N` (default 1) writes one line per N epochs (`epoch` = the last, an
`epochs` count; sums stay exact; `solved_hits` entries are then `[epoch, b, i, j]`). Budget: the lab
drops every line of an attempt past its 1,000th, hit or stat, so the task counts its own lines
and, at 750 written (`HIT_RESERVE` = 250 kept for hits: a 2^40-try task at D=56 writes ~64, 99.9th
percentile ~90), stops the per-epoch lines and sends the rest of the span as one line (`epochs`
> 1, sums exact); hit lines are never held back. A 2^40-try task is ~60-110 epochs, so it fits.
For long runs use `stat_every=10` or more: 1 line per 5 minutes per machine instead of 2 per
minute (250 machines for 2.5 days is ~1.8M lines, ~600 MB in `live/log.jsonl`, which the loop
holds in memory and re-reads on a restart, against ~150k lines with 10). The default is for
D=56-sized runs (about 5-7 MB). `result.json` gains `solved_matches` (the skipped owners' full hit records,
at most 2^13; `verify.py` checks each like a match, and a result without it still verifies) and
`gpu.json` gains `rows_total`, `owners_total`, `owners_solved_total`. Chain mode and static runs
are unchanged.

Add `--grid v_mode=rotate` (and optionally `--grid rotate_s=<s>`) to the sweep line below.

## Measure mode (`mode=measure`)

For measuring matches against time (spec `docs/superpowers/specs/2026-12-22-powchain-d64-measurement-design.md`):
nothing is solved, every match counts, and the run ends when the referee says `done`, by a stop
rule. Expected matches = tries x K / 2^D. Needs `v_mode=rotate` (a task or referee given
`mode=measure` with chain mode refuses to start). Search mode (`mode=search`, the default) is
everything above, unchanged byte for byte (pinned by golden digests of its outputs in the tests).

- Keys (all strings, all grid keys so the referee gets them; the task accepts and records them):
  `mode` (`search` | `measure`), `measure_target_matches` (>= 1, default 1,537 = +-5% at 95%),
  `measure_max_s` (>= 60, default 1,200), `measure_max_tries` (>= 0, default 0 = no cap). The
  defaults and bounds live in `derive.py` (`MODES`, `MEASURE_KEYS`), shared by task and referee.
- Task: writes **no hit lines** and never reads `LAB_LIVE_IN` (no solved mask). Every owner goes
  into result.json's `matches` (not capped; `verify.MAX_MATCHES` = 2^13 still bounds what
  verifies) and into its epoch's stat line, `{"type": "stat", "mode": "measure", "epoch": e,
  ["epochs": n,] "tries", "rows", "owners", "matches": [[b, i, j], ...], "matches_n", "gpu",
  "t"}`: `matches` lists the first `MATCH_LIST_CAP` = 40 owners found (`[e, b, i, j]` when the
  line spans several epochs), `matches_n` (= `owners`) is exact, `gpu` is the GPU telemetry
  (`{"sm_mhz", "mem_mhz", "temp_c", "power_w", "throttle", "read_s"}`, `read_s` the
  `nvidia-smi` read's own duration): a read starts in a thread at each epoch switch and the next
  line carries it if it has finished, so the search never waits for it; null on the first line,
  for a read not finished, and on the CPU path. Spans, `stat_every` and the 1,000-line budget work as in rotate mode. A
  search-mode stat line has none of `mode`, `matches`, `matches_n`, `gpu`. result.json gains
  `"mode": "measure"` and has no `solved_matches`.
- Referee (`referee.py`, same entry point): a measure stat line is `counted` when it is well
  formed and in bounds (`0 <= rows <= tries <=` the run's `work` param, else 2^50; `rows <=
  owners <= rows x K`; `matches_n == owners`; `min(matches_n, 40)` distinct in-range entries) and
  its first `MEASURE_CHECKS` = 2 listed matches recompute (one `pow`, one SHA-1 each, under
  `derive_v(key_seed, e)`) to a match of their key. Otherwise it is `invalid` and adds nothing
  (not to the totals, not to the clock); other payloads are `ignored`. State `{"mode": "measure",
  "tries", "matches", "lines", "checked", "bad", "first_at", "last_at"}` (times: unix seconds of
  the lab's `received_at` of counted lines, earliest and latest); `public = {"mode": "measure",
  "tries", "matches", "lines"}`, so it changes every pass and exercises the down path. `done`
  when matches >= `measure_target_matches`, or `last_at - first_at >= measure_max_s` (the clock
  starts at the first counted stat line, never before), or `measure_max_tries` > 0 and tries >=
  it; `reason` names the rule. The lab's `--budget` stays the hard cap on money; a fleet's
  `--timeout` is per task, so nothing bounds a run whose lines never count but its budget and
  whoever watches it (`scripts/powchain_programme.py` cancels it after 20 min of 0 counted lines).
  Only 2 of up to 40 listed matches are recomputed live; an offline check of every listed match
  belongs to the analysis tooling.
- `verify.py`: checks a measure result's `matches` exactly as a rotate result's; it must say
  `v_mode=rotate` and carry no `solved_matches`, and with a run spec the task must have run with
  `mode=measure` (and a search result never answers a measure task). `check_chain.py` is for
  search runs (a measure run has no solutions to re-derive).

Add `--grid v_mode=rotate --grid mode=measure` (and the `measure_*` keys) to the sweep line below.

## The rule, in one place

N groups K_i of keys (160-bit, derived from `key_seed`), a prime p (from `prime_seed`), a shared
value v (initially v_0). A try is `y = v^b mod p`, `h = SHA-1(y)`; it matches key K^i_j when `h` and
the key agree in their last D bits. The first match on an open group under the current v is
accepted: the group closes and v becomes y. Every key of every group counts on every try. Matches
under an older v are stale. Spec section 2.

## Running it

Keys for `lab sweep`: `groups`, `group_size`, `difficulty`, `prime_seed`, `key_seed`, `backend`,
`chains`, `work` (tries per task). The single-valued ones reach the referee as its params. The
proof-of-concept series, each from the lab worktree:

    lab sweep -c "python experiments/powchain/powchain.py" --embarrassingly-parallel \
        --image nvidia/cuda:12.8.1-base-ubuntu24.04 --accelerators RTX4080:1 \
        --uv-project experiments/powchain --work-key work --cycles-metric tries \
        --verifier experiments/powchain/verify.py:check \
        --referee experiments/powchain/referee.py:referee --yes --budget <usd> \
        --grid groups=1024 --grid group_size=3072-5120 --grid prime_seed=1 --grid key_seed=1 \
        --grid backend=gpu --grid chains=<from the probe> --grid difficulty=52 --seeds 0-<n>

Every powchain parameter must be a grid key (`--grid k=v`), never `k=v` inside `-c`: the
verifier ignores inline ones, so a static run would have every result rejected and its machines
struck (a live run is refused at start, its referee lacking the keys).

(Add `--live-poll-s 1` for the runs that poll at 1 s.) After a run:
`python experiments/powchain/check_chain.py runs/<run_id>` re-derives every solution;
`python scripts/powchain_report.py runs/<run_id> --out research/20-live-tasks/<label>.md` writes
the report tables (rates, $ per 10^12 tries, swap times against the exponential expectation,
round trip split into up / referee / down / task switch, verdict counts, pass times, spend).

## Measured (rented cards, 2026-12-21, D = 52)

| Card (provider) | full kernel | multiply only | hash only | lookup |
|---|---|---|---|---|
| RTX 4080 (Vast) | 0.393 G tries/s | 0.458 | 4.63 | about free |
| RTX 5080 (RunPod Community) | 0.561 G tries/s | | | |

The multiply is about 86% of a try. The pre-filter's false-positive rate is 1.55%. Context and
what it does to the run plans: `research/20-live-tasks/probe-analysis.md`.

First live runs (D = 40, 64 groups of 64 keys, one machine, 2026-12-21): both ended
`goal reached: all 64 groups solved`. Vast RTX 4080: 914 s, $0.09, 3/10 tasks verified; RunPod
RTX 5080: 813 s, $0.12, 4/10. Down latency median about 2.4 s, up median about 2-2.6 s.
