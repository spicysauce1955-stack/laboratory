"""The radix-2^28 multiply (mul_impl=r28): its constants, a pure-Python model of the limb
schedule (64-bit lazy accumulators) with the headroom bound asserted on every intermediate, and
the host-side selection plumbing. The kernel itself is checked in test_gpu_host.py (g++)."""
import random

import derive
import gpu_powchain as g
import pytest

NL, RB = g.NL28, g.RADIX28
MASK = (1 << RB) - 1
U64 = 1 << 64


def split28(v: int) -> list[int]:
    return [(v >> (RB * i)) & MASK for i in range(NL)]


def model_mul28(x: int, y: int, p: int) -> tuple[int, int]:
    """The kernel's schedule on Python ints: returns (result, max accumulator seen). Every
    accumulator must stay below 2^64 (it is a u64 on the device)."""
    mp = (-pow(p, -1, 1 << RB)) % (1 << RB)
    a, yl, ml = split28(x), split28(y), split28(p)
    t = [0] * NL
    worst = 0
    for i in range(NL):
        for j in range(NL):
            t[j] += a[j] * yl[i]
            worst = max(worst, t[j])
        u = ((t[0] & MASK) * mp) & MASK
        for j in range(NL):
            t[j] += ml[j] * u
            worst = max(worst, t[j])
        assert t[0] & MASK == 0
        carry = t[0] >> RB
        t = t[1:] + [0]
        t[0] += carry
        worst = max(worst, t[0])
    out, c = 0, 0
    for j in range(NL):
        v = t[j] + c
        worst = max(worst, v)
        out |= (v & MASK) << (RB * j)
        c = v >> RB
    assert c == 0
    return out, worst


def test_constants():
    assert (NL, RB) == (74, 28) and NL * RB >= g.MAX_BITS and (NL - 1) * RB < g.MAX_BITS
    assert g.r_bits("mont32") == 2048 and g.r_bits("r28") == 2072


def test_limbs28_roundtrip():
    p = derive.derive_prime(0)
    arr = g.to_limbs28([p, 1, 0, (1 << 2048) - 1])
    assert arr.shape == (74, 4) and int(arr.max()) <= MASK
    assert g.from_limbs28(arr) == [p, 1, 0, (1 << 2048) - 1]


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_model_is_montgomery_product(seed):
    p = derive.derive_prime(seed)
    rnd = random.Random(seed)
    r_ = 1 << g.r_bits("r28")
    rinv = pow(r_, -1, p)
    xs = [0, 1, p - 1, p, (1 << 2048) - 1, *[rnd.randrange(1 << 2048) for _ in range(4)]]
    ys = [0, 1, p - 1, *[rnd.randrange(p) for _ in range(4)]]
    for x in xs:
        for y in ys:
            got, _ = model_mul28(x, y, p)
            assert got % p == x * y * rinv % p
            assert got < p + (p >> 24) + 1  # < p(1 + 2^-24): one subtraction of p always suffices


def test_headroom_worst_case():
    """The analytic bound first: a column takes at most 2 products per row for 74 rows, each
    below (2^28-1)^2, plus a carry below 2^36, and that is under 2^64. Then the largest operands
    the kernel accepts (x = 2^2048 - 1, y = p - 1) for a modulus with every limb maximal: the
    accumulator the model reaches stays below the bound (and so below 2^64)."""
    bound = 2 * NL * (MASK * MASK) + (1 << 36)
    assert bound < U64
    p = (1 << 2048) - 1  # odd, top bit set, all limbs maximal (not prime; the model needs odd)
    _, worst = model_mul28((1 << 2048) - 1, p - 1, p)
    assert worst <= bound, worst.bit_length()


def test_mont_hat_uses_the_impls_r():
    p = derive.derive_prime(0)
    v = 123456789
    assert g.mont_hat(v, p) == v * (1 << 2048) % p  # eo is the default and shares mont32's R
    assert g.mont_hat(v, p, "r28") == v * (1 << 2072) % p


def test_build_source_selects_impl():
    base = g.build_source("full", "mont32")
    r28 = g.build_source("full", "r28")
    assert "#define PC_MUL_R28" not in base.replace("#ifdef PC_MUL_R28", "")
    assert "\n#define PC_MUL_R28\n" in "\n" + r28
    assert '#define POWCHAIN_IMPL "mont32"' in base and '#define POWCHAIN_IMPL "r28"' in r28
    eo, eo16 = g.build_source("full", "eo"), g.build_source("full", "eo16")
    assert g.build_source("full") == g.build_source("full", "shoup")  # the default
    assert "\n#define PC_MUL_EO\n" in "\n" + eo
    assert "#define EO_U" not in eo.split("// powchain.cu")[0]
    assert "\n#define PC_MUL_EO\n#define EO_U 16\n" in "\n" + eo16
    with pytest.raises(ValueError):
        g.build_source("full", "karatsuba")


def test_impls_and_default():
    assert g.IMPLS == ("mont32", "r28", "eo", "eo16", "shoup", "shoupf", "shoupl")
    assert g.DEFAULT_IMPL == "shoup" and g.BASELINE_IMPL == "mont32"


def test_task_parameter_mul_impl():
    import powchain

    assert powchain.DEFAULTS["mul_impl"] == g.AUTO_IMPL
    cfg = powchain.parse_args(["mul_impl=r28"])
    assert powchain.validate(cfg, "0")["mul_impl"] == "r28"
    with pytest.raises(SystemExit, match="mul_impl"):
        powchain.validate(powchain.parse_args(["mul_impl=fast"]), "0")


def test_probe_impl_rates_with_fakes(monkeypatch):
    """gpu_probe.impl_rates tunes each impl on its own kernel and times full and mul_only at that
    impl's config (fakes: no GPU)."""
    from types import SimpleNamespace

    import gpu_probe

    calls = []

    class K:
        def __init__(self, variant, impl):
            self.variant, self.impl, self.sm_count = variant, impl, 10
            self.kernel_info = {"pc_chain": {"regs": 100 + len(impl), "local_bytes": 0}}

        def set_modulus(self, p):
            pass

        def set_multiplier(self, v, s):
            pass

    monkeypatch.setattr(g, "kernels", lambda v="full", i=g.DEFAULT_IMPL, lk="plain": K(v, i))
    monkeypatch.setattr(g, "auto_lookup", lambda impl: "plain")  # no device to ask
    monkeypatch.setattr(g, "tune", lambda k, tab: calls.append(("tune", k.impl)) or {
        "block": 128 if k.impl == "r28" else 64, "per_sm": 2048, "table": []})
    p = derive.derive_prime(0)
    good = {"flip": False}

    def fake_rate(k, tab, block, batch, s, check=None):
        calls.append((k.variant, k.impl, block, batch))
        if check is not None:  # one sample column: start value, final value after 5 steps (w = 3)
            check.update(p=p, w=3, steps=5, start=[7, p - 1], end=[
                7 * 3**5 % p, ((p - 1) * 3**5 + (1 if good["flip"] else 0)) % p])
        return 2.0 if k.impl == "r28" else 1.0

    monkeypatch.setattr(g, "kernel_rate", fake_rate)
    run = SimpleNamespace(p=p, v0=3)
    res = gpu_probe.impl_rates("r28", run, None)
    assert res["state_ok"] and res["rates"]["full"]["state_ok"]
    assert res["resources"]["full"]["regs"] == 103
    impls = {"mont32": gpu_probe.impl_rates("mont32", run, None), "r28": res}
    gpu_probe.summarize_impls(impls)
    assert impls["r28"]["speedup_vs_baseline"]["full"] == 2.0
    assert impls["r28"]["resources"]["full"]["baseline_regs"] == 106
    good["flip"] = True  # a wrong final state must show
    bad = gpu_probe.impl_rates("r28", run, None)
    assert not bad["state_ok"] and not bad["rates"]["mul_only"]["state_ok"]
    good["flip"] = False
    assert res["config"]["block"] == 128 and res["config"]["batch"] == 20480
    assert res["rates"]["full"]["tries_per_s"] == 2.0
    assert len(res["rates"]["mul_only"]["all"]) == 2
    assert ("full", "r28", 128, 20480) in calls and ("mul_only", "r28", 128, 20480) in calls
    assert ("tune", "r28") in calls and ("tune", "mont32") in calls  # each impl tunes itself


def test_selftest_edge_cases_are_listed():
    """The on-card selftest includes chain edge cases: values 0, p-1, R-1 and multipliers 1, p-1,
    2^2040 (the host `step` tests cover the same arithmetic for every impl)."""
    p = derive.derive_prime(0)
    vals, mults = g.selftest_edge_values(p), g.selftest_edge_multipliers(p)
    assert {0, p - 1, (1 << 2048) - 1} <= set(vals) and all(v < 1 << 2048 for v in vals)
    assert mults == [1, p - 1, 1 << 2040]


def test_scratch_state_check_compares_with_python():
    p = derive.derive_prime(0)
    chk = {"p": p, "w": 5, "steps": 3, "start": [9, 0], "end": [9 * 125 % p, 0]}
    assert g.scratch_state_ok(chk)
    chk["end"][0] += 1
    assert not g.scratch_state_ok(chk)


def test_shoup_constants_and_error_bound():
    """Shoup's multiplier w' = floor(w*R/p): for x < R the quotient q_hat = floor(x*w'/R) is q or
    q-1 (q = floor(x*w/p)), so r = x*w - q_hat*p is in [0, 2p); the kernel's truncated high
    product is at most one lower still, so r < 3p, which a 65-limb remainder holds."""
    import random

    p = derive.derive_prime(0)
    r_ = 1 << 2048
    rnd = random.Random(5)
    seen = set()
    for _ in range(300):
        w = rnd.randrange(1, p)
        x = rnd.choice([rnd.randrange(r_), r_ - 1, p - 1, 0])
        wq = g.shoup_constant(w, p)
        assert wq < r_
        q, qh = x * w // p, x * wq // r_
        assert 0 <= q - qh <= 1
        seen.add(q - qh)
        assert 0 <= x * w - qh * p < 2 * p and 3 * p < 1 << 2080
    assert seen == {0, 1}


def test_build_source_shoup():
    s = g.build_source("full", "shoup")
    assert "\n#define PC_MUL_SHOUP\n" in "\n" + s and "\n#define PC_MUL_EO\n" in "\n" + s


def test_shoup_vote_uses_the_active_mask():
    """pc_chain's last warp can be partial (the thread count is not a multiple of 32): a vote with
    the full mask over exited threads hung the first card run, so the vote takes the active lanes
    only."""
    src = g.build_source("full", "shoup")
    assert "__any_sync(__activemask()" in src
    assert "__any_sync(FULL_MASK" not in src


@pytest.mark.parametrize("sm", [16, 46, 76, 84, 96, 128, 170, 192, 256, 511])
def test_check1_switches_at_any_sm_count(sm):
    """check 1 forces the v switch at the SWITCH_AT_CALL-th read_live call; the launches (1, 4,
    16, 64, ... internal steps, then the rest) must still be running then, whatever the card's
    SM count (RTX 4090: 128, RTX 5090: 170 ran out after 4 calls)."""
    import gpu_probe

    c = gpu_probe.CHECK1
    per_sm = gpu_probe.small_per_sm(sm)
    split = g.choose_split(c["work"] // c["chains"], c["chains"], sm * per_sm)
    total_k = c["work"] // c["chains"] // split
    done, n, calls = 0, 1, 1  # call 1 is the start
    while done < total_k:
        if done:
            calls += 1  # the read_live before each later launch
        step = min(n, total_k - done)
        done += step
        n = 4 * step
    assert calls >= gpu_probe.SWITCH_AT_CALL and total_k > 85


def test_auto_impl_per_architecture():
    # sm_86 moved to shoup in the lookup round: with its auto lookup (pipe_csb_fence) its full
    # step beats eo (RTX 3090 0.585 vs 0.395 G/s); below sm_86 (unmeasured) eo stays
    assert g.resolve_impl("auto", "86") == "shoup" and g.resolve_impl("auto", 80) == "eo"
    assert g.resolve_impl("auto", "75") == "eo"
    assert g.resolve_impl("auto", "89") == "shoup" and g.resolve_impl("auto", 120) == "shoup"
    assert g.resolve_impl("mont32", "89") == "mont32" and g.resolve_impl("shoup", "86") == "shoup"


# ---- shoup's quotient: the error bound and the vote threshold, in Python ---------------------

def shoup_model(x: int, w: int, p: int) -> dict:
    """The kernel's q~: the kept partial products of x * w' (columns >= 63; only the high word of
    column 62), as in pc_high_q."""
    m32 = 0xFFFFFFFF
    wq = g.shoup_constant(w, p)
    xs = [(x >> (32 * k)) & m32 for k in range(64)]
    ws = [(wq >> (32 * k)) & m32 for k in range(64)]
    total = 0
    for i in range(64):
        for j in range(64):
            c = i + j
            if c >= 63:
                total += (xs[j] * ws[i]) << (32 * c)
            elif c == 62:
                total += ((xs[j] * ws[i]) >> 32) << (32 * 63)
    return {"qt": total >> 2048, "qh": x * wq >> 2048, "q": x * w // p,
            "col63": (total >> (32 * 63)) & m32}


def test_shoup_quotient_error_and_vote_threshold():
    """q~ is never more than one below q^ = floor(x*w'/R), and whenever it is low the column-63
    word is at least 0xFFFFFF80 (the kernel votes above 0xFFFFFF7F), over worst-case limbs: all
    limbs maximal, alternating, random, and the pinned natural cases that reach r >= 2p."""
    import random

    import test_gpu_host as th

    rnd = random.Random(21)
    r_ = 1 << 2048
    cases = [(r_ - 1, (1 << 2047) + 12345), ((r_ - 1) // 3 * 2, r_ - 160)]
    p0 = derive.derive_prime(0)
    cases += [(rnd.randrange(r_), rnd.randrange(p0)) for _ in range(6)]
    seen_low = 0
    for x, w in cases:
        p = r_ - 159 if w > p0 else p0
        w = w % p
        m = shoup_model(x, w, p)
        assert 0 <= m["qh"] - m["qt"] <= 1 and m["qt"] <= m["q"]
        if m["qt"] < m["qh"]:
            assert m["col63"] >= 0xFFFFFF80
    for pp, w, x, col63 in th.SECOND_SUB_PINS:
        m = shoup_model(x, w, pp)
        assert m["col63"] == col63 and m["qh"] - m["qt"] == 1
        assert 0xFFFFFF80 <= m["col63"] <= 0xFFFFFFFF
        assert x * w - m["qt"] * pp >= 2 * pp  # r >= 2p: the second subtraction is needed
        seen_low += 1
    assert seen_low >= 3


def test_check1_refuses_512_sms():
    import gpu_probe

    with pytest.raises(ValueError, match="at most 511"):
        gpu_probe.small_per_sm(512)
    split = g.choose_split(4096, 8, 512 * 1)  # why: 64 internal steps, four read_live calls
    assert 4096 // split < 85


def test_probe_headline_is_what_auto_picks():
    import gpu_probe

    src = open(gpu_probe.__file__).read()
    assert src.count("gpu_powchain.auto_impl()") >= 2  # main (check 1) and check2
    assert src.count("gpu_powchain.auto_lookup(headline)") >= 2  # and its lookup schedule
    assert 'kernels("full", headline, hl_lookup)' in src
    assert "kernels(variant, headline, hl_lookup)" in src
