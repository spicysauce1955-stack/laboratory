"""Independent check of a finished powchain task (``--verifier verify.py:check``). Standard
library only: the lab loads this file by path and runs it in its own process.

``result.json`` is commit-then-sample (spec 4): ``digest_xor`` folds every try's digest, and the
64 sampled tries are drawn from (seed, ``digest_xor``), so they are unknowable until every digest
is committed. :func:`check` re-derives the sample indices, recomputes each sampled try and every
reported match (one ``pow`` each) under the v the switch log puts in force at its step, checks
each match against its key, and fails closed on anything malformed or hostile.

Index x of a task is chain ``c = x // steps`` at step ``t = x % steps`` (``steps = work //
chains``), i.e. exponent ``b = chain_start(c) + t = 1 + seed*work + x``; the v in force at step t
is the last switch-log entry whose ``first_step <= t``. The verifier cannot know the run's chain
of v's (ruling R-P5): it holds the log to v_0 only for a task that started without
``LAB_LIVE_IN`` (``started_live`` false); that every v is the chain's is ``check_chain.py``'s job
after the run.
"""

from __future__ import annotations

import bisect
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any


def _own_derive() -> ModuleType:
    """This directory's ``derive.py``, also when another workload's ``derive`` is already
    imported in the lab's process (see referee.py, which does the same)."""
    path = Path(__file__).resolve().with_name("derive.py")
    for name in ("derive", "powchain_derive"):
        mod = sys.modules.get(name)
        f = getattr(mod, "__file__", None)
        if f and Path(f).resolve() == path:
            return mod  # type: ignore[return-value]
    spec = importlib.util.spec_from_file_location("powchain_derive", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["powchain_derive"] = mod  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


derive = _own_derive()

SAMPLE_K = 64
MAX_WORK = 1 << 50
MAX_RESULT_BYTES = 16 << 20  # a POC result is a few KB (about 16 matches); refuse before parsing
RESULT_KEYS = frozenset({
    "seed", "work", "chains", "difficulty", "groups", "group_size", "prime_seed", "key_seed",
    "tries", "digest_xor", "samples", "matches", "switches", "started_live",
})
SAMPLE_KEYS = frozenset({"index", "b", "swaps", "digest"})
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEXV = re.compile(r"[0-9a-f]{1,512}")

_PRIMES: dict[int, int] = {}
_V0: dict[tuple[int, int], int] = {}
_SIZES: dict[tuple[int, int, str], list[int]] = {}


def sample_indices(seed: int, digest_xor: str, work: int) -> list[int]:
    """The entrypoint's draw (``powchain.sample_indices``, pinned equal by a test): 64 distinct
    indices in [0, work) from sha256 counter draws of (seed, digest_xor, counter). Kept here so
    the verifier imports nothing but ``derive``."""
    k = min(SAMPLE_K, work)
    out: list[int] = []
    seen: set[int] = set()
    counter = 0
    while len(out) < k:
        raw = hashlib.sha256(b"powchain-sample:%d:%s:%d" % (seed, digest_xor.encode(), counter))
        counter += 1
        i = int.from_bytes(raw.digest()) % work
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("not an integer")
    return v


def _hex40(v: object) -> int:
    if not isinstance(v, str) or not _HEX40.fullmatch(v):
        raise ValueError("not a 40-digit lowercase hex digest")
    return int(v, 16)


def _run_constants(pseed: int, kseed: int, groups: int, spec: str) -> tuple[int, int, list[int]]:
    """(p, v_0, group sizes), cached: p alone takes 1-3 s. Not ``derive.run``, which also
    indexes every key (2^22 SHA-1s at the POC size) that the verifier never needs."""
    p = _PRIMES.get(pseed)
    if p is None:
        p = _PRIMES[pseed] = derive.derive_prime(pseed)
    v0 = _V0.get((kseed, pseed))
    if v0 is None:
        v0 = _V0[(kseed, pseed)] = derive.derive_v0(kseed, p)
    sizes = _SIZES.get((kseed, groups, spec))
    if sizes is None:
        sizes = _SIZES[(kseed, groups, spec)] = derive.group_sizes(kseed, groups, spec)
    return p, v0, sizes


def check_result(res: Any) -> bool:
    """True when ``res`` (a parsed result.json) is a complete, honest-looking task result."""
    try:
        if not isinstance(res, dict) or not RESULT_KEYS <= res.keys():
            return False
        seed, work, chains = _int(res["seed"]), _int(res["work"]), _int(res["chains"])
        d, groups = _int(res["difficulty"]), _int(res["groups"])
        pseed, kseed = _int(res["prime_seed"]), _int(res["key_seed"])
        spec, started_live = res["group_size"], res["started_live"]
        if not isinstance(spec, str) or not isinstance(started_live, bool):
            return False
        if not (1 <= chains <= work <= MAX_WORK) or work % chains or _int(res["tries"]) != work:
            return False
        if not 1 <= d <= derive.MAX_DIFFICULTY or groups < 1 or min(seed, pseed, kseed) < 0:
            return False
        if (seed + 1) * work >= 1 << 63:
            return False
        xor_hex = res["digest_xor"]
        xor = _hex40(xor_hex)
        p, v0, sizes = _run_constants(pseed, kseed, groups, spec)
        steps, lo = work // chains, 1 + seed * work

        # the switch log: swaps rising, first steps from 0 and not falling, every v in [2, p-2]
        switches = res["switches"]
        if not isinstance(switches, list) or not switches:
            return False
        firsts: list[int] = []
        log: list[tuple[int, int]] = []  # (swaps, v)
        for s in switches:
            if not isinstance(s, dict):
                return False
            e, first, vh = _int(s["swaps"]), _int(s["first_step"]), s["v"]
            if not isinstance(vh, str) or not _HEXV.fullmatch(vh):
                return False
            v = int(vh, 16)
            if e < 0 or not 2 <= v <= p - 2 or not 0 <= first < steps:
                return False
            if log and (e <= log[-1][0] or first < firsts[-1]):
                return False
            firsts.append(first)
            log.append((e, v))
        if firsts[0] != 0:
            return False
        if not started_live and log[0] != (0, v0):  # R-P5: a cold start begins at v_0
            return False

        def in_force(t: int) -> tuple[int, int]:
            return log[bisect.bisect_right(firsts, t) - 1]

        digests: dict[tuple[int, int], int] = {}

        def h_of(e: int, v: int, b: int) -> int:
            if (e, b) not in digests:
                digests[(e, b)] = derive.digest(pow(v, b, p))
            return digests[(e, b)]

        # the 64 samples, at the indices the commitment draws
        samples, want = res["samples"], sample_indices(seed, xor_hex, work)
        if not isinstance(samples, list) or len(samples) != len(want):
            return False
        acc = 0
        for s, x in zip(samples, want, strict=True):
            if not isinstance(s, dict) or not SAMPLE_KEYS <= s.keys() or _int(s["index"]) != x:
                return False
            c, t = divmod(x, steps)
            b = _int(s["b"])
            if b != derive.chain_start(seed, work, chains, c) + t:
                return False
            e, v = in_force(t)
            h = _hex40(s["digest"])
            if _int(s["swaps"]) != e or h_of(e, v, b) != h:
                return False
            acc ^= h
        if work <= SAMPLE_K and acc != xor:  # every try is sampled: the commitment is checkable
            return False

        # every reported match: a real match under the v in force at its step, each claimed once
        matches = res["matches"]
        if not isinstance(matches, list):
            return False
        claimed: set[tuple[int, int, int]] = set()
        for m in matches:
            if not isinstance(m, dict) or m.get("type") != "hit":
                return False
            b, i, j = _int(m["b"]), _int(m["group"]), _int(m["key"])
            if not lo <= b < lo + work or not 1 <= i <= groups or not 1 <= j <= sizes[i - 1]:
                return False
            if (b, i, j) in claimed:
                return False
            claimed.add((b, i, j))
            e, v = in_force((b - lo) % steps)
            h = _hex40(m["digest"])
            if _int(m["swaps"]) != e or h_of(e, v, b) != h:
                return False
            if derive.low(h ^ derive.key(kseed, i, j), d):
                return False
        return True
    except Exception:  # noqa: BLE001 - a hostile or garbled result is a failed check, not a crash
        return False


def check(result_dir: Path) -> bool:
    """The lab's verifier entry point: True iff ``result_dir/result.json`` checks out."""
    try:
        path = Path(result_dir) / "result.json"
        if path.stat().st_size > MAX_RESULT_BYTES:
            return False
        return check_result(json.loads(path.read_text()))
    except Exception:  # noqa: BLE001
        return False
