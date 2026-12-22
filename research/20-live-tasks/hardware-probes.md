# Hardware probes: which rentable GPU gives the most powchain tries per dollar

Workstream A, phase 2. Measured 2026-12-21 18:32-19:25 UTC on rented cards with
`experiments/powchain/gpu_probe.py` (code 58d12d2, clean tree, image `nvidia/cuda:12.8.1-base-ubuntu24.04`),
one card per run, `lab sweep --embarrassingly-parallel --machines 1 --budget 1`. The desk estimates are in
`hardware-research.md`; this file replaces them with measurements. Total spend **$1.12** (lab figure,
including its provisional Salad billing tail; cap $12). Run ids are in `spend.md` (Phase 2 table).

"G tries/s" is the full step (2048-bit multiply + SHA-1 + key-table lookup) at D=52 at each impl's own tuned launch
config. "T tries/$" = 10^12 tries per dollar = G/s x 3.6 / ($/h). $/h is `billed_dph` from `fleet_state.json`
(Vast: the listed price as the fleet read it, up to the 1.10 x safety factor of R39 on a run too short for a listing;
Salad: the batch price, which is what Salad's price table says). Boot = rent to the loop's first status
(60 s granularity of the loop ticks, so +-60 s).

## 1. Correctness: no mismatch on any card, one harness limit

- **No GPU result ever differed from the CPU reference.** Every card, every impl: the selftest (SHA-1, pow, chain,
  chain edge cases 0 / p-1 / R-1 and multipliers 1 / p-1 / 2^2040) passed, and every timed run's sampled
  final chain states equalled Python (`state_ok`, `rates_state_ok`). In the 9 probe runs (7 card models) where check 1 ran (every
  card below 100 SMs) it passed for mont32, r28, eo and eo16 with equal hit lists, switch logs, `digest_xor` and
  samples. That includes **the first sm_86 (Ampere) runs of these kernels: RTX 3090 (Vast and Salad) and RTX 3080 pass
  everything, all four impls**.
- **Check 1 cannot run on cards with 128+ SMs (RTX 4090 and 5090): a probe-harness limit, not a kernel result.**
  Both exit 1 with `expected exactly one switch on the GPU run, got 1` for all four impls (the same text in 3 retries on
  each run, so every retry cost money: 4090 $0.171, 5090 $0.123 and $0.153). Cause (from reading `gpu_probe.py`
  and `scan_gpu`): check 1 runs `chains=8`, `work=8*4096` with `config=(64, SMALL_PER_SM=4)`, so the target is
  `SMs x 4` internal chains and `split = target / 8`. With 128 SMs split = 64, a chain has 4096/64 = 64 internal steps,
  launches of 1, 4, 16, 64 steps take only 4 `read_live` calls, and the forced switch at call 5 (`SWITCH_AT_CALL`)
  never happens. It works while split <= ~48, i.e. up to about 96 SMs (the 5080 at 84 passes). The probe's rate
  and selftest results on these two cards are valid (they ran before the exit), but their check-1 equality (GPU vs CPU
  hit lists with a forced mid-range switch) is **unverified on sm_89 at 128 SMs and sm_120 at 170 SMs**.
  Suggested fix (not made here, per the brief): `SMALL_PER_SM = 1` or `CHECK1["work"]` larger, plus a test with an SM count of 170.
  Until then a 4090/5090 fleet task is correct only as far as the selftest + state samples show.

## 2. Per card

### RTX 5090 (Vast) run `20261221-185341-3126a2`

NVIDIA GeForce RTX 5090, sm_120, 170 SM, max clock 2.550 GHz, driver 13000, host 142873, billed $0.4579/h, boot (rent to first status, 60 s ticks) 120 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 1.081 | 1.254 | 255 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |
| r28 | 1.185 | 1.327 | 252 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |
| eo | 1.409 | 1.632 | 254 | 24 | NOT RUN (harness: only 1 switch) | pass | pass |
| eo16 | 1.417 | 1.688 | 254 | 96 | NOT RUN (harness: only 1 switch) | pass | pass |

### RTX 5090 (Salad batch) run `20261221-190418-747da0`

NVIDIA GeForce RTX 5090, sm_120, 170 SM, max clock 2.407 GHz, driver 13050, host None, billed $0.2500/h, boot (rent to first status, 60 s ticks) 120 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.810 | 0.933 | 255 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |
| r28 | 0.816 | 0.902 | 252 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |
| eo | 1.019 | 1.149 | 254 | 24 | NOT RUN (harness: only 1 switch) | pass | pass |
| eo16 | 1.032 | 1.185 | 254 | 96 | NOT RUN (harness: only 1 switch) | pass | pass |

### RTX 4090 (Vast) run `20261221-183718-bbc7a0`

NVIDIA GeForce RTX 4090, sm_89, 128 SM, max clock 2.520 GHz, driver 13030, host 152108, billed $0.3550/h, boot (rent to first status, 60 s ticks) 120 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.663 | 0.770 | 194 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |
| r28 | 0.610 | 0.674 | 254 | 16 | NOT RUN (harness: only 1 switch) | pass | pass |
| eo | 0.948 | 1.072 | 250 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |
| eo16 | 0.824 | 0.950 | 254 | 0 | NOT RUN (harness: only 1 switch) | pass | pass |

### RTX 4070 Ti Super (Vast) run `20261221-183723-487e92`

NVIDIA GeForce RTX 4070 Ti SUPER, sm_89, 66 SM, max clock 2.625 GHz, driver 13020, host 154474, billed $0.1683/h, boot (rent to first status, 60 s ticks) 60 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.300 | 0.341 | 194 | 0 | pass | pass | pass |
| r28 | 0.273 | 0.312 | 254 | 16 | pass | pass | pass |
| eo | 0.419 | 0.469 | 250 | 0 | pass | pass | pass |
| eo16 | 0.362 | 0.464 | 254 | 0 | pass | pass | pass |

### RTX 3090 (Salad batch) run `20261221-191707-8fb2e4`

NVIDIA GeForce RTX 3090, sm_86, 82 SM, max clock 1.860 GHz, driver 13050, host None, billed $0.0900/h, boot (rent to first status, 60 s ticks) 60 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.282 | 0.328 | 194 | 0 | pass | pass | pass |
| r28 | 0.258 | 0.292 | 254 | 16 | pass | pass | pass |
| eo | 0.402 | 0.464 | 250 | 0 | pass | pass | pass |
| eo16 | 0.348 | 0.417 | 254 | 0 | pass | pass | pass |

### RTX 3090 (Vast) run `20261221-185349-568d8e`

NVIDIA GeForce RTX 3090, sm_86, 82 SM, max clock 1.695 GHz, driver 13040, host 68003, billed $0.1500/h, boot (rent to first status, 60 s ticks) 540 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.274 | 0.313 | 194 | 0 | pass | pass | pass |
| r28 | 0.251 | 0.282 | 254 | 16 | pass | pass | pass |
| eo | 0.391 | 0.450 | 250 | 0 | pass | pass | pass |
| eo16 | 0.338 | 0.402 | 254 | 0 | pass | pass | pass |

### RTX 5080 (Salad batch) run `20261221-190004-ebebf1`

NVIDIA GeForce RTX 5080, sm_120, 84 SM, max clock 2.760 GHz, driver 13050, host None, billed $0.1500/h, boot (rent to first status, 60 s ticks) 60 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.589 | 0.670 | 255 | 0 | pass | pass | pass |
| r28 | 0.601 | 0.666 | 252 | 0 | pass | pass | pass |
| eo | 0.749 | 0.842 | 254 | 24 | pass | pass | pass |
| eo16 | 0.754 | 0.874 | 254 | 96 | pass | pass | pass |

### RTX 5070 Ti (Vast) run `20261221-184214-ec3bb9`

NVIDIA GeForce RTX 5070 Ti, sm_120, 70 SM, max clock 2.497 GHz, driver 13050, host 29691, billed $0.1550/h, boot (rent to first status, 60 s ticks) 180 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.230 | 0.262 | 255 | 0 | pass | pass | pass |
| r28 | 0.235 | 0.260 | 252 | 0 | pass | pass | pass |
| eo | 0.293 | 0.330 | 254 | 24 | pass | pass | pass |
| eo16 | 0.295 | 0.341 | 254 | 96 | pass | pass | pass |

### RTX 5070 Ti (2nd, same host 29691) (Vast) run `20261221-191127-bf1416`

NVIDIA GeForce RTX 5070 Ti, sm_120, 70 SM, max clock 2.497 GHz, driver 13050, host 29691, billed $0.1550/h, boot (rent to first status, 60 s ticks) 60 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.230 | 0.262 | 255 | 0 | pass | pass | pass |
| r28 | 0.235 | 0.260 | 252 | 0 | pass | pass | pass |
| eo | 0.292 | 0.330 | 254 | 24 | pass | pass | pass |
| eo16 | 0.294 | 0.341 | 254 | 96 | pass | pass | pass |

### RTX 3080 (Vast) run `20261221-184727-29c35b`

NVIDIA GeForce RTX 3080, sm_86, 68 SM, max clock 1.770 GHz, driver 13050, host 139881, billed $0.1017/h, boot (rent to first status, 60 s ticks) 60 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.213 | 0.244 | 194 | 0 | pass | pass | pass |
| r28 | 0.196 | 0.220 | 254 | 16 | pass | pass | pass |
| eo | 0.307 | 0.357 | 250 | 0 | pass | pass | pass |
| eo16 | 0.266 | 0.320 | 254 | 0 | pass | pass | pass |

### RTX 4070 Ti (Vast) run `20261221-185345-51e9e9`

NVIDIA GeForce RTX 4070 Ti, sm_89, 60 SM, max clock 2.625 GHz, driver 13000, host 68388, billed $0.1367/h, boot (rent to first status, 60 s ticks) 480 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.309 | 0.360 | 194 | 0 | pass | pass | pass |
| r28 | 0.284 | 0.314 | 254 | 16 | pass | pass | pass |
| eo | 0.444 | 0.501 | 250 | 0 | pass | pass | pass |
| eo16 | 0.384 | 0.444 | 254 | 0 | pass | pass | pass |

### RTX 5060 Ti (Vast) run `20261221-184807-54e6cd`

NVIDIA GeForce RTX 5060 Ti, sm_120, 36 SM, max clock 2.602 GHz, driver 13000, host 160054, billed $0.1017/h, boot (rent to first status, 60 s ticks) 60 s

| impl | full G tries/s | mul_only G/s | regs | local B | check 1 | selftest (sha1/pow/chain/edges) | state sample |
|---|---|---|---|---|---|---|---|
| mont32 | 0.202 | 0.234 | 255 | 0 | pass | pass | pass |
| r28 | 0.209 | 0.234 | 252 | 0 | pass | pass | pass |
| eo | 0.261 | 0.298 | 254 | 24 | pass | pass | pass |
| eo16 | 0.263 | 0.308 | 254 | 96 | pass | pass | pass |



## 3. Summary (eo, the default impl)


| card | vendor | $/h | eo G/s | best impl G/s | T tries/$ (eo) | T tries/$ incl. boot (1 h of work + boot paid) | boot s |
|---|---|---|---|---|---|---|---|
| RTX 5080 | Salad batch | 0.1500 | 0.749 | 0.754 | 18.0 | 17.7 | 60 |
| RTX 3090 | Salad batch | 0.0900 | 0.402 | 0.402 | 16.1 | 15.8 | 60 |
| RTX 5090 | Salad batch | 0.2500 | 1.019 | 1.032 | 14.7 | 14.2 | 120 |
| RTX 4070 Ti | Vast | 0.1367 | 0.444 | 0.444 | 11.7 | 10.3 | 480 |
| RTX 5090 | Vast | 0.4579 | 1.409 | 1.417 | 11.1 | 10.7 | 120 |
| RTX 3080 | Vast | 0.1017 | 0.307 | 0.307 | 10.9 | 10.7 | 60 |
| RTX 4090 | Vast | 0.3550 | 0.948 | 0.948 | 9.6 | 9.3 | 120 |
| RTX 3090 | Vast | 0.1500 | 0.391 | 0.391 | 9.4 | 8.2 | 540 |
| RTX 5060 Ti | Vast | 0.1017 | 0.261 | 0.263 | 9.2 | 9.1 | 60 |
| RTX 4070 Ti Super | Vast | 0.1683 | 0.419 | 0.419 | 9.0 | 8.8 | 60 |
| RTX 5070 Ti | Vast | 0.1550 | 0.293 | 0.295 | 6.8 | 6.5 | 180 |
| RTX 5070 Ti (2nd, same host 29691) | Vast | 0.1550 | 0.292 | 0.294 | 6.8 | 6.7 | 60 |

The 5070 Ti was probed twice; both runs were the same physical Vast host (29691), so they are one sample, not two.
Its rate is about half the model's (hash-only 2.5 G/s against 6.4 on the 5080 at 70/84 of the SMs), which
points at a clock-limited host rather than at the card; treat the 5070 Ti as "unmeasured on a healthy host".

Not obtained: **RTX 4090 and RTX 4070 Ti Super on Salad, RTX 4070 Ti on Salad**: at batch priority Salad listed 0 available
for the 4090 (18:32), 4070 Ti Super (18:32, 19:11, 19:19), 4070 Ti (18:51, 19:19) and the 5090 (18:51; 2 at 19:04); the
4090 later had 2 available, the container group sat in `booting` for 21 min and was cancelled ($0.14 lab figure, no
instance ever ran). The first Salad 3090 try (18:32) did the same (21 min, cancelled, $0.078) while its retry at 19:17
ran in 60 s. 2 of 8 Salad launches never got a host. No result on any card is a Salad 4090; a Vast 4090 next to it was
measured (below), so the vendor comparison on one card is the **5090** (Salad 1.019, Vast 1.409) and the 3090 (Salad
0.402, Vast 0.391), plus the 5080 (Salad 0.749 here; the earlier Vast figure was 0.633-0.70, `kernel-report.md`).
The brief's "Salad 5080 and Vast 4090" extras were done: Salad 5080 above, Vast 4090 above. RunPod was not used (no stock
information beyond research/19; Salad and Vast covered every card).

## 4. Ranking

By **tries per dollar** (eo, steady state; including boot in the last column of section 3):

| # | Card + vendor | T tries/$ | G tries/s | $/h |
|---|---|---|---|---|
| 1 | RTX 5080, Salad batch | 18.0 | 0.749 | 0.150 |
| 2 | RTX 3090, Salad batch | 16.1 | 0.402 | 0.090 |
| 3 | RTX 5090, Salad batch | 14.7 | 1.019 | 0.250 |
| 4 | RTX 4070 Ti, Vast | 11.7 | 0.444 | 0.137 |
| 5 | RTX 5090, Vast | 11.1 | 1.409 | 0.458 |
| 6 | RTX 3080, Vast | 10.9 | 0.307 | 0.102 |
| 7 | RTX 4090, Vast | 9.6 | 0.948 | 0.355 |
| 8 | RTX 3090, Vast | 9.4 | 0.391 | 0.150 |
| 9 | RTX 5060 Ti, Vast | 9.2 | 0.261 | 0.102 |
| 10 | RTX 4070 Ti Super, Vast | 9.0 | 0.419 | 0.168 |
| 11 | RTX 5070 Ti, Vast (one throttled host?) | 6.8 | 0.293 | 0.155 |

By **tries per second per machine**: 5090 Vast 1.409, 5090 Salad 1.019, 4090 Vast 0.948, 5080 Salad 0.749, 4070 Ti 0.444,
4070 Ti Super 0.419, 3090 0.40, 3080 0.307, 5070 Ti 0.293, 5060 Ti 0.261.

Against the desk estimates (`hardware-research.md`): 4090 +1%, 4070 Ti -1%, 3090 -2%/+1% (Ampere k matches Ada's, as
assumed), 3080 -10%, 5060 Ti -10%, 4070 Ti Super -16%, 5090 +8% on Vast but -22% on Salad, 5070 Ti -47%. So the model
is good to about +-15% except where the host clocks differ (Salad's 5090: smi 2017 MHz against 2542 on Vast).
The vendor effect is real and large: Salad batch is 1.5-1.9x better per dollar than Vast for the same card (5090: 14.7 against 11.1;
3090: 16.1 against 9.4), at the price of availability.

## 5. Which impl wins per architecture

| Arch | cards | mont32 | r28 | eo | eo16 | winner |
|---|---|---|---|---|---|---|
| sm_86 (Ampere) | 3090, 3080 | 1.00 | 0.92-0.94 | **1.43-1.44** | 1.23-1.26 | **eo** (+43%); eo16 14% behind |
| sm_89 (Ada) | 4090, 4070 Ti, 4070 Ti Super | 1.00 | 0.92 | **1.40-1.43** | 1.21-1.24 | **eo** (+40-44%) |
| sm_120 (Blackwell) | 5090, 5080, 5070 Ti, 5060 Ti | 1.00 | 1.01-1.10 | 1.26-1.30 | 1.27-1.31 | **eo = eo16** within 1% (noise); eo16 spends 96 B of local memory against 24 B |

(Ratios to mont32 of the full step.) `eo` is the right default everywhere; `eo16` is no faster on Blackwell beyond noise and
loses 14% on Ampere/Ada; `r28` is below mont32 on sm_86/89 and +1-10% on sm_120, never the pick. Registers: mont32 194 (sm_86/89) or 255
(sm_120), eo 250 (sm_86/89) or 254 + 24 B local (sm_120), eo16 254 with 0 B (sm_86/89) or 96 B (sm_120), r28 254 + 16 B local (sm_86/89) or 252 (sm_120).
The tuned `per_sm` is 1024-4096 and flat (+-3%) as before. Boot costs: 60-540 s; Vast's slow ones (4070 Ti 480 s, 3090 540 s)
cost a minute of billing at these prices (incl.-boot column, -1.4 and -1.2 T/$ for a one-hour task, nothing for a 3 h task).

## 6. Recommended mix for the D runs

Priorities, by tries/$ and by what a run can actually rent (Salad gives at most 4 machines per class per search, so a
big fleet needs Vast to fill):

1. **RTX 5080, Salad batch** ($0.15/h, 18 T/$, 0.75 G/s, 67 available at 19:00): the primary. The one Salad 5080 probe booted in 60 s (one sample); the cap on rate is the 4-per-search rule (the SCALE run needed 14.5 min for 32).
2. **RTX 3090, Salad batch** ($0.09/h, 16 T/$, 0.40 G/s, 11-21 available): second. One of two launches never allocated
   (21 min), so ask for it alongside, not instead of, the others.
3. **RTX 5090, Salad batch** ($0.25/h, 14.7 T/$, 1.02 G/s) when it has stock (0-2 available at the three looks): opportunistic, not planned.
4. **Vast fill**, in this order: **RTX 5090 ($0.46, 11.1 T/$, 1.41 G/s, 290 offers)** for rate per machine, **RTX 4070 Ti** ($0.14, 11.7 T/$, thin: 7 offers, slow boot),
   **RTX 3080** ($0.10, 10.9 T/$), the **5080** (earlier measurement 11.5 T/$ at the typical $0.22). RTX 4090 on Vast (9.6) is acceptable
   filler but beaten by the 5090 on both axes.
5. **Do not rent** on Vast: RTX 5070 Ti (6.8, measured on one host), 4070 Ti Super and 5060 Ti (9.0-9.2: a third worse than
   the Salad cards), the 3090 on Vast (9.4, 9-minute boots) except as a last resort.
6. Salad at **batch** only (cheapest tier; boot time by tier was not compared here), never `medium`: the research table puts medium at 8-10 T/$, no better than Vast.

Mix for a run that wants ~30 machines: up to 4 Salad 5080 + 4 Salad 3090 + 4 Salad 5090 per search (repeating every 2 min),
with the Vast 5090 / 4070 Ti / 3080 filling the rest (`--providers vast,salad --salad-priority batch`, `--accelerators` lists the models).
Do not mix RTX 4090/5090 into a run that needs check 1 verified before it starts until the harness limit in section 1 is fixed.

## 7. Caveats

- One host per card (two probes of the 5070 Ti hit the same Vast machine); a rate is a host, not a model. The Salad 5090 vs
  Vast 5090 gap (28%) shows how much a host can move the number.
- $/h is what the fleet recorded at the time; Vast prices move hour to hour (the 4090 listed $0.35 here against the $0.46 median in the research).
- The 3 retries of the failed check-1 runs (4090, 5090 x2) are repeats of the same probe, so each card's rate row is from
  attempt 1 of 3 (the three attempts agreed to 0.2%).
- Salad `spent_usd` is mostly its provisional 1,860 s billing tail (a 3-minute 5080 run is $0.085 of which $0.007 is machine time),
  so the lab's own total ($1.12) overstates real Salad spend.
