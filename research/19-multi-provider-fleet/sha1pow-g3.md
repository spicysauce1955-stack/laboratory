# G3: SHA-1 proof of work on a Vast + RunPod fleet (2026-12-20)

The evaluation the user asked for in place of the plan's modmult G3: "computing sha1 on
different 2048 bit numbers till the last x bytes are all zeroed (takes as a blockchain
benchmark) ... you have 10$ budget for this". Workload: `experiments/sha1pow/` (each task hashes
a disjoint range of 2048-bit numbers and lists every digest whose last `zero_bytes` bytes are
zero). Code: branch `feat/multi-provider-fleet` at `c491de1` (lab 0.15.1). SaladCloud was not
used (no credit).

## The result

| | |
|---|---|
| Target | the last **6 bytes** of SHA-1 all zero (expected 2^48 = 2.8 x 10^14 tries per hit) |
| Number | `number_seed` 0 base with nonce **297648503198896** in its low 8 bytes (task seed 135) |
| Digest | **`4f5584913b3afc8f2fdf69c5a613000000000000`** |
| Found by | a Vast machine rented as "Titan Xp" whose card reported `NVIDIA TITAN X (Pascal)` |
| Checked | on the box (`check_result`), by the run's verifier on the laptop (`verify.py:check`: 65 digests recomputed, 64 sampled), and re-derived once more by hand with `hashlib` |
| Work | 136 of 1024 tasks verified = 2.99 x 10^14 hashes (1.06 x the expectation) |
| Time | 2 h 06 min, submit 20:49:03Z to the cancel at the hit (22:54:45Z); ended 22:55:53Z |
| Cost | **$1.25** by the run's own accounting (Vast $1.15 over 12 machines, RunPod $0.10 over 2) |
| End | `lab cancel` at the first verified hit: `cancelled`, teardown `succeeded`, `remaining: []`; neither provider listed anything afterwards |

The whole 2048-bit number (512 hex digits) is the base from `random.Random("sha1pow-number:0")`
with the top bit set and the low 8 bytes replaced by the nonce, big-endian; the README gives the
derivation.

## The run

```
lab sweep -c "python experiments/sha1pow/sha1pow.py" \
  --grid zero_bytes=6 --grid work=2199023255552 --grid backend=gpu --seeds 0-1023 \
  --image nvidia/cuda:12.8.1-base-ubuntu24.04 \
  --embarrassingly-parallel --optimize --max-machines 10 --budget 8 \
  --providers vast,runpod --timeout 60m --work-key work --cycles-metric hashes \
  --verifier experiments/sha1pow/verify.py:check --uv-project experiments/sha1pow --yes
```

- `backend=gpu` so that a box whose GPU cannot be used fails the task rather than crawling on
  the CPU (G2 saw that happen on RunPod).
- The small `nvidia/cuda` base image because the default 8.2 GB image times out cold on RunPod
  (see `l3-watcher.md`, ruling R27).
- 1024 tasks is 8 x the expected work, so a hit was all but certain before the work ran out. The
  run was cancelled by hand at the first hit.

## Rates and prices (per card, end-to-end, verified tasks)

| Provider | Card | GH/s (median) | Tasks | $/h | $ per 10^12 hashes | Created to ready |
|---|---|---|---|---|---|---|
| Vast | RTX 4090 | 23.7 | 1 | 0.402 | 0.0047 | 60 s |
| RunPod | RTX 3080 Ti | 9.6 | 1 | 0.18 | 0.0052 | 92 s |
| Vast | RTX 3070 Ti | 6.3 | 1 | 0.108 | 0.0048 | 122 s |
| Vast | Titan Xp | 4.9 | 84 | 0.046-0.048 | 0.0027 | 120-212 s (8 machines) |
| Vast | Titan X (Pascal), sold as Titan Xp | 4.7 | 28 | 0.048 | 0.0028 | (in the row above) |
| Vast | GTX 1070 Ti | 4.0 | 10 | 0.048 | 0.0033 | 150 s |
| Vast | GTX 1080 | 3.9 | 10 | 0.048 | 0.0035 | 390 s |
| RunPod | RTX 2000 Ada | 3.6 | 1 | 0.24 | 0.0185 | 62 s |

The $ per 10^12 hashes column is $/h divided by the measured rate. The optimiser's own figures
(per 10^9 cycles, including each machine's billing tail) are in `fleet_decisions.jsonl`.

## What the optimiser did

- **Opening spread** (20:49): six machines over both providers and five card models: Vast RTX
  3070 Ti and three Titan Xp, RunPod RTX 3080 Ti and RTX 2000 Ada. All were working by 20:53.
- **Pruning** against the $8 budget for all 1024 tasks: it released the worst value while the
  projected total exceeded the budget. That was the RunPod 3080 Ti (projected $9.67), the Vast 3070
  Ti ($9.01), the RunPod RTX 2000 Ada, and an RTX 4090 it had tried ($8.34 projected).
- **Settled fleet** from ~21:05: ten Pascal-generation Vast cards at $0.046-0.048/h, about 47
  GH/s in all, spending about $0.48 an hour.
- **Provider split:** RunPod 2 machines, $0.10; Vast 12 machines, $1.15. RunPod lost on price,
  not on reliability: its list prices ($0.18-0.24/h for these cards) cannot match Vast's
  market for old cards ($0.048/h for a Titan Xp), and this workload's rate per dollar favours old
  Pascal cards.
- The optimiser plans to finish *every* task inside the budget. A "first hit" goal favours speed
  instead (ten 4090s would have found this hit in about 20 min for about the same money). The lab
  has no stop-at-first-hit mode, so the run was stopped by hand.

## Other things the run showed

- The worker's new `uv` fallback (R27) worked on all 14 machines of both providers. Ready times
  were 1-1.5 min on RunPod and 1-6.5 min on Vast.
- `GPU mismatch` was logged, not acted on, three times:
  - two were spellings (`TITAN Xp` against `Titan Xp`);
  - one was a different card (`TITAN X (Pascal)` sold as a Titan Xp). That card did the work at
    4.7 GH/s, and the measured rate, not the listing's name, is what the optimiser uses.
- No interruptions, no dead launches, and no task retried: every verified task passed on its first
  attempt. One create was refused by Vast (`410 Gone`: someone else took the offer first), and
  nothing was created for it.
- The fleet watcher (deployed for G2) ran beside it for two hours and left the live run alone
  (no `watcher_log.jsonl`). The watcher droplet was deleted afterwards (22:56Z).

## Money, all of G2 and G3 (by each run's own accounting)

| What | $ |
|---|---|
| SHA-1 GPU probe (Vast 4090, earlier) | ~0.02 |
| G2 watcher run (`l3-watcher.md`) | 0.37 |
| RunPod diagnostics (default image, then small image without uv) | 0.27 + 0.19 |
| Small-image probes (RunPod, Vast) | 0.11 + 0.13 |
| G3 run | 1.25 |
| **Total** | **~2.34** |

Plus about 3.5 h of the s-1vcpu-1gb watcher droplet (about $0.03). The run accounting charges
each machine a billing tail past its end, so these figures should sit at or above the invoices.
Neither provider's invoice was read for this report.
