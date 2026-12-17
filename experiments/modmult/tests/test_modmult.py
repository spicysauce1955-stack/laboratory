"""Tiny-size tests only (bits=2048, work=400, batch=8): real benchmarking runs on rented boxes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import verify
from derive import derive_chain_starts, derive_modulus_and_multiplier

HERE = Path(__file__).resolve().parent.parent
ARGS = ["bits=2048", "work=400", "batch=8"]


def run(tmp_path: Path, seed: int = 0, extra: list[str] | None = None) -> Path:
    out = tmp_path / f"run{seed}"
    env = {**os.environ, "LAB_RUN_DIR": str(out), "LAB_SEED": str(seed)}
    subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), *ARGS, *(extra or [])],
        check=True, env=env, cwd=HERE,
    )
    return out


def test_cpu_results_match_pow(tmp_path: Path) -> None:
    out = run(tmp_path, seed=3, extra=["backend=cpu"])
    res = json.loads((out / "result.json").read_text())
    assert res["x"] == 50 and res["batch"] == 8 and res["backend"] == "cpu"
    m, a = derive_modulus_and_multiplier(res["modulus_seed"], res["bits"])
    starts = derive_chain_starts(3, 8, m)
    chains = [r0 * pow(a, 50, m) % m for r0 in starts]
    assert "results_hex" not in res
    assert res["results_sha256"] == verify.results_digest(chains, 2048)
    assert set(res["sample"]) == {str(i) for i in verify.sample_indices(3, res["results_sha256"], 8)}
    for i, hexv in res["sample"].items():
        assert int(hexv, 16) == chains[int(i)]


def test_verification_json_written(tmp_path: Path) -> None:
    out = run(tmp_path)
    v = json.loads((out / "verification.json").read_text())
    assert v == {"passed": True, "checked": 8}
    assert json.loads((out / "effective_config.json").read_text())["work"] == "400"


def _load(out: Path) -> dict:  # type: ignore[type-arg]
    return json.loads((out / "result.json").read_text())  # type: ignore[no-any-return]


def _save(out: Path, res: dict) -> None:  # type: ignore[type-arg]
    (out / "result.json").write_text(json.dumps(res))


def test_verify_accepts_honest_result(tmp_path: Path) -> None:
    out = run(tmp_path)
    assert verify.check(out) is True
    assert verify.check(tmp_path / "missing") is False


def test_verify_rejects_one_wrong_sampled_chain(tmp_path: Path) -> None:
    out = run(tmp_path)
    res = _load(out)
    k = next(iter(res["sample"]))
    res["sample"][k] = format(int(res["sample"][k], 16) ^ 1, "x")
    _save(out, res)
    assert verify.check(out) is False


def test_verify_rejects_chosen_indices(tmp_path: Path) -> None:
    out = run(tmp_path, extra=["batch=128", "work=256"])
    res = _load(out)
    # an honest-looking sample over indices the digest did not select
    chosen = [i for i in range(128) if str(i) not in res["sample"]][:64]
    assert len(chosen) == 64
    m, a = derive_modulus_and_multiplier(res["modulus_seed"], res["bits"])
    ax = pow(a, res["x"], m)
    res["sample"] = {
        str(i): format(derive_chain_starts(res["seed"], 128, m)[i] * ax % m, "x") for i in chosen
    }
    _save(out, res)
    assert verify.check(out) is False
    res = _load(out)
    res["sample"].pop(next(iter(res["sample"])))  # missing index also fails
    _save(out, res)
    assert verify.check(out) is False


def test_verify_rejects_tampered_digest(tmp_path: Path) -> None:
    out = run(tmp_path, extra=["batch=128", "work=256"])  # K=64 < batch, so indices depend on it
    res = _load(out)
    res["results_sha256"] = "0" * 64  # indices re-derive differently -> mismatch
    _save(out, res)
    assert verify.check(out) is False
    res["results_sha256"] = "zz"
    _save(out, res)
    assert verify.check(out) is False


def test_verify_rejects_legacy_full_list(tmp_path: Path) -> None:
    out = run(tmp_path)
    res = _load(out)
    res.pop("results_sha256")
    res["results_hex"] = ["1"] * 8
    _save(out, res)
    assert verify.check(out) is False


def test_result_json_is_small(tmp_path: Path) -> None:
    out = tmp_path / "big"
    env = {**os.environ, "LAB_RUN_DIR": str(out), "LAB_SEED": "1"}
    subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), "bits=2048", "work=4096", "batch=4096",
         "backend=cpu"], check=True, env=env, cwd=HERE,
    )
    size = (out / "result.json").stat().st_size
    assert size < 4096 * 512 / 20  # full list was > batch * 512 hex chars
    assert len(_load(out)["sample"]) == 64
    assert verify.check(out) is True


def test_digest_is_fixed_width_big_endian() -> None:
    import hashlib

    assert verify.results_digest([1, 258], 16) == hashlib.sha256(
        b"\x00\x01\x01\x02"
    ).hexdigest()


def test_metrics_lines_have_modmults(tmp_path: Path) -> None:
    out = run(tmp_path)
    rows = [json.loads(line) for line in (out / "metrics.jsonl").read_text().splitlines()]
    assert all({"name", "value", "step"} <= r.keys() for r in rows)
    mm = [r for r in rows if r["name"] == "modmults"]
    vals = [r["value"] for r in mm]
    assert vals and vals == sorted(vals) and vals[-1] == 400
    assert any(r["name"] == "modmults_per_s" and r["value"] > 0 for r in rows)


def test_task_determined_by_seed(tmp_path: Path) -> None:
    a1 = _load(run(tmp_path, 1))["results_sha256"]
    a2 = _load(run(tmp_path / "b", 1))["results_sha256"]
    b = _load(run(tmp_path, 2))["results_sha256"]
    assert a1 == a2 and a1 != b


def run_raw(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "LAB_RUN_DIR": str(tmp_path / "bad"), "LAB_SEED": "0"}
    return subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), *args], env=env, cwd=HERE, capture_output=True
    )


def test_work_not_multiple_of_batch_refused(tmp_path: Path) -> None:
    assert run_raw(tmp_path, ["bits=2048", "work=401", "batch=8"]).returncode != 0


def test_batch_greater_than_work_refused(tmp_path: Path) -> None:
    assert run_raw(tmp_path, ["bits=2048", "work=4", "batch=8"]).returncode != 0


def test_unknown_backend_refused(tmp_path: Path) -> None:
    assert run_raw(tmp_path, [*ARGS, "backend=bogus"]).returncode != 0


def test_unknown_key_refused_but_config_written(tmp_path: Path) -> None:
    assert run_raw(tmp_path, [*ARGS, "typo=1"]).returncode != 0
    assert (tmp_path / "bad" / "effective_config.json").exists()


def test_verify_rejects_tampered_digest_small_batch(tmp_path: Path) -> None:
    out = run(tmp_path)  # batch=8 <= 64: every chain shipped, digest must match them
    res = _load(out)
    assert len(res["sample"]) == 8
    res["results_sha256"] = "0" * 64
    _save(out, res)
    assert verify.check(out) is False


def test_verify_rejects_extra_index(tmp_path: Path) -> None:
    out = run(tmp_path, extra=["batch=128", "work=256"])
    res = _load(out)
    extra = next(i for i in range(128) if str(i) not in res["sample"])
    res["sample"][str(extra)] = res["sample"][next(iter(res["sample"]))]
    _save(out, res)
    assert verify.check(out) is False


def test_verify_never_raises_on_hostile_files(tmp_path: Path) -> None:
    out = run(tmp_path)
    good = _load(out)
    cases = [
        '{"bits": Infinity}', '[1, 2]', '"x"', "null", "{",
        json.dumps({**good, "batch": 1e400}),
        json.dumps({**good, "bits": 10**9}),
        json.dumps({**good, "batch": 2**40}),
        json.dumps({**good, "x": 2**80}),
        json.dumps({**good, "x": -1}),
        json.dumps({**good, "bits": float("inf")}),
        json.dumps({**good, "sample": [1]}),
        json.dumps({**good, "sample": {k: "zz" for k in good["sample"]}}),
    ]
    for text in cases:
        (out / "result.json").write_text(text)
        assert verify.check(out) is False, text
