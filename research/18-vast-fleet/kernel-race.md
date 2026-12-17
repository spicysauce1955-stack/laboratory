# Kernel race: gpu-own vs gpu-cgbn (2026-12-17)

**Question.** The modmult fixture's GPU backend was our own Montgomery kernel (`gpu-own`,
NVRTC-compiled CIOS on 64 x 32-bit limbs). Is NVIDIA's CGBN library faster at the same work, and
on which cards? `backend=auto` should use whichever is faster, per card generation if they split.

**Answer.** CGBN won on every card and at both batch sizes: by 26-46 % at batch 65536 and by
7-37 % at batch 4096. `auto` now picks `gpu-cgbn`; `gpu-own` stays as an explicit backend and as
`auto`'s fallback on a box where the CGBN cubin cannot be built (no nvcc and no download, or no
host `g++`).

## Results

Kernel-only modmults/s (x 10^8), mean of 3 alternating runs (min-max in brackets; spread =
(max-min)/mean). Each run was 60 s at batch 65536 and 20 s at batch 4096. Every run's results were
self-checked against `pow()` and `verify.check`ed, and both kernels' calibration results were
byte-identical, chain by chain, on every card. End-to-end rates (transfers and conversion
included) are within 1 % of kernel-only everywhere, so only kernel-only is shown here; per-run
end-to-end rates are in each `race.json`.

| card (cc, SMs) | batch | gpu-own | gpu-cgbn | CGBN lead | $/h billed | gpu-own $/10^12 | gpu-cgbn $/10^12 |
|---|---|---|---|---|---|---|---|
| Tesla T4 (sm_75, 40 SMs) | 65536 | **1.028** (1.000-1.079, 7.7 %) | **1.504** (1.476-1.533, 3.8 %) | gpu-cgbn +46.3 % | 0.1156 | 0.312 | 0.213 |
| Tesla T4 (sm_75, 40 SMs) | 4096 | **0.914** (0.914-0.915, 0.1 %) | **1.253** (1.252-1.254, 0.1 %) | gpu-cgbn +37.0 % | 0.1156 | 0.351 | 0.256 |
| RTX 3090, 2x box (sm_86, 82 SMs) | 65536 | **3.399** (3.395-3.401, 0.2 %) | **4.786** (4.783-4.788, 0.1 %) | gpu-cgbn +40.8 % | 0.3141 (0.6281 for 2 GPUs) | 0.257 | 0.182 |
| RTX 3090, 2x box (sm_86, 82 SMs) | 4096 | **2.831** (2.831-2.832, 0.0 %) | **3.724** (3.723-3.725, 0.1 %) | gpu-cgbn +31.6 % | 0.3141 (0.6281 for 2 GPUs) | 0.308 | 0.234 |
| RTX 3090, 1x box (sm_86, 82 SMs) | 65536 | **3.014** (2.994-3.049, 1.8 %) | **4.220** (4.217-4.224, 0.2 %) | gpu-cgbn +40.0 % | 0.2081 | 0.192 | 0.137 |
| RTX 3090, 1x box (sm_86, 82 SMs) | 4096 | **2.568** (2.553-2.593, 1.6 %) | **3.367** (3.347-3.378, 0.9 %) | gpu-cgbn +31.1 % | 0.2081 | 0.225 | 0.172 |
| RTX 4090 (sm_89, 128 SMs) | 65536 | **7.401** (7.375-7.443, 0.9 %) | **9.915** (9.911-9.919, 0.1 %) | gpu-cgbn +34.0 % | 0.6163 | 0.231 | 0.173 |
| RTX 4090 (sm_89, 128 SMs) | 4096 | **6.893** (6.890-6.898, 0.1 %) | **8.569** (8.563-8.572, 0.1 %) | gpu-cgbn +24.3 % | 0.6163 | 0.248 | 0.200 |
| RTX 5090 (sm_120, 170 SMs) | 65536 | **9.501** (9.368-9.755, 4.1 %) | **11.997** (11.933-12.090, 1.3 %) | gpu-cgbn +26.3 % | 0.7763 | 0.227 | 0.180 |
| RTX 5090 (sm_120, 170 SMs) | 4096 | **8.056** (8.054-8.058, 0.0 %) | **8.647** (8.638-8.666, 0.3 %) | gpu-cgbn +7.3 % | 0.7763 | 0.268 | 0.249 |

`$/10^12` = billed $/h / (mean kernel-only rate x 3600) x 10^12. Billed $/h is Vast's `dph_total`
for the rental (compute + storage), read from the rental itself, not from the catalog. Both tables
are the verbatim output of `python experiments/modmult/race_table.py
research/18-vast-fleet/kernel-race/index.json`, which reads the committed raw files (see
[Evidence files](#evidence-files)) and refuses any whose checks did not pass.

The RTX 3090 was raced twice, on two hosts:

- **2x box.** The lab job ran on a 2x RTX 3090 box, because SkyPilot's Vast catalog has the 3090
  only as 2x/4x/8x. The race used GPU 0, so the $/h column carries half the rental.
- **1x box.** A direct rental of a single card on another host. That card runs a 240 W power
  limit against 280 W on the 2x box; it is 12 % slower in absolute terms, with the same CGBN lead.

Autotuned configs (threads per number x block). The autotune ran once per kernel and batch, in
that batch's calibration run, timing every variant on the task's own data for ~1 s. All three
timed runs then read the winner from the tune cache (`tune_source` in each run):

| card | batch | gpu-own | gpu-cgbn |
|---|---|---|---|
| Tesla T4 | 65536 | tpi=8 block=64 | tpi=4 block=64 |
| Tesla T4 | 4096 | tpi=8 block=64 | tpi=4 block=64 |
| RTX 3090, 2x box | 65536 | tpi=8 block=64 | tpi=4 block=64 |
| RTX 3090, 2x box | 4096 | tpi=8 block=512 | tpi=4 block=64 |
| RTX 3090, 1x box | 65536 | tpi=8 block=64 | tpi=4 block=64 |
| RTX 3090, 1x box | 4096 | tpi=8 block=512 | tpi=4 block=64 |
| RTX 4090 | 65536 | tpi=1 block=256 | tpi=4 block=64 |
| RTX 4090 | 4096 | tpi=8 block=64 | tpi=8 block=64 |
| RTX 5090 | 65536 | tpi=4 block=64 | tpi=4 block=64 |
| RTX 5090 | 4096 | tpi=8 block=256 | tpi=8 block=64 |

### What the numbers say

- **The lead is structural, not a tuning accident.** At batch 65536 CGBN's best variant is TPI=4
  (4 threads share one 2048-bit number) on every card. gpu-own's best is TPI=1 on the 4090, TPI=4
  on the 5090 and TPI=8 on the T4 and 3090, and it still loses everywhere. CGBN's TPI=4 variant
  keeps each thread's 16 limbs in registers: 112-118 registers and no spills on every arch. On
  sm_70+ it multiplies through CGBN's wide multiply-add path. Which difference matters most was
  not profiled; the race measures only the outcome.
- **The small-batch lead shrinks on the big cards.** At batch 4096, TPI=4 gives only 16k
  threads: 96 per SM on the 5090 (170 SMs) and 128 on the 4090. There both kernels move to TPI=8,
  and the lead falls to 7 % and 24 %. The T4 (40 SMs) and the 3090 (82 SMs) stay full at TPI=4
  and keep 37 % and 31 %.
- **Repeatability.** The spread is at most 2 %, with one exception: at batch 65536 on the T4 and
  the 5090, both kernels ran 1-8 % faster in round 1 than in later rounds. That looks like clocks
  settling under sustained load (the T4 is a 70 W card). The runs alternate order every round, so
  the drift falls on both kernels alike.
- **Cost per work follows speed.** On any one card, gpu-cgbn's $ per 10^12 is lower by exactly
  its lead. Across cards, at batch 65536 with gpu-cgbn, the 1x 3090 is cheapest per work at
  $0.137 per 10^12. Next come the 4090 ($0.173), the 5090 ($0.180) and the 3090 bought as half
  of a 2x box ($0.182). The T4
  is the cheapest card per hour ($0.116) and the dearest per work ($0.213). These are one day's
  Vast prices for one host each, so treat the ranking as an observation, not a constant.

## Decision

**One winner on every card: `backend=auto` uses `gpu-cgbn`.** The race covered Turing (sm_75),
Ampere (sm_86, on two hosts), Ada (sm_89) and Blackwell (sm_120). CGBN never lost at either
batch, so a per-compute-capability table would only add surface. `auto` resolves as follows:

1. `gpu-cgbn` when a CUDA device is usable, `bits <= 2048`, and the CGBN cubin builds.
2. Otherwise `gpu-own`, which needs only the driver and the NVRTC pip wheel; a stderr line names
   the fallback.
3. With no usable GPU, `cpu`.

`gpu-own` stays in the tree for three reasons:

- `auto` needs a fallback that requires no toolkit.
- It is the independent implementation the CGBN results are cross-checked against.
- A future card might reverse the result.

## CGBN integration

- **Source.** CGBN at commit `114601b07ae8c3e4d46b250208ea8d9def7a12f0` (the archived repo's
  last commit), vendored **unmodified**: only the CUDA path, 45 files, MIT licence alongside. It
  is in `experiments/modmult/gpu_cgbn/cgbn/`.
- **CUDA 12.x.** No source fix was needed: it compiles for sm_75/86/89/120 with nvcc 12.8 and
  12.9, with no spills at any TPI.
- **Upstream gap.** `dispatch_dlimbs_t<..., dlimbs_algs_multi>` is declared but never defined.
  `cgbn_bn2mont`'s division takes that path when a thread holds more limbs than its group has
  threads, which is TPI=4 at 2048 bits. So entry into Montgomery form always runs at TPI=32; the
  `cgbn_mem_t` layout is the same for every TPI. The chain and exit kernels exist at TPI
  4/8/16/32.
- **Kernels.** `gpu_cgbn/chain.cu` holds three kernels, with semantics identical to gpu-own:
  1. `cgbn_bn2mont` converts both the starts and `a`, with R = 2^2048.
  2. The chain runs x sequential `cgbn_mont_mul` steps, under `#pragma nounroll`, with no
     shortcut.
  3. `cgbn_mont2bn` converts back.

  The driver cross-checks `aR` and `np0` on the host before any chain runs. `derive.py`, the
  metrics (`modmults`, `modmults_per_s`) and the output files are unchanged.
- **Build: nvcc into a cached cubin, driven from Python** (`gpu_cgbn/build.py`):
  - It targets the device's own `sm_XY`, with `-cubin -O3 -std=c++17`.
  - The cache key covers the kernel, every vendored header, the nvcc version and the flags.
  - A build takes about 1 s per arch; the cubin is loaded with `cupy.RawModule(path=)`, so
    buffers, launches and timing are CuPy's, exactly as for gpu-own.
  - nvcc is the first of `$MODMULT_NVCC`, `PATH`, `$CUDA_HOME`, `/usr/local/cuda` that lists the
    arch. Failing those, NVIDIA's redistributable `cuda_nvcc` 12.9.86 archive is downloaded once
    (81 MB, SHA-256 pinned, about 12 s).
- **Why not the alternatives:**
  - NVRTC, which gpu-own uses, cannot compile CGBN unmodified. `cgbn.h` includes `<stdio.h>`,
    `<stdlib.h>` and `<cuda.h>`, and `cgbn.cu` carries host code (`cudaMallocManaged` for the
    error report). NVRTC compiles device code only, without system headers, so using it would
    mean patching the vendored library.
  - The `nvidia-cuda-nvcc-cu12` pip wheel ships `ptxas` and libnvvm but no `nvcc`, `cicc` or
    `cudafe++`.
  - A devel image for every job costs a multi-GB pull on every Vast boot. On the T4 below, the
    pull of `vastai/base-image:cuda-12.8.1-auto` took about 14 of the 25 billed minutes.

  The cost of the fetch path is that `g++` must exist, because nvcc preprocesses with the host
  compiler even for `-cubin`. SkyPilot's default Vast image has it; a bare `nvidia/cuda:*-base`
  image needs an `apt-get install g++`.
- **On the boxes:**
  - The 4090 and 5090 used the fetched nvcc 12.9.86; SkyPilot's default image has no nvcc.
  - The T4 used the image's nvcc 12.8.93.
  - Both 3090 boxes used the fetched nvcc 12.9.86. The 2x box ran SkyPilot's default
    image; the 1x box ran `nvidia/cuda:12.8.1-base`, which has no nvcc, with `g++` installed by
    `apt-get`.

## Correctness evidence

On every raced card, the full `experiments/modmult/tests` suite ran on the box before the race:
65 passed (69 on one box, explained below). The 2 skipped tests check the no-GPU path. The CGBN
tests check:

- every TPI x block variant against `pow()` at x in {1, 2, 1000} x batch in {1, 33, 4096};
- edge moduli: 2^2048-159, 2^2047+1, 2^2048-2^1024-1, and a 1024-bit modulus, at every TPI;
- x=0 is the identity;
- the autotune measures and then caches;
- progress reports are cumulative;
- results equal gpu-own's, chain for chain;
- the `backend=gpu-cgbn` entrypoint end to end;
- a compile for sm_75/86/89/120 without spills.

Locally, without a GPU, 50 tests pass and the GPU tests skip. With an nvcc present, the four
compile tests also run, for 54. These counts are as of fix round 1. `auto`'s resolution order is
tested with the device and the build mocked, and so is its fallback to gpu-own on any CGBN build
or load failure. In the race itself:

- 12 timed runs per card, every one passing the self-check and `verify.check`;
- calibration digests identical between the two kernels at both batches.

| card | how | job / rental | host | wall | teardown |
|---|---|---|---|---|---|
| Tesla T4 | direct rental | rental 66443866, label `lab-laboratory-20261217-154740-e21a06-m01` | machine 68004, California, $0.1156/h | 1543 s | destroyed by id, verified absent |
| RTX 3090 (2x) | `lab submit` | job `20261217-160819-fc2557` | machine 158530, California (SkyPilot: "Texas"), $0.6281/h | 1562 s | `succeeded`, verified absent |
| RTX 3090 (1x) | direct rental | rental 66447110, label `lab-laboratory-20261217-161251-9e66e6-m01` | machine 156548, California, $0.2081/h | 1434 s | box ended itself (our destroy got 404), verified absent |
| RTX 4090 | `lab submit` | job `20261217-154522-b0dedf` | machine 150322, California, $0.6163/h | 800 s | `succeeded`, verified absent |
| RTX 5090 | `lab submit` | job `20261217-154529-b45b65` | machine 150692, California, $0.7763/h | 731 s | `succeeded`, verified absent |

Tests passed on the boxes: 65 on each, except the 3090 2x box with 69. That box received the
working tree as it stood at SkyPilot's workdir sync, which by then held the four `auto` tests
added after the race. Its run therefore also covers the final `auto` resolution on a GPU: auto
resolved to gpu-cgbn and its `gpu.json` names nvcc.

## Deviations from the plan

- **T4 by direct Vast rental, not `lab submit`.** The SkyPilot API server's Vast catalog has no
  Turing GPU at all. GCP's T4 was out too: GCP is disabled on the API server, which does not
  inherit `.env`, and restarting the server is off limits. Vast itself had T4 offers at about
  $0.10-0.12/h. The direct rental used `experiments/modmult/vast_direct_race.py`, which follows
  the spike's pattern:
  - a fresh anchored label `lab-laboratory-<job_id>-m01`;
  - the bundle and results via R2 pre-signed URLs;
  - the box ends its own rental through the per-instance API;
  - a destroy by id in a `finally`, verified against the listing.

  The races here ran an earlier version of the harness. That version ended the rental only after
  the payload finished, and relied on the client to destroy a box that hung. Since fix round 1,
  the box bounds itself:
  - a `setsid` watchdog, started before the re-run guard, ends the rental `--hard-cap` + 10 min
    after the onstart starts;
  - every payload step runs under `timeout`;
  - a re-run of the onstart (a restarted container) ends the rental at once;
  - `direct.json` records `git_head` and `bundle_sha256`.
- **RTX 3090.** The 3090 run needed three `lab submit`s.
  - Two launches (`20261217-154533-7c6d8a`, `20261217-155950-3cb2b7`) hit the 480 s provision
    timeout while machine 158530 pulled SkyPilot's image for the first time.
  - The lab's dead-host memo recorded the machine each time, yet the third launch landed on the
    same machine and came up: it was slow, not dead.
  - That third launch used `--provision-timeout 15m`.
  - All three billed $0.6281/h against `--price-cap 0.45`, which was set near the catalog's
    $0.43; the lab recorded `over_cap=true`. `--price-cap-strict` was not used.

  The 1x card was added as a direct rental to get a true single-card price. The first host
  (machine 158248) could not start the container, failing with `failed to inject CDI devices`.
  It was destroyed after 194 s, and the harness now gives up on a host after two daemon errors.

- **Batch 4096 ran 20 s per run, not 60 s.** The brief fixed 3 x 60 s at batch 65536 and asked
  for one smaller batch as well; `race.py` defaults `small_seconds=20` to keep each box's race
  under ~10 minutes. The 4096 rows are therefore 3 x 20 s per kernel. Their spreads are at most
  1.6 %, so the shorter window did not make them noisier than the 60 s rows.

## Evidence files

All in `research/18-vast-fleet/kernel-race/`. `index.json` maps each row to its file, its billed
$/h and where that came from, and the code that ran.

| card | race | rental record | on-box tests |
|---|---|---|---|
| Tesla T4 | `t4-rental-66443866.race.json` | `t4-rental-66443866.direct.json` | `t4-rental-66443866.pytest.txt` |
| RTX 3090, 2x box | `rtx3090-2x-job-20261217-160819-fc2557.race.json` | lab job `20261217-160819-fc2557` | in the job's `logs.txt` |
| RTX 3090, 1x box | `rtx3090-1x-rental-66447110.race.json` | `rtx3090-1x-rental-66447110.direct.json` | `rtx3090-1x-rental-66447110.pytest.txt` |
| RTX 4090 | `rtx4090-job-20261217-154522-b0dedf.race.json` | lab job `20261217-154522-b0dedf` | in the job's `logs.txt` |
| RTX 5090 | `rtx5090-job-20261217-154529-b45b65.race.json` | lab job `20261217-154529-b45b65` | in the job's `logs.txt` |
| (no race) | -- | `rtx3090-1x-rental-66446581-container-failed.direct.json` | -- |

- **Code versions.**
  - The 4090 and 5090 jobs ran `cdca3d5` from a clean tree.
  - The 3090 2x job ran `cdca3d5` plus the working tree as SkyPilot synced it. Kernels,
    `race.py` and the autotune were unchanged there; see `index.json`.
  - The direct rentals ran `git archive` of `cdca3d5`'s `experiments/modmult` (101084 bytes,
    sha256 `25a24fb4...`). That is reconstructed from the logged bundle size and the commit
    times, not recorded at the time. The harness now writes `git_head` and `bundle_sha256` into
    `direct.json`.
- **Not kept.** The lab jobs' `logs.txt` and manifests stay in the lab's job store and R2, not
  in git.

## Spend

| item | $ |
|---|---|
| RTX 4090, job `b0dedf` (lab `actual_usd`) | 0.137 |
| RTX 5090, job `b45b65` (lab `actual_usd`) | 0.158 |
| RTX 3090 2x, job `fc2557` (lab `actual_usd`) | 0.272 |
| RTX 3090 2x, two dead launches (upper bound: 479 s + 474 s at $0.6281/h) | 0.166 |
| Tesla T4, direct (1543 s at $0.1156/h) | 0.050 |
| RTX 3090 1x, direct, host that failed the container start (194 s at $0.1951/h) | 0.011 |
| RTX 3090 1x, direct (1434 s at $0.2081/h) | 0.083 |
| **total** | **0.876** (cap $8) |

Lab `actual_usd` is hourly x supervisor wall: the lab's estimate, not a Vast invoice. The direct
rentals count from create to the verified destroy. After the last teardown the account listing
showed no rental with our labels, and the four `lab-break-hashes-*` rentals of another project
running and untouched.
