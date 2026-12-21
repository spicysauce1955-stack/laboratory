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
`lo-hi`), `prime_seed`, `key_seed`, `backend=auto|cpu|gpu`, `launch_s`. Anything else, or a bad
value, exits 1 before any work. `backend=gpu` needs `gpu_powchain` (not yet shipped); `auto` falls
back to the pure-Python CPU path, which is the ground truth. Outputs: `result.json`
(`digest_xor`, 64 samples, matches, switch log), `metrics.jsonl`, `effective_config.json`.

`derive.py` (stdlib only) holds every derivation; `derive_prime` takes 1.1-2.9 s per seed in plain
Python (seeds 0..4: 1.46, 1.18, 2.89, 1.11, 1.13 s). Tests: `uv run pytest -q`; the known-answer
values are self-pinned regression values, not independent references.
