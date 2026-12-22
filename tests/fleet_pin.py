"""Fixed mode's decisions, pinned (Task 13).

A fixed fleet is the evaluation's baseline, so optimise-mode work must leave every fixed-mode
decision exactly as it was. ``canon_actions`` writes one tick's actions as canonical JSON (floats
by ``repr``, so exact); the fleet tests hash those over seeded worlds and compare them with
``data/fleet_fixed_mode_pin.json``, which was generated from the decision core *before* Task 13
changed it (commit b134762). A field added to an action later is written only when it is not at
its default, so the hashes stay comparable -- and a fixed-mode action that ever sets one fails.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

PIN_PATH = Path(__file__).resolve().parent / "data" / "fleet_fixed_mode_pin.json"
#: Optimise mode's decisions before Task 15 (cross-run priors), which must not change them when
#: there is no prior to use.
OPTIMIZE_PIN_PATH = Path(__file__).resolve().parent / "data" / "fleet_optimize_mode_pin.json"

#: Action fields added after the pin was taken, with the default that keeps an action's form.
NEW_FIELDS: dict[str, dict[str, Any]] = {"Assign": {"backup": False, "numbers": {}}}
#: ``Offer`` fields added with the multi-provider work, at the defaults a Vast offer has.
OFFER_DEFAULTS: dict[str, Any] = {"provider": "vast", "capacity": 1, "tier": None,
                                  "provider_ref": None,
                                  # host speeds and the interruptible bid (vendor-vast work)
                                  "inet_down_mbps": None, "inet_up_mbps": None,
                                  "disk_bw_mbps": None, "bid_dph": None, "ondemand_dph": None,
                                  "verified": None, "rank_last": None}


def _value(v: Any) -> Any:
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        skip = OFFER_DEFAULTS if type(v).__name__ == "Offer" else {}
        return {f.name: _value(getattr(v, f.name)) for f in dataclasses.fields(v)
                if not (f.name in skip and getattr(v, f.name) == skip[f.name])}
    if isinstance(v, dict):
        return {str(k): _value(v[k]) for k in sorted(v)}
    if isinstance(v, (list, tuple)):
        return [_value(x) for x in v]
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    return v


def canon_actions(actions: Iterable[Any]) -> str:
    """One tick's actions as canonical JSON, in their order."""
    out = []
    for a in actions:
        name = type(a).__name__
        new = NEW_FIELDS.get(name, {})
        d: dict[str, Any] = {"type": name}
        for f in dataclasses.fields(a):
            v = getattr(a, f.name)
            if f.name in new and v == new[f.name]:
                continue
            d[f.name] = _value(v)
        out.append(d)
    return json.dumps(out, sort_keys=True, separators=(",", ":"))


def digest(lines: Iterable[str]) -> str:
    h = hashlib.sha256()
    for line in lines:
        h.update(line.encode())
        h.update(b"\n")
    return h.hexdigest()


def load_pin() -> dict[str, dict[str, str]]:
    return json.loads(PIN_PATH.read_text())  # type: ignore[no-any-return]


def load_optimize_pin() -> dict[str, dict[str, str]]:
    return json.loads(OPTIMIZE_PIN_PATH.read_text())  # type: ignore[no-any-return]


#: A static fleet run's whole R2 traffic and decisions, end to end on the loop tests' simulated
#: world (``test_fleet_loop.test_static_run_is_byte_identical``), taken at commit 46cca3e, before
#: the loop learned live runs: a run without a referee must make exactly these calls. Retaken
#: once, when the result poll learned to read booting machines' statuses (feat/vendor-salad):
#: decisions unchanged, and with those reads switched off the traffic was the 46cca3e pin's
#: exactly (fixed 272 calls, optimize 1,169); they add 20 and 90 status GETs. Both of those
#: worlds boot at exactly 60 s, on the tick grid, so ``fixed_offgrid`` (machines that boot in
#: 47 s, each first assigned by the hand-off on boot) was added then, taken at the same change.
LOOP_STATIC_PIN_PATH = Path(__file__).resolve().parent / "data" / "fleet_loop_static_pin.json"


def load_loop_static_pin() -> dict[str, Any]:
    return json.loads(LOOP_STATIC_PIN_PATH.read_text())  # type: ignore[no-any-return]
