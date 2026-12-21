"""The fleet's cross-run host memo: hosts that booted slowly, and offers the provider said were
gone, remembered across runs **and worktrees**, and ranked last when a run chooses offers.

It is a :class:`lab.placement.DeadHostMemo` (same file format, lock and bounds), with a TTL per
key kind, in one user-global file: :data:`DEFAULT_PATH` (``~/.lab/fleet/host_memo.json``, or
``$LAB_FLEET_HOST_MEMO_FILE``); ``LAB_FLEET_HOST_MEMO=0`` turns it off both ways. The run's own
dead-host strikes stay where they were (the job store's ``dead_host_memo.json``, i.e. per
``runs/`` directory): that memo is *not* shared between worktrees, which is why this one has its
own path.

**What is remembered.**

- ``<provider>|slowboot:<host>`` for :data:`SLOW_HOST_TTL_S` (24 h): a machine of a run was
  *provably* still booting :data:`SLOW_BOOT_S` or more after its rental -- a status read that
  late showed it not ready (a late ``ready_at`` alone, after a loop gap or a status outage,
  proves nothing) -- or was a dead launch whose status reads all worked. One such boot is
  enough; a host already marked is not stamped again (a restarted loop does not extend it). The threshold is the 2026-12-21 join of 262 Vast boots
  (``scripts/vast_boot_join.py``; vendor-vast report): the median boot was 122 s, and every
  threshold from 240 s to 600 s flags 8 of the 9 hosts whose *next* boot took 500 s or more,
  against 1 next-slow boot in 80 after a fast one. 500 s (about 4x the median) sits inside that
  plateau rather than at its edge (700 s loses one), and marks 14 % of boots. After a marked
  boot the same host's next boot averaged 474 s, against 137 s after an unmarked one.
- ``<provider>|offer_gone:<offer id>`` for :data:`GONE_OFFER_TTL_S` (30 min): a create answered
  HTTP 410. Vast kept listing one such ask (54090480) for at least 11 minutes, and each new run
  spent a tick on it; inside a run ``FleetState.refused_offer_ids`` already holds it out.

**What it does.** :func:`mark_offers` sets ``Offer.rank_last`` (why) on a marked offer, and the
decision core sorts every offer it may rent by (marked, price, id) in fixed mode -- a marked offer
is taken only when no unmarked one is left -- and by (price, marked, id) in optimise mode, whose
paths take a model's first offer as its cheapest: there a mark only breaks a tie of price. **Advisory**, like every memo: it
orders and never removes, so it can never be why a run rents nothing; a missing, corrupt or
unwritable memo reads as empty and a failed write is swallowed. No marks = decisions
byte-identical (pinned).
"""
from __future__ import annotations

import dataclasses
import os
import time
from collections.abc import Sequence
from pathlib import Path

from lab.fleet.providers.base import Id, Offer
from lab.placement import DeadHostMemo

#: The memo's file (blank means unset: :data:`DEFAULT_PATH`).
FILE_ENV = "LAB_FLEET_HOST_MEMO_FILE"
#: ``"0"`` turns the memo off: :func:`open_memo` returns ``None``.
SWITCH_ENV = "LAB_FLEET_HOST_MEMO"
DEFAULT_PATH = "~/.lab/fleet/host_memo.json"

#: A boot this long (rental to first worker status), or none at all, marks its host.
SLOW_BOOT_S = 500.0
SLOW_HOST_TTL_S = 24 * 3600.0
GONE_OFFER_TTL_S = 1800.0
SLOW = "slowboot"
GONE = "offer_gone"
KIND_TTL_S: dict[str, float] = {SLOW: SLOW_HOST_TTL_S, GONE: GONE_OFFER_TTL_S}


def memo_at(path: Path) -> DeadHostMemo:
    """The host memo at ``path`` (tests; :func:`open_memo` for the real one)."""
    return DeadHostMemo(path, ttl_s=SLOW_HOST_TTL_S, strikes=1, kind_ttl_s=KIND_TTL_S)


def open_memo() -> DeadHostMemo | None:
    """The user-global host memo, or ``None`` when ``LAB_FLEET_HOST_MEMO=0``."""
    if os.environ.get(SWITCH_ENV) == "0":
        return None
    raw = (os.environ.get(FILE_ENV) or "").strip()
    return memo_at(Path(raw or DEFAULT_PATH).expanduser())


def _key(provider: str, kind: str, ident: Id) -> str:
    return f"{provider}|{kind}:{ident}"


def record_slow_boot(memo: DeadHostMemo | None, provider: str, host: Id, *,
                     now_s: float | None = None) -> None:
    """Mark ``host`` as slow to boot. Best-effort; never raises."""
    if memo is not None:
        memo.record(_key(provider, SLOW, host), now_s=now_s)


def mark_slow_once(memo: DeadHostMemo | None, provider: str, host: Id, *,
                   now_s: float | None = None) -> bool:
    """:func:`record_slow_boot` unless ``host`` is already marked inside its TTL (a restarted
    loop re-judging the boots of its state must not extend the mark). True when it recorded.
    Best-effort; never raises."""
    if memo is None:
        return False
    try:
        if (provider, str(host)) in slow_hosts(memo, now_s=now_s):
            return False
    except Exception:  # noqa: BLE001 — unreadable: record as if unmarked
        pass
    record_slow_boot(memo, provider, host, now_s=now_s)
    return True


def record_gone_offer(memo: DeadHostMemo | None, provider: str, offer_id: Id, *,
                      now_s: float | None = None) -> None:
    """Mark ``offer_id`` as gone (the provider answered 410). Best-effort; never raises."""
    if memo is not None:
        memo.record(_key(provider, GONE, offer_id), now_s=now_s)


def _marked(memo: DeadHostMemo, kind: str, now_s: float | None) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for k in memo.live_keys(kind, now_s=now_s):
        provider, _, rest = k.partition("|")
        out.add((provider, rest.partition(":")[2]))
    return out


def slow_hosts(memo: DeadHostMemo, *, now_s: float | None = None) -> set[tuple[str, str]]:
    """(provider, host as text) of every host marked slow inside its TTL."""
    return _marked(memo, SLOW, now_s)


def gone_offers(memo: DeadHostMemo, *, now_s: float | None = None) -> set[tuple[str, str]]:
    """(provider, offer id as text) of every offer marked gone inside its TTL."""
    return _marked(memo, GONE, now_s)


def mark_offers(offers: Sequence[Offer], memo: DeadHostMemo | None, *,
                now_s: float | None = None) -> list[Offer]:
    """``offers`` with ``rank_last`` set on each one the memo marks (its host slow, or the offer
    gone); the others are the same objects. ``memo=None``, an empty or a broken memo: the
    offers unchanged."""
    if memo is None:
        return list(offers)
    try:
        now_s = time.time() if now_s is None else now_s
        slow, gone = slow_hosts(memo, now_s=now_s), gone_offers(memo, now_s=now_s)
    except Exception:  # noqa: BLE001 — a memo is advice: unreadable means nothing known
        return list(offers)
    if not slow and not gone:
        return list(offers)
    out: list[Offer] = []
    for o in offers:
        why = None
        if (o.provider, str(o.offer_id)) in gone:
            why = (f"offer {o.offer_id} was gone (HTTP 410) for a run within "
                   f"{GONE_OFFER_TTL_S / 60:.0f} min")
        elif o.machine_id is not None and (o.provider, str(o.machine_id)) in slow:
            why = (f"its host {o.machine_id} booted slowly (>= {SLOW_BOOT_S:.0f} s or never) "
                   f"in a run within {SLOW_HOST_TTL_S / 3600:.0f} h")
        out.append(o if why is None else dataclasses.replace(o, rank_last=why))
    return out
