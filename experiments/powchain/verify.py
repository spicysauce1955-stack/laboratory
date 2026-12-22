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

**Which task the result answers.** A result could be self-consistent under parameters of its own
choosing (difficulty 1, another seed), so when the lab's run spec is reachable the result must
also be the task it was assigned. The loop calls :func:`check` on
``runs/<run_id>/.staging/<task_id>-<attempt>-<uuid8>/files`` and keeps verified outputs in
``runs/<run_id>/tasks/<task_id>``; the laptop-written ``runs/<run_id>/fleet_spec.json`` holds
every task's ``seed`` and ``key=value`` overrides. :func:`check` looks for that file in the 4
directories above ``result_dir`` (never in ``result_dir`` itself, whose files are the machine's),
picks the task the directory names (else every task of the result's seed) and requires the
result's seed and its ``work``, ``chains``, ``difficulty``, ``groups``, ``group_size``,
``prime_seed`` and ``key_seed`` to be what that task ran with (its override, else the
entrypoint's default); no such task is a failed check. A spec that is there but unreadable
raises: the lab treats that as its own fault (no strike, the run stops). **Without a spec** (a
unit test, a copied directory re-checked by hand) only self-consistency is checked, as before.

**Rotate mode** (``v_mode == "rotate"`` in the result, with ``rotate_s``; a result without
``v_mode`` is chain mode and is checked exactly as above): the switch log's entries and the
samples and matches carry ``epoch`` in place of ``swaps``, and every v must be the epoch's own,
``derive_v(key_seed, epoch, p)`` (no cold-start rule: any epoch's v is a legitimate start). A
claimed hit or sampled try is recomputed under the v of the epoch the switch log puts in force at
its step and must name that epoch: a real match under another epoch's v fails. The optional
``solved_matches`` (the owners the task skipped as solved) is checked entry by entry exactly
like ``matches``, under the same cap; a result without it (older results) verifies as before.

**Measure mode** (``mode == "measure"`` in the result; a result without ``mode`` is a search
result, checked as above): a rotate result whose ``matches`` hold every owner the task found
(nothing is solved, so it carries no ``solved_matches``), each checked exactly as above. It must
have ``v_mode == "rotate"``, and with a run spec its task must have run with ``mode=measure``
(a search result never answers a measure task, nor the reverse). The stop-rule keys
(``measure_*``) are the referee's and change nothing in a result.

**Bounds before work.** Every number in ``result.json`` is untrusted, so all are bounded before
anything is derived or allocated (``MAX_*`` below, far above the proof of concept's 1024 groups
of <= 5120 keys and 4096 chains), and the caches of p, v_0 and the sizes keep at most
``CACHE_MAX`` runs.
"""

from __future__ import annotations

import bisect
import hashlib
import importlib.util
import json
import re
import sys
import threading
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
MAX_CHAINS = 1 << 20
MAX_GROUPS = 1 << 16
MAX_GROUP_SIZE = 1 << 16
MAX_SEED = (1 << 63) - 1  # prime_seed, key_seed
MAX_GROUP_SPEC_CHARS = 32
MAX_MATCHES = 1 << 13  # a POC task reports about 16; each costs a pow here
MAX_SWITCHES = 1 << 16
MAX_EPOCH = 1 << 40  # as the referee
MAX_RESULT_BYTES = 16 << 20  # a POC result is a few KB; refuse before parsing
CACHE_MAX = 4  # runs whose p, v_0 and sizes are kept (deriving p takes 1-3 s)
SPEC_FILE = "fleet_spec.json"
SPEC_LEVELS = 4
#: powchain.DEFAULTS for the keys a result records (pinned equal by a test): the value a task
#: ran with when its overrides do not name the key
DEFAULTS: dict[str, str] = {
    "work": str(1 << 34), "chains": "4096", "difficulty": "52", "groups": "1024",
    "group_size": "4096", "prime_seed": "0", "key_seed": "0",
    "v_mode": "chain", "rotate_s": str(derive.DEFAULT_ROTATE_S), "mode": "search",
}
_INT_KEYS = ("work", "chains", "difficulty", "groups", "prime_seed", "key_seed")
RESULT_KEYS = frozenset({
    "seed", "work", "chains", "difficulty", "groups", "group_size", "prime_seed", "key_seed",
    "tries", "digest_xor", "samples", "matches", "switches", "started_live",
})
SAMPLE_KEYS = frozenset({"index", "b", "swaps", "digest"})
ROTATE_SAMPLE_KEYS = frozenset({"index", "b", "epoch", "digest"})
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEXV = re.compile(r"[0-9a-f]{1,512}")
_STAGING = re.compile(r"(.+)-[0-9]+-[0-9a-f]{8}")

_LOCK = threading.Lock()  # the loop checks results in threads
_PRIMES: dict[int, int] = {}
_CONSTANTS: dict[tuple[int, int, int, str], tuple[int, int, list[int]]] = {}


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


def _remember(cache: dict[Any, Any], key: Any, value: Any) -> None:
    cache[key] = value
    while len(cache) > CACHE_MAX:
        cache.pop(next(iter(cache)))


def _run_constants(pseed: int, kseed: int, groups: int, spec: str) -> tuple[int, int, list[int]]:
    """(p, v_0, group sizes) of a run, from a bounded cache. Not ``derive.run``, which also
    indexes every key (2^22 SHA-1s at the POC size) that the verifier never needs."""
    key = (pseed, kseed, groups, spec)
    with _LOCK:
        hit = _CONSTANTS.get(key)
        if hit is not None:
            return hit
        p = _PRIMES.get(pseed)
        if p is None:
            p = derive.derive_prime(pseed)
            _remember(_PRIMES, pseed, p)
        out = (p, derive.derive_v0(kseed, p), derive.group_sizes(kseed, groups, spec))
        _remember(_CONSTANTS, key, out)
        return out


def _claims(res: dict[str, Any]) -> dict[str, Any] | None:
    """The run parameters ``res`` claims, or None when any is malformed or out of bounds.
    Nothing is derived or allocated by size here."""
    c: dict[str, Any] = {k: _int(res[k]) for k in (*_INT_KEYS, "seed")}
    spec, live = res["group_size"], res["started_live"]
    if not isinstance(spec, str) or len(spec) > MAX_GROUP_SPEC_CHARS or not isinstance(live, bool):
        return None
    _lo, hi = derive.parse_group_size(spec)  # ValueError on a bad spec
    work, chains = c["work"], c["chains"]
    if not (1 <= chains <= min(work, MAX_CHAINS)) or work > MAX_WORK or work % chains:
        return None
    if not 1 <= c["difficulty"] <= derive.MAX_DIFFICULTY or not 1 <= c["groups"] <= MAX_GROUPS:
        return None
    if hi > MAX_GROUP_SIZE or not 0 <= c["prime_seed"] <= MAX_SEED:
        return None
    if not 0 <= c["key_seed"] <= MAX_SEED or c["seed"] < 0 or (c["seed"] + 1) * work >= 1 << 63:
        return None
    c["group_size"], c["started_live"] = spec, live
    mode = res.get("v_mode", "chain")  # chain-mode results carry no mode keys at all
    if mode not in derive.V_MODES:
        return None
    c["v_mode"], c["rotate_s"] = mode, None
    if mode == "rotate":
        c["rotate_s"] = _int(res["rotate_s"])
        if not 1 <= c["rotate_s"] <= derive.MAX_ROTATE_S:
            return None
    run_mode = res.get("mode", "search")  # search results carry no mode key at all
    if run_mode not in derive.MODES:
        return None
    if run_mode == "measure" and (mode != "rotate" or "solved_matches" in res):
        return None
    c["mode"] = run_mode
    return c


def _ran_with(task: dict[str, Any]) -> dict[str, str]:
    """What a spec task's entrypoint ran with: the defaults, then its ``key=value`` overrides in
    order (as ``powchain.parse_args``: the last one wins)."""
    vals = dict(DEFAULTS)
    for tok in task["overrides"]:
        k, sep, v = tok.partition("=")
        if sep and not tok.startswith("-"):
            vals[k] = v
    return vals


def _is_assigned(c: dict[str, Any], task: dict[str, Any]) -> bool:
    if task["seed"] != c["seed"]:
        return False
    vals = _ran_with(task)
    try:
        if any(int(vals[k].strip(), 10) != c[k] for k in _INT_KEYS):
            return False
        if vals["v_mode"].strip() != c["v_mode"]:
            return False
        if vals["mode"].strip() != c["mode"]:
            return False
        if c["v_mode"] == "rotate" and int(vals["rotate_s"].strip(), 10) != c["rotate_s"]:
            return False
    except ValueError:  # the entrypoint refuses such a value: no result can be that task's
        return False
    return bool(vals["group_size"].strip() == c["group_size"])


def check_result(
    res: Any, tasks: list[dict[str, Any]] | None = None, named: str | None = None
) -> bool:
    """True when ``res`` (a parsed result.json) is a complete, honest-looking task result; with
    ``tasks`` (the run spec's), also the result of the task ``named`` (else of a task of its
    seed) as that task was configured."""
    try:
        if not isinstance(res, dict) or not RESULT_KEYS <= res.keys():
            return False
        c = _claims(res)
        if c is None or _int(res["tries"]) != c["work"]:
            return False
        if tasks is not None:
            mine = [t for t in tasks if named is not None and t["task_id"] == named]
            candidates = mine or [t for t in tasks if t["seed"] == c["seed"]]
            if not any(_is_assigned(c, t) for t in candidates):
                return False
        switches, samples, matches = res["switches"], res["samples"], res["matches"]
        if not isinstance(switches, list) or not 1 <= len(switches) <= MAX_SWITCHES:
            return False
        if not isinstance(matches, list) or len(matches) > MAX_MATCHES:
            return False
        if not isinstance(samples, list) or len(samples) != min(SAMPLE_K, c["work"]):
            return False
        xor_hex = res["digest_xor"]
        xor = _hex40(xor_hex)

        seed, work, chains, d, kseed = (c[k] for k in ("seed", "work", "chains", "difficulty",
                                                        "key_seed"))
        p, v0, sizes = _run_constants(c["prime_seed"], kseed, c["groups"], c["group_size"])
        steps, lo = work // chains, 1 + seed * work
        rotate = c["v_mode"] == "rotate"
        ekey = "epoch" if rotate else "swaps"
        sample_keys = ROTATE_SAMPLE_KEYS if rotate else SAMPLE_KEYS

        # the switch log: swaps (epochs) rising, first steps from 0 and not falling, every v in
        # [2, p-2]; rotate mode: every v is its epoch's own
        firsts: list[int] = []
        log: list[tuple[int, int]] = []  # (swaps, v)
        for s in switches:
            if not isinstance(s, dict):
                return False
            e, first, vh = _int(s[ekey]), _int(s["first_step"]), s["v"]
            if not isinstance(vh, str) or not _HEXV.fullmatch(vh):
                return False
            v = int(vh, 16)
            if e < 0 or not 2 <= v <= p - 2 or not 0 <= first < steps:
                return False
            if rotate and (e >= MAX_EPOCH or v != derive.derive_v(kseed, e, p)):
                return False
            if log and (e <= log[-1][0] or first < firsts[-1]):
                return False
            firsts.append(first)
            log.append((e, v))
        if firsts[0] != 0:
            return False
        if not rotate and not c["started_live"] and log[0] != (0, v0):  # R-P5: cold = v_0
            return False

        def in_force(t: int) -> tuple[int, int]:
            return log[bisect.bisect_right(firsts, t) - 1]

        digests: dict[tuple[int, int], int] = {}

        def h_of(e: int, v: int, b: int) -> int:
            if (e, b) not in digests:
                digests[(e, b)] = derive.digest(pow(v, b, p))
            return digests[(e, b)]

        # the 64 samples, at the indices the commitment draws
        acc = 0
        for s, x in zip(samples, sample_indices(seed, xor_hex, work), strict=True):
            if not isinstance(s, dict) or not sample_keys <= s.keys() or _int(s["index"]) != x:
                return False
            cc, t = divmod(x, steps)
            b = _int(s["b"])
            if b != derive.chain_start(seed, work, chains, cc) + t:
                return False
            e, v = in_force(t)
            h = _hex40(s["digest"])
            if _int(s[ekey]) != e or h_of(e, v, b) != h:
                return False
            acc ^= h
        if work <= SAMPLE_K and acc != xor:  # every try is sampled: the commitment is checkable
            return False

        # every reported match: a real match under the v in force at its step, each claimed once
        claimed: set[tuple[int, int, int]] = set()
        # solved_matches (rotate results, optional): owners the task skipped because its solved
        # mask said so; each is checked exactly like a match, under the same cap, and none may
        # also be a match
        skipped = res.get("solved_matches", [])
        if not isinstance(skipped, list) or len(skipped) > MAX_MATCHES:
            return False
        for m in [*matches, *skipped]:
            if not isinstance(m, dict) or m.get("type") != "hit":
                return False
            b, i, j = _int(m["b"]), _int(m["group"]), _int(m["key"])
            if not lo <= b < lo + work or not 1 <= i <= c["groups"] or not 1 <= j <= sizes[i - 1]:
                return False
            if (b, i, j) in claimed:
                return False
            claimed.add((b, i, j))
            e, v = in_force((b - lo) % steps)
            h = _hex40(m["digest"])
            if _int(m[ekey]) != e or h_of(e, v, b) != h:
                return False
            if derive.low(h ^ derive.key(kseed, i, j), d):
                return False
        return True
    except Exception:  # noqa: BLE001 - a hostile or garbled result is a failed check, not a crash
        return False


def find_spec(result_dir: Path) -> Path | None:
    """The run's ``fleet_spec.json`` in one of the ``SPEC_LEVELS`` directories above
    ``result_dir`` (``result_dir`` itself holds the machine's files and is never searched)."""
    for parent in list(Path(result_dir).resolve().parents)[:SPEC_LEVELS]:
        f = parent / SPEC_FILE
        if f.is_file():
            return f
    return None


def spec_tasks(path: Path) -> list[dict[str, Any]]:
    """The spec's tasks as ``{"task_id": str, "overrides": [str], "seed": int}``. Raises
    RuntimeError when the file is unreadable or malformed: the laptop's own file, so a fault on
    this side, never the machine's."""
    try:
        tasks = json.loads(Path(path).read_text())["tasks"]
        out = []
        for t in tasks:
            tid, ov, seed = t["task_id"], t["overrides"], t["seed"]
            if not isinstance(tid, str) or not isinstance(ov, list) or isinstance(seed, bool):
                raise TypeError("a task is malformed")
            if not isinstance(seed, int) or not all(isinstance(o, str) for o in ov):
                raise TypeError("a task is malformed")
            out.append({"task_id": tid, "overrides": ov, "seed": seed})
        return out
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"{path} is unreadable ({type(e).__name__}: {e})") from None


def named_task(result_dir: Path) -> str | None:
    """The task id ``result_dir`` names: ``.../<task_id>-<attempt>-<uuid8>/files`` (the loop's
    staging) or ``.../tasks/<task_id>`` (a kept output)."""
    d = Path(result_dir).resolve()
    if d.name == "files":
        m = _STAGING.fullmatch(d.parent.name)
        return m.group(1) if m else None
    if d.parent.name == "tasks":
        return d.name
    return None


def check(result_dir: Path) -> bool:
    """The lab's verifier entry point: True iff ``result_dir/result.json`` checks out (and, when
    the run spec is reachable, is the assigned task's). Raises only for an unreadable spec."""
    spec = find_spec(result_dir)
    tasks = spec_tasks(spec) if spec is not None else None
    try:
        path = Path(result_dir) / "result.json"
        if path.stat().st_size > MAX_RESULT_BYTES:
            return False
        res = json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return False
    return check_result(res, tasks, named_task(result_dir) if tasks is not None else None)
