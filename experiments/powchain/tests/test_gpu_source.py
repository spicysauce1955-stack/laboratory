"""The rendered CUDA source and the host-side helpers. NVRTC is never called here."""
import derive
import gpu_powchain as g
import pytest

SRC = g.SOURCE.read_text()


@pytest.mark.parametrize("variant,defined", [
    ("full", set()), ("mul_only", {"MUL_ONLY"}), ("hash_only", {"HASH_ONLY"}),
    ("no_lookup", {"NO_LOOKUP"}),
])
def test_variant_defines(variant, defined):
    src = g.build_source(variant)
    lines = {line.strip() for line in src.splitlines()}
    for name in ("MUL_ONLY", "HASH_ONLY", "NO_LOOKUP"):
        assert (f"#define {name}" in lines) == (name in defined)
    assert f'#define POWCHAIN_VARIANT "{variant}"' in lines
    assert src.endswith(SRC) and src.index("#define POWCHAIN_VARIANT") < src.index("NLIMBS")


def test_unknown_variant_refused():
    with pytest.raises(ValueError):
        g.build_source("fast")


def test_kernel_constants_and_names():
    for token in ("#define NLIMBS 64", "0x67452301u", "0xEFCDAB89u", "0x98BADCFEu", "0x10325476u",
                  "0xC3D2E1F0u", "0x5A827999u", "0x6ED9EBA1u", "0x8F1BBCDCu", "0xCA62C1D6u",
                  "0x80000000u", "2048u", "x[63 - 16 * blk - i]",
                  'extern "C" __global__ void pc_chain', 'extern "C" __global__ void pc_pow',
                  'extern "C" __global__ void pc_sha1_test', "__constant__ u32 c_m[NLIMBS]",
                  "__constant__ u32 c_step[NLIMBS]", "__constant__ u32 c_base[NLIMBS]",
                  "__constant__ u32 c_mprime", "atomicXor", "atomicAdd"):
        assert token in SRC, token
    assert set(g.KERNEL_NAMES) == {"pc_chain", "pc_pow", "pc_sha1_test"}
    for k in g.KERNEL_NAMES:
        assert f'extern "C" __global__ void {k}(' in SRC


def test_limbs_roundtrip_and_order():
    p = derive.derive_prime(0)
    arr = g.to_limbs([p, 1, 0])
    assert arr.shape == (64, 3)
    assert int(arr[0, 1]) == 1 and int(arr[63, 0]) == p >> 2016  # limb k = bits 32k..32k+31
    assert g.from_limbs(arr) == [p, 1, 0]


def test_mont_hat():
    p = derive.derive_prime(0)
    v = 12345678901234567890
    assert g.mont_hat(v, p) == v * (1 << 2048) % p and g.mont_hat(v, p) < p


@pytest.mark.parametrize("steps,chains,target,want", [
    (1 << 22, 4096, 155648, 32), (1 << 22, 4096, 100, 1), (7, 4, 1000, 7),
    (12, 1, 5, 4), (13, 1, 5, 1), (1 << 22, 1 << 18, 1000, 1),
])
def test_choose_split(steps, chains, target, want):
    s = g.choose_split(steps, chains, target)
    assert s == want and steps % s == 0


def test_gpu_available_is_false_without_a_card():
    assert g.gpu_available() in (True, False)  # never raises


def test_internal_chain_layout_covers_the_cpu_paths_exponents():
    """chain (c, s) at internal step k tries start_c + s + k*split: the same multiset as the CPU
    path's start_c + t, and a boundary after k steps is user step k*split for every chain."""
    chains, steps, split = 3, 12, 4
    starts = [1 + c * steps for c in range(chains)]
    seen = []
    for n in range(chains * split):
        c, s = divmod(n, split)
        for k in range(steps // split):
            seen.append((starts[c] + s + k * split, c, s + k * split))
    assert sorted(b for b, _, _ in seen) == sorted(starts[c] + t for c in range(chains)
                                                   for t in range(steps))
    for b, c, t in seen:
        assert b == starts[c] + t


def test_hits_from_buffers_maps_back_to_exponents():
    import numpy as np

    class FakeCp:
        asnumpy = staticmethod(np.asarray)

    h = 0x0123456789ABCDEF0123456789ABCDEF01234567
    words = [(h >> (32 * (4 - q))) & 0xFFFFFFFF for q in range(5)]
    buf = {"chain": np.array([9, 1], dtype=np.uint32), "step": np.array([2, 0], dtype=np.uint64),
           "h": np.array(words * 2, dtype=np.uint32)}
    # split 4, steps_user 12, base 1: n=9 -> c=2,s=1; kk=2 -> t=9, b=1+24+9; n=1 -> c=0,s=1,t=1
    rows = g.hits_from_buffers(FakeCp, buf, 2, 4, 1, 12)
    assert rows == [(1, 0, 2, h), (9, 2, 34, h)]


# ---- occupancy -------------------------------------------------------------------------------

def test_occupancy_poc_shapes_and_recommendation():
    target = 76 * 2048
    for work in (1 << 38, 1 << 39):
        occ = g.occupancy(work // 4096, 4096, target)
        assert occ["split"] == 32 and occ["internal_chains"] == 4096 * 32 and occ["ok"]
        assert g.recommend_chains(work, target) <= 4096
    # a steps_user with no divisor near the target: 1000003 is prime -> split 1, N = chains
    bad = g.occupancy(1000003, 4, target)
    assert bad["split"] == 1 and bad["internal_chains"] == 4 and not bad["ok"]
    assert bad["ratio"] < 0.75
    assert g.recommend_chains(1000003 * 4, target) in (1, 2, 4)  # no power of two reaches it
    # few chains requested: the nearest power of two that fills the card is recommended
    assert g.occupancy((1 << 20) // 4096, 4096, target)["ok"]
    assert g.recommend_chains(1 << 20, target) == 4096


# ---- the launch loop, driven with fakes (no GPU) ---------------------------------------------

import json  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import keytable  # noqa: E402
import numpy as np  # noqa: E402
import powchain  # noqa: E402


class FakeKernels:
    """Stands in for gpu_powchain.Kernels: records calls, writes scripted hit rows."""

    def __init__(self, script):
        self.script = list(script)  # per launch: list of (chain, internal step offset, h)
        self.calls = []

    def set_multiplier(self, v, split):
        self.calls.append(("mult", v, split))

    def pow_all(self, ys, batch, base, steps_user, split, k0):
        self.calls.append(("pow", batch, base, steps_user, split, k0))

    def launch(self, block, ys, batch, t0, steps, tab, buf):
        self.calls.append(("launch", t0, steps))
        rows = self.script.pop(0) if self.script else []
        for q, (chain, off, h) in enumerate(rows):
            buf["chain"][q] = chain
            buf["step"][q] = t0 + off
            for w in range(5):
                buf["h"][q * 5 + w] = (h >> (32 * (4 - w))) & 0xFFFFFFFF
        buf["count"][0] = len(rows)


def fake_world(monkeypatch, cap=8):
    monkeypatch.setattr(g, "HIT_CAP", cap)
    cp = SimpleNamespace(
        asnumpy=np.asarray,
        cuda=SimpleNamespace(Stream=SimpleNamespace(null=SimpleNamespace(synchronize=lambda: None))))
    buf = {"count": np.zeros(1, dtype=np.uint64), "chain": np.zeros(cap, dtype=np.uint32),
           "step": np.zeros(cap, dtype=np.uint64), "h": np.zeros(cap * 5, dtype=np.uint32),
           "xor": np.zeros(5, dtype=np.uint32)}
    r = derive.run(0, 5, 4, "6", 8)
    return cp, buf, r, keytable.build(r)


def drive(k, cp, buf, r, kt, live, out=None, total_k=10, n_steps=3, split=4, launch_s=1e-9):
    switches = [powchain.switch_record(1, r.v0, 0)]
    metrics = SimpleNamespace(step=0, log=lambda *a: None)
    pc = SimpleNamespace(read_live=lambda path, p=None: live(), switch_record=powchain.switch_record,
                         hit_record=powchain.hit_record, REPORT_EVERY_S=1e9)
    ran = g.run_launches(
        k=k, cp=cp, pc=pc, tab=None, kt=kt, ys=None, buf=buf, block=64, batch=8, split=split,
        total_k=total_k, base=1, steps_user=total_k * split, difficulty=8, p=r.p,
        n_steps=n_steps, launch_s=launch_s, live_in="x", swaps=1, v=r.v0, switches=switches, out=out,
        metrics=metrics)
    return ran, switches


def test_overflow_is_fatal_but_a_full_buffer_is_accepted(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch, cap=4)
    h = int(kt.lows[0])
    full = FakeKernels([[(0, 0, h)] * 4])
    ran, _ = drive(full, cp, buf, r, kt, lambda: None, total_k=3, n_steps=3)
    assert len(ran["matches"]) >= 4 and int(buf["count"][0]) == 0  # accepted, counter cleared
    over = FakeKernels([[(0, 0, h)] * 4])
    buf["count"][0] = 0
    orig = over.launch

    def launch_overflow(*a):
        orig(*a)
        a[-1]["count"][0] = 5  # the kernel counted 5 > cap 4
    over.launch = launch_overflow
    with pytest.raises(SystemExit, match="hit buffer overflow"):
        drive(over, cp, buf, r, kt, lambda: None, total_k=3, n_steps=3)


def test_unresolved_hit_is_fatal(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    absent = next(x for x in range(256) if not kt.resolve(x))
    with pytest.raises(SystemExit, match="no table row"):
        drive(FakeKernels([[(0, 0, absent)]]), cp, buf, r, kt, lambda: None, total_k=3, n_steps=3)


def test_hits_are_resolved_logged_and_the_counter_cleared(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0]) | (0xABC << 8)  # junk above the low D bits is carried through
    out = []
    sink = SimpleNamespace(write=out.append, flush=lambda: None)
    ran, _ = drive(FakeKernels([[(9, 2, h)], []]), cp, buf, r, kt, lambda: None, out=sink,
                   total_k=6, n_steps=3)
    owners = kt.resolve(int(kt.lows[0]))
    assert len(ran["matches"]) == len(owners) == len(out)
    m = ran["matches"][0]
    # chain 9 = user chain 2, s = 1; internal step 2 -> user step 2*4+1 = 9; steps_user = 24
    assert m["b"] == 1 + 2 * 24 + 9 and m["digest"] == f"{h:040x}" and m["swaps"] == 1
    assert json.loads(out[0]) == m and int(buf["count"][0]) == 0


def test_switch_bookkeeping(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    reads = []

    def live():
        reads.append(1)
        return (1, 7) if len(reads) == 1 else (2, 12345)  # not higher: ignored; then a switch

    k = FakeKernels([[(0, 0, h)], [(0, 0, h)], [(0, 0, h)]])
    # launch_s huge: n grows x4 per launch -> 1, 4, 5 internal steps (done 1, 5, 10)
    ran, sw = drive(k, cp, buf, r, kt, live, total_k=10, n_steps=1, split=4, launch_s=1e9)
    launches = [c for c in k.calls if c[0] == "launch"]
    assert launches == [("launch", 0, 1), ("launch", 1, 4), ("launch", 5, 5)]
    assert [(s["swaps"], s["first_step"]) for s in sw] == [(1, 0), (2, 5 * 4)]
    pows = [c for c in k.calls if c[0] == "pow"]
    assert pows == [("pow", 8, 1, 40, 4, 5)]  # every chain restarted at k0 = done = 5
    assert ("mult", 12345, 4) in k.calls
    assert k.calls.index(pows[0]) < k.calls.index(("launch", 5, 5))  # pow before that launch
    assert [m["swaps"] for m in ran["matches"]] == [1 for _ in range(2 * len(kt.resolve(int(kt.lows[0]))))] + [2] * len(kt.resolve(int(kt.lows[0])))
    assert ran["done"] == 10 and ran["launches"] == 3


# ---- rotate mode: the same loop, the epoch from an injected clock ------------------------------

def drive_rotate(k, cp, buf, r, kt, clock, live_in="x", total_k=10, n_steps=1, split=4,
                 launch_s=1e9, rotate_s=10, out=None, stat_every=1):
    def v_of(e):
        return derive.derive_v(0, e, r.p)

    e0 = int(clock.peek() // rotate_s)
    switches = [powchain.switch_record(e0, v_of(e0), 0, "epoch")]
    metrics = SimpleNamespace(step=0, log=lambda *a: None)
    pc = SimpleNamespace(read_live=lambda *a: pytest.fail("chain-mode read in rotate mode"),
                         read_solved=powchain.read_solved, switch_record=powchain.switch_record,
                         hit_record=powchain.hit_record, REPORT_EVERY_S=1e9,
                         EpochStats=powchain.EpochStats,
                         MAX_SOLVED_MATCHES=powchain.MAX_SOLVED_MATCHES)
    ran = g.run_launches(
        k=k, cp=cp, pc=pc, tab=None, kt=kt, ys=None, buf=buf, block=64, batch=8, split=split,
        total_k=total_k, base=1, steps_user=total_k * split, difficulty=8, p=r.p,
        n_steps=n_steps, launch_s=launch_s, live_in=live_in, swaps=e0, v=v_of(e0),
        switches=switches, out=out, metrics=metrics,
        rotate={"v_of": v_of, "rotate_s": rotate_s, "clock": clock, "stat_every": stat_every})
    return ran, switches, v_of


class StepClock:
    """Unix time that advances 10 s (one epoch at rotate_s=10) per call after the first ``hold``."""

    def __init__(self, start, per_call, hold=0):
        self.t, self.per, self.hold, self.n = start, per_call, hold, 0

    def peek(self):
        return self.t

    def __call__(self):
        self.n += 1
        if self.n > self.hold:
            self.t += self.per
        return self.t


def test_rotate_switches_per_launch_on_the_epoch(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    n_owners = len(kt.resolve(h))
    clock = StepClock(1000.0, 10.0)  # epoch 100 at the start, +1 at every launch's re-read
    k = FakeKernels([[(0, 0, h)]] * 3)
    ran, sw, v_of = drive_rotate(k, cp, buf, r, kt, clock)
    launches = [c for c in k.calls if c[0] == "launch"]
    assert launches == [("launch", 0, 1), ("launch", 1, 4), ("launch", 5, 5)]  # as chain mode
    assert [(s["epoch"], s["first_step"]) for s in sw] == [(100, 0), (101, 4), (102, 20)]
    assert all(set(s) == {"epoch", "v", "first_step", "at"} for s in sw)
    assert [int(s["v"], 16) for s in sw] == [v_of(100), v_of(101), v_of(102)]
    assert [c for c in k.calls if c[0] == "pow"] == [
        ("pow", 8, 1, 40, 4, 1), ("pow", 8, 1, 40, 4, 5)]  # restart at k0 = done, per switch
    assert ("mult", v_of(101), 4) in k.calls and ("mult", v_of(102), 4) in k.calls
    assert [m["epoch"] for m in ran["matches"]] == (
        [100] * n_owners + [101] * n_owners + [102] * n_owners)
    assert all("swaps" not in m and m["type"] == "hit" for m in ran["matches"])


def test_rotate_same_epoch_is_not_a_switch(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    clock = StepClock(1000.0, 1.0)  # 1 s per launch inside a 10 s epoch (100: 1000..1009)
    k = FakeKernels([])
    _ran, sw, _ = drive_rotate(k, cp, buf, r, kt, clock)
    assert [s["epoch"] for s in sw] == [100] and not [c for c in k.calls if c[0] == "pow"]
    back = StepClock(1000.0, -10.0)  # a clock stepped back never switches to an older epoch
    _ran, sw, _ = drive_rotate(FakeKernels([]), cp, buf, r, kt, back)
    assert [s["epoch"] for s in sw] == [100]


def test_rotate_skips_solved_groups_in_the_hit_lines(monkeypatch, tmp_path):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    owners = kt.resolve(h)
    assert len({i for i, _ in owners}) >= 1
    live = tmp_path / "live.json"
    first = min(i for i, _ in owners)
    live.write_text(json.dumps({"public": {"mode": "rotate", "solved": 1,
                                           "solved_hex": f"{1 << (first - 1):x}"}}))
    out = []
    sink = SimpleNamespace(write=out.append, flush=lambda: None)
    ran, _, _ = drive_rotate(FakeKernels([[(0, 0, h)]]), cp, buf, r, kt, StepClock(1000.0, 0.0),
                             live_in=str(live), total_k=3, n_steps=3, out=sink)
    want = [(i, j) for i, j in owners if i != first]
    assert [(m["group"], m["key"]) for m in ran["matches"]] == want
    lines = [json.loads(x) for x in out]
    assert [x["group"] for x in lines if x["type"] == "hit"] == [i for i, _ in want]
    assert [x["type"] for x in lines].count("stat") == 1
    # an absent file reports everything
    ran, _, _ = drive_rotate(FakeKernels([[(0, 0, h)]]), cp, buf, r, kt, StepClock(1000.0, 0.0),
                             live_in=str(tmp_path / "nope"), total_k=3, n_steps=3)
    assert len(ran["matches"]) == len(owners)


# ---- rotate mode: per-epoch stat lines ---------------------------------------------------------

class Sink:
    def __init__(self):
        self.lines = []

    def write(self, text):
        self.lines.append(json.loads(text))

    def flush(self):
        pass

    def stats(self):
        return [x for x in self.lines if x["type"] == "stat"]

    def hits(self):
        return [x for x in self.lines if x["type"] == "hit"]


STAT_KEYS = {"type", "epoch", "tries", "rows", "owners", "owners_open", "solved_view",
             "solved_hits", "solved_hits_n", "t"}


def test_stat_lines_count_exact_tries_per_epoch_across_a_switch(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    n_owners = len(kt.resolve(h))
    sink = Sink()
    # the clock moves one epoch per launch: launches of 1, 4, 5 steps under epochs 100, 101, 102
    k = FakeKernels([[(0, 0, h)], [], [(0, 0, h), (1, 0, h)]])
    ran, _sw, _ = drive_rotate(k, cp, buf, r, kt, StepClock(1000.0, 10.0), out=sink)
    st = sink.stats()
    assert [s["epoch"] for s in st] == [100, 101, 102]  # one per epoch, the last at the end
    assert [s["tries"] for s in st] == [1 * 8, 4 * 8, 5 * 8]  # n * batch of each launch
    assert [s["rows"] for s in st] == [1, 0, 2]
    assert [s["owners"] for s in st] == [n_owners, 0, 2 * n_owners]
    assert [s["owners_open"] for s in st] == [n_owners, 0, 2 * n_owners]
    assert sum(s["tries"] for s in st) == ran["done"] * 8
    assert all(set(s) == STAT_KEYS and s["solved_hits"] == [] and s["solved_hits_n"] == 0
               and s["solved_view"] == 0 for s in st)
    assert all(len(json.dumps(s)) < 4096 and isinstance(s["t"], float) for s in st)
    # each stat line follows the hit lines of its epoch
    order = [(x["type"], x["epoch"]) for x in sink.lines]
    assert order.index(("stat", 100)) > order.index(("hit", 100))
    assert order.index(("stat", 100)) < order.index(("hit", 102))


def test_a_hit_on_a_solved_group_is_in_solved_hits_and_not_in_the_hit_lines(monkeypatch, tmp_path):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    owners = kt.resolve(h)
    first = min(i for i, _ in owners)
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"public": {"mode": "rotate", "solved_hex": f"{1 << (first - 1):x}"}}))
    sink = Sink()
    ran, _, _ = drive_rotate(FakeKernels([[(0, 0, h)]]), cp, buf, r, kt, StepClock(1000.0, 0.0),
                             live_in=str(live), total_k=3, n_steps=3, out=sink)
    gone = [(i, j) for i, j in owners if i == first]
    [st] = sink.stats()
    assert st["solved_hits_n"] == len(gone) and st["owners"] == len(owners)
    assert st["owners_open"] == len(owners) - len(gone) and st["solved_view"] == 1
    assert [(i, j) for _b, i, j in st["solved_hits"]] == gone
    assert all(x["group"] != first for x in sink.hits())
    assert [(m["group"], m["key"]) for m in ran["solved_matches"]] == gone
    assert all(m["type"] == "hit" and m["epoch"] == 100 for m in ran["solved_matches"])
    assert ran["owners_solved_total"] == len(gone) and ran["owners_total"] == len(owners)
    assert ran["rows_total"] == 1


def test_solved_hits_are_capped_with_an_exact_count(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch, cap=200)
    monkeypatch.setattr(powchain, "SOLVED_HITS_CAP", 5)
    h = int(kt.lows[0])
    n_owners = len(kt.resolve(h))
    sink = Sink()
    everything = (1 << 4) - 1  # all four groups solved
    monkeypatch.setattr(powchain, "read_solved", lambda path: everything)
    rows = [(c, 0, h) for c in range(8)]
    ran, _, _ = drive_rotate(FakeKernels([rows]), cp, buf, r, kt, StepClock(1000.0, 0.0),
                             total_k=3, n_steps=3, out=sink)
    [st] = sink.stats()
    assert st["solved_hits_n"] == 8 * n_owners and len(st["solved_hits"]) == 5
    assert st["owners_open"] == 0 and sink.hits() == [] and ran["matches"] == []
    assert len(ran["solved_matches"]) == 8 * n_owners
    assert len(json.dumps(st)) < 4096


def test_the_search_ending_writes_one_stat_line_and_stat_every_spans_epochs(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    one = Sink()
    drive_rotate(FakeKernels([]), cp, buf, r, kt, StepClock(1000.0, 0.0), out=one)
    [only] = one.stats()  # a single epoch: one line, at the end
    assert only["tries"] == 10 * 8 and only["epoch"] == 100 and "epochs" not in only
    h = int(kt.lows[0])
    n_owners = len(kt.resolve(h))
    many = Sink()  # epochs 100, 101, 102 with stat_every=2: [100, 101] then [102]
    drive_rotate(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                 out=many, stat_every=2)
    a, b = many.stats()
    assert (a["epoch"], a["epochs"], a["tries"], a["rows"], a["owners"]) == (
        101, 2, 5 * 8, 2, 2 * n_owners)
    assert (b["epoch"], b["epochs"], b["tries"], b["rows"]) == (102, 1, 5 * 8, 1)


def test_a_slow_task_never_lets_stat_lines_crowd_out_hit_lines(monkeypatch):
    """60 epochs of one launch each against a budget of 30 lines (10 reserved for hits): every
    hit is written, the stat lines stop at budget - reserve and one final line carries the rest
    of the span, with tries/rows/owners still exact, and the whole stays within the budget."""
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    n_owners = len(kt.resolve(h))
    budget, reserve = 30, 2 * n_owners + 2
    monkeypatch.setattr(powchain, "LIVE_MAX_MESSAGES", budget)
    monkeypatch.setattr(powchain, "HIT_RESERVE", reserve)
    script = [[]] * 50 + [[(0, 0, h)], [], [(0, 0, h)]] + [[]] * 7  # two hit rows, late
    sink = Sink()
    ran, _, _ = drive_rotate(FakeKernels(script), cp, buf, r, kt, StepClock(1000.0, 10.0),
                             total_k=60, n_steps=1, launch_s=1e-9, out=sink)
    st = sink.stats()
    assert len(sink.hits()) == 2 * n_owners == len(ran["matches"])  # none crowded out
    assert len(sink.lines) <= budget
    assert len(st) <= budget - reserve + 1  # the stat lines stop; one closing line
    assert sum(s["tries"] for s in st) == ran["done"] * 8 == 60 * 8
    assert sum(s["rows"] for s in st) == 2 and sum(s["owners"] for s in st) == 2 * n_owners
    assert sum(s.get("epochs", 1) for s in st) == 60  # every epoch is in some line
    assert "epochs" in st[-1] and st[-1]["epochs"] > 1  # the closing line spans many epochs


def test_stat_every_span_keeps_the_epoch_of_each_solved_hit(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    monkeypatch.setattr(powchain, "read_solved", lambda path: (1 << 4) - 1)
    h = int(kt.lows[0])
    many, one = Sink(), Sink()
    drive_rotate(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                 out=many, stat_every=3)
    drive_rotate(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                 out=one, stat_every=1)
    [span] = many.stats()
    assert span["epochs"] == 3 and all(len(x) == 4 for x in span["solved_hits"])
    assert sorted({x[0] for x in span["solved_hits"]}) == [100, 101, 102]  # [e, b, i, j]
    assert all(len(x) == 3 for s in one.stats() for x in s["solved_hits"])  # one epoch: [b, i, j]


def test_cpu_and_gpu_paths_emit_the_same_stat_fields(monkeypatch, tmp_path):
    """The two real paths, same clock and same solved mask: same keys, same solved_view."""
    cp, buf, r, kt = fake_world(monkeypatch)
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"public": {"mode": "rotate", "solved_hex": "1"}}))
    h = int(kt.lows[0])
    gpu = Sink()
    drive_rotate(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                 live_in=str(live), out=gpu)
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)
    c = {"work": 64, "chains": 4, "difficulty": 8, "seed": 0, "v_mode": "rotate", "rotate_s": 10,
         "key_seed": 5, "stat_every": 1}
    metrics = SimpleNamespace(step=0, log=lambda *a: None)
    out = tmp_path / "cpu.jsonl"
    powchain.scan_cpu(c, r, str(live), str(out), metrics, clock=StepClock(1000.0, 10.0))
    cpu = [x for x in map(json.loads, out.read_text().splitlines()) if x["type"] == "stat"]
    assert len(cpu) >= 2 and len(gpu.stats()) >= 2
    assert {frozenset(s) for s in cpu} == {frozenset(s) for s in gpu.stats()} == {
        frozenset(STAT_KEYS)}
    assert {s["solved_view"] for s in cpu} == {s["solved_view"] for s in gpu.stats()} == {1}


def test_chain_mode_writes_no_stat_line(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    sink = Sink()
    ran, _ = drive(FakeKernels([[(0, 0, h)]]), cp, buf, r, kt, lambda: None, out=sink)
    assert sink.stats() == [] and ran["matches"]
    assert ran["solved_matches"] == [] and ran["owners_solved_total"] == 0


# ---- only nvrtc + the runtime: no cuRAND (or any other separate CUDA library) -----------------

def test_no_cupy_random_or_library_backed_calls():
    """The rented image has only the nvrtc + cuda-runtime wheels: cupy.random needs libcurand
    (field failure, probe run 1). Also refused: anything else backed by a separate CUDA library."""
    import re
    from pathlib import Path

    banned = re.compile(
        r"\b(?:cp|cupy)\.(?:random|fft|linalg|sparse|cublas|cusolver|cusparse|curand|cufft|"
        r"matmul|dot|tensordot|einsum|inner|vdot|cutensor|cudnn)\b|\bcupyx\b|"
        r"\.(?:dot|matmul)\(")
    here = Path(g.__file__).parent
    for name in ("gpu_powchain.py", "gpu_probe.py", "keytable.py", "powchain.py"):
        text = (here / name).read_text()
        code = "\n".join(line for line in text.splitlines()
                         if not line.lstrip().startswith("#"))
        assert not banned.search(code), (name, banned.search(code).group(0))


def test_scratch_chains_are_host_generated():
    import numpy as np

    asked = []

    class FakeKernels:
        cp = SimpleNamespace(asarray=lambda a: asked.append(a) or a)  # no .random attribute

    arr = g.scratch_chains(FakeKernels(), 5)
    assert arr.shape == (64, 5) and arr.dtype == np.uint32 and asked
    assert (arr == g.scratch_chains(FakeKernels(), 5)).all()  # deterministic
    assert arr.max() > 1 << 31  # the full 32-bit range


def test_probe_isolates_failures_and_check3_is_host_only():
    import inspect

    import gpu_probe as pr

    out = {}
    pr.attempt(out, "a", lambda: 1 / 0)
    pr.attempt(out, "b", lambda: {"ok": 1})
    assert "ZeroDivisionError" in out["a"]["error"] and out["b"] == {"ok": 1}
    res = {}
    assert pr.guard(res, lambda: 1 / 0) is None and "ZeroDivisionError" in res["error"]
    assert pr.guard({}, lambda: 5) == 5
    assert "gpu_powchain" not in inspect.getsource(pr.check3)  # numpy and derive only


# ---- measure mode (mode=measure): every owner counts, stat lines only -------------------------

MSTAT_KEYS = {"type", "mode", "epoch", "tries", "rows", "owners", "matches", "matches_n", "gpu",
              "t"}


def drive_measure(k, cp, buf, r, kt, clock, total_k=10, n_steps=1, split=4, launch_s=1e9,
                  rotate_s=10, out=None, stat_every=1, telemetry=None):
    """run_launches in measure mode. LAB_LIVE_IN is set, and any read of it (a solved mask or
    a chain-mode v) fails the test."""
    def v_of(e):
        return derive.derive_v(0, e, r.p)

    def no_read(*a):
        raise AssertionError("measure mode read LAB_LIVE_IN")

    e0 = int(clock.peek() // rotate_s)
    switches = [powchain.switch_record(e0, v_of(e0), 0, "epoch")]
    metrics = SimpleNamespace(step=0, log=lambda *a: None)
    pc = SimpleNamespace(read_live=no_read, read_solved=no_read,
                         switch_record=powchain.switch_record, hit_record=powchain.hit_record,
                         REPORT_EVERY_S=1e9, EpochStats=powchain.EpochStats,
                         MAX_SOLVED_MATCHES=powchain.MAX_SOLVED_MATCHES)
    ran = g.run_launches(
        k=k, cp=cp, pc=pc, tab=None, kt=kt, ys=None, buf=buf, block=64, batch=8, split=split,
        total_k=total_k, base=1, steps_user=total_k * split, difficulty=8, p=r.p,
        n_steps=n_steps, launch_s=launch_s, live_in="x", swaps=e0, v=v_of(e0),
        switches=switches, out=out, metrics=metrics,
        rotate={"v_of": v_of, "rotate_s": rotate_s, "clock": clock, "stat_every": stat_every,
                "measure": True, "telemetry": telemetry})
    return ran, switches


def test_measure_mode_writes_no_hit_lines_gpu(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    owners = kt.resolve(h)
    sink = Sink()
    # epochs 100, 101, 102: one row, none, two rows
    ran, _ = drive_measure(FakeKernels([[(0, 0, h)], [], [(0, 0, h), (1, 0, h)]]), cp, buf, r,
                           kt, StepClock(1000.0, 10.0), out=sink)
    assert sink.hits() == [] and all(x["type"] == "stat" for x in sink.lines)
    st = sink.stats()
    assert [s["epoch"] for s in st] == [100, 101, 102]
    assert [s["tries"] for s in st] == [1 * 8, 4 * 8, 5 * 8]
    assert [s["rows"] for s in st] == [1, 0, 2]
    n = len(owners)
    assert [s["owners"] for s in st] == [s["matches_n"] for s in st] == [n, 0, 2 * n]
    assert len(ran["matches"]) == 3 * n and ran["solved_matches"] == []
    assert all(m["type"] == "hit" and set(m) >= {"epoch", "b", "group", "key", "digest"}
               for m in ran["matches"])
    listed = [(s["epoch"], *m) for s in st for m in s["matches"]]
    assert listed == [(m["epoch"], m["b"], m["group"], m["key"]) for m in ran["matches"]]
    assert ran["owners_total"] == 3 * n and ran["owners_solved_total"] == 0
    assert all(set(s) == MSTAT_KEYS and s["mode"] == "measure" and s["gpu"] is None for s in st)


def test_measure_matches_cap_keeps_exact_count_gpu(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch, cap=200)
    h = int(kt.lows[0])
    n = len(kt.resolve(h))
    rows = [(c, 0, h) for c in range(8)] * 7  # 56 rows, all in one launch and one epoch
    sink = Sink()
    ran, _ = drive_measure(FakeKernels([rows]), cp, buf, r, kt, StepClock(1000.0, 0.0),
                           total_k=3, n_steps=3, out=sink)
    [st] = sink.stats()
    assert st["matches_n"] == st["owners"] == 56 * n > powchain.MATCH_LIST_CAP == 40
    assert len(st["matches"]) == 40 and len(ran["matches"]) == 56 * n
    assert [tuple(m) for m in st["matches"]] == [
        (m["b"], m["group"], m["key"]) for m in ran["matches"]][:40]
    assert len(json.dumps(st)) < 4096


def test_measure_stat_lines_cpu_gpu_same_fields(monkeypatch, tmp_path):
    """The two real paths in measure mode, same clock: the same keys, gpu null in both."""
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    gpu = Sink()
    drive_measure(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                  out=gpu)
    monkeypatch.setattr(powchain, "CPU_CHECK_STEPS", 8)

    def no_read(path):
        raise AssertionError("measure mode read a solved mask")

    monkeypatch.setattr(powchain, "read_solved", no_read)
    c = {"work": 64, "chains": 4, "difficulty": 8, "seed": 0, "v_mode": "rotate", "rotate_s": 10,
         "key_seed": 5, "stat_every": 1, "mode": "measure"}
    metrics = SimpleNamespace(step=0, log=lambda *a: None)
    out = tmp_path / "cpu.jsonl"
    res = powchain.scan_cpu(c, r, str(tmp_path / "live.json"), str(out), metrics,
                            clock=StepClock(1000.0, 10.0))
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert all(x["type"] == "stat" for x in lines) and "solved_matches" not in res
    assert len(lines) >= 2 and len(gpu.stats()) >= 2 and gpu.hits() == []
    assert {frozenset(s) for s in lines} == {frozenset(s) for s in gpu.stats()} == {
        frozenset(MSTAT_KEYS)}
    assert {s["mode"] for s in lines + gpu.stats()} == {"measure"}
    assert all(s["gpu"] is None and s["matches_n"] == s["owners"] for s in lines + gpu.stats())


GPU_CSV = "1410, 1215, 63, 212.45, 0x0000000000000000\n1000, 1000, 50, 100.0, 0x4\n"


def _smi(stdout="", returncode=0, exc=None, calls=None):
    def run(cmd, **kw):
        if calls is not None:
            calls.append((cmd, kw))
        if exc:
            raise exc
        return SimpleNamespace(stdout=stdout, returncode=returncode)
    return run


def test_gpu_telemetry_parses_csv():
    calls = []
    got = g.read_gpu_telemetry(_smi(GPU_CSV, calls=calls))
    read_s = got.pop("read_s")
    assert got == {"sm_mhz": 1410, "mem_mhz": 1215, "temp_c": 63, "power_w": 212.45,
                   "throttle": 0}
    assert isinstance(read_s, float) and 0 <= read_s < 2.0  # the read's own duration
    [(cmd, kw)] = calls
    assert cmd[0] == "nvidia-smi" and cmd[-1] == "--format=csv,noheader,nounits"
    assert kw["timeout"] == 2.0
    assert g.read_gpu_telemetry(_smi("1, 2, 3, 4.5, 0x4\n"))["throttle"] == 4


def test_gpu_telemetry_missing_hang_and_na():
    import subprocess
    assert g.read_gpu_telemetry(_smi(exc=FileNotFoundError())) is None
    assert g.read_gpu_telemetry(_smi(exc=subprocess.TimeoutExpired("nvidia-smi", 2.0))) is None
    assert g.read_gpu_telemetry(_smi("1, 2, 3, 4, 0x0", returncode=9)) is None
    assert g.read_gpu_telemetry(_smi("")) is None
    na = g.read_gpu_telemetry(_smi("[N/A], 1215, [Not Supported], bad, [N/A]"))
    na.pop("read_s")
    assert na == {"sm_mhz": None, "mem_mhz": 1215, "temp_c": None, "power_w": None,
                  "throttle": None}
    assert g.read_gpu_telemetry(_smi("1, 2"))["temp_c"] is None  # short row: fields null


def test_gpu_telemetry_hung_run_is_abandoned_at_the_bound():
    import threading
    import time
    gate = threading.Event()

    def stuck(cmd, **kw):  # a D-state nvidia-smi: run() ignores its own timeout
        gate.wait(10)

    t0 = time.monotonic()
    assert g.read_gpu_telemetry(stuck, timeout_s=0.2) is None
    assert time.monotonic() - t0 < 1.0
    gate.set()


def test_gpu_telemetry_nonfinite_and_garbage():
    import json
    got = g.read_gpu_telemetry(_smi("nan, inf, 3, -inf, 0x0"))
    assert got["sm_mhz"] is None and got["mem_mhz"] is None and got["power_w"] is None
    json.dumps(got, allow_nan=False)
    assert g.read_gpu_telemetry(_smi("No devices were found")) is None
    assert g.read_gpu_telemetry(_smi("[N/A], [N/A], [N/A], [N/A], [N/A]")) is None


def test_measure_stat_line_carries_gpu(monkeypatch):
    """A read starts at each epoch switch and the next line carries it: the first line's gpu is
    null, each later line's is the read started as its epoch began."""
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    calls = []

    def tele():  # a starter whose read has always finished by the next line
        calls.append(1)
        n = len(calls)
        return lambda: {"sm_mhz": 1400 + n, "mem_mhz": 1215, "temp_c": 60, "power_w": 200.0,
                        "throttle": 0, "read_s": 0.25}

    sink = Sink()
    drive_measure(FakeKernels([[(0, 0, h)], [], [(0, 0, h)]]), cp, buf, r, kt,
                  StepClock(1000.0, 10.0), out=sink, telemetry=tele)
    st = sink.stats()
    assert len(st) == 3 and len(calls) == len(st) - 1  # one read per epoch switch
    assert all(set(s) == MSTAT_KEYS for s in st)
    assert st[0]["gpu"] is None
    assert [s["gpu"]["sm_mhz"] for s in st[1:]] == [1401, 1402]
    assert all(s["gpu"]["read_s"] == 0.25 for s in st[1:])

    def boom():
        raise RuntimeError("smi")

    sink = Sink()  # a failing starter never stops the search
    drive_measure(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                  out=sink, telemetry=boom)
    assert sink.stats() and all(s["gpu"] is None for s in sink.stats())

    def unfinished():  # a read still running when the next line is written: null, no wait
        return lambda: None

    sink = Sink()
    drive_measure(FakeKernels([[(0, 0, h)]] * 3), cp, buf, r, kt, StepClock(1000.0, 10.0),
                  out=sink, telemetry=unfinished)
    assert sink.stats() and all(s["gpu"] is None for s in sink.stats())


def test_gpu_telemetry_start_never_waits():
    import threading
    import time
    gate = threading.Event()
    want = {"sm_mhz": 1, "mem_mhz": 2, "temp_c": 3, "power_w": 4.0, "throttle": 0,
            "read_s": 0.5}

    def slow():  # a read that takes as long as the test says
        gate.wait(10)
        return want

    t0 = time.monotonic()
    get = g.start_gpu_telemetry(slow)
    assert get() is None and time.monotonic() - t0 < 0.5  # started, not waited for
    gate.set()
    for _ in range(200):
        if get() is not None:
            break
        time.sleep(0.01)
    assert get() == want

    def boom():
        raise RuntimeError("smi")

    get = g.start_gpu_telemetry(boom)
    for _ in range(100):
        time.sleep(0.01)
    assert get() is None


def test_search_stat_line_has_no_gpu_key(monkeypatch):
    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    sink = Sink()
    drive_rotate(FakeKernels([[(0, 0, h)], [], []]), cp, buf, r, kt, StepClock(1000.0, 10.0),
                 out=sink)
    assert sink.stats() and all("gpu" not in s for s in sink.stats())


#: sha256 of run_launches' clock-free outputs in rotate search mode, recorded at ae0fab2
SEARCH_GOLDEN_GPU = "9b6e53a0b33c8764e9f4d388e081c8cc80a92f804a8fca840bbcd5c29dc7d69c"


def test_search_mode_unchanged_gpu(monkeypatch, tmp_path):
    import hashlib

    def stable(x):
        if isinstance(x, dict):
            return {k: stable(v) for k, v in x.items()
                    if k not in ("found_at", "at", "t", "kernel_s")}
        if isinstance(x, list):
            return [stable(v) for v in x]
        return x

    cp, buf, r, kt = fake_world(monkeypatch)
    h = int(kt.lows[0])
    live = tmp_path / "live.json"
    live.write_text(json.dumps({"public": {"mode": "rotate", "solved_hex": "1"}}))
    got = []
    for live_in, every in ((str(tmp_path / "none"), 1), (str(live), 1), (str(live), 2)):
        sink = Sink()
        ran, sw, _ = drive_rotate(FakeKernels([[(0, 0, h)], [], [(0, 0, h), (1, 0, h)]]), cp, buf,
                                  r, kt, StepClock(1000.0, 10.0), live_in=live_in, out=sink,
                                  stat_every=every)
        got.append([stable(ran), stable(sw), stable(sink.lines)])
    blob = json.dumps(got, sort_keys=True)
    assert hashlib.sha256(blob.encode()).hexdigest() == SEARCH_GOLDEN_GPU
