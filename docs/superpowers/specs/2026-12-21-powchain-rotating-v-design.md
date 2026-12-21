# powchain: a rotating list of v values (design)

Status: decided by the user 2026-12-21 ("so lets not make the v as a chain but as a rotating
list"); **amended the same day (user: v must never repeat)**: there is no list and no `v_count`;
every epoch has its own value derived from the epoch number. The details below are my calls,
marked as such. Amends
`2026-12-21-live-tasks-powchain-design.md` (the chain stays as a mode).

## Why

In the chain, every accepted match changes v for everyone, and the new v reaches the machines only
after a round trip (task -> outbox -> referee -> state.json -> workers, ~5-6.5 s measured). Work done
under the old v in that window is thrown away (`stale`). With 1,024 groups that is ~1.7 h of every
D=52 run (~2.2 h total at 12 x RTX 4080), so more machines barely help. With a rotating v, one
value per epoch, that machines switch on their own clock, no match makes anyone's work worthless, nothing
waits on the round trip, and run time falls with the number of machines. Expected: D=52 at 12 x
4080 ~0.6 h instead of ~2.2 h; D=56 ~25% faster; D=64 unchanged (search-bound).

## What changes

**Mode.** A new task parameter `v_mode`: `chain` (the default: today's behaviour, byte-identical, so
runs recorded without the key — runs 1 and 5 — read, verify and check exactly as before) or
`rotate`. Every component (task CPU and GPU paths, referee, verifier, check_chain, report script)
reads `v_mode` from the same params it already reads.

**Parameter (rotate mode, my call):** `rotate_s` (int seconds, 1..2^31, default 30). There is no
`v_count`: a v never comes back (user 2026-12-21: v must never repeat).

**The value of an epoch.** `v_e = 2 + shake_256(b"powchain-v:<key_seed>:<e>", 256 bytes) mod
(p - 3)`, one SHAKE per derivation (same shape as `derive_v0`, which chain mode keeps; `derive_v`
in `derive.py`, with a bounded cache). Distinct epochs give distinct values (a collision of
2048-bit hashes aside), so nothing found under one epoch's v is valid under another's.

**Epochs.** Epoch `e = floor(unix_time / rotate_s)` (no run start time is needed; machines' clocks
only decide when they switch, never whether a match counts). The v in effect is `v_e`. A
task reads the epoch where it already re-reads `LAB_LIVE_IN` (CPU: every `CPU_CHECK_STEPS`; GPU:
once per launch), and a higher epoch is a switch (a clock stepping back never switches back) through the existing mechanism: a switch record
`{"epoch": e, "v": hex, "first_step", "at"}` and every chain restarting from `pow(v, b, p)` at its
current exponent. `rotate_s = 30` (my call): a switch costs < 0.02 s, and since validity no longer
depends on timing, the period only sets how often the input changes.

**Hits.** `{"type": "hit", "epoch": e, "b", "group": i, "key": j, "digest": <40 hex>,
"found_at"}` — `epoch` replaces `swaps`.

**What tasks read back (rotate).** `public = {"mode": "rotate", "solved": n, "solved_hex": <hex of
an integer whose bit i-1 is set when group i is solved>}`. A task does not write hits on groups it
knows are solved (it still checks every key: "all keys count at all times" stands). An absent or
unreadable file means report everything.

**Referee (rotate).** Each claim is recomputed under `v_e` (one `pow`, two SHA-1s).
Verdicts: `ignored` (not a hit), `invalid` (malformed, `e < 0`, out-of-range i/j/b, or not a match
under the v its epoch names), `duplicate` (the same `(e, b, i, j)` as an earlier claim in the same
call, or as the accepted solution of its group), `already_solved`, `accepted` (first on an open
group). Within one call claims are taken in `(e, b, i, j)` order, so the reply does not depend on
arrival order inside a pass. There is no `stale` in rotate mode. `done` once no group is open. The
function stays pure and stdlib-only; the state keeps the open set and each group's accepted
solution `(e, b, j, digest)`.

**Verifier.** Sampled tries are re-derived with the v of the epoch the task's switch records put
them in (`v_e`), and claimed hits under `v_e`. A claim under the wrong epoch fails.

**check_chain.** In rotate mode: every accepted solution re-derived under its epoch's v, every
group solved exactly once, no chain links to check. The output says which mode it checked.

**scripts/powchain_report.py.** Rotate mode: no swap/stale round-trip model; per-solution
intervals, `already_solved`/`duplicate` counts, messages per solution, measured rate, and expected
time from search alone (sum over open-group counts of 2^D / (open keys x rate)).

## Not changing

No CUDA kernel change (the switch path exists). No `src/lab` change. Chain mode output unchanged.

## Validation (controller)

A tiny live run, D=40, 64 groups x 64 keys, `--grid v_mode=rotate`, one Vast or RunPod RTX 5080,
budget $1: expect "goal reached", zero `invalid`, check_chain ok in rotate mode, and the report.
Then D=52 x 12 in rotate mode replaces the plan's run 2 (side by side with run 1's chain).
