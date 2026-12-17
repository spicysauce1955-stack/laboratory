# modmult

2048-bit modular-multiplication throughput benchmark, used as a general compute test workload.
Own uv project (does not depend on `laboratory`).

    LAB_RUN_DIR=/tmp/out LAB_SEED=0 uv run --project experiments/modmult \
        python experiments/modmult/modmult.py work=400 batch=8 backend=cpu

Keys: `work` (total modmults, multiple of `batch`, and >= `batch`), `batch` (chains, default 1024), `bits`,
`modulus_seed`, `backend=auto|cpu|gpu-own|gpu-cgbn` (GPU backends not yet implemented; `auto` = cpu).
Outputs: `result.json`, `verification.json`, `metrics.jsonl`, `effective_config.json`.
`verify.py:check(dir)` is stdlib-only. Derivation is in `derive.py` (shared).
