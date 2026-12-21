"""The entrypoint on backend=cpu at tiny sizes, the verifier, and config validation. CPU only:
real benchmarking runs on rented boxes (and backend=auto is never used here, so a developer GPU
is never touched)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import verify

HERE = Path(__file__).resolve().parent.parent
SMALL = ["work=4096", "batch=1024", "zero_bytes=1", "backend=cpu"]  # ~16 hits expected


def run(tmp_path: Path, seed: int = 0, args: list[str] | None = None, name: str = "") -> Path:
    out = tmp_path / (name or f"run{seed}")
    env = {**os.environ, "LAB_RUN_DIR": str(out), "LAB_SEED": str(seed)}
    subprocess.run([sys.executable, str(HERE / "sha1pow.py"), *(args or SMALL)],
                   check=True, env=env, cwd=HERE)
    return out


def run_raw(tmp_path: Path, args: list[str], seed: str = "0") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "LAB_RUN_DIR": str(tmp_path / "bad"), "LAB_SEED": seed}
    return subprocess.run([sys.executable, str(HERE / "sha1pow.py"), *args], env=env, cwd=HERE,
                          capture_output=True, text=True)


def load(out: Path) -> dict[str, Any]:
    return json.loads((out / "result.json").read_text())  # type: ignore[no-any-return]


def save(out: Path, res: Any) -> None:
    (out / "result.json").write_text(json.dumps(res))


def brute(seed: int, work: int, zb: int, nseed: int = 0) -> tuple[list[int], bytes]:
    prefix = verify.derive_prefix(nseed)
    hits, acc = [], 0
    for n in range(seed * work, (seed + 1) * work):
        d = hashlib.sha1(prefix + n.to_bytes(8, "big")).digest()
        acc ^= int.from_bytes(d, "big")
        if d[-zb:] == bytes(zb):
            hits.append(n)
    return hits, acc.to_bytes(20, "big")


@pytest.fixture(scope="module")
def honest(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return run(tmp_path_factory.mktemp("honest"), seed=3)


# ---- the entrypoint ---------------------------------------------------------------------------

def test_cpu_finds_every_hit_and_verify_accepts(honest: Path) -> None:
    res = load(honest)
    hits, xor = brute(3, 4096, 1)
    assert hits, "zero_bytes=1 over 4096 nonces should hit"
    assert [h["nonce"] for h in res["hits"]] == hits and res["hits_found"] == len(hits)
    assert res["digest_xor"] == xor.hex() and res["hits_overflow"] is False
    assert (res["nonce_start"], res["nonce_end"], res["scanned"]) == (3 * 4096, 4 * 4096, 4096)
    assert all(h["digest"].endswith("00") for h in res["hits"])
    assert sorted(map(int, res["sample"])) == sorted(verify.sample_indices(3, xor.hex(), 4096))
    assert res["backend"] == "cpu" and res["device"].startswith("cpu x")
    assert verify.check(honest) is True
    v = json.loads((honest / "verification.json").read_text())
    assert v["passed"] is True and v["checked"] == len(hits) + 64


def test_outputs_metrics_and_config(honest: Path) -> None:
    rows = [json.loads(s) for s in (honest / "metrics.jsonl").read_text().splitlines()]
    assert all({"name", "value", "step"} <= r.keys() for r in rows)
    hashes = [r["value"] for r in rows if r["name"] == "hashes"]
    assert hashes and hashes == sorted(hashes) and hashes[-1] == 4096
    assert any(r["name"] == "hashes_per_s" and r["value"] > 0 for r in rows)
    cfg = json.loads((honest / "effective_config.json").read_text())
    assert cfg == {"work": "4096", "batch": "1024", "zero_bytes": "1", "backend": "cpu"}
    assert not (honest / "gpu.json").exists()


def test_process_pool_path_equals_brute_force(tmp_path: Path) -> None:
    """2^17 nonces = two CPU pieces, so the pooled path runs; same answer as one process."""
    out = run(tmp_path, seed=1, args=["work=131072", "batch=65536", "zero_bytes=2",
                                      "backend=cpu"])
    res = load(out)
    hits, xor = brute(1, 131072, 2)
    assert res["device"] != "cpu x1" or os.cpu_count() == 1
    assert [h["nonce"] for h in res["hits"]] == hits and res["digest_xor"] == xor.hex()
    assert verify.check(out) is True


def test_hit_overflow_lists_the_lowest_cap(tmp_path: Path) -> None:
    """zero_bytes=1 over 2^19 nonces finds ~2048 hits: 1024 listed (the lowest), all counted."""
    out = run(tmp_path, args=["work=524288", "batch=524288", "zero_bytes=1", "backend=cpu"])
    res = load(out)
    hits, _ = brute(0, 524288, 1)
    assert res["hits_found"] == len(hits) > verify.HIT_CAP and res["hits_overflow"] is True
    assert [h["nonce"] for h in res["hits"]] == hits[: verify.HIT_CAP]
    assert verify.check(out) is True
    res["hits_overflow"] = False
    save(out, res)
    assert verify.check(out) is False


def test_task_determined_by_seed(tmp_path: Path) -> None:
    a1 = load(run(tmp_path, 1, name="a1"))["digest_xor"]
    a2 = load(run(tmp_path, 1, name="a2"))["digest_xor"]
    b = load(run(tmp_path, 2, name="b"))["digest_xor"]
    c = load(run(tmp_path, 1, args=[*SMALL, "number_seed=5"], name="c"))["digest_xor"]
    assert a1 == a2 and len({a1, b, c}) == 3


def test_tiny_work_ships_every_digest(tmp_path: Path) -> None:
    """work <= 64: every nonce is sampled, so the verifier recomputes the commitment and the hit
    list in full."""
    out = run(tmp_path, seed=5, args=["work=64", "batch=8", "zero_bytes=1", "backend=cpu"])
    res = load(out)
    assert sorted(map(int, res["sample"])) == list(range(64)) and verify.check(out) is True
    bad = copy.deepcopy(res)
    bad["digest_xor"] = "0" * 40  # re-derived indices are still all 64: the XOR itself is checked
    save(out, bad)
    assert verify.check(out) is False
    if res["hits"]:  # a dropped hit is noticed when every digest is shipped
        bad = copy.deepcopy(res)
        bad["hits"], bad["hits_found"] = bad["hits"][1:], bad["hits_found"] - 1
        save(out, bad)
        assert verify.check(out) is False


# ---- the verifier rejects -------------------------------------------------------------------

def tamper(honest: Path, tmp_path: Path, fn: Any) -> bool:
    res = load(honest)
    fn(res)
    out = tmp_path / "t"
    out.mkdir(exist_ok=True)
    save(out, res)
    return verify.check(out)


def test_rejects_tampered_hit_digest(honest: Path, tmp_path: Path) -> None:
    def f(r: dict[str, Any]) -> None:
        d = r["hits"][0]["digest"]
        r["hits"][0]["digest"] = format(int(d[:2], 16) ^ 1, "02x") + d[2:]
    assert tamper(honest, tmp_path, f) is False


def test_rejects_fake_hit(honest: Path, tmp_path: Path) -> None:
    """An in-range nonce that is not a hit, claimed with a fabricated zero-ended digest."""
    hits = {h["nonce"] for h in load(honest)["hits"]}
    fake = next(n for n in range(3 * 4096, 4 * 4096) if n not in hits)

    def f(r: dict[str, Any]) -> None:
        r["hits"].append({"nonce": fake, "digest": "ab" * 19 + "00"})
        r["hits"].sort(key=lambda h: h["nonce"])
        r["hits_found"] += 1
    assert tamper(honest, tmp_path, f) is False


def test_rejects_out_of_range_nonce(honest: Path, tmp_path: Path) -> None:
    """A real hit (correct digest, trailing zero) from outside this task's range."""
    prefix = verify.derive_prefix(0)
    n = next(n for n in range(10**6) if verify.sha1_nonce(prefix, n)[-1] == 0)

    def f(r: dict[str, Any]) -> None:
        r["hits"].insert(0, {"nonce": n, "digest": verify.sha1_nonce(prefix, n).hex()})
        r["hits_found"] += 1
    assert n < 3 * 4096 and tamper(honest, tmp_path, f) is False


def test_rejects_duplicate_or_unsorted_hits(honest: Path, tmp_path: Path) -> None:
    def dup(r: dict[str, Any]) -> None:
        r["hits"].append(r["hits"][-1])
        r["hits_found"] += 1
    assert tamper(honest, tmp_path, dup) is False
    assert tamper(honest, tmp_path, lambda r: r["hits"].reverse()) is False


def test_rejects_hit_count_mismatch(honest: Path, tmp_path: Path) -> None:
    def more(r: dict[str, Any]) -> None:
        r["hits_found"] += 1  # count says one more than listed, below the cap
    assert tamper(honest, tmp_path, more) is False


def test_rejects_wrong_sample_index_set(honest: Path, tmp_path: Path) -> None:
    res = load(honest)
    prefix, lo = verify.derive_prefix(0), res["nonce_start"]
    chosen = [i for i in range(4096) if str(i) not in res["sample"]][:64]

    def swap(r: dict[str, Any]) -> None:  # honest digests over indices the commitment did not pick
        r["sample"] = {str(i): verify.sha1_nonce(prefix, lo + i).hex() for i in chosen}
    assert tamper(honest, tmp_path, swap) is False

    def drop(r: dict[str, Any]) -> None:
        r["sample"].pop(next(iter(r["sample"])))
    assert tamper(honest, tmp_path, drop) is False

    def extra(r: dict[str, Any]) -> None:
        r["sample"][str(chosen[0])] = verify.sha1_nonce(prefix, lo + chosen[0]).hex()
    assert tamper(honest, tmp_path, extra) is False

    def padded(r: dict[str, Any]) -> None:  # same index, non-canonical key
        k = next(iter(r["sample"]))
        r["sample"]["0" + k] = r["sample"].pop(k)
    assert tamper(honest, tmp_path, padded) is False


def test_rejects_wrong_sample_digest(honest: Path, tmp_path: Path) -> None:
    def f(r: dict[str, Any]) -> None:
        k = next(iter(r["sample"]))
        d = r["sample"][k]
        r["sample"][k] = d[:-1] + ("0" if d[-1] != "0" else "1")
    assert tamper(honest, tmp_path, f) is False


def test_rejects_tampered_commitment(honest: Path, tmp_path: Path) -> None:
    """work > 64: a different digest_xor re-derives different indices than the sample holds."""
    def f(r: dict[str, Any]) -> None:
        r["digest_xor"] = "0" * 40
    assert tamper(honest, tmp_path, f) is False


@pytest.mark.parametrize("key,value", [
    ("work", 4095), ("work", 0), ("work", 2**51), ("work", "4096"), ("work", True),
    ("seed", -1), ("seed", 2**60), ("zero_bytes", 0), ("zero_bytes", 9), ("zero_bytes", 2),
    ("number_seed", -1), ("number_seed", 2**63), ("number_seed", 1), ("scanned", 4095),
    ("nonce_start", 0), ("nonce_end", 2**64), ("hits_found", -1), ("hits_found", 10**7),
    ("hits_overflow", 0), ("hits_overflow", None), ("hits", {}), ("hits", None),
    ("hits", [1]), ("hits", "x"), ("sample", []), ("sample", None), ("digest_xor", "zz"),
    ("digest_xor", "AB" * 20), ("digest_xor", 0), ("digest_xor", "0" * 41),
])
def test_rejects_malformed_fields(honest: Path, tmp_path: Path, key: str, value: Any) -> None:
    def f(r: dict[str, Any]) -> None:
        r[key] = value
    assert tamper(honest, tmp_path, f) is False


def test_rejects_missing_keys_and_malformed_entries(honest: Path, tmp_path: Path) -> None:
    for key in sorted(verify.RESULT_KEYS):
        assert tamper(honest, tmp_path, lambda r, k=key: r.pop(k)) is False, key
    bad_hits = [
        {"nonce": 3 * 4096}, {"nonce": "12288", "digest": "00" * 20},
        {"nonce": 3 * 4096, "digest": "00" * 20, "x": 1}, {"nonce": 1.5, "digest": "00" * 20},
    ]
    for h in bad_hits:
        def f(r: dict[str, Any], h: Any = h) -> None:
            r["hits"][0] = h
        assert tamper(honest, tmp_path, f) is False, h

    def sample_int(r: dict[str, Any]) -> None:
        k = next(iter(r["sample"]))
        r["sample"][k] = int(r["sample"][k], 16)
    assert tamper(honest, tmp_path, sample_int) is False


def test_never_raises_on_hostile_files(honest: Path, tmp_path: Path) -> None:
    good = load(honest)
    out = tmp_path / "hostile"
    out.mkdir()
    cases = [
        '{"work": Infinity}', "[1, 2]", '"x"', "null", "{", "", "\x00\xff",
        json.dumps({**good, "work": 1e400}), json.dumps({**good, "work": float("nan")}),
        json.dumps({**good, "seed": "BIG"}).replace('"BIG"', "9" * 5000),  # > int digit limit
        json.dumps({**good, "work": "BIG"}).replace('"BIG"', "9" * 4000),  # parses, way too big
        json.dumps({**good, "hits": [{"nonce": 1, "digest": "00"}] * 5000}),
        json.dumps({**good, "sample": {str(i): "00" * 20 for i in range(100000)}}),
        "[" * 100000 + "]" * 100000,
    ]
    for text in cases:
        (out / "result.json").write_text(text)
        assert verify.check(out) is False, text[:80]
    (out / "result.json").write_text(" " * (verify.MAX_RESULT_BYTES + 1))
    assert verify.check(out) is False
    (out / "result.json").unlink()
    assert verify.check(out) is False
    assert verify.check(tmp_path / "missing") is False


def test_check_result_rejects_non_dicts() -> None:
    for v in (None, [], "x", 1, {"work": 1}):
        assert verify.check_result(v) is False


# ---- config validation (before any work) ------------------------------------------------------

@pytest.mark.parametrize("args,needle", [
    (["work=4097", "batch=1024", "backend=cpu"], "multiple of batch"),
    (["work=512", "batch=1024", "backend=cpu"], "multiple of batch"),
    (["work=0", "batch=1024", "backend=cpu"], "multiple of batch"),
    (["work=4096", "batch=0", "backend=cpu"], "batch must be"),
    (["work=4096", "batch=-8", "backend=cpu"], "batch must be"),
    (["work=4096", "batch=1024", "backend=cpu", "zero_bytes=0"], "zero_bytes"),
    (["work=4096", "batch=1024", "backend=cpu", "zero_bytes=9"], "zero_bytes"),
    (["work=4096", "batch=1024", "backend=cpu", "number_seed=-1"], "number_seed"),
    (["work=4096", "batch=1024", "backend=cuda"], "backend must be"),
    (["work=4k", "batch=1024", "backend=cpu"], "work must be a decimal integer"),
    (["work=4096", "batch=1.5", "backend=cpu"], "batch must be a decimal integer"),
    (["work=4096", "batch=1024", "backend=cpu", "typo=1"], "unknown config key"),
    ([f"work={2**51}", "batch=1024", "backend=cpu"], "2^50"),
])
def test_bad_config_refused(tmp_path: Path, args: list[str], needle: str) -> None:
    p = run_raw(tmp_path, args)
    assert p.returncode != 0 and needle in p.stderr, p.stderr
    assert not (tmp_path / "bad" / "result.json").exists()
    assert not (tmp_path / "bad" / "metrics.jsonl").exists()
    assert (tmp_path / "bad" / "effective_config.json").exists()


@pytest.mark.parametrize("seed,needle", [("-1", "LAB_SEED must be"), ("x", "LAB_SEED must be"),
                                         (str(2**40), "64-bit nonce space")])
def test_bad_seed_refused(tmp_path: Path, seed: str, needle: str) -> None:
    p = run_raw(tmp_path, [f"work={2**24}", f"batch={2**24}", "backend=cpu"], seed=seed)
    assert p.returncode != 0 and needle in p.stderr, p.stderr


def test_last_task_of_the_nonce_space_is_allowed(tmp_path: Path) -> None:
    """seed * work up to 2^64 - work: the top nonce 2^64 - 1 is reachable and hashes right."""
    out = run(tmp_path, seed=2**64 // 64 - 1, args=["work=64", "batch=64", "zero_bytes=1",
                                                    "backend=cpu"])
    res = load(out)
    assert res["nonce_end"] == 2**64 and verify.check(out) is True
    assert str(63) in res["sample"]
