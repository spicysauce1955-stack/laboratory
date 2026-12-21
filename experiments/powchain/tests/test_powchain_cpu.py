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
