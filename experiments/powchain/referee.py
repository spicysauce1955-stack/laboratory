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

``public = {"swaps": e, "v": hex(v_e)}``; ``done`` once every group is solved. The function is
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
MAX_B = 1 << 63  # every task's exponents are below 2^63 (powchain.validate); bounds a pow's cost
_HEX40 = re.compile(r"[0-9a-f]{40}")


class Context:
    """What the run's parameters fix: p, v_0, the group sizes, D and the key seed. A plain class,
    not a dataclass: the file may be loaded by a path without being registered in
    ``sys.modules`` (the lab now registers it, but this keeps working either way), and a
    ``@dataclass`` with postponed annotations looks its module up there (and crashes)."""

    __slots__ = ("p", "v0", "sizes", "difficulty", "key_seed")

    def __init__(
        self, p: int, v0: int, sizes: tuple[int, ...], difficulty: int, key_seed: int
    ) -> None:
        self.p, self.v0, self.sizes = p, v0, sizes
        self.difficulty, self.key_seed = difficulty, key_seed

    @property
    def groups(self) -> int:
        return len(self.sizes)


_PRIMES: dict[int, int] = {}
_CONTEXTS: dict[tuple[int, int, int, str, int], Context] = {}


def _int_param(name: str, raw: object) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"referee param {name} must be a decimal integer, got {raw!r}")
    try:
        return int(str(raw).strip(), 10)
    except ValueError:
        raise ValueError(f"referee param {name} must be a decimal integer, got {raw!r}") from None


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
    cache_key = (pseed, kseed, groups, size_spec, d)
    ctx = _CONTEXTS.get(cache_key)
    if ctx is None:
        p = _PRIMES.get(pseed)
        if p is None:
            p = _PRIMES[pseed] = derive.derive_prime(pseed)
        sizes = tuple(derive.group_sizes(kseed, groups, size_spec))
        ctx = _CONTEXTS[cache_key] = Context(p, derive.derive_v0(kseed, p), sizes, d, kseed)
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


def referee(
    state: dict[str, Any] | None, messages: list[dict[str, Any]], params: dict[str, Any]
) -> dict[str, Any]:
    """The lab's referee entry point (spec 3.2): ``(None, [], params)`` gives the initial state,
    then one call per batch of messages, in arrival order."""
    ctx = context(params)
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
