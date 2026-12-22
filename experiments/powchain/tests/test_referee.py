import copy
import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import derive
from referee import referee

HERE = Path(__file__).resolve().parent.parent
# run keys the referee reads, plus two it must ignore (the lab passes every single-valued key)
P = {"difficulty": "8", "groups": "4", "group_size": "6", "prime_seed": "0", "key_seed": "0",
     "work": "256", "chains": "4"}
R = derive.run(0, 0, 4, "6", 8)
COUNTS = ("accepted", "stale", "already_solved", "invalid", "duplicate", "ignored")


def hx(v):
    return f"{v:x}"


def matches_under(v, want=1, start=1, groups=None, r=R, d=8):
    """The first ``want`` (b, i, j, h) matching under v from exponent ``start`` on, in (b, i, j)
    order, by brute force (one multiplication per exponent, as the task does)."""
    out, b, y = [], start, pow(v, start, r.p)
    while len(out) < want:
        h = derive.digest(y)
        out += [(b, i, j, h) for i, j in sorted(r.index.get(derive.low(h, d), []))
                if groups is None or i in groups]
        b, y = b + 1, y * v % r.p
    return out[:want]


def hit(swaps, b, i, j, h, **kw):
    return {"type": "hit", "swaps": swaps, "b": b, "group": i, "key": j, "digest": f"{h:040x}",
            "found_at": 1766318400.0, **kw}


def msg(payload, seq=1, task_id="t0", attempt=1, machine="m0"):
    return {"task_id": task_id, "attempt": attempt, "machine": machine, "seq": seq,
            "received_at": "2026-12-21T12:00:00+00:00", "payload": payload}


def verdicts(r):
    return [v["verdict"] for v in r["verdicts"]]


def test_initial_call():
    r = referee(None, [], P)
    assert set(r) == {"state", "public", "verdicts", "done", "reason", "summary"}
    assert r["public"] == {"swaps": 0, "v": hx(R.v0)}
    s = r["state"]
    assert s["open"] == [1, 2, 3, 4] and s["swaps"] == 0 and s["v"] == hx(R.v0)
    assert s["vs"] == [hx(R.v0)] and s["solutions"] == [] and s["seen"] == []
    assert s["counts"] == dict.fromkeys(COUNTS, 0)
    assert r["verdicts"] == [] and r["done"] is False and isinstance(r["reason"], str)
    assert r["summary"] == {"solved": 0, "groups": 4, "stale": 0, "already_solved": 0,
                            "invalid": 0, "duplicate": 0}
    assert json.loads(json.dumps(r)) == r


def test_first_valid_match_swaps_and_rest_of_batch_is_stale():
    r0 = referee(None, [], P)
    ms = matches_under(R.v0, want=3)
    batch = [msg(hit(0, *m), seq=k + 1, task_id=f"t{k}", machine=f"m{k}")
             for k, m in enumerate(ms)]
    r1 = referee(r0["state"], batch, P)
    assert verdicts(r1) == ["accepted", "stale", "stale"]
    b, i, j, h = ms[0]
    y = pow(R.v0, b, R.p)
    assert r1["public"] == {"swaps": 1, "v": hx(y)}
    s = r1["state"]
    assert s["swaps"] == 1 and s["v"] == hx(y) and s["vs"] == [hx(R.v0), hx(y)]
    assert s["open"] == sorted({1, 2, 3, 4} - {i}) and s["seen"] == []
    assert s["solutions"] == [{
        "n": 1, "group": i, "key": j, "b": b, "v_before": hx(R.v0), "y": hx(y),
        "digest": f"{h:040x}", "task_id": "t0", "attempt": 1, "machine": "m0",
        "received_at": "2026-12-21T12:00:00+00:00",
    }]
    assert s["counts"]["accepted"] == 1 and s["counts"]["stale"] == 2
    assert r1["summary"]["solved"] == 1 and r1["summary"]["stale"] == 2
    assert r1["done"] is False
    # arriving again in a later batch they are under an older v: stale, the winner included
    r2 = referee(s, batch, P)
    assert verdicts(r2) == ["stale", "stale", "stale"] and r2["public"] == r1["public"]
    assert r2["state"]["counts"]["stale"] == 5


def test_order_within_a_batch_is_b_i_j():
    r0 = referee(None, [], P)
    ms = matches_under(R.v0, want=3)
    batch = [msg(hit(0, *m), seq=k) for k, m in enumerate(reversed(ms))]  # highest b first
    r1 = referee(r0["state"], batch, P)
    assert verdicts(r1) == ["stale", "stale", "accepted"]
    assert r1["state"]["solutions"][0]["b"] == ms[0][0]
    # one b matching two keys (D=4: 24 keys over 16 values must collide): lower (i, j) wins
    p4, r4 = {**P, "difficulty": "4"}, derive.run(0, 0, 4, "6", 4)
    b, y = 1, r4.v0
    while len(r4.index.get(derive.low(derive.digest(y), 4), [])) < 2:
        b, y = b + 1, y * r4.v0 % r4.p
    h = derive.digest(y)
    (i1, j1), (i2, j2) = sorted(r4.index[derive.low(h, 4)])[:2]
    s0 = referee(None, [], p4)["state"]
    r2 = referee(s0, [msg(hit(0, b, i2, j2, h), seq=1), msg(hit(0, b, i1, j1, h), seq=2)], p4)
    assert verdicts(r2) == ["stale", "accepted"]
    assert (r2["state"]["solutions"][0]["group"], r2["state"]["solutions"][0]["key"]) == (i1, j1)


def test_match_on_a_solved_group_is_already_solved():
    r0 = referee(None, [], P)
    b, i, j, h = matches_under(R.v0)[0]
    r1 = referee(r0["state"], [msg(hit(0, b, i, j, h))], P)
    v1 = pow(R.v0, b, R.p)
    solved = matches_under(v1, groups={i})[0]
    r2 = referee(r1["state"], [msg(hit(1, *solved), seq=2)], P)
    assert verdicts(r2) == ["already_solved"]
    assert r2["public"] == r1["public"] and r2["state"]["swaps"] == 1
    assert r2["state"]["counts"]["already_solved"] == 1 and r2["summary"]["already_solved"] == 1
    # an already-solved match does not block an open group's match later in (b, i, j) order
    opened = matches_under(v1, start=solved[0] + 1, groups=set(r1["state"]["open"]))[0]
    r3 = referee(r1["state"], [msg(hit(1, *opened), seq=3), msg(hit(1, *solved), seq=4)], P)
    assert verdicts(r3) == ["accepted", "already_solved"]
    assert r3["state"]["swaps"] == 2 and r3["state"]["solutions"][1]["group"] == opened[1]


def test_forged_digest_or_key_out_of_range_is_invalid():
    r0 = referee(None, [], P)
    good = matches_under(R.v0)[0]
    b, i, j, h = good
    other = next(k for k in range(1, 7) if derive.low(derive.key(0, i, k) ^ h, 8))
    forged = f"{h ^ (1 << 100):040x}"  # wrong digest whose last D bits still match the key
    bad = [
        hit(0, b, i, j, h, digest=forged),
        hit(0, b, i, 7, h), hit(0, b, i, 0, h),  # key out of 1..6
        hit(0, b, 5, j, h), hit(0, b, 0, j, h),  # group out of 1..4
        hit(0, 0, i, j, h),  # b = 0 gives y = 1 under every v
        hit(0, 1 << 63, i, j, h),  # beyond the exponent range any task covers
        hit(0, b + 1, i, j, h),  # the digest is not that of v^(b+1)
        hit(0, b, i, other, h),  # a key the digest does not match
        hit(1, b, i, j, h),  # names a v that does not exist yet
        hit(-1, b, i, j, h),
        hit(0, str(b), i, j, h), hit(True, b, i, j, h), hit(0, b, i, j, h, digest=None),
        hit(0, b, i, j, h, digest=f"{h:040x}".upper()),
        {k: v for k, v in hit(0, b, i, j, h).items() if k != "key"},
    ]
    ignored = [{"type": "progress", "tries": 5}, ["hit"], "hit", None, {"swaps": 0, "b": b}]
    batch = [msg(p, seq=k) for k, p in enumerate(bad + ignored)]
    r1 = referee(r0["state"], batch, P)
    assert verdicts(r1) == ["invalid"] * len(bad) + ["ignored"] * len(ignored)
    assert all(isinstance(v["why"], str) and v["why"] for v in r1["verdicts"])
    assert r1["public"] == r0["public"] and r1["state"]["solutions"] == []
    c = r1["state"]["counts"]
    assert c["invalid"] == len(bad) and c["ignored"] == len(ignored) and c["accepted"] == 0
    assert r1["summary"]["invalid"] == len(bad)
    # the honest claim in the same batch still wins
    r2 = referee(r0["state"], [*batch, msg(hit(0, *good), seq=99)], P)
    assert verdicts(r2)[-1] == "accepted" and r2["state"]["swaps"] == 1
    # valid under v_0 but naming the current v_1: invalid, not stale
    other_m = matches_under(R.v0, start=b + 1)[0]
    r3 = referee(r2["state"], [msg(hit(1, *other_m))], P)
    assert verdicts(r3) == ["invalid"]


def test_duplicate_under_current_v():
    r0 = referee(None, [], P)
    b, i, j, h = matches_under(R.v0)[0]
    r1 = referee(r0["state"], [msg(hit(0, b, i, j, h))], P)
    v1 = pow(R.v0, b, R.p)
    m = matches_under(v1, groups={i})[0]
    again = msg(hit(1, *m), task_id="t0", attempt=2, seq=1)  # a retried task re-finding it
    r2 = referee(r1["state"], [msg(hit(1, *m), seq=7), again], P)
    assert verdicts(r2) == ["already_solved", "duplicate"]
    assert r2["state"]["seen"] == [[m[0], m[1], m[2]]]
    r3 = referee(r2["state"], [again], P)
    assert verdicts(r3) == ["duplicate"] and r3["summary"]["duplicate"] == 2
    assert r3["public"] == r1["public"]
    # after the next swap the same claim is under an older v (stale) and `seen` starts afresh
    o = matches_under(v1, groups=set(r3["state"]["open"]))[0]
    r4 = referee(r3["state"], [msg(hit(1, *o), seq=8)], P)
    assert verdicts(r4) == ["accepted"] and r4["state"]["seen"] == []
    assert verdicts(referee(r4["state"], [again], P)) == ["stale"]


def test_done_after_last_group():
    r = referee(None, [], P)
    v, n = R.v0, 0
    while r["state"]["open"]:
        assert r["done"] is False and r["reason"] == ""
        b, i, j, h = matches_under(v, groups=set(r["state"]["open"]))[0]
        r = referee(r["state"], [msg(hit(n, b, i, j, h), seq=n)], P)
        assert verdicts(r) == ["accepted"]
        v, n = pow(v, b, R.p), n + 1
    assert n == 4 and r["done"] is True and r["reason"] == "all 4 groups solved"
    assert r["summary"]["solved"] == 4 and len(r["state"]["vs"]) == 5
    assert r["public"] == {"swaps": 4, "v": hx(v)}
    assert [s["n"] for s in r["state"]["solutions"]] == [1, 2, 3, 4]
    # after done, a match is recorded and changes nothing
    r2 = referee(r["state"], [msg(hit(4, *matches_under(v)[0]))], P)
    assert verdicts(r2) == ["already_solved"] and r2["done"] is True
    assert r2["public"] == r["public"]


def test_referee_is_pure():
    r0 = referee(None, [], P)
    ms = matches_under(R.v0, want=3)
    batch = [msg(hit(0, *m), seq=k) for k, m in enumerate(ms)] + [msg({"type": "x"}, seq=9)]
    state = r0["state"]
    snap_state, snap_batch, snap_params = (copy.deepcopy(x) for x in (state, batch, P))
    a = referee(state, batch, P)
    assert referee(state, batch, P) == a
    assert state == snap_state and batch == snap_batch and P == snap_params
    assert referee(json.loads(json.dumps(state)), batch, P) == a  # the lab hands back JSON
    assert json.loads(json.dumps(a)) == a
    # another run's params in between do not leak through the cache
    other = referee(None, [], {**P, "key_seed": "1"})
    assert other["public"]["v"] != r0["public"]["v"]
    assert referee(None, [], P) == r0 and referee(state, batch, P) == a
    # the output shares nothing mutable with the input
    a["state"]["open"].append(99)
    a["state"]["vs"].append("0")
    a["state"]["solutions"][0]["b"] = 0
    a["state"]["counts"]["stale"] = -1
    assert state == snap_state


def test_a_64_hit_call_at_poc_exponents_is_well_under_the_budget():
    """The POC's b is about 2^47 (task seed ~2^13 x work 2^34); D=8 so matches can be found by
    brute force. One pow per message: the 10 s budget must be nowhere near."""
    s0 = referee(None, [], P)["state"]
    ms = matches_under(R.v0, want=64, start=1 + 8191 * (1 << 34))
    batch = [msg(hit(0, *m), seq=k, task_id=f"t{k % 12}") for k, m in enumerate(ms)]
    t0 = time.perf_counter()
    r = referee(s0, batch, P)
    dt = time.perf_counter() - t0
    assert verdicts(r) == ["accepted"] + ["stale"] * 63
    assert dt < 2.0, dt


def test_loads_beside_another_workloads_derive(monkeypatch):
    """The lab loads referees and verifiers by path into its own process, where another
    workload's ``derive`` (modmult has one) may already sit in sys.modules."""
    fake = types.ModuleType("derive")
    fake.__file__ = "/elsewhere/derive.py"
    monkeypatch.setitem(sys.modules, "derive", fake)
    for name in ("referee", "verify"):
        spec = importlib.util.spec_from_file_location(f"copy_of_{name}", HERE / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert mod.derive is not fake and mod.derive.MAX_DIFFICULTY == 64
    assert sys.modules["derive"] is fake


# ---- rotate mode -------------------------------------------------------------------------------

import pytest  # noqa: E402

PR = {**P, "v_mode": "rotate", "rotate_s": "30"}
E0 = 100  # every epoch has its own v: derive_v(key_seed, e, p)


def v_of(e):
    return derive.derive_v(0, e, R.p)


RCOUNTS = ("accepted", "already_solved", "invalid", "duplicate", "ignored")


def rhit(e, b, i, j, h, **kw):
    return {"type": "hit", "epoch": e, "b": b, "group": i, "key": j, "digest": f"{h:040x}",
            "found_at": 1766318400.0, **kw}


def claims_under(e, want=1, start=1, groups=None):
    """Matches under the v of epoch e, as (e, b, i, j, h)."""
    return [(e, *m) for m in matches_under(v_of(e), want, start, groups)]


def test_rotate_initial_call():
    r = referee(None, [], PR)
    assert set(r) == {"state", "public", "verdicts", "done", "reason", "summary"}
    assert r["public"] == {"mode": "rotate", "solved": 0, "solved_hex": "0"}
    s = r["state"]
    assert s["mode"] == "rotate" and s["open"] == [1, 2, 3, 4] and s["solutions"] == []
    assert s["counts"] == dict.fromkeys(RCOUNTS, 0)
    assert r["done"] is False and r["verdicts"] == []
    assert r["summary"] == {"solved": 0, "groups": 4, "already_solved": 0, "invalid": 0,
                            "duplicate": 0}
    assert json.loads(json.dumps(r)) == r


def test_rotate_verdicts():
    r0 = referee(None, [], PR)
    c = claims_under(E0, want=6, groups=None)
    first = c[0]
    other_group = next(x for x in c if x[2] != first[2])
    same_group = next((x for x in c[1:] if x[2] == first[2]), None) or \
        claims_under(E0, want=1, start=first[1] + 1, groups={first[2]})[0]
    batch = [msg(rhit(*first[:4], first[4]), seq=1), msg(rhit(*other_group[:4], other_group[4]), 2),
             msg(rhit(*same_group[:4], same_group[4]), 3), msg(rhit(*first[:4], first[4]), 4),
             msg({"type": "progress"}, 5)]
    r1 = referee(r0["state"], batch, PR)
    assert verdicts(r1) == ["accepted", "accepted", "already_solved", "duplicate", "ignored"]
    # two accepted in one call: no stale, no swap: both groups close
    s = r1["state"]
    assert s["open"] == sorted({1, 2, 3, 4} - {first[2], other_group[2]})
    assert [x["group"] for x in s["solutions"]] == [first[2], other_group[2]]
    assert s["solutions"][0] == {
        "n": 1, "group": first[2], "key": first[3], "epoch": E0, "b": first[1],
        "digest": f"{first[4]:040x}", "task_id": "t0", "attempt": 1, "machine": "m0",
        "received_at": "2026-12-21T12:00:00+00:00"}
    mask = (1 << (first[2] - 1)) | (1 << (other_group[2] - 1))
    assert r1["public"] == {"mode": "rotate", "solved": 2, "solved_hex": f"{mask:x}"}
    assert r1["summary"]["solved"] == 2 and r1["summary"]["already_solved"] == 1
    assert r1["summary"]["duplicate"] == 1 and "stale" not in r1["summary"]
    assert r1["state"]["counts"] == {"accepted": 2, "already_solved": 1, "invalid": 0,
                                     "duplicate": 1, "ignored": 1}
    # later call: the accepted solution again is a duplicate; another claim on that group is
    # already_solved; the already_solved claim repeated is still already_solved
    r2 = referee(s, [msg(rhit(*first[:4], first[4]), 6), msg(rhit(*same_group[:4],
                                                                   same_group[4]), 7)], PR)
    assert verdicts(r2) == ["duplicate", "already_solved"] and r2["public"] == r1["public"]
    assert r2["done"] is False and r2["state"]["open"] == s["open"]


def test_rotate_claim_under_another_epoch_is_invalid():
    r0 = referee(None, [], PR)
    e, b, i, j, h = claims_under(E0)[0]
    # real under epoch 100: claimed under 101, 99, 0 and 100 + 4, each has its own v
    bad = [rhit(E0 + 1, b, i, j, h), rhit(E0 - 1, b, i, j, h), rhit(0, b, i, j, h),
           rhit(E0 + 4, b, i, j, h)]
    r1 = referee(r0["state"], [msg(p, seq=k) for k, p in enumerate(bad)], PR)
    assert verdicts(r1) == ["invalid"] * 4 and r1["state"]["solutions"] == []
    # and the converse: a digest from epoch e+1 (which matches the key) claimed as e
    e1, b1, i1, j1, h1 = claims_under(E0 + 1)[0]
    r2 = referee(r0["state"], [msg(rhit(E0, b1, i1, j1, h1), 1), msg(rhit(E0 + 1, b1, i1, j1, h1), 2)],
                 PR)
    assert verdicts(r2) == ["invalid", "accepted"]
    assert len({v_of(e) for e in range(E0 - 5, E0 + 50)}) == 55


def test_rotate_invalid_claims():
    r0 = referee(None, [], PR)
    e, b, i, j, h = claims_under(E0)[0]
    other = next(k for k in range(1, 7) if derive.low(derive.key(0, i, k) ^ h, 8))
    forged = f"{h ^ (1 << 100):040x}"
    bad = [rhit(E0, b, i, j, h, digest=forged), rhit(E0, b, i, 7, h), rhit(E0, b, i, 0, h),
           rhit(E0, b, 5, j, h), rhit(E0, b, 0, j, h), rhit(E0, 0, i, j, h),
           rhit(E0, 1 << 63, i, j, h), rhit(E0, b + 1, i, j, h), rhit(E0, b, i, other, h),
           rhit(-1, b, i, j, h), rhit(1 << 80, b, i, j, h), rhit(str(E0), b, i, j, h),
           rhit(True, b, i, j, h), rhit(E0, b, i, j, h, digest=None),
           rhit(E0, b, i, j, h, digest=f"{h:040x}".upper()),
           {k: v for k, v in rhit(E0, b, i, j, h).items() if k != "epoch"},
           {k: v for k, v in rhit(E0, b, i, j, h).items() if k != "key"},
           {**rhit(E0, b, i, j, h), "swaps": 0, "epoch": None},
           {"type": "hit", "swaps": 0, "b": b, "group": i, "key": j, "digest": f"{h:040x}"}]
    r1 = referee(r0["state"], [msg(p, seq=k) for k, p in enumerate(bad)], PR)
    assert verdicts(r1) == ["invalid"] * len(bad)
    assert all(isinstance(v["why"], str) and v["why"] for v in r1["verdicts"])
    assert r1["state"]["solutions"] == [] and r1["public"] == r0["public"]
    assert r1["state"]["counts"]["invalid"] == len(bad) == r1["summary"]["invalid"]
    ignored = [{"type": "progress"}, ["hit"], "hit", None, {"epoch": 0, "b": b}]
    r2 = referee(r0["state"], [msg(p, seq=k) for k, p in enumerate(ignored)], PR)
    assert verdicts(r2) == ["ignored"] * len(ignored)


def test_rotate_order_inside_a_call_is_irrelevant():
    import random

    r0 = referee(None, [], PR)
    cs = claims_under(E0, want=3) + claims_under(E0 + 1, want=3, start=1) + claims_under(
        E0 + 2, want=2)
    batch = [msg(rhit(*c[:4], c[4]), seq=1) for c in cs]
    batch += [batch[0], batch[3]]  # identical repeats (same sender): duplicates
    ref = referee(r0["state"], batch, PR)
    by_claim = {}
    for m, v in zip(batch, ref["verdicts"], strict=True):
        by_claim.setdefault(json.dumps(m["payload"], sort_keys=True), []).append(v["verdict"])
    rnd = random.Random(5)
    for _ in range(6):
        shuffled = batch[:]
        rnd.shuffle(shuffled)
        got = referee(r0["state"], shuffled, PR)
        assert got["state"] == ref["state"] and got["public"] == ref["public"]
        again = {}
        for m, v in zip(shuffled, got["verdicts"], strict=True):
            again.setdefault(json.dumps(m["payload"], sort_keys=True), []).append(v["verdict"])
        assert {k: sorted(v) for k, v in again.items()} == {k: sorted(v) for k, v in by_claim.items()}
    # the winner on a group is the lowest (e, b, i, j), not the first to arrive
    g = {c[2] for c in cs}
    for grp in g:
        mine = sorted((c[:4] for c in cs if c[2] == grp))
        won = [s for s in ref["state"]["solutions"] if s["group"] == grp]
        assert len(won) == 1 and (won[0]["epoch"], won[0]["b"], won[0]["group"],
                                  won[0]["key"]) == mine[0]


def test_rotate_done_after_last_group():
    r = referee(None, [], PR)
    n = 0
    while r["state"]["open"]:
        assert r["done"] is False and r["reason"] == ""
        e = E0 + n
        c = claims_under(e, groups=set(r["state"]["open"]), start=1 + 100 * n)[0]
        r = referee(r["state"], [msg(rhit(*c[:4], c[4]), seq=n)], PR)
        assert verdicts(r) == ["accepted"]
        n += 1
    assert n == 4 and r["done"] is True and r["reason"] == "all 4 groups solved"
    assert r["public"] == {"mode": "rotate", "solved": 4, "solved_hex": "f"}
    assert [s["n"] for s in r["state"]["solutions"]] == [1, 2, 3, 4]
    c = claims_under(E0, start=5000)[0]
    r2 = referee(r["state"], [msg(rhit(*c[:4], c[4]))], PR)
    assert verdicts(r2) == ["already_solved"] and r2["done"] is True
    assert r2["public"] == r["public"]


def test_rotate_referee_is_pure():
    r0 = referee(None, [], PR)
    cs = claims_under(E0, want=3)
    batch = [msg(rhit(*c[:4], c[4]), seq=k) for k, c in enumerate(cs)] + [msg({"type": "x"}, 9)]
    state = r0["state"]
    snap_state, snap_batch, snap_params = (copy.deepcopy(x) for x in (state, batch, PR))
    a = referee(state, batch, PR)
    assert referee(state, batch, PR) == a
    assert state == snap_state and batch == snap_batch and PR == snap_params
    assert referee(json.loads(json.dumps(state)), batch, PR) == a
    assert json.loads(json.dumps(a)) == a
    st = a["state"]
    assert referee(st, batch, PR) == referee(json.loads(json.dumps(st)), batch, PR)
    snap = copy.deepcopy(st)
    referee(st, batch, PR)
    assert st == snap
    a["state"]["open"].append(99)
    a["state"]["solutions"][0]["b"] = 0
    a["state"]["counts"]["invalid"] = -1
    assert state == snap_state
    # the chain mode's cache entries do not leak into rotate ones and back
    assert referee(None, [], P)["public"] == {"swaps": 0, "v": hx(R.v0)}
    assert referee(None, [], PR) == r0


def test_chain_mode_reply_is_unchanged_by_the_mode_params():
    ms = matches_under(R.v0, want=3)
    batch = [msg(hit(0, *m), seq=k, task_id=f"t{k}") for k, m in enumerate(ms)]
    base = referee(referee(None, [], P)["state"], batch, P)
    for extra in ({"v_mode": "chain"}, {"v_mode": "chain", "rotate_s": "7", "v_count": "3"},
                  {"rotate_s": "7"}):
        p = {**P, **extra}
        assert referee(None, [], p) == referee(None, [], P)
        assert referee(referee(None, [], p)["state"], batch, p) == base
    assert set(base["public"]) == {"swaps", "v"} and "mode" not in base["state"]


@pytest.mark.parametrize("bad", [
    {"v_mode": "spin"}, {"v_mode": ""}, {"v_mode": "rotate", "rotate_s": "0"},
    {"v_mode": "rotate", "rotate_s": "x"}, {"v_mode": "rotate", "rotate_s": "-1"},
    {"v_mode": "rotate", "rotate_s": str(1 << 31 + 1)},
])
def test_referee_refuses_bad_mode_params(bad):
    with pytest.raises(ValueError, match="v_mode|rotate_s|v_count"):
        referee(None, [], {**P, **bad})


def test_rotate_state_and_params_must_agree():
    rs = referee(None, [], PR)["state"]
    cs = referee(None, [], P)["state"]
    with pytest.raises(ValueError, match="state"):
        referee(rs, [], P)
    with pytest.raises(ValueError, match="state"):
        referee(cs, [], PR)
    with pytest.raises(ValueError, match="state"):
        referee({k: v for k, v in rs.items() if k != "open"}, [], PR)
    # rotate defaults apply when the keys are absent (the lab passes only common overrides)
    d = referee(None, [], {**P, "v_mode": "rotate"})
    assert d["public"]["mode"] == "rotate"


def test_chain_mode_ignores_rotate_s_entirely():
    for junk in ("-1", "x", "0", "1.5", str(1 << 40)):
        assert referee(None, [], {**P, "rotate_s": junk}) == referee(None, [], P)
    with pytest.raises(ValueError, match="v_mode"):
        referee(None, [], {**P, "v_mode": "spin", "rotate_s": "30"})


def test_rotate_winner_of_identical_claims_does_not_depend_on_arrival():
    r0 = referee(None, [], PR)
    e, b, i, j, h = claims_under(E0)[0]
    payload = rhit(e, b, i, j, h)
    a = msg(payload, seq=1, task_id="t7", machine="m7")
    c = msg(payload, seq=1, task_id="t2", machine="m2")
    d = msg(payload, seq=1, task_id="t5", machine="m5", attempt=2)
    outs = []
    for order in ([a, c, d], [d, c, a], [c, a, d]):
        r = referee(r0["state"], order, PR)
        outs.append((r["state"]["solutions"][0]["task_id"], r["state"], r["public"]))
        got = {m["task_id"]: v["verdict"] for m, v in zip(order, r["verdicts"], strict=True)}
        assert got == {"t2": "accepted", "t5": "duplicate", "t7": "duplicate"}
    assert outs[0] == outs[1] == outs[2] and outs[0][0] == "t2"


def test_rotate_referee_ignores_a_stat_payload_without_touching_state():
    first = referee(None, [], PR)
    stat = {"type": "stat", "epoch": E0, "tries": 123, "rows": 1, "owners": 1, "owners_open": 0,
            "solved_view": 3, "solved_hits": [[5, 1, 2]], "solved_hits_n": 1, "t": 1766318400.123}
    r = referee(first["state"], [msg(stat)], PR)
    assert [v["verdict"] for v in r["verdicts"]] == ["ignored"]
    assert r["public"] == first["public"] and r["done"] is False
    counts = r["state"]["counts"]  # only the ignored tally moves; nothing of the game does
    assert counts["ignored"] == 1 and {**counts, "ignored": 0} == first["state"]["counts"]
    assert {**r["state"], "counts": 0} == {**first["state"], "counts": 0}


# ---- measure mode (mode=measure): every match counts, the run ends on the stop rule ------------

import hashlib  # noqa: E402
import random  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

import referee as referee_mod  # noqa: E402

# P carries work=256: a stat line's tries are bounded by the task's work
PM = {**PR, "mode": "measure", "measure_target_matches": "6", "measure_max_s": "600",
      "measure_max_tries": "0"}
T0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
MSTATE = ("mode", "tries", "matches", "lines", "checked", "bad", "first_at", "last_at")


def at(s):
    """The lab's received_at, ``s`` seconds after T0 (UTC, milliseconds)."""
    return (T0 + timedelta(seconds=s)).isoformat(timespec="milliseconds")


def ts(s):
    return (T0 + timedelta(seconds=s)).timestamp()


def mmsg(payload, s=0.0, seq=1, task_id="t0", attempt=1, machine="m0"):
    return {**msg(payload, seq, task_id, attempt, machine), "received_at": at(s)}


def mline(e, ms, tries=200, rows=None, epochs=None, **kw):
    """A measure stat line under epoch e listing ``ms`` ([b, i, j], or [e, b, i, j] when it spans
    several epochs), every listed entry an owner; ``kw`` overrides any field."""
    line = {"type": "stat", "mode": "measure", "epoch": e}
    if epochs is not None:
        line["epochs"] = epochs
    n = len(ms)
    line.update(tries=tries, rows=len({m[-3] for m in ms}) if rows is None else rows, owners=n,
                matches=[list(m) for m in ms][:40], matches_n=n, gpu=None, t=1766404800.123)
    line.update(kw)
    return line


def real(e, want, start=1):
    """``want`` real matches under epoch e as [b, i, j]."""
    return [list(c[1:4]) for c in claims_under(e, want=want, start=start)]


def test_measure_initial_call():
    r = referee(None, [], PM)
    assert set(r) == {"state", "public", "verdicts", "done", "reason", "summary"}
    assert r["state"] == {"mode": "measure", "tries": 0, "matches": 0, "lines": 0, "checked": 0,
                          "bad": 0, "first_at": None, "last_at": None}
    assert r["public"] == {"mode": "measure", "tries": 0, "matches": 0, "lines": 0}
    assert r["done"] is False and r["reason"] == "" and r["verdicts"] == []
    assert json.loads(json.dumps(r)) == r


def test_measure_referee_counts_and_stops_on_target():
    r0 = referee(None, [], PM)
    a, b = real(E0, 3), real(E0 + 1, 2, start=50)
    batch = [mmsg(mline(E0, a, tries=128), 0, seq=1),
             mmsg(rhit(E0, *claims_under(E0)[0][1:]), 1, seq=2),  # a hit line: not counted
             mmsg(mline(E0 + 1, b, tries=64), 30, seq=1, task_id="t1", machine="m1"),
             mmsg(mline(E0 + 2, [], tries=32, rows=0), 31, seq=3)]  # no match: tries still count
    r1 = referee(r0["state"], batch, PM)
    assert verdicts(r1) == ["counted", "ignored", "counted", "counted"]
    assert r1["public"] == {"mode": "measure", "tries": 224, "matches": 5, "lines": 3}
    s = r1["state"]
    assert (s["checked"], s["bad"], s["first_at"], s["last_at"]) == (4, 0, ts(0), ts(31))
    assert r1["done"] is False and r1["reason"] == ""
    assert {"tries", "matches", "lines", "checked", "bad"} <= set(r1["summary"])
    # a match past the first MEASURE_CHECKS of a line counts with the line (matches_n is exact)
    r2 = referee(s, [mmsg(mline(E0 + 3, real(E0 + 3, 1), tries=16), 40, seq=4)], PM)
    assert r2["public"]["matches"] == 6 and r2["done"] is True
    assert "measure_target_matches" in r2["reason"] and "6" in r2["reason"]
    # done is a function of the state: a later call stays done
    r3 = referee(r2["state"], [mmsg({"type": "progress"}, 41)], PM)
    assert r3["done"] is True and r3["reason"] == r2["reason"]
    # the tries cap (0 = none): 224 tries reach a cap of 200, not one of 225
    capped = referee(r0["state"], batch, {**PM, "measure_max_tries": "200"})
    assert capped["done"] is True and "measure_max_tries" in capped["reason"]
    assert referee(r0["state"], batch, {**PM, "measure_max_tries": "225"})["done"] is False
    # matches_n, not the listed entries, is what counts (the list is capped at 40)
    many = real(E0, 40)
    line = mline(E0, many, tries=256, rows=len({m[0] for m in many}), owners=50, matches_n=50)
    r4 = referee(r0["state"], [mmsg(line, 0)], {**PM, "measure_target_matches": "50"})
    assert verdicts(r4) == ["counted"] and r4["public"]["matches"] == 50 and r4["done"] is True
    assert r4["state"]["checked"] == referee_mod.MEASURE_CHECKS == 2


def test_measure_defaults_when_the_keys_are_absent():
    p = {k: v for k, v in PM.items() if not k.startswith("measure_")}
    many = real(E0, 40)
    rows = 200  # the unlisted matches come from other rows: owners <= rows x K (K = 24)
    s0 = referee(None, [], p)["state"]
    for n, done in ((1536, False), (1537, True)):  # default target 1,537
        line = mline(E0, many, tries=256, rows=rows, owners=n, matches_n=n)
        assert referee(s0, [mmsg(line, 0)], p)["done"] is done
    first = [mmsg(mline(E0, [], tries=8, rows=0), 0)]
    for dt, done in ((1199.999, False), (1200, True)):  # default measure_max_s 1,200
        r = referee(s0, [*first, mmsg(mline(E0 + 40, [], tries=8, rows=0), dt, seq=2)], p)
        assert r["done"] is done
    assert "measure_max_s" in r["reason"]


def test_measure_elapsed_counts_from_first_stat():
    p = {**PM, "measure_target_matches": "1000000"}
    r = referee(None, [], p)
    # long silence, then other messages hours apart: the clock has not started
    r = referee(r["state"], [mmsg({"type": "progress"}, 0), mmsg({"type": "progress"}, 9000)], p)
    assert r["done"] is False and r["state"]["first_at"] is None
    # an invalid stat line does not start it either
    forged = mline(E0, [[m[0] + 1, *m[1:]] for m in real(E0, 1)], tries=8)
    r = referee(r["state"], [mmsg(forged, 9500)], p)
    assert verdicts(r) == ["invalid"] and r["state"]["first_at"] is None and not r["done"]
    # the first counted line starts it
    r = referee(r["state"], [mmsg(mline(E0, [], tries=8, rows=0), 10000)], p)
    assert r["state"]["first_at"] == ts(10000) and r["done"] is False
    r = referee(r["state"], [mmsg(mline(E0 + 20, [], tries=8, rows=0), 10599.5, seq=2)], p)
    assert r["done"] is False and r["state"]["last_at"] == ts(10599.5)
    # a line received earlier than the first moves first_at back (the min), never the end
    early = referee(r["state"], [mmsg(mline(E0, [], tries=8, rows=0), 9990, seq=3)], p)
    assert early["state"]["first_at"] == ts(9990) and early["done"] is True
    r = referee(r["state"], [mmsg(mline(E0 + 21, [], tries=8, rows=0), 10600, seq=4)], p)
    assert r["done"] is True and "measure_max_s" in r["reason"] and "600" in r["reason"]
    # within one call: first and last line of the same batch
    one = referee(None, [], p)["state"]
    both = [mmsg(mline(E0, [], tries=8, rows=0), 0), mmsg(mline(E0, [], tries=8, rows=0), 600,
                                                          seq=2)]
    assert referee(one, both, p)["done"] is True
    assert referee(one, both[:1], p)["done"] is False
    # a line without a readable received_at counts but does not move the clock
    blind = {**mmsg(mline(E0, [], tries=8, rows=0), 0), "received_at": "yesterday"}
    rb = referee(one, [blind], p)
    assert verdicts(rb) == ["counted"] and rb["state"]["first_at"] is None
    assert rb["public"]["tries"] == 8


def test_measure_referee_rejects_forged_match_and_bad_tries():
    s0 = referee(None, [], PM)["state"]
    good = real(E0, 3)
    b, i, j = good[0]
    h = claims_under(E0)[0][4]
    other = next(k for k in range(1, 7) if derive.low(derive.key(0, i, k) ^ h, 8))
    ok = mline(E0, good, tries=100)
    bad = {
        "forged b": mline(E0, [[b + 1, i, j], *good[1:]]),
        "forged key": mline(E0, [[b, i, other], *good[1:]]),
        "second entry forged": mline(E0, [good[0], [good[1][0] + 1, *good[1][1:]], good[2]]),
        "wrong epoch": mline(E0 + 1, good),
        "group out of range": mline(E0, [[b, 5, j], *good[1:]]),
        "group 0": mline(E0, [[b, 0, j], *good[1:]]),
        "key out of range": mline(E0, [[b, i, 7], *good[1:]]),
        "b zero": mline(E0, [[0, i, j], *good[1:]]),
        "b 2^63": mline(E0, [[1 << 63, i, j], *good[1:]]),
        "entry repeated": mline(E0, [good[0], good[0], good[1]]),
        "4 entries in a one-epoch line": mline(E0, [[E0, *m] for m in good]),
        "3 entries in a spanning line": mline(E0, good, epochs=2),
        "entry epoch after the line's": mline(E0, [[E0 + 1, *m] for m in good], epochs=2),
        "entry not a list": mline(E0, good, matches=[{"b": b}, *good[1:]]),
        "entry bool": mline(E0, [[True, i, j], *good[1:]]),
        "matches not a list": mline(E0, good, matches={"0": good[0]}),
        "listed fewer than matches_n": mline(E0, good, owners=4, matches_n=4),
        "matches_n not owners": mline(E0, good, matches_n=2),
        "tries negative": mline(E0, good, tries=-1),
        "tries over the task's work": mline(E0, good, tries=257),
        "tries huge": mline(E0, good, tries=1 << 70),
        "tries bool": mline(E0, good, tries=True),
        "tries text": mline(E0, good, tries="100"),
        "tries missing": {k: v for k, v in mline(E0, good).items() if k != "tries"},
        "rows over tries": mline(E0, good, tries=2, rows=3),
        "owners under rows": mline(E0, good, rows=4),
        "owners over rows x K": mline(E0, good, rows=1, owners=25, matches_n=25),
        "epoch negative": mline(-1, good),
        "epoch huge": mline(1 << 40, good),
        "epoch bool": mline(True, good),
        "epochs zero": mline(E0, good, epochs=0),
        "epochs text": mline(E0, good, epochs="2"),
        "search-mode stat line": {k: v for k, v in mline(E0, good).items() if k != "mode"},
        "other mode": mline(E0, good, mode="search"),
        "gpu not an object": mline(E0, good, gpu="hot"),
    }
    batch = [mmsg(p, k, seq=k) for k, p in enumerate(bad.values())]
    r1 = referee(s0, batch, PM)
    assert verdicts(r1) == ["invalid"] * len(bad), [
        n for n, v in zip(bad, r1["verdicts"], strict=True) if v["verdict"] != "invalid"]
    assert all(isinstance(v["why"], str) and v["why"] for v in r1["verdicts"])
    assert all(str(1 << 70) not in v["why"] for v in r1["verdicts"])  # never echoes a claim
    st = r1["state"]
    assert (st["tries"], st["matches"], st["lines"], st["bad"]) == (0, 0, 0, len(bad))
    assert st["first_at"] is None and r1["public"] == referee(None, [], PM)["public"]
    assert r1["done"] is False  # many claimed matches, none counted
    # the honest line in the same batch still counts, alone
    r2 = referee(s0, [*batch, mmsg(ok, 99, seq=99)], PM)
    assert verdicts(r2)[-1] == "counted"
    assert (r2["state"]["tries"], r2["state"]["matches"], r2["state"]["lines"]) == (100, 3, 1)
    assert r2["state"]["first_at"] == r2["state"]["last_at"] == ts(99)
    # a forged line with a huge claimed count cannot reach the target
    huge = mline(E0, [[b + 1, i, j], *good[1:]], tries=256, rows=200, owners=4800,
                 matches_n=4800)
    assert referee(s0, [mmsg(huge, 0)], PM)["done"] is False
    # a spanning line is checked under each entry's own epoch
    span = [[E0, *real(E0, 1)[0]], [E0 + 1, *real(E0 + 1, 1)[0]]]
    r3 = referee(s0, [mmsg(mline(E0 + 1, span, epochs=2), 0)], PM)
    assert verdicts(r3) == ["counted"] and r3["state"]["checked"] == 2
    swapped = [[E0 + 1, *span[0][1:]], [E0, *span[1][1:]]]
    assert verdicts(referee(s0, [mmsg(mline(E0 + 1, swapped, epochs=2), 0)], PM)) == ["invalid"]


def test_measure_referee_is_pure_and_restartable():
    s0 = referee(None, [], PM)["state"]
    lines = [mline(E0 + k, real(E0 + k, 2, start=1 + 10 * k), tries=100 + k) for k in range(4)]
    batch = [mmsg(x, 10 * k, seq=k + 1, task_id=f"t{k % 2}") for k, x in enumerate(lines)]
    batch.insert(2, mmsg(mline(E0, [[1, 1, 1]], tries=5), 15, seq=9))  # invalid
    batch.append(mmsg({"type": "progress"}, 50, seq=10))
    snap = copy.deepcopy((s0, batch, PM))
    a = referee(s0, batch, PM)
    assert referee(s0, batch, PM) == a and (s0, batch, PM) == snap
    assert json.loads(json.dumps(a)) == a
    assert set(a["state"]) == set(MSTATE)
    assert referee(json.loads(json.dumps(s0)), batch, PM) == a
    # restart between calls: the state as JSON, the batch split anywhere, the same end
    for cut in range(len(batch) + 1):
        mid = referee(s0, batch[:cut], PM)["state"]
        end = referee(json.loads(json.dumps(mid)), batch[cut:], PM)
        assert end["state"] == a["state"] and end["public"] == a["public"], cut
    # the arrival order inside a call does not matter
    rnd = random.Random(7)
    for _ in range(4):
        shuffled = batch[:]
        rnd.shuffle(shuffled)
        got = referee(s0, shuffled, PM)
        assert got["state"] == a["state"] and got["public"] == a["public"]
    # the reply shares nothing mutable with the input
    a["state"]["tries"] = -1
    assert s0 == snap[0]
    # other runs' params in between do not leak through the caches
    assert referee(None, [], {**PM, "key_seed": "1"})["state"] == s0
    assert referee(s0, batch, PM) == referee(json.loads(json.dumps(s0)), batch, PM)


def test_measure_state_and_params_must_agree():
    ms = referee(None, [], PM)["state"]
    rs = referee(None, [], PR)["state"]
    cs = referee(None, [], P)["state"]
    for state, params in ((ms, PR), (ms, P), (rs, PM), (cs, PM),
                          ({k: v for k, v in ms.items() if k != "tries"}, PM)):
        with pytest.raises(ValueError, match="state"):
            referee(state, [], params)


@pytest.mark.parametrize("bad", [
    {"mode": "spin"}, {"mode": ""}, {"mode": "measure", "v_mode": "chain"},
    {"mode": "measure", "v_mode": "chain", "rotate_s": "30"},
    {"measure_target_matches": "0"}, {"measure_target_matches": "x"},
    {"measure_max_s": "59"}, {"measure_max_s": "1.5"}, {"measure_max_tries": "-1"},
    {"work": "x"}, {"work": "0"},
])
def test_measure_referee_refuses_bad_params(bad):
    params = {**PM, **bad}
    if params.get("v_mode") == "chain":
        params.pop("rotate_s", None)
    with pytest.raises(ValueError, match="mode|measure_|work"):
        referee(None, [], params)


def test_measure_list_cap_is_the_tasks():
    import powchain

    assert referee_mod.MATCH_LIST_CAP == powchain.MATCH_LIST_CAP == 40
    assert referee_mod.MEASURE_CHECKS == 2


#: sha256 of a sequence of search-mode replies (chain and rotate), recorded at ae0fab2
SEARCH_GOLDEN_REFEREE = "4cdf134eb3b4f705de62e0d347df253e88318f413119ac31bba9e2ef247b4d83"


def _search_replies(extra):
    p, pr = {**P, **extra}, {**PR, **extra}
    chain = [referee(None, [], p)]
    ms = matches_under(R.v0, want=3)
    chain.append(referee(chain[-1]["state"], [msg(hit(0, *m), seq=k) for k, m in enumerate(ms)]
                         + [msg({"type": "stat", "tries": 5})], p))
    rot = [referee(None, [], pr)]
    cs = claims_under(100, want=4) + claims_under(101, want=2)
    rot.append(referee(rot[-1]["state"], [msg(rhit(*c[:4], c[4]), seq=k) for k, c in enumerate(cs)]
                       + [msg({"type": "stat", "mode": "measure", "tries": 5})], pr))
    return hashlib.sha256(json.dumps([chain, rot], sort_keys=True).encode()).hexdigest()


def test_search_mode_unchanged_referee():
    assert _search_replies({}) == SEARCH_GOLDEN_REFEREE
    # search mode named, and the measure keys (even junk ones) present: nothing changes
    for extra in ({"mode": "search"}, {"measure_target_matches": "7", "measure_max_s": "60"},
                  {"mode": "search", "measure_max_s": "x", "measure_max_tries": "-5"}):
        assert _search_replies(extra) == SEARCH_GOLDEN_REFEREE, extra


def test_a_measure_call_at_poc_exponents_is_well_under_the_budget():
    """256 stat lines (a pass after a stall at ~256 machines), two recomputed matches each, at
    b ~ 2^47 and work 2^34: two pows per line, far inside the lab's 10 s per call."""
    p = {**PM, "work": str(1 << 34), "measure_target_matches": "1000000"}
    s0 = referee(None, [], p)["state"]
    start = 1 + 8191 * (1 << 34)
    found = matches_under(v_of(E0), want=2 * 256, start=start)
    batch = [mmsg(mline(E0, [list(m[:3]) for m in found[2 * k:2 * k + 2]], tries=1 << 30), k,
                  seq=k + 1, task_id=f"t{k % 12}") for k in range(256)]
    t0 = time.perf_counter()
    r = referee(s0, batch, p)
    dt = time.perf_counter() - t0
    assert verdicts(r) == ["counted"] * 256 and r["state"]["checked"] == 512
    assert dt < 2.0, dt
