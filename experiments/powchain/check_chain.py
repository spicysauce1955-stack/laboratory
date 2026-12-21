"""Re-check a finished powchain live run from v_0 (spec 2.3: "anyone can re-check a finished run
from (p, v_0, the keys)").

    python check_chain.py runs/<run_id> [difficulty=D groups=N group_size=M prime_seed=S key_seed=K
                                         v_mode=chain|rotate rotate_s=S]

Reads ``live/state.json``, as the lab's fleet loop (``lab.fleet.live.LiveRun``) writes it: the
referee's own state is under ``referee_state`` (``state`` in files from before that name), and
``params`` holds the run params the referee was called with. Also reads every
``tasks/<task_id>/result.json``. The run parameters are, in rising precedence: the task results'
(which must agree), the state file's ``params``, then any given as ``key=value``; a task that
ran with other params than the chain's is an error. Checks:

* the solutions, re-derived from v_0 alone: solution n is ``(i, j, b)`` with ``v_n = v_{n-1}^b
  mod p``, its digest is SHA-1 of v_n and matches key K^i_j in its last D bits, group i was open
  (each group solved once), and the referee's ``vs``/``v``/``swaps``/``open`` agree; N solutions
  iff the run is ``done``;
* every v in every task's switch log is the chain's v for that swap number (``foreign_v``
  otherwise): the half of ruling R-P5 the per-task verifier cannot do.

**Rotate mode** (the state file's ``referee_state`` has ``"mode": "rotate"``; the run params say
``v_mode=rotate``, absent = chain): there is no chain to follow. Every accepted solution
``(epoch, b, group, key)`` is re-derived under its epoch's own v (``derive.derive_v``, never
repeating), its digest must match the key and the stored one, every group is solved exactly once,
``open``/``done``/``public`` must agree with the solutions, and every v in every task's switch log
must be its epoch's (``foreign_v`` entries then carry ``epoch``). The output gains ``"mode":
"rotate"`` (chain-mode output is unchanged and carries no ``mode``).

Prints ``{"ok", "solutions", "errors", "foreign_v", "tasks_checked"}`` as JSON (``solutions`` =
how many re-derived cleanly from v_0); exit 0 when ok, else 1. Standard library only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import derive
import referee as ref

PARAM_KEYS = ref.PARAM_KEYS
MODE_KEYS = ref.MODE_KEYS
USAGE = ("usage: python check_chain.py runs/<run_id> "
         "[difficulty=D groups=N group_size=M prime_seed=S key_seed=K "
         "v_mode=chain|rotate rotate_s=S]")


def _int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("not an integer")
    return v


def _hexint(v: object) -> int:
    if not isinstance(v, str) or not v or len(v) > 512:
        raise ValueError("not a hex number")
    return int(v, 16)


def _norm(params: dict[str, Any]) -> dict[str, str]:
    """Params compared by value: '08' and 8 are the same difficulty."""
    out = {}
    for k, v in params.items():
        out[k] = str(v).strip() if k in ("group_size", "v_mode") else str(int(str(v).strip(), 10))
    return out


def _eff(params: dict[str, str]) -> dict[str, str]:
    """What the run was configured as: the run params plus its mode (chain unless said so, and
    then the default period when ``rotate_s`` is absent)."""
    mode, rotate_s = ref.mode_params(params)
    return {**{k: params[k] for k in PARAM_KEYS}, "v_mode": mode, "rotate_s": str(rotate_s)}


def _tasks(run_dir: Path, errors: list[str]) -> list[tuple[str, dict[str, Any]]]:
    tdir = run_dir / "tasks"
    out = []
    for d in sorted(tdir.iterdir()) if tdir.is_dir() else []:
        f = d / "result.json"
        if not f.is_file():
            continue
        try:
            res = json.loads(f.read_text())
            if not isinstance(res, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as e:
            errors.append(f"task {d.name}: unreadable result.json ({type(e).__name__})")
            continue
        out.append((d.name, res))
    return out


def _params(
    tasks: list[tuple[str, dict[str, Any]]], recorded: object, given: dict[str, str],
    errors: list[str],
) -> dict[str, str] | None:
    per_task: dict[str, dict[str, str]] = {}
    for tid, res in tasks:
        try:
            per_task[tid] = _norm({k: res[k] for k in (*PARAM_KEYS, *MODE_KEYS)
                                   if k in res or k in PARAM_KEYS})
        except (KeyError, ValueError):
            errors.append(f"task {tid}: result.json does not name the run params")
    distinct = {tuple(sorted(p.items())) for p in per_task.values()}
    from_tasks = dict(distinct.pop()) if len(distinct) == 1 else {}
    from_state: dict[str, str] = {}
    if isinstance(recorded, dict):
        try:
            from_state = _norm({k: recorded[k] for k in (*PARAM_KEYS, *MODE_KEYS)
                                if k in recorded})
        except ValueError:
            errors.append("live/state.json: params holds a value that is not a run param")
    params = {**from_tasks, **from_state, **_norm(given)}
    missing = [k for k in PARAM_KEYS if k not in params]
    if missing:
        why = ("the tasks disagree" if len(distinct) > 1
               else "neither the state file nor a task result names them")
        errors.append(f"params unknown ({', '.join(missing)}): {why}; pass them as key=value")
        return None
    try:
        want = _eff(params)
        for tid, p in per_task.items():
            if _eff(p) != want:
                errors.append(f"task {tid} ran with other params than the chain's")
    except ValueError as e:
        errors.append(str(e))
        return None
    return params


def check_run(run_dir: Path, params: dict[str, str] | None = None) -> dict[str, Any]:
    run_dir = Path(run_dir)
    errors: list[str] = []
    foreign: list[dict[str, Any]] = []
    tasks = _tasks(run_dir, errors)

    rotate_run = False

    def result(good: int = 0) -> dict[str, Any]:
        out = {"ok": not errors and not foreign, "solutions": good, "errors": errors,
               "foreign_v": foreign, "tasks_checked": len(tasks)}
        if rotate_run:
            out = {"ok": out["ok"], "mode": "rotate", **{k: out[k] for k in list(out)[1:]}}
        return out

    try:
        doc = json.loads((run_dir / "live" / "state.json").read_text())
        st = doc["referee_state"] if "referee_state" in doc else doc["state"]
        rotate_run = isinstance(st, dict) and st.get("mode") == "rotate"
        sols = st["solutions"]
        vs_raw = [] if rotate_run else st["vs"]
        if not isinstance(vs_raw, list) or (not vs_raw and not rotate_run) \
                or not isinstance(sols, list):
            raise ValueError("vs/solutions are not lists")
    except (OSError, ValueError, KeyError, TypeError) as e:
        errors.append(f"live/state.json unreadable ({type(e).__name__}: {e})")
        return result()
    run_params = _params(tasks, doc.get("params"), dict(params or {}), errors)
    if run_params is None:
        return result()
    try:
        ctx = ref.context(run_params)
    except ValueError as e:
        errors.append(str(e))
        return result()
    p, n_groups, d = ctx.p, ctx.groups, ctx.difficulty
    if rotate_run != (ctx.v_mode == "rotate"):
        errors.append(f"the state file is a {'rotate' if rotate_run else 'chain'}-mode state but "
                      f"the run params say v_mode={ctx.v_mode}")
        return result()
    if rotate_run:
        return _check_rotate(ctx, st, doc, tasks, errors, foreign, result)

    # the chain, re-derived from v_0 with each solution's own b
    try:
        vs = [_hexint(x) for x in vs_raw]
    except ValueError:
        errors.append("vs holds a value that is not a hex number")
        vs = []
    if not vs or vs[0] != ctx.v0:
        errors.append("the chain does not start at these params' v_0")
    chain, solved, good, v = [ctx.v0], set(), 0, ctx.v0
    for n, s in enumerate(sols, 1):
        before = len(errors)
        try:
            i, j, b = _int(s["group"]), _int(s["key"]), _int(s["b"])
            if _int(s["n"]) != n:
                errors.append(f"solution {n}: numbered {s['n']}")
            if not 1 <= b < ref.MAX_B:
                errors.append(f"solution {n}: b out of range")
                break
            y = pow(v, b, p)
            h = derive.digest(y)
            if not 1 <= i <= n_groups:
                errors.append(f"solution {n}: group out of range 1..{n_groups}")
            elif i in solved:
                errors.append(f"solution {n}: group {i} solved twice")
            elif not 1 <= j <= ctx.sizes[i - 1]:
                errors.append(f"solution {n}: key out of range for group {i}")
            elif derive.low(h ^ derive.key(ctx.key_seed, i, j), d):
                errors.append(f"solution {n}: SHA-1 of v^b does not match key ({i}, {j})")
            if _hexint(s["v_before"]) != v:
                errors.append(f"solution {n}: v_before is not v_{n - 1}")
            if _hexint(s["y"]) != y:
                errors.append(f"solution {n}: y is not v_{n - 1}^b mod p")
            if _hex40(s["digest"]) != h:
                errors.append(f"solution {n}: digest is not SHA-1 of y")
            if n < len(vs) and vs[n] != y:
                errors.append(f"vs[{n}] is not solution {n}'s y")
        except (KeyError, TypeError, ValueError) as e:
            errors.append(f"solution {n}: malformed ({type(e).__name__})")
            break
        solved.add(i)
        chain.append(y)
        v = y
        good += len(errors) == before
    if len(vs) != len(sols) + 1:
        errors.append(f"vs has {len(vs)} values for {len(sols)} solutions")
    if st.get("swaps") != len(sols):
        errors.append(f"swaps is {st.get('swaps')!r} after {len(sols)} solutions")
    try:
        if _hexint(st.get("v")) != v:
            errors.append("the state's v is not the last solution's y")
    except ValueError:
        errors.append("the state's v is not a hex number")
    if st.get("open") != sorted(set(range(1, n_groups + 1)) - solved):
        errors.append("the open groups are not the ones without a solution")
    done = doc.get("done")
    if not isinstance(done, bool) or done != (len(solved) == n_groups == len(sols)):
        errors.append(f"done is {done!r} with {len(sols)} of {n_groups} groups solved")

    # every v a task worked under is the chain's v for that swap number
    for tid, res in tasks:
        sw = res.get("switches")
        if not isinstance(sw, list) or not sw:
            errors.append(f"task {tid}: no switch log")
            continue
        for s in sw:
            swaps = s.get("swaps") if isinstance(s, dict) else None
            vh = s.get("v") if isinstance(s, dict) else None
            try:
                ok = 0 <= _int(swaps) < len(chain) and chain[_int(swaps)] == _hexint(vh)
            except ValueError:
                ok = False
            if not ok:
                foreign.append({"task": tid, "swaps": swaps if isinstance(swaps, int) else None,
                                "v_head": vh[:16] if isinstance(vh, str) else None})
    return result(good)


def _check_rotate(
    ctx: ref.Context, st: dict[str, Any], doc: dict[str, Any],
    tasks: list[tuple[str, dict[str, Any]]], errors: list[str], foreign: list[dict[str, Any]],
    result: Any,
) -> dict[str, Any]:
    """The rotate-mode checks (see the module docstring); each solution stands alone."""
    p, n_groups, d = ctx.p, ctx.groups, ctx.difficulty
    sols = st["solutions"]
    solved: set[int] = set()
    good = 0
    for n, s in enumerate(sols, 1):
        before = len(errors)
        try:
            i, j, b, e = _int(s["group"]), _int(s["key"]), _int(s["b"]), _int(s["epoch"])
            if _int(s["n"]) != n:
                errors.append(f"solution {n}: numbered {s['n']}")
            if not 1 <= b < ref.MAX_B or not 0 <= e < ref.MAX_EPOCH:
                errors.append(f"solution {n}: b or epoch out of range")
                break
            h = derive.digest(pow(derive.derive_v(ctx.key_seed, e, p), b, p))
            if not 1 <= i <= n_groups:
                errors.append(f"solution {n}: group out of range 1..{n_groups}")
            elif i in solved:
                errors.append(f"solution {n}: group {i} solved twice")
            elif not 1 <= j <= ctx.sizes[i - 1]:
                errors.append(f"solution {n}: key out of range for group {i}")
            elif derive.low(h ^ derive.key(ctx.key_seed, i, j), d):
                errors.append(f"solution {n}: SHA-1 of v_{e}^b does not match key ({i}, {j})")
            if _hex40(s["digest"]) != h:
                errors.append(f"solution {n}: digest is not SHA-1 of v_{e}^b")
        except (KeyError, TypeError, ValueError) as ex:
            errors.append(f"solution {n}: malformed ({type(ex).__name__})")
            break
        solved.add(i)
        good += len(errors) == before
    if st.get("open") != sorted(set(range(1, n_groups + 1)) - solved):
        errors.append("the open groups are not the ones without a solution")
    done = doc.get("done")
    if not isinstance(done, bool) or done != (len(solved) == n_groups == len(sols)):
        errors.append(f"done is {done!r} with {len(sols)} of {n_groups} groups solved")
    mask = sum(1 << (i - 1) for i in solved if 1 <= i <= n_groups)
    if doc.get("public") != {"mode": "rotate", "solved": len(sols), "solved_hex": f"{mask:x}"}:
        errors.append("public does not say which groups the solutions solve")

    # every v a task worked under is the epoch's own
    for tid, res in tasks:
        sw = res.get("switches")
        if not isinstance(sw, list) or not sw:
            errors.append(f"task {tid}: no switch log")
            continue
        for s in sw:
            e = s.get("epoch") if isinstance(s, dict) else None
            vh = s.get("v") if isinstance(s, dict) else None
            try:
                ok = 0 <= _int(e) < ref.MAX_EPOCH and derive.derive_v(
                    ctx.key_seed, _int(e), p) == _hexint(vh)
            except ValueError:
                ok = False
            if not ok:
                foreign.append({"task": tid, "epoch": e if isinstance(e, int) else None,
                                "v_head": vh[:16] if isinstance(vh, str) else None})
    return result(good)


def _hex40(v: object) -> int:
    if not isinstance(v, str) or len(v) != 40:
        raise ValueError("not a 40-digit digest")
    return int(v, 16)


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return 1
    given: dict[str, str] = {}
    for tok in argv[1:]:
        k, sep, v = tok.partition("=")
        if not sep or k not in (*PARAM_KEYS, *MODE_KEYS):
            print(f"unknown argument {tok!r}; params are {', '.join((*PARAM_KEYS, *MODE_KEYS))}",
                  file=sys.stderr)
            return 1
        given[k] = v
    try:
        out = check_run(Path(argv[0]), given)
    except ValueError as e:  # a bad key=value
        out = {"ok": False, "solutions": 0, "errors": [str(e)], "foreign_v": [],
               "tasks_checked": 0}
    print(json.dumps(out, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
