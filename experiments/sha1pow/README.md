# sha1pow

SHA-1 proof-of-work throughput benchmark, used as a general compute test workload (the shape of a
blockchain benchmark): hash many distinct 2048-bit numbers with SHA-1 until the last `zero_bytes`
bytes of a digest are all zero, and count how many numbers per second a machine hashes. Own uv
project (does not depend on `laboratory`).

    LAB_RUN_DIR=/tmp/out LAB_SEED=0 uv run --project experiments/sha1pow \
        python experiments/sha1pow/sha1pow.py work=65536 batch=1024 zero_bytes=1 backend=cpu

**The numbers.** A fixed 2048-bit base from `number_seed` (`random.Random(f"sha1pow-number:
{number_seed}")`, top bit set, 256 bytes big-endian) whose **low 8 bytes are replaced by a 64-bit
nonce** (big-endian). Each nonce is one distinct number; its hash is SHA-1 of the 256-byte
encoding. Task `seed` (`LAB_SEED`) scans nonces `[seed * work, (seed + 1) * work)`, so tasks never
overlap and `(seed + 1) * work` must stay within 2^64. A **hit** is a digest whose last
`zero_bytes` bytes (of 20) are all zero.

Keys (`key=value` argv; anything else is refused before any work, exit 1):

| key | default | meaning |
|---|---|---|
| `work` | 2^34 | nonces this task hashes; a positive multiple of `batch`, at most 2^50 |
| `batch` | 2^30 = 1,073,741,824 | nonces per GPU kernel launch (progress is reported after each); 1..2^36 |
| `zero_bytes` | 4 | trailing zero bytes that make a hit, 1..8 |
| `number_seed` | 0 | which 2048-bit base, 0..2^63-1 |
| `backend` | auto | `auto` = `gpu` when a CUDA device is usable, else `cpu`; or `cpu` / `gpu` |

The default `batch` makes a launch ~40 ms at 25 GH/s and ~0.3 s at 4 GH/s (estimates):
big enough that launch + sync overhead is negligible, small enough for progress (<= 5 s apart).

Outputs in `$LAB_RUN_DIR`: `result.json`, `verification.json`, `metrics.jsonl` (cumulative
`hashes`, the cycles metric, and the final end-to-end `hashes_per_s`), `effective_config.json`,
and for backend=gpu also `gpu.json` (device, cc, arch, NVRTC, registers/local memory, launch
config, tuning table, kernel-only `kernel_hashes_per_s`). Exit 0 only when the on-box self-check
passed.

## Result and verification (commit-then-sample)

`result.json` is a few KB: `hits` (a list of `{nonce, digest}` sorted by nonce, at most 1024;
`hits_found` counts all of them and `hits_overflow` says whether some were only counted),
`scanned`, `nonce_start`/`nonce_end`, `digest_xor` (XOR of the task's every 20-byte digest, the
commitment), `seed`, `work`, `batch`, `zero_bytes`, `number_seed`, `backend`, `device`, and
`sample` = `{index: digest hex}` for K = min(64, work) nonce indices drawn deterministically from
(`seed`, `digest_xor`) -- unknowable until every digest is folded into the commitment. On the GPU
the sampled digests are recomputed after the scan by the same device code (`sha1pow_hash`) the
scan used.

`verify.py:check(dir)` is stdlib-only (hashlib) and self-contained (it holds the task derivation
too, so it imports nothing beside it). It re-derives the sample indices and requires exactly those,
recomputes every sampled and every listed hit digest, requires every hit to be inside the task's
range and to really end in `zero_bytes` zero bytes, requires the hit count to agree with the list,
and for `work <= 64` (every digest shipped) recomputes the commitment and the complete hit list.
Anything malformed or hostile (wrong types, bools for ints, out-of-range values, non-canonical
index keys, files over 1 MiB) fails the check; it never raises. `sha1pow.py` runs the same
`check_result` on the box before it writes `result.json` and exits 1 if it fails.

On overflow the GPU lists whichever 1024 hits took the first slots (an arbitrary subset, each one
still verified); the CPU lists the lowest 1024. Below the cap both list the same hits.

## Expected work

Expected tries to a hit = 256^`zero_bytes`; expected hits per task = `work` / 256^`zero_bytes`.

| `zero_bytes` | expected tries per hit | |
|---|---|---|
| 1 | 256 | tests |
| 2 | 65,536 | tests |
| 3 | 1.7 x 10^7 | |
| 4 | 4.3 x 10^9 (2^32) | default: a 2^40 task finds ~256 hits |
| 5 | 1.1 x 10^12 (2^40) | |
| 6 | 2.8 x 10^14 (2^48) | |
| 7 | 7.2 x 10^16 | |
| 8 | 1.8 x 10^19 | (more than a task's 2^50 cap) |

Throughput, measured 2026-12-20 (end-to-end `hashes_per_s` of verified `work=2^41` tasks in the
fleet run of `research/19-multi-provider-fleet/sha1pow-g3.md`; the 4090 also by `gpu_probe.py`,
`research/19-multi-provider-fleet/sha1pow/probe-rtx4090-vast.json`: 21.7 GH/s sustained):

| Card | GH/s |
|---|---|
| RTX 4090 | 21.7-23.7 |
| RTX 3080 Ti | 9.6 |
| RTX 3070 Ti | 6.3 |
| Titan Xp / Titan X (Pascal) | 4.5-5.2 |
| GTX 1070 Ti | 4.0 |
| GTX 1080 | 3.9 |
| RTX 2000 Ada | 3.6 |

Each hash here is 66 + 80 = 146 SHA-1 rounds, against ~80 for a one-block SHA-1. With
`zero_bytes=4` a task longer than ~2^42 hashes (~18 min at 4 GH/s) overflows the 1024-hit list;
use `zero_bytes=5` for long tasks.

## backend=gpu

Our own CUDA kernel (`sha1pow.cu`), compiled at start-up by NVRTC through `cupy.RawModule` for the
device's own `sm_XY` (~1 s, then cached by CuPy in `~/.cupy/kernel_cache` per source), so no
toolkit, nvcc or devel image is needed. What it does per nonce, and why:

* **Midstate.** Bytes 0..191 (blocks 0..2) are the same for every nonce: their SHA-1 state is
  computed once on the host.
* **Rounds 0..13 of block 3 precomputed.** Block 3 is bytes 192..255; only its last two words
  (W14, W15 = the nonce) vary, and rounds 0..13 read only W0..W13, so their state is computed once
  too. Per nonce the kernel runs rounds 14..79 of block 3 and all 80 of the padding block.
* **Constants baked into the source.** The midstate, the round-14 state and W0..W13 are prepended
  as `#define` literals (`gpu_sha1.build_source`), so NVRTC folds every schedule term and
  `K + W[t]` that depends only on them; the padding block (0x80, zeros, length 2048) is literal,
  so its whole 80-word schedule is a compile-time constant. A new `number_seed` means a new
  source and one more ~1 s compile.
* Fully unrolled rounds with a 16-word circular schedule in registers (ptxas: 40-42 registers,
  0 bytes stack or spill on sm_75..sm_120), rotates as `__funnelshift_l`.
* **Grid-stride**: each thread hashes many nonces per launch; a hit takes a slot with a 64-bit
  `atomicAdd` into a 1024-entry hit buffer (nonce + digest; more are counted only); every digest
  is XORed into per-thread registers, reduced per warp with shuffles, then one `atomicXor` per
  word per warp per launch.
* A short start-up **autotune** (block size 64-512 x 2-32 blocks per SM, ~2 s, scratch buffers)
  picks the launch config and caches it per device in `~/.cache/lab-sha1pow/<device>-<cc>.json`
  under the kernel template's hash (`SHA1POW_CACHE_DIR` overrides).

`sha1pow.cu` is a direct transcription of `sha1_midstate.py`, the pure-Python reference (same
names, same structure). Tests prove the reference equals `hashlib.sha1` on random and edge nonces
(0, 2^32 boundaries, 2^64-1), and that `sha1pow_hash` built as **host C++** with g++ (a three-line
shim for `__device__`/`__funnelshift_l`), with the very `#define`s the GPU gets, equals hashlib on
thousands of nonces -- so the transcription is checked on the CPU. NVRTC compiles the source for
sm_75/80/86/89/90/120 in the tests (no GPU needed) and ptxas must report no local memory.

Dependencies: `cupy-cuda12x` (14.x) plus `nvidia-cuda-nvrtc-cu12` and `nvidia-cuda-runtime-cu12`
(the headers `cupy.RawModule` always adds), exactly as for `experiments/modmult` and for the same
reasons (see `pyproject.toml`). On a machine without a GPU cupy still installs and imports, and
`backend=auto` falls back to the CPU.

## backend=cpu

hashlib, reusing the prefix's hash state (`sha1.copy()`) so each nonce hashes only its tail, in
pieces of 2^16 nonces over a process pool (one per core). About 1-2 M hashes/s per core: for tests
and for machines without a GPU, not for measuring anything.

## Running it as a fleet workload

Tasks are seeds; `work` is the work key and `hashes` the cycles metric:

    uv run lab sweep --embarrassingly-parallel --optimize --budget 8 --max-machines 20 \
      --seeds 0-99 --grid work=2199023255552 --grid zero_bytes=5 --grid backend=auto \
      --work-key work --cycles-metric hashes --uv-project experiments/sha1pow \
      --command "python experiments/sha1pow/sha1pow.py" \
      --verifier experiments/sha1pow/verify.py:check --timeout 120m --yes

(`work` = 2^41 there: a multiple of the default `batch`; size it from `gpu_probe.py`'s rates so a
task takes a few minutes on a mid card.) Every task gets its own `LAB_SEED`, so seeds `0..n-1`
scan disjoint, consecutive nonce ranges of one base number.

## Tests and the probe

    uv run --project experiments/sha1pow pytest experiments/sha1pow/tests

runs everything that needs no GPU (reference vs hashlib, host-C++ build of the kernel's hash,
NVRTC compiles, the CPU backend end to end, the verifier's rejections, config validation). The
GPU tests launch kernels and are **opt-in**: on a rented GPU, `SHA1POW_GPU_TESTS=1 uv run
--project experiments/sha1pow pytest experiments/sha1pow/tests/test_gpu.py` (every launch config
against hashlib, ranges across the 2^32 word boundary and at the top of the nonce space, hit
overflow, the autotune cache, and gpu/auto/cpu producing the same `result.json` content).

`gpu_probe.py` (for a rented GPU, not for local use) prints the device and build, a fresh autotune
table, a sustained scan of about `seconds`, and runs one small self-checked task through the
entrypoint, checked again with `verify.check`: `python gpu_probe.py seconds=60 task_seconds=10`.
It writes `$LAB_RUN_DIR/probe.json` and the task's outputs to `$LAB_RUN_DIR/task/`.
