"""Dollars per cycle: what this run's machines measured, what an offer is predicted to cost per
cycle, and what finishing the remaining work is projected to cost.

Pure: no IO and no clock (``now`` is passed in). :mod:`lab.fleet.decide` uses it in optimise
mode; every figure it produces is meant to be quoted in the decision log, so each is one simple
formula.

**A machine's rate** (:func:`machine_rate_cps`) is *measured* once it has a verified task: its
verified cycles over the seconds from ``ready_at`` to the end of its latest verified attempt --
per-task start-up, hand-out waits and failed attempts in between included, boot excluded.
Before that, the worker's in-task rate (``MachineStatus.rate_cps``: the cycles metric between
its first and latest points within the running task) is *provisional*: it leaves out start-up,
so it reads high, and is planned with at :data:`PROVISIONAL_DISCOUNT` x its value (ruling R35)
-- in ranking and in the projection alike -- until the first verified task replaces it.

**A model** is a (provider, card) pair (:func:`model_of`): the card alone on Vast, as every
state and memo so far keys it, and provider-prefixed elsewhere, so a card's rate on one provider
is never taken for a measurement on another.

**A model's rate** is the median over its machines (ended ones included) of the measured rates;
the provisional ones only while none is measured. An offer's predicted $ per cycle is *its own*
hourly price over that rate. A model no machine of this run has measured predicts nothing
(``unmeasured``): Vast's DLPerf and the modmult kernel race measure other work, so they are not
used as priors -- the run explores instead (``lab.fleet.decide``'s opening spread and allowance).
This workload's own earlier runs (:mod:`lab.fleet.priors`) are a measurement of the same work,
but they too stay out of every prediction here: ``lab.fleet.decide`` uses them only to choose
which unmeasured models to try first.

**The projection** (:func:`project`) of finishing the remaining ``W`` cycles with machines at
prices ``p_i`` ($/s) and rates ``r_i``: each does its share ``W r_i / R`` (``R = sum r_i``) at
its forward $ per cycle ``p_i / r_i``, so the work costs ``W P / R`` and ends in ``W / R``
seconds. Forward, not :func:`machine_usd_per_cycle`: that one counts the whole rental, boot
included, which is already in ``spent`` -- using it for the future would count boot twice. A
machine with no rate (an unmeasured model) does no work in the plan and is taken to spend
everything it holds. Every rated machine pays the billing tail when it ends.

**Dead launches** (:func:`dead_launch_rates`, ruling R32): a model's dead-launch rate in this
run is its launches that never sent a ready status within the boot allowance (each machine's
own, when its provider's is not the spec's) over its launches that resolved either way,
smoothed toward a prior with weight :data:`DEAD_PRIOR_WEIGHT`: :data:`DEAD_PRIOR` (the measured
Vast rate: 240 of 571 launches, 2026-09) on Vast, the provider's own (its traits) elsewhere.
``lab.fleet.decide`` prices an
addition at its median boot plus ``p / (1 - p)`` dead launches, each billing its whole boot
window: the expected boot spend per machine that comes up.
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from lab.fleet.model import FleetState, MachinePhase, MachineRecord
from lab.fleet.providers import PROVIDER_NAMES
from lab.fleet.providers.base import Offer, model_key

Basis = Literal["measured", "provisional", "unmeasured"]
#: ``Decision.numbers`` carries floats only: the basis travels as this code.
BASIS_CODE: dict[str, float] = {"unmeasured": 0.0, "provisional": 1.0, "measured": 2.0}
#: A boot time to plan with before any machine of the run has been ready (cold boots measure
#: ~300 s, warm ~40 s).
DEFAULT_BOOT_S = 300.0
#: The dead-launch rate a model is assumed to have before this run launches any (CLAUDE.md:
#: 571 Vast launches in the 2026-09 campaign, 240 dead), and how many launches it weighs.
DEAD_PRIOR = 0.42
DEAD_PRIOR_WEIGHT = 2.0
#: A provisional (in-task, unverified) rate is planned at this fraction of what it reads (R35):
#: it leaves out per-task start-up, so it reads high until a verified task measures the rest.
PROVISIONAL_DISCOUNT = 0.8


#: The providers whose models are keyed with their name in front (Vast's are the card alone).
_PREFIXED = frozenset(p for p in PROVIDER_NAMES if p != "vast")


def gpu_key(name: str) -> str:
    """``RTX_4090``, ``RTX 4090`` and ``RTX_4090:1`` name the same model. A model key of
    another provider (``salad:RTX 4090``, :func:`model_of`) keeps its prefix, so keying a key
    again changes nothing."""
    head, sep, rest = name.partition(":")
    if sep and head.strip().lower() in _PREFIXED:
        return f"{head.strip().lower()}:{gpu_key(rest)}"
    return re.sub(r"[\s_]+", "_", name.split(":", 1)[0].strip().lower())


def model_of(x: Offer | MachineRecord) -> str:
    """The model an offer or machine is tracked under -- in rates, dead launches, price
    references and priors: :func:`gpu_key` of its provider's
    :func:`~lab.fleet.providers.base.model_key` (``rtx_4090`` on Vast, ``salad:rtx_4090``)."""
    return gpu_key(model_key(x.provider, x.gpu_name))


def _rate(v: object) -> float | None:
    """A usable rate: a positive finite number, else nothing (a misread status is no rate)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and f > 0 else None


def machine_rate_cps(m: MachineRecord, state: FleetState, now: datetime) -> float | None:
    """Verified cycles over the productive seconds since ``m`` was ready: from ``ready_at`` to
    the end of its latest verified attempt (results after ``now`` are not counted), less the
    time it spent on attempts another machine verified first (``superseded``: their cycles are
    no one's, and the time is no measure of its speed -- the slower of a task's two attempts
    would otherwise read slower still for having lost). The cost: when the attempt lost
    because its machine had slowed down, that slowdown is left out of the rate with it, so a
    straggler can read as fast as it was before. ``None`` before it was ready or has a
    verified task."""
    if m.ready_at is None:
        return None
    cycles = 0.0
    last: datetime | None = None
    lost: list[tuple[datetime, datetime]] = []
    for t in state.tasks.values():
        for a in t.attempts:
            if a.machine_key != m.key or a.ended_at is None:
                continue
            if a.outcome == "superseded":
                lost.append((a.started_at, a.ended_at))
                continue
            if a.outcome != "ok" or a.ended_at > now or not a.cycles:
                continue
            cycles += a.cycles
            last = a.ended_at if last is None else max(last, a.ended_at)
    if last is None or cycles <= 0:
        return None
    seconds = (last - m.ready_at).total_seconds()
    for start, end in lost:  # only the part inside the span measured
        seconds -= max(0.0, (min(end, last) - max(start, m.ready_at)).total_seconds())
    return cycles / seconds if seconds > 0 else None


def machine_usd_per_cycle(
    m: MachineRecord, now: datetime, *, billing_tail_s: float
) -> float | None:
    """What ``m`` has cost per verified cycle: its whole rental (boot, start-ups, idle time and,
    once ended, the billing tail) at the billed price, over ``m.cycles_verified``. ``None``
    before it has verified any. This is the realised value of a machine; plans use the forward
    figure (price over rate), see the module docstring."""
    if m.cycles_verified <= 0:
        return None
    return m.spent_usd(now, billing_tail_s=billing_tail_s) / m.cycles_verified


def median_boot_s(state: FleetState, now: datetime) -> float:
    """The boot time to plan with: the median seconds from rental to the first ready status.

    Over the machines that were ready (finished boots; :data:`DEFAULT_BOOT_S` before any was)
    *and* the machines still booting whose boot has already lasted longer than that median. A
    placed machine (one with an instance id) not ready, not ended and not on its way out has
    booted for at least its age at ``now`` -- a right-censored boot, a lower bound -- and it
    joins the sample at that age. One younger than the finished-only median says nothing new
    (it may yet be quick) and is left out, so the estimate never drops below what finished
    boots read. Task 14: at Task 13-live run 2's 06:18:16 rents the finished boots read 90 s
    while five machines had been booting for 8-14 min; two of them then took 1,140 s and 630 s
    and came up after the queue had emptied. ``now`` is the tick's one ``now``. A machine
    destroyed before it was ready (a dead launch) is not a boot: it is priced as a dead launch
    (:func:`dead_launch_rates`).

    A machine first seen ready after a loop gap (``MachineRecord.boot_at_least_s``) came up at
    an unknown moment while the loop was away: it is not a finished boot -- its ``ready_at``
    is late by up to the gap, which read as a boot that long (final review) -- but a censored
    one at its lower bound, treated as a machine still booting is."""
    finished = [
        (m.ready_at - m.rented_at).total_seconds()
        for m in state.machines.values()
        if m.ready_at is not None and m.boot_at_least_s is None
    ]
    base = float(statistics.median(finished)) if finished else DEFAULT_BOOT_S
    censored = [
        age for m in state.machines.values()
        if m.instance_id is not None and m.ready_at is None and m.ended_at is None
        and m.phase is not MachinePhase.releasing
        and (age := (now - m.rented_at).total_seconds()) > base
    ] + [
        m.boot_at_least_s for m in state.machines.values()
        if m.ready_at is not None and m.boot_at_least_s is not None
        and m.boot_at_least_s > base
    ]
    if not censored:
        return base
    return max(base, float(statistics.median([*finished, *censored])))


@dataclass(frozen=True)
class DeadRate:
    """A model's launches in this run that resolved (``launches``: ready, or dead) and how many
    were dead, with the smoothed rate ``p`` (see the module docstring)."""

    dead: int
    launches: int

    @property
    def p(self) -> float:
        """The rate smoothed toward :data:`DEAD_PRIOR`, Vast's."""
        return self.smoothed(DEAD_PRIOR)

    def smoothed(self, prior: float) -> float:
        """The rate smoothed toward ``prior`` with weight :data:`DEAD_PRIOR_WEIGHT`."""
        return (self.dead + DEAD_PRIOR_WEIGHT * prior) / (self.launches + DEAD_PRIOR_WEIGHT)


def dead_launch_rates(
    state: FleetState, now: datetime, *, boot_allowance_s: float
) -> dict[str, DeadRate]:
    """Per model (:func:`model_of`): launches that resolved and how many were dead. A placed
    machine (one with an instance id) that was ever ready is a live launch; one never ready that
    lived to its boot allowance (ended or not) is a dead one -- what ``decide`` strikes. One
    still booting, or ended before its allowance (the run or the budget ended it), is neither.
    ``boot_allowance_s`` is the spec's; a machine that carries its own is judged by that."""
    counts: dict[str, list[int]] = {}
    for key in sorted(state.machines):
        m = state.machines[key]
        if m.instance_id is None:
            continue
        if m.ready_at is not None:
            dead = 0
        elif ((m.ended_at or now) - m.rented_at).total_seconds() >= m.allowance_s(
                boot_allowance_s):
            dead = 1
        else:
            continue
        c = counts.setdefault(model_of(m), [0, 0])
        c[0] += dead
        c[1] += 1
    return {k: DeadRate(d, n) for k, (d, n) in counts.items()}


def p_dead(rates: Mapping[str, DeadRate], model: str, *, prior: float = DEAD_PRIOR) -> float:
    """``model``'s (:func:`model_of`) dead-launch rate smoothed toward ``prior`` -- Vast's
    :data:`DEAD_PRIOR`, or another provider's own; ``prior`` itself for a model with none."""
    return rates.get(gpu_key(model), DeadRate(0, 0)).smoothed(prior)


@dataclass(frozen=True)
class Prediction:
    usd_per_cycle: float | None
    cps: float | None
    basis: Basis
    n: int


@dataclass(frozen=True)
class Rate:
    """A rate (cycles/s), what it rests on, and how many machines it is the median of."""

    cps: float
    basis: Basis
    n: int = 1


class Predictor:
    """Per-model rates from this run's machines, at one moment (see the module docstring)."""

    def __init__(self, machines: Mapping[str, Rate], models: Mapping[str, Rate]) -> None:
        self._machines = dict(machines)
        self._models = dict(models)

    @classmethod
    def from_state(
        cls, state: FleetState, now: datetime, *, in_task_rates: Mapping[str, float]
    ) -> Predictor:
        """``in_task_rates`` maps machine key to the in-task rate its latest status carried;
        keys of no machine of ``state`` and values that are not a positive finite number are
        ignored. A machine without a verified task is rated at :data:`PROVISIONAL_DISCOUNT` x
        its in-task rate (R35), and so is its model while none of its machines is measured."""
        machines: dict[str, Rate] = {}
        for key in sorted(state.machines):
            m = state.machines[key]
            measured = machine_rate_cps(m, state, now)
            if measured is not None:
                machines[key] = Rate(measured, "measured")
                continue
            provisional = _rate(in_task_rates.get(key))
            if provisional is not None:
                machines[key] = Rate(provisional * PROVISIONAL_DISCOUNT, "provisional")
        by_model: dict[str, dict[str, list[float]]] = {}
        for key, r in machines.items():
            model = model_of(state.machines[key])
            by_model.setdefault(model, {}).setdefault(r.basis, []).append(r.cps)
        models: dict[str, Rate] = {}
        for model, rates in by_model.items():
            basis: Basis = "measured" if "measured" in rates else "provisional"
            xs = rates[basis]
            models[model] = Rate(float(statistics.median(xs)), basis, len(xs))
        return cls(machines, models)

    def measured_models(self) -> int:
        """How many models have a verified rate (``measured``) in this run."""
        return sum(r.basis == "measured" for r in self._models.values())

    def model(self, model: str) -> Rate | None:
        """The model's (:func:`model_of`; a bare card name is Vast's) rate, or ``None`` when no
        machine of it has measured anything."""
        return self._models.get(gpu_key(model))

    def own(self, m: MachineRecord) -> Rate | None:
        """``m``'s own rate (measured, else provisional), ``None`` without one of its own."""
        return self._machines.get(m.key)

    def rate_for(self, m: MachineRecord) -> Rate | None:
        """``m``'s own rate (measured, else provisional), else its model's, else ``None``."""
        return self._machines.get(m.key) or self.model(model_of(m))

    def predict(self, offer: Offer) -> Prediction:
        """The offer's model rate at the offer's own price."""
        r = self.model(model_of(offer))
        if r is None:
            return Prediction(usd_per_cycle=None, cps=None, basis="unmeasured", n=0)
        return Prediction(
            usd_per_cycle=offer.dph_total / 3600.0 / r.cps, cps=r.cps, basis=r.basis, n=r.n
        )


@dataclass(frozen=True)
class Member:
    """One machine (or offer being added) in a projection: its price in $/s and its rate;
    ``cps=None`` is a machine with no rate, which holds ``hold_usd`` it may still spend.
    ``tail_s``: its own billing tail, when its provider's is not the run's (``None``)."""

    key: str
    usd_per_s: float
    cps: float | None
    hold_usd: float = 0.0
    tail_s: float | None = None


@dataclass(frozen=True)
class Projection:
    """The projected total of a run and its parts. ``total_usd``/``work_usd``/``finish_s`` are
    ``None`` when work remains and no member has a rate: unknown, never zero."""

    total_usd: float | None
    spent_usd: float
    work_usd: float | None
    tail_usd: float
    hold_usd: float
    extra_usd: float
    remaining_cycles: float
    fleet_cps: float
    finish_s: float | None


def project(
    *,
    spent_usd: float,
    remaining_cycles: float,
    members: Iterable[Member],
    billing_tail_s: float,
    extra_usd: float = 0.0,
) -> Projection:
    """``spent + W P / R + tails + holds + extra`` (see the module docstring); ``extra_usd``
    carries what the caller adds (machines ending, boot of additions). Each rated member pays
    its own tail, else ``billing_tail_s``: the price of the members with one tail is summed in
    their order and then charged it, so a fleet with one tail is charged exactly ``P x
    tail``."""
    ms = list(members)
    rated = [m for m in ms if m.cps is not None and m.cps > 0]
    fleet_cps = sum(m.cps or 0.0 for m in rated)
    price = sum(m.usd_per_s for m in rated)
    # each tail's members summed with sum() (compensated, as ``price`` is): one tail gives
    # exactly ``price x tail``
    by_tail: dict[float, list[float]] = {}
    for m in rated:
        by_tail.setdefault(billing_tail_s if m.tail_s is None else m.tail_s, []).append(
            m.usd_per_s)
    tail = sum((sum(ps) * t for t, ps in by_tail.items()), 0.0)
    hold = sum(m.hold_usd for m in ms if m.cps is None or m.cps <= 0)
    work: float | None
    finish: float | None
    if remaining_cycles <= 0:
        work, finish = 0.0, 0.0
    elif fleet_cps > 0:
        finish = remaining_cycles / fleet_cps
        work = price * finish
    else:
        work, finish = None, None
    total = None if work is None else spent_usd + work + tail + hold + extra_usd
    return Projection(
        total_usd=total, spent_usd=spent_usd, work_usd=work, tail_usd=tail, hold_usd=hold,
        extra_usd=extra_usd, remaining_cycles=max(0.0, remaining_cycles), fleet_cps=fleet_cps,
        finish_s=finish,
    )
