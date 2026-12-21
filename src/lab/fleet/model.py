"""Fleet data models. Pure pydantic; no boto3/vastai imports. Wire models forbid unknown fields
and every datetime is timezone-aware (UTC)."""

from __future__ import annotations

import hashlib
from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from lab.fleet.providers import PROVIDER_NAMES
from lab.fleet.providers.base import Id

# lab.fleet.decide destroys a box this many ticks ahead of its deadline, so it is gone by it.
# Here because FleetSpec checks its slice against it (decide re-exports it).
DESTROY_LEAD_TICKS = 2

# Ruling R39: until a listing has shown a machine's billed dph, its money (slice, extensions,
# spend and billing tail) is counted at its offer's price times this. Every direct rental
# observed so far billed exactly its offer; billing above it is an anomaly, but the budget is
# a hard cap. Once a billed price is seen it is used as is.
UNSEEN_DPH_FACTOR = 1.10

# A Salad organization or project name (they go into every Salad API path).
_SALAD_NAME = r"^[a-z][a-z0-9-]{0,61}[a-z0-9]$"

#: The priority a run rents Salad machines at (``--salad-priority``; batch is the cheapest).
SaladPriority = Literal["batch", "low", "medium", "high"]


def unseen_dph(offer_dph: float) -> float:
    """The hourly price money is counted at before a machine's billed price is seen (R39)."""
    return offer_dph * UNSEEN_DPH_FACTOR


def id_number(x: Id | None) -> float | None:
    """An id as ``Decision.numbers`` carries it: an int id (Vast's) as a float; ``None`` for a
    str id (RunPod's, Salad's) or none. Numbers are floats, so a str id goes in the reason text
    only."""
    return float(x) if isinstance(x, int) and not isinstance(x, bool) else None


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FleetMode(StrEnum):
    fixed = "fixed"
    optimize = "optimize"


class FleetTask(_Wire):
    task_id: str
    overrides: list[str]
    seed: int
    cycles: float


class FleetSpec(_Wire):
    run_id: str
    project: str
    command: str
    uv_project: str = "."
    tasks: list[FleetTask]
    budget_usd: float
    mode: FleetMode
    accelerators: list[str] | None = None
    machines: int | None = None
    max_machines: int = 20
    reserve_frac: float = 0.10
    explore_models: int = 4
    explore_frac: float = 0.10
    image: str
    disk_gb: int = 30
    cycles_metric: str | None = None
    task_timeout_s: int | None = None
    verifier: str | None = None
    max_attempts: int = 3
    lease_s: int = 300
    deadman_s: int = 600
    boot_allowance_s: int = 1200
    slice_s: int = 1200
    # Vast keeps billing after a rental is deleted: 64, 204, 256 and 366 s measured (spike and
    # first live smoke, 2026-12-17). Every machine's slice and every ended machine's spend
    # reserve this tail (ruling R10); R37 doubled it from 300 s once 366 s was seen, because the
    # budget is a hard cap.
    billing_tail_s: int = 600
    max_run_s: int = 601200
    tick_s: int = 30
    # The providers this run rents on (lab.fleet.providers.PROVIDER_NAMES) and the priority it
    # rents Salad machines at. Both are left out of digest() while at their defaults.
    providers: list[str] = Field(default_factory=lambda: ["vast"])
    salad_priority: SaladPriority = "batch"
    # Ruling R19: the Salad organization and project this run's groups live in, pinned at
    # submit. Every Salad client the loop or a cleanup round builds for the run uses exactly
    # these: a wrong project that exists lists whole and empty, and every destroy there would
    # read confirmed while the run's groups bill elsewhere. Left out of digest() while unset.
    salad_org: str | None = Field(default=None, pattern=_SALAD_NAME)
    salad_project: str | None = Field(default=None, pattern=_SALAD_NAME)
    # A live run: ``referee`` is the "path/file.py:func" the loop calls each live pass to make the
    # next shared state, and ``live_poll_s`` is how often a machine re-reads it. Both are left
    # out of digest() while at their defaults, so a static run digests as it always did.
    referee: str | None = None
    live_poll_s: float = Field(default=2.0, ge=1.0, le=60.0)
    # Rent Vast machines as interruptible (bid) rentals where the bid saves enough over
    # on-demand (``--vast-interruptible``; lab.fleet.vast). Left out of digest() while False.
    vast_interruptible: bool = False
    # Search unverified Vast hosts too (``--vast-unverified``: ``verified=any``). Left out of
    # digest() while False.
    vast_unverified: bool = False

    @field_validator("providers")
    @classmethod
    def _providers_named_once_each(cls, v: list[str]) -> list[str]:
        """At least one provider, each a known one, none twice: a spec naming none would make
        a destroy round over its providers read "succeeded" over nothing at all."""
        if not v:
            raise ValueError("providers must name at least one provider "
                             f"({', '.join(PROVIDER_NAMES)})")
        unknown = [n for n in v if n not in PROVIDER_NAMES]
        if unknown:
            raise ValueError(f"providers: unknown provider(s) {', '.join(map(repr, unknown))} "
                             f"(known: {', '.join(PROVIDER_NAMES)})")
        twice = sorted({n for n in v if v.count(n) > 1})
        if twice:
            raise ValueError(f"providers names {', '.join(map(repr, twice))} more than once")
        return v

    @model_validator(mode="after")
    def _slice_outlasts_two_destroy_leads(self) -> FleetSpec:
        """A box is extended once less than ``slice_s / 2`` of its slice is left and destroyed
        once less than the destroy lead is: a slice under two leads would reach the destroy
        point first, and no box would ever be extended."""
        lead = DESTROY_LEAD_TICKS * self.tick_s
        if self.slice_s < 2 * lead:
            raise ValueError(
                f"slice_s ({self.slice_s}s) must be at least twice the destroy lead ({lead}s = "
                f"{DESTROY_LEAD_TICKS} ticks of {self.tick_s}s), or a box is destroyed before "
                "its slice is ever extended"
            )
        return self

    def digest(self) -> str:
        """sha256 of the canonical JSON (sorted keys, no whitespace). A field of
        :data:`DIGEST_DEFAULTS` is left out while it is at that value, so a spec written before
        it existed digests as it always did: its run restarts against its saved state, and the
        priors backfill still takes it."""
        import json

        fields = self.model_dump(mode="json")
        for name, default in DIGEST_DEFAULTS.items():
            if fields.get(name) == default:
                del fields[name]
        canon = json.dumps(fields, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canon.encode()).hexdigest()


#: ``FleetSpec`` fields added after runs were recorded, each at the value every spec written
#: before it has (``FleetSpec.digest`` leaves it out while it is at that value).
DIGEST_DEFAULTS: dict[str, object] = {
    "providers": ["vast"], "salad_priority": "batch", "salad_org": None, "salad_project": None,
    "referee": None, "live_poll_s": 2.0, "vast_interruptible": False,
    "vast_unverified": False,
}


class MachinePhase(StrEnum):
    requested = "requested"
    booting = "booting"
    idle = "idle"
    running = "running"
    releasing = "releasing"
    ended = "ended"


class MachineRecord(BaseModel):
    key: str
    # The provider it was rented on (lab.fleet.providers); older state files have none: Vast.
    provider: str = "vast"
    # Ids keep their native type: Vast's are ints, the other providers' prefixed strings.
    instance_id: Id | None = None
    offer_id: Id
    # The physical host it runs on (Vast's machine_id), never rented twice in a run on the same
    # provider; None where the provider rents by GPU type and names no host. State files
    # written before other providers existed call it vast_machine_id.
    host_id: Id | None = Field(validation_alias=AliasChoices("host_id", "vast_machine_id"))
    gpu_name: str
    # The GPU its worker reports running on (nvidia-smi's spelling), from its first status that
    # names one; None until then, and for workers that name none. lab.fleet.decide compares it
    # with gpu_name (gpu_mismatch).
    gpu_reported: str | None = None
    offer_dph: float
    billed_dph: float | None = None
    rented_at: AwareDatetime
    ready_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    end_reason: str | None = None
    slice_usd: float
    deadline_at: AwareDatetime
    # Its provider's billing tail after deletion and boot allowance, recorded at the rent when
    # they are not the spec's (a provider other than Vast: its traits); None means the spec's.
    billing_tail_s: float | None = None
    boot_allowance_s: float | None = None
    phase: MachinePhase
    consecutive_task_failures: int = 0
    cycles_verified: float = 0.0
    # Optimise mode: its first slice when it was rented to measure a model nothing had measured
    # (opening spread, exploration); 0 otherwise. lab.fleet.decide's exploration allowance sums
    # these, so the tally only grows.
    explore_usd: float = 0.0
    destroy_outcome: Literal["confirmed", "failed", "unknown"] | None = None
    # Evidence lab.fleet.decide keeps between ticks (all observation times, never wall clock):
    # The worker's own heartbeat_at/seq_seen as last read -- its clock, compared only with itself.
    last_heartbeat_at: AwareDatetime | None = None
    last_seq_seen: int | None = None
    heard_at: AwareDatetime | None = None  # loop time its status last changed: silence is from here
    # Loop-gap time its boot clock skipped while it was not ready (lab.fleet.decide skips a gap
    # only down to a few ticks short of the boot allowance).
    loop_gap_s: float = 0.0
    status_read_at: AwareDatetime | None = None  # last tick its status object was readable
    # First seen ready on the tick after a loop gap: it came up at an unknown moment while the
    # loop was away, so ``ready_at`` is late by up to the gap. Its boot lasted at least this
    # long (its age at the last status read that showed it booting; 0 with none): a censored
    # lower bound for lab.fleet.predict.median_boot_s, never a finished boot. Older state
    # files have no such field and load with none.
    boot_at_least_s: float | None = None
    last_listed_at: AwareDatetime | None = None  # last readable listing that showed the instance
    unlisted_reads: int = 0  # consecutive readable listings without it (it ends at 2)
    overran_at: AwareDatetime | None = None  # first seen alive past its deadline: watchdog failed
    # An interruptible (bid) rental (Offer.bid_dph), and when a listing first showed it stopped
    # by the provider (outbid): lab.fleet.decide then destroys it -- no strike, its task back
    # in the queue. Older state files have neither and load as on-demand.
    interruptible: bool = False
    preempted_at: AwareDatetime | None = None

    @model_serializer(mode="wrap")
    def _omit_on_demand(self, handler: SerializerFunctionWrapHandler) -> Any:
        """An on-demand machine's record is shaped as it always was: the two interruptible
        fields are left out while unset (the state file and its R2 mirror are pinned)."""
        out = handler(self)
        if isinstance(out, dict):
            if not self.interruptible:
                out.pop("interruptible", None)
            if self.preempted_at is None:
                out.pop("preempted_at", None)
        return out

    def tail_s(self, spec_tail_s: float) -> float:
        """The billing tail this machine is charged after it ends: its own when recorded
        (``billing_tail_s``), else the spec's ``spec_tail_s``."""
        return spec_tail_s if self.billing_tail_s is None else self.billing_tail_s

    def allowance_s(self, spec_allowance_s: float) -> float:
        """How long it may take to send its first ready status: its own boot allowance when
        recorded (``boot_allowance_s``), else the spec's ``spec_allowance_s``."""
        return spec_allowance_s if self.boot_allowance_s is None else self.boot_allowance_s

    @property
    def dph(self) -> float:
        """The hourly price money is counted at: the highest billed price seen once known, else
        the offer's times :data:`UNSEEN_DPH_FACTOR` (R39). A billed reading of 0 is a misread,
        never a free machine."""
        billed = self.billed_dph
        return billed if billed is not None and billed > 0 else unseen_dph(self.offer_dph)

    def spent_usd(self, now: AwareDatetime, *, billing_tail_s: float) -> float:
        """``dph`` x time rented. An ended machine includes its provider's billing tail after
        deletion (ruling R10); a live one counts from rent to ``now``. The tail is a required
        keyword so no caller can leave it out by accident: it is the spec's, and a machine that
        carries its own (``billing_tail_s``) is charged that instead."""
        billing_tail_s = self.tail_s(billing_tail_s)
        if self.ended_at is not None:
            seconds = (self.ended_at - self.rented_at).total_seconds() + billing_tail_s
        else:
            seconds = (now - self.rented_at).total_seconds()
        return self.dph * max(0.0, seconds) / 3600.0

    def committed_usd(self, now: AwareDatetime, *, billing_tail_s: float) -> float:
        """What this rental holds of the budget: an ended one what it cost (tail included), a
        live one its slice, which pays for its run to ``deadline_at`` plus the tail. A live one
        seen alive past its deadline (``overran_at``) has shown its own watchdog failed, so it
        commits at least what it would cost if it were deleted now: that grows until a listing
        shows it gone, unreadable listings included. The tail is the spec's, or the machine's
        own, as in :meth:`spent_usd`."""
        billing_tail_s = self.tail_s(billing_tail_s)
        if self.ended_at is not None:
            return self.spent_usd(now, billing_tail_s=billing_tail_s)
        if self.overran_at is not None:
            so_far = self.dph * ((now - self.rented_at).total_seconds() + billing_tail_s) / 3600.0
            return max(self.slice_usd, so_far)
        return self.slice_usd


class TaskState(StrEnum):
    pending = "pending"
    assigned = "assigned"
    verified = "verified"
    failed = "failed"


class Attempt(BaseModel):
    n: int
    machine_key: str
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    # "superseded": another attempt of its task verified first (optimise mode's backups); it
    # ended then, and is no failure, no loss, no strike, no rate sample and no verified cycles.
    # "preempted": its interruptible machine was stopped by the provider (outbid); like
    # "superseded" it does not count towards max_attempts and blames no host.
    outcome: Literal[
        "running", "ok", "failed", "lost", "wrong", "superseded", "preempted"] | None = None
    cycles: float | None = None
    exit_code: int | None = None
    heard_at: AwareDatetime | None = None  # loop time a changed status last named this attempt
    # A backup attempt: handed out while another attempt of its task was in flight (Task 13).
    # Older state files have no such field and load with it False.
    backup: bool = False


class TaskRecord(BaseModel):
    task_id: str
    state: TaskState
    attempts: list[Attempt] = Field(default_factory=list)


class Assignment(_Wire):
    seq: int
    action: Literal["run", "idle", "release"]
    task: FleetTask | None = None
    attempt: int | None = None
    result_tar_put_url: str | None = None
    result_json_put_url: str | None = None
    bundle_url: str
    command: str
    uv_project: str
    cycles_metric: str | None = None
    task_timeout_s: int | None = None
    loop_heartbeat_at: AwareDatetime
    deadline_at: AwareDatetime
    # A live run only: the pre-signed GET of the shared state, the pre-signed PUT of this
    # machine's outbox, and the poll interval. Each is left out of the JSON while None, so a
    # static run's assignment is shaped exactly as before.
    live_state_url: str | None = None
    live_outbox_put_url: str | None = None
    live_poll_s: float | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_live(self, handler: SerializerFunctionWrapHandler) -> Any:
        out = handler(self)
        if isinstance(out, dict):
            for name in ("live_state_url", "live_outbox_put_url", "live_poll_s"):
                if out.get(name) is None:
                    out.pop(name, None)
        return out


class MachineStatus(_Wire):
    machine_key: str
    seq_seen: int
    phase: Literal["booting", "syncing", "idle", "running", "uploading", "ending"]
    task_id: str | None = None
    attempt: int | None = None
    cycles_done: float | None = None
    rate_cps: float | None = None
    last_log_line: str | None = None
    heartbeat_at: AwareDatetime
    error: str | None = None
    # The GPU the worker runs on, as it reads it (optional: older workers send none).
    gpu_name: str | None = None
    # Where the box's boot went, by its own clock (optional: older workers send none):
    # ``worker_start`` and ``container_start`` (its PID 1's, when /proc says it) as Unix times,
    # and the seconds from the worker's start to the end of each stage it has passed -- ``gpu``,
    # ``assignment``, ``bundle``, ``uv``, ``synced`` (``uv sync`` done: ready).
    boot: dict[str, float] | None = None


class FileDigest(_Wire):
    bytes: int
    sha256: str


class ResultRecord(_Wire):
    task_id: str
    attempt: int
    machine_key: str
    exit_code: int
    cycles: float | None = None
    started_at: AwareDatetime
    ended_at: AwareDatetime
    files: dict[str, FileDigest]
    self_check: Literal["passed", "failed", "none"]


class Decision(_Wire):
    at: AwareDatetime
    kind: Literal["rent", "release", "assign", "extend", "destroy", "stop_all", "skip"]
    target: str | None = None
    reason: str
    numbers: dict[str, float] = Field(default_factory=dict)
    # "handoff": decided on a hand-off tick (R38, lab.fleet.loop), between scheduled ones
    tick: Literal["handoff"] | None = None

    def to_line(self) -> str:
        """One ``fleet_decisions.jsonl`` line. ``tick`` appears only on a hand-off tick's
        decisions, so a scheduled tick's line is what it always was."""
        return self.model_dump_json(exclude={"tick"} if self.tick is None else None)


class FleetState(BaseModel):
    spec_digest: str
    machines: dict[str, MachineRecord] = Field(default_factory=dict)
    tasks: dict[str, TaskRecord] = Field(default_factory=dict)
    next_machine_index: int = 1
    stopped_reason: str | None = None
    # When the loop last folded in an observation: a longer gap than a normal tick is the loop's
    # absence, and lab.fleet.decide never counts it as a machine's silence or boot time.
    observed_at: AwareDatetime | None = None
    # Offers a provider refused to create -- the offer itself refused, nothing created
    # (RentResult.offer_refused; on Vast an HTTP 4xx other than 429) -- in id order
    # (lab.fleet.providers.base.id_sort_key: Vast's ints first): lab.fleet.decide never chooses
    # one again in this run (Task 14 -- a refusal records no machine, and the next search lists
    # the offer again). A rate limit (429) or a refusal with no HTTP status created nothing too
    # but is not recorded here: the offer stays eligible. Older state files have no such field
    # and load with none.
    refused_offer_ids: list[Id] = Field(default_factory=list)
    # Providers this run rents nothing more on, with the reason the provider gave
    # (RentResult.stop_provider: e.g. out of balance, an account cap). Their machines are still
    # listed, worked and destroyed. Older state files have no such field and load with none.
    stopped_providers: dict[str, str] = Field(default_factory=dict)

    def spent_usd(self, now: AwareDatetime, *, billing_tail_s: float) -> float:
        return sum(m.spent_usd(now, billing_tail_s=billing_tail_s) for m in self.machines.values())

    def by_provider(
        self, names: list[str], now: AwareDatetime, *, billing_tail_s: float
    ) -> dict[str, ProviderRuntime]:
        """``FleetRuntime.providers``: for each of ``names`` (the spec's providers, in its
        order), its live and total machines and its spend -- each machine's as
        :meth:`spent_usd` counts it, so the figures sum to the run's. A provider with no
        machine reads zeros."""
        out: dict[str, ProviderRuntime] = {}
        for name in names:
            ms = [m for m in self.machines.values() if m.provider == name]
            out[name] = ProviderRuntime(
                machines_live=sum(m.ended_at is None for m in ms),
                machines_total=len(ms),
                spent_usd=sum(m.spent_usd(now, billing_tail_s=billing_tail_s) for m in ms),
            )
        return out

    def committed_usd(self, now: AwareDatetime, *, billing_tail_s: float) -> float:
        """Spent of ended machines (billing tail included) + the slice of live ones (an ended
        slice is never counted). ``lab.fleet.decide`` never rents or extends past the budget
        (R10); only evidence it already spent past a slice (an observed overrun, or a machine
        taken for gone listed again) can take this over, and the run then stops."""
        return sum(
            m.committed_usd(now, billing_tail_s=billing_tail_s) for m in self.machines.values()
        )

    def verified_cycles(self) -> float:
        """Cycles of tasks whose accepted attempt is verified."""
        total = 0.0
        for t in self.tasks.values():
            if t.state is TaskState.verified:
                ok = [a for a in t.attempts if a.outcome == "ok" and a.cycles is not None]
                if ok:
                    total += ok[-1].cycles or 0.0
        return total


class ProviderRuntime(BaseModel):
    """One provider's share of a fleet run's figures (``FleetRuntime.providers``)."""

    machines_live: int = 0
    machines_total: int = 0
    spent_usd: float = 0.0


class LiveLatency(BaseModel):
    """Count, median and max of one kind of message latency, in seconds."""

    n: int = 0
    median_s: float | None = None
    max_s: float | None = None


class LiveRuntime(BaseModel):
    """Manifest summary of a live run's shared state (``FleetRuntime.live``)."""

    version: int = 0
    messages: int = 0
    dropped: int = 0
    done: bool = False
    reason: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
    down_s: LiveLatency = Field(default_factory=LiveLatency)
    up_s: LiveLatency = Field(default_factory=LiveLatency)
    pass_s: LiveLatency = Field(default_factory=LiveLatency)


class FleetRuntime(BaseModel):
    """Manifest summary of a fleet run (JobManifest.fleet). ``providers``: machines and spend
    per provider, for a run that names any provider but Vast alone (``lab status``'s ``fleet``
    block shows it); empty -- and then left out of the serialised form, so a Vast-only run's
    manifest is shaped exactly as before -- otherwise."""

    tasks_total: int = 0
    tasks_verified: int = 0
    tasks_failed: int = 0
    cycles_verified: float = 0.0
    spent_usd: float = 0.0
    committed_usd: float = 0.0
    projected_total_usd: float | None = None
    machines_live: int = 0
    machines_total: int = 0
    loop_pid: int | None = None
    loop_heartbeat_at: AwareDatetime | None = None
    stopped_reason: str | None = None
    providers: dict[str, ProviderRuntime] = Field(default_factory=dict)
    # A live run's shared-state summary; None -- and then left out of the serialised form -- for
    # a static run.
    live: LiveRuntime | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_providers(self, handler: SerializerFunctionWrapHandler) -> Any:
        out = handler(self)
        if isinstance(out, dict) and not self.providers:
            out.pop("providers", None)
        if isinstance(out, dict) and self.live is None:
            out.pop("live", None)
        return out
