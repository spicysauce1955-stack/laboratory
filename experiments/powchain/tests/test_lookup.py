"""The key-table lookup schedules (task parameter ``lookup``): the rendered defines, the task
parameter, the per-architecture choice, and the kernel's chain launch compiled as host C++ under
every schedule, against Python. The pipelined schedules test step k's pre-filter word after
step k's multiplication, so the step index recorded with a hit is the thing to pin."""
import random
import shutil
import subprocess
from types import SimpleNamespace

import derive
import gpu_powchain as g
import keytable
import pytest
import test_gpu_host as th


def test_lookups_and_their_defines():
    assert g.LOOKUPS == ("plain", "cs", "csb", "pipe", "pipe_cs", "pipe_csb")
    assert g.DEFAULT_LOOKUP == "plain" and g.AUTO_LOOKUP == "auto"
    want = {"plain": (0, False), "cs": (1, False), "csb": (2, False),
            "pipe": (0, True), "pipe_cs": (1, True), "pipe_csb": (2, True)}
    for lookup, (ld, pipe) in want.items():
        head = g.build_source("full", "shoup", lookup).split("// powchain.cu")[0]
        lines = set(head.splitlines())
        assert f"#define PC_LOOKUP_LD {ld}" in lines, lookup
        assert ("#define PC_LOOKUP_PIPE" in lines) == pipe, lookup
        assert f'#define POWCHAIN_LOOKUP "{lookup}"' in lines
    assert g.build_source("full", "shoup") == g.build_source("full", "shoup", "plain")
    for gone in ("fast", "cg", "ef", "pipe_cg"):  # cg = a strong load (20x slower on sm_120)
        with pytest.raises(ValueError, match="lookup"):
            g.build_source("full", "shoup", gone)


def test_source_load_hints():
    """cs: both loads evict-first; csb: only the pre-filter word; plain: neither. No ld.cg (a
    strong, coherent load in SASS: LDG.E.STRONG.GPU) and no createpolicy."""
    src = g.SOURCE.read_text()
    hints = src.split("#ifndef PC_LOOKUP_LD")[1].split("// The exact check")[0]
    assert "ld.global.cs.u32" in hints and "ld.global.cs.u64" in hints
    assert ".cg." not in hints and "createpolicy" not in hints and "no_allocate" not in hints


def test_task_parameter_lookup():
    import powchain

    assert powchain.DEFAULTS["lookup"] == g.AUTO_LOOKUP
    for lookup in (*g.LOOKUPS, g.AUTO_LOOKUP):
        assert powchain.validate(powchain.parse_args([f"lookup={lookup}"]), "0")["lookup"] == lookup
    with pytest.raises(SystemExit, match="lookup"):
        powchain.validate(powchain.parse_args(["lookup=fast"]), "0")


def test_resolve_lookup_passes_names_through():
    for lookup in g.LOOKUPS:
        assert g.resolve_lookup(lookup, "86", "shoup") == lookup
    for cc in ("75", "80", "86", "89", "90", "120"):
        for impl in g.IMPLS:
            assert g.resolve_lookup("auto", cc, impl) in g.LOOKUPS


def test_auto_lookup_per_architecture():
    """Measured (lookup round, 2026-12-21/22): the shoup family takes the evict-first loads on
    sm_86 (RTX 3090: 0.506 vs 0.332 G/s plain; its 6 MB L2 cannot hold the 32 MB pre-filter) and
    the pipelined test from sm_89 (RTX 4090 1.093 vs 1.013, RTX 5080 0.857 vs 0.771, where the
    evict-first hint costs 25% on the 4090: its 72 MB L2 holds the pre-filter); eo keeps plain
    everywhere (its lookup already costs ~1%)."""
    for impl in g.SHOUP_IMPLS:
        assert g.resolve_lookup("auto", "86", impl) == "cs"
        assert g.resolve_lookup("auto", 89, impl) == "pipe"
        assert g.resolve_lookup("auto", "120", impl) == "pipe"
    for impl in ("mont32", "r28", "eo", "eo16"):
        for cc in ("86", "89", "120"):
            assert g.resolve_lookup("auto", cc, impl) == "plain"


def test_source_pipelined_test_follows_the_multiply():
    """In the pipelined schedule the pre-filter word is loaded before the multiplication and its
    bit is tested after it, with the step index of the digest (t0 + k), not of the next one."""
    body = g.SOURCE.read_text().split("void pc_chain_body(")[1].split("\n}\n")[0]
    load = body.index("pc_ld_word(bitmap")
    mul = body.index("pc_mul_shoup(x)")
    late = body.index("#if defined(PC_LOOKUP) && defined(PC_LOOKUP_PIPE)")
    assert load < mul < late
    assert body[late:].count("pc_exact(n, t0 + k, low, dg,") == 1


# ---- the chain launch on the host under every schedule --------------------------------------

HOST_IMPLS = ("mont32", "eo", "shoup")


@pytest.fixture(scope="module", params=[(i, lk) for i in HOST_IMPLS for lk in g.LOOKUPS],
                ids=lambda v: f"{v[0]}-{v[1]}")
def lookup_harness(request, tmp_path_factory):
    if shutil.which("g++") is None:
        pytest.skip("needs a host C++ compiler")
    impl, lookup = request.param
    d = tmp_path_factory.mktemp("lookup")
    (d / "rendered.cu").write_text(g.build_source("full", impl, lookup))
    exe = d / "host_pc"
    subprocess.run(["g++", "-O1", "-std=c++17", "-w", f'-DRENDERED="{d / "rendered.cu"}"',
                    str(g.SOURCE.parent / "tests" / "host_pc.cpp"), "-o", str(exe)],
                   check=True, timeout=900)
    return impl, exe


D = 20  # hits only where the table is built to have them


def chain_values(p, v, split, steps, n_chains):
    w = pow(v, split, p)
    ys = [pow(v, 1 + 1000 * n, p) for n in range(n_chains)]  # no two chains share a value
    ys[1] = p - 1
    return w, [[y * pow(w, k, p) % p for k in range(steps + 1)] for y in ys]


def designed_table(seq, steps):
    """Keys at the low D bits of chosen digests: chain 0 at its FIRST step, chain 1 at its LAST,
    chain 2 at both, chain 3 in the middle; plus decoys sharing a digest's low F bits but not its
    low D bits (pre-filter pass, exact miss) for chain 4 at every step."""
    picks = {(0, 0), (1, steps - 1), (2, 0), (2, steps - 1), (3, steps // 2)}
    index = {}
    for i, (c, k) in enumerate(sorted(picks), start=1):
        index.setdefault(derive.low(derive.digest(seq[c][k]), D), []).append((i, 1))
    for k in range(steps):
        lo = derive.low(derive.digest(seq[4][k]), D)
        decoy = lo ^ (1 << (D - 1))  # same low F (< D - 1) bits, another low D value
        if decoy not in index:
            index.setdefault(decoy, []).append((100 + k, 1))
    t = keytable.build(SimpleNamespace(difficulty=D, index=index))
    assert t.f_bits < D - 1  # the decoys really pass the pre-filter
    return picks, index, t


def test_chain_hits_at_the_digests_step_under_every_schedule(lookup_harness):
    impl, exe = lookup_harness
    p = derive.derive_prime(0)
    rnd = random.Random(17)
    v = rnd.randrange(2, p - 1)
    split, steps, n_chains, t0 = 3, 9, 6, 7
    w, seq = chain_values(p, v, split, steps, n_chains)
    picks, index, t = designed_table(seq, steps)
    text = th.setup_line(p, g.mont_hat(v, p, impl), g.mont_hat(w, p, impl), impl)
    bm = " ".join(f"{int(x):x}" for x in t.bitmap)
    lows = " ".join(f"{int(x):x}" for x in t.lows)
    ysl = " ".join(th.limbs(s[0]) for s in seq)
    text += (f"chain {n_chains:x} {t0:x} {steps:x} {(1 << D) - 1:x} {(1 << t.f_bits) - 1:x} "
             f"{len(t.bitmap):x} {bm} {len(t.lows):x} {lows} {ysl}\n")
    xor, hits, final = 0, [], []
    for row in th.call(exe, text):
        if row[0] == "xor":
            xor = int("".join(f"{int(x, 16):08x}" for x in row[1:]), 16)
        elif row[0] == "hit":
            hits.append((int(row[1], 16), int(row[2], 16),
                         int("".join(f"{int(x, 16):08x}" for x in row[3:]), 16)))
        elif row[0] == "y":
            final.append(int(row[1], 16))
    exp_hits = sorted((c, t0 + k, derive.digest(seq[c][k])) for c in range(n_chains)
                      for k in range(steps)
                      if derive.low(derive.digest(seq[c][k]), D) in index)
    assert {(c, s - t0) for c, s, _ in exp_hits} == picks  # exactly the designed ones
    assert sorted(hits) == exp_hits
    exp_xor = 0
    for c in range(n_chains):
        for k in range(steps):
            exp_xor ^= derive.digest(seq[c][k])
    assert xor == exp_xor
    assert final == [s[steps] for s in seq]


# ---- the probe's lookup section (fakes: no GPU) ---------------------------------------------

def test_probe_lookup_plan_per_architecture():
    import gpu_probe

    plan = dict(gpu_probe.lookup_plan("86"))
    for impl in ("shoup", "shoupf", "shoupl"):
        assert plan[impl] == g.LOOKUPS
    assert set(plan["eo"]) == {"plain", "cs", "pipe"}
    plan120 = dict(gpu_probe.lookup_plan("120"))  # shoupf/shoupl spill heavily there
    assert set(plan120) == {"shoup", "eo"} and plan120["shoup"] == g.LOOKUPS
    for cc in ("86", "89", "120"):  # what auto picks is always among the measured schedules
        for impl, lookups in gpu_probe.lookup_plan(cc):
            assert g.resolve_lookup("auto", cc, impl) in lookups


def test_probe_lookup_rates_with_fakes(monkeypatch):
    """lookup_rates tunes the impl once (plain), then times every schedule at that config, with
    the sampled final states checked, and the impl's no_lookup ceiling."""
    import gpu_probe

    calls = []

    class K:
        def __init__(self, variant, impl, lookup="plain"):
            self.variant, self.impl, self.lookup, self.sm_count = variant, impl, lookup, 10
            self.kernel_info = {"pc_chain": {"regs": 200, "local_bytes": len(lookup)}}

        def set_modulus(self, p):
            pass

        def set_multiplier(self, v, s):
            pass

    monkeypatch.setattr(g, "kernels", lambda v="full", i=g.DEFAULT_IMPL, lk="plain": K(v, i, lk))
    monkeypatch.setattr(g, "tune", lambda k, tab: calls.append(("tune", k.lookup)) or {
        "block": 64, "per_sm": 2048, "table": []})
    p = derive.derive_prime(0)
    bad = {"pipe": False}

    def fake_rate(k, tab, block, batch, s, check=None):
        calls.append((k.variant, k.lookup, block, batch))
        if check is not None:
            flip = 1 if bad["pipe"] and k.lookup == "pipe" else 0
            check.update(p=p, w=3, steps=5, start=[7], end=[(7 * 3**5 + flip) % p])
        if k.variant == "no_lookup":
            return 3.0
        return {"plain": 1.0, "pipe": 2.0, "cs": 1.5}[k.lookup]

    monkeypatch.setattr(g, "kernel_rate", fake_rate)
    run = SimpleNamespace(p=p, v0=3)
    res = gpu_probe.lookup_rates("shoup", run, None, ("plain", "cs", "pipe"))
    assert calls[0] == ("tune", "plain") and res["config"]["batch"] == 20480
    assert res["rates"]["pipe"]["tries_per_s"] == 2.0 and len(res["rates"]["pipe"]["all"]) == 3
    timed = [c[1] for c in calls if c[0] == "full"]  # interleaved: drift spreads over all
    assert timed == ["plain", "cs", "pipe"] * 3
    assert res["rates"]["cs"]["local_bytes"] == 2
    assert res["no_lookup"]["tries_per_s"] == 3.0
    assert res["best"] == "pipe" and res["speedup_vs_plain"]["pipe"] == 2.0
    assert res["state_ok"] and all(r["state_ok"] for r in res["rates"].values())
    bad["pipe"] = True  # a wrong final state must show
    res2 = gpu_probe.lookup_rates("shoup", run, None, ("plain", "pipe"))
    assert not res2["state_ok"] and not res2["rates"]["pipe"]["state_ok"]
    assert res2["rates"]["plain"]["state_ok"]
