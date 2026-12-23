import json
import subprocess
import sys
from pathlib import Path

import derive
import powchain
import pytest

HERE = Path(__file__).resolve().parent.parent
TINY = ["work=256", "chains=4", "difficulty=8", "groups=4", "group_size=8", "backend=cpu"]


def run_main(tmp_path, monkeypatch, argv=TINY, seed=0, live_in=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("LAB_SEED", str(seed))
    monkeypatch.setenv("LAB_LIVE_OUT", str(tmp_path / "out.jsonl"))
    if live_in:
        monkeypatch.setenv("LAB_LIVE_IN", str(live_in))
    else:
        monkeypatch.delenv("LAB_LIVE_IN", raising=False)
    assert powchain.main(argv) == 0
    return json.loads((tmp_path / "run" / "result.json").read_text())


def recheck(res, v_of):
    """Independent re-check of a result with derive alone: v_of(swaps) -> v."""
    r = derive.run(res["prime_seed"], res["key_seed"], res["groups"], res["group_size"],
                   res["difficulty"])
    for m in res["matches"]:
        h = derive.digest(pow(v_of(m["swaps"]), m["b"], r.p))
        assert f"{h:040x}" == m["digest"]
        assert derive.low(h, res["difficulty"]) == derive.low(
            derive.key(res["key_seed"], m["group"], m["key"]), res["difficulty"])


def test_static_run_starts_at_v0(tmp_path, monkeypatch):
    res = run_main(tmp_path, monkeypatch)
    r = derive.run(0, 0, 4, "8", 8)
    assert res["started_live"] is False and res["tries"] == 256
    assert [s["swaps"] for s in res["switches"]] == [0]
    assert int(res["switches"][0]["v"], 16) == r.v0 and res["switches"][0]["first_step"] == 0
    assert len(res["samples"]) == 64
    for s in res["samples"]:
        assert s["b"] == 1 + s["index"]
        assert s["digest"] == f"{derive.digest(pow(r.v0, s['b'], r.p)):040x}"
    xor = 0
    for b in range(1, 257):
        xor ^= derive.digest(pow(r.v0, b, r.p))
    assert res["digest_xor"] == f"{xor:040x}"
    assert [s["index"] for s in res["samples"]] == powchain.sample_indices(
        0, res["digest_xor"], 256)
    run = tmp_path / "run"
    assert json.loads((run / "effective_config.json").read_text())["difficulty"] == "8"
    names = [json.loads(line)["name"] for line in (run / "metrics.jsonl").read_text().split("\n")
             if line]
    assert names[-2:] == ["tries", "tries_per_s"]


def test_cpu_run_finds_and_reports_matches(tmp_path, monkeypatch):
    res = run_main(tmp_path, monkeypatch, [*TINY[:2], "difficulty=4", *TINY[3:]])
    assert res["matches"], "difficulty 4 with 32 keys over 256 tries must match"
    r = derive.run(0, 0, 4, "8", 4)
    recheck(res, lambda e: r.v0)
    lines = [json.loads(x) for x in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert lines == res["matches"]
    assert all(set(m) == {"type", "swaps", "b", "group", "key", "digest", "found_at"}
               for m in lines)
    # completeness: every (b, i, j) that matches under v0 is reported
    expect = {(b, i, j) for b in range(1, 257)
              for i, j in r.index.get(derive.low(derive.digest(pow(r.v0, b, r.p)), 4), [])}
    assert {(m["b"], m["group"], m["key"]) for m in res["matches"]} == expect


def test_task_seed_shifts_the_exponent_range(tmp_path, monkeypatch):
    res = run_main(tmp_path, monkeypatch, seed=3)
    assert {s["b"] for s in res["samples"]} <= set(range(1 + 3 * 256, 1 + 4 * 256))


def test_cpu_run_switches_on_a_new_live_in(tmp_path, monkeypatch):
    r = derive.run(0, 0, 4, "8", 4)
    live = tmp_path / "live.json"
    v1 = 1234567 % r.p
    live.write_text(json.dumps({"version": 1, "public": {"swaps": 1, "v": f"{r.v0:x}"}}))
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)
    real, calls = powchain.read_live, []

    def hooked(path, p=None):  # the lab rewriting the file mid-run, after the third re-read
        calls.append(1)
        if len(calls) == 4:
            live.write_text(json.dumps({"public": {"swaps": 2, "v": f"{v1:x}"}}))
        return real(path, p)

    monkeypatch.setattr(powchain, "read_live", hooked)
    res = run_main(tmp_path, monkeypatch, [*TINY[:2], "difficulty=4", *TINY[3:]], live_in=live)
    assert res["started_live"] is True
    sw = res["switches"]
    assert [s["swaps"] for s in sw] == [1, 2]
    assert sw[0]["first_step"] == 0 and sw[1]["first_step"] == 24  # 4th call = step 24 of 64
    vs = {1: r.v0, 2: v1}
    recheck(res, lambda e: vs[e])
    assert {m["swaps"] for m in res["matches"]} == {1, 2}
    # the chains carried on at their own exponents under the new v
    for s in res["samples"]:
        assert s["swaps"] == (2 if s["index"] % 64 >= 24 else 1)
        assert s["digest"] == f"{derive.digest(pow(vs[s['swaps']], s['b'], r.p)):040x}"
    # an older or equal swaps number never switches back
    live.write_text(json.dumps({"public": {"swaps": 1, "v": "2"}}))
    assert powchain.read_live(str(live)) == (1, 2)


def test_read_live_tolerates_garbage(tmp_path):
    f = tmp_path / "x"
    assert powchain.read_live(None) is None and powchain.read_live(str(f)) is None
    f.write_text("{not json")
    assert powchain.read_live(str(f)) is None
    f.write_text(json.dumps({"public": {"swaps": True, "v": "1"}}))
    assert powchain.read_live(str(f)) is None


@pytest.mark.parametrize("bad", [
    ["work=100", "chains=3"], ["difficulty=0"], ["difficulty=65"], ["groups=0"],
    ["group_size=9-3"], ["group_size=x"], ["backend=tpu"], ["work=abc"], ["bogus=1"],
    ["backend=gpu"], ["launch_s=0"],
])
def test_bad_config_exits_1_before_work(tmp_path, bad):
    env = {"LAB_RUN_DIR": str(tmp_path / "run"), "LAB_SEED": "0", "PATH": "/usr/bin:/bin"}
    cp = subprocess.run([sys.executable, str(HERE / "powchain.py"), *TINY, *bad], env=env,
                        capture_output=True, text=True, cwd=HERE, timeout=60)
    assert cp.returncode == 1, cp.stderr
    assert not (tmp_path / "run" / "result.json").exists()
    assert not (tmp_path / "run" / "metrics.jsonl").exists()


def test_bad_seed_exits_1(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("LAB_SEED", "-1")
    with pytest.raises(SystemExit) as e:
        powchain.main(TINY)
    assert e.value.code not in (0, None)


def test_read_live_rejects_degenerate_v(tmp_path):
    f = tmp_path / "x"
    p = derive.derive_prime(0)
    for v, ok in ((0, False), (1, False), (2, True), (p - 2, True), (p - 1, False), (p, False)):
        f.write_text(json.dumps({"public": {"swaps": 1, "v": f"{v:x}"}}))
        assert (powchain.read_live(str(f), p) == (1, v)) is ok
    f.write_text(json.dumps({"public": {"swaps": 1, "v": "1"}}))
    assert powchain.read_live(str(f)) == (1, 1)  # no modulus given: no range check


# ---- rotate mode -------------------------------------------------------------------------------

ROT = ["work=256", "chains=4", "difficulty=4", "groups=4", "group_size=8", "backend=cpu",
       "v_mode=rotate", "rotate_s=10"]
START, TICK, EVERY = 1000.0, 4.0, 8  # fake clock: t0, seconds per call; CPU re-check every 8 steps


class FakeClock:
    """The task's wall clock: START at the first call (the start), then +TICK per call."""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        t = START + TICK * self.calls
        self.calls += 1
        return t


def rotate_expectation(steps=64):
    """(epoch at start, [(epoch, first_step)] switches) the fake clock must produce."""
    e0 = int(START // 10)
    sw, cur = [(e0, 0)], e0
    for n in range(1, steps // EVERY):  # re-check n happens at step n*EVERY and is clock call n
        e = int((START + TICK * n) // 10)
        if e > cur:
            sw.append((e, n * EVERY))
            cur = e
    return sw


def run_rotate(tmp_path, monkeypatch, argv=ROT, live_in=None, seed=0):
    monkeypatch.setattr(powchain, "wall_clock", FakeClock())
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", EVERY)
    return run_main(tmp_path, monkeypatch, argv, seed=seed, live_in=live_in)


def test_rotate_cpu_run_switches_on_the_epoch(tmp_path, monkeypatch):
    res = run_rotate(tmp_path, monkeypatch)
    r = derive.run(0, 0, 4, "8", 4)
    def v_of(e):
        return derive.derive_v(0, e, r.p)

    want = rotate_expectation()
    assert len(want) >= 3  # the fake clock crosses several boundaries
    sw = res["switches"]
    assert [(s["epoch"], s["first_step"]) for s in sw] == want
    assert all(set(s) == {"epoch", "v", "first_step", "at"} for s in sw)
    assert all(int(s["v"], 16) == v_of(s["epoch"]) for s in sw)
    assert len({s["v"] for s in sw}) == len(sw)  # no v repeats
    assert res["started_live"] is False
    assert (res["v_mode"], res["rotate_s"]) == ("rotate", 10) and "v_count" not in res

    def in_force(step):
        return [e for e, first in want if first <= step][-1]

    expect = set()
    for b in range(1, 257):
        e = in_force((b - 1) % 64)
        h = derive.digest(pow(v_of(e), b, r.p))
        expect |= {(e, b, i, j) for i, j in r.index.get(derive.low(h, 4), [])}
    assert expect and {m["epoch"] for m in res["matches"]} == {e for e, *_ in expect} - {None}
    got = {(m["epoch"], m["b"], m["group"], m["key"]) for m in res["matches"]}
    assert got == expect
    for m in res["matches"]:
        assert set(m) == {"type", "epoch", "b", "group", "key", "digest", "found_at"}
        assert m["digest"] == f"{derive.digest(pow(v_of(m['epoch']), m['b'], r.p)):040x}"
    lines = [json.loads(x) for x in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert [x for x in lines if x["type"] == "hit"] == res["matches"]
    assert {x["type"] for x in lines} == {"hit", "stat"}
    for s in res["samples"]:  # the chains carried on at their own exponents under the new v
        e = in_force(s["index"] % 64)
        assert set(s) == {"index", "b", "epoch", "digest"} and s["epoch"] == e
        assert s["digest"] == f"{derive.digest(pow(v_of(e), s['b'], r.p)):040x}"


def test_rotate_clock_going_back_never_switches_back(tmp_path, monkeypatch):
    times = iter([2000.0, 2004.0, 1000.0, 1000.0, 1000.0, 1000.0, 1000.0, 1000.0])
    monkeypatch.setattr(powchain, "wall_clock", lambda: next(times))
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", EVERY)
    res = run_main(tmp_path, monkeypatch, ROT)
    assert [s["epoch"] for s in res["switches"]] == [200]


def test_rotate_skips_hits_on_solved_groups_but_counts_every_key(tmp_path, monkeypatch):
    base = run_rotate(tmp_path / "a", monkeypatch)
    assert {m["group"] for m in base["matches"]} >= {1, 2}
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"version": 3, "public": {
        "mode": "rotate", "solved": 2, "solved_hex": "3"}}))  # groups 1 and 2 solved
    res = run_rotate(tmp_path / "b", monkeypatch, live_in=live)
    assert {m["group"] for m in res["matches"]} == {m["group"] for m in base["matches"]} - {1, 2}
    assert res["digest_xor"] == base["digest_xor"] and res["samples"] == base["samples"]
    lines = (tmp_path / "b" / "out.jsonl").read_text().splitlines()
    assert [x for x in map(json.loads, lines) if x["type"] == "hit"] == res["matches"]
    for n, junk in enumerate(("{not json", json.dumps({"public": {"mode": "chain"}}),
                 json.dumps({"public": {"mode": "rotate", "solved_hex": "zz"}}),
                 json.dumps({"public": {"mode": "rotate", "solved_hex": 3}}))):
        live.write_text(junk)  # unreadable or foreign: report everything
        again = run_rotate(tmp_path / f"c{n}", monkeypatch, live_in=live)
        assert [m["group"] for m in again["matches"]] == [m["group"] for m in base["matches"]]


def stat_lines(tmp_path):
    return [x for x in map(json.loads, (tmp_path / "out.jsonl").read_text().splitlines())
            if x["type"] == "stat"]


def test_rotate_cpu_writes_one_exact_stat_line_per_epoch(tmp_path, monkeypatch):
    res = run_rotate(tmp_path, monkeypatch)
    st = stat_lines(tmp_path)
    want = rotate_expectation()  # [(epoch, first_step)]
    assert [s["epoch"] for s in st] == [e for e, _ in want]
    bounds = [f for _, f in want] + [64]
    assert [s["tries"] for s in st] == [(b - a) * 4 for a, b in zip(bounds, bounds[1:])]
    assert sum(s["tries"] for s in st) == res["tries"]
    assert all(set(s) == STAT_KEYS_CPU and s["solved_hits"] == [] for s in st)
    assert sum(s["owners_open"] for s in st) == len(res["matches"])
    assert sum(s["owners"] for s in st) == len(res["matches"]) and res["solved_matches"] == []
    assert sum(s["rows"] for s in st) >= 1 and all(isinstance(s["t"], float) for s in st)


STAT_KEYS_CPU = {"type", "epoch", "tries", "rows", "owners", "owners_open", "solved_view",
                 "solved_hits", "solved_hits_n", "t"}


def test_rotate_cpu_counts_solved_hits_and_keeps_them_as_solved_matches(tmp_path, monkeypatch):
    base = run_rotate(tmp_path / "a", monkeypatch)
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"public": {"mode": "rotate", "solved_hex": "3"}}))
    res = run_rotate(tmp_path / "b", monkeypatch, live_in=live)
    st = stat_lines(tmp_path / "b")
    gone = [m for m in base["matches"] if m["group"] in (1, 2)]
    assert gone and sorted((m["b"], m["group"], m["key"]) for m in res["solved_matches"]) == sorted(
        (m["b"], m["group"], m["key"]) for m in gone)
    assert sum(s["solved_hits_n"] for s in st) == len(gone)
    assert all(s["solved_view"] == 2 for s in st)
    known = {(m["b"], m["group"], m["key"]) for m in gone}  # lists are capped per line
    listed = [tuple(x) for s in st for x in s["solved_hits"]]
    assert set(listed) <= known and all(
        len(s["solved_hits"]) == min(s["solved_hits_n"], powchain.SOLVED_HITS_CAP) for s in st)
    assert sum(s["owners"] for s in st) == len(base["matches"])


def test_rotate_cpu_stat_every_covers_epochs_with_exact_sums(tmp_path, monkeypatch):
    run_rotate(tmp_path / "a", monkeypatch)
    one = stat_lines(tmp_path / "a")
    run_rotate(tmp_path / "b", monkeypatch, argv=[*ROT, "stat_every=2"])
    two = stat_lines(tmp_path / "b")
    assert len(one) >= 3 and [s["epochs"] for s in two] == [2] * (len(one) // 2) + [1] * (len(one) % 2)
    for key in ("tries", "rows", "owners", "owners_open"):
        assert sum(s[key] for s in two) == sum(s[key] for s in one)
    assert two[0]["epoch"] == one[1]["epoch"] and "epochs" not in one[0]


def test_stat_every_is_validated(tmp_path, monkeypatch):
    for bad in ("0", "x", "-1"):
        with pytest.raises(SystemExit, match="stat_every"):
            run_main(tmp_path / bad, monkeypatch, [*ROT, f"stat_every={bad}"])


def test_chain_mode_writes_no_stat_line_and_no_solved_matches(tmp_path, monkeypatch):
    res = run_main(tmp_path, monkeypatch)
    lines = [json.loads(x) for x in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert lines == res["matches"] and "solved_matches" not in res


def test_rotate_cpu_solved_view_is_the_mask_used_in_that_epoch(tmp_path, monkeypatch):
    """The mask changes at every re-read (read n has n bits set); each epoch's line reports the
    last mask it searched under, not the one read as it switched away."""
    reads = iter(range(10**6))
    monkeypatch.setattr(powchain, "read_solved", lambda path: (1 << next(reads)) - 1)
    run_rotate(tmp_path, monkeypatch, live_in=tmp_path / "x")
    st = stat_lines(tmp_path)
    want = rotate_expectation()
    ends = [f for _, f in want][1:] + [64]  # each epoch's end step; a re-read lands every EVERY
    assert [s["solved_view"] for s in st] == [(g - 1) // EVERY for g in ends]


def test_read_solved(tmp_path):
    f = tmp_path / "x"
    assert powchain.read_solved(None) == 0 and powchain.read_solved(str(f)) == 0
    f.write_text(json.dumps({"public": {"mode": "rotate", "solved": 3, "solved_hex": "A5"}}))
    assert powchain.read_solved(str(f)) == 0xA5
    f.write_text(json.dumps({"public": {"mode": "rotate", "solved_hex": "f" * 30000}}))
    assert powchain.read_solved(str(f)) == 0  # absurdly long: ignored


def test_chain_mode_result_is_unchanged_by_the_rotate_option(tmp_path, monkeypatch):
    plain = run_main(tmp_path / "a", monkeypatch)
    explicit = run_main(tmp_path / "b", monkeypatch, [*TINY, "v_mode=chain"])
    other = run_main(tmp_path / "c", monkeypatch, [*TINY, "v_mode=chain", "rotate_s=7"])
    assert set(plain) == {
        "seed", "work", "chains", "difficulty", "groups", "group_size", "prime_seed", "key_seed",
        "tries", "digest_xor", "samples", "matches", "switches", "started_live", "backend"}

    def stable(res):  # wall-clock stamps differ between runs
        res = json.loads(json.dumps(res))
        for m in res["matches"]:
            m.pop("found_at")
        for s in res["switches"]:
            s.pop("at")
        return res

    assert stable(plain) == stable(explicit) == stable(other)
    assert all(set(m) == {"type", "swaps", "b", "group", "key", "digest", "found_at"}
               for m in plain["matches"])
    assert all(set(s) == {"swaps", "v", "first_step", "at"} for s in plain["switches"])
    assert all(set(s) == {"index", "b", "swaps", "digest"} for s in plain["samples"])


@pytest.mark.parametrize("bad", [
    ["v_mode=spin"], ["v_mode="], ["v_mode=rotate", "rotate_s=0"], ["v_mode=rotate", "rotate_s=x"],
    ["rotate_s=-3"], ["v_count=4"],
    ["rotate_s=2147483649"],
])
def test_bad_rotate_config_exits_1_before_work(tmp_path, bad):
    env = {"LAB_RUN_DIR": str(tmp_path / "run"), "LAB_SEED": "0", "PATH": "/usr/bin:/bin"}
    cp = subprocess.run([sys.executable, str(HERE / "powchain.py"), *TINY, *bad], env=env,
                        capture_output=True, text=True, cwd=HERE, timeout=60)
    assert cp.returncode == 1, cp.stderr
    assert any(w in cp.stderr for w in ("v_mode", "rotate_s", "v_count")), cp.stderr
    assert not (tmp_path / "run" / "result.json").exists()


# ---- measure mode (mode=measure: every match counts, stat lines only) ---------------------------

import hashlib  # noqa: E402

MEAS = [*ROT, "mode=measure"]  # D=4: about 170 matches per epoch, over the list cap
ROT8 = [x if not x.startswith("difficulty=") else "difficulty=8" for x in ROT]
MEAS8 = [*ROT8, "mode=measure"]  # D=8: few enough that every match is listed
MSTAT_KEYS = {"type", "mode", "epoch", "tries", "rows", "owners", "matches", "matches_n", "gpu",
              "t"}


def _no_solved_mask(path):
    raise AssertionError("measure mode read a solved mask")


def test_measure_mode_writes_no_hit_lines(tmp_path, monkeypatch):
    base = run_rotate(tmp_path / "a", monkeypatch, ROT8)  # search mode, nothing solved
    assert base["matches"]
    live = tmp_path / "live.json"  # a solved mask that measure mode must not look at
    live.write_text(json.dumps({"public": {"mode": "rotate", "solved": 4, "solved_hex": "f"}}))
    monkeypatch.setattr(powchain, "read_solved", _no_solved_mask)
    res = run_rotate(tmp_path / "b", monkeypatch, MEAS8, live_in=live)
    lines = [json.loads(x) for x in (tmp_path / "b" / "out.jsonl").read_text().splitlines()]
    assert lines and all(x["type"] == "stat" and x["mode"] == "measure" for x in lines)
    assert all(set(x) == MSTAT_KEYS and x["gpu"] is None for x in lines)

    def ident(m):
        return (m["epoch"], m["b"], m["group"], m["key"], m["digest"])

    assert [ident(m) for m in res["matches"]] == [ident(m) for m in base["matches"]]
    assert all(set(m) == {"type", "epoch", "b", "group", "key", "digest", "found_at"}
               for m in res["matches"])
    assert res["digest_xor"] == base["digest_xor"] and res["samples"] == base["samples"]
    assert (res["mode"], res["v_mode"], res["rotate_s"]) == ("measure", "rotate", 10)
    assert "solved_matches" not in res
    assert sum(x["tries"] for x in lines) == res["tries"]
    assert sum(x["matches_n"] for x in lines) == sum(x["owners"] for x in lines) == len(
        res["matches"])
    assert all(x["matches_n"] == x["owners"] for x in lines)
    listed = [(x["epoch"], *m) for x in lines for m in x["matches"]]  # one epoch per line
    assert listed == [(m["epoch"], m["b"], m["group"], m["key"]) for m in res["matches"]]
    eff = json.loads((tmp_path / "b" / "run" / "effective_config.json").read_text())
    assert eff["mode"] == "measure"


def test_measure_matches_cap_keeps_exact_count(tmp_path, monkeypatch):
    assert powchain.MATCH_LIST_CAP == 40
    res = run_rotate(tmp_path, monkeypatch, MEAS)
    st = stat_lines(tmp_path)
    assert max(s["matches_n"] for s in st) > 40  # D=4 over 64 steps of 4 chains
    assert all(len(s["matches"]) == min(s["matches_n"], 40) for s in st)
    assert sum(s["matches_n"] for s in st) == len(res["matches"])  # result.json is not capped
    every = {(m["epoch"], m["b"], m["group"], m["key"]) for m in res["matches"]}
    assert {(s["epoch"], *m) for s in st for m in s["matches"]} <= every
    for s in st:  # the first ones found are the ones listed
        mine = [(m["b"], m["group"], m["key"]) for m in res["matches"] if m["epoch"] == s["epoch"]]
        assert [tuple(m) for m in s["matches"]] == mine[:40]
    # the largest line the schema allows stays under the lab's 4,096-byte line limit
    out = []
    sink = type("S", (), {"write": lambda self, x: out.append(x), "flush": lambda self: None})()
    big = powchain.EpochStats((1 << 40) - 1, sink, every=2, measure=True)
    big.gpu = {"sm_mhz": 99999.0, "mem_mhz": 99999.0, "temp_c": 999.0, "power_w": 9999.99,
               "throttle": "0x00000000000000ff", "read_s": 99999.999}
    big.tries, big.rows = 1 << 50, 1 << 49
    for n in range(1000):
        big.matched((1 << 63) - 1 - n, 65536, 65536 - n)
    big.hit_rows(1 << 49, 1 << 50, 0)
    big.closed_epochs = 1
    big.close()
    [text] = out
    line = json.loads(text)
    assert line["matches_n"] == 1000 and len(line["matches"]) == 40 and line["epochs"] == 2
    assert all(len(m) == 4 for m in line["matches"]) and len(text) < 4096


def test_measure_stat_every_spans_epochs_with_exact_sums(tmp_path, monkeypatch):
    run_rotate(tmp_path / "a", monkeypatch, MEAS8)
    one = stat_lines(tmp_path / "a")
    run_rotate(tmp_path / "b", monkeypatch, [*MEAS8, "stat_every=2"])
    two = stat_lines(tmp_path / "b")
    assert len(one) >= 3 and all("epochs" in s for s in two) and "epochs" not in one[0]
    for key in ("tries", "rows", "owners", "matches_n"):
        assert sum(s[key] for s in two) == sum(s[key] for s in one)
    spans = [s for s in two if s["epochs"] > 1]
    assert spans and all(len(m) == 4 for s in spans for m in s["matches"])  # [e, b, i, j]
    assert sorted(tuple(m) for s in spans for m in s["matches"]) == sorted(
        (s["epoch"], *m) for s in one[: 2 * len(spans)] for m in s["matches"])


@pytest.mark.parametrize("bad", [
    ["mode=spin"], ["mode="], ["mode=measure", "v_mode=chain"], ["mode=measure"],
    ["measure_target_matches=0"], ["measure_target_matches=x"], ["measure_max_s=59"],
    ["measure_max_s=1.5"], ["measure_max_tries=-1"], ["measure_max_tries="],
])
def test_bad_measure_config_exits_1_before_work(tmp_path, bad):
    env = {"LAB_RUN_DIR": str(tmp_path / "run"), "LAB_SEED": "0", "PATH": "/usr/bin:/bin"}
    cp = subprocess.run([sys.executable, str(HERE / "powchain.py"), *TINY, *bad], env=env,
                        capture_output=True, text=True, cwd=HERE, timeout=60)
    assert cp.returncode == 1, cp.stderr
    assert any(w in cp.stderr for w in ("mode", "measure_")), cp.stderr
    assert not (tmp_path / "run" / "result.json").exists()


#: sha256 of a search-mode task's clock-free outputs, recorded at ae0fab2 (before measure mode)
SEARCH_GOLDEN = "ac12fd0fa7dc98324f4520a155c99fee6cb4df36650958143c608a92a82752fc"


def _stable(x):
    if isinstance(x, dict):
        return {k: _stable(v) for k, v in x.items() if k not in ("found_at", "at", "t")}
    if isinstance(x, list):
        return [_stable(v) for v in x]
    return x


def _search_fingerprint(tmp_path, monkeypatch, extra=()):
    """Everything a search-mode CPU task writes that does not depend on the wall clock: chain
    mode (D=4, so it matches) and rotate mode under the fake clock, hashed."""
    chain = run_main(tmp_path / "chain", monkeypatch,
                     [*TINY[:2], "difficulty=4", *TINY[3:], *extra])
    chain_out = (tmp_path / "chain" / "out.jsonl").read_text().splitlines()
    rot = run_rotate(tmp_path / "rot", monkeypatch, [*ROT, *extra])
    rot_out = (tmp_path / "rot" / "out.jsonl").read_text().splitlines()
    blob = json.dumps([_stable(chain), [_stable(json.loads(x)) for x in chain_out], _stable(rot),
                       [_stable(json.loads(x)) for x in rot_out]], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def test_search_mode_unchanged(tmp_path, monkeypatch):
    assert _search_fingerprint(tmp_path / "a", monkeypatch) == SEARCH_GOLDEN
    # naming the default mode and the measure keys changes nothing a search task writes
    extra = ["mode=search", "measure_target_matches=7", "measure_max_s=60",
             "measure_max_tries=9"]
    assert _search_fingerprint(tmp_path / "b", monkeypatch, extra) == SEARCH_GOLDEN
    res = json.loads((tmp_path / "b" / "rot" / "run" / "result.json").read_text())
    assert "mode" not in res
