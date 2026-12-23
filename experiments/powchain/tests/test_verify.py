import json
import shutil
import subprocess
import sys
from pathlib import Path

import check_chain
import derive
import powchain
import pytest
import verify
from referee import referee

HERE = Path(__file__).resolve().parent.parent
TINY4 = ["work=256", "chains=4", "difficulty=4", "groups=4", "group_size=6", "backend=cpu"]
TINY8 = ["work=256", "chains=4", "difficulty=8", "groups=4", "group_size=6", "backend=cpu"]
P8 = {"difficulty": "8", "groups": "4", "group_size": "6", "prime_seed": "0", "key_seed": "0"}
R4 = derive.run(0, 0, 4, "6", 4)
R8 = derive.run(0, 0, 4, "6", 8)


def run_task(tmp_path, monkeypatch, out, argv=TINY4, seed=0, live=None):
    """One powchain task on the CPU into ``out`` (its LAB_RUN_DIR); ``live`` = a public part
    present in LAB_LIVE_IN before it starts."""
    monkeypatch.setenv("LAB_RUN_DIR", str(out))
    monkeypatch.setenv("LAB_SEED", str(seed))
    monkeypatch.setenv("LAB_LIVE_OUT", str(out / "live_out.jsonl"))
    if live is None:
        monkeypatch.delenv("LAB_LIVE_IN", raising=False)
    else:
        f = tmp_path / f"{out.name}-live-in.json"
        f.write_text(json.dumps({"version": 1, "public": live}))
        monkeypatch.setenv("LAB_LIVE_IN", str(f))
    assert powchain.main(argv) == 0
    return out


def load(d):
    return json.loads((d / "result.json").read_text())


def save(d, res):
    (d / "result.json").write_text(json.dumps(res))


def flip(hexstr):
    return f"{int(hexstr, 16) ^ 1:0{len(hexstr)}x}"


def tampered(src, dst, fn):
    shutil.copytree(src, dst)
    res = load(dst)
    fn(res)
    save(dst, res)
    return verify.check(dst)


def test_sample_indices_are_the_entrypoints():
    for seed, xor, work in [(0, "0" * 40, 256), (7, "ab" * 20, 1 << 34), (3, "f" * 40, 64),
                            (1, "12" * 20, 10)]:
        assert verify.sample_indices(seed, xor, work) == powchain.sample_indices(seed, xor, work)


def test_verify_accepts_cpu_run_and_rejects_tampering(tmp_path, monkeypatch):
    d = run_task(tmp_path, monkeypatch, tmp_path / "ok")
    res = load(d)
    assert res["matches"] and res["started_live"] is False
    assert verify.check(d) is True
    m0 = res["matches"][0]
    out_of_range = 1 + R4.sizes[m0["group"] - 1]
    h0 = int(m0["digest"], 16)
    other_key = next(j for j in range(1, R4.sizes[m0["group"] - 1] + 1)
                     if derive.low(derive.key(0, m0["group"], j) ^ h0, 4))
    cases = {
        "sample digest": lambda r: r["samples"][5].update(digest=flip(r["samples"][5]["digest"])),
        "sample b": lambda r: r["samples"][0].update(b=r["samples"][0]["b"] + 1),
        "sample dropped": lambda r: r["samples"].pop(),
        "match b": lambda r: r["matches"][0].update(b=r["matches"][0]["b"] + 1),
        "match digest": lambda r: r["matches"][0].update(digest=flip(r["matches"][0]["digest"])),
        "match key out of range": lambda r: r["matches"][0].update(key=out_of_range),
        "match on another key": lambda r: r["matches"][0].update(key=other_key),
        "match swaps": lambda r: r["matches"][0].update(swaps=1),
        "match repeated": lambda r: r["matches"].append(dict(r["matches"][0])),
        "match outside the range": lambda r: r["matches"][0].update(b=257),
        "digest_xor": lambda r: r.update(digest_xor=flip(r["digest_xor"])),
        "tries": lambda r: r.update(tries=r["tries"] - 1),
        "not v_0": lambda r: r["switches"][0].update(v=f"{R4.v0 + 1:x}"),
        "first_step": lambda r: r["switches"][0].update(first_step=1),
        "difficulty as text": lambda r: r.update(difficulty="4"),
    }
    for k, (name, fn) in enumerate(cases.items()):
        assert tampered(d, tmp_path / f"t{k}", fn) is False, name
    # garbage of every shape is a failed check, never an exception
    bad = tmp_path / "bad"
    bad.mkdir()
    assert verify.check(bad) is False  # no result.json
    for text in ["{not json", "[]", "null", json.dumps({**res, "samples": "x"}),
                 json.dumps({**res, "switches": []}), json.dumps({**res, "matches": [None]})]:
        (bad / "result.json").write_text(text)
        assert verify.check(bad) is False, text[:40]
    assert verify.check(tmp_path / "missing") is False


def test_verify_checks_the_commitment_when_every_try_is_sampled(tmp_path, monkeypatch):
    argv = ["work=64", "chains=4", *TINY4[2:]]
    d = run_task(tmp_path, monkeypatch, tmp_path / "small", argv)
    assert verify.check(d) is True
    honest = load(d)["digest_xor"]
    assert sorted(s["index"] for s in load(d)["samples"]) == list(range(64))
    # a false digest_xor redraws the indices and fails on their order; with the draw held fixed
    # it is the XOR of the 64 shipped digests (every try's) that catches it
    real = verify.sample_indices
    monkeypatch.setattr(verify, "sample_indices", lambda s, _x, w: real(s, honest, w))
    assert verify.check(d) is True
    assert tampered(d, tmp_path / "xor", lambda r: r.update(digest_xor=flip(r["digest_xor"]))) \
        is False


def test_verify_live_started_task_not_held_to_v0(tmp_path, monkeypatch):
    v3 = pow(R4.v0, 12345, R4.p)
    d = run_task(tmp_path, monkeypatch, tmp_path / "live", live={"swaps": 3, "v": f"{v3:x}"})
    res = load(d)
    assert res["started_live"] is True
    assert res["switches"][0]["swaps"] == 3 and int(res["switches"][0]["v"], 16) == v3
    assert verify.check(d) is True
    # the same file claiming a cold start is held to v_0 (R-P5) and fails
    assert tampered(d, tmp_path / "cold", lambda r: r.update(started_live=False)) is False
    # a cold start that does begin at v_0 but under another swap number fails too
    s = run_task(tmp_path, monkeypatch, tmp_path / "static")
    assert tampered(s, tmp_path / "cold2", lambda r: [
        r["switches"][0].update(swaps=2), *(x.update(swaps=2) for x in r["samples"]),
        *(x.update(swaps=2) for x in r["matches"])]) is False


def test_verify_accepts_a_result_with_a_mid_run_switch(tmp_path, monkeypatch):
    live = tmp_path / "mid-live.json"
    v1 = pow(R4.v0, 99, R4.p)
    live.write_text(json.dumps({"public": {"swaps": 0, "v": f"{R4.v0:x}"}}))
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)
    real, calls = powchain.read_live, []

    def hooked(*args, **kwargs):  # the lab rewriting the file after the task's third re-read
        calls.append(1)
        if len(calls) == 4:
            live.write_text(json.dumps({"public": {"swaps": 1, "v": f"{v1:x}"}}))
        return real(*args, **kwargs)

    monkeypatch.setattr(powchain, "read_live", hooked)
    out = tmp_path / "mid"
    monkeypatch.setenv("LAB_RUN_DIR", str(out))
    monkeypatch.setenv("LAB_SEED", "2")
    monkeypatch.setenv("LAB_LIVE_IN", str(live))
    monkeypatch.delenv("LAB_LIVE_OUT", raising=False)
    assert powchain.main(TINY4) == 0
    res = load(out)
    assert [s["swaps"] for s in res["switches"]] == [0, 1]
    assert {s["swaps"] for s in res["samples"]} == {0, 1}
    assert verify.check(out) is True
    # moving the switch moves which v every later step is checked under
    assert tampered(out, tmp_path / "moved",
                    lambda r: r["switches"][1].update(first_step=r["switches"][1]["first_step"] + 1)
                    ) is False


def test_defaults_are_the_entrypoints():
    assert verify.DEFAULTS == {k: powchain.DEFAULTS[k] for k in verify.DEFAULTS}


def test_verify_holds_a_result_to_its_assigned_task(tmp_path, monkeypatch):
    """With the lab's run spec above it, a result must be its task's: the seed and every key
    the task set (or left at its default). Without one, self-consistency is all there is."""
    run = tmp_path / "runs" / "20261221-120000-abc123"
    run.mkdir(parents=True)
    over = ["work=256", "chains=4", "difficulty=4", "groups=4", "group_size=6", "backend=cpu"]
    no_d = [o for o in over if not o.startswith("difficulty=")]  # ran at the default D=52
    (run / "fleet_spec.json").write_text(json.dumps({"run_id": run.name, "tasks": [
        {"task_id": "1a2b3c4d-s0", "overrides": over, "seed": 0, "cycles": 1.0},
        {"task_id": "1a2b3c4d-s1", "overrides": over, "seed": 1, "cycles": 1.0},
        {"task_id": "9f9f9f9f-s0", "overrides": no_d, "seed": 0, "cycles": 1.0},
    ]}))
    honest = run_task(tmp_path, monkeypatch, tmp_path / "honest", TINY4, seed=0)
    forged = run_task(tmp_path, monkeypatch, tmp_path / "forged",
                      [*TINY4[:2], "difficulty=2", *TINY4[3:]], seed=0)  # honest work at D=2
    k = iter(range(100))

    def staged(src, tid):  # where the loop puts a result it checks
        dst = run / ".staging" / f"{tid}-{next(k)}-0123abcd" / "files"
        shutil.copytree(src, dst)
        return dst

    assert verify.check(staged(honest, "1a2b3c4d-s0")) is True
    assert verify.check(forged) is True  # no spec above it: self-consistent, so it passes
    assert verify.check(staged(forged, "1a2b3c4d-s0")) is False  # D=2 is not the task's D=4
    assert verify.check(staged(honest, "1a2b3c4d-s1")) is False  # seed 0's work as seed 1
    assert verify.check(staged(honest, "9f9f9f9f-s0")) is False  # that task ran at D=52
    # a spec planted in the result's own files is never read
    planted = staged(forged, "1a2b3c4d-s0")
    (planted / "fleet_spec.json").write_text(json.dumps({"tasks": [
        {"task_id": "1a2b3c4d-s0", "overrides": [*TINY4[:2], "difficulty=2", *TINY4[3:]],
         "seed": 0}]}))
    assert verify.check(planted) is False
    # a kept output (tasks/<task_id>) is named the same way
    kept = run / "tasks" / "1a2b3c4d-s0"
    shutil.copytree(honest, kept)
    assert verify.check(kept) is True
    # a directory naming no known task: any task of the result's seed may claim it
    assert verify.check(staged(honest, "unknown~0123456789ab")) is True
    seed5 = run_task(tmp_path, monkeypatch, tmp_path / "s5", TINY4, seed=5)
    assert verify.check(staged(seed5, "unknown~0123456789ab")) is False  # no task of seed 5
    # the spec is the laptop's: unreadable means "cannot check here" (a local fault), not "no"
    (run / "fleet_spec.json").write_text("{broken")
    with pytest.raises(RuntimeError):
        verify.check(staged(honest, "1a2b3c4d-s0"))


def test_verify_bounds_every_number_before_any_work(tmp_path, monkeypatch):
    d = run_task(tmp_path, monkeypatch, tmp_path / "ok")
    calls = []

    def boom(*args, **kwargs):
        calls.append(args)
        raise AssertionError("derived before the bounds were checked")

    monkeypatch.setattr(verify, "_PRIMES", {})
    monkeypatch.setattr(verify, "_CONSTANTS", {})
    monkeypatch.setattr(verify.derive, "derive_prime", boom)
    monkeypatch.setattr(verify.derive, "group_sizes", boom)
    m0 = load(d)["matches"][0]
    monkeypatch.setattr(verify, "MAX_MATCHES", len(load(d)["matches"]))  # the honest count
    cases = {
        "groups": lambda r: r.update(groups=10**11),
        "group size": lambda r: r.update(group_size="1-100000"),
        "group size text": lambda r: r.update(group_size="1" * 40),
        "chains": lambda r: r.update(work=1 << 22, tries=1 << 22, chains=1 << 21),
        "work": lambda r: r.update(work=1 << 51, tries=1 << 51),
        "difficulty": lambda r: r.update(difficulty=65),
        "prime_seed": lambda r: r.update(prime_seed=1 << 64),
        "key_seed": lambda r: r.update(key_seed=-1),
        "matches": lambda r: r["matches"].append(dict(m0)),
        "switches": lambda r: r.update(switches=[]),
    }
    for n, (name, fn) in enumerate(cases.items()):
        assert tampered(d, tmp_path / f"b{n}", fn) is False, name
    assert calls == []


def test_verify_caps_matches_at_a_cost_the_laptop_can_bear(tmp_path, monkeypatch):
    """M-6: a hostile result listing more than 2**13 matches is refused before any is checked
    (each costs a pow on the laptop), with the constant as shipped."""
    d = run_task(tmp_path, monkeypatch, tmp_path / "ok")
    assert verify.MAX_MATCHES == 1 << 13
    m0 = load(d)["matches"][0]
    assert tampered(d, tmp_path / "big",
                    lambda r: r.update(matches=[dict(m0) for _ in range((1 << 13) + 1)])) is False


def test_verify_caches_are_bounded(tmp_path, monkeypatch):
    d = run_task(tmp_path, monkeypatch, tmp_path / "ok")
    monkeypatch.setattr(verify, "_PRIMES", {})
    monkeypatch.setattr(verify, "_CONSTANTS", {})
    derived = []

    def fake_prime(seed, bits=2048):  # the real one takes 1-3 s per seed
        derived.append(seed)
        return R4.p

    monkeypatch.setattr(verify.derive, "derive_prime", fake_prime)
    for ps in range(10):
        tampered(d, tmp_path / f"p{ps}", lambda r, ps=ps: r.update(prime_seed=ps))
        assert len(verify._PRIMES) <= verify.CACHE_MAX
        assert len(verify._CONSTANTS) <= verify.CACHE_MAX
    assert derived == list(range(10))
    tampered(d, tmp_path / "again9", lambda r: r.update(prime_seed=9))  # recent: still cached
    assert derived == list(range(10))
    assert verify.check(d) is True  # prime_seed 0 was evicted long ago: derived once more
    assert derived == [*range(10), 0]


# ---- check_chain -------------------------------------------------------------------------------


def hit(swaps, b, i, j, h):
    return {"type": "hit", "swaps": swaps, "b": b, "group": i, "key": j, "digest": f"{h:040x}"}


def msg(payload, seq):
    return {"task_id": "t0", "attempt": 1, "machine": "m0", "seq": seq,
            "received_at": "2026-12-21T12:00:00+00:00", "payload": payload}


def first_match(v, groups, start=1):
    b, y = start, pow(v, start, R8.p)
    while True:
        h = derive.digest(y)
        for i, j in sorted(R8.index.get(derive.low(h, 8), [])):
            if i in groups:
                return b, i, j, h
        b, y = b + 1, y * v % R8.p


def simulate_run(tmp_path, monkeypatch):
    """A finished live run on disk as the lab leaves it: the referee driven to `done` (with a
    stale match in every batch after the first), live/state.json, and two verified tasks, one
    cold-started at v_0 and one started live at v_2."""
    run = tmp_path / "runs" / "20261221-120000-abc123"
    r = referee(None, [], P8)
    v, prev, n = R8.v0, None, 0
    while not r["done"]:
        b, i, j, h = first_match(v, set(r["state"]["open"]), start=1 + 1000 * n)
        batch = [msg(hit(n, b, i, j, h), 2 * n)]
        if prev is not None:
            batch.append(msg(hit(n - 1, *prev), 2 * n + 1))
        r = referee(r["state"], batch, P8)
        assert r["verdicts"][0]["verdict"] == "accepted"
        prev, v, n = (b, i, j, h), pow(v, b, R8.p), n + 1
    (run / "live").mkdir(parents=True)
    # the shape lab.fleet.live.LiveRun writes (its _snapshot): the referee's own state is under
    # "referee_state", beside the run params the referee was called with
    (run / "live" / "state.json").write_text(json.dumps({
        "format": 1, "version": n, "public": r["public"], "referee_state": r["state"],
        "done": r["done"], "reason": r["reason"], "summary": r["summary"],
        "params": {**P8, "work": "256", "chains": "4", "backend": "cpu"},
        "published_at": {str(k): f"2026-12-21T12:0{k}:00+00:00" for k in range(n + 1)},
        "calls": n + 1, "messages": 2 * n - 1, "dropped": [], "tail": []}))
    vs = [int(x, 16) for x in r["state"]["vs"]]
    run_task(tmp_path, monkeypatch, run / "tasks" / "t0", TINY8, seed=0)
    run_task(tmp_path, monkeypatch, run / "tasks" / "t1", TINY8, seed=1,
             live={"swaps": 2, "v": f"{vs[2]:x}"})
    return run


def edit_json(path, fn):
    doc = json.loads(path.read_text())
    fn(doc)
    path.write_text(json.dumps(doc))


def test_check_chain_on_a_simulated_run(tmp_path, monkeypatch):
    run = simulate_run(tmp_path, monkeypatch)
    out = check_chain.check_run(run)
    assert out == {"ok": True, "solutions": 4, "errors": [], "foreign_v": [], "tasks_checked": 2}
    cp = subprocess.run([sys.executable, str(HERE / "check_chain.py"), str(run)],
                        capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert cp.returncode == 0, cp.stderr
    assert json.loads(cp.stdout)["ok"] is True

    # a task that worked under a v the chain never had
    t1 = run / "tasks" / "t1" / "result.json"
    good_t1 = t1.read_text()
    edit_json(t1, lambda r: r["switches"][0].update(v=flip(r["switches"][0]["v"])))
    out = check_chain.check_run(run)
    assert out["ok"] is False and out["errors"] == []
    assert [(f["task"], f["swaps"]) for f in out["foreign_v"]] == [("t1", 2)]
    cp = subprocess.run([sys.executable, str(HERE / "check_chain.py"), str(run)],
                        capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert cp.returncode == 1 and json.loads(cp.stdout)["foreign_v"]
    t1.write_text(good_t1)

    state = run / "live" / "state.json"
    good_state = state.read_text()

    def broken(fn):
        state.write_text(good_state)
        edit_json(state, fn)
        res = check_chain.check_run(run)
        state.write_text(good_state)
        return res

    sols = lambda d: d["referee_state"]["solutions"]  # noqa: E731
    out = broken(lambda d: sols(d)[1].update(b=sols(d)[1]["b"] + 1))
    assert out["ok"] is False and out["errors"] and out["solutions"] < 4
    out = broken(lambda d: sols(d)[2].update(group=sols(d)[0]["group"]))
    assert out["ok"] is False and any("solved twice" in e for e in out["errors"])
    vs = lambda d: d["referee_state"]["vs"]  # noqa: E731
    out = broken(lambda d: vs(d).__setitem__(3, flip(vs(d)[3])))
    assert out["ok"] is False
    out = broken(lambda d: d.update(done=False))  # N solutions iff done
    assert out["ok"] is False
    out = broken(lambda d: [sols(d).pop(), vs(d).pop(),
                            d["referee_state"].update(swaps=3)])  # done with 3 of 4
    assert out["ok"] is False
    # a file from before the loop wrote "referee_state" keeps the referee's state under "state"
    out = broken(lambda d: d.update(state=d.pop("referee_state")))
    assert out["ok"] is True and out["solutions"] == 4
    assert check_chain.check_run(run)["ok"] is True


def test_check_chain_params_from_argv_and_refusals(tmp_path, monkeypatch):
    run = simulate_run(tmp_path, monkeypatch)
    shutil.rmtree(run / "tasks")
    # no task finished: the params the loop called the referee with are in the state file
    out = check_chain.check_run(run)
    assert out == {"ok": True, "solutions": 4, "errors": [], "foreign_v": [], "tasks_checked": 0}
    edit_json(run / "live" / "state.json", lambda d: d.pop("params"))
    out = check_chain.check_run(run)  # nothing says which keys/p the run used
    assert out["ok"] is False and any("params" in e for e in out["errors"])
    out = check_chain.check_run(run, P8)
    assert out == {"ok": True, "solutions": 4, "errors": [], "foreign_v": [], "tasks_checked": 0}
    assert check_chain.main([str(run), *(f"{k}={v}" for k, v in P8.items())]) == 0
    # another key_seed gives another v_0: the chain does not start where the run says it did
    assert check_chain.check_run(run, {**P8, "key_seed": "1"})["ok"] is False
    # no state at all
    assert check_chain.main([str(tmp_path / "nowhere")]) == 1


def test_check_chain_usage(capsys):
    assert check_chain.main([]) == 1
    err = capsys.readouterr().err
    assert "python check_chain.py runs/<run_id>" in err and "key_seed=K" in err


# ---- rotate mode -------------------------------------------------------------------------------

ROT = [*TINY4, "v_mode=rotate", "rotate_s=10"]


def rotate_clock(start=1000.0, tick=4.0):
    n = iter(range(10**6))
    return lambda: start + tick * next(n)


def run_rotate_task(tmp_path, monkeypatch, out, argv=ROT, seed=0, tick=4.0):
    monkeypatch.setattr(powchain, "wall_clock", rotate_clock(tick=tick))
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)
    return run_task(tmp_path, monkeypatch, out, argv, seed=seed)


def test_verify_accepts_a_rotate_run_and_rejects_forgery(tmp_path, monkeypatch):
    d = run_rotate_task(tmp_path, monkeypatch, tmp_path / "rot")
    res = load(d)
    assert len(res["switches"]) >= 3 and res["matches"] and res["v_mode"] == "rotate"
    assert verify.check(d) is True
    m0 = res["matches"][0]
    other_epoch = next(s["epoch"] for s in res["switches"] if s["epoch"] != m0["epoch"])
    cases = {
        "match epoch to another switch's": lambda r: r["matches"][0].update(epoch=other_epoch),
        "match epoch + 1": lambda r: r["matches"][0].update(epoch=m0["epoch"] + 1),
        "match epoch to 0": lambda r: r["matches"][0].update(epoch=0),
        "match swaps instead": lambda r: r["matches"][0].update(
            swaps=r["matches"][0].pop("epoch")),
        "match digest": lambda r: r["matches"][0].update(digest=flip(m0["digest"])),
        "match b": lambda r: r["matches"][0].update(b=m0["b"] + 1),
        "forged extra claim": lambda r: r["matches"].append(
            {**m0, "b": m0["b"] + 1, "digest": flip(m0["digest"])}),
        "match repeated": lambda r: r["matches"].append(dict(m0)),
        "sample epoch": lambda r: r["samples"][3].update(epoch=r["samples"][3]["epoch"] + 1),
        "sample digest": lambda r: r["samples"][5].update(digest=flip(r["samples"][5]["digest"])),
        "switch v": lambda r: r["switches"][1].update(v=flip(r["switches"][1]["v"])),
        "switch epoch": lambda r: r["switches"][1].update(epoch=r["switches"][1]["epoch"] + 1),
        "switch epochs not rising": lambda r: r["switches"][1].update(
            epoch=r["switches"][0]["epoch"]),
        "first switch is chain v_0": lambda r: r["switches"][0].update(
            v=f"{R4.v0:x}", epoch=0),
        "switch moved": lambda r: r["switches"][1].update(
            first_step=r["switches"][1]["first_step"] + 1),
        "mode flipped to chain": lambda r: r.update(v_mode="chain"),
        "mode dropped": lambda r: r.pop("v_mode"),
        "rotate_s missing": lambda r: r.pop("rotate_s"),
        "rotate_s zero": lambda r: r.update(rotate_s=0),
        "rotate_s text": lambda r: r.update(rotate_s="10"),
        "unknown mode": lambda r: r.update(v_mode="spin"),
    }
    for k, (name, fn) in enumerate(cases.items()):
        assert tampered(d, tmp_path / f"r{k}", fn) is False, name
    # one that moves rotate_s does not change what a result is checked under (the epoch names v)
    assert tampered(d, tmp_path / "rs", lambda r: r.update(rotate_s=11)) is True


def test_verify_rotate_task_is_held_to_its_assignment(tmp_path, monkeypatch):
    rot = run_rotate_task(tmp_path, monkeypatch, tmp_path / "rot")
    chain = run_task(tmp_path, monkeypatch, tmp_path / "chain")
    tasks = lambda over: [{"task_id": "t", "overrides": over, "seed": 0}]  # noqa: E731
    res_r, res_c = load(rot), load(chain)
    assert verify.check_result(res_r, tasks(ROT), "t") is True
    assert verify.check_result(res_c, tasks(TINY4), "t") is True
    assert verify.check_result(res_r, tasks(TINY4), "t") is False  # the task ran in chain mode
    assert verify.check_result(res_c, tasks(ROT), "t") is False  # a chain result for a rotate task
    assert verify.check_result(res_r, tasks([*ROT, "rotate_s=11"]), "t") is False
    assert verify.check_result(res_r, tasks([*TINY4, "v_mode=rotate"]), "t") is False  # 30 != 10
    assert verify.check_result(res_c, tasks([*TINY4, "v_mode=chain", "rotate_s=7"]), "t") is True


# ---- check_chain, rotate mode --------------------------------------------------------------------

PROT = {**P8, "v_mode": "rotate", "rotate_s": "10"}
ROT8 = [*TINY8, "v_mode=rotate", "rotate_s=10"]


def v_at(e):
    return derive.derive_v(0, e, R8.p)


def first_match_at(e, groups, start=1):
    b, y = start, pow(v_at(e), start, R8.p)
    while True:
        h = derive.digest(y)
        for i, j in sorted(R8.index.get(derive.low(h, 8), [])):
            if i in groups:
                return b, i, j, h
        b, y = b + 1, y * v_at(e) % R8.p


def simulate_rotate_run(tmp_path, monkeypatch):
    """A finished rotate run as the lab leaves it: the rotate referee driven to done with one
    solution per epoch (plus a repeat and a second claim on a solved group in later batches),
    live/state.json, and two verified rotate tasks."""
    run = tmp_path / "runs" / "20261221-120000-rot123"
    r = referee(None, [], PROT)
    n, prev = 0, None
    while not r["done"]:
        e = 100 + n
        b, i, j, h = first_match_at(e, set(r["state"]["open"]), start=1 + 1000 * n)
        batch = [msg({"type": "hit", "epoch": e, "b": b, "group": i, "key": j,
                      "digest": f"{h:040x}"}, 2 * n)]
        if prev is not None:
            batch.append(msg(prev, 2 * n + 1))  # an earlier claim again: duplicate
        r = referee(r["state"], batch, PROT)
        assert r["verdicts"][0]["verdict"] == "accepted"
        prev, n = batch[0]["payload"], n + 1
    (run / "live").mkdir(parents=True)
    (run / "live" / "state.json").write_text(json.dumps({
        "format": 1, "version": n, "public": r["public"], "referee_state": r["state"],
        "done": r["done"], "reason": r["reason"], "summary": r["summary"],
        "params": {**PROT, "work": "256", "chains": "4", "backend": "cpu"},
        "published_at": {}, "calls": n + 1, "messages": 2 * n - 1, "dropped": [], "tail": []}))
    run_rotate_task(tmp_path, monkeypatch, run / "tasks" / "t0", ROT8, seed=0)
    run_rotate_task(tmp_path, monkeypatch, run / "tasks" / "t1", ROT8, seed=1, tick=7.0)
    return run


def test_check_chain_rotate_on_a_simulated_run(tmp_path, monkeypatch):
    run = simulate_rotate_run(tmp_path, monkeypatch)
    out = check_chain.check_run(run)
    assert out == {"ok": True, "mode": "rotate", "solutions": 4, "errors": [], "foreign_v": [],
                   "tasks_checked": 2}
    cp = subprocess.run([sys.executable, str(HERE / "check_chain.py"), str(run)],
                        capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert cp.returncode == 0, cp.stderr
    assert json.loads(cp.stdout)["mode"] == "rotate"

    state = run / "live" / "state.json"
    good = state.read_text()

    def broken(fn):
        state.write_text(good)
        edit_json(state, fn)
        res = check_chain.check_run(run)
        state.write_text(good)
        return res

    sols = lambda d: d["referee_state"]["solutions"]  # noqa: E731
    # a solution under the wrong v: its epoch moved by one (digest is then not v_e's)
    out = broken(lambda d: sols(d)[1].update(epoch=sols(d)[1]["epoch"] + 1))
    assert out["ok"] is False and out["solutions"] == 3 and out["mode"] == "rotate"
    assert any("solution 2" in e for e in out["errors"])
    out = broken(lambda d: sols(d)[0].update(epoch=0))
    assert out["ok"] is False and out["solutions"] == 3
    out = broken(lambda d: sols(d)[2].update(b=sols(d)[2]["b"] + 1))
    assert out["ok"] is False
    out = broken(lambda d: sols(d)[2].update(group=sols(d)[0]["group"]))
    assert out["ok"] is False and any("solved twice" in e for e in out["errors"])
    out = broken(lambda d: sols(d)[0].update(key=sols(d)[0]["key"] + 1000))
    assert out["ok"] is False
    out = broken(lambda d: d.update(done=False))
    assert out["ok"] is False
    out = broken(lambda d: [sols(d).pop(), d["referee_state"]["open"].clear()])
    assert out["ok"] is False  # done with 3 of 4 and nothing open
    out = broken(lambda d: d["referee_state"].update(open=[1, 2, 3, 4]))
    assert out["ok"] is False
    out = broken(lambda d: d["public"].update(solved_hex="1"))
    assert out["ok"] is False
    out = broken(lambda d: d["referee_state"].pop("mode"))  # a chain-shaped state under rotate
    assert out["ok"] is False
    # a task that worked under a v the run never had
    t1 = run / "tasks" / "t1" / "result.json"
    keep = t1.read_text()
    edit_json(t1, lambda r: r["switches"][1].update(v=flip(r["switches"][1]["v"])))
    out = check_chain.check_run(run)
    assert out["ok"] is False and [f["task"] for f in out["foreign_v"]] == ["t1"]
    assert out["foreign_v"][0]["epoch"] == load(run / "tasks" / "t1")["switches"][1]["epoch"]
    t1.write_text(keep)
    # a task that ran in chain mode in a rotate run
    edit_json(t1, lambda r: r.pop("v_mode"))
    assert check_chain.check_run(run)["ok"] is False
    t1.write_text(keep)
    assert check_chain.check_run(run)["ok"] is True


def test_check_chain_rotate_params_from_argv(tmp_path, monkeypatch):
    run = simulate_rotate_run(tmp_path, monkeypatch)
    shutil.rmtree(run / "tasks")
    edit_json(run / "live" / "state.json", lambda d: d.pop("params"))
    out = check_chain.check_run(run, P8)  # nothing says it is a rotate run: read as chain
    assert out["ok"] is False
    out = check_chain.check_run(run, {**P8, "v_mode": "rotate", "rotate_s": "10"})
    assert out["ok"] is True and out["mode"] == "rotate"
    assert check_chain.main([str(run), *(f"{k}={v}" for k, v in PROT.items())]) == 0
    assert check_chain.main([str(run), "v_count=4"]) == 1


def test_verify_accepts_a_rotate_result_with_solved_groups_left_out(tmp_path, monkeypatch):
    """The lab relies on this: a task that skips hits on solved groups (matches is then not
    complete) still verifies, including when a sampled try is a match on a solved group."""
    live = {"mode": "rotate", "solved": 3, "solved_hex": "7"}  # groups 1-3 solved
    monkeypatch.setattr(powchain, "wall_clock", rotate_clock())
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)
    d = run_task(tmp_path, monkeypatch, tmp_path / "masked", ROT, live=live)
    res = load(d)
    assert {m["group"] for m in res["matches"]} <= {4}
    solved_hit = [s for s in res["samples"] if any(
        i in (1, 2, 3) for i, _ in R4.index.get(
            derive.low(int(s["digest"], 16), 4), []))]
    assert solved_hit, "a sampled try must be a match on a solved group"
    assert verify.check_result(res) is True
    assert verify.check(d) is True


def test_verify_checks_solved_matches_like_matches(tmp_path, monkeypatch):
    live = {"mode": "rotate", "solved": 3, "solved_hex": "7"}  # groups 1-3 solved
    monkeypatch.setattr(powchain, "wall_clock", rotate_clock())
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)
    d = run_task(tmp_path, monkeypatch, tmp_path / "masked", ROT, live=live)
    res = load(d)
    assert res["solved_matches"] and {m["group"] for m in res["solved_matches"]} <= {1, 2, 3}
    assert verify.check(d) is True
    s0 = res["solved_matches"][0]
    cases = {
        "digest": lambda r: r["solved_matches"][0].update(digest=flip(s0["digest"])),
        "b": lambda r: r["solved_matches"][0].update(b=s0["b"] + 1),
        "epoch": lambda r: r["solved_matches"][0].update(epoch=s0["epoch"] + 1),
        "group out of range": lambda r: r["solved_matches"][0].update(group=99),
        "key out of range": lambda r: r["solved_matches"][0].update(key=10**6),
        "not a match": lambda r: r["solved_matches"][0].update(key=s0["key"] % 8 + 1)
        if s0["key"] % 8 + 1 != s0["key"] else r["solved_matches"][0].update(key=1, group=4),
        "repeated": lambda r: r["solved_matches"].append(dict(s0)),
        "also a match": lambda r: r["matches"].append(dict(s0)),
        "not a hit": lambda r: r["solved_matches"][0].update(type="stat"),
        "not a list": lambda r: r.update(solved_matches={"a": 1}),
        "over the cap": lambda r: r.update(
            solved_matches=[dict(s0, b=s0["b"] + n) for n in range(verify.MAX_MATCHES + 1)]),
    }
    for k, (name, fn) in enumerate(cases.items()):
        assert tampered(d, tmp_path / f"s{k}", fn) is False, name
    # an older result without the field still verifies
    assert tampered(d, tmp_path / "old", lambda r: r.pop("solved_matches")) is True


def test_the_tasks_solved_matches_cap_is_the_verifiers_cap():
    """A task that lists more than the verifier accepts would fail verification (a strike)."""
    assert powchain.MAX_SOLVED_MATCHES == verify.MAX_MATCHES


# ---- measure mode ------------------------------------------------------------------------------

MEAS = [*ROT, "mode=measure"]


def test_verify_accepts_measure_result_and_rejects_forged_match(tmp_path, monkeypatch):
    d = run_rotate_task(tmp_path, monkeypatch, tmp_path / "meas", MEAS)
    res = load(d)
    assert res["mode"] == "measure" and res["v_mode"] == "rotate" and res["matches"]
    assert "solved_matches" not in res
    assert verify.check(d) is True
    m0 = res["matches"][0]
    other = next(k for k in range(1, 7)
                 if derive.low(derive.key(0, m0["group"], k) ^ int(m0["digest"], 16), 4))
    cases = {
        "match digest": lambda r: r["matches"][0].update(digest=flip(m0["digest"])),
        "match b": lambda r: r["matches"][0].update(b=m0["b"] + 1),
        "match epoch": lambda r: r["matches"][0].update(epoch=m0["epoch"] + 1),
        "match key": lambda r: r["matches"][0].update(key=other),
        "forged extra claim": lambda r: r["matches"].append(
            {**m0, "b": m0["b"] + 1, "digest": flip(m0["digest"])}),
        "match repeated": lambda r: r["matches"].append(dict(m0)),
        "unknown mode": lambda r: r.update(mode="spin"),
        "mode not a string": lambda r: r.update(mode=1),
        "measure in chain mode": lambda r: r.update(v_mode="chain"),
        "measure without v_mode": lambda r: r.pop("v_mode"),
        "solved_matches in a measure result": lambda r: r.update(solved_matches=[]),
    }
    for k, (name, fn) in enumerate(cases.items()):
        assert tampered(d, tmp_path / f"m{k}", fn) is False, name
    # held to its assignment: a measure result answers a measure task only, and back
    rot = run_rotate_task(tmp_path, monkeypatch, tmp_path / "rot")
    tasks = lambda over: [{"task_id": "t", "overrides": over, "seed": 0}]  # noqa: E731
    keys = ["measure_target_matches=9", "measure_max_s=600", "measure_max_tries=0"]
    assert verify.check_result(res, tasks(MEAS), "t") is True
    assert verify.check_result(res, tasks([*MEAS, *keys]), "t") is True  # the referee's keys
    assert verify.check_result(res, tasks(ROT), "t") is False
    assert verify.check_result(res, tasks([*ROT, "mode=search"]), "t") is False
    assert verify.check_result(load(rot), tasks(MEAS), "t") is False
    assert verify.check_result(load(rot), tasks([*ROT, "mode=search", *keys]), "t") is True
    # a dropped mode reads as a search result: self-consistent, but not the measure task's
    plain = {k: v for k, v in res.items() if k != "mode"}
    assert verify.check_result(plain) is True
    assert verify.check_result(plain, tasks(MEAS), "t") is False


def test_verify_defaults_carry_the_mode():
    assert verify.DEFAULTS["mode"] == powchain.DEFAULTS["mode"] == "search"
