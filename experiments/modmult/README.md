# modmult

2048-bit modular-multiplication throughput benchmark, used as a general compute test workload.
Own uv project (does not depend on `laboratory`).

    LAB_RUN_DIR=/tmp/out LAB_SEED=0 uv run --project experiments/modmult \
        python experiments/modmult/modmult.py work=400 batch=8 backend=cpu

Keys: `work` (total modmults, multiple of `batch`, and >= `batch`), `batch` (chains, default 1024), `bits`,
`modulus_seed`, `backend=auto|cpu|gpu-own|gpu-cgbn`. `auto` = `gpu-cgbn` when a CUDA device is
usable, `bits <= 2048` and its cubin can be built (nvcc found or fetched, `g++` present), else
`gpu-own` on a GPU, else `cpu` -- gpu-cgbn won the kernel race on all four cards raced (see below).
Outputs: `result.json`, `verification.json`, `metrics.jsonl`, `effective_config.json`, and for
the GPU backends also `gpu.json` (device, arch, compiler, tuning table, kernel-only rate).
`result.json` is compact (commit-then-sample): `results_sha256` (sha256 over all chain results in
index order, each fixed-width big-endian `bits/8` bytes) plus `sample` = `{index: hex}` for
min(64, batch) chains whose indices are a deterministic function of (`seed`, `results_sha256`), so
they are unknown until every result is committed. This keeps the upload to a few KB instead of ~19 MB
gzipped per task. `verify.py:check(dir)` is stdlib-only: it re-derives the indices, requires exactly
those, and checks each against `r0 * pow(a, x, m) % m`; the digest is computed in `modmult.py`, once,
for every backend. Derivation is in `derive.py` (shared).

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

## backend=gpu-cgbn

The same chains on NVIDIA's [CGBN](https://github.com/NVlabs/CGBN) (archived; vendored unmodified
in `gpu_cgbn/cgbn/` at commit `114601b`, MIT licence alongside). `gpu_cgbn/chain.cu` holds three
kernels: entry into Montgomery form with CGBN's `cgbn_bn2mont` (R = 2^2048; also converts `a`),
x `cgbn_mont_mul` steps per chain, exit with `cgbn_mont2bn`. Threads per number 4/8/16/32 (CGBN's
values) x block 64-512 go through the same autotune (`<device>-<cc>-cgbn.json`). The entry
conversion runs at TPI=32 only: upstream never implemented the distributed-limb division
`bn2mont` needs when a thread holds more limbs than the group has threads (TPI=4 at 2048 bits).

It is built with **nvcc** (`gpu_cgbn/build.py`) into a cubin for the device's own `sm_XY`, cached
in `<cache>/cgbn/` (`<cache>` = `$MODMULT_CACHE_DIR` or `~/.cache/lab-modmult`; key: kernel +
headers + nvcc version + flags, ~1 s to build),
and loaded with `cupy.RawModule(path=...)`, so buffers, launches and timing are CuPy's as for
gpu-own. nvcc is the first of `$MODMULT_NVCC`, `nvcc` on `PATH`, `$CUDA_HOME/bin/nvcc`,
`/usr/local/cuda/bin/nvcc` that can target the card; failing that, NVIDIA's redistributable
`cuda_nvcc` 12.9.86 archive is downloaded once into `~/.cache/lab-modmult/` (81 MB, SHA-256
pinned, ~12 s; `MODMULT_NVCC_HOME` moves it, `MODMULT_NVCC_FETCH=0` forbids it). The
`nvidia-cuda-nvcc-cu12` pip wheel cannot do this: it ships `ptxas` and libnvvm but no
`nvcc`/`cicc`/`cudafe++`. nvcc preprocesses with the host
compiler even for `-cubin`, so `g++` must be installed.

## Kernel race

`race.py` (for a rented GPU, not for local use) runs gpu-own and gpu-cgbn alternately on the
current card -- 3 x 60 s each at batch 65536, then 3 x 20 s each at batch 4096 -- every run
self-checked and `verify.check`ed, and the two kernels' calibration results compared by
`results_sha256`. It prints one JSON document (also `$LAB_RUN_DIR/race.json`): device, cc, SMs, driver,
compilers, per-run kernel-only and end-to-end modmults/s, the autotuned config, and $ per 10^12
modmults when `hourly_usd=` is given. For a card SkyPilot's Vast catalog does not carry (no
Turing at all), `vast_direct_race.py` rents one Vast GPU directly and runs the same payload; it is
an operator tool that imports `laboratory`, not part of this project, and it is **paid**. The box
bounds its own lifetime: a detached watchdog ends the rental `--hard-cap` + 10 min after the
onstart starts, whatever the client does, and every payload step runs under `timeout`.
`race_table.py <index.json>` rebuilds the write-up's tables ($ per 10^12 included) from the raw
`race.json` files.
Results: `research/18-vast-fleet/kernel-race.md` -- gpu-cgbn
won on T4 (sm_75), RTX 3090 (sm_86), RTX 4090 (sm_89) and RTX 5090 (sm_120) at both batches, so
`auto` picks it; gpu-own stays as the explicit backend and as `auto`'s fallback when nvcc or `g++`
is unavailable.
