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
