"""The kernel's device code compiled as plain C++ (PTX carry primitives replaced by exact host
models, tests/host_pc.cpp) and checked against Python big integers and hashlib. No GPU runs."""
import random
import shutil
import subprocess

import derive
import gpu_powchain as g
import keytable
import pytest

pytestmark = pytest.mark.skipif(shutil.which("g++") is None, reason="needs a host C++ compiler")
R = 1 << 2048


@pytest.fixture(scope="module", params=g.IMPLS)
def impl(request):
    return request.param


@pytest.fixture(scope="module", params=[False, True], ids=["", "second"])
def second(request):
    return request.param


@pytest.fixture(scope="module")
def harness(tmp_path_factory, impl, second):
    """``second``: the shoup kernel with its quotient lowered by one and the rare second
    correction forced (PC_SHOUP_TEST), which is how the r >= 2p path is reached at all."""
    if second and impl not in g.SHOUP_IMPLS:
        pytest.skip("only the shoup kernel has a second correction")
    shoup_flags = ["-DPC_SHOUP_TEST"] if second else []
    d = tmp_path_factory.mktemp("host")
    (d / "rendered.cu").write_text(g.build_source("full", impl))
    exe = d / "host_pc"
    cpp = g.SOURCE.parent / "tests" / "host_pc.cpp"
    subprocess.run(["g++", "-O1", "-std=c++17", "-w", f'-DRENDERED="{d / "rendered.cu"}"',
                    *shoup_flags, str(cpp), "-o", str(exe)],
                   check=True, timeout=900)
    return exe


def call(exe, text):
    cp = subprocess.run([str(exe)], input=text, capture_output=True, text=True, timeout=300)
    assert cp.returncode == 0, cp.stderr
    return [line.split() for line in cp.stdout.splitlines()]


def limbs(x):
    return " ".join(f"{(x >> (32 * k)) & 0xFFFFFFFF:x}" for k in range(64))


def limbs28(x):
    return " ".join(f"{(x >> (28 * k)) & 0xFFFFFFF:x}" for k in range(74))


def setup_line(p, base_hat, step_hat, impl="mont32"):
    """``base_hat``/``step_hat`` are v*R and w*R mod p for the impl's own R (use hats())."""
    text = f"setup {limbs(p)} {(-pow(p, -1, 1 << 32)) % (1 << 32):x} {limbs(base_hat)} " \
           f"{limbs(step_hat)}\n"
    if impl in g.SHOUP_IMPLS:  # the chain step takes the plain w and floor(w*R/p), not the hat
        w = step_hat * pow(R, -1, p) % p
        npl = " ".join(f"{((1 << 2080) - p >> (32 * k)) & 0xFFFFFFFF:x}" for k in range(65))
        text += f"setups {limbs(w)} {limbs(g.shoup_constant(w, p))} {npl}\n"
    if impl == "r28":
        text += (f"setup28 {limbs28(p)} {limbs28(step_hat)} {limbs28(base_hat)} "
                 f"{(-pow(p, -1, 1 << 28)) % (1 << 28):x}\n")
    return text


def fence_text(t):
    """The chain command's fence fields: shift, count, words (keytable's own fence)."""
    return f"{t.fence_shift:x} {len(t.fence):x} " + " ".join(f"{int(x):x}" for x in t.fence)


@pytest.fixture(scope="module")
def p():
    return derive.derive_prime(0)


def test_sha1_matches_hashlib(harness, p):
    rnd = random.Random(1)
    ys = [0, 1, p - 1, R - 1, 1 << 2047, *[rnd.randrange(R) for _ in range(20)]]
    out = call(harness, "".join(f"sha {limbs(y)}\n" for y in ys))
    for y, row in zip(ys, out, strict=True):
        assert "".join(f"{int(w, 16):08x}" for w in row) == f"{derive.digest(y):040x}"


def test_pow_matches_python(harness, p, impl):
    rnd = random.Random(2)
    v = rnd.randrange(2, p - 1)
    bs = [1, 2, 3, 4, 5, 255, 256, 1 << 20, (1 << 63) - 1, *[rnd.randrange(1, 1 << 62)
                                                         for _ in range(6)]]
    text = setup_line(p, g.mont_hat(v, p, impl), g.mont_hat(v, p, impl), impl)
    text += "".join(f"pow {b:x} 1 0 0\n" for b in bs)  # base, steps_user, split-ignored
    out = call(harness, text)
    for b, row in zip(bs, out, strict=True):
        assert int(row[0], 16) == pow(v, b, p)


def test_pow_exponent_layout(harness, p, impl):
    # n -> chain c = n // split, s = n % split: b = base + c*steps_user + s + k0*split
    v = 987654321987654321 % p
    text = setup_line(p, g.mont_hat(v, p, impl), g.mont_hat(v, p, impl), impl)
    split, steps_user, base, k0 = 4, 1000, 7, 3
    text += "".join(f"powat {n:x} {base:x} {steps_user:x} {split:x} {k0:x}\n" for n in range(10))
    out = call(harness, text)
    for n, row in enumerate(out):
        b = base + (n // split) * steps_user + n % split + k0 * split
        assert int(row[0], 16) == pow(v, b, p)


def test_chain_matches_cpu_path(harness, p, impl):
    r = derive.run(0, 5, 4, "6", 6)  # D=6: 24 keys over 64 values: hits are frequent
    t = keytable.build(r)
    rnd = random.Random(3)
    v = rnd.randrange(2, p - 1)
    split, steps = 3, 40
    w = pow(v, split, p)
    n_chains = 6
    ys = [pow(v, 1 + n, p) for n in range(n_chains)]
    ys[0], ys[1] = p - 1, 0  # extremes: canonical-form edges
    lowmask = (1 << 6) - 1
    text = setup_line(p, g.mont_hat(v, p, impl), g.mont_hat(w, p, impl), impl)
    bm = " ".join(f"{int(x):x}" for x in t.bitmap)
    lows = " ".join(f"{int(x):x}" for x in t.lows)
    ysl = " ".join(limbs(y) for y in ys)
    text += (f"chain {n_chains:x} {5:x} {steps:x} {lowmask:x} {(1 << t.f_bits) - 1:x} "
             f"{len(t.bitmap):x} {bm} {len(t.lows):x} {lows} {fence_text(t)} {ysl}\n")
    out = call(harness, text)
    xor, hits, final = 0, [], []
    for row in out:
        if row[0] == "xor":
            xor = int("".join(f"{int(x, 16):08x}" for x in row[1:]), 16)
        elif row[0] == "hit":
            hits.append((int(row[1], 16), int(row[2], 16), int("".join(
                f"{int(x, 16):08x}" for x in row[3:]), 16)))
        elif row[0] == "y":
            final.append(int(row[1], 16))
    exp_xor, exp_hits, exp_final = 0, [], []
    for c in range(n_chains):
        y = ys[c]
        for k in range(steps):
            h = derive.digest(y)
            exp_xor ^= h
            if derive.low(h, 6) in r.index:
                exp_hits.append((c, 5 + k, h))
            y = y * w % p
        exp_final.append(y)
    assert xor == exp_xor
    assert sorted(hits) == sorted(exp_hits) and exp_hits
    assert final == exp_final


def test_step_is_y_times_w_mod_p(harness, p, impl):
    """One multiplication on edge and random inputs (anything below 2^2048, not only canonical
    values: that is the input bound the kernel promises), for several multipliers incl. extremes."""
    rnd = random.Random(7)
    xs = [0, 1, 2, p - 1, p, p + 1, R - 1, R - 2, 1 << 2047, (1 << 2047) - 1,
          *[rnd.randrange(R) for _ in range(40)], *[rnd.randrange(p) for _ in range(20)]]
    for w in (1, 2, p - 1, p - 2, 1 << 2040, rnd.randrange(2, p - 1), rnd.randrange(2, p - 1)):
        text = setup_line(p, g.mont_hat(3, p, impl), g.mont_hat(w, p, impl), impl)
        text += "".join(f"step {limbs(x)}\n" for x in xs)
        out = call(harness, text)
        for x, row in zip(xs, out, strict=True):
            assert int(row[0], 16) == x * w % p, (impl, hex(x), hex(w))


def test_step_other_primes(harness, impl):
    rnd = random.Random(11)
    for seed in (1, 2):
        pp = derive.derive_prime(seed)
        w = rnd.randrange(2, pp - 1)
        xs = [pp - 1, R - 1, *[rnd.randrange(R) for _ in range(15)]]
        text = setup_line(pp, g.mont_hat(5, pp, impl), g.mont_hat(w, pp, impl), impl)
        text += "".join(f"step {limbs(x)}\n" for x in xs)
        for x, row in zip(xs, call(harness, text), strict=True):
            assert int(row[0], 16) == x * w % pp


PATTERNS = [0, 1, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFE, 0xFFFFFFFF]


def operand_family(rnd):
    """Every limb equal to a pattern, alternating pairs of patterns, and random limbs: all < R."""
    xs = [int.from_bytes(b"".join(v.to_bytes(4, "little") for _ in range(64)), "little")
          for v in PATTERNS]
    for a, b in [(0, 0xFFFFFFFF), (0xFFFFFFFF, 0), (0x80000000, 0x7FFFFFFF), (1, 0xFFFFFFFE)]:
        xs.append(int.from_bytes(b"".join((a if j % 2 == 0 else b).to_bytes(4, "little")
                                          for j in range(64)), "little"))
    return xs + [rnd.randrange(R) for _ in range(4)]


@pytest.mark.parametrize("p_bits", ["2^2048-1", "2^2048-159", "2^2047+1", "2^2048-2^1024+1"])
def test_step_modulus_and_limb_pattern_families(harness, impl, p_bits):
    """Any odd 2048-bit modulus with the top bit set works for Montgomery: extreme moduli
    (all limbs 0xFFFFFFFF, near R, near R/2, a long run of ones) against extreme limb patterns."""
    mods = {"2^2048-1": R - 1, "2^2048-159": R - 159, "2^2047+1": (1 << 2047) + 1,
            "2^2048-2^1024+1": R - (1 << 1024) + 1}
    pp = mods[p_bits]
    rnd = random.Random(sum(map(ord, p_bits)))
    xs = operand_family(rnd)
    for w in (1, pp - 1, rnd.randrange(2, pp - 1)):
        text = setup_line(pp, g.mont_hat(3, pp, impl), g.mont_hat(w, pp, impl), impl)
        text += "".join(f"step {limbs(x)}\n" for x in xs)
        for x, row in zip(xs, call(harness, text), strict=True):
            assert int(row[0], 16) == x * w % pp, (impl, p_bits, hex(x)[:20], hex(w)[:20])


# Natural x < p inputs with r = x*w - q~*p in [2p, 3p) (found with continued fractions of w'/R),
# so the SECOND subtraction is needed without any test hook. col63 is the kernel's column-63 word:
# 0xFFFFFFC1 is the lowest ever seen, which pins the vote threshold (0xFFFFFF7F) from above.
SECOND_SUB_PINS = [
    (R - 159, 0x14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee4a1019c2d14ee3b5e1f90cf4da6,
     0xfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffec2,
     0xffffffc2),
    (R - (1 << 1024) + 1, 0x89daa990a56a21ecd30aeb665f3d4e4abd65e18bd959f8453aefae698fb3754eac87720d04f704c6621d2b1022ef677ff852293a3af04f700a59c75727e98f990f9d0bbb34d6116759ea520000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000,
     0xfffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffe9014f6c62a4e32b950c4a36aff76cab4ebfa180af777b82a29e23dd89d2b0410ed7fc055ddfc2f24212ed74c709251c03d1c808ed4d932915cde33675f177fd4fc99b437b0184e24871114ce35236e850851aeae9f41d87ac49be4ef8bb1a8f2aafd6c4c0e1a6c87edf2b7a3c8f9c8b30f1649df4fa510008a5edff046879128,
     0xffffffdd),
    (R - 1, 0xffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffddd8d9278d78cc4f1bd9c81a43ea89a3a09486d402797e27a41787ff6e9fd50aaa6a564b73a3afc01d76de90bedc395984ce50e14a4935e13e3605059749dde7dfd00ca16457bf62039af08da8656875b913636bd2fa715ed2f6a87530f5e2b6783f165cf7f1d578a292e08acdfe604535cd8ded0c2ff62dff5a740762ae8d98df92d265eba58554f0c92caabcd605859c3b2bcbbc62,
     0xffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffe9834e5ebdc60ff04845b5146a309aebf32e87d094ed826dead5e22ca02235340586701d8ce3a8e4e6df51c3b70d73474604174d4c69172781a889e1d883ebc1e7c826b090533b61a5d1d314b83b8d62ef58cde880f7b9d09cac34e970bcef6bfa0582aff630b0a334a5ab,
     0xffffffc1),
]


@pytest.mark.parametrize("pin", range(len(SECOND_SUB_PINS)))
def test_step_natural_second_subtraction(harness, impl, pin, second):
    """These inputs reach r >= 2p by themselves (the kernel's quotient is two below the exact
    one), so the vote and the second subtraction are exercised by the production code path."""
    if second:
        pytest.skip("the test hook would lower q again")
    pp, w, x, _col63 = SECOND_SUB_PINS[pin]
    text = setup_line(pp, g.mont_hat(3, pp, impl), g.mont_hat(w, pp, impl), impl)
    text += f"step {limbs(x)}\n"
    assert int(call(harness, text)[0][0], 16) == x * w % pp
