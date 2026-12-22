"""The key-table lookup schedules (task parameter ``lookup``): the rendered defines, the task
parameter, the per-architecture choice, and the kernel's chain launch compiled as host C++ under
every schedule, against Python. The pipelined schedules test step k's pre-filter word after
step k's multiplication, so the step index recorded with a hit is the thing to pin."""
import functools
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
    assert g.LOOKUPS == ("plain", "cs", "csb", "pipe", "pipe_cs", "pipe_csb", "fence",
                         "csb_fence", "pipe_fence", "pipe_csb_fence")
    assert g.DEFAULT_LOOKUP == "plain" and g.AUTO_LOOKUP == "auto"
    want = {"plain": (0, False, False), "cs": (1, False, False), "csb": (2, False, False),
            "pipe": (0, True, False), "pipe_cs": (1, True, False), "pipe_csb": (2, True, False),
            "fence": (0, False, True), "csb_fence": (2, False, True),
            "pipe_fence": (0, True, True), "pipe_csb_fence": (2, True, True)}
    for lookup, (ld, pipe, fence) in want.items():
        head = g.build_source("full", "shoup", lookup).split("// powchain.cu")[0]
        lines = set(head.splitlines())
        assert f"#define PC_LOOKUP_LD {ld}" in lines, lookup
        assert ("#define PC_LOOKUP_PIPE" in lines) == pipe, lookup
        assert ("#define PC_LOOKUP_FENCE" in lines) == fence, lookup
        assert f'#define POWCHAIN_LOOKUP "{lookup}"' in lines
    assert g.build_source("full", "shoup") == g.build_source("full", "shoup", "plain")
    # cg = a strong load (20x slower on sm_120); the rest are not schedules
    for gone in ("fast", "cg", "ef", "pipe_cg", "fence_pipe", "cs_csb", "pipe_pipe"):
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
    """Measured (lookup round, 2026-12-21/22): on sm_86 (RTX 3090, a 6 MB L2 that cannot hold the
    32 MB pre-filter) shoup needs all three: pipe_csb_fence 0.585 G/s = its no_lookup ceiling
    (0.584), against plain 0.334, csb 0.472, pipe_csb 0.483, pipe_fence 0.472 (Vast box, round
    4); shoupf csb_fence 0.505 vs csb 0.433 vs plain 0.372; shoupl pipe_cs 0.434 vs 0.351. From
    sm_89 the pipelined test (RTX 4090 1.093 vs 1.013, RTX 5080 0.845 vs 0.807, where
    evict-first costs up to 25%: their L2 holds the pre-filter); eo keeps plain everywhere (its
    lookup already costs ~1%)."""
    assert g.resolve_lookup("auto", "86", "shoup") == "pipe_csb_fence"
    assert g.resolve_lookup("auto", "86", "shoupf") == "csb_fence"
    assert g.resolve_lookup("auto", "86", "shoupl") == "pipe_cs"
    # sm_89 (RTX 4090, round 3): the fence index on top of pipe for shoup (1.347 vs 1.279 pipe,
    # 1.156 plain) and shoupl (1.275 vs 1.125); shoupf stays pipe (1.289 vs 1.275). sm_120 keeps
    # pipe: the fence was not measured there.
    assert g.resolve_lookup("auto", 89, "shoup") == "pipe_fence"
    assert g.resolve_lookup("auto", "89", "shoupl") == "pipe_fence"
    assert g.resolve_lookup("auto", "89", "shoupf") == "pipe"
    for impl in g.SHOUP_IMPLS:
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

HOST_IMPLS = ("mont32", "eo", "shoup")  # every schedule
# shoupf / shoupl at what ``auto`` gives them on the measured architectures (their plain schedule
# is test_gpu_host's chain test)
HOST_AUTO_IMPLS = ("shoupf", "shoupl")
HOST_PARAMS = [(i, lk) for i in HOST_IMPLS for lk in g.LOOKUPS] + [
    (i, lk) for i in HOST_AUTO_IMPLS
    for lk in sorted({g.resolve_lookup("auto", cc, i) for cc in ("86", "89", "120")})]


def test_host_params_cover_the_auto_schedules():
    for impl in g.SHOUP_IMPLS:
        for cc in ("86", "89", "120"):
            assert (impl, g.resolve_lookup("auto", cc, impl)) in HOST_PARAMS


@pytest.fixture(scope="module", params=HOST_PARAMS, ids=lambda v: f"{v[0]}-{v[1]}")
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


D = 24  # hits only where the table is built to have them; fence shift D - 16 = 8: 256 values/bucket
MATES = 6  # bucket-mates placed below and above each designed key (where its bucket has room)


def chain_values(p, v, split, steps, n_chains, last_start):
    """Chain c starts at v^(1 + 1000 c) (no two chains share a value; chain 1 at p - 1), the last
    chain at ``last_start``; returns w = v^split and every chain's values for steps 0..steps."""
    w = pow(v, split, p)
    ys = [pow(v, 1 + 1000 * n, p) for n in range(n_chains - 1)] + [last_start]
    ys[1] = p - 1
    return w, [[y * pow(w, k, p) % p for k in range(steps + 1)] for y in ys]


@functools.cache
def top_bucket_start(p):
    """A value x < p whose digest's low D bits lie in the LAST fence bucket (top 16 bits all
    ones) and not at that bucket's first value, so the key has bucket-mates on both sides."""
    for j in range(1 << 20):
        x = 12345 + 7919 * j
        low = derive.low(derive.digest(x), D)
        if low >> (D - 16) == 0xFFFF and 0 < (low & 0xFF) < 0xFF:
            return x
    raise AssertionError("no start value found")


def designed_table(seq, steps, rnd):
    """Keys at the low D bits of chosen digests: chain 0 at its FIRST step, chain 1 at its LAST,
    chain 2 at both, chain 3 in the middle, chain 5 at a low owned by two keys (i, 1) and (i, 2),
    the last chain's first step in the last fence bucket (0xFFFF). Every designed key gets up to
    MATES bucket-mates below and above it (same top 16 bits, other low bits), so the fence's
    in-bucket binary search decides every hit: a key is never its bucket's first row. Decoys
    share a digest's low F bits but not its low D bits (pre-filter pass, exact miss) for chain 4
    at every step."""
    last = len(seq) - 1
    picks = {(0, 0), (1, steps - 1), (2, 0), (2, steps - 1), (3, steps // 2), (5, 2), (last, 0)}
    index = {}
    for i, (c, k) in enumerate(sorted(picks), start=1):
        low = derive.low(derive.digest(seq[c][k]), D)
        owners = [(i, 1), (i, 2)] if c == 5 else [(i, 1)]  # a duplicate low: two rows
        index.setdefault(low, []).extend(owners)
        base = low & ~0xFF
        below = [x for x in range(base, low) if x not in index]
        above = [x for x in range(low + 1, base + 0x100) if x not in index]
        for n, mate in enumerate(rnd.sample(below, min(MATES, len(below)))
                                 + rnd.sample(above, min(MATES, len(above)))):
            index.setdefault(mate, []).append((200 + 20 * i + n, 1))
    for k in range(steps):
        lo = derive.low(derive.digest(seq[4][k]), D)
        decoy = lo ^ (1 << (D - 1))  # same low F (< D - 1) bits, another low D value
        if decoy not in index:
            index.setdefault(decoy, []).append((100 + k, 1))
    t = keytable.build(SimpleNamespace(difficulty=D, index=index))
    assert t.f_bits < D - 1  # the decoys really pass the pre-filter
    assert t.fence_shift == 8 and len(t.fence) == (1 << 16) + 1
    rows = t.lows.tolist()
    for c, k in picks:
        low = derive.low(derive.digest(seq[c][k]), D)
        h = low >> t.fence_shift
        lo, hi = int(t.fence[h]), int(t.fence[h + 1])
        assert rows[lo] < low and low < rows[hi - 1], (c, k)  # mates on both sides in the bucket
    assert derive.low(derive.digest(seq[last][0]), D) >> 8 == 0xFFFF
    return picks, index, t


def test_chain_hits_at_the_digests_step_under_every_schedule(lookup_harness):
    impl, exe = lookup_harness
    p = derive.derive_prime(0)
    rnd = random.Random(17)
    v = rnd.randrange(2, p - 1)
    split, steps, n_chains, t0 = 3, 9, 7, 7
    w, seq = chain_values(p, v, split, steps, n_chains, top_bucket_start(p))
    picks, index, t = designed_table(seq, steps, random.Random(29))
    text = th.setup_line(p, g.mont_hat(v, p, impl), g.mont_hat(w, p, impl), impl)
    bm = " ".join(f"{int(x):x}" for x in t.bitmap)
    lows = " ".join(f"{int(x):x}" for x in t.lows)
    ysl = " ".join(th.limbs(s[0]) for s in seq)
    text += (f"chain {n_chains:x} {t0:x} {steps:x} {(1 << D) - 1:x} {(1 << t.f_bits) - 1:x} "
             f"{len(t.bitmap):x} {bm} {len(t.lows):x} {lows} {th.fence_text(t)} {ysl}\n")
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
    assert set(plan) == {"shoup", "eo", "shoupf", "shoupl"}
    assert {"plain", "csb", "pipe_csb", "fence", "csb_fence", "pipe_csb_fence"} <= set(
        plan["shoup"])
    assert {"plain", "fence"} <= set(plan["eo"])
    plan89 = dict(gpu_probe.lookup_plan("89"))
    assert {"plain", "pipe", "fence", "pipe_fence", "csb", "pipe_csb"} <= set(plan89["shoup"])
    plan120 = dict(gpu_probe.lookup_plan("120"))  # shoupf/shoupl spill heavily there
    assert set(plan120) == {"shoup", "eo"}
    for p in (plan, plan89, plan120):
        assert all(set(lks) <= set(g.LOOKUPS) for lks in p.values())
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


def test_auto_impl_keeps_eo_on_sm86_when_the_lookup_is_pinned_slow():
    """shoup beats eo on sm_86 only with a csb or pipe schedule: pinned to plain or fence it ran
    0.334 / 0.340 G/s against eo's 0.395 / 0.396 (RTX 3090, round 4), so mul_impl=auto then
    stays eo there; every other schedule (and auto) takes shoup, and from sm_89 shoup always."""
    for lookup in ("plain", "fence"):
        assert g.resolve_impl("auto", "86", lookup) == "eo"
        assert g.resolve_impl("auto", "89", lookup) == "shoup"
        assert g.resolve_impl("shoup", "86", lookup) == "shoup"  # an explicit impl is kept
    for lookup in ("auto", "cs", "csb", "pipe", "pipe_cs", "pipe_csb", "csb_fence",
                   "pipe_fence", "pipe_csb_fence"):
        assert g.resolve_impl("auto", "86", lookup) == "shoup"
    assert g.resolve_impl("auto", "86") == "shoup" and g.resolve_impl("auto", "80", "csb") == "eo"


def test_probe_check1_lookup_plan_skips_pairs_already_checked():
    """check1_lookups runs the plan minus the (impl, lookup) pairs check1_impls already ran at
    each impl's auto schedule; an errored check1_impls entry (no lookup) is not skipped."""
    import gpu_probe

    done = {"shoup": {"lookup": "pipe_csb_fence", "ok": True}, "eo": {"lookup": "plain"},
            "shoupf": {"error": "boom"}}
    pairs = gpu_probe.check1_lookup_pairs("86", done)
    assert ("shoup", "pipe_csb_fence") not in pairs and ("eo", "plain") not in pairs
    assert ("shoup", "plain") in pairs and ("eo", "fence") in pairs
    assert ("shoupf", "csb_fence") in pairs  # its check1_impls entry errored
    plan = [(i, lk) for i, lks in gpu_probe.lookup_plan("86") for lk in lks]
    assert set(pairs) == set(plan) - {("shoup", "pipe_csb_fence"), ("eo", "plain")}


def test_probe_main_reads_cc_without_a_compile():
    import inspect

    import gpu_probe

    src = inspect.getsource(gpu_probe.main)
    assert ".cc\n" not in src and "kernels(\"full\", headline).cc" not in src
    assert "gpu_powchain.device_cc" in src


def test_probe_check1_runs_with_multirow_fence_buckets(monkeypatch, tmp_path):
    """check 1's table (128 keys at D=16) would have one value per fence bucket at the default
    16 fence bits, so the fence's in-bucket search would decide nothing on the card: run_task
    lowers keytable.FENCE_BITS for the task and restores it."""
    import gpu_probe
    import powchain

    seen = {}

    def fake_scan(c, r, live_in, live_out, metrics, d, config=None, **kw):
        kt = keytable.build(r)
        sizes = [int(b - a) for a, b in zip(kt.fence[:-1], kt.fence[1:], strict=True)]
        seen.update(bits=keytable.FENCE_BITS, shift=kt.fence_shift, max=max(sizes),
                    lookup=c.get("lookup"))
        return {"digest_xor": "0" * 40, "matches": [], "switches": [], "started_live": False}

    monkeypatch.setattr(g, "scan_gpu", fake_scan)
    monkeypatch.setattr(g, "kernels", lambda *a, **k: SimpleNamespace(sm_count=10))
    monkeypatch.setattr(powchain, "write_result", lambda c, r, scan, b, d, m, t: (
        d / "result.json").write_text('{"matches": [], "switches": []}'))
    gpu_probe.run_task("gpu", 5, None, tmp_path, "shoup", "pipe_csb_fence")
    assert seen["bits"] == gpu_probe.CHECK1_FENCE_BITS < 16 and seen["lookup"] == "pipe_csb_fence"
    assert seen["shift"] == 16 - gpu_probe.CHECK1_FENCE_BITS and seen["max"] >= 4
    assert keytable.FENCE_BITS == 16  # restored


def test_l2_size_is_recorded():
    """The L2 size (the mechanism behind the per-architecture auto) goes into gpu.json and the
    probe's device info; it does not choose anything."""
    import inspect

    import gpu_probe

    assert '"l2CacheSize"' in inspect.getsource(g.Kernels.__init__)
    assert '"l2_cache_bytes": k.l2_cache_bytes' in inspect.getsource(g.scan_gpu)
    assert '"l2_cache_bytes": k.l2_cache_bytes' in inspect.getsource(gpu_probe.device_info)
