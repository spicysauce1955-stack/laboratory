"""Pure fleet decisions: what to rent, hand out, extend, release or destroy, under a hard budget.

No IO and no clock. Each tick the loop reads the world, folds it in with
:func:`apply_observation`, asks :func:`decide`, carries out each action and records what happened
with :func:`apply_action`. Every function returns a new state and leaves its input untouched, and
the same inputs always give the same actions in the same order.

**Money (rulings R10, R39).** A live machine commits its ``slice_usd``, which pays for its run
up to ``deadline_at`` *plus* Vast's billing tail (up to 366 s measured after a rental is
deleted; ``spec.billing_tail_s`` reserves 600, ruling R37). An ended machine commits what it
cost, tail included. Until a listing shows a machine's billed price, all of it -- slice,
extensions, spend and tail -- is priced at the offer x ``UNSEEN_DPH_FACTOR`` (1.10, R39; every
direct rental observed so far billed exactly its offer). Once the listing shows the billed
price, the deadline is derived from the slice at that price (ruling R4): a box billing above
the price it was sized at ends sooner instead of overspending, and one billing its offer gets
the 10% back as run time. Slices are only ever cut from the uncommitted budget (one running
total per tick, extends before rents, and a machine running a backup extended after every
other), so no Rent or Extend takes ``committed_usd(now)`` past the budget. Only evidence that
money was already spent past a slice can: an observed overrun, or a machine taken for gone that
is listed again -- and then the run stops.

**The one path past the cap (R39).** A machine billing more than 1.10x its offer whose price
the loop has not seen overspends by ``(billed - 1.10 x offer) x (its life + tail)``, with
nothing to observe and so no stop. Its price stays unseen while listings are unreadable or the
loop is away, and also while readable listings show the machine in a row with no usable
``dph_total`` (missing, unparseable or 0; the loop logs that once per machine). It is bounded:
the first row that does carry the price ends it (any excess from then on is observed evidence
under R10); two readable listings in a row that miss the machine end it; and the machine lives
at most to its deadline, set at the 1.10x price -- the loop destroys a listed machine ahead of
it, and a machine whose worker runs is deleted by that worker there.

**Ending is observed, never assumed (Review Focus #2).** A machine is ended only when two
readable listings in a row do not show its instance (one can be a partial listing), or one does
after a destroy the API confirmed. A destroy or release that has not been confirmed that way
leaves it live: its slice stays committed and the destroy is retried every tick. An ended
machine whose instance is listed again is live again and is destroyed. Its end time is taken as
``min(seen gone, deadline)``, because the worker's own watchdog ends the rental at the deadline
-- unless it was ever seen alive past that deadline (``overran_at``): then the watchdog has failed,
it commits what it would cost if deleted now for as long as it is not seen gone, and it ends
where it was seen gone.

**Silence.** A ready machine whose status has not changed for longer than the lease -- timed on
the loop's own clock from when it last saw the status change, never from the worker's
timestamps -- is silent: never extended or handed a task, and, when status reads work for some
machine this tick (so it is not a store-wide outage), destroyed and struck. Without that its
slice ends it. Attempt leases are timed the same way. Time the loop itself was away (asleep,
restarted, one slow tick: anything beyond ``LOOP_GAP_ALLOWANCE_TICKS`` between two
observations) never counts as silence or against a lease; those clocks move forward by it
instead. Deadlines and slices are never moved by a gap.

**Booting.** A machine that has never sent a ready status lives at most to the end of its boot
window: ``boot_allowance_s`` plus the destroy lead, wall time from its rental, which no loop gap
moves. Its first slice covers the window when the budget allows, and it is extended only up to
the window's end (a slice the budget cut short, or a billed price above the offer -- topped up by
as little as one second of its price, since that shortfall can be under a tick's worth), so a
box that boots slowly is not cut off before its allowance. A dead launch is paid for its window
when the loop ticks on time. It has no worker and so no watchdog: only the loop's destroy ends
it, and a loop slower than the destroy lead can leave it alive up to one interval minus the lead
past its window -- seen alive past its deadline, that is an observed overrun (R10), counted as
such. At its allowance in wall time, one whose slice ends inside the window is a dead launch and
is struck; one destroyed earlier because its slice (cut short by the budget) ran out is not
struck, since it never had its allowance. Its boot clock counts a loop gap in full until it is
``BOOT_GAP_GRACE_TICKS`` ticks short of the allowance and the rest as silence does: inside a
first slice longer than the window, the loop still gets a couple of reads after a gap (a failed
first read survives).

**Unknown creates.** A create call whose outcome is unknown keeps its slice committed under its
key until the loop's label sweep adopts the instance (:func:`adopt_instance`), two listings show
nothing it could be, or its deadline passes -- then it ends with its whole slice spent, and a
later find still goes through :func:`adopt_instance`.

**Several providers.** Offers and machines may come from providers other than Vast
(``Offer.provider``, ``MachineRecord.provider``). Ids keep their native type -- Vast's ints, the
others' provider-prefixed strings -- and every sort over them goes through ``id_sort_key``
(ints first), so a Vast-only order is what it always was. A model is a (provider, card) pair
(:func:`lab.fleet.predict.model_of`). A host is never rented twice in a run on the provider
that named it; an offer with no host (a provider that rents by GPU type) is never held back
for one. A non-Vast rental is priced and judged with its provider's traits (``decide``'s and
``apply_action``'s ``traits``): its billing tail, its boot allowance -- so its boot window --
and its dead-launch prior; its machine records the first two at the rent
(``MachineRecord.billing_tail_s``/``boot_allowance_s``), and money and boot reads use a
machine's own where it has them. Vast's are the spec's and ``DEAD_PRIOR``, as they always
were: with ``traits=None`` (a Vast-only run) every decision is what it was. A provider with no
traits cannot be priced and is refused (``ValueError``), never priced as Vast.

**The GPU a machine runs on.** A worker names its GPU in its status (``nvidia-smi``'s
spelling); the first status that names one is kept (``MachineRecord.gpu_reported``) and compared
with the model rented (:func:`gpu_mismatch`). A mismatch destroys the machine only where the
platform picks the card (``GPU_MISMATCH_ENDS``: Salad), before it is given work; on Vast and
RunPod the offer names the card, so a mismatch is left to the loop to log.

**Optimise mode** (``FleetMode.optimize``) changes only what is rented, which machine takes
which task, adds three kinds of Release and adds backup attempts (Task 13); every rule above
holds as in fixed mode, and its Rents take their slices from the same running uncommitted
total. Rates and projections come
from :mod:`lab.fleet.predict`; every Rent and Release carries the figures it used in ``numbers``
(for ``Decision.numbers``), including ``regime_code`` (0 budget-bound, 1 cap-bound). Each
tick, with work pending and offers readable:

* **Opening spread** (nothing rented yet, R31/R33): ``explore_models`` models spanning the
  price range of the eligible offers, the best-priced offer of each. Its floor is the cheapest
  model per hour, rented at any budget the run can afford (R10) as a *normal* rent -- the
  baseline's own choice, never exploration. The others are the most expensive model whose
  first slice fits the per-model share ``explore_frac x budget / (explore_models + 2)`` and the
  models nearest to prices evenly spaced between; they are exploration, use at most
  ``(explore_models - 1) / (explore_models + 2)`` of the allowance (room for two more models),
  and commit no more than ``budget x (1 - reserve_frac)``.
  **With priors** (Task 15, ``priors``: this workload's rates in earlier runs,
  :mod:`lab.fleet.priors`), after the floor come up to :func:`prior_opening_slots`
  (``explore_models - 2``; fewer when there are fewer slots than models) models that have a
  prior, best prior $ per cycle first -- their best offer's ``dph_total / 3600 / prior.cps``;
  ties to the cheaper offer, then the model -- each under the same share and limit (one that
  does not fit is passed over, never forced). The spread's price rule fills the slots left,
  anchored at the floor, over the models no prior names, so at least one slot goes to a model
  no prior names whenever one fits the share; only when every model that fits has a prior does
  it fall back to the models not yet picked. A prior
  pick is exploration like any spread pick (``opening spread (prior)``, with ``prior_cps`` and
  ``prior_runs``): unmeasured in this run, it is measured and from then on ranked by its own
  rate. Pair 3 of the evaluation never tried an RTX 4080-class card, which pairs 1-2 had
  measured as the best value, because the spread picks by price position.
* **Warm start** (R34): besides the spread, the cheapest model is rented up to ``open_n =
  min(max_machines // 2, floor(0.25 x budget / its first slice))`` machines in all (the
  spread's floor counted), cheapest offer first: optimise never opens slower than the fixed
  fleet it is compared with. ``open_n`` is sized at the model's best offer's first slice, and
  the dearer offers it may go on to take cost more, so the warm start can commit more than
  25% of the budget (each rent still fits the uncommitted budget, R10). These are normal
  rents, not exploration. Like every optimise path it takes only offers within the per-model
  price guard (below): at c421f8b it reached a 12x outlier of the cheapest model on a small
  budget, which the value ceiling never covered.
* **Rent by the binding constraint** (R30): offers of models with a rate -- measured, or
  provisional (an in-task rate, planned at 0.8x: below) -- each only while the
  projected total *with* it (its boot included) stays within ``budget x (1 - reserve_frac)``,
  the remaining work at the planned fleet's rate takes longer than twice the median boot, and
  fewer than ``max_machines`` are live (and no more than the pending tasks booting machines will
  not take). Filling those slots best $ per cycle first: if the money runs out first, the tick
  is **budget-bound** and ranks by $ per cycle (an offer within ``VALUE_TIE_FRAC`` of the best
  that is faster goes first); if the slots run out first with headroom left, it is
  **cap-bound** and ranks by predicted speed -- among the offers within the **value ceiling**
  only (Task 14): a predicted $ per cycle at most ``CAP_VALUE_MULT`` (3) x the planned
  fleet's, i.e. the billed $/h of the plan's members with a rate over their cycles/s (R39
  included; with no such member, the best candidate's). A slot may stay empty for it. When
  the ceiling keeps out an offer the ranking would have rented, the tick logs one ``Skip``
  (``cap_value_skipped``, the cheapest one's ``cap_value_skipped_upc``,
  ``cap_value_ref_upc``, ``cap_value_mult``), and every cap-bound rent carries the reference
  and multiple it was checked against. R36 applies as before, to the candidates within the
  ceiling. The ceiling is not applied budget-bound (already ranked by $ per cycle), nor to
  the opening spread, the warm start, exploration or the empty-fleet rent. Task 13-live's run
  2 rented a $1.478/h GTX 1660 S, 23x the $ per cycle of the same model at $0.064, because
  ranking by speed had no upper limit.
  **Per-model price guard** (Task 14 pre-review, optimise only): an offer priced over
  ``MODEL_PRICE_MULT`` (3) x its model's reference price is not eligible at all -- the
  reference being the lowest ``dph_total`` among that model's (``model_of``) offers in the
  tick's listing that this run may rent (not refused by Vast, not rented by it, not on a host
  it rented) and this run's *live* machines of the model, at their recorded offer price
  (pre-review round 2). An ended machine and an offer the run cannot rent anchor nothing, so
  the cheapest offer of a model the run may rent always passes its own guard: the guard alone
  never leaves a run with nothing to rent, one allowed a single model included. What that
  gives up -- an outlier rented after its model's cheap machines have ended -- is still
  bounded by the value ceiling cap-bound and by the $ per cycle order budget-bound. It is
  applied once, where the eligible offers are built (:func:`_eligible_split`), so every
  optimise path inherits it:
  the opening spread, the warm start, both regimes, the upgrade, held tasks' rents,
  exploration and the empty-fleet rent. It composes with the value ceiling (a cheap model's
  outlier can be within 3x the fleet's $ per cycle; the ceiling bounds value against the
  fleet, the guard a price against its own model). When it keeps offers out of a path that
  weighed them, the tick logs one ``Skip`` (``model_price_skipped``, ``model_price_mult``,
  the worst one's ``model_price_skipped_ratio``), before the ceiling's.
* **Refused offers** (Task 14, both modes): an offer Vast refused to create with an HTTP 4xx
  other than 429 is recorded in ``FleetState.refused_offer_ids`` and never chosen again in the
  run (a refusal records no machine, and the next search lists the offer again). A rate limit
  (429) or a refusal with no HTTP status also created nothing, but leaves the offer eligible
  (fail open: one more try at worst). An unknown outcome is not a refusal.
* **Dead launches priced** (R32, amended): an addition costs its median boot plus
  ``p / (1 - p)`` boot windows (allowance + destroy lead: what a dead launch bills) at its
  price, ``p`` its model's dead-launch rate this run smoothed toward the measured 0.42; at equal
  rank the model whose launches live goes first. A provisional (in-task) rate is planned at
  0.8 x its reading until it is verified (R35, :data:`lab.fleet.predict.PROVISIONAL_DISCOUNT`).
  The median boot -- here, in the work-left tests above and below, and in a held task's rent
  test -- is :func:`lab.fleet.predict.median_boot_s` at the tick's ``now``: finished boots,
  raised by machines still booting for longer than their median (Task 14: they have booted
  for at least that long), and by machines first seen ready after a loop gap, at their age
  when last read booting (they came up at an unknown moment in the gap: a lower bound, never
  a finished boot -- ``MachineRecord.boot_at_least_s``).
* **Diversify until there is evidence** (R36): while fewer than two models have a verified rate
  and a machine of the opening (the machines rented at the run's first rental time) is still
  inside its boot window -- not ready, not ended, younger than the window -- no model takes
  more than half of the free slots: those free now plus those rented since the opening, so the
  half holds across ticks. It lapses when the opening's machines are ready or dead, so it lasts
  at most one boot window.
* **Exploration**: one model at a time (no machine rented to measure a model is still without
  a rate; the baseline's is not one), of a model no fleet machine runs, cheapest per hour
  first, only while the first slices of every exploration rental (the spread's included,
  ``MachineRecord.explore_usd``) stay within ``explore_frac x budget``, and only when the
  projection with its whole slice still fits. With priors (Task 15), models that have one go
  first, best prior $ per cycle at the offer's price first, then the rest cheapest per hour;
  the candidates and every limit are the same.
* **What priors never touch** (Task 15): they choose only *which unmeasured models are tried
  first*, above. They never reach the predictor, the projection, R30's rankings, the value
  ceiling, the price guard's reference, releases, upgrades, holds, backups or the hand-out; a
  model is ranked by its own in-run rate once measured, so a stale prior costs at most one
  exploration slot. With ``priors`` None or empty, or naming no model on offer, every action is
  what it was without them; fixed mode ignores them.
* **Release worst value**: when the projected total exceeds the budget, machines are dropped
  from the plan worst forward $ per cycle first, for as long as each drop lowers the projection
  and until it fits; never the last ready machine with a rate (a booting one works only once it
  is ready, and may be a dead launch). An idle one is released now (no task is lost). A busy one
  is never interrupted: it is left out of this tick's plan but keeps its task (and its extends),
  and nothing marks it -- at the first tick it is idle it is judged afresh, released if the
  projection still exceeds the budget and it is still the worst, otherwise handed the next task
  like any other.
* **Upgrade** (R30, cap-bound): at the ``max_machines`` cap with headroom, the slowest *idle*
  measured machine is released for an offer predicted ``UPGRADE_SPEEDUP`` x faster when the
  projection with the swap fits, the work left is longer than twice the median boot plus one
  task on the offer, and the pending tasks outnumber the other idle machines (so the swap is
  for work no idle machine would take). Only when nothing in the fleet is booting (one swap in
  flight); the offer is rented once the released machine is gone, so ``max_machines`` is never
  exceeded. A busy slower machine is weighed at its own idle moment -- before Task 13 the
  slowest machine of the fleet was weighed, so a busy slow one blocked every swap. The swap is
  never to an offer over the value ceiling (Task 14, as for cap-bound rents, the reference
  taken from the plan before the swap): the next fastest that qualifies is weighed instead,
  and those passed over are logged in one ``Skip`` (a hand-off tick logs it too).
* **Hand-out by predicted end** (Task 13): an idle machine with no rate at all takes a task
  first (it must be measured). The other pending tasks are handed out in spec order by a
  simulation: each goes to the machine predicted to *end* it first -- an idle one from now, a
  busy rated one from its attempt's predicted end -- and never to one it failed or was lost on
  while another that lives to end it can take it: a task no other machine lives to end is
  weighed against every machine once the rest are placed (final review I-A), so an idle machine
  with life is never released while a task is left pending. A busy machine whose attempt is
  past its predicted end is slower
  than its rate says, by an unknown amount, so no task waits for it; nor for a busy machine
  whose paid life (deadline less the destroy lead, this tick's extend included) ends before it
  would end the task -- unextended, it is destroyed first -- unless the extend that covers it,
  at its price, fits the projection's headroom (``budget x (1 - reserve_frac)`` less the
  projected total, what rents and backups are gated on; never raw unspent budget, which the
  plan needs). A task whose best machine
  is busy is **held** (left pending for it) only when that machine ends it sooner than the best
  idle one by the hold margin,
  ``max(TAIL_HOLD_MARGIN_FRAC x the idle machine's task time, 2 x tick_s)``; otherwise the idle
  one takes it, and its Assign says by how much the other would have been sooner. An idle
  machine left with every pending task held elsewhere is released (its Release names the held
  tasks, the machine each waits for and both predicted ends) -- never the last ready machine
  with a rate, and never one whose release would leave a held task with no machine. Held tasks
  count as pending for the rent rules above, but a rent with a predicted rate is kept only if a
  machine of that rate, ready after the median boot, would take some held task by the same
  rule (each rent one, latest-ending first): else it would boot only to be released at once.
  The rents kept are a prefix: after the first one not needed, the rest go too.
* **Tail / backups** (Task 13, placed by earliest finish since Task 14): with nothing
  pending, the attempts in flight are weighed for a *backup* attempt latest predicted end
  first -- an attempt past its predicted end first of all, since its end is unknown. Each
  goes to the machine predicted to end it first, as the hand-out's simulation places a task:
  an idle rated machine from now, a busy one (or one handed something this tick) from its
  predicted end, never the machine running the attempt; a machine qualifies when it ends the
  task sooner than that attempt by the hold margin of its own task time (for one past due:
  when its own task time is below that attempt's predicted one), and a busy one only when
  its paid life covers it (as for a hold) and the backup's cost would fit. It starts now
  only on an idle machine, and only when no busy one would end it sooner than that idle one
  by the hold margin, ``max(TAIL_HOLD_MARGIN_FRAC x the idle machine's task time, 2 x
  tick_s)``: then no backup starts this tick and nothing is reserved -- the next tick
  decides again, and the busy one takes it once idle (the idle one's Release says which
  backup it gave way to: ``backup_wait_end_s``, ``own_end_s``, ``hold_margin_s``). A busy
  one sooner by less is named in the backup's reason. One backup per task, ever, never on a
  machine the task failed or was lost on, never a third attempt in flight, and only within
  ``max_attempts`` (``Assign.backup``; its numbers carry both predicted ends, or how late the
  one past due is). A backup is
  money-gated (R10): granted only while the projected total plus its cost -- its machine for
  its task time and its billing tail -- stays within ``budget x (1 - reserve_frac)``, the
  limit every rent is held to (refused, the next idle machine is weighed); and its machine
  is extended after every other one. An idle machine that starts no backup is released.
  The first
  ``ok`` attempt of a task wins; every other attempt still
  running is **superseded** (``ended_at`` = now): no strike, no failure, no rate sample, no
  verified cycles, and its machine is idle at once (a status still naming that attempt no
  longer makes it busy). Its result, if it still comes, is never read. A wrong or failed first
  result leaves the backup running. Neither a superseded attempt nor a backup that did not
  verify counts towards ``max_attempts``, so a backup never pushes a task to failed (a task
  whose backup failed may then run to attempt ``max_attempts + 1``). A hand-off tick may
  assign backups like any Assign; supersedes come from the observation, so they happen on any
  tick that folds in a verified result.
* **Never stalled**: with no working machine and tasks pending, one machine is rented whatever
  the projection says (best predicted value, else the cheapest offer: a normal rent, as R33) --
  like a fixed fleet, the run works until the budget itself stops it rather than waiting at $0
  forever.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal

from lab.fleet.gpus import from_nvidia_smi
from lab.fleet.model import DESTROY_LEAD_TICKS as DESTROY_LEAD_TICKS
from lab.fleet.model import UNSEEN_DPH_FACTOR as UNSEEN_DPH_FACTOR
from lab.fleet.model import (
    Attempt,
    FleetMode,
    FleetSpec,
    FleetState,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskRecord,
    TaskState,
    id_number,
    unseen_dph,
)
from lab.fleet.predict import (
    BASIS_CODE,
    DEAD_PRIOR,
    DeadRate,
    Member,
    Prediction,
    Predictor,
    Projection,
    dead_launch_rates,
    gpu_key,
    machine_usd_per_cycle,
    median_boot_s,
    model_of,
    p_dead,
    project,
)
from lab.fleet.priors import Prior
from lab.fleet.providers import provider_title
from lab.fleet.providers.base import Id, Offer, ProviderTraits, id_sort_key

# A rental shorter than this (after the billing tail) buys mostly boot: ~40 s warm, ~300 s cold.
# It also keeps a 1.6x billed-over-offer surprise from putting a fresh box's deadline before the
# first listing that reveals the billed price.
MIN_RUN_S = 300
# A deleted instance stays listed ~10-13 s (spike), so only a box listed more than this past its
# deadline is an observed overrun. The price is a blind window: listings come a tick apart, so a
# box whose watchdog and destroys all failed can live up to LISTING_LAG_S + tick_s - Vast's lag
# (~50 s at tick_s=30) past its deadline and still be charged only to the deadline. That comes
# out of the 600 s tail reserve (R37), leaving ~550 s against the 366 s measured maximum tail,
# so it is not under-counted. A smaller allowance would charge every
# box a watchdog ended on time to when it was seen gone (and stop full-budget runs on it).
LISTING_LAG_S = 30
# A just-created instance missing from the listing is not yet evidence that it is gone.
NEW_RENTAL_GRACE_S = 60
# A machine that fails or loses this many different tasks in a row (failures of tasks that also
# failed elsewhere excepted) is the host's fault.
HOST_FAILURE_LIMIT = 2
# Readable listings in a row without an instance before it is taken for gone (one can be partial).
UNLISTED_READS_TO_END = 2
# Providers whose machines a GPU mismatch ends (gpu_mismatch): where the platform, not the offer,
# picks the card (Salad). On Vast and RunPod the offer names the card, so a mismatch there is a
# spelling difference far likelier than a wrong card, and must never end a healthy machine (the
# loop logs it). The longest reported name the state keeps: the worker's text is the box's.
GPU_MISMATCH_ENDS = frozenset({"salad"})
GPU_REPORTED_MAX = 100
# Time between two observations beyond this many ticks is the loop's absence (asleep, restarted,
# one slow tick): it is never counted as a machine's silence or an attempt's lease (boot time:
# see BOOT_GAP_GRACE_TICKS). Not a reset -- a loop slow on every tick still counts this much.
LOOP_GAP_ALLOWANCE_TICKS = 2
# DESTROY_LEAD_TICKS (lab.fleet.model, re-exported above): a box is destroyed this many ticks
# ahead of its deadline, so it is gone by it. A box not yet ready may live to its boot allowance
# plus this lead (its boot window) and no longer.
# After a loop gap a box not yet ready is left at least this many ticks of reads before its boot
# allowance runs out (one failed first read after the gap, and one to spare) -- never more. At
# most DESTROY_LEAD_TICKS: a box held this short of its allowance whose slice then runs out is
# still struck as a dead launch.
BOOT_GAP_GRACE_TICKS = 2
# Optimise mode (rulings R30-R32). What limits the fleet this tick, as ``Decision.numbers``
# carries it (floats only): the money ("budget-bound": rank by $ per cycle) or the machine
# slots ("cap-bound": rank by speed).
REGIME_CODE: dict[str, float] = {"budget-bound": 0.0, "cap-bound": 1.0}
# Budget-bound, an offer within this fraction of the best predicted $ per cycle that is faster
# goes first.
VALUE_TIE_FRAC = 0.10
# At the cap, a machine is swapped out only for a candidate predicted at least this much faster.
UPGRADE_SPEEDUP = 1.5
# The opening spread leaves room for this many more unmeasured models in the allowance.
SPREAD_ROOM_MODELS = 2
# R34: the warm start sizes its machine count to put this much of the budget into first slices
# of the cheapest model's best offer (its dearer offers can take it past this).
WARM_START_FRAC = 0.25
# The end of a run (Task 13): an idle machine leaves a task to a busy one only when that one is
# predicted to end it sooner by at least this fraction of the idle machine's own time for it
# (never by less than two ticks), so noisy rates do not make the hand-out flap; a backup
# attempt must beat the attempt it backs up by the same margin of its own time.
TAIL_HOLD_MARGIN_FRAC = 0.25
# The value ceiling (Task 14): in a cap-bound tick -- ranked by speed, money to spare -- an
# offer is rented (or swapped in, R30's upgrade) only if its predicted $ per cycle is at most
# this many times the planned fleet's: the sum of the billed $/h of the plan's members with a
# rate over the sum of their cycles/s (with no such member, the best of the tick's candidates).
# Speed is bought with money, but not at any price: Task 13-live's run 2 rented a $1.478/h GTX
# 1660 S, 23x the $ per cycle of the same model at $0.064, because nothing bounded it.
CAP_VALUE_MULT = 3.0
# The per-model price guard (Task 14 pre-review), optimise mode only: an offer priced over this
# many times its model's reference -- the lowest dph_total among that model's (model_of)
# offers in the tick's listing that this run may rent and its live machines of the model
# (their recorded offer price): _model_price_refs -- is never eligible, on any path (warm
# start, spread, both regimes, upgrade, exploration, the empty-fleet rent). The value ceiling
# bounds $ per cycle against the fleet; this bounds a price against its own model, which the
# ceiling does not (a cheap model's outlier can be within 3x the fleet's $ per cycle, and the
# warm start is outside it).
MODEL_PRICE_MULT = 3.0


# -- actions -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rent:
    """Rent ``offer`` with ``slice_usd`` of the budget. ``explore``: optimise mode rents it to
    measure a model nothing has measured (its slice counts against the exploration allowance).
    ``numbers``: the figures the choice used, for ``Decision.numbers``."""

    offer: Offer
    slice_usd: float
    reason: str
    explore: bool = False
    numbers: Mapping[str, float] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Release:
    """Tell the worker to end its own rental. ``strike`` asks the loop to strike the host
    (``MachineRecord.host_id``) in ``DeadHostMemo`` (set once, on the first end request for a
    fault).
    ``numbers``: the figures a value release used, for ``Decision.numbers``."""

    machine_key: str
    reason: str
    strike: bool = False
    numbers: Mapping[str, float] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Destroy:
    """Destroy the rental by instance id now (dead launch, wrong answers, slice running out,
    an unconfirmed release or destroy, a GPU mismatch on Salad, or a stopped run)."""

    machine_key: str
    reason: str
    strike: bool = False


@dataclass(frozen=True)
class Assign:
    """Hand ``task_id`` to an idle machine as attempt ``attempt`` (always a new number: the worker
    ignores a repeat of the same (task, attempt)). ``backup``: optimise mode's second attempt of
    a task still in flight on another machine (the first ``ok`` one is kept, the other is
    superseded). ``numbers``: the figures a backup was decided on, for ``Decision.numbers``."""

    machine_key: str
    task_id: str
    attempt: int
    reason: str
    backup: bool = False
    numbers: Mapping[str, float] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Extend:
    machine_key: str
    add_usd: float
    reason: str


@dataclass(frozen=True)
class StopAll:
    reason: str


@dataclass(frozen=True)
class Skip:
    """A choice optimise mode did not make, and why: changes nothing, and is logged as a
    ``skip`` decision. At most one per guard a tick, after the rents (Task 14): the per-model
    price guard's -- offers over ``MODEL_PRICE_MULT`` x their model's reference price, out of
    the tick's eligible offers -- then the value ceiling's -- offers a cap-bound tick would
    have rented, or swapped in, but whose predicted $ per cycle is over ``CAP_VALUE_MULT`` x
    the fleet's. ``stage``: the path that weighed them, ``"upgrade"`` for R30's swap. A
    hand-off tick, which rents nothing, logs only an upgrade's. ``numbers``: for
    ``Decision.numbers``."""

    reason: str
    stage: Literal["rent", "upgrade"] = "rent"
    numbers: Mapping[str, float] = field(default_factory=dict, hash=False)


Action = Rent | Release | Destroy | Assign | Extend | StopAll | Skip


@dataclass(frozen=True)
class Observation:
    """What the loop read this tick. A missing key or ``None`` value means "no news" (not there
    yet, or unreadable); ``instances_alive=None`` means the listing was unreadable. Instance ids
    keep their native type (Vast's ints, the other providers' prefixed strings).
    ``billed_dph`` maps machine key to the ``dph_total`` the listing shows for its instance; the
    state keeps the highest reading, so a lower one never re-prices the past.
    ``instance_keys`` maps a listed instance to the machine key its label names (any other
    string for another run's label or none). With it, an instance this state cannot place stands
    only for the unknown rental its label names; one missing from the map, or no map (``None``,
    labels not read), could be any of them.
    ``unread_providers`` names the providers whose listing could not be read whole this tick
    while the others' could (R24 per provider): ``instances_alive`` holds only the others'
    instances, and every machine on one of these is "no news" from the listing -- never ended,
    revived or overrun by it, and no unlisted read counted -- exactly as on a listing that is
    unreadable as a whole (``instances_alive=None``)."""

    statuses: Mapping[str, MachineStatus | None]
    results: Mapping[tuple[str, int], ResultRecord | None]
    verified: Mapping[tuple[str, int], bool]
    instances_alive: Set[Id] | None
    billed_dph: Mapping[str, float] = field(default_factory=dict)
    instance_keys: Mapping[Id, str] | None = None
    unread_providers: frozenset[str] = frozenset()
    #: Machine keys whose listed instance the provider shows stopped (``Instance.halted``),
    #: with why. Only an interruptible machine is ended for it: preempted.
    halted: Mapping[str, str] = field(default_factory=dict)


# -- small pure helpers --------------------------------------------------------------------------


def initial_state(spec: FleetSpec) -> FleetState:
    """A run's state before anything is rented: every task pending."""
    return FleetState(
        spec_digest=spec.digest(),
        tasks={
            t.task_id: TaskRecord(task_id=t.task_id, state=TaskState.pending) for t in spec.tasks
        },
    )


def _deadline(rented_at: datetime, slice_usd: float, dph: float, billing_tail_s: float) -> datetime:
    run_s = slice_usd / dph * 3600.0 - billing_tail_s
    # Floored to the microsecond, so a machine ended at its deadline never costs more than its
    # slice through rounding -- after a nanosecond's tolerance, so a slice priced at a factor
    # (R39) and divided by it again lands on the second it was sized for (at most ~1e-13 $).
    return rented_at + timedelta(microseconds=math.floor(run_s * 1e6 + 1e-3))


def slice_deadline(m: MachineRecord, billing_tail_s: float) -> datetime:
    """When ``m``'s slice runs out: ``rented_at + slice / dph - tail``, at the billed price once
    known, else the offer's times ``UNSEEN_DPH_FACTOR`` (rulings R4, R39). The tail is part of
    the slice, so the box must be gone by this time for its whole bill to fit the slice: the
    spec's ``billing_tail_s``, or the machine's own when it carries one."""
    return _deadline(m.rented_at, m.slice_usd, m.dph, m.tail_s(billing_tail_s))


def _lead_s(spec: FleetSpec) -> int:
    """Destroy this far ahead of a deadline, so the box is gone by it."""
    return DESTROY_LEAD_TICKS * spec.tick_s


def _boot_window_s(spec: FleetSpec) -> int:
    """How long after its rental a box not yet ready may live: its boot allowance, plus the lead
    a dead-launch destroy needs to land by then."""
    return spec.boot_allowance_s + _lead_s(spec)


def _machine_window_s(m: MachineRecord, spec: FleetSpec) -> float:
    """``m``'s boot window: its boot allowance (its own, else the spec's) plus the destroy
    lead."""
    return m.allowance_s(spec.boot_allowance_s) + _lead_s(spec)


@dataclass(frozen=True)
class _Terms:
    """What a rental on one provider costs and allows beyond its price: the billing tail after
    deletion, the boot allowance, the boot window (allowance + destroy lead: what a dead launch
    bills) and the dead-launch prior."""

    tail_s: float
    allowance_s: float
    window_s: float
    dead_prior: float


def _all_terms(spec: FleetSpec, traits: Mapping[str, ProviderTraits] | None) -> dict[str, _Terms]:
    """Each provider's :class:`_Terms`: Vast's are the spec's and :data:`DEAD_PRIOR`, as they
    always were (its traits, if passed, are not read); another provider's come from its
    traits."""
    out = {"vast": _Terms(spec.billing_tail_s, spec.boot_allowance_s, _boot_window_s(spec),
                          DEAD_PRIOR)}
    for name, t in (traits or {}).items():
        if name != "vast":
            out[name] = _Terms(t.billing_tail_s, t.boot_allowance_s,
                               t.boot_allowance_s + _lead_s(spec), t.dead_prior)
    return out


def _term(terms: Mapping[str, _Terms], provider: str) -> _Terms:
    """``provider``'s terms. One with no traits cannot be priced: refused, never priced as
    Vast."""
    found = terms.get(provider)
    if found is None:
        raise ValueError(f"no traits for provider {provider!r}: its rentals cannot be priced "
                         "(pass them as traits=)")
    return found


def _host_of(o: Offer) -> tuple[str, Id] | None:
    """The host ``o`` is on, on the provider that named it; ``None`` for an offer with no host
    (a provider that rents by GPU type), which no host rule ever holds back."""
    return None if o.machine_id is None else (o.provider, o.machine_id)


def _host_taken(hosts: Set[tuple[str, Id]], o: Offer) -> bool:
    h = _host_of(o)
    return h is not None and h in hosts


def _take_host(hosts: set[tuple[str, Id]], o: Offer) -> None:
    h = _host_of(o)
    if h is not None:
        hosts.add(h)


def _min_slice_usd(dph: float, spec: FleetSpec, tail_s: float) -> float:
    return dph * (tail_s + min(MIN_RUN_S, spec.slice_s)) / 3600.0


def rent_slice_usd(
    dph: float, spec: FleetSpec, uncommitted: float, terms: _Terms | None = None
) -> float | None:
    """A new rental's slice for an offer at ``dph``: ``slice_s`` of run -- or its boot window, if
    longer, so a box that boots slowly is not cut off before its allowance -- plus the billing
    tail, priced at :func:`~lab.fleet.model.unseen_dph` (R39: no billed price is seen before
    the rent), capped by the uncommitted budget (a box not yet ready is topped up to its window
    later, as the budget allows); ``None`` when that cannot pay for the tail plus a minimum
    useful run. The window and tail are the spec's, or ``terms``' (the offer's provider's)."""
    price = unseen_dph(dph)
    tail = spec.billing_tail_s if terms is None else terms.tail_s
    run_s = max(spec.slice_s, _boot_window_s(spec) if terms is None else terms.window_s)
    want = price * (run_s + tail) / 3600.0
    got = min(want, uncommitted)
    return got if got >= _min_slice_usd(price, spec, tail) else None


def _secs(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds()


def _attempts_on(st: FleetState, key: str) -> list[tuple[str, Attempt]]:
    return [(t.task_id, a) for t in st.tasks.values() for a in t.attempts if a.machine_key == key]


def _in_flight(a: Attempt) -> bool:
    """Running and no result uploaded yet: the machine is busy with it."""
    return a.outcome == "running" and a.ended_at is None


#: Attempt outcomes that never count towards ``max_attempts``: another attempt verified first,
#: or the provider took the machine away (an interruptible rental outbid).
_NOT_COUNTED = frozenset({"superseded", "preempted"})


def _settle(task: TaskRecord, max_attempts: int) -> None:
    """A task with an ``ok`` attempt is verified, one with an attempt running is assigned; else
    it has failed once ``max_attempts`` attempts have ended. A superseded attempt is no failure
    and a backup that did not verify was an extra one: neither counts towards the limit, so a
    backup never pushes a task into ``failed``; nor does a preempted one (its interruptible
    machine was stopped by the provider: no fault of the task's)."""
    outcomes = [a.outcome for a in task.attempts]
    if "ok" in outcomes:
        task.state = TaskState.verified
    elif "running" in outcomes:
        task.state = TaskState.assigned
    elif sum(a.outcome not in _NOT_COUNTED and not a.backup
             for a in task.attempts) >= max_attempts:
        task.state = TaskState.failed
    else:
        task.state = TaskState.pending


def _attempt_limit(max_attempts: int, rec: TaskRecord | None) -> str:
    """The "of at most N" an assign reason names: ``max_attempts`` plus the attempts that do
    not count (:func:`_settle`), each kind named. Unchanged text when there are none."""
    backups = sum(a.backup for a in rec.attempts) if rec is not None else 0
    preempted = sum(a.outcome == "preempted" for a in rec.attempts) if rec is not None else 0
    if not preempted:
        return (f"{max_attempts + backups} (its backup not counted)" if backups
                else f"{max_attempts}")
    what = f"{preempted} preempted" + (" and its backup" if backups else "")
    return f"{max_attempts + backups + preempted} ({what}, not counted)"


def _failed_on(st: FleetState) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for t in st.tasks.values():
        for a in t.attempts:
            if a.outcome == "failed":
                out.setdefault(t.task_id, set()).add(a.machine_key)
    return out


def _host_streak(st: FleetState, key: str, failed_on: dict[str, set[str]]) -> list[str]:
    """The distinct tasks ``key`` failed or lost in a row, oldest first. A failure of a task that
    also failed on another machine is skipped (the task's fault, not the host's); a lost attempt
    (lease expired, box gone) always counts -- losing tasks is what a broken host does."""
    events = sorted(
        (a.ended_at or a.started_at, tid, a.n, a.outcome)
        for tid, a in _attempts_on(st, key)
        if a.outcome in ("ok", "failed", "lost")
    )
    streak: list[str] = []
    for _, tid, _, outcome in events:
        if outcome == "ok":
            streak = []
        elif outcome == "failed" and failed_on.get(tid, set()) - {key}:
            continue
        elif tid not in streak:
            streak.append(tid)
    return streak


def _lose(a: Attempt, now: datetime) -> None:
    a.outcome = "lost"
    a.ended_at = a.ended_at or now


def _end(st: FleetState, m: MachineRecord, now: datetime, reason: str) -> None:
    """Take ``m`` for gone, as seen at ``now``. It is taken to have ended at its deadline (its
    watchdog's doing) or at ``now`` if sooner; at ``now`` once it has been seen alive past its
    deadline, since then nothing bounded it until it was seen gone. A listing up to
    ``LISTING_LAG_S`` after the deadline is Vast's lag, not life, so it moves nothing here."""
    if m.overran_at is not None:
        end = now
    else:
        end = max(m.rented_at, min(now, m.deadline_at))
    m.ended_at = end
    m.phase = MachinePhase.ended
    m.end_reason = m.end_reason or reason
    for _, a in _attempts_on(st, m.key):
        if _in_flight(a):
            _lose(a, now)


def gpu_mismatch(m: MachineRecord) -> bool:
    """``m``'s worker reported running on another GPU than the model it was rented as: the name
    from its first status that named one, in ``nvidia-smi``'s spelling, mapped to the fleet's
    (:func:`lab.fleet.gpus.from_nvidia_smi`), is not ``m.gpu_name``. ``False`` until a status
    names one."""
    return m.gpu_reported is not None and from_nvidia_smi(m.gpu_reported) != m.gpu_name


def _preempt(st: FleetState, m: MachineRecord, now: datetime, why: str) -> None:
    """``m``, an interruptible rental, was stopped by its provider (outbid): it is on its way
    out (``releasing``: the next decision destroys it by id, with no strike -- the host did
    nothing wrong) and its attempts in flight are ``preempted``, so their tasks go back to the
    queue without counting towards ``max_attempts``. Its money runs on at its billed price
    until it is seen gone: a stopped instance still bills its storage."""
    m.preempted_at = now
    if m.phase is not MachinePhase.releasing:
        m.phase = MachinePhase.releasing
        m.end_reason = (f"preempted: its interruptible rental was stopped by the provider "
                        f"({why}); destroyed so it stops billing storage")
    for _, a in _attempts_on(st, m.key):
        if _in_flight(a):
            a.outcome = "preempted"
            a.ended_at = now


def _revive(m: MachineRecord, reason: str) -> None:
    """An ended machine shown alive again: live (its commitment back) and on its way out. Any
    earlier destroy verdict is void -- it did not end it."""
    m.ended_at = None
    m.phase = MachinePhase.releasing
    m.end_reason = reason
    m.unlisted_reads = 0
    m.destroy_outcome = None


# -- observation ---------------------------------------------------------------------------------


def apply_observation(
    state: FleetState, obs: Observation, spec: FleetSpec, now: datetime
) -> FleetState:
    """Fold one tick's reads into the state: results (ok/failed/wrong), wrong machines' unverified
    results redone, machines ended (only on a readable listing), overruns counted, phases from
    status, leases expired (lost), tasks settled, and each machine's derived numbers."""
    tail = spec.billing_tail_s
    st = state.model_copy(deep=True)
    cycles_of = {t.task_id: t.cycles for t in spec.tasks}

    # 0. the loop's own absence: time since its last observation beyond a normal tick moves every
    # silence and lease clock forward by as much, so only time it was ticking counts. Each moves
    # from no later than that last observation: a time set before the clock stepped back is
    # ahead of it, and moving it by the step's forward correction would count the step twice.
    prev = st.observed_at or now
    gap = max(0.0, _secs(now, prev) - LOOP_GAP_ALLOWANCE_TICKS * spec.tick_s)
    st.observed_at = now
    if gap > 0:
        shift = timedelta(seconds=gap)
        # The boot clock counts the gap in full up to BOOT_GAP_GRACE_TICKS short of the
        # allowance (the machine's own), and beyond that like silence: a gap postpones a dead
        # launch a few ticks.
        for m in st.machines.values():
            if m.ended_at is not None:
                continue
            if m.heard_at is not None:
                m.heard_at = min(m.heard_at, prev) + shift
            if m.ready_at is None:
                boot_hold = (m.allowance_s(spec.boot_allowance_s)
                             - BOOT_GAP_GRACE_TICKS * spec.tick_s)
                booted = _secs(now, m.rented_at) - m.loop_gap_s
                m.loop_gap_s += booted - max(booted - gap, min(booted, boot_hold))
        for task in st.tasks.values():
            for a in task.attempts:
                if _in_flight(a):
                    a.heard_at = min(a.heard_at or a.started_at, prev) + shift

    # 1. results of attempts still running (a superseded attempt's result is never read: it is
    # not running). A task has one ok attempt: a second verified one is superseded below.
    for task in st.tasks.values():
        for a in task.attempts:
            if a.outcome != "running":
                continue
            rkey = (task.task_id, a.n)
            r = obs.results.get(rkey)
            if r is None or (r.task_id, r.attempt, r.machine_key) != (*rkey, a.machine_key):
                continue
            if (r.exit_code == 0 and r.self_check != "failed" and obs.verified.get(rkey) is True
                    and any(x.outcome == "ok" for x in task.attempts)):
                continue
            # The box's own duration, from the loop's start: its clock may be off by minutes,
            # and only its two timestamps compared with each other are free of that (final
            # review: its end against the loop's start read a box 300 s behind as 300 s faster)
            a.ended_at = min(a.started_at + max(r.ended_at - r.started_at, timedelta(0)), now)
            a.exit_code = r.exit_code
            a.cycles = r.cycles if r.cycles is not None else cycles_of.get(task.task_id)
            verdict = obs.verified.get(rkey)
            if r.exit_code != 0:
                a.outcome = "failed"
            elif r.self_check == "failed" or verdict is False:
                a.outcome = "wrong"
            elif verdict is True:
                a.outcome = "ok"
            # else: uploaded, verification pending -- stays running with ended_at set

    # 2. a machine that returned a wrong answer: its other unverified results are redone
    condemned = {
        a.machine_key for t in st.tasks.values() for a in t.attempts if a.outcome == "wrong"
    }
    for task in st.tasks.values():
        for a in task.attempts:
            if a.outcome == "running" and a.machine_key in condemned:
                _lose(a, now)

    # 2b. a task verified by one attempt (optimise mode's backups): every other attempt still
    # running is superseded -- ended now (an uploaded result still unchecked included), no
    # failure, loss, strike, rate sample or verified cycles -- and a machine left with nothing
    # in flight is idle whatever its worker last said: its next assignment, naming anything
    # else, makes the worker drop it
    freed: set[str] = set()
    for task in st.tasks.values():
        if not any(a.outcome == "ok" for a in task.attempts):
            continue
        for a in task.attempts:
            if a.outcome == "running":
                a.outcome = "superseded"
                a.ended_at = now
                freed.add(a.machine_key)
    for key in sorted(freed):
        fm = st.machines.get(key)
        if (fm is not None and fm.ended_at is None and fm.phase is MachinePhase.running
                and not any(_in_flight(a) for _, a in _attempts_on(st, key))):
            fm.phase = MachinePhase.idle

    # 3. machines: billed price, listing (ended, revived, overrun), status, lease. A machine on
    # a provider whose listing was not read this tick (``unread_providers``) is no news from it.
    alive = obs.instances_alive
    unread = obs.unread_providers
    known = {m.instance_id for m in st.machines.values() if m.instance_id is not None}
    unplaced = set(alive) - known if alive is not None else set()
    keys_of = obs.instance_keys
    for key in sorted(st.machines):
        m = st.machines[key]
        listed = (None if alive is None or m.provider in unread or m.instance_id is None
                  else m.instance_id in alive)
        if m.ended_at is not None:
            if listed is not True:
                continue
            _revive(m, "reappeared in the listing after it was taken for gone")
        reading = obs.billed_dph.get(key)
        if reading is not None and reading > (m.billed_dph or 0.0):
            m.billed_dph = reading  # the highest reading: a lower one never re-prices the past
        m.deadline_at = slice_deadline(m, tail)
        s = obs.statuses.get(key)
        if s is not None and s.machine_key != key:
            s = None
        # Silence is measured on the loop's clock: when it last saw the status *change*. The
        # worker's timestamps are only compared with themselves -- its clock may be off by more
        # than a lease, and a first read (a new machine, a restarted loop) is never silence.
        changed = False
        # the last read before this one, of any kind (a ready one too); used below only for a
        # machine first seen ready now, when it is a read that showed it not ready
        read_before = m.status_read_at
        if s is not None:
            m.status_read_at = now
            changed = m.heard_at is None or (s.heartbeat_at, s.seq_seen) != (
                m.last_heartbeat_at, m.last_seq_seen)
            if changed:
                m.heard_at = now
            m.last_heartbeat_at, m.last_seq_seen = s.heartbeat_at, s.seq_seen
            if m.gpu_reported is None and s.gpu_name and s.gpu_name.strip():
                m.gpu_reported = s.gpu_name.strip()[:GPU_REPORTED_MAX]  # the first one counts

        settled = _secs(now, m.rented_at) >= NEW_RENTAL_GRACE_S
        if listed is True:
            m.last_listed_at = now
            m.unlisted_reads = 0
            if m.overran_at is None and _secs(now, m.deadline_at) > LISTING_LAG_S:
                m.overran_at = now  # alive past its deadline: its watchdog did not end it
            halted = obs.halted.get(key)
            if m.interruptible and halted is not None and settled and m.preempted_at is None:
                _preempt(st, m, now, halted)
                continue
        elif listed is False and settled:
            m.unlisted_reads += 1
            if m.unlisted_reads >= UNLISTED_READS_TO_END or m.destroy_outcome == "confirmed":
                _end(st, m, now, f"instance no longer listed ({m.unlisted_reads} readable "
                     "listing(s) without it)")
                continue
        elif m.instance_id is None:
            # A create whose outcome is unknown: its instance can only be one this state cannot
            # place (and, labels read, one labelled for it), so a listing showing none counts
            # against it -- and its status proves it.
            could_be = any(
                keys_of is None or i not in keys_of or keys_of[i] == key for i in unplaced
            )
            if s is not None or could_be:
                m.unlisted_reads = 0
            elif alive is not None and m.provider not in unread and settled:
                m.unlisted_reads += 1
                if m.unlisted_reads >= UNLISTED_READS_TO_END:
                    _end(st, m, now, "create outcome unknown and no unplaced instance in "
                         f"{m.unlisted_reads} readable listings: never created")
                    continue
            if now >= m.deadline_at:
                # Never held past its slice: any instance it made was told this deadline, so its
                # watchdog ends it there. The whole slice stays spent; a later find still goes
                # through adopt_instance, which revives it to be destroyed.
                _end(st, m, now, "create outcome unknown and not adopted by its deadline")
                continue

        if s is not None:
            for tid, a in _attempts_on(st, key):
                if not _in_flight(a):
                    continue
                if changed and (s.task_id, s.attempt) == (tid, a.n):
                    a.heard_at = now
                heard = max(a.started_at, a.heard_at or a.started_at)
                if _secs(now, heard) > spec.lease_s:
                    _lose(a, now)
        busy = any(_in_flight(a) for _, a in _attempts_on(st, key))
        if m.phase is not MachinePhase.releasing and s is not None:
            # A worker still running (or uploading) an attempt that was superseded is idle as
            # far as the decisions go: that run is over, and its next assignment ends it.
            dropped = s.phase in ("running", "uploading") and any(
                (tid, a.n) == (s.task_id, s.attempt) and a.outcome == "superseded"
                for tid, a in _attempts_on(st, key)
            )
            if s.phase == "ending":
                m.phase = MachinePhase.releasing
                m.end_reason = m.end_reason or "worker is ending its own rental"
            elif s.phase in ("idle", "running", "uploading"):
                if m.ready_at is None:
                    m.ready_at = now
                    if gap > 0:
                        # First seen ready after the loop was away: it came up at an unknown
                        # moment in the gap. Its boot lasted at least to the last read that
                        # showed it booting -- a censored lower bound, never a finished boot
                        # (final review: the gap inflated the median boot).
                        m.boot_at_least_s = (max(0.0, _secs(read_before, m.rented_at))
                                             if read_before is not None else 0.0)
                m.phase = (
                    MachinePhase.running if busy or (s.phase != "idle" and not dropped)
                    else MachinePhase.idle
                )
            elif not busy:  # booting / syncing (also a worker restarted by onstart)
                m.phase = MachinePhase.booting
        if busy and m.phase in (MachinePhase.idle, MachinePhase.booting, MachinePhase.requested):
            m.phase = MachinePhase.running

    # 4. tasks, then each machine's derived numbers
    for task in st.tasks.values():
        _settle(task, spec.max_attempts)
    failed_on = _failed_on(st)
    for key, m in st.machines.items():
        m.consecutive_task_failures = len(_host_streak(st, key, failed_on))
        m.cycles_verified = sum(
            a.cycles or 0.0 for _, a in _attempts_on(st, key) if a.outcome == "ok"
        )
    return st


# -- decisions -----------------------------------------------------------------------------------


def _eligible_offers(
    spec: FleetSpec, state: FleetState, offers: Sequence[Offer]
) -> list[Offer]:
    """Offers this run may rent, cheapest first (ties by offer id, ``id_sort_key``): the wanted
    card(s) on any provider, single GPU, never an offer or a host this run has already rented
    (a host that ended here -- dead, wrong or released -- is not taken again within the run, on
    the provider that named it; an offer with no host is never held back for one), and never
    an offer a provider refused to create in this run (``FleetState.refused_offer_ids``, Task
    14: a refusal records no machine, and the next search lists the offer again; a rate limit
    is not one). In optimise mode, never one over the per-model price guard
    (:func:`_eligible_split`). An offer the cross-run host memo marks (``Offer.rank_last``)
    comes after every unmarked one in fixed mode and after an equal-priced unmarked one in
    optimise mode; it is never left out for it."""
    return _eligible_split(spec, state, offers)[0]


def _model_price_refs(state: FleetState, rentable: Sequence[Offer]) -> dict[str, float]:
    """Each model's (``model_of``) reference price for the per-model guard (pre-review round 2):
    the lowest ``dph_total`` among its listed offers this run may rent -- ``rentable``, i.e.
    neither refused by its provider (the memo), nor rented by this run, nor on a host it
    rented -- and this run's *live* machines of it, at their recorded offer price. An ended
    machine anchors nothing, and neither does an offer the run cannot rent (a refused one still
    listed, or an ended rental's host listed again at its old price): so the cheapest offer of
    a model the run may rent always passes its own guard, and the guard alone never leaves a
    run with nothing to rent -- one allowed a single model included."""
    refs: dict[str, float] = {}
    live = (m for m in state.machines.values() if m.ended_at is None)
    for g, dph in [*((model_of(o), o.dph_total) for o in rentable),
                   *((model_of(m), m.offer_dph) for m in live)]:
        refs[g] = min(refs.get(g, math.inf), dph)
    return refs


def _eligible_split(
    spec: FleetSpec, state: FleetState, offers: Sequence[Offer]
) -> tuple[list[Offer], list[tuple[Offer, float]]]:
    """:func:`_eligible_offers`, and the offers the per-model price guard (optimise mode only,
    Task 14 pre-review) kept out of it, each with its model's reference price: priced over
    ``MODEL_PRICE_MULT`` x the reference (:func:`_model_price_refs`)."""
    models: set[str] | None
    if spec.mode is FleetMode.fixed:
        models = {gpu_key(spec.accelerators[0])} if spec.accelerators else set()
    else:
        models = {gpu_key(a) for a in spec.accelerators} if spec.accelerators else None
    used_offers = {m.offer_id for m in state.machines.values()} | set(state.refused_offer_ids)
    used_hosts = {(m.provider, m.host_id) for m in state.machines.values()
                  if m.host_id is not None}
    out = [
        o
        for o in offers
        if o.num_gpus == 1
        and (models is None or gpu_key(o.gpu_name) in models)
        and o.offer_id not in used_offers
        and not _host_taken(used_hosts, o)
    ]
    # an offer the cross-run host memo marks (``Offer.rank_last``: its host booted slowly, or
    # it was gone, in a recent run; lab.fleet.hostmemo) is ordered, never dropped. With none
    # marked, the order is exactly price then id, as before.
    # Fixed mode: last of all. Optimise mode only breaks ties with it: its paths take a model's
    # first offer as its cheapest and stop at the first offer that does not fit (review round 2).
    if spec.mode is FleetMode.optimize:
        out.sort(key=lambda o: (o.dph_total, o.rank_last is not None, id_sort_key(o.offer_id)))
    else:
        out.sort(key=lambda o: (o.rank_last is not None, o.dph_total, id_sort_key(o.offer_id)))
    if spec.mode is not FleetMode.optimize:
        return out, []
    refs = _model_price_refs(state, out)
    kept: list[Offer] = []
    dropped: list[tuple[Offer, float]] = []
    for o in out:
        ref = refs.get(model_of(o), o.dph_total)
        if o.dph_total > MODEL_PRICE_MULT * ref * (1 + 1e-9):
            dropped.append((o, ref))
        else:
            kept.append(o)
    return kept, dropped


def _model_price_skip(
    stage: Literal["rent", "upgrade"], dropped: Sequence[tuple[Offer, float]],
) -> Skip | None:
    """The tick's one line for what the per-model price guard kept out (Task 14 pre-review)."""
    if not dropped:
        return None
    ranked = sorted(dropped,
                    key=lambda d: (-d[0].dph_total / d[1], id_sort_key(d[0].offer_id)))
    names = ", ".join(
        f"offer {o.offer_id} ({o.gpu_name}, ${o.dph_total:.3f}/h = {o.dph_total / ref:.1f}x "
        f"${ref:.3f}/h)" for o, ref in ranked[:5]
    )
    more = f" and {len(ranked) - 5} more" if len(ranked) > 5 else ""
    return Skip(
        reason=(
            f"model price guard: not eligible {names}{more} -- each over {MODEL_PRICE_MULT:g} x "
            "its model's reference price (the lowest among the model's offers this run may "
            "rent in this listing and its live rentals of it)"
        ),
        stage=stage,
        numbers=_finite(
            model_price_skipped=float(len(ranked)), model_price_mult=MODEL_PRICE_MULT,
            model_price_skipped_ratio=ranked[0][0].dph_total / ranked[0][1],
        ),
    )


def choose_rentals(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer],
    now: datetime,
    *,
    count: int,
    uncommitted: float,
    traits: Mapping[str, ProviderTraits] | None = None,
) -> list[Rent]:
    """Fixed mode's rents this tick: at most ``count`` of the cheapest offers of
    ``spec.accelerators[0]`` whose slices fit ``uncommitted``, each slice priced with its
    provider's terms (``traits``; Vast's are the spec's). Optimise mode chooses by predicted $
    per cycle in :func:`decide` (it needs the tick's plan) and gets nothing here."""
    if count <= 0 or spec.mode is not FleetMode.fixed or not spec.accelerators:
        return []
    model = spec.accelerators[0]
    terms = _all_terms(spec, traits)
    rents: list[Rent] = []
    hosts: set[tuple[str, Id]] = set()
    for o in _eligible_offers(spec, state, offers):
        if len(rents) >= count:
            break
        if _host_taken(hosts, o):  # two offers on one box: rent it once
            continue
        term = _term(terms, o.provider)
        slice_usd = rent_slice_usd(o.dph_total, spec, uncommitted, term)
        if slice_usd is None:
            # cheapest first: no later offer of the same terms fits either (another
            # provider's, with a shorter tail, may)
            continue
        run_s = slice_usd / unseen_dph(o.dph_total) * 3600.0 - term.tail_s
        rents.append(Rent(
            offer=o,
            slice_usd=slice_usd,
            reason=(
                f"fixed fleet of {model}: cheapest eligible offer {o.offer_id} (host "
                f"{o.machine_id}) at ${o.dph_total:.3f}/h; slice ${slice_usd:.4f} = {run_s:.0f}s "
                f"run + {term.tail_s}s billing tail, ${uncommitted:.4f} was uncommitted"
                + (f"; ranked last: {o.rank_last}" if o.rank_last is not None else "")
            ),
        ))
        uncommitted -= slice_usd
        _take_host(hosts, o)
    return rents


def _stop_reason(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer] | None,
    now: datetime,
    live: list[MachineRecord],
    pending: list[str],
    committed: float,
    terms: Mapping[str, _Terms],
) -> str | None:
    tail = spec.billing_tail_s
    budget = spec.budget_usd
    states = [
        state.tasks[t.task_id].state if t.task_id in state.tasks else TaskState.pending
        for t in spec.tasks
    ]
    if all(s in (TaskState.verified, TaskState.failed) for s in states):
        ok = sum(s is TaskState.verified for s in states)
        return f"all {len(states)} tasks terminal: {ok} verified, {len(states) - ok} failed"
    # One definition of spent and committed: the model's (ended machines with their billing
    # tail, live ones up to now -- a box no listing has shown gone is taken to be billing).
    spent = state.spent_usd(now, billing_tail_s=tail)
    if spent >= budget:
        return (
            f"spent ${spent:.4f} (ended machines with their billing tail, live ones to now) "
            f"reached the ${budget:.2f} budget"
        )
    if committed > budget + 1e-9:
        return (
            f"committed ${committed:.4f} exceeds the ${budget:.2f} budget (a machine outlived "
            "its slice, or one taken for gone is listed again): stop before it grows"
        )
    if not live and pending:
        left = budget - committed
        if left <= 0:
            return f"budget exhausted: ${committed:.4f} of ${budget:.2f} spent, tasks unfinished"
        if offers is not None:
            # (cheapest per hour first; on one provider, an offer the money left cannot rent
            # means no dearer one can either -- another provider's shorter tail might)
            eligible = _eligible_offers(spec, state, offers)
            if eligible and all(
                rent_slice_usd(o.dph_total, spec, left, _term(terms, o.provider)) is None
                for o in eligible
            ):
                # the cheapest, not the first: a memo-marked offer is sorted after dearer ones
                low = min(eligible, key=lambda o: (o.dph_total, id_sort_key(o.offer_id)))
                return (
                    f"budget exhausted: ${left:.4f} left cannot pay a {MIN_RUN_S}s run plus the "
                    f"{_term(terms, low.provider).tail_s}s billing tail at the cheapest "
                    f"eligible offer (${low.dph_total:.3f}/h); {len(pending)} tasks "
                    "unfinished"
                )
    return None


# -- optimise mode -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Plan:
    """What optimise mode plans with this tick: the working fleet as projection members, what
    is spent, the cycles left, and what machines on their way out may still cost."""

    spent: float
    remaining: float
    members: tuple[Member, ...]
    extra: float
    boot_s: float
    dead: Mapping[str, DeadRate] = field(default_factory=dict)
    tasks_left: int = 0
    terms: Mapping[str, _Terms] = field(default_factory=dict)  # by provider (_all_terms)

    def projection(
        self, spec: FleetSpec, add: Sequence[Member] = (), extra: float = 0.0
    ) -> Projection:
        return project(
            spent_usd=self.spent, remaining_cycles=self.remaining,
            members=[*self.members, *add], billing_tail_s=spec.billing_tail_s,
            extra_usd=self.extra + extra,
        )

    def term(self, o: Offer) -> _Terms:
        """``o``'s provider's terms."""
        return _term(self.terms, o.provider)

    def member(self, o: Offer, cps: float) -> Member:
        """``o`` as a projection member: its price, ``cps`` and its provider's billing tail."""
        return Member(f"offer {o.offer_id}", o.dph_total / 3600.0, cps,
                      tail_s=self.term(o).tail_s)

    def p_dead(self, o: Offer) -> float:
        """``o``'s model's dead-launch rate, smoothed toward its provider's prior."""
        return p_dead(self.dead, model_of(o), prior=self.term(o).dead_prior)

    def boot_usd(self, o: Offer) -> float:
        """What adding ``o`` costs before it works (R32, amended): its median boot, plus
        ``p / (1 - p)`` dead launches -- each billing its whole boot window (its provider's)
        -- at its price."""
        p = self.p_dead(o)
        return o.dph_total * (self.boot_s + p / (1.0 - p) * self.term(o).window_s) / 3600.0


def _held_usd(m: MachineRecord, now: datetime, tail: float) -> float:
    """What ``m`` holds of the budget beyond what it has spent (its slice left, tail included)."""
    return max(
        0.0,
        m.committed_usd(now, billing_tail_s=tail) - m.spent_usd(now, billing_tail_s=tail),
    )


def _plan(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    fleet: Sequence[MachineRecord],
    leaving: Sequence[MachineRecord],
    terms: Mapping[str, _Terms],
) -> _Plan:
    """The plan before anything is decided: ``fleet`` works on (a machine with no rate holds its
    slice left), ``leaving`` costs at most its destroy lead and billing tail (its own)."""
    tail = spec.billing_tail_s
    members = []
    for m in fleet:
        r = pred.rate_for(m)
        members.append(
            Member(m.key, m.dph / 3600.0, r.cps, tail_s=m.billing_tail_s) if r is not None
            else Member(m.key, m.dph / 3600.0, None, _held_usd(m, now, tail))
        )
    out_usd = sum(
        min(_held_usd(m, now, tail), m.dph * (_lead_s(spec) + m.tail_s(tail)) / 3600.0)
        for m in leaving
    )
    done = (TaskState.verified, TaskState.failed)
    left = [
        t for t in spec.tasks
        if t.task_id not in state.tasks or state.tasks[t.task_id].state not in done
    ]
    return _Plan(
        spent=state.spent_usd(now, billing_tail_s=tail), remaining=sum(t.cycles for t in left),
        members=tuple(members), extra=out_usd, boot_s=median_boot_s(state, now),
        dead=dead_launch_rates(state, now, boot_allowance_s=spec.boot_allowance_s),
        tasks_left=len(left), terms=terms,
    )


def projected_total(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    *,
    in_task_rates: Mapping[str, float] | None = None,
) -> float | None:
    """The run's projected total as optimise mode plans it at ``now``, before this tick's
    decisions: what is spent, the remaining work at the working fleet's rates, every working
    machine's billing tail, the slice left of machines with no rate, and the lead and tail of
    machines being released. ``None`` while work remains and no machine has a rate (unknown,
    never zero); once every task is settled and every machine ended, what was spent. For
    ``FleetRuntime.projected_total_usd``."""
    pred = Predictor.from_state(state, now, in_task_rates=in_task_rates or {})
    live = [state.machines[k] for k in sorted(state.machines)
            if state.machines[k].ended_at is None]
    plan = _plan(
        spec, state, now, pred,
        fleet=[m for m in live if m.phase is not MachinePhase.releasing],
        leaving=[m for m in live if m.phase is MachinePhase.releasing],
        terms=_all_terms(spec, None),  # machines only: each carries its own tail
    )
    return plan.projection(spec).total_usd


def _finite(**kw: float | None) -> dict[str, float]:
    """``Decision.numbers`` carries finite floats only: unknown figures are left out."""
    return {k: float(v) for k, v in kw.items() if v is not None and math.isfinite(v)}


def _value_releases(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    plan: _Plan,
    idle: Set[str],
) -> tuple[list[Release], _Plan]:
    """When the projected total exceeds the budget: drop machines from the plan worst forward $
    per cycle first (ready ones with a rate; never the last ready one with a rate), while each
    drop lowers the projection and until it fits. Idle ones are released; a busy one keeps its
    task (counted at its rate) and is judged afresh at its first idle tick -- released only if
    this rule picks it again then. Returns the releases and the plan without every dropped
    machine."""
    budget = spec.budget_usd
    tail = spec.billing_tail_s
    proj = plan.projection(spec)
    if proj.total_usd is None or proj.total_usd <= budget:
        return [], plan
    cycles_of = {t.task_id: t.cycles for t in spec.tasks}
    running = {
        a.machine_key: t.task_id for t in state.tasks.values() for a in t.attempts
        if _in_flight(a)
    }
    rated = {x.key: x for x in plan.members if x.cps is not None and x.cps > 0}
    order = sorted(
        (state.machines[k] for k in rated
         if state.machines[k].ready_at is not None and state.machines[k].instance_id is not None),
        key=lambda m: (-(rated[m.key].usd_per_s / (rated[m.key].cps or 1.0)), m.key),
    )
    out: list[Release] = []
    for m in order:
        if proj.total_usd is None or proj.total_usd <= budget:
            break
        # Never the last *ready* machine with a rate: a booting one is rated through its model
        # but works only once ready, and may be a dead launch (review fix 1).
        if sum(1 for x in plan.members if x.cps and x.key in state.machines
               and state.machines[x.key].ready_at is not None) <= 1:
            break
        mem = rated[m.key]
        cps = mem.cps or 1.0
        own = running.get(m.key)
        finishing = cycles_of.get(own, 0.0) if own is not None else 0.0
        trial_plan = replace(
            plan,
            members=tuple(x for x in plan.members if x.key != m.key),
            remaining=max(0.0, plan.remaining - finishing),
            extra=plan.extra + finishing / cps * mem.usd_per_s
            + mem.usd_per_s * (_lead_s(spec) + m.tail_s(tail)),
        )
        trial = trial_plan.projection(spec)
        if trial.total_usd is None or trial.total_usd >= proj.total_usd:
            # Dropping it does not lower the projection (a busy one's task, or its tail, costs
            # more than its share saves): stop -- the rest are better value, and fewer releases
            # is the cautious side.
            break
        if m.key in idle:
            r = pred.rate_for(m)
            whole = machine_usd_per_cycle(m, now, billing_tail_s=tail)
            upc = mem.usd_per_s / cps
            out.append(Release(
                m.key,
                reason=(
                    f"worst value: {m.key} ({m.gpu_name}, ${m.dph:.3f}/h, {cps:.4g} cycles/s "
                    f"{r.basis if r else ''}) costs ${upc * 1e9:.4g} per 1e9 cycles; the "
                    f"projected total ${proj.total_usd:.4f} exceeds the ${budget:.2f} budget and "
                    f"is ${trial.total_usd:.4f} without it. It has no task running: released"
                ),
                numbers=_finite(
                    regime_code=REGIME_CODE["budget-bound"],
                    usd_per_cycle=upc, cps=cps,
                    basis_code=BASIS_CODE[r.basis] if r else None,
                    whole_usd_per_cycle=whole,
                    projection_before_usd=proj.total_usd,
                    projected_total_usd=trial.total_usd, budget_usd=budget,
                    remaining_cycles=trial_plan.remaining,
                    remaining_work_time_s=trial.finish_s,
                ),
            ))
        plan, proj = trial_plan, trial
    return out, plan


def _upgrade(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    plan: _Plan,
    *,
    live: Sequence[MachineRecord],
    fleet: Sequence[MachineRecord],
    idle: Set[str],
    pending: int,
    offers: Sequence[Offer],
) -> tuple[Release | None, _Plan, list[Skip]]:
    """R30's upgrade: at the ``max_machines`` cap with headroom, release the slowest *idle*
    measured machine for a candidate predicted at least ``UPGRADE_SPEEDUP`` faster than it,
    when the projection with the swap (the candidate's priced boot in) stays within ``budget x
    (1 - reserve_frac)``, the work left is longer than twice the median boot plus one task on
    the candidate, and its predicted $ per cycle is within the value ceiling (Task 14:
    ``CAP_VALUE_MULT`` x the plan's, before the swap). A candidate that qualifies but is over
    the ceiling is passed over for the next one, and named in a returned ``Skip`` (as are
    offers the per-model price guard kept out of the candidates). A busy machine is never weighed (it is never interrupted, and a slower busy
    one must not shield an idle one from the swap: Task 13), and nothing is swapped while
    anything in the fleet is booting -- one swap in flight at a time. The offer is rented when
    the released machine is gone and its slot frees (cap-bound: fastest first), so
    ``max_machines`` is never exceeded. Returns the release and the plan without the released
    machine, and what the ceiling skipped."""
    limit = spec.budget_usd * (1.0 - spec.reserve_frac)
    tail = spec.billing_tail_s
    if len(live) < spec.max_machines or any(m.ready_at is None for m in fleet):
        return None, plan, []
    proj = plan.projection(spec)
    if proj.total_usd is None or proj.total_usd > limit or proj.finish_s is None:
        return None, plan, []
    measured = [
        (r.cps, m.key, m) for m in fleet
        if m.key in idle and m.instance_id is not None and (r := pred.own(m)) is not None
        and r.basis == "measured"
    ]
    if not measured or plan.tasks_left <= 0:
        return None, plan, []
    cps0, _, slow = min(measured)
    # a task must be left for the replacement once the other idle machines take theirs
    if pending - (len(idle) - 1) < 1:
        return None, plan, []
    mem = next((x for x in plan.members if x.key == slow.key), None)
    if mem is None:
        return None, plan, []
    out_plan = replace(
        plan,
        members=tuple(x for x in plan.members if x.key != slow.key),
        extra=plan.extra + min(_held_usd(slow, now, tail),
                               slow.dph * (_lead_s(spec) + slow.tail_s(tail)) / 3600.0),
    )
    task_cycles = plan.remaining / plan.tasks_left
    eligible, priced_out = _eligible_split(spec, state, offers)
    guard = _model_price_skip("upgrade", priced_out)
    cands = [
        _Cand(o, p, plan.p_dead(o), plan.boot_usd(o))
        for o in eligible
        if (p := pred.predict(o)).cps is not None and p.cps >= UPGRADE_SPEEDUP * cps0
    ]
    ref, by_fleet = _value_ref(plan, cands)
    ceiling = CAP_VALUE_MULT * ref
    over: list[_Cand] = []  # candidates the swap would be made to but for the ceiling

    def skips() -> list[Skip]:
        ceiling_skip = _ceiling_skip(
            "upgrade", over, ref, by_fleet, f"the upgrade of {slow.key} to") if over else None
        return [x for x in (guard, ceiling_skip) if x is not None]

    for c in _speed_order(cands):
        o = c.offer
        task_s = task_cycles / c.cps
        if proj.finish_s <= 2.0 * plan.boot_s + task_s:
            continue
        trial = out_plan.projection(spec, [out_plan.member(o, c.cps)], c.boot_usd)
        if trial.total_usd is None or trial.total_usd > limit:
            continue
        if c.upc > ceiling:
            over.append(c)
            continue
        release = Release(
            slow.key,
            reason=(
                f"upgrade (cap-bound): {slow.key} ({slow.gpu_name}, {cps0:.4g} cycles/s measured) "
                f"is the slowest idle one of {len(live)} machines at the max_machines cap; offer "
                f"{o.offer_id} ({o.gpu_name}, ${o.dph_total:.3f}/h) is predicted at "
                f"{c.cps:.4g} cycles/s ({c.cps / cps0:.2f}x >= {UPGRADE_SPEEDUP}x; dead launches "
                f"p={c.p_dead:.2f}) at ${c.upc * 1e9:.4g} per 1e9 cycles, within the value "
                f"ceiling ({CAP_VALUE_MULT:g} x ${ref * 1e9:.4g}). With the swap the projected "
                "total is "
                f"${trial.total_usd:.4f} <= ${limit:.4f}, and {proj.finish_s:.0f}s of work is "
                f"left (> 2 x {plan.boot_s:.0f}s median boot + {task_s:.0f}s for one task on "
                f"it). It has no task running: released; its slot is rented when it is gone"
            ),
            numbers={**_finite(
                regime_code=REGIME_CODE["cap-bound"], released_cps=cps0,
                usd_per_cycle=mem.usd_per_s / cps0, basis_code=BASIS_CODE["measured"],
                candidate_offer_id=id_number(o.offer_id), candidate_dph=o.dph_total,
                candidate_cps=c.cps, speedup=c.cps / cps0, candidate_task_s=task_s,
                p_dead=c.p_dead, boot_usd=c.boot_usd, median_boot_s=plan.boot_s,
                work_time_before_s=proj.finish_s, remaining_work_time_s=trial.finish_s,
                projection_before_usd=proj.total_usd, projected_total_usd=trial.total_usd,
                budget_usd=spec.budget_usd, limit_usd=limit,
                remaining_cycles=plan.remaining, candidate_usd_per_cycle=c.upc,
                cap_value_ref_upc=ref, cap_value_mult=CAP_VALUE_MULT,
            )},
        )
        return release, out_plan, skips()
    return None, plan, skips()


def _headroom_regime(spec: FleetSpec, plan: _Plan) -> str:
    """The regime when no rent is weighed this tick: cap-bound while the projection has
    headroom under ``budget x (1 - reserve_frac)``, budget-bound otherwise (or unknown)."""
    total = plan.projection(spec).total_usd
    limit = spec.budget_usd * (1.0 - spec.reserve_frac)
    return "cap-bound" if total is not None and total <= limit else "budget-bound"


@dataclass(frozen=True)
class _Cand:
    """A measured offer: its prediction, its model's dead-launch rate and its priced boot."""

    offer: Offer
    pred: Prediction
    p_dead: float
    boot_usd: float

    @property
    def upc(self) -> float:
        return self.pred.usd_per_cycle or math.inf

    @property
    def cps(self) -> float:
        return self.pred.cps or 0.0


def _value_order(cands: Sequence[_Cand]) -> list[_Cand]:
    """Budget-bound ranking: best predicted $ per cycle first -- except that offers within
    ``VALUE_TIE_FRAC`` of the best go first, fastest first. Ties: model dead-launch rate, price,
    offer id."""
    if not cands:
        return []
    best = min(c.upc for c in cands)

    def key(c: _Cand) -> tuple[int, float, float, float, float, tuple[int, int, str]]:
        near = c.upc <= best * (1.0 + VALUE_TIE_FRAC)
        return (0 if near else 1, -c.cps if near else c.upc, c.upc, c.p_dead,
                c.offer.dph_total, id_sort_key(c.offer.offer_id))

    return sorted(cands, key=key)


def _speed_order(cands: Sequence[_Cand]) -> list[_Cand]:
    """Cap-bound ranking: fastest predicted first. Ties: $ per cycle, model dead-launch rate,
    price, offer id."""
    return sorted(cands, key=lambda c: (-c.cps, c.upc, c.p_dead, c.offer.dph_total,
                                        id_sort_key(c.offer.offer_id)))


def _value_ref(plan: _Plan, cands: Sequence[_Cand]) -> tuple[float, bool]:
    """The value ceiling's reference $ per cycle (Task 14), in :attr:`_Cand.upc`'s units: the
    billed $/s of the plan's members with a rate over their cycles/s, as the plan prices them
    (R39 included); with no such member, the best ``upc`` of ``cands``. The flag: whether the
    fleet set it."""
    rated = [x for x in plan.members if x.cps is not None and x.cps > 0]
    if rated:
        return sum(x.usd_per_s for x in rated) / sum(x.cps or 0.0 for x in rated), True
    return min((c.upc for c in cands), default=math.inf), False


def _ceiling_skip(
    stage: Literal["rent", "upgrade"], skipped: Sequence[_Cand], ref: float, by_fleet: bool,
    what: str,
) -> Skip:
    """The tick's one line for what the value ceiling skipped (Task 14)."""
    cheapest = min(skipped, key=lambda c: (c.upc, id_sort_key(c.offer.offer_id)))
    names = ", ".join(
        f"offer {c.offer.offer_id} ({c.offer.gpu_name}, ${c.offer.dph_total:.3f}/h, "
        f"${c.upc * 1e9:.4g} per 1e9 cycles = {c.upc / ref:.1f}x)"
        for c in sorted(skipped, key=lambda c: (c.upc, id_sort_key(c.offer.offer_id)))[:5]
    )
    more = f" and {len(skipped) - 5} more" if len(skipped) > 5 else ""
    basis = ("the planned fleet's" if by_fleet else
             "the best candidate's (no planned machine has a rate)")
    return Skip(
        reason=(
            f"value ceiling (cap-bound): not {what} {names}{more} -- each over "
            f"{CAP_VALUE_MULT:g} x ${ref * 1e9:.4g} per 1e9 cycles, {basis} $ per cycle"
        ),
        stage=stage,
        numbers=_finite(
            regime_code=REGIME_CODE["cap-bound"], cap_value_skipped=float(len(skipped)),
            cap_value_skipped_upc=cheapest.upc, cap_value_ref_upc=ref,
            cap_value_mult=CAP_VALUE_MULT,
        ),
    )


@dataclass
class _Fill:
    """A dry run of renting candidates in one order: what is taken (with the projection before
    and after each), what that leaves planned, and whether the money cut it short."""

    picks: list[tuple[_Cand, float, Projection, Projection]] = field(default_factory=list)
    added: list[Member] = field(default_factory=list)
    extra: float = 0.0
    committed: float = 0.0
    money_cut: bool = False


def _fill(
    spec: FleetSpec,
    plan: _Plan,
    order: Sequence[_Cand],
    *,
    count: int,
    committed: float,
    hosts: Set[tuple[str, Id]],
    proj: Projection,
    diversify: _Diversify | None = None,
) -> tuple[_Fill, Projection]:
    """Take candidates in ``order`` while fewer than ``count`` are taken and the work left is
    longer than twice the median boot: each needs its slice from the uncommitted budget (R10)
    and the projection with it (its priced boot included) within ``budget x (1 -
    reserve_frac)``, and (R36) its model room under ``diversify``. ``money_cut``: one was
    refused for money."""
    budget = spec.budget_usd
    limit = budget * (1.0 - spec.reserve_frac)
    out = _Fill(committed=committed)
    used = set(hosts)
    taken: dict[str, int] = {}
    for c in order:
        if len(out.picks) >= count or _near_end(plan, proj):
            break
        o = c.offer
        if _host_taken(used, o):
            continue
        g = model_of(o)
        if diversify is not None and taken.get(g, 0) >= diversify.room(g):
            continue
        s = rent_slice_usd(o.dph_total, spec, budget - out.committed, plan.term(o))
        if s is None:
            out.money_cut = True
            continue
        add = plan.member(o, c.cps)
        trial = plan.projection(spec, [*out.added, add], out.extra + c.boot_usd)
        if trial.total_usd is None or trial.total_usd > limit:
            out.money_cut = True
            continue
        out.picks.append((c, s, proj, trial))
        out.added.append(add)
        out.extra += c.boot_usd
        out.committed += s
        _take_host(used, o)
        taken[g] = taken.get(g, 0) + 1
        proj = trial
    return out, proj


@dataclass(frozen=True)
class _Diversify:
    """R36 while it holds: ``half`` of the free slots (free now, or rented since the opening)
    and how many of them each model (``model_of``) has taken already."""

    half: int
    since: Mapping[str, int]

    def room(self, model: str) -> int:
        return self.half - self.since.get(model, 0)


def _diversify(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    fleet: Sequence[MachineRecord],
    count: int,
) -> _Diversify | None:
    """R36's limit this tick, or ``None`` once it has lapsed: two models have a verified rate,
    or no machine of the opening (those rented at the run's first rental time) is still inside
    its boot window (not ready, not ended, younger than its window). The opening is found by
    time because :mod:`lab.fleet.loop` records every action of a tick at that tick's one
    ``now``: the first tick's rents share the earliest ``rented_at``."""
    if pred.measured_models() >= 2 or not state.machines:
        return None
    opened = min(m.rented_at for m in state.machines.values())
    if not any(
        m.rented_at == opened and m.ended_at is None and m.ready_at is None
        and _secs(now, m.rented_at) < _machine_window_s(m, spec)
        for m in state.machines.values()
    ):
        return None
    since: dict[str, int] = {}
    for m in fleet:
        if m.rented_at > opened:
            since[model_of(m)] = since.get(model_of(m), 0) + 1
    return _Diversify(half=(count + sum(since.values())) // 2, since=since)


def _near_end(plan: _Plan, p: Projection) -> bool:
    """The work left at the planned fleet's rate takes no longer than twice the median boot: a
    machine rented now would hardly work before the end."""
    return p.finish_s is not None and p.finish_s <= 2.0 * plan.boot_s


def _spread_picks(
    fit: Sequence[tuple[str, Offer, float]], k: int
) -> list[tuple[str, Offer, float]]:
    """``k`` of ``fit`` (models with their best offer, cheapest first) spanning its price range
    (R31): the cheapest, the most expensive, and the rest nearest to prices evenly spaced between
    (ties: the cheaper, then the model)."""
    if k <= 0 or not fit:
        return []
    k = min(k, len(fit))
    lo, hi = fit[0][1].dph_total, fit[-1][1].dph_total
    chosen = [0] if k == 1 else [0, len(fit) - 1]
    for i in range(1, k - 1):
        target = lo + i * (hi - lo) / (k - 1)
        j = min((j for j in range(len(fit)) if j not in chosen),
                key=lambda j: (abs(fit[j][1].dph_total - target), fit[j][1].dph_total,
                               fit[j][0]))
        chosen.append(j)
    return [fit[j] for j in sorted(chosen)]


def prior_opening_slots(spec: FleetSpec) -> int:
    """``PRIOR_OPENING_SLOTS`` (Task 15): of the opening spread's ``explore_models`` models, at
    most this many are chosen by a prior -- all but the floor and one price-spread pick, which
    goes to a model no prior names whenever one fits the share."""
    return max(0, spec.explore_models - 2)


def _usable_priors(priors: Mapping[str, Prior] | None) -> dict[str, Prior]:
    """``priors`` by model (``model_of``; ``gpu_key`` keeps a model key), those with a
    positive finite rate only (Task 15)."""
    return {
        gpu_key(g): p for g, p in sorted((priors or {}).items())
        if isinstance(p.cps, (int, float)) and math.isfinite(p.cps) and p.cps > 0
    }


def _prior_order(
    fit: Sequence[tuple[str, Offer, float]], priors: Mapping[str, Prior]
) -> list[tuple[str, Offer, Prior, float]]:
    """The models of ``fit`` (models with their best offer) that have a prior, with its $ per
    cycle at that offer's price (``dph_total / 3600 / prior.cps``), best first. Ties: the
    cheaper ``dph_total``, then the model."""
    out = [(g, o, p, o.dph_total / 3600.0 / p.cps)
           for g, o, _s in fit if (p := priors.get(g)) is not None]
    return sorted(out, key=lambda x: (x[3], x[1].dph_total, x[0]))


def _explore_order(eligible: Sequence[Offer], priors: Mapping[str, Prior]) -> list[Offer]:
    """In-run exploration's order (Task 15): offers of models with a prior first, by their prior
    $ per cycle at the offer's price (ties: the cheaper, then the model), then the rest as
    ``eligible`` has them, cheapest per hour first."""
    def key(o: Offer) -> tuple[int, float, float, str]:
        p = priors.get(model_of(o))
        if p is None:
            return (1, 0.0, 0.0, "")
        return (0, o.dph_total / 3600.0 / p.cps, o.dph_total, model_of(o))

    return sorted(eligible, key=key)  # stable: offers of one key keep eligible's order


def _optimize_rentals(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer],
    *,
    pred: Predictor,
    plan: _Plan,
    fleet: Sequence[MachineRecord],
    count: int,
    uncommitted: float,
    pending: int,
    now: datetime,
    priors: Mapping[str, Prior],
) -> tuple[list[Rent], str, list[Skip]]:
    """Optimise mode's rents this tick (see the module docstring) and the regime they were
    ranked in: the opening spread, else rents ranked by the binding constraint, then at most
    one exploration; with no working machine and nothing chosen, one rent whatever the
    projection says. Slices come from ``uncommitted`` (R10). Cap-bound, only candidates within
    the value ceiling are ranked (Task 14); a ``Skip`` names those it kept out that the
    ranking would have rented, and another the offers the per-model price guard kept out of
    the eligible ones (pre-review fix), on every path. ``priors`` (Task 15, by ``model_of``)
    choose only which unmeasured models the opening spread and exploration try first."""
    regime = _headroom_regime(spec, plan)
    skip: Skip | None = None
    if count <= 0:
        return [], regime, []
    budget = spec.budget_usd
    limit = budget * (1.0 - spec.reserve_frac)
    committed = budget - uncommitted
    tally = sum(m.explore_usd for m in state.machines.values())
    cap = spec.explore_frac * budget
    eligible, priced_out = _eligible_split(spec, state, offers)
    guard = _model_price_skip("rent", priced_out)
    rents: list[Rent] = []
    hosts: set[tuple[str, Id]] = set()

    def take(o: Offer, slice_usd: float, reason: str, explore: bool, p: Prediction,
             before: Projection | None, after: Projection | None, boot_usd: float | None,
             **more: float | None) -> None:
        nonlocal committed, tally
        committed += slice_usd
        tally += slice_usd if explore else 0.0
        _take_host(hosts, o)
        rents.append(Rent(
            offer=o, slice_usd=slice_usd, explore=explore,
            reason=f"{reason}; slice ${slice_usd:.4f}, committed ${committed:.4f} of "
            f"${budget:.2f}",
            numbers=_finite(
                dph=o.dph_total, slice_usd=slice_usd, budget_usd=budget, limit_usd=limit,
                committed_usd=committed, basis_code=BASIS_CODE[p.basis],
                prediction_n=float(p.n), predicted_usd_per_cycle=p.usd_per_cycle,
                predicted_cps=p.cps,
                projection_before_usd=before.total_usd if before else None,
                projected_total_usd=after.total_usd if after else None,
                remaining_cycles=plan.remaining,
                remaining_work_time_s=after.finish_s if after else None,
                fleet_cps=after.fleet_cps if after else None, boot_usd=boot_usd,
                median_boot_s=plan.boot_s, p_dead=plan.p_dead(o),
                explore_usd=tally, explore_cap_usd=cap, **more,
            ),
        ))

    def fits(o: Offer) -> float | None:
        return rent_slice_usd(o.dph_total, spec, budget - committed, plan.term(o))

    if not state.machines:
        # The opening spread (R31): explore_models models spanning the price range. Its floor
        # (R33) is the cheapest model's best offer -- the baseline's own choice, a normal rent
        # at any budget the run can afford -- and the others are the models whose first slice
        # fits a share of the allowance small enough to leave room for SPREAD_ROOM_MODELS more.
        share = cap / (spec.explore_models + SPREAD_ROOM_MODELS)
        best: dict[str, Offer] = {}
        for o in eligible:  # cheapest first: a model's first offer is its best-priced
            best.setdefault(model_of(o), o)
        models = list(best.items())
        fit = [(g, o, 0.0) for g, o in models[:1]] + [
            (g, o, s) for g, o in models[1:]
            if (s := fits(o)) is not None and s <= share + 1e-12
        ]
        k = min(spec.explore_models, count)
        if fit and k >= 1:
            o = fit[0][1]  # the floor: the first of the spread's picks, always
            s = fits(o)
            if s is not None:
                take(o, s, (
                    f"baseline: offer {o.offer_id} (host {o.machine_id}), the best-priced "
                    f"{o.gpu_name} at ${o.dph_total:.3f}/h, the cheapest model per hour -- what "
                    "a fixed fleet would rent, so a normal rent outside the allowance for trying "
                    "new models"
                ), False, pred.predict(o), None, None, None)
        # Task 15: next, the models this workload's earlier runs measured as the best value --
        # every slot but the floor's and one, left to the price spread below. Exploration like
        # the spread's picks, under the same share and limit; one that does not fit is passed
        # over, never forced.
        slots = min(prior_opening_slots(spec), max(0, k - 2))
        by_prior: set[str] = set()
        for g, o, pr, upc in _prior_order(fit[1:], priors):
            if len(by_prior) >= slots:
                break
            s = fits(o)
            if _host_taken(hosts, o) or s is None:
                continue
            if s > share + 1e-12 or committed + s > limit + 1e-12:
                continue
            by_prior.add(g)
            take(o, s, (
                f"opening spread (prior): offer {o.offer_id} (host {o.machine_id}), the "
                f"best-priced {o.gpu_name} at ${o.dph_total:.3f}/h, prior pick {len(by_prior)} "
                f"of at most {slots}: this workload's earlier runs measured {pr.cps:.4g} "
                f"cycles/s on it (median of {pr.runs} run(s)), ${upc * 1e9:.4g} per 1e9 cycles "
                f"at this price, the best prior value of the models whose first slice fits the "
                f"${share:.4f} share ({spec.explore_frac:.0%} of the budget over "
                f"{spec.explore_models}+{SPREAD_ROOM_MODELS}); unmeasured in this run, so this "
                "measures it"
            ), True, pred.predict(o), None, None, None,
                spread_share_usd=share, spread_cap_usd=share * spec.explore_models,
                prior_cps=pr.cps, prior_runs=float(pr.runs))
        # The rest by price position (R31), anchored at the floor, over the models no prior
        # names, so the spread discovers one (fix round 1: a prior-named model -- stale, or
        # passed over for a slot -- is not a discovery); only when every model that fits has a
        # prior, over the models not picked yet. With no usable prior this is ``fit`` itself.
        rest = [f for f in fit[1:] if f[0] not in by_prior]
        unnamed = [f for f in rest if f[0] not in priors]
        picks = _spread_picks(fit[:1] + (unnamed or rest), k - len(by_prior))
        lo = picks[0][1].dph_total if picks else 0.0
        hi = picks[-1][1].dph_total if picks else 0.0
        for i, (g, o, _s) in enumerate(picks, start=1):
            if i == 1:
                continue  # the floor, rented above
            s = fits(o)
            if _host_taken(hosts, o) or s is None:
                continue
            if s > share + 1e-12 or committed + s > limit + 1e-12:
                continue
            take(o, s, (
                f"opening spread: offer {o.offer_id} (host {o.machine_id}), the best-priced "
                f"{o.gpu_name} at ${o.dph_total:.3f}/h, model {i} of {len(picks)} spread over "
                f"${lo:.3f}-${hi:.3f}/h (models whose first slice fits the ${share:.4f} share, "
                f"{spec.explore_frac:.0%} of the budget over {spec.explore_models}+"
                f"{SPREAD_ROOM_MODELS}); unmeasured, so this measures it"
            ), True, pred.predict(o), None, None, None,
                spread_share_usd=share, spread_cap_usd=share * spec.explore_models)
        if models:
            # R34, warm start: never open slower than the fixed fleet compared with -- the
            # cheapest model up to open_n machines in all (the floor above counted), as many
            # as half the slots and a quarter of the budget in first slices of its best offer.
            g0, o0 = models[0]
            t0 = plan.term(o0)
            first_usd = unseen_dph(o0.dph_total) * (max(spec.slice_s, t0.window_s)
                                                    + t0.tail_s) / 3600.0
            open_n = min(spec.max_machines // 2,
                         math.floor(WARM_START_FRAC * budget / first_usd + 1e-9))
            have = sum(model_of(r.offer) == g0 for r in rents)
            for o in eligible:
                if len(rents) >= count or have >= open_n:
                    break
                if model_of(o) != g0 or _host_taken(hosts, o):
                    continue
                s = fits(o)
                if s is None:
                    break  # cheapest first: no later offer fits either
                have += 1
                take(o, s, (
                    f"warm start: offer {o.offer_id} (host {o.machine_id}, {o.gpu_name}) at "
                    f"${o.dph_total:.3f}/h, the cheapest model per hour, machine {have} of "
                    f"{open_n} = min({spec.max_machines} slots // 2, {WARM_START_FRAC:.0%} of "
                    f"the budget over its ${first_usd:.4f} first slice) -- what a fixed fleet "
                    "would rent, so a normal rent"
                ), False, pred.predict(o), None, None, None, warm_start_n=float(open_n))
    else:
        proj = plan.projection(spec)
        cands = [
            _Cand(o, p, plan.p_dead(o), plan.boot_usd(o))
            for o in eligible
            if (p := pred.predict(o)).usd_per_cycle is not None and p.cps is not None
        ]
        div = _diversify(spec, state, now, pred, fleet, count)
        by_value, value_proj = _fill(spec, plan, _value_order(cands), count=count,
                                     committed=committed, hosts=hosts, proj=proj,
                                     diversify=div)
        if cands and not _near_end(plan, proj):
            # R30: the money runs out before the slots -> rank by $ per cycle; the slots run out
            # first, headroom left -> rank by speed (each still within the limit).
            short = by_value.money_cut and len(by_value.picks) < count
            regime = "budget-bound" if short else "cap-bound"
        ceiling: dict[str, float] = {}
        if regime == "budget-bound":
            chosen, proj = by_value, value_proj
        else:
            # Task 14, the value ceiling: ranked by speed, an offer is a candidate only within
            # CAP_VALUE_MULT x the planned fleet's $ per cycle (R36 still applies, in the fill).
            # Those the ranking would have rented without it are named in one Skip.
            ref, by_fleet = _value_ref(plan, cands)
            under = [c for c in cands if c.upc <= CAP_VALUE_MULT * ref]
            ceiling = _finite(cap_value_ref_upc=ref, cap_value_mult=CAP_VALUE_MULT)
            free, _ = _fill(spec, plan, _speed_order(cands), count=count, committed=committed,
                            hosts=hosts, proj=proj, diversify=div)
            skipped = [c for c, *_ in free.picks if c.upc > CAP_VALUE_MULT * ref]
            if skipped:
                skip = _ceiling_skip("rent", skipped, ref, by_fleet, "rented:")
            chosen, proj = _fill(spec, plan, _speed_order(under), count=count,
                                 committed=committed, hosts=hosts, proj=proj, diversify=div)
        for c, s, before, after in chosen.picks:
            o, p = c.offer, c.pred
            upc, cps = c.upc, c.cps
            why = (
                f"budget-bound, best predicted value: offer {o.offer_id} (host {o.machine_id}, "
                f"{o.gpu_name}) at ${o.dph_total:.3f}/h, ${upc * 1e9:.4g} per 1e9 cycles at "
                f"{cps:.4g} cycles/s"
                if regime == "budget-bound" else
                f"cap-bound, fastest predicted: offer {o.offer_id} (host {o.machine_id}, "
                f"{o.gpu_name}) at ${o.dph_total:.3f}/h, {cps:.4g} cycles/s at "
                f"${upc * 1e9:.4g} per 1e9 cycles (value ceiling: "
                f"{CAP_VALUE_MULT:g} x ${ceiling.get('cap_value_ref_upc', math.inf) * 1e9:.4g})"
            )
            take(o, s, (
                f"{why} ({p.basis}, n={p.n}; dead launches p={c.p_dead:.2f}); projected total "
                f"${after.total_usd or 0.0:.4f} with it <= ${limit:.4f} (budget less "
                f"{spec.reserve_frac:.0%} reserve); {plan.remaining:.4g} cycles left, "
                + (f"{before.finish_s:.0f}s at the fleet's rate (> 2 x {plan.boot_s:.0f}s "
                   "median boot)" if before.finish_s is not None else "no fleet rate yet")
                + (f"; at most {div.half} of the free slots per model until two models are "
                   "verified (R36)" if div is not None else "")
            ), False, p, before, after, c.boot_usd,
                diversify_half_slots=float(div.half) if div is not None else None, **ceiling)
        added, extra = chosen.added, chosen.extra

        # One model explored at a time: a machine rented to measure a model (explore_usd > 0)
        # that has not measured it yet. The baseline's rent (R33) is not one. A model with a
        # machine in the fleet is being measured already.
        exploring = any(m.explore_usd > 0 and pred.model(model_of(m)) is None for m in fleet)
        in_fleet = {model_of(m) for m in fleet}
        if not exploring and len(rents) < count and not _near_end(plan, proj):
            # Task 15: models with a prior first, best prior value first; then the rest,
            # cheapest per hour first, as before
            for o in _explore_order(eligible, priors):
                if pred.model(model_of(o)) is not None or _host_taken(hosts, o):
                    continue
                if model_of(o) in in_fleet:
                    continue
                s = fits(o)
                if s is None or tally + s > cap + 1e-12:
                    continue
                trial = plan.projection(spec, [*added, Member("explore", 0.0, None, s)], extra)
                ok = (trial.total_usd <= limit if trial.total_usd is not None
                      else committed + s <= limit + 1e-12)
                if not ok:
                    continue
                allowance = (f"exploration slices ${tally + s:.4f} of the ${cap:.4f} allowance "
                             f"({spec.explore_frac:.0%} of the budget)")
                known = priors.get(model_of(o))
                if known is None:
                    take(o, s, (
                        f"exploration of unmeasured model {o.gpu_name}: offer {o.offer_id} "
                        f"(host {o.machine_id}) at ${o.dph_total:.3f}/h, the cheapest unmeasured "
                        f"per hour; {allowance}"
                    ), True, pred.predict(o), proj, trial, None)
                else:
                    take(o, s, (
                        f"exploration of unmeasured model {o.gpu_name} (prior): offer "
                        f"{o.offer_id} (host {o.machine_id}) at ${o.dph_total:.3f}/h, the best "
                        f"prior value of the unmeasured models that fit: this workload's earlier "
                        f"runs measured {known.cps:.4g} cycles/s on it (median of {known.runs} "
                        f"run(s)), ${o.dph_total / 3600.0 / known.cps * 1e9:.4g} per 1e9 cycles at "
                        f"this price; {allowance}"
                    ), True, pred.predict(o), proj, trial, None,
                        prior_cps=known.cps, prior_runs=float(known.runs))
                break  # one at a time

    if not rents and not fleet and pending:
        # Nothing chosen and nothing working: never wait at $0 with work left.
        ranked = sorted(
            ((pred.predict(o), o) for o in eligible),
            key=lambda po: (po[0].usd_per_cycle is None, po[0].usd_per_cycle or 0.0,
                            po[1].dph_total, id_sort_key(po[1].offer_id)),
        )
        for p, o in ranked:
            s = fits(o)
            if s is None:
                continue
            # With nothing measured that fits, it is the cheapest offer: the baseline's choice,
            # a normal rent like the spread's floor (R33).
            what = (f"the best predicted value (${(p.usd_per_cycle or 0) * 1e9:.4g} per 1e9 "
                    f"cycles, {p.basis}, n={p.n})" if p.usd_per_cycle is not None
                    else "the cheapest offer per hour, the baseline's choice")
            take(o, s, (
                f"the fleet is empty and {pending} tasks are pending: offer {o.offer_id} (host "
                f"{o.machine_id}, {o.gpu_name}) at ${o.dph_total:.3f}/h, {what}, whatever the "
                "projection says -- the run works until the budget stops it, never waits at $0"
            ), False, p, None, None, None)
            break
    return rents, regime, [x for x in (guard, skip) if x is not None]


@dataclass
class _Slot:
    """A machine in optimise mode's hand-out simulation: its rate, when it is next free (seconds
    from now), whether it is idle now, and the task it is handed this tick."""

    m: MachineRecord
    cps: float
    free_s: float
    idle: bool
    taken: str | None = None


@dataclass(frozen=True)
class _Held:
    """A pending task the hand-out's simulation leaves for a machine that is not free now (busy,
    or handed a task this tick), predicted to end it ``end_s`` from now: one an idle machine
    lost by the hold margin, or one queued behind the fleet's other tasks."""

    tid: str
    target: str
    end_s: float
    extend_usd: float = 0.0  # what extending ``target`` to end it takes from the headroom


def _hold_margin_s(spec: FleetSpec, task_s: float) -> float:
    """By how much sooner another machine must end a task an idle one would take ``task_s`` on."""
    return max(TAIL_HOLD_MARGIN_FRAC * task_s, 2.0 * spec.tick_s)


def _next_attempt(state: FleetState, tid: str) -> int:
    rec = state.tasks.get(tid)
    return max((a.n for a in rec.attempts), default=0) + 1 if rec is not None else 1


def _hand_out(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    plan: _Plan,
    *,
    idle: Sequence[MachineRecord],
    working: Sequence[MachineRecord],
    pending: Sequence[str],
    life_s: Mapping[str, float],
) -> tuple[list[Assign], list[Release], list[str], list[_Held]]:
    """Optimise mode's hand-out (Task 13): who takes which pending task, which idle machines are
    released, and which backups run. Returns the assigns, the releases, the tasks left pending
    (held ones included: they count for rents) and the ones held for a busy machine.

    An idle machine with no rate at all takes a task first, as in fixed mode (it must be
    measured). Then the pending tasks are handed out in spec order by simulation: each goes to
    the machine predicted to end it first -- an idle one from now, a ``working`` one (busy,
    ready, rated) from its attempt's predicted end -- never to one it failed or was lost on if
    another that lives to end it can take it (a task no such machine lives to end is weighed
    again against every machine once the others are placed, so a machine takes a task it has
    not failed first; a busy machine past its predicted end is never one: its end is
    unknown, and nor is one whose paid life -- ``life_s``: to its deadline less the destroy
    lead, this tick's extend included -- ends before it would end the task, unless the extend
    that would cover it, at its price, fits the projection's *headroom*: ``budget x (1 -
    reserve_frac)`` less the projected total, the figure rents and backups are gated on, less
    what this tick's holds and backups already counted on it; raw unspent budget never counts,
    since the plan needs it. Such a machine must have more than two ticks of paid life left
    beyond its destroy lead, for the extend to land in time. Rents share that headroom: they
    are not told what a hold counted on it, because a task queued behind the fleet's other
    tasks is "held" too, and reserving its extends for it starved mid-run rents -- measured
    over the 40 markets, the median finish went 8415 -> 8580 s, one market 11160 -> 15630
    s). A task whose best
    machine is not idle now is *held* (left pending for it) only when that machine ends it
    sooner than the best idle one by the hold margin; otherwise the idle one takes it. An idle
    machine left without a task is released, naming what the held tasks wait for -- never the
    last ready machine with a rate, and never leaving a held task without a machine to take it.
    With nothing pending, the attempts in flight may be backed up instead (latest-ending
    first, one past its predicted end before all -- beaten only by a machine whose own task
    time is below that attempt's predicted one; one backup per task, ever, within
    ``max_attempts``). Each goes to the machine predicted to end it first by the margin, as a
    task is placed (Task 14): an idle one from now, a busy one from its predicted end. It
    starts only on an idle machine, and not when a busy one would end it sooner than that idle
    one by the hold margin (then it waits, with nothing reserved, and the idle one is released
    saying so); and only when the plan's projected total with the backup's cost -- its task
    time at its price, plus its billing tail -- stays within ``budget x (1 - reserve_frac)``,
    the limit every rent is held to (refused, the next idle machine is weighed)."""
    cycles = {t.task_id: t.cycles for t in spec.tasks}
    tried: dict[str, set[str]] = {}
    for t in state.tasks.values():
        for a in t.attempts:
            if a.outcome in ("failed", "lost"):
                tried.setdefault(a.machine_key, set()).add(t.task_id)
    queue = list(pending)
    assigns: list[Assign] = []
    releases: list[Release] = []

    def plain(m: MachineRecord, tid: str, note: str = "") -> None:
        n = _next_attempt(state, tid)
        # a backup that did not verify, or a preempted attempt, is not counted (_settle)
        limit = _attempt_limit(spec.max_attempts, state.tasks.get(tid))
        assigns.append(Assign(
            m.key, tid, n, reason=f"{m.key} is idle: {tid} attempt {n} of at most {limit}" + note,
        ))
        queue.remove(tid)

    # an idle machine with no rate at all takes a task as before: it must be measured
    slots: dict[str, _Slot] = {}
    for m in idle:
        r = pred.rate_for(m)
        if r is not None:
            slots[m.key] = _Slot(m, r.cps, 0.0, True)
        elif queue:
            plain(m, next((t for t in queue if t not in tried.get(m.key, set())), queue[0]))
        else:
            releases.append(Release(m.key, reason=f"{m.key} is idle and no task is pending"))
    # Each attempt in flight on a busy rated machine, with its predicted end from now. One past
    # its predicted end has an unknown end (its machine is slower than its rate says, by how
    # much nobody knows): ``inf``, with how late it is. A machine running one is no place to
    # hold a task -- the run would wait on a straggler, every idle machine released and no rent
    # able to beat a machine that looks free now -- and it is the first one backed up.
    # (end, overdue, task, n, machine, its predicted task time)
    flights: list[tuple[float, float, str, int, str, float]] = []
    for m in working:
        r = pred.rate_for(m)
        if r is None:
            continue
        rems = [(_secs(a.started_at, now) + cycles.get(tid, 0.0) / r.cps, tid, a.n)
                for tid, a in _attempts_on(state, m.key) if _in_flight(a)]
        flights += [
            (rem, 0.0, tid, n, m.key, cycles.get(tid, 0.0) / r.cps) if rem > 0
            else (math.inf, -rem, tid, n, m.key, cycles.get(tid, 0.0) / r.cps)
            for rem, tid, n in rems
        ]
        if rems and all(rem > 0 for rem, _, _ in rems):
            slots[m.key] = _Slot(m, r.cps, max(rem for rem, _, _ in rems), False)

    # The money a hold or a backup may count on: the projection's headroom under the limit rents
    # are held to (unknown projection: none). Each one granted this tick reserves its share.
    limit = spec.budget_usd * (1.0 - spec.reserve_frac)
    base = plan.projection(spec).total_usd
    headroom = limit - base if base is not None else None
    reserved = 0.0
    ext_s: dict[str, float] = {}  # extension already counted on for a machine this tick

    def short_s(s: _Slot, end: float) -> float:
        """How far ``s``'s paid life (with what this tick already counted on) falls short of
        ``end``; <= 0 when it covers it."""
        return end - life_s.get(s.m.key, math.inf) - ext_s.get(s.m.key, 0.0)

    def extend_usd(s: _Slot, end: float) -> float:
        return max(0.0, short_s(s, end)) * s.m.dph / 3600.0

    # the simulation: each pending task to the machine predicted to end it first. Never to a
    # machine the task failed or was lost on while another that lives to end it can take it:
    # the preference is applied *after* the life filter. A task no untried machine lives to end
    # is weighed again, against every machine, once the others are placed -- so a machine first
    # takes a task it has not failed, as in fixed mode (final review I-A: applied before the
    # life filter, such a task was neither handed out nor held, and the only machine able to
    # run it was released as if nothing were pending).
    held: list[_Held] = []
    passed: list[str] = []  # tasks no untried machine lives to end, weighed again below
    for retry in (False, True):
        for tid in list(passed) if retry else list(queue):
            c = cycles.get(tid, 0.0)
            pool = list(slots.values())
            if not retry:
                pool = [s for s in pool if tid not in tried.get(s.m.key, set())] or pool
            if not pool:
                continue  # no machine with a rate: it waits for one (and counts for rents)

            def fin(s: _Slot, c: float = c) -> float:
                return s.free_s + c / s.cps

            # An idle machine takes the task now. A busy machine (or one taken this tick) whose
            # paid life ends first is not waited for, unless the headroom pays for the extend
            # that covers it -- and it lives long enough for that extend to land: money a
            # release frees reaches it two ticks later at the soonest (the release, then its
            # destroy confirmed), so its paid life must outlast two ticks.
            lives = [
                s for s in pool
                if (s.idle and s.taken is None) or short_s(s, fin(s)) <= 0.0 or (
                    headroom is not None and extend_usd(s, fin(s)) <= headroom - reserved
                    and life_s.get(s.m.key, math.inf) > 2.0 * spec.tick_s)
            ]
            if not lives:
                if not retry:
                    passed.append(tid)
                continue  # it waits for a machine that lives to end it (and counts for rents)
            free = [s for s in lives if s.idle and s.taken is None]
            best = min(lives, key=lambda s: (fin(s), s.m.key))
            take = min(free, key=lambda s: (fin(s), s.m.key)) if free else None
            note = ""
            if take is not None and best is not take:
                margin = _hold_margin_s(spec, c / take.cps)
                if fin(best) <= fin(take) - margin:
                    take = None
                else:
                    note = (f"; {best.m.key} would end it at +{fin(best):.0f}s against its "
                            f"+{fin(take):.0f}s, sooner by less than the {margin:.0f}s hold "
                            "margin")
            if take is not None:
                end = fin(take)
                take.taken, take.free_s = tid, end
                plain(take.m, tid, note)
            else:
                need = extend_usd(best, fin(best))
                if need > 0.0:
                    reserved += need
                    ext_s[best.m.key] = ext_s.get(best.m.key, 0.0) + short_s(best, fin(best))
                held.append(_Held(tid, best.m.key, fin(best), need))
                best.free_s = fin(best)

    left = sorted((s for s in slots.values() if s.idle and s.taken is None),
                  key=lambda s: (-s.cps, s.m.key))
    if held:
        staying = {k for k, s in slots.items() if not s.idle or s.taken is not None}
        for s in left:
            orphan = [h for h in held if h.target not in staying]
            if not staying or orphan:
                # never the last ready machine with a rate, and never a held task left with no
                # machine to take it: it takes that task instead (cannot happen as built, since a
                # task is held only for a machine that stays -- kept explicit)
                h = (orphan or held)[0]
                held.remove(h)
                s.taken = h.tid
                staying.add(s.m.key)
                plain(s.m, h.tid)
                continue
            h = next((x for x in held if x.tid not in tried.get(s.m.key, set())), held[0])
            own = cycles.get(h.tid, 0.0) / s.cps
            margin = _hold_margin_s(spec, own)
            names = ", ".join(
                f"{x.tid} for {x.target} (+{x.end_s:.0f}s"
                + (f"; its extend, ${x.extend_usd:.4f}, counted on the projection's headroom"
                   if x.extend_usd else "") + ")"
                for x in held[:5]
            )
            more = f" and {len(held) - 5} more" if len(held) > 5 else ""
            counted = sum(x.extend_usd for x in held)
            if h.tid in tried.get(s.m.key, set()):
                # every held task failed or was lost on it, and the machine each waits for
                # lives to end it: never back to it while another can take it
                lead = "every pending task is held for another machine"
                why = (f"{h.tid} failed or was lost on {s.m.key}, and {h.target} lives to end "
                       f"it (at +{h.end_s:.0f}s; {s.m.key} would at +{own:.0f}s)")
            else:
                lead = ("every pending task is held for a machine predicted to end it sooner "
                        "by more than the hold margin")
                why = f"{s.m.key} would end {h.tid} at +{own:.0f}s (margin {margin:.0f}s)"
            releases.append(Release(
                s.m.key,
                reason=f"{s.m.key} is idle, and {lead}: {names}{more}; {why}: released",
                numbers=_finite(held_tasks=float(len(held)), held_end_s=h.end_s,
                                own_end_s=own, hold_margin_s=margin,
                                held_extend_usd=counted or None,
                                headroom_usd=headroom if counted else None),
            ))
    elif not queue:
        # Nothing pending: the attempts in flight may be backed up, latest predicted end first
        # (past due first of all, the latest first). Each goes to the machine predicted to end
        # it first, as the hand-out's simulation places a task (Task 14): an idle one from now,
        # a busy one (or one handed a task this tick) from its predicted end. It starts now only
        # on an idle machine, and not when a busy one would end it sooner by the hold margin of
        # the idle one's own time: then nothing starts and nothing is reserved -- the next tick
        # decides again, and the busy one takes it when it is idle. Before Task 14 the fastest
        # idle machine took it at once (Task 13-live: a backup went to a 1660 S 40 s before a
        # faster machine went idle).
        flights.sort(key=lambda x: (-x[0], -x[1], x[2], x[3]))
        used: set[str] = set()  # idle machines that start a backup
        notes: dict[str, list[str]] = {}  # why an idle machine starts none, for its release
        waits: dict[str, dict[str, float]] = {}  # the first backup it gave way to, in figures
        for end, overdue, tid, n0, k, theirs_s in flights:
            rec = state.tasks.get(tid)
            if rec is None or (sum(_in_flight(a) for a in rec.attempts) >= 2
                               or any(a.backup for a in rec.attempts)
                               or _next_attempt(state, tid) > spec.max_attempts):
                continue
            c = cycles.get(tid, 0.0)

            def own_s(s: _Slot, c: float = c) -> float:
                return c / s.cps

            def at(s: _Slot, c: float = c) -> float:
                return s.free_s + c / s.cps

            def beats(s: _Slot, end: float = end, theirs_s: float = theirs_s) -> bool:
                # one past its predicted end is beaten only by a machine faster than its own
                # rate says it is: its end is unknown, its task time is not
                own = own_s(s)
                return (at(s) <= end - _hold_margin_s(spec, own) if math.isfinite(end)
                        else own < theirs_s)

            def cost_of(s: _Slot) -> float:
                # R10: its machine for its task time, and the billing tail it keeps
                return s.m.dph * (own_s(s) + s.m.tail_s(spec.billing_tail_s)) / 3600.0

            def fits(s: _Slot) -> float | None:
                total = plan.projection(spec, extra=reserved + cost_of(s)).total_usd
                return total if total is not None and total <= limit else None

            ok = [s for s in slots.values()
                  if s.m.key != k and tid not in tried.get(s.m.key, set()) and beats(s)]
            idle_now = sorted((s for s in ok if s in left and s.m.key not in used),
                              key=lambda s: (at(s), s.m.key))
            later = [  # busy, or handed a task or a backup this tick
                s for s in ok if (s not in left or s.m.key in used) and (
                    short_s(s, at(s)) <= 0.0 or (
                        headroom is not None and extend_usd(s, at(s)) <= headroom - reserved
                        and life_s.get(s.m.key, math.inf) > 2.0 * spec.tick_s))
                and fits(s) is not None
            ]
            soon = min(later, key=lambda s: (at(s), s.m.key)) if later else None
            for s in idle_now:
                own = own_s(s)
                margin = _hold_margin_s(spec, own)
                if soon is not None and at(soon) <= own - margin:
                    notes.setdefault(s.m.key, []).append(
                        f"; the backup of {tid} waits for {soon.m.key}, predicted to end it at "
                        f"+{at(soon):.0f}s against {s.m.key}'s +{own:.0f}s -- sooner by more "
                        f"than the {margin:.0f}s hold margin")
                    waits.setdefault(s.m.key, _finite(
                        backup_wait_end_s=at(soon), own_end_s=own, hold_margin_s=margin,
                        running_end_s=end, overdue_s=overdue or None))
                    soon.free_s = at(soon)  # it is counted on for this one
                    break
                total = fits(s)
                cost = cost_of(s)
                if total is None:
                    would = plan.projection(spec, extra=reserved + cost).total_usd
                    notes.setdefault(s.m.key, []).append(
                        f"; a backup of {tid} (+${cost:.4f}) would take the projected total to "
                        + (f"${would:.4f}" if would is not None else "an unknown sum")
                        + f", over ${limit:.4f} (budget less {spec.reserve_frac:.0%} reserve)")
                    continue
                used.add(s.m.key)
                s.free_s = own
                reserved += cost
                n = _next_attempt(state, tid)
                theirs = (f"{k} at +{end:.0f}s -- sooner by more than the {margin:.0f}s hold "
                          "margin" if math.isfinite(end) else
                          f"while {k}'s attempt is {overdue:.0f}s past its predicted end (how "
                          "much longer it takes is unknown; its predicted task time is longer)")
                closer = (f"; {soon.m.key} would end it at +{at(soon):.0f}s against its "
                          f"+{own:.0f}s, sooner by less than the {margin:.0f}s hold margin"
                          if soon is not None and at(soon) < own else "")
                assigns.append(Assign(
                    s.m.key, tid, n,
                    reason=(
                        f"backup of {tid} attempt {n0} on {k}: {s.m.key} is idle with no task "
                        f"pending and is predicted to end {tid} at +{own:.0f}s, {theirs}"
                        f"{closer}. Attempt {n} of at most {spec.max_attempts}; the first "
                        f"verified one is kept, the other superseded. It costs ${cost:.4f} with "
                        f"its billing tail: projected total ${total:.4f} <= ${limit:.4f} "
                        f"(budget less {spec.reserve_frac:.0%} reserve)"
                    ),
                    backup=True,
                    numbers=_finite(backup=1.0, backup_end_s=own, running_end_s=end,
                                    hold_margin_s=margin, overdue_s=overdue or None,
                                    backup_usd=cost, projection_with_backup_usd=total,
                                    limit_usd=limit,
                                    closer_end_s=at(soon) if closer and soon else None),
                ))
                break
        # an idle machine that starts no backup is released (as before Task 14); one that gave
        # way to a busy machine says for which backup. Never the last ready machine with a
        # rate: a backup waits only for a busy machine other than the one running the attempt.
        for s in left:
            if s.m.key in used:
                continue
            why = "".join(notes.get(s.m.key, [])[:3])
            releases.append(Release(
                s.m.key, reason=f"{s.m.key} is idle and no task is pending{why}",
                numbers=waits.get(s.m.key, {}),
            ))
    else:
        # Unreachable while an idle rated machine is left: a task is passed over (neither
        # handed out nor held) only when no machine lives to end it, and an idle one always
        # does -- so ``left`` is empty here (final review I-A: before the life filter came
        # first, an idle machine a task had failed on was released here with that task pending).
        for s in left:
            releases.append(Release(s.m.key, reason=f"{s.m.key} is idle and no task is pending"))

    return assigns, releases, queue, held


def _rents_for_held(
    spec: FleetSpec, rents: Sequence[Rent], queue: Sequence[str], held: Sequence[_Held],
    boot_s: float,
) -> list[Rent]:
    """The rents a tick with held tasks needs (Task 13). A held task counts as pending for the
    rent rules, but a rent with a predicted rate is needed only if a machine of that rate,
    ready after the median boot, would take some held task from the machine it waits for by
    the hold rule (each rent claims one, latest-ending first) -- else it would come up idle and
    be released at once, and the task still held would rent again: a rent-release cycle, seen
    in the simulated market (2-3 machines never handed a task in 4 of 40 markets). A rent
    with no predicted rate (exploration, the spread, an empty fleet) and one for a task no
    machine with a rate can take keep their own rules, as before -- but only up to the first
    rent that is not needed: the rents kept are a prefix of ``rents``, and every rent after that
    one is dropped too, one with no predicted rate included, so what each kept one records
    (``committed_usd``: the money committed with it and the ones before it) stays true."""
    if not held:
        return list(rents)
    cycles = {t.task_id: t.cycles for t in spec.tasks}
    free = len(queue) - len(held)
    need = sorted(held, key=lambda h: (-h.end_s, h.tid))
    kept: list[Rent] = []
    for r in rents:
        cps = r.numbers.get("predicted_cps")
        if free > 0 or not cps:  # a task no rated machine can take, or no rate to judge by
            free = max(0, free - 1)
            kept.append(r)
            continue
        h = next((
            h for h in need
            if boot_s + (own := cycles.get(h.tid, 0.0) / cps) + _hold_margin_s(spec, own)
            < h.end_s
        ), None)
        if h is None:
            break  # a prefix: the rents after it go too, unpredicted ones included
        need.remove(h)
        kept.append(r)
    return kept


def decide(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer] | None,
    now: datetime,
    *,
    in_task_rates: Mapping[str, float] | None = None,
    priors: Mapping[str, Prior] | None = None,
    traits: Mapping[str, ProviderTraits] | None = None,
) -> list[Action]:
    """This tick's actions, in a fixed order: StopAll, destroys, releases, extends, assigns, rents,
    and optimise mode's ``Skip`` lines, if any: the per-model price guard's, then the value
    ceiling's (Task 14). Destroys, releases and extends go by machine key (extends with a
    machine running a backup after the rest). In fixed mode assigns go by machine key and rents
    by offer price, then id. In optimise mode assigns come in hand-out order -- machines with
    no rate first, then the pending tasks in spec order (a task no untried machine lives to
    end after the rest), then backups -- and rents in the order their paths chose them: the
    opening spread (its floor, any prior picks, its price picks) and warm start, the rents
    ranked by the binding constraint, exploration, the empty-fleet rent. ``offers=None`` means
    the offers are unreadable: nothing is rented, but nothing that ends a machine is held back.

    ``in_task_rates`` (optimise mode only): machine key -> the in-task rate its latest status
    carried (``MachineStatus.rate_cps``), the provisional rate before its first verified task;
    anything that is not a positive finite number is ignored.

    ``priors`` (optimise mode only, Task 15): model (``model_of``) -> its rate on this workload
    in earlier runs (:func:`lab.fleet.priors.load_priors`). They choose only which unmeasured
    models the opening spread and in-run exploration try first; nothing else reads them.
    ``None`` or empty -- or naming no model on offer -- decides exactly as without them, and
    fixed mode ignores them.

    ``traits``: provider name -> its traits, which price an offer of any provider but Vast
    (its billing tail, boot window and dead-launch prior; see the module docstring). ``None``
    is a Vast-only run: every decision exactly as before; an offer of another provider then
    raises ``ValueError``, since it cannot be priced."""
    tail = spec.billing_tail_s
    terms = _all_terms(spec, traits)
    budget = spec.budget_usd
    lead = _lead_s(spec)  # destroy this far ahead of a deadline, so the box is gone by it
    live = [state.machines[k] for k in sorted(state.machines) if state.machines[k].ended_at is None]
    # A rental whose create outcome is unknown has no instance id: nothing can be sent to it
    # until the label sweep adopts it (adopt_instance), but it holds its slice and its place.
    placed = [m for m in live if m.instance_id is not None]
    committed = state.committed_usd(now, billing_tail_s=tail)
    # Status reads work this tick for some machine: silence is then the machine's, not the store's.
    store_ok = any(
        m.status_read_at is not None and _secs(now, m.status_read_at) < spec.tick_s for m in live
    )

    def task_state(tid: str) -> TaskState:
        rec = state.tasks.get(tid)
        return rec.state if rec is not None else TaskState.pending

    pending = [t.task_id for t in spec.tasks if task_state(t.task_id) is TaskState.pending]

    stopped = state.stopped_reason
    actions: list[Action] = []
    if stopped is None:
        stopped = _stop_reason(spec, state, offers, now, live, pending, committed, terms)
        if stopped is not None:
            actions.append(StopAll(reason=stopped))
    if stopped is not None:
        actions += [
            Destroy(m.key, reason=f"run stopped ({stopped}): destroy every live machine")
            for m in placed
        ]
        return actions

    failed_on = _failed_on(state)
    busy = {m.key: any(_in_flight(a) for _, a in _attempts_on(state, m.key)) for m in placed}
    wrong = {
        a.machine_key: (t.task_id, a.n)
        for t in state.tasks.values()
        for a in t.attempts
        if a.outcome == "wrong"
    }
    destroys: list[Destroy] = []
    releases: list[Release] = []
    extends: list[Extend] = []
    idle: list[MachineRecord] = []
    working: list[MachineRecord] = []  # busy, ready and heard from: optimise mode's hand-out
    life_s: dict[str, float] = {}  # their paid life from now, this tick's extend included
    # A machine running a backup (optimise mode) is extended after every other one, in the same
    # running total: a backup never takes the extend money of an attempt the run depends on.
    # (Only while another attempt of its task is in flight: once the first has ended without
    # verifying, the backup is the attempt the run depends on.)
    backing = {
        m.key for m in placed
        if any(
            _in_flight(a) and a.backup and any(
                _in_flight(b) and b.machine_key != m.key for b in state.tasks[tid].attempts)
            for tid, a in _attempts_on(state, m.key)
        )
    }
    for m in sorted(placed, key=lambda m: m.key in backing):  # stable: by key otherwise
        k = m.key
        age = _secs(now, m.rented_at)
        quiet = _secs(now, m.heard_at) if m.heard_at is not None else 0.0
        silent = m.ready_at is not None and quiet > spec.lease_s
        if k in wrong:
            tid, n = wrong[k]
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k} returned a wrong result for {tid} attempt {n}: destroy it"
                    + (f" and never rent host {m.host_id} again" if m.host_id is not None
                       else "")
                ),
                strike=m.destroy_outcome is None,
            ))
            continue
        if m.phase is MachinePhase.releasing:
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k} is ending ({m.end_reason or 'release requested'}) but is not confirmed "
                    "gone (still listed, or the listing is unreadable): destroy by id"
                ),
            ))
            continue
        if m.provider in GPU_MISMATCH_ENDS and gpu_mismatch(m):
            destroys.append(Destroy(
                k,
                reason=(
                    f"GPU mismatch: {k} was rented as {m.gpu_name} but its worker reports "
                    f"{m.gpu_reported}, and on {provider_title(m.provider)} the platform picks "
                    "the card: destroy it before it is given work"
                ),
            ))
            continue
        booted_for = age - m.loop_gap_s  # a loop gap postpones this by a few ticks at most
        never_ready = m.ready_at is None
        deadline = slice_deadline(m, tail)
        # Its boot allowance and window: its own when its provider's are not the spec's.
        allowance = m.allowance_s(spec.boot_allowance_s)
        window = _machine_window_s(m, spec)
        # A box not yet ready lives at most to the end of its boot window, wall time from its
        # rental (no loop gap moves it). At its allowance, one whose slice ends inside the window
        # cannot wait for another tick -- on a slow loop the next comes after the window -- so it
        # is judged now.
        boot_limit = m.rented_at + timedelta(seconds=window)
        closing = age >= allowance and deadline <= boot_limit
        if never_ready and (booted_for >= allowance or closing):
            destroys.append(Destroy(
                k,
                reason=(
                    f"dead launch: {k} sent no ready status within the {allowance}s "
                    f"boot allowance ({age:.0f}s since rental, {booted_for:.0f}s on its boot "
                    "clock)"
                ),
                strike=True,
            ))
            continue
        if silent and store_ok:
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k} is silent: its status has not changed (no new heartbeat) for "
                    f"{quiet:.0f}s (> the {spec.lease_s}s lease) while other status reads work "
                    "-- its worker is dead or stuck"
                ),
                strike=m.destroy_outcome is None,
            ))
            continue
        if m.consecutive_task_failures >= HOST_FAILURE_LIMIT:
            streak = _host_streak(state, k, failed_on)
            releases.append(Release(
                k,
                reason=(
                    f"{k} failed or lost {len(streak)} different tasks in a row "
                    f"({', '.join(streak)}) that did not fail elsewhere: the host's fault"
                ),
                strike=True,
            ))
            continue
        remaining = _secs(deadline, now)
        # A box that was ready and went back to booting (its worker restarted) is never a dead
        # launch; not extending it is what bounds a restart loop. A silent one while no status
        # is readable anywhere (a store outage, or its worker is dead) is neither destroyed for
        # it nor fed: its slice ends it. One never ready is extended only to its boot window's end.
        rebooting = m.ready_at is not None and m.phase is MachinePhase.booting
        stalled = rebooting or silent
        why = (
            "no work is left for it" if not (busy[k] or pending)
            else (
                f"it has sent no ready status ({booted_for:.0f}s of its "
                f"{allowance}s boot allowance) and is extended only to the end of its "
                f"boot window, {window}s after rental, as the budget allows "
                f"(${budget - committed:.4f} uncommitted)"
            ) if never_ready
            else "its worker went back to booting after being ready" if rebooting
            else f"no new heartbeat for {quiet:.0f}s and no machine's status is readable"
            if silent
            else f"the budget cannot extend it (${budget - committed:.4f} uncommitted)"
        )
        if (busy[k] or pending) and not stalled and remaining < spec.slice_s / 2:
            if never_ready:
                # Straight to its boot window's end and never past it: the slice whose deadline
                # is that end, at the price it bills (computed whole, so rounding can't overshoot).
                window_usd = m.dph * (window + m.tail_s(tail)) / 3600.0
                add = min(max(0.0, window_usd - m.slice_usd), budget - committed)
                # A billed price a little over the offer leaves it short of its window by less
                # than a tick's worth: a second's worth is enough to be worth topping up.
                min_add = m.dph * 1.0 / 3600.0
            else:
                add = min(m.dph * spec.slice_s / 3600.0, budget - committed)
                min_add = m.dph * spec.tick_s / 3600.0
            extended = _deadline(m.rented_at, m.slice_usd + add, m.dph, m.tail_s(tail))
            if add >= min_add and _secs(extended, now) < lead:
                # Even the most the budget allows leaves it past due or inside the destroy lead (a
                # billed price learned late, a spent budget): it is destroyed either way, so no
                # money is reserved for it.
                left = _secs(extended, now)
                why = (
                    f"+${add:.4f} would still leave it {-left:.0f}s past due" if left < 0
                    else f"+${add:.4f} would leave only {left:.0f}s to its new deadline, inside "
                    f"the {lead}s destroy lead"
                )
            elif add >= min_add:
                committed += add
                deadline = extended
                extends.append(Extend(
                    k,
                    add_usd=add,
                    reason=(
                        f"{k} has {remaining:.0f}s of slice left (< {spec.slice_s / 2:.0f}s) and "
                        f"work to do: +${add:.4f} = {add / m.dph * 3600:.0f}s at "
                        f"${m.dph:.3f}/h; committed ${committed:.4f} of ${budget:.2f}"
                        + (" (not ready yet: to the end of its boot window at most)"
                           if never_ready else "")
                    ),
                ))
                remaining = _secs(deadline, now)
        if remaining < lead:
            # Never ready and at its boot allowance in wall time (its window could not be
            # covered in full): a dead launch. One the budget cut short before its allowance is
            # not proven dead and is not struck. (Wall age at the allowance implies its boot
            # clock is within a destroy lead of it, since a gap holds that clock at most
            # BOOT_GAP_GRACE_TICKS <= DESTROY_LEAD_TICKS short.)
            dead = never_ready and age >= allowance
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k}'s slice runs out in {remaining:.0f}s at ${m.dph:.3f}/h and is not "
                    f"extended: {why}"
                    + ("; a dead launch" if dead else "")
                    + (f": never rent host {m.host_id} again"
                       if dead and m.host_id is not None else "")
                ),
                strike=dead,
            ))
            continue
        # Not one a listing just left out either: its host may be gone (two misses end it).
        if m.phase is MachinePhase.idle and not busy[k] and not stalled and not m.unlisted_reads:
            idle.append(m)
        elif busy[k] and not stalled and not m.unlisted_reads and m.ready_at is not None:
            working.append(m)
        life_s[k] = remaining - lead

    optimize = spec.mode is FleetMode.optimize
    pred: Predictor | None = None
    plan: _Plan | None = None
    skips: list[Skip] = []  # the tick's lines for what the price guards kept out
    if optimize:
        pred = Predictor.from_state(state, now, in_task_rates=in_task_rates or {})
        out = {d.machine_key for d in destroys} | {r.machine_key for r in releases}
        plan = _plan(
            spec, state, now, pred,
            fleet=[m for m in live if m.key not in out and m.phase is not MachinePhase.releasing],
            leaving=[m for m in live if m.key in out or m.phase is MachinePhase.releasing],
            terms=terms,
        )
        value_out, plan = _value_releases(spec, state, now, pred, plan, {m.key for m in idle})
        if not value_out and offers is not None and not out and not any(
            m.phase is MachinePhase.releasing for m in live
        ):
            swap, plan, skips = _upgrade(
                spec, state, now, pred, plan, live=live,
                fleet=[m for m in live if m.phase is not MachinePhase.releasing],
                idle={m.key for m in idle}, pending=len(pending), offers=offers,
            )
            value_out += [swap] if swap is not None else []
        dropped = {r.machine_key for r in value_out}
        # A machine released for value (or an upgrade) needs no more slice: its extend is
        # taken back.
        committed -= sum(e.add_usd for e in extends if e.machine_key in dropped)
        extends = [e for e in extends if e.machine_key not in dropped]
        releases += value_out
        speed = {m.key: (r.cps if (r := pred.rate_for(m)) is not None else 0.0) for m in idle}
        idle = sorted((m for m in idle if m.key not in dropped),
                      key=lambda m: (-speed[m.key], m.key))

    queue = list(pending)
    assigns: list[Assign] = []
    if optimize and pred is not None and plan is not None:
        # By predicted end, holding the tail's tasks for faster machines and backing up the
        # last ones (_hand_out). A machine it releases needs no more slice: its extend is
        # taken back, as for a value release.
        members = {x.key for x in plan.members}
        assigns, freed, queue, held = _hand_out(
            spec, state, now, pred, plan, idle=idle, pending=queue,
            working=[m for m in working if m.key in members], life_s=life_s,
        )
        gone = {r.machine_key for r in freed}
        committed -= sum(e.add_usd for e in extends if e.machine_key in gone)
        extends = [e for e in extends if e.machine_key not in gone]
        releases += freed
    else:
        # Hand out: each idle machine takes the first pending task (spec order) that has not
        # already failed on it, else the first pending task. Never a busy machine: a newer
        # assignment naming another task kills the running one.
        for m in idle:
            if not queue:
                releases.append(Release(m.key, reason=f"{m.key} is idle and no task is pending"))
                continue
            tried_here = {
                tid for tid, a in _attempts_on(state, m.key) if a.outcome in ("failed", "lost")
            }
            tid = next((t for t in queue if t not in tried_here), queue[0])
            queue.remove(tid)
            rec = state.tasks.get(tid)
            n = max((a.n for a in rec.attempts), default=0) + 1 if rec is not None else 1
            assigns.append(Assign(
                m.key, tid, n,
                reason=(f"{m.key} is idle: {tid} attempt {n} of at most "
                        f"{_attempt_limit(spec.max_attempts, rec)}"),
            ))
        held = []

    rents: list[Rent] = []
    regime: str | None = None
    if offers is not None and queue:
        ending = {d.machine_key for d in destroys} | {r.machine_key for r in releases}
        fleet = [m for m in live if m.key not in ending and m.phase is not MachinePhase.releasing]
        booting = [m for m in fleet if m.ready_at is None]
        if optimize and pred is not None and plan is not None:
            # Rents share the projection's headroom with what this tick's holds counted on it
            # (_hand_out): passing that to the rent plan starved mid-run rents (see _hand_out).
            # (never both this and an upgrade's: an upgrade is weighed only at the cap, where
            # there is no slot to rent into)
            rents, regime, rent_skips = _optimize_rentals(
                spec, state, offers, pred=pred, plan=plan, fleet=fleet,
                count=min(len(queue) - len(booting), spec.max_machines - len(live)),
                uncommitted=budget - committed, pending=len(queue), now=now,
                priors=_usable_priors(priors),
            )
            skips += rent_skips
        else:
            target = spec.machines if spec.machines is not None else 1
            # A fixed fleet's size is --machines; max_machines (optimise mode's ceiling, default
            # 20) only ever adds headroom above it for replacements while a destroy is
            # unconfirmed, never holds the fleet below it: run 20261221-172815-265d20 asked for
            # 30 and held 20 for good.
            count = min(
                target - len(fleet),
                len(queue) - len(booting),
                max(spec.max_machines, target) - len(live),
            )
            rents = choose_rentals(
                spec, state, offers, now, count=count, uncommitted=budget - committed,
                traits=traits,
            )

    if optimize and plan is not None:
        # Every optimise Rent and Release says which regime it was decided in (R30); the
        # value and upgrade releases carry their own.
        code = REGIME_CODE[regime or _headroom_regime(spec, plan)]
        rents = _rents_for_held(spec, rents, queue, held, plan.boot_s)
        rents = [r if "regime_code" in r.numbers
                 else replace(r, numbers={**r.numbers, "regime_code": code}) for r in rents]
        releases = [r if "regime_code" in r.numbers
                    else replace(r, numbers={**r.numbers, "regime_code": code}) for r in releases]

    destroys.sort(key=lambda a: a.machine_key)
    releases.sort(key=lambda a: a.machine_key)
    # one line a tick per guard (an upgrade is weighed only at the cap, where no rent is, so
    # the two paths never both build the eligible list today -- this keeps it so)
    skips = [x for i, x in enumerate(skips)
             if not any(_same_guard(x, y) for y in skips[:i])]
    return [*actions, *destroys, *releases, *extends, *assigns, *rents, *skips]


def _same_guard(a: Skip, b: Skip) -> bool:
    return ("model_price_skipped" in a.numbers) == ("model_price_skipped" in b.numbers)


# -- applying what was done ----------------------------------------------------------------------


def apply_action(
    spec: FleetSpec,
    state: FleetState,
    action: Action,
    now: datetime,
    *,
    instance_id: Id | None = None,
    rent_unknown: bool = False,
    offer_refused: bool | None = None,
    destroy_outcome: Literal["confirmed", "failed", "unknown"] | None = None,
    traits: Mapping[str, ProviderTraits] | None = None,
) -> FleetState:
    """Record that the loop carried out ``action`` at ``now``.

    ``Rent``: the machine takes key ``m<NN>`` from ``next_machine_index`` (the suffix of its
    label), which advances either way. With ``instance_id`` it is a booting machine. Without
    one, ``rent_unknown=True`` means the create call's outcome is unknown (timed out, raised, an
    unreadable reply): an instance may exist and bill, so the machine is recorded with no id,
    its slice committed and its deadline at the offer price, until :func:`adopt_instance` or two
    listings resolve it. Without either, the provider definitively created nothing: no machine
    is recorded, and -- when ``offer_refused`` (the provider refused the offer itself: the loop
    passes ``RentResult.offer_refused``; on Vast an HTTP 4xx other than 429) -- the offer joins
    ``refused_offer_ids`` (in ``id_sort_key`` order), never chosen again in this run. A rate
    limit, or a refusal with no status, leaves it eligible (fail open: one more try at worst).
    ``offer_refused`` has no default: such a Rent without it raises ``ValueError``, so a caller
    that forgets it can neither strike an offer by accident nor fail open by accident (final
    review). A recorded machine takes its offer's ``provider`` and host (``host_id``) and, off
    Vast, its provider's billing tail and boot allowance from ``traits`` (a Vast record is the
    same with or without them); its deadline is its slice less that tail. A machine on a
    provider ``traits`` does not name cannot be priced: ``ValueError``.
    ``Destroy``: ``destroy_outcome`` is the API's verdict (missing reads as
    ``unknown``); the machine is *not* ended by it, only by later listings without it.
    """
    tail = spec.billing_tail_s
    if isinstance(action, Skip):
        return state  # nothing was done
    if isinstance(action, StopAll):
        return state.model_copy(update={"stopped_reason": state.stopped_reason or action.reason})
    if isinstance(action, Rent):
        index = state.next_machine_index
        st = state.model_copy(update={"next_machine_index": index + 1})
        if instance_id is None and not rent_unknown:
            if offer_refused is None:
                raise ValueError(
                    "a Rent that created nothing needs offer_refused: did Vast refuse the offer "
                    "itself (RentResult.offer_refused)?")
            if not offer_refused:
                return st
            refused = sorted({*st.refused_offer_ids, action.offer.offer_id}, key=id_sort_key)
            return st.model_copy(update={"refused_offer_ids": refused})
        key = f"m{index:02d}"
        if key in st.machines:
            raise ValueError(f"machine key {key} already in use")
        o = action.offer
        term = _term(_all_terms(spec, traits), o.provider)
        own = o.provider != "vast"  # Vast's terms are the spec's: its record names none
        m = MachineRecord(
            key=key, provider=o.provider, instance_id=instance_id, offer_id=o.offer_id,
            host_id=o.machine_id,
            gpu_name=o.gpu_name, offer_dph=o.dph_total, rented_at=now,
            interruptible=o.bid_dph is not None,
            slice_usd=action.slice_usd, explore_usd=action.slice_usd if action.explore else 0.0,
            deadline_at=_deadline(now, action.slice_usd, unseen_dph(o.dph_total), term.tail_s),
            billing_tail_s=term.tail_s if own else None,
            boot_allowance_s=term.allowance_s if own else None,
            phase=MachinePhase.booting if instance_id is not None else MachinePhase.requested,
        )
        return st.model_copy(update={"machines": {**st.machines, key: m}})

    m = state.machines[action.machine_key]
    if isinstance(action, Assign):
        task = state.tasks.get(action.task_id) or TaskRecord(
            task_id=action.task_id, state=TaskState.pending
        )
        if any(a.n == action.attempt for a in task.attempts):
            raise ValueError(f"{action.task_id} attempt {action.attempt} already exists")
        attempt = Attempt(
            n=action.attempt, machine_key=m.key, started_at=now, outcome="running",
            backup=action.backup,
        )
        task = task.model_copy(
            update={"state": TaskState.assigned, "attempts": [*task.attempts, attempt]}
        )
        m = m.model_copy(update={"phase": MachinePhase.running})
        return state.model_copy(update={
            "tasks": {**state.tasks, task.task_id: task},
            "machines": {**state.machines, m.key: m},
        })
    if m.ended_at is not None:
        return state  # already gone: nothing to extend or end
    if isinstance(action, Extend):
        m = m.model_copy(update={"slice_usd": m.slice_usd + action.add_usd})
        m = m.model_copy(update={"deadline_at": slice_deadline(m, tail)})
        if m.overran_at is not None and m.deadline_at > now:
            # Within its slice again (a late billed price had put it past its deadline): its
            # watchdog is judged afresh at the new deadline.
            m = m.model_copy(update={"overran_at": None})
    elif isinstance(action, Release):
        m = m.model_copy(update={
            "phase": MachinePhase.releasing, "end_reason": m.end_reason or action.reason,
        })
    else:  # Destroy
        m = m.model_copy(update={
            "phase": MachinePhase.releasing,
            "end_reason": m.end_reason or action.reason,
            "destroy_outcome": destroy_outcome or "unknown",
        })
    return state.model_copy(update={"machines": {**state.machines, m.key: m}})


def adopt_instance(
    spec: FleetSpec, state: FleetState, machine_key: str, instance_id: Id, now: datetime
) -> FleetState:
    """The loop's label sweep found ``instance_id`` carrying ``machine_key``'s label: the
    instance an unknown-outcome create (``apply_action(..., rent_unknown=True)``) made.

    A machine still waiting is given its id and boots on as usual. One already released (two
    listings showed nothing it could be) is live again, with its slice committed again, and is
    destroyed: the money it held was freed and may be spent, so it is not put to work. Adopting
    the id a machine already has changes nothing; any other id on a machine that has one is
    refused -- two instances under one label is the sweep's finding to report, not to merge.
    """
    m = state.machines[machine_key]
    if m.instance_id == instance_id:
        return state
    if m.instance_id is not None:
        raise ValueError(
            f"{machine_key} already has instance {m.instance_id}; refusing to adopt {instance_id}"
        )
    if any(o.instance_id == instance_id for o in state.machines.values()):
        raise ValueError(f"instance {instance_id} already belongs to another machine")
    m = m.model_copy(update={"instance_id": instance_id, "unlisted_reads": 0})
    if m.ended_at is not None:
        _revive(m, "adopted after its unknown create was taken for never made")
    else:
        m.phase = MachinePhase.booting if m.phase is MachinePhase.requested else m.phase
    m.deadline_at = slice_deadline(m, spec.billing_tail_s)
    return state.model_copy(update={"machines": {**state.machines, machine_key: m}})
