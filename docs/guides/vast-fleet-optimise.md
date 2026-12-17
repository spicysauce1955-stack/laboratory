# Vast fleets: optimise mode (`--optimize`)

> This is the "Optimise mode" section of `docs/guides/vast-fleet.md`. It lives in its own file
> only until that guide (written with the fleet loop) is on this branch; it is then folded in.

With `--optimize` the run does not fix the GPU model or the machine count. It measures **dollars
per cycle** on every machine it rents, rents the Vast offers with the best predicted value while
the projected total fits the budget, releases poor value when it does not, and stops renting when
a new machine could no longer pay back its boot. The aim is the earliest finish of the fixed task
set without ever exceeding `--budget`. The decisions are made by `lab.fleet.decide` (pure, no
IO), from rates and projections in `lab.fleet.predict`.

Every money rule of a fixed fleet still holds: slices come only from the uncommitted budget, a
machine's deadline follows its billed price, never-ready boxes live only to their boot window,
and the hard cap stops everything. Optimise mode changes only *what* is rented, which idle
machine gets a task first, and adds one kind of release.

## How it measures

- **A machine's rate** is *measured* once it has a verified task: its verified cycles divided by
  the seconds from its first ready status to the end of its latest verified task. Per-task
  start-up, waits for a task and failed attempts count against it. Boot does not.
- Before that, the worker's **in-task rate** is used. This is the `--cycles-metric` value between
  its first and latest points inside the running task, so it is *provisional*: it leaves out
  start-up and reads high. It is therefore planned at **0.8x** its reading, in ranking and in
  the projection alike, until the first verified task replaces it. An entrypoint that never
  logs the metric is measured only by finished tasks.
- **A GPU model's rate** is the median over this run's machines of that model, ended machines
  included. Measured machines count; provisional ones count only while none is measured.
- **An offer's prediction** is its own hourly price divided by its model's rate. A model no
  machine of the run has measured predicts **nothing** (`unmeasured`). Vast's DLPerf and the
  modmult kernel race (`research/18-vast-fleet/kernel-race.md`) measure other work, so they are
  not used as priors. The run measures by exploring instead.
- `$ per cycle` of a machine *as realised* (`machine_usd_per_cycle`) is its whole rental (boot,
  idle and, once ended, the billing tail) over its verified cycles. Plans use the *forward*
  figure (price over rate) instead, because the sunk boot is already in `spent`.

## How it decides (each tick with tasks pending)

1. **Opening spread.** With nothing rented yet, it rents one machine of each of
   `explore_models` GPU models (only `--accelerators` models if given), chosen to **span the
   price range** of the offers, the best-priced offer of each:
   - **The cheapest model per hour, always.** It is rented at any budget the run can afford at
     all. This is the baseline's own choice, so it is a **normal rent**: not exploration, never
     counted in `explore_usd`. Its reason starts with `baseline`.
   - The most expensive model whose first slice fits the per-model share,
     `explore_frac x budget / (explore_models + 2)`.
   - The rest are the models nearest to prices evenly spaced between those two.

   The members other than the cheapest are exploration. They use at most
   `(explore_models - 1) / (explore_models + 2)` of the exploration allowance, which leaves
   room for two more models, and they commit at most `budget x (1 - reserve_frac)`. On a small
   budget few or none of them fit the share, roughly below `26 x` a model's hourly price with
   the default slice and boot window. The run then opens with the cheapest model alone.

   **Warm start.** Besides the spread, the cheapest model is rented up to
   `open_n = min(max_machines // 2, floor(0.25 x budget / its first slice))` machines in all,
   the spread's one counted, cheapest offer first. Its first slice is the best offer's price
   over the first slice's length (slice or boot window, plus the billing tail: 1560 s by
   default). An optimise run therefore never opens slower than the fixed fleet it is compared
   with. These are normal rents (`warm start: ...`), not exploration.
2. **Rent by the binding constraint.** Offers of measured models are rented only while all of
   these hold:
   - the projected total **with** the offer (its boot included, rule 3) is at most
     `budget x (1 - reserve_frac)`;
   - the remaining work at the planned fleet's rate takes longer than **twice the median boot**
     (near the end a new machine cannot pay back its boot);
   - fewer than `--max-machines` machines are live, and no more are rented than there are
     pending tasks that booting machines will not take.

   Which offers go first depends on what limits the fleet this tick. It fills the open slots
   best predicted `$/cycle` first:
   - If the **money** runs out before the slots, the tick is **budget-bound**: it ranks by
     predicted `$/cycle`, which buys the most cycles per dollar. An offer within 10% of the
     best `$/cycle` that is faster goes first.
   - If the **slots** run out first with headroom left (`--max-machines`, or no more tasks to
     add machines for), the tick is **cap-bound**: it ranks by predicted speed. One more cheap
     machine cannot be added, so a faster one finishes sooner. Each offer must still fit.

   **Diversify until there is evidence.** While fewer than two models have a verified rate and
   a machine of the opening is still inside its boot window, no model takes more than half of
   the free slots. The free slots are those free now plus those rented since the opening, so
   the half holds across ticks rather than halving again each tick. The rest wait for a second
   model's evidence. The rule lapses as soon as the opening's machines are ready or dead, so it
   lasts at most one boot window.
3. **Dead launches are priced.** An addition costs its median boot plus `p / (1 - p)` boot
   windows, at its price. A dead launch bills its whole boot window: the boot allowance plus
   the destroy lead, 1260 s by default. Here `p` is the model's dead-launch rate in this run:
   `(dead + 2 x 0.42) / (launches + 2)`. `0.42` is the measured Vast rate (240 of 571 launches,
   2026-09). A launch counts as dead if it never sent a ready status within the boot
   allowance. A model whose launches keep dying gets an ever larger boot cost, and stops being
   chosen once that cost no longer fits. At equal rank, the model whose launches live goes
   first.
4. **Exploration.** One model at a time is explored, cheapest per hour first, and only a model
   no machine in the fleet runs. A new one starts only when no machine rented to measure a model
   is still without a rate; the cheapest model's rent is not one of those. It is rented only
   while the first slices of all exploration rentals, the spread's included, stay within
   `explore_frac x budget`, and only if the projection still fits with its whole slice counted
   as spent.
5. **Release worst value.** When the projected total exceeds the **budget**, machines are dropped
   from the plan worst forward `$/cycle` first, for as long as each drop lowers the projection
   and until it fits. The last machine with a rate is never dropped.
   - An **idle** machine is released at once, so no task is lost.
   - A **busy** machine is never interrupted. It finishes its current task (the plan counts that
     task at its rate), is never handed another, and is released at the first tick it is idle
     and still the worst. A nearly finished task is therefore never thrown away.
6. **Upgrade at the cap.** At `--max-machines` with headroom, the slowest measured machine is
   released for an offer predicted at least **1.5x** faster when all of these hold:
   - the projection with the swap fits `budget x (1 - reserve_frac)`;
   - the work left takes longer than twice the median boot plus one task on the offer;
   - the slowest machine is idle (a busy one is never interrupted: it waits for its next idle
     tick);
   - nothing in the fleet is booting, so only one swap is ever in flight.

   The offer is rented once the released machine is gone and its slot frees, so
   `--max-machines` is never exceeded.
7. **Hand-out, fastest first.** Idle machines take pending tasks fastest first. Near the end, the
   slow ones are the ones left without a task, and a machine with no task is released at once.
8. **Never stalled.** With no working machine and tasks pending, one machine is rented whatever
   the projection says: the best predicted value, else the cheapest offer (a normal rent, like
   the cheapest model in the spread). Like a fixed fleet, the run works until the budget itself
   stops it, rather than waiting at $0.

**The projection.** With `W` cycles left and working machines at prices `p_i` ($/s) and rates
`r_i`, each machine does its share `W r_i / R` (where `R = sum r_i`) at `p_i / r_i`. So:

```
projected total = spent + W x (sum p_i) / R      # the work, at each machine's forward $/cycle
                + sum p_i x billing tail         # every machine pays its tail when it ends
                + slice left of machines with no rate yet   # taken as spent, doing no work
                + lead + tail of machines on their way out
                + boot of the offer being added  # (median boot + p/(1-p) x boot window) x price
remaining work time = W / R
```

The reserve (`budget x reserve_frac`) sits between renting (`<= budget x (1 - reserve)`) and
releasing (`> budget`). That band stops the fleet flapping between rent and release.

## Knobs

| Knob | Default | Where | Meaning |
|------|---------|-------|---------|
| `--max-machines N` | 20 | flag | Most machines live at once (a safety ceiling). |
| `explore_models` | 4 | `fleet_spec.json` | Models in the opening spread. |
| `explore_frac` | 0.10 | `fleet_spec.json` | Exploration allowance: first slices of exploration rentals, as a fraction of the budget. |
| `reserve_frac` | 0.10 | `fleet_spec.json` | Budget fraction never planned for; renting stops at `budget x (1 - reserve_frac)`. |

`explore_models`, `explore_frac` and `reserve_frac` are spec fields with these defaults. v1 has
no flags for them.

## What the decision log shows

Every optimise `rent` and `release` in `fleet_decisions.jsonl` carries a reason in words and
the figures it used in `numbers`. Unknown figures are left out, never written as 0.

| Key | On | Meaning |
|-----|----|---------|
| `regime_code` | rent, release | `0` budget-bound, `1` cap-bound; the reason says it in words. Before anything is measured there is no headroom to show, so it reads `0`. A worst-value release is always `0`, an upgrade always `1`. |
| `predicted_usd_per_cycle`, `predicted_cps` | rent | The offer's prediction. Absent when its model is unmeasured. |
| `basis_code` | rent, release | `2` measured, `1` provisional, `0` unmeasured. |
| `prediction_n` | rent | How many machines the model's median is of. |
| `projected_total_usd` | rent, release | The projection *with* the rent / *without* the released machine. This is the one key `scripts/fleet_eval.py` reads as the run's projection. |
| `projection_before_usd` | rent, release | The projection before the decision. |
| `remaining_work_time_s` | rent, release | `W / R` after the decision. `fleet_eval` reads it as the predicted finish. |
| `budget_usd` | rent, release | The budget. |
| `limit_usd` | rent | `budget x (1 - reserve_frac)`. |
| `remaining_cycles` | rent, release | Cycles of tasks not yet verified or failed. |
| `slice_usd`, `dph`, `committed_usd` | rent | Its slice, price, and what is committed with it. |
| `boot_usd`, `median_boot_s`, `p_dead` | rent, upgrade | The boot cost added to the projection (median boot plus `p/(1-p)` boot windows, at its price), the boot time it assumes, and the model's dead-launch rate. |
| `spread_share_usd`, `spread_cap_usd` | spread rent | The per-model share, and the most the spread may use. |
| `warm_start_n` | warm-start rent | `open_n`: how many machines of the cheapest model the opening rents in all. |
| `diversify_half_slots` | rent | While the diversify rule holds: the most free slots one model may take. |
| `released_cps`, `candidate_cps`, `speedup`, `candidate_offer_id`, `candidate_dph`, `candidate_task_s`, `work_time_before_s` | upgrade | The swap: the released machine's measured rate, the offer it makes room for, and the work time it was weighed against. |
| `explore_usd`, `explore_cap_usd` | rent | Exploration spend so far (with this rent) and the allowance. |
| `usd_per_cycle`, `cps`, `whole_usd_per_cycle` | release | The released machine's forward and realised `$/cycle` and its rate. |

Reasons that start with `opening spread` or name an `unmeasured` model are the exploration
rents. `fleet_eval` counts them by those words, so a value rent never uses them, and neither do
the normal rents of the cheapest model (`baseline: ...`, `warm start: ...`, and the
never-stalled rent).
