# Informed fixed fleet 1: 20 x RTX 4080 requested (supplementary, outside the protocol, with hindsight)

> **Supplementary.** This run is **not** one of the evaluation protocol's pairs and does not count
> toward its verdict. It answers a separate question: does live optimisation (`--optimize`) beat
> a fixed fleet of the best-value GPU model, **chosen with hindsight**? The model is the RTX 4080
> because pair 1's optimised run (`20261218-093056-67a054`) *measured* it as its best value per
> Gmodmult. A user choosing a fixed fleet beforehand would not have had that measurement. The
> protocol's own baseline is the naive "cheapest per hour" fleet (pair 1: Titan Xp). n = 1.

## What ran

- **Run:** `20261218-101530-149b98` (sweep id the same). `lab sweep` exited 0 at 10:15:35Z.
- **Command:** identical to pair 1's baseline (`pair.json` `baseline.command`) except for
  `--accelerators RTX_4080` (the harness spelling, `gpu_name.replace(" ", "_")`) and `--machines 20`:

  ```
  uv run lab sweep --embarrassingly-parallel --budget 8 --accelerators RTX_4080 --machines 20 \
    --max-machines 20 --seeds 0-94 --grid work=137438953472 --grid batch=65536 --work-key work \
    --cycles-metric modmults --uv-project experiments/modmult \
    --command "python experiments/modmult/modmult.py" \
    --verifier experiments/modmult/verify.py:check --timeout 120m --yes
  ```

  Workload: `seeds=0-94;work=137438953472;batch=65536;timeout=120m` (95 tasks, 13,056.7 Gmodmult).
  Branch `feat/vast-fleet` at 0c14bbc.
- **Wait:** `uv run lab wait 20261218-101530-149b98 --timeout 3h` exited 0.

## Sizing (the protocol's rule, step 6, with the model fixed to the RTX 4080)

- **One** read-only offer search at 10:15:22Z: `VastFleet.search(gpu_names=["RTX 4080"],
  disk_gb=30, min_cuda=12.8)`, all other filters at their defaults (num_gpus=1, reliability ≥ 0.95,
  rentable, not rented, disk ≥ 30 GB, bandwidth ≤ $0.02/GB up and down). These are the harness's
  filters: `disk_gb` is the optimised run's `fleet_spec.json` value and `min_cuda` its default.
- **RTX 4080 offers seen: 7**, at $0.1817, 0.2100, 0.2257, 0.2350, 0.2350, 0.2417 and 0.2897/h.
- `dph` = **$0.18167/h** (the cheapest). `T_opt_hours` = 1969.264523 / 3600 = 0.547018 h.
- `floor(8 / (0.18167 x 0.547018))` = 80, so **N = min(20, 80) = 20** (capped).
- The submit followed 7 s after the search, with nothing in between.

## Result

| | |
|---|---|
| status | **succeeded**: `all 95 tasks verified` |
| tasks verified | **95 / 95**: 0 failed, 95 self-checks passed, 0 wrong results |
| T to the last verified task | **2518.2 s (41.97 min)** |
| wall (manifest `started_at` → `ended_at`) | 2564.2 s (42.74 min): 10:15:35.9Z → 10:58:20.1Z |
| spend recorded (`spent_usd` = `committed_usd`) | **$1.9065** (of $8; `over_budget` false) |
| spend, Vast-billed (settled) | **$1.486**: GPU $1.403, disk $0.069, bandwidth $0.014 |
| $ per Gmodmult, recorded / Vast-billed | 1.460e-4 / 1.138e-4 |
| fleet rate (Gmodmult / T) | 5.19 Gmodmult/s; median task 0.681 Gmodmult/s |
| machines | **10 x RTX 4080** (14 creates, 4 refused by Vast); **peak live 10, against N = 20** |
| median boot / median machine life | 75 s / 38.9 min |
| tail | `tail_s` 258 s; last first assignment → last verified 212 s; 0 backups, 0 holds |
| dead launches | 0 |
| loop | `loop_failure` null, `problems` and `missing` empty |

Tasks verified over time, as read from the local `fleet_state.json` every 5 min: 0 (10:16, 5
live), 4 (10:21, 7 live), 14 (10:26, 8), 25 (10:31, 9), 36 (10:36, 10), 53 (10:41), 65 (10:46),
81 (10:51), 94 (10:56, 2 live), then 95.

## Spend: recorded against Vast-billed

- **Recorded: $1.9065.** Machine lives x billed $/h = $1.4911, plus the 600 s billing tail per
  machine (R37) = $0.4153.
- **Vast, settled: $1.486.** This is the charges API (`show_invoices_v1`, charges tree), filtered
  to this run's 10 instance ids. Five reads, ≥ 3 min apart:

  | read (UTC) | 10:58:55 | 11:02:02 | 11:05:03 | 11:08:04 | 11:11:05 |
  |---|---|---|---|---|---|
  | total | $1.467 | $1.480 | **$1.486** | **$1.486** | **$1.486** |

  The last destroy was at 10:57:43, so the figure held from about 7 min after it.
- lab / Vast = **1.28**.
- Vast disk-hours minus the lab's machine life ranged from **-209 s to +205 s** per machine, so
  every machine stayed inside the 600 s tail.
  - m02's disk line is 209 s shorter than the lab's life for it. It took 3.5 min to boot; the
    cause was not examined.
  - m07's GPU line kept growing after the first read: $0.204 → $0.223.

## Teardown and the account

- `teardown_status: "succeeded"`, `teardown_detail: {via: "fleet loop teardown", rounds: 0,
  outcomes: {}, remaining: []}`.
- `lab wait` exited 0, with `teardown_leaks`, `teardown_unknown` and `teardown_unconfirmed` all
  empty.
- All 10 machines were ended by a by-id destroy recorded `confirmed`: m02, m04–m08, m10, m12–m14,
  instances 66595098 … 66597332.
- **Account listing at 10:58:42Z** (read-only, ids and labels only): 8 rentals, **none of this
  run's.** The anchored `lab-vast-fleet-20261218-101530-149b98-mNN` match,
  `VastFleet.instances_for_run`, and a plain substring match on the run id were all empty. None of
  the 10 instance ids was listed. What was listed:
  - the four `lab-break-hashes-*` rentals (66245048, 66245156, 66245271, 66245402; another
    experiment);
  - pair 1's baseline `lab-vast-fleet-20261218-100457-23c636-m02…m05` (66593588, 66593598,
    66593989, 66596682), still running.

  Neither group was touched.

## Comparison

T is the time to the last verified task. "Recorded" is the lab's `spent_usd`, which includes the
600 s tail per machine. Both runs did the same 95 tasks (13,056.7 Gmodmult) on the same budget.

| | **informed fixed** (this run) | **pair 1 optimised** | fixed / optimised |
|---|---|---|---|
| run | `20261218-101530-149b98` | `20261218-093056-67a054` | |
| tasks verified | 95 / 95 | 95 / 95 | |
| **T** | **2518 s (41.97 min)** | **1969 s (32.82 min)** | **1.28x slower** |
| wall | 2564 s (42.74 min) | 2020 s (33.67 min) | 1.27x |
| **$ recorded** | **$1.906** | **$2.626** | **0.73x** |
| $ Vast-billed | $1.486 (settled, 5 reads) | $1.886 (1 read, 67 min after its end) | 0.79x |
| **$ / Gmodmult**, recorded | **1.460e-4** | **2.011e-4** | **0.73x** |
| $ / Gmodmult, Vast-billed | 1.138e-4 | 1.444e-4 | 0.79x |
| fleet Gmodmult/s (work / T) | 5.19 | 6.63 | 0.78x |
| machines (creates, refused) | 10 (14, 4) | 21 (22, 1) | |
| peak live | 10 | 20 | |
| models | RTX 4080 x 10 | RTX 4080 x 10, RTX 5070 Ti x 6, RTX 3070 Ti x 3, Titan Xp x 2 | |
| machine-hours (lab's view) | 6.00 | 9.42 | |
| of recorded $: 600 s tails | $0.415 | $0.707 | |
| exploration | none (fixed) | $0.33 (4.1% of B); the Titan Xps verified 0 tasks ($0.058) | |
| tail (`tail_s`, backups) | 258 s, 0 | 387 s, 1 | |
| median boot | 75 s | 150 s | |

For reference, within the optimised run the RTX 4080s alone did 65 tasks at 1.789e-4 $/Gmodmult
recorded, with a median task rate of 0.701 Gmodmult/s. Here the 4080s did 1.460e-4 and 0.681.
Longer machine lives amortised the fixed 600 s tail over more work: 38.9 min median here.

**Pair 1's baseline, as far as it has got.** Run `20261218-100457-23c636`: Titan Xp, rule N = 20,
capped. These are its files, read without any `lab` call on it, at 10:59:36Z:

| | pair 1 baseline (running) |
|---|---|
| elapsed | 54.5 min |
| machines | 4 x Titan Xp live, 4 rented in total, $0.0483/h each |
| tasks verified | **4 / 95** (last at 3179 s) |
| spent / committed | $0.155 / $0.255 |
| median task rate | 0.0758 Gmodmult/s, about 30 min per task |

A rough projection, labelled as one: at that rate on its present 4 machines the baseline needs
about **12 h** for 95 tasks. That is beyond the protocol's 8 h `lab wait`, and nothing like
either run above. It is supply-limited as well: its sizing search saw 3 Titan Xp offers for N = 20.

**Reading it, with the caveats.** With hindsight, the fixed RTX 4080 fleet was **cheaper**: 27%
less recorded and 21% less Vast-billed per Gmodmult. It was also **slower** (28% longer T) than
the optimised run. The comparison is not a controlled one:

1. **Supply, not the rule, set its size.** It asked for 20 and never had more than 10 live, because
   only 7 RTX 4080 offers passed the filters at sizing. Rents went out as offers appeared: 5 at
   10:15, then one each at 10:18, 10:21, 10:23, 10:28 and 10:33. The optimised run reached 20 live by
   mixing models. A fixed single-model fleet's T is bounded by that model's supply at the time.
2. **The optimised run paid for learning.** It spent about $0.33 exploring (Titan Xps that never
   verified anything, among others). It booted 21 machines and paid 21 billing tails.
3. **Hindsight.** The model choice used the optimised run's own measurement. The market also
   differed: this run started 11 min after the optimised run ended.
4. n = 1 on each side.

## Odd things

- **The sizing `dph` came from an offer Vast would not rent.** The cheapest RTX 4080, offer
  66019197 at $0.1817/h (host 159389), was refused at create with a bare `400 Bad Request`. It
  doesn't change N: at the cheapest offer actually rented ($0.2083/h), raw N is still 70, capped
  at 20.
- **All four refused offers had been rented by pair 1's optimised run that morning:**
  - 66019197 (its m22);
  - 65665321 (m06);
  - 64439048 (m11);
  - 64612523 (m13).

  That run ended at 10:04:41; these refusals came at 10:15–10:21. Three other offers that run had
  used were re-rented here without trouble: 59172136, 50442116 and 63876305. The 400 carries no
  detail, and the loop log shows no error, refusal or 429 line. Each refused offer was memoised
  (`refused_offer_ids`) and never tried again. Cause unknown.
- **Fixed mode has no price ceiling within the model.** It always takes the cheapest eligible offer
  left, so as supply thinned it paid up to **$0.3417/h** (m13, 1.88x the sizing `dph`). The mean
  billed rate was $0.249/h.
- The `--machines 20` request was never reachable. The rule's N assumes supply it does not check.

## Files

- `manifest.json`, `fleet_spec.json`, `fleet_state.json`, `fleet_decisions.jsonl`: the run's
  record.
- `tasks/*/{metrics.jsonl,verification.json,gpu.json,effective_config.json}`: the small per-task
  files.

These were copied by the harness's own `fleet_eval.snapshot_run`, exactly as pair snapshots are:
384 files, URL query strings replaced by `<query-redacted>`, no `result.json` and no logs.

- `summarize.json`: `uv run python scripts/fleet_eval.py summarize
  research/18-vast-fleet/eval-extra/informed-fixed-1`.
- `evidence.json`:
  - the sizing search (prices, reliability and geolocation of the 7 offers);
  - the submit and wait outputs;
  - the account listing (ids and labels);
  - the five billing reads of this run's instances, and the one read of pair 1's optimised run;
  - the read-only progress summary of pair 1's baseline.

Vast calls made by this task's own scripts: 1 offer search, 1 account listing, and 6 billing reads,
all read-only and ≥ 2 s apart. There was no `lab reconcile`, no SkyPilot action, no queue write, and
nothing touched any rental this run did not create.
