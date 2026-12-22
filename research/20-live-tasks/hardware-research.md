# Which rentable GPU gives the most powchain tries per dollar (and per second)

Desk research, 2026-12-21. No rentals, no spend. Extends `research/19-multi-provider-fleet/`
(RunPod and Salad mechanics are not repeated here). Everything is either sourced or marked
**(est.)**. The estimates are a simple scaling model, not measurements; section 4 says where it breaks.

## 1. The scaling rule

The kernel is bound by 32-bit IMAD / IMAD.HI issue slots (`kernel-report.md`: the 5080 reaches 95-98% of
a 64-lane/clock/SM slot roof on the multiply). So, per card:

    tries/s  =  k_arch  x  SM count  x  boost clock (GHz)

`k` is calibrated from our two live measurements (full step, `mul_impl=eo`, D=52):

| Arch | Calibration | k (G tries/s per SM per GHz) |
|---|---|---|
| sm_120 (Blackwell consumer) | RTX 5080: 0.70 G/s (runs gave 0.694-0.722), 84 SM, 2.617 GHz | 0.00318 |
| sm_89 (Ada) | RTX 4080: 0.552 G/s, 76 SM, 2.505 GHz | 0.00290 |

The Ada k is 9% lower than the Blackwell k. The 4080's multiply-only run reached about 85% of its slot roof against
95-98% on the 5080, so the gap is code generation or achieved clock, not hardware. For every architecture
we have not measured (sm_86, sm_80, sm_90) the model uses the **Ada k (the lower one)**. Treat those rows
as +-25% at best (section 4).

Units: "T tries/$" = 10^12 tries per dollar = G tries/s x 3.6 / ($/h). The 5080 at $0.22/h on Vast
is 11.5 T/$ using the measured rate.

## 2. Per-card hardware and estimated rate

Integer multiply throughput: NVIDIA's CUDA Programming Guide (archive 12.8, "Throughput of Native
Arithmetic Instructions", https://docs.nvidia.com/cuda/archive/12.8.0/cuda-c-programming-guide/index.html)
gives **64 results/clock/SM for 32-bit integer multiply, multiply-add and extended-precision
multiply-add** from cc 7.x through 9.0 (the fetched table has merged cells; the 64 spans 8.0, 8.6, 8.9 and 9.0).
That table has no cc 12.0 column in this archive; sm_120 at 64/clk is **inferred** from the 5080 reaching
95-98% of a 64-lane roof (kernel-report.md). So the per-SM rate is the same 64 on every card below
(Ampere sm_80 and sm_86, Ada sm_89, Hopper sm_90, Blackwell sm_120). Only SM count and clock differ. H100 and A100
do **not** get a bigger integer multiplier (no extra IMAD lanes; their strength is FP64 and tensor cores, which
this workload does not use).

Register file: 64K 32-bit registers per SM on all these architectures (NVIDIA CUDA guide technical-specs table;
recalled from memory, not re-fetched this session). At ~250 registers per thread an SM holds
65,536 / 256 (allocation granularity) = **256 threads = 8 warps**, for every card. The resident-thread caps
(1536 on sm_86/89/120, 2048 on sm_80/90) never bind. So occupancy is identical across the
list and is not a differentiator; the probes' `per_sm` tuning came out flat (+-3%).

SM counts and boost clocks are NVIDIA's published specs from memory (not re-fetched), except
the 5080/4080 which match the kernel report. Rented cards rarely hold the spec boost clock, and the clocks
below are boost, not sustained; that cancels for the ratio only if all cards droop equally. They do
not (datacenter cards and power-limited hosts droop more).

| Card | Arch | SMs | Boost GHz | Est. G tries/s | k used |
|---|---|---|---|---|---|
| RTX 3060 12GB | sm_86 | 28 | 1.777 | 0.14 (est.) | Ada |
| RTX 3070 | sm_86 | 46 | 1.725 | 0.23 (est.) | Ada |
| RTX 3080 10GB | sm_86 | 68 | 1.710 | 0.34 (est.) | Ada |
| RTX 3090 | sm_86 | 82 | 1.695 | 0.40 (est.) | Ada |
| RTX 4060 Ti | sm_89 | 34 | 2.535 | 0.25 (est.) | Ada |
| RTX 4070 | sm_89 | 46 | 2.475 | 0.33 (est.) | Ada |
| RTX 4070 Ti | sm_89 | 60 | 2.610 | 0.45 (est.) | Ada |
| RTX 4070 Ti Super | sm_89 | 66 | 2.610 | 0.50 (est.) | Ada |
| **RTX 4080** | sm_89 | 76 | 2.505 | **0.552 measured** | (calibration) |
| RTX 4090 | sm_89 | 128 | 2.520 | 0.94 (est.) | Ada |
| RTX 5060 Ti | sm_120 | 36 | 2.572 | 0.29 (est.) | Blackwell |
| RTX 5070 | sm_120 | 48 | 2.510 | 0.38 (est.) | Blackwell |
| RTX 5070 Ti | sm_120 | 70 | 2.452 | 0.55 (est.) | Blackwell |
| **RTX 5080** | sm_120 | 84 | 2.617 | **0.70 measured** | (calibration) |
| RTX 5090 | sm_120 | 170 | 2.407 | 1.30 (est.) | Blackwell |
| RTX A4000 | sm_86 | 48 | 1.560 | 0.22 (est.) | Ada |
| RTX A5000 | sm_86 | 64 | 1.695 | 0.31 (est.) | Ada |
| RTX A6000 | sm_86 | 84 | 1.800 | 0.44 (est.) | Ada |
| L4 | sm_89 | 58 | 2.040 | 0.34 (est.) | Ada |
| L40S | sm_89 | 142 | 2.520 | 1.04 (est.) | Ada |
| A100 (40/80GB) | sm_80 | 108 | 1.410 | 0.44 (est.) | Ada |
| H100 SXM | sm_90 | 132 | 1.980 | 0.76 (est.) | Ada |

H100 PCIe (114 SM, 1.755 GHz) would be ~0.58 G/s (est.). The H100 SXM boost is the spec maximum; sustained
is lower, so 0.76 is an upper bound.

**AMD.** Rentable: MI300X $1.71 (TensorWave, quote only) to $2.39 (RunPod) per hour, $2.59 DigitalOcean, MI325X $2.25-3.80
(thundercompute.com/blog/amd-mi300x-pricing; getdeploying.com; vramstack.com, all Dec 2026). Consumer RX 7900 XT/XTX are listed on
Salad at $0.16-0.17 by the aggregator getdeploying.com, but Salad's own pricing page (fetched today) lists no AMD
class, so treat that as **unverified**. Porting cost is real: `powchain.cu` uses PTX carry-chain primitives
(`mad.lo.cc`/`madc.hi.cc`, `IMAD.WIDE`-shaped code), which do not exist in HIP. It would need a rewrite onto
`v_mad_u64_u32` or `__umulhi`, CuPy-ROCm instead of CuPy-CUDA, and a re-tune. I did not find a source for CDNA/RDNA 32-bit
integer multiply rate (my recollection is that wide integer multiply is slower than FP32 on AMD, i.e. no better
than NVIDIA's 64/clk, but this is **unsourced**). At $1.7-2.4/h an MI300X (304 CUs) would need roughly
15-20x a 5080's rate to match the 5080's $/try at $0.22, which is implausible for an integer-multiply-bound kernel. **Not worth
porting.**

## 3. Prices (US$ per GPU-hour) and tries per dollar

Sources, all read 2026-12-21 unless noted:

- **Vast.ai**: aliteq.com/vast-ai-pricing, "read Dec 21, 2026, 18:20 UTC", a third-party hourly scrape of Vast's
  feed (not Vast's own page). Columns used: on-demand *typical* (median of live offers), interruptible *typical*,
  and offer count. "From" values are the cheapest single listing and are less reliable (the page itself marks
  some as broken/25th percentile). Cross-checks: altstreet.investments (Dec 19, cheapest spot listings: 5080 $0.12, 4090 $0.05,
  3090 $0.05, 4080 $0.09, which are single hosts, e.g. China or Texas, and not a supply), Vast's own pricing page via
  markaicode.com (Nov 16: 4090 median $0.50, 5090 $0.63, 3090 $0.20; consistent).
- **SaladCloud**: https://salad.com/pricing (fetched today; Lowest/Batch tier, vCPU and RAM included). Lowest is the most
  interruptible; Medium and Low have ~30 min minimum run before reallocation. Salad's pricing page adds 3060/3070 only "from $0.015" in the
  portal (actual rate unknown). Salad supply counts were not in the fetched text.
- **RunPod**: runpod.io/pricing, "Updated December 15, 2026" (research/19 runpod.md), plus Community prices from cloudgpuhub.com,
  neroengine.com, aliteq.com/runpod-review (Dec 2026; Community is "often out of stock"). RunPod does not list 5080, 4080, 4070 Ti, or
  3060-3080. Secure: 4090 $0.89, 5090 $1.39, 3090 $0.50, A5000 $0.27, L4 $0.69, L40S $1.09. Fresh-account cap: 8 GPUs (runpod.md).
- **Spheron** (marketplace with API): 4090 $0.59 on-demand / $0.36 spot, 5090 $0.84 / $0.44, MI300X $3.59 (spheron.network/gpu-rental;
  its blog posts of the same month quote $0.72-0.78 for 4090/5090 on-demand, so its price moves a lot). Never cheaper than Vast or Salad
  per card here; not investigated further.
- **Others checked, not competitive for this**: Lambda (no consumer cards), Hyperstack (no consumer cards, A100 $1.35, H100 $1.90),
  TensorDock (already ruled out in research/19), AMD clouds (above).

### T tries per dollar (10^12 tries/$), estimated from section 2 rates

Blank = the vendor does not list the card. Vast offer counts are from the same Dec 21 scrape.

| Card | Est. G/s | Vast on-demand typical ($, T/$) | Vast interruptible typical | Salad Lowest | Salad Medium | RunPod Community | Vast offers |
|---|---|---|---|---|---|---|---|
| RTX 4090 | 0.94 | 0.46 -> 7.3 | 0.38 -> 8.9 | **0.16 -> 21.0** | 0.347 -> 9.7 | 0.34 -> 9.9 | 277 |
| RTX 4070 Ti | 0.45 | 0.13 -> 12.6 | 0.13 -> 12.6 | 0.08 -> 20.4 | 0.16 -> 10.2 | | 7 |
| RTX 3080 10GB | 0.34 | 0.14 -> 8.7 | 0.12 -> 10.1 | 0.06 -> 20.2 | 0.123 -> 9.9 | | 59 |
| RTX 4070 Ti Super | 0.50 | 0.14 -> 12.8 | 0.11 -> 16.3 | 0.09 -> 20.0 | 0.19 -> 9.5 | | 23 |
| RTX 5070 Ti | 0.55 | 0.19 -> 10.4 | 0.16 -> 12.3 | 0.10 -> 19.7 | 0.213 -> 9.2 | | 69 |
| RTX 5090 | 1.30 | 0.63 -> 7.4 | 0.53 -> 8.9 | 0.25 -> 18.8 | 0.483 -> 9.7 | 0.69 -> 6.8 | 290 |
| RTX 4080 (meas.) | 0.552 | 0.25 -> 7.9 | 0.17 -> 11.7 | 0.11 -> 18.1 | 0.217 -> 9.2 | | 16 |
| RTX 5070 | 0.38 | 0.15 -> 9.2 | 0.12 -> 11.5 | 0.08 -> 17.3 | 0.16 -> 8.6 | | 53 |
| RTX 4070 | 0.33 | 0.13 -> 9.1 | 0.12 -> 9.9 | 0.07 -> 17.0 | 0.133 -> 8.9 | | 17 |
| RTX 5080 (meas.) | 0.70 | 0.22 -> 11.5 | 0.20 -> 12.6 | 0.15 -> 16.8 | 0.263 -> 9.6 | | 93 |
| RTX 3090 | 0.40 | 0.20 -> 7.3 | 0.15 -> 9.7 | 0.09 -> 16.1 | 0.163 -> 8.9 | 0.22 -> 6.6 | 147 |
| RTX 5060 Ti | 0.29 | 0.12 -> 8.8 | 0.10 -> 10.6 | 0.07 -> 15.2 | 0.127 -> 8.4 | | 124 |
| RTX 4060 Ti | 0.25 | 0.12 -> 7.5 | 0.093 -> 9.7 | 0.08 -> 11.2 | 0.12 -> 7.5 | | 35 |
| RTX 3070 | 0.23 | 0.096 -> 8.6 | 0.08 -> 10.4 | portal only | | | 37 |
| RTX 3060 | 0.14 | 0.074 -> 7.0 | 0.059 -> 8.8 | portal only | | | 95 |
| RTX A4000 | 0.22 | 0.11 -> 7.1 | 0.092 -> 8.5 | | | | 48 |
| RTX A5000 | 0.31 | 0.23 -> 4.9 | 0.22 -> 5.1 | | | 0.16 -> 7.1 | 28 |
| RTX A6000 | 0.44 | 0.48 -> 3.3 | 0.36 -> 4.4 | | | 0.33 -> 4.8 | 19 |
| L40S | 1.04 | 0.67 -> 5.6 | 0.44 -> 8.5 | | | 0.79 -> 4.7 | 32 |
| L4 | 0.34 | 0.32 -> 3.9 | 0.27 -> 4.6 | | | 0.44 -> 2.8 | 14 |
| A100 SXM4 40GB | 0.44 | 0.68 -> 2.3 | 0.47 -> 3.4 | | | | 43 |
| H100 SXM | 0.76 | 2.70 -> 1.0 | 1.73 -> 1.6 | | | 2.69 -> 1.0 | 12 |

Cheapest single Vast listings ("on-demand from", scrape above), an upper bound on what a lucky sweep of offers
gets, single hosts only: 4070 Ti Super $0.068 -> 24 T/$; 3080 $0.068 -> 18; 3090 $0.067 -> 18; 3070 $0.049 -> 17;
5060 Ti $0.069 -> 15; 5080 $0.17 -> 15; 3060 $0.034 -> 15; 4090 $0.41 -> 8.

### Reading the table

1. **Price per try is nearly flat across the mid-range**; it is not a "bigger card is better" or "smaller is better"
   market. The k-times-SMs-times-clock cost of a try is the same silicon work everywhere, and consumer pricing
   tracks silicon. Data-centre cards (A100, H100, L4, A-series, L40S) are 2-10x worse per dollar because their prices carry
   FP64/tensor/HBM that this workload never uses.
2. **The big spread is the vendor and the tier, not the card.** Salad Lowest is about 1.5-2.5x better than Vast median for the same
   card: 16-21 T/$ against 7-13. The price is preemption: Lowest is the most interruptible tier. Salad's Medium tier is
   no better than Vast. (Salad is also where the prior research found boot problems; see memory note on the Salad boot bug.)
3. On non-preemptible Vast on-demand typical prices the best are the 4070 Ti Super (12.8), 4070 Ti (12.6), 5080 (11.5),
   5070 Ti (10.4); the 4090 and 5090 are the worst of the consumer cards (7.3-7.4) because their market price carries a
   "flagship" premium greater than their SM-count advantage. Interruptible Vast closes the gap slightly (4070 Ti Super 16.3).
4. **Fastest per second per card** is not the cheapest per try. It matters only if the fleet is limited by machine count (RunPod 8-GPU cap,
   Salad capacity, rental setup time) and not by dollars.

## 4. Where the estimates are unreliable

- **sm_86 (all Ampere consumer/workstation rows, 3060-3090, A4000-A6000)**: I assumed the Ada k. Ampere has the same 64/clk IMAD
  rate (NVIDIA table, merged cell), but the eo kernel was tuned and measured on sm_89/sm_120 only and its register count (~250)
  is at the cap; ptxas on sm_86 may spill or schedule differently. The README warns to run `gpu_probe.py` on a
  new model first. The error could be +-25%, in either direction. One probe of a 3090 tells you the k for 3060-3090 and A4000-A6000 (all GA10x).
- **sm_80 / sm_90 (A100, H100)**: same warning. Their clocks (1.41 and 1.98 GHz) are what keeps them slow; the A100 and H100 rows are
  therefore dominated by price, and no k error of 25% makes them competitive (they would need 3-7x).
- **Boost clock is a spec number.** Datacenter and cloud hosts, power-limited consumer boxes and multi-GPU chassis
  hold less. Our two measurements already embed some of that (the 4080's lower k may be exactly that). Real clocks vary host to host
  (5080 mont32 ranged 0.543-0.566 between boxes).
- **Small-SM cards (3060, 4060 Ti, 5060 Ti)**: launch/overhead and the CPU side (referee round trips, SHA table lookup) matter more per try,
  and 8-12 GB VRAM is irrelevant here but 4 vCPU hosts may throttle; the model ignores it.
- **Vast prices are a scrape of a third party** of a moving marketplace (the same card moved 13% in hours per findstack.com), and "typical" is
  a median across hosts of very different quality. Offers marked 7-17 (4070 Ti, 4070, 4080, A100) can vanish.
- **Salad Lowest** can be pre-empted at any time; the research/19 notes already cover the controller/boot issues. Its stock of 3060/3070 cards (the cheapest
  per hour) is unknown; its pricing page does not show a per-card count in the text I fetched.
- The T/$ figures ignore provision/boot time and the ~$0.05 probe overhead (a fixed cost per machine that favours fewer, faster machines, i.e.
  4090/5090, for short tasks).

## 5. Shortlist to probe live (about $0.05 each)

Ranked by value of the information, not just by estimated rank:

| # | Card (where) | Why probe it |
|---|---|---|
| 1 | **RTX 4090** (Salad Lowest $0.16, else RunPod Community $0.34 or Vast ~$0.41-0.46) | Top estimated T/$ among cards with a known k (sm_89, so the estimate is reliable); highest rate on Ada (est. 0.94 G/s); the one card with supply on all three vendors (Vast 277 offers). Confirms the Salad premise. |
| 2 | **RTX 5090** (Salad Lowest $0.25, Vast $0.63, RunPod $0.69) | Fastest card (est. 1.30 G/s) on the calibrated Blackwell k, so the estimate is solid; 290 Vast offers; the pick if the limit is machine count or the 8-GPU RunPod cap. |
| 3 | **RTX 4070 Ti Super** (Vast $0.14 typical, $0.068 from; Salad $0.09) | Best on-demand T/$ (12.8, up to ~24 on the cheapest listings), sm_89 so k is reliable, 16 GB, 23 offers. |
| 4 | **RTX 3090** (Vast 147 offers at $0.20 typical, $0.067 from; Salad $0.09) | Settles the whole Ampere family (3060-3090, A4000-A6000) with one probe, since all are GA10x sm_86. Largest cheap supply. If its k matches Ada it unlocks the cheapest listings on the market. |
| 5 | **RTX 5070 Ti** (Vast 69 offers $0.19; Salad $0.10) | sm_120 (calibrated k), 70 SM, 12.3 T/$ interruptible, 19.7 on Salad; 5080's closest sibling with real supply. |
| 6 | **RTX 3080 10GB** (Salad Lowest $0.06; Vast 59 offers $0.14) | Cheapest hourly card with a published Salad price; 20 T/$ there. A second sm_86 data point (with the 3090) to see whether Ampere k depends on SM count. |
| 7 | **RTX 4070 Ti** (Vast $0.13, 7 offers; Salad $0.08) | 20 T/$ on Salad, 12.6 on Vast. Thin Vast supply, so only if Salad is in use. |
| 8 | **RTX 5060 Ti** (Vast 124 offers at $0.12; Salad $0.07) | Deepest supply of the cheap cards on Blackwell (known k); tests whether a small-SM card keeps its model rate. 15 T/$ on Salad. |
| optional | **L40S or one H100 interruptible** (Vast $0.20-0.44 from) | Only to confirm "data-centre cards are not worth it" (est. 3-8 T/$) if someone doubts the model; a single probe each. |

Skip: RTX 3060/3070 until the 3090 shows Ampere's k is not below Ada's; A100, A6000, L4 and AMD (poor T/$ or a port).

## 6. What would change the ranking

- A measured Ampere k 20-30% above the Ada k puts the 3090/3080/3070 at the top of the Vast on-demand list (they would reach ~9-11 T/$
  typical and 20+ on the cheapest listings); 20-30% below pushes them down to 5-7.
- Salad Lowest availability for 4090/5090 at the published price. If Salad cannot deliver the cards in volume, the fleet is
  on the Vast row of the table (4070 Ti Super, 5080, 5070 Ti at 10-13 T/$).
- A kernel change (e.g. the "Shoup-style fewer products" idea in kernel-report.md, ~25% fewer products) scales all cards equally and changes none of the ranking.
