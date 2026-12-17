# modmult

2048-bit modular-multiplication throughput benchmark, used as a general compute test workload.
Own uv project (does not depend on `laboratory`).

    LAB_RUN_DIR=/tmp/out LAB_SEED=0 uv run --project experiments/modmult \
        python experiments/modmult/modmult.py work=400 batch=8 backend=cpu

Keys: `work` (total modmults, multiple of `batch`, and >= `batch`), `batch` (chains, default 1024), `bits`,
`modulus_seed`, `backend=auto|cpu|gpu-own|gpu-cgbn` (`gpu-cgbn` not yet implemented; `auto` =
`gpu-own` when a CUDA device is usable and `bits <= 2048`, else `cpu`).
Outputs: `result.json`, `verification.json`, `metrics.jsonl`, `effective_config.json`, and for
`gpu-own` also `gpu.json` (device, arch, tuning table, kernel-only rate).
`verify.py:check(dir)` is stdlib-only. Derivation is in `derive.py` (shared).

## backend=gpu-own

Our own CUDA kernel (`montmul.cu`): Montgomery multiplication (CIOS) on 64 x 32-bit limbs with
explicit PTX carry chains, operands in Montgomery form for the whole chain, no division. It is
compiled at start-up by NVRTC through `cupy.RawModule` for the device's own `sm_XY` (~1 s, then
cached by CuPy in `~/.cupy/kernel_cache`). A start-up autotune (`autotune.py`, ~2 s) times every
threads-per-number (1, 4, 8, 16, 32; >1 splits a number's limbs across lanes, with warp shuffles
and ballots for the carries) x block size (64-512) on the task's own data and caches the winner in
`~/.cache/lab-modmult/<device-name>-<cc>.json` per kernel version and batch size (power-of-two
bucket; `MODMULT_CACHE_DIR` overrides). Results are converted back and self-checked against `pow`.

GPU throughput depends on `batch`: one thread per number needs tens of thousands of chains to fill
a large GPU; cooperative variants fill it with 4-32x fewer, which the autotune picks for small
batches.

Dependencies: `cupy-cuda12x` (14.x) plus `nvidia-cuda-nvrtc-cu12`. CuPy links the CUDA runtime
statically and finds NVRTC in that pip wheel, so a stock box with an NVIDIA driver for CUDA 12 or
newer needs no toolkit or devel image; NVRTC emits SASS directly, so no driver PTX JIT is involved.
`cupy-cuda12x[ctk]` would also work but pulls ~3 GB of libraries this benchmark never loads.

`gpu_probe.py` (for a rented GPU, not for local use) prints autotune tables at several batch sizes
and runs one sustained, self-checked run through the entrypoint: `python gpu_probe.py
batches=1024,65536 seconds=100`.
