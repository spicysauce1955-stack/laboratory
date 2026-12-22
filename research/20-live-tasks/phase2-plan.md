# Phase 2 plan: get the most tries per dollar out of the hardware

Approved by the user on 2026-12-21: a **second $100 budget**, which starts only once phase 1 is closed
(the D=56 run reported, cleanup done).
It covers three things, in the user's words: "improve the vendor support, overall algorithm
improvements and to get the most of the hardware and per $ candidate search we possibly can on this
benchmark". Allowed: trying different hardware, deploying agents, researching online with Tavily.

**The one number every experiment reports:** verified tries per dollar (and tries per second per card),
measured live on the fleet, boot, idle and billing tail included.

Phase 1 baseline:

| Run | Tries per $ | Rate |
|---|---|---|
| D=52, mont32 kernel | about 2.2e12 to 2.4e12 | about 0.5 G/s per Vast RTX 5080 |
| eo kernel | | 0.63 G/s per RTX 5080 |

On Salad, machine time costs half what Vast's does per try.

## Workstreams

Workstreams A and B start at once as desk research, which costs nothing. The rest wait for the
phase 2 budget.

**A. Hardware: which card gives the most tries per $?** (desk research, then probes)
1. Research every card the vendors rent:
   - RTX 3090, 4090, 5090, 4070 Ti and 5070 Ti;
   - A4000/A5000/A6000, L4, L40S, A100 and H100;
   - for each, its integer multiply throughput and its rental price on Vast, RunPod, Salad and others.
2. Probe the top candidates with `gpu_probe.py` (about $0.05 each). The probe also checks correctness on
   each new card model, since the eo kernel is verified on sm_89 and sm_120 only.
3. Budget about $15.

**B. Our existing vendors: higher limits, better code** (user, 2026-12-21: "our existing vendors, just increase their limits and improve the code that utilize them" -- no new providers)
- Vast, RunPod, Salad only. Raise account/platform limits (Salad replica quota, RunPod and Vast account limits; anything needing a support ticket or deposit goes to the user) and lift our own code's limits where they cost supply (Salad's 4 offers per search, the Vast search filters, the `--max-machines` default, per-tick rent pacing).
- Cut boot time: Vast 80-785 s; Salad 15 s to container, then setup -- a pre-built image with python3 + uv + CuPy, or a cached environment; tune the boot allowance and over-provisioning.
- Salad: verify billing tail (portal, needs the user), restart policy, preemption at batch priority. RunPod: stock and prices for 5080/4090, anything blocking it.
- ~$20 including validation runs.

**C. Algorithm and kernel**
1. A Shoup-style fixed-multiplier product. The multiplier is fixed per epoch, so this saves about 25%
   of the multiplies; it needs unrolled code.
2. A cheaper SHA-1 over the fixed 256-byte input (precomputed padding block). Measure how the time
   splits between the multiply and the hash first.
3. Tensor-core int8 research, and the cost of the key-table lookup.
4. Tune the launch size, the task size and `rotate_s`.
5. Every kernel goes behind `mul_impl` (or an equivalent switch) and must pass the probe's state check
   and the CPU comparison.
6. Budget about $15.

**D. Fleet economics**
1. Run optimise mode with measured priors to pick the best cards across vendors by measured tries
   per $.
2. Rent a few cards beyond the target to absorb slow boots.
3. Check mixed fleets (several cards and vendors) end to end.
4. Budget about $35 for end-to-end runs at D=52 and D=56.

**E. The D=64 projection.**
Redo it from the best measured tries per $ and the supply. The phase-1 estimate is about 16,000
RTX 5080 card-hours: about $2,400 on Salad, or about 7 days on 100 cards. Write the options with
prices for the user. **No D=64 run without their go-ahead.**

**Reserve:** about $15.

## Rules carried over

The phase-1 rules still apply:
- the hard cap, with spend checked before every run, recorded in `spend.md`, and a stop-and-report
  before anything would exceed it;
- at most 5 concurrent agents;
- no `lab reconcile --apply`, no SkyPilot restart or upgrade, no scheduler queue writes;
- never touch other people's runs or machines;
- Vast API calls at least 2 s apart;
- no secrets read or printed;
- GPU code runs only on rented machines;
- nothing pushed, merged to main or released without asking.
