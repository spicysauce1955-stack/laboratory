"""The powchain referee (spec 2.3, the contract of 3.2). Standard library only: the lab loads this
file by path and calls :func:`referee` inside its fleet loop on the laptop.

A message's ``payload`` is a task's ``hit`` line, ``{"type": "hit", "swaps": e, "b", "group": i,
"key": j, "digest": <40 hex>, ...}``: "under v_e, exponent b gave a digest that matches key
K^i_j in its last D bits". Every claim is recomputed (one ``pow`` and two SHA-1s) and judged:

* ``ignored``: the payload is not a hit;
* ``invalid``: malformed, names a v not published yet (``swaps`` > current), or not a match under
  the v it names (``h = SHA-1(<v_swaps^b mod p>)`` must equal ``digest`` and agree with K^i_j in
  its last D bits, ``1 <= i <= N``, ``1 <= j <= M_i``, ``1 <= b < 2^63``);
* ``stale``: a match under an older v;
* the matches under the current v are taken in ``(b, i, j)`` order (one poll pass counts as
  simultaneous): a ``(b, i, j)`` already seen under this v is a ``duplicate``, one on a solved
  group is ``already_solved``, the first on an open group is ``accepted`` (solution e+1: the group
  closes and v <- y = v_e^b mod p), and every later one of the same call is ``stale`` (v moved).

``public = {"swaps": e, "v": hex(v_e)}``; ``done`` once every group is solved.

**Rotate mode** (``v_mode=rotate``; chain mode, the default, is untouched): every epoch
has its own v that never repeats (``derive.derive_v``) and the hit's ``epoch`` e names the v in
force, ``v_e``. A claim
is recomputed under that v (one ``pow``, two SHA-1s) and judged ``ignored`` (not a hit),
``invalid`` (malformed, ``e`` < 0 or absurd, out-of-range i/j/b, or not a match under the v its
epoch names, so also a real match claimed under the wrong epoch), ``duplicate`` (the same
``(e, b, i, j)`` as an earlier claim of the same call, or as the accepted solution of its group),
``already_solved`` or ``accepted`` (the first on an open group). Claims of one call are taken in
``(e, b, i, j)`` order, so the reply does not depend on arrival order inside a pass; nothing is
ever ``stale`` and accepting does not change what anyone searches. The state keeps the open set
and each group's accepted solution ``{n, group, key, epoch, b, digest, ...}``; ``public =
{"mode": "rotate", "solved": n, "solved_hex": hex(mask)}`` (bit i-1 of the mask = group i solved);
``done`` once no group is open. The function is
pure: the same (state, messages, params) give the same reply, and the input is never mutated. p,
v_0 and the group sizes are cached per run parameters (deriving p takes 1-3 s); that cache
changes no output. Keys are computed when needed (one SHA-1), never held.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any


def _own_derive() -> ModuleType:
    """This directory's ``derive.py``. The lab loads referees and verifiers by path into one
    process, where another workload's ``derive`` (modmult has one) may already be imported:
    plain ``import derive`` would hand back that one. Loaded under its own name when needed, so
    it never shadows anyone else's ``derive`` either."""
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

VERDICTS = ("accepted", "stale", "already_solved", "invalid", "duplicate", "ignored")
PARAM_KEYS = ("difficulty", "groups", "group_size", "prime_seed", "key_seed")
MODE_KEYS = ("v_mode", "rotate_s")  # optional: chain / 30 when absent
RVERDICTS = ("accepted", "already_solved", "invalid", "duplicate", "ignored")
MAX_EPOCH = 1 << 40
MAX_B = 1 << 63  # every task's exponents are below 2^63 (powchain.validate); bounds a pow's cost
_HEX40 = re.compile(r"[0-9a-f]{40}")


class Context:
    """What the run's parameters fix: p, v_0, the group sizes, D and the key seed. A plain class,
    not a dataclass: the file may be loaded by a path without being registered in
    ``sys.modules`` (the lab now registers it, but this keeps working either way), and a
    ``@dataclass`` with postponed annotations looks its module up there (and crashes)."""

    __slots__ = ("p", "v0", "sizes", "difficulty", "key_seed", "v_mode", "rotate_s")

    def __init__(
        self, p: int, v0: int, sizes: tuple[int, ...], difficulty: int, key_seed: int,
        v_mode: str = "chain", rotate_s: int = 0,
    ) -> None:
        self.p, self.v0, self.sizes = p, v0, sizes
        self.difficulty, self.key_seed = difficulty, key_seed
        self.v_mode, self.rotate_s = v_mode, rotate_s

    @property
    def groups(self) -> int:
        return len(self.sizes)


_PRIMES: dict[int, int] = {}
_CONTEXTS: dict[tuple[int, int, int, str, int, str, int], Context] = {}


def _int_param(name: str, raw: object) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"referee param {name} must be a decimal integer, got {raw!r}")
    try:
        return int(str(raw).strip(), 10)
    except ValueError:
        raise ValueError(f"referee param {name} must be a decimal integer, got {raw!r}") from None


def mode_params(params: dict[str, Any]) -> tuple[str, int]:
    """(v_mode, rotate_s) from the run's params; (``chain``, 0) in chain mode, where rotate_s is
    not looked at (chain mode accepts exactly what it always did). Raises ValueError."""
    mode = str(params.get("v_mode", "chain")).strip()
    if mode not in derive.V_MODES:
        raise ValueError(f"referee param v_mode must be one of {derive.V_MODES}")
    if mode == "chain":
        return "chain", 0
    rotate_s = _int_param("rotate_s", params.get("rotate_s", derive.DEFAULT_ROTATE_S))
    if not 1 <= rotate_s <= derive.MAX_ROTATE_S:
        raise ValueError(f"referee param rotate_s must be in 1..{derive.MAX_ROTATE_S}")
    return mode, rotate_s


def context(params: dict[str, Any]) -> Context:
    """The run's :class:`Context` from its params (strings, as the lab passes them; other keys
    are ignored). Raises ValueError on a missing or bad value: a local fault, the run stops."""
    missing = [k for k in PARAM_KEYS if k not in params]
    if missing:
        raise ValueError(f"referee params lack {', '.join(missing)}")
    d = _int_param("difficulty", params["difficulty"])
    groups = _int_param("groups", params["groups"])
    pseed = _int_param("prime_seed", params["prime_seed"])
    kseed = _int_param("key_seed", params["key_seed"])
    size_spec = str(params["group_size"]).strip()
    if not 1 <= d <= derive.MAX_DIFFICULTY:
        raise ValueError(f"referee param difficulty must be in 1..{derive.MAX_DIFFICULTY}")
    if groups < 1 or pseed < 0 or kseed < 0:
        raise ValueError("referee params: groups must be >= 1, the seeds >= 0")
    derive.parse_group_size(size_spec)  # ValueError on a bad spec
    v_mode, rotate_s = mode_params(params)
    cache_key = (pseed, kseed, groups, size_spec, d, v_mode, rotate_s)
    ctx = _CONTEXTS.get(cache_key)
    if ctx is None:
        p = _PRIMES.get(pseed)
        if p is None:
            p = _PRIMES[pseed] = derive.derive_prime(pseed)
        sizes = tuple(derive.group_sizes(kseed, groups, size_spec))
        ctx = _CONTEXTS[cache_key] = Context(
            p, derive.derive_v0(kseed, p), sizes, d, kseed, v_mode, rotate_s)
    return ctx


def _hex(v: int) -> str:
    return f"{v:x}"


def initial_state(ctx: Context) -> dict[str, Any]:
    v0 = _hex(ctx.v0)
    return {"swaps": 0, "v": v0, "open": list(range(1, ctx.groups + 1)), "vs": [v0],
            "solutions": [], "seen": [], "counts": dict.fromkeys(VERDICTS, 0)}


def _copy_state(state: dict[str, Any]) -> dict[str, Any]:
    """A copy sharing nothing mutable with ``state`` (strings and ints are shared)."""
    return {
        "swaps": state["swaps"], "v": state["v"], "open": list(state["open"]),
        "vs": list(state["vs"]), "solutions": [dict(s) for s in state["solutions"]],
        "seen": [list(x) for x in state["seen"]],
        "counts": {k: state["counts"].get(k, 0) for k in VERDICTS},
    }


def _verdict(verdict: str, why: str) -> dict[str, str]:
    return {"verdict": verdict, "why": why}


def check_claim(
    ctx: Context, payload: dict[str, Any], current: int, v_of: Callable[[int], int]
) -> tuple[tuple[int, int, int, int], int, int] | str:
    """``((swaps, b, i, j), y, h)`` when the hit is a real match under the v it names (``v_of``
    maps a swap number <= ``current`` to its v), else why not. Cheap checks first, one ``pow``
    last. The reasons never echo a claimed value (untrusted input)."""
    vals = []
    for k in ("swaps", "b", "group", "key"):
        x = payload.get(k)
        if isinstance(x, bool) or not isinstance(x, int):
            return f"malformed hit: {k} is not an integer"
        vals.append(x)
    swaps, b, i, j = vals
    dg = payload.get("digest")
    if not isinstance(dg, str) or not _HEX40.fullmatch(dg):
        return "malformed hit: digest is not 40 lowercase hex digits"
    if swaps < 0:
        return "swaps is negative"
    if swaps > current:
        return f"swaps is ahead of the current {current}: that v was never published"
    if not 1 <= b < MAX_B:
        return "b out of range [1, 2^63)"
    if not 1 <= i <= ctx.groups:
        return f"group out of range 1..{ctx.groups}"
    if not 1 <= j <= ctx.sizes[i - 1]:
        return f"key out of range 1..{ctx.sizes[i - 1]} for group {i}"
    claimed = int(dg, 16)
    if derive.low(claimed ^ derive.key(ctx.key_seed, i, j), ctx.difficulty):
        return f"digest does not match key ({i}, {j}) in its last {ctx.difficulty} bits"
    y = pow(v_of(swaps), b, ctx.p)
    h = derive.digest(y)
    if h != claimed:
        return f"digest is not SHA-1 of v^b under swaps {swaps}"
    return (swaps, b, i, j), y, h


def _mask(solved: list[int]) -> int:
    m = 0
    for i in solved:
        m |= 1 << (i - 1)
    return m


def rotate_initial_state(ctx: Context) -> dict[str, Any]:
    return {"mode": "rotate", "open": list(range(1, ctx.groups + 1)), "solutions": [],
            "counts": dict.fromkeys(RVERDICTS, 0)}


def _copy_rotate_state(state: dict[str, Any]) -> dict[str, Any]:
    try:
        if state["mode"] != "rotate":
            raise KeyError("mode")
        return {"mode": "rotate", "open": list(state["open"]),
                "solutions": [dict(s) for s in state["solutions"]],
                "counts": {k: state["counts"].get(k, 0) for k in RVERDICTS}}
    except (KeyError, TypeError, AttributeError):
        raise ValueError("referee state is not a rotate-mode state (other params?)") from None


def check_rotate_claim(
    ctx: Context, payload: dict[str, Any]
) -> tuple[tuple[int, int, int, int], int] | str:
    """``((epoch, b, i, j), h)`` when the hit is a real match under ``v_epoch``, else why
    not. Cheap checks first, one ``pow`` last; reasons never echo a claimed value."""
    vals = []
    for k in ("epoch", "b", "group", "key"):
        x = payload.get(k)
        if isinstance(x, bool) or not isinstance(x, int):
            return f"malformed hit: {k} is not an integer"
        vals.append(x)
    e, b, i, j = vals
    dg = payload.get("digest")
    if not isinstance(dg, str) or not _HEX40.fullmatch(dg):
        return "malformed hit: digest is not 40 lowercase hex digits"
    if not 0 <= e < MAX_EPOCH:
        return "epoch out of range [0, 2^40)"
    if not 1 <= b < MAX_B:
        return "b out of range [1, 2^63)"
    if not 1 <= i <= ctx.groups:
        return f"group out of range 1..{ctx.groups}"
    if not 1 <= j <= ctx.sizes[i - 1]:
        return f"key out of range 1..{ctx.sizes[i - 1]} for group {i}"
    claimed = int(dg, 16)
    if derive.low(claimed ^ derive.key(ctx.key_seed, i, j), ctx.difficulty):
        return f"digest does not match key ({i}, {j}) in its last {ctx.difficulty} bits"
    h = derive.digest(pow(derive.derive_v(ctx.key_seed, e, ctx.p), b, ctx.p))
    if h != claimed:
        return "digest is not SHA-1 of v^b under the v of the named epoch"
    return (e, b, i, j), h


def _referee_rotate(
    ctx: Context, state: dict[str, Any] | None, messages: list[dict[str, Any]]
) -> dict[str, Any]:
    st = rotate_initial_state(ctx) if state is None else _copy_rotate_state(state)
    out: list[dict[str, str] | None] = [None] * len(messages)
    valid: list[tuple[tuple[int, int, int, int], int, int]] = []  # claim, message index, h
    for k, m in enumerate(messages):
        payload = m.get("payload") if isinstance(m, dict) else None
        if not isinstance(payload, dict) or payload.get("type") != "hit":
            out[k] = _verdict("ignored", "not a hit")
            continue
        res = check_rotate_claim(ctx, payload)
        if isinstance(res, str):
            out[k] = _verdict("invalid", res)
        else:
            valid.append((res[0], k, res[1]))
    def order(c: tuple[tuple[int, int, int, int], int, int]) -> tuple[Any, ...]:
        # (e, b, i, j), then who sent it, so even identical claims from different messages are
        # judged in an order that does not depend on arrival (the winner's sender is recorded)
        m = messages[c[1]]
        return (c[0], *(str(m.get(f)) for f in ("received_at", "task_id", "attempt", "machine",
                                                "seq")))

    valid.sort(key=order)
    won = {s["group"]: (s["epoch"], s["b"], s["group"], s["key"]) for s in st["solutions"]}
    open_groups = set(st["open"])
    seen: set[tuple[int, int, int, int]] = set()
    for claim, k, h in valid:
        e, b, i, j = claim
        if claim in seen or won.get(i) == claim:
            out[k] = _verdict("duplicate", "the same (epoch, b, group, key) was claimed before")
        elif i not in open_groups:
            out[k] = _verdict("already_solved", f"group {i} is already solved")
        else:
            m = messages[k]
            st["solutions"].append({
                "n": len(st["solutions"]) + 1, "group": i, "key": j, "epoch": e, "b": b,
                "digest": f"{h:040x}", "task_id": m.get("task_id"), "attempt": m.get("attempt"),
                "machine": m.get("machine"), "received_at": m.get("received_at"),
            })
            won[i] = claim
            open_groups.discard(i)
            out[k] = _verdict("accepted", f"solution {len(st['solutions'])}: group {i}, key {j}")
        seen.add(claim)
    st["open"] = sorted(open_groups)
    verdicts = [v for v in out if v is not None]
    for v in verdicts:
        st["counts"][v["verdict"]] += 1
    c = st["counts"]
    done = not st["open"]
    solved = len(st["solutions"])
    mask = _mask([s["group"] for s in st["solutions"]])
    return {
        "state": st,
        "public": {"mode": "rotate", "solved": solved, "solved_hex": f"{mask:x}"},
        "verdicts": verdicts,
        "done": done,
        "reason": f"all {ctx.groups} groups solved" if done else "",
        "summary": {"solved": solved, "groups": ctx.groups, "already_solved": c["already_solved"],
                    "invalid": c["invalid"], "duplicate": c["duplicate"]},
    }


def referee(
    state: dict[str, Any] | None, messages: list[dict[str, Any]], params: dict[str, Any]
) -> dict[str, Any]:
    """The lab's referee entry point (spec 3.2): ``(None, [], params)`` gives the initial state,
    then one call per batch of messages, in arrival order."""
    ctx = context(params)
    if ctx.v_mode == "rotate":
        return _referee_rotate(ctx, state, messages)
    if isinstance(state, dict) and state.get("mode") == "rotate":
        raise ValueError("referee state is a rotate-mode state but the params say chain")
    st = initial_state(ctx) if state is None else _copy_state(state)
    if st["vs"][0] != _hex(ctx.v0):
        raise ValueError("referee state does not start at this run's v_0 (other params?)")
    e = st["swaps"]
    parsed: dict[int, int] = {}

    def v_of(f: int) -> int:
        if f not in parsed:
            parsed[f] = int(st["vs"][f], 16)
        return parsed[f]

    out: list[dict[str, str] | None] = [None] * len(messages)
    under_current: list[tuple[tuple[int, int, int], int, int, int]] = []  # (b,i,j), index, y, h
    for k, m in enumerate(messages):
        payload = m.get("payload") if isinstance(m, dict) else None
        if not isinstance(payload, dict) or payload.get("type") != "hit":
            out[k] = _verdict("ignored", "not a hit")
            continue
        res = check_claim(ctx, payload, e, v_of)
        if isinstance(res, str):
            out[k] = _verdict("invalid", res)
            continue
        (swaps, b, i, j), y, h = res
        if swaps < e:
            out[k] = _verdict("stale", f"a match under swaps {swaps}; the current is {e}")
        else:
            under_current.append(((b, i, j), k, y, h))

    under_current.sort(key=lambda c: c[0])  # (b, i, j); stable, so equal claims keep arrival
    seen = {(x[0], x[1], x[2]) for x in st["seen"]}
    open_groups = set(st["open"])
    accepted: int | None = None
    for (b, i, j), k, y, h in under_current:
        if accepted is not None:
            out[k] = _verdict("stale", f"a match under swaps {e}, but solution {accepted} was "
                                       "accepted earlier in this batch")
        elif (b, i, j) in seen:
            out[k] = _verdict("duplicate", f"(b, group, key) already seen under swaps {e}")
        elif i not in open_groups:
            seen.add((b, i, j))
            st["seen"].append([b, i, j])
            out[k] = _verdict("already_solved", f"group {i} is already solved")
        else:
            accepted = e + 1
            m = messages[k]
            st["solutions"].append({
                "n": accepted, "group": i, "key": j, "b": b, "v_before": st["v"], "y": _hex(y),
                "digest": f"{h:040x}", "task_id": m.get("task_id"), "attempt": m.get("attempt"),
                "machine": m.get("machine"), "received_at": m.get("received_at"),
            })
            open_groups.discard(i)
            st.update(swaps=accepted, v=_hex(y), open=sorted(open_groups), seen=[])
            st["vs"].append(st["v"])
            out[k] = _verdict("accepted", f"solution {accepted}: group {i}, key {j}")

    verdicts = [v for v in out if v is not None]
    for v in verdicts:
        st["counts"][v["verdict"]] += 1
    c = st["counts"]
    done = not st["open"]
    return {
        "state": st,
        "public": {"swaps": st["swaps"], "v": st["v"]},
        "verdicts": verdicts,
        "done": done,
        "reason": f"all {ctx.groups} groups solved" if done else "",
        "summary": {"solved": len(st["solutions"]), "groups": ctx.groups, "stale": c["stale"],
                    "already_solved": c["already_solved"], "invalid": c["invalid"],
                    "duplicate": c["duplicate"]},
    }
