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
  start-up, reads high, and the first verified task replaces it. An entrypoint that never logs
  the metric is measured only by finished tasks.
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

1. **Opening spread.** With nothing rented yet, it rents the best-priced offer of each of the
   `explore_models` cheapest-per-hour GPU models (only `--accelerators` models if given). The
   spread commits at most `budget x (1 - reserve_frac)`.
2. **Rent by value.** Offers of measured models are taken best predicted `$/cycle` first, while
   all of these hold:
   - the projected total **with** the offer (its boot included) is at most
     `budget x (1 - reserve_frac)`;
   - the remaining work at the planned fleet's rate takes longer than **twice the median boot**
     (near the end a new machine cannot pay back its boot);
   - fewer than `--max-machines` machines are live, and no more are rented than there are
     pending tasks that booting machines will not take.
3. **Exploration.** One unmeasured model at a time (none in the fleet is unmeasured) is
   explored, cheapest per hour first. It is rented only while the first slices of all
   exploration rentals, the spread's included, stay within `explore_frac x budget`, and only if
   the projection still fits with its whole slice counted as spent.
4. **Release worst value.** When the projected total exceeds the **budget**, machines are dropped
   from the plan worst forward `$/cycle` first, for as long as each drop lowers the projection
   and until it fits. The last machine with a rate is never dropped.
   - An **idle** machine is released at once, so no task is lost.
   - A **busy** machine is never interrupted. It finishes its current task (the plan counts that
     task at its rate), is never handed another, and is released at the first tick it is idle
     and still the worst. A nearly finished task is therefore never thrown away.
5. **Hand-out, fastest first.** Idle machines take pending tasks fastest first. Near the end, the
   slow ones are the ones left without a task, and a machine with no task is released at once.
6. **Never stalled.** With no working machine and tasks pending, one machine is rented whatever
   the projection says: the best predicted value, else the cheapest offer. Like a fixed fleet,
   the run works until the budget itself stops it, rather than waiting at $0.

**The projection.** With `W` cycles left and working machines at prices `p_i` ($/s) and rates
`r_i`, each machine does its share `W r_i / R` (where `R = sum r_i`) at `p_i / r_i`. So:

```
projected total = spent + W x (sum p_i) / R      # the work, at each machine's forward $/cycle
                + sum p_i x billing tail         # every machine pays its tail when it ends
                + slice left of machines with no rate yet   # taken as spent, doing no work
                + lead + tail of machines on their way out
                + boot of the offer being added  # median boot x its price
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

Every optimise `rent` and value `release` in `fleet_decisions.jsonl` carries a reason in words
and the figures it used in `numbers`. Unknown figures are left out, never written as 0.

| Key | On | Meaning |
|-----|----|---------|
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
| `boot_usd`, `median_boot_s` | rent | The boot cost added to the projection, and the boot time it assumes. |
| `explore_usd`, `explore_cap_usd` | rent | Exploration spend so far (with this rent) and the allowance. |
| `usd_per_cycle`, `cps`, `whole_usd_per_cycle` | release | The released machine's forward and realised `$/cycle` and its rate. |

Reasons that start with `opening spread` or name an `unmeasured` model are the exploration
rents. `fleet_eval` counts them by those words, so a value rent never uses them.
