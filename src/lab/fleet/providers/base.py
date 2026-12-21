"""Provider-neutral fleet types: offers, rent results, instances, traits and the adapter protocol.

Ids keep their native type: Vast's are ``int``, RunPod's and Salad's are provider-prefixed ``str``
(``runpod:<pod id>``, ``salad:<group>``). Every sort over ids goes through :func:`id_sort_key`, so
ints order before strings and Vast-only order is what it always was.

This module knows nothing of any provider's wire shape; each adapter parses its own rows into
:class:`Offer`/:class:`Instance`.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from lab.placement import DeadHostMemo

Id = int | str


def id_sort_key(x: Id) -> tuple[int, int, str]:
    """Total order over mixed ids: ints (as ints) first, then strings."""
    if isinstance(x, int):
        return (0, x, "")
    return (1, 0, x)


def model_key(provider: str, gpu_name: str) -> str:
    """The key a GPU model is tracked under: bare for Vast (so existing state and priors keep
    their keys), provider-prefixed for the others."""
    return gpu_name if provider == "vast" else f"{provider}:{gpu_name}"


@dataclass(frozen=True)
class Offer:
    offer_id: Id
    machine_id: Id | None
    gpu_name: str
    num_gpus: int
    dph_total: float
    reliability: float
    cpu_cores: float | None
    compute_cap: int | None
    cuda_max_good: float | None
    disk_gb: float | None
    inet_down_cost_per_gb: float | None
    geolocation: str | None
    dlperf: float | None
    inet_up_cost_per_gb: float | None = None
    provider: str = "vast"
    #: How many machines this offer can still supply (Vast: one box per offer).
    capacity: int = 1
    tier: str | None = None
    #: The provider's own GPU id or class uuid.
    provider_ref: str | None = None
    #: The host's measured speeds as the provider lists them (Vast: ``inet_down``/``inet_up``
    #: Mb/s, ``disk_bw`` MB/s); logged with each rent. ``None`` when not stated.
    inet_down_mbps: float | None = None
    inet_up_mbps: float | None = None
    disk_bw_mbps: float | None = None
    #: An interruptible (bid) rental: the bid sent at create, $/h (``dph_total`` is then the
    #: bid plus storage, what the provider bills while it runs). ``None``: on-demand.
    bid_dph: float | None = None
    #: The on-demand price the bid was held under (``dph_total`` of the same machine's on-demand
    #: offer, else of the model's cheapest), for the logs; ``None`` on an on-demand offer.
    ondemand_dph: float | None = None
    #: The provider says its host is verified (Vast's ``verified``); ``None`` when not stated.
    #: Logged with each rent, so runs with ``--vast-unverified`` can be measured by host kind.
    verified: bool | None = None
    #: Why this offer is ranked after every other the run may rent (the fleet's host memo,
    #: :mod:`lab.fleet.hostmemo`: its host booted slowly, or the offer was gone, in a recent
    #: run); ``None``: ranked by price as always. Advisory: it orders, it never removes.
    rank_last: str | None = None


@dataclass(frozen=True)
class RentResult:
    """``instance_id`` when the provider created one. Without it, ``refused`` says the provider
    definitively created nothing (an error reply, or an HTTP 4xx answer to the one request sent);
    otherwise the outcome is unknown and a rental may exist and bill. ``status``: the HTTP status
    of a failed request, when one was carried. ``refuse_offer``: the adapter's verdict that this
    *offer* was refused, so the run never rents it again. ``stop_provider``: why the provider
    must not be tried again this run (e.g. out of balance), when it said so."""

    instance_id: Id | None
    error: str | None
    refused: bool = False
    status: int | None = None
    refuse_offer: bool = False
    stop_provider: str | None = None

    @property
    def rate_limited(self) -> bool:
        """Throttled (HTTP 429): nothing created, nothing said of the offer."""
        return self.status == 429

    @property
    def offer_refused(self) -> bool:
        return self.refuse_offer


@dataclass(frozen=True)
class Instance:
    """One rented machine as a provider lists it."""

    provider: str
    instance_id: Id
    label: str
    billed_dph: float | None
    host_id: Id | None
    state: str
    #: False only for a stopped RunPod pod with no storage.
    bills: bool
    #: The provider's own row; ``fleet_eval``'s survivor report copies its fields from here.
    raw: Mapping[str, object] = field(compare=False)
    #: When the provider says it was created (UTC; :func:`created_time`), ``None`` when it does
    #: not say or cannot be read. The fleet watcher never destroys a billing instance younger
    #: than its silence window: a truly silent loop cannot have rented it (ruling R20).
    created_at: datetime | None = None
    #: The provider shows the instance stopped -- not running and not starting (Vast: an
    #: interruptible rental that lost its bid) -- and why, from its own fields; ``None``
    #: otherwise. Only an interruptible machine is ended for it (``lab.fleet.decide``).
    halted: str | None = None


@dataclass(frozen=True)
class ProviderTraits:
    billing_tail_s: float
    dead_prior: float
    boot_allowance_s: float
    min_interval_s: float
    self_stop: Literal["own_delete", "none"]
    #: Seconds a lease lasts when the provider ends a machine whose controller went quiet;
    #: ``None`` means no lease (RunPod's is 900).
    lease_s: float | None


def created_time(value: object, form: Literal["epoch", "iso"]) -> datetime | None:
    """A provider's creation time as UTC, read strictly in the one ``form`` that provider
    documents: ``"epoch"`` seconds (Vast's ``start_date``) or an ``"iso"`` 8601 string
    (RunPod's ``createdAt``, Salad's ``create_time``: ``Z``, an offset, or naive = UTC).
    ``None`` for anything else -- an unreadable time is "not known", never a made-up one."""
    if form == "epoch":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        try:
            return datetime.fromtimestamp(value, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


class ListingError(RuntimeError):
    """A provider's rentals could not be read whole. Never a partial list."""


@dataclass(frozen=True)
class BootPayload:
    """What a rented machine runs at boot. ``script`` is the full bootstrap; ``fetch_url`` is a
    pre-signed GET of the same script, for providers with argument-length limits."""

    script: str
    fetch_url: str | None


class Provider(Protocol):
    name: str
    traits: ProviderTraits
    last_search: list[str]

    def search(
        self,
        *,
        gpu_names: list[str] | None,
        disk_gb: int,
        min_cuda: float | None,
        dead: DeadHostMemo | None,
        price_bands: int,
        max_s: float | None,
    ) -> list[Offer]: ...

    def rent(
        self, offer: Offer, *, label: str, image: str, disk_gb: int, boot: BootPayload
    ) -> RentResult: ...

    def destroy(self, instance_id: Id) -> Literal["confirmed", "failed", "unknown"]: ...

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]: ...

    def fleet_instances(self) -> list[Instance]: ...

    def renew(self, instance_id: Id, until: datetime) -> bool: ...


class KeyFileError(RuntimeError):
    """``<NAME>_FILE`` names a file that is missing or unreadable."""


def read_key(env_var: str) -> str | None:
    """A provider key from ``$ENV``, else the file named by ``$ENV_FILE`` (``~`` expanded),
    stripped. ``None`` when neither is set; :class:`KeyFileError` when the file cannot be read.
    The key itself never appears in an error."""
    val = os.environ.get(env_var, "").strip()
    if val:
        return val
    path = os.environ.get(f"{env_var}_FILE", "").strip()
    if not path:
        return None
    try:
        text = Path(path).expanduser().read_text()
    except OSError as e:
        raise KeyFileError(f"{env_var}_FILE names a file that cannot be read: {path} "
                           f"({type(e).__name__})") from None
    return text.strip() or None
