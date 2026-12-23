"""Tables and chart data of the campaign report. Called by build.py.

Phase 1-3 numbers are transcribed here from the named source file (each through R(), which records
value, kind and source in facts.json). Phase 4 numbers come from the programme's facts.json by key
(P()) or from phase4.json, which extract_phase4.py reads out of the programme's analysis CSVs.
"""
import json, math, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
W = "/home/user/.superset/projects/laboratory/.worktrees"
PH4 = json.load(open(f"{HERE}/phase4.json"))
RUNS = PH4["runs"]
_rec = _p4 = _fmt = _grp = None
CHART = {}


def init(rec, p4, fmt, grp):
    global _rec, _p4, _fmt, _grp
    _rec, _p4, _fmt, _grp = rec, p4, fmt, grp


def R(v, f, kind, src, note=""):
    return _rec(v, f, kind, src, note, "tables.py")


def P(key, f):
    return _p4(key, f, "tables.py")


def ci(lo, hi):
    return f"{lo} to {hi}"


def T(name, caption, head, rows, note=None):
    """head: list of (label, sub, align). rows: list of lists (cells) or (cls, cells)."""
    h = []
    strip = lambda x: re.sub(r"<[^>]+>|\[\[.*?\]\]", "", x)
    widths = []
    for i, (lab, sub, al) in enumerate(head):
        longest = 0
        for row in rows:
            cells = row[1] if isinstance(row, tuple) else row
            if i < len(cells) and not isinstance(cells[i], tuple):
                longest = max(longest, len(strip(cells[i])))
        wcls = "" if al in ("r", "id", "nw") else (" w4" if longest > 110 else " w3" if longest > 60 else " w2" if longest > 30 else " w1" if longest > 16 else "")
        widths.append(wcls)
        sub_html = f'<span class="k">{sub}</span>' if sub else ""
        h.append(f'<th class="{al}{wcls}">{lab}{sub_html}</th>')
    body = []
    for row in rows:
        cls = ""
        if isinstance(row, tuple):
            cls, row = row
        tds = []
        for i, c in enumerate(row):
            al = head[i][2] if i < len(head) else ""
            span = ""
            if isinstance(c, tuple):
                c, span = c
                span = f' colspan="{span}"'
                al = ""
            tds.append(f'<td class="{al}"{span}>{c}</td>')
        body.append(f'<tr class="{cls}">' + "".join(tds) + "</tr>")
    n = f'<p class="note">{note}</p>' if note else ""
    return (f'<div class="tbl" id="tbl-{name}"><p class="cap"><!--T:{name}--><b>Table §T:{name}§.</b> {caption}</p>'
            f'<div class="scroll"><table><thead><tr>{"".join(h)}</tr></thead><tbody>{"".join(body)}</tbody></table></div>{n}</div>')


def g2(x):
    return math.log2(x * 1e9)


# ---------------------------------------------------------------- campaign totals
PHASE_SPEND = [("1", 42.50, 100, "P1R Spend; SYN Money"), ("2", 67.34, 100, "P2R Spend; SYN Money"),
               ("3", 64.07, 91, "I2L"), ("4", None, 500, "F4 cost.total_ledger")]


def _spend_ids():
    """Distinct run ids per section of the phase 1-2 spend ledger (derived count)."""
    t = open(f"{W}/measure/research/20-live-tasks/spend.md").read()
    a, b = t.split("## Phase 2", 1)
    ids = lambda s: sorted(set(re.findall(r"\b2026122[12]-\d{6}-[0-9a-f]{6}\b", s)))
    return ids(a), ids(b)


def _total():
    return 42.50 + 67.34 + 64.07 + PH4_TOTAL


PH4_TOTAL = json.load(open(f"{W}/measure/research/21-d64-measurement/facts.json"))["cost.total_ledger"]["value"]


def total_spend():
    return R(round(_total(), 2), "usd", "a", "OWN 42.50 + 67.34 + 64.07 + 100.58 (ledger totals of the four phases)")


def total_caps():
    return R(791, "usd0", "m", "OWN 100 + 100 + 91 + 500 (caps set by the owner: L1, I2P, L4)")


def campaign_table():
    p1, p2 = _spend_ids()
    n1 = R(len(p1), "n", "d", "SPEND distinct run ids in the phase-1 table (cancelled runs included)")
    n2 = R(len(p2), "n", "d", "SPEND distinct run ids in the phase-2 table (cancelled runs included)")
    rows = [
        ["1", "21 Dec", "Do live tasks work on rented machines? Chain mode, then rotate mode; <var>D</var> = 40 to 56", n1,
         R(100, "usd0", "m", "L1 owner mandate"), R(42.50, "usd", "a", "P1R Spend; SYN Money"),
         "Feature works; rotate mode adopted; first <var>D</var> = 56 run in 312.6 min"],
        ["2", "21–22 Dec", "Most tries per dollar: vendor support, kernels, hardware; runs D1 to D5", n2,
         R(100, "usd0", "m", "L1 owner, 18:15 UTC"), R(67.34, "usd", "a", "P2R Spend; SYN Money"),
         "Per-card rate up 17% (RTX 5080) to 70% (RTX 3090) in live runs; 48 machines rented in 3 min; a delivery defect found and fixed"],
        ["3", "22 Dec", "Why did <var>D</var> = 56 runs end slowly? Pre-registered runs E1 to E4", R(4, "n", "m", "I2L"),
         R(91, "usd0", "m", "I2P"), R(64.07, "usd", "a", "I2L"),
         "Chance plus selection; no defect; plan at 1.0 × E[<var>W</var>]"],
        ["4", "22–23 Dec", "Matches through time at <var>D</var> = 64 and 52; hardware and price; <var>N</var> and <var>M</var>; machine count",
         R(36, "n", "m", "L4 Cleanup (36 runs terminal)"), P("cost.cap", "usd0"), P("cost.total_ledger", "usd"),
         "Law confirmed at <var>D</var> = 64 to ±5%; linear to 115 machines; projection for a full solve"],
        ("sum", ["All", "21–23 Dec", "", R(len(p1) + len(p2) + 4 + 36, "n", "d", "OWN sum of the four phase counts"),
                 total_caps(), total_spend(), ""]),
    ]
    return T("campaign", "The four phases. Runs counts every launched run, cancelled ones included. Accounted $ is the lab's own accounting (assumed where Salad or a billing tail is involved; §2.7).",
             [("Phase", "", ""), ("Dates", "UTC", "nw"), ("Question", "", ""), ("Runs", "measured", "r"), ("Cap", "set by owner", "r"),
              ("Accounted", "assumed", "r"), ("Outcome", "", "")], rows)


def notation_table():
    rows = [
        ["<var>D</var>", "difficulty: low bits of the hash that must agree with a key", "40 (tiny tests), 52, 56, 64"],
        ["<var>N</var>", "number of groups", "1,024 in most runs; 2<sup>6</sup> to 2<sup>14</sup> in phase 4; 64 in tiny tests"],
        ["<var>M<sub>g</sub></var>, <var>M</var>", "keys in group <var>g</var>; common size when equal", "3,072–5,120 (phases 1–3 and block 2); 2<sup>8</sup> to 2<sup>16</sup>, equal (blocks 3–5)"],
        ["<var>K</var>", "total keys, Σ <var>M<sub>g</sub></var>", "about 2<sup>22</sup> (phases 1–3); 2<sup>18</sup> to 2<sup>26</sup> (phase 4)"],
        ["<var>W</var>", "cumulative tries of the whole fleet", "written 2<sup><var>x</var></sup>"],
        ["<var>μ</var>(<var>W</var>)", "expected matches after <var>W</var> tries, eq. (1)", ""],
        ["<var>S</var>(<var>W</var>)", "groups solved after <var>W</var> tries, eq. (3)", ""],
        ["<var>W</var><sub>all</sub>", "tries at which the last group is solved, eqs. (5), (6)", "E[<var>W</var><sub>all</sub>] = 2<sup>47.0</sup> at <var>D</var> = 56, <var>K</var> ≈ 2<sup>22</sup>"],
        ["<var>L</var>", "fleet rate, tries/s", "2<sup>28.5</sup> to 2<sup>30.4</sup> per card"],
        ["<var>R</var>", "round trip of a match in chain mode", "5 to 6.5 s"],
    ]
    return T("notation", "Notation.", [("Symbol", "", "nw"), ("Meaning", "", ""), ("Values in the campaign", "", "")], rows)


def instrument_table():
    rows = [
        ["1–2", "Verified tasks' switch logs every 30 s (measured). Attempts that left no result are estimated at the machine's own rate: "
         + R(4, "n", "e", "FS (Clocks)") + " to " + R(26, "n", "e", "FS (Clocks)") + "% of a <var>D</var> = 56 run's tries, and all of them in the short <var>D</var> = 52 runs D1, D3 and scale",
         "Matches recorded by verified tasks; solutions accepted by the referee",
         "Detection testable in verified tasks only, and not while one group is open"],
        ["3", "A stat line per 30 s epoch from every attempt (measured). Estimated tail after an attempt's last upload: "
         + R(1.2, "f1", "e", "I2A §4 tail share of W") + " to " + R(1.5, "f1", "e", "I2A §4 tail share of W") + "% of <var>W</var>",
         "Every match, including those on solved groups; lines written against lines delivered",
         "Detection, the solved mask and delivery measured through the end phase"],
        ["4", "The same stat lines in measure mode (measured); none judged invalid",
         "Every match counted by the referee; two listed matches per line re-checked live",
         "Matches against time with no stop at all-solved; rate and price per machine"],
    ]
    return T("instrument", "What the run files record in each phase.",
             [("Phase", "", ""), ("Tries", "", ""), ("Matches", "", ""), ("What this allows", "", "")], rows)


def run0_table():
    S = "RUN0 §1"
    d = [("Interval between accepted matches", 8.95, 23.0, 6.71, 11.9),
         ("Down: publish to first sighting on the machine", 2.45, 3.45, 2.36, 3.14),
         ("Switch: sighting to new chains running", 0.14, 0.32, 0.42, 0.63),
         ("Search on the GPU", 1.53, 6.0, 1.53, 4.9),
         ("Up, file: match found to worker's read", 1.10, 2.26, 0.42, 0.82),
         ("Up, transport: worker's read to loop has it", 2.40, 3.93, 1.50, 2.61),
         ("Referee", 0.17, 0.23, 0.17, 0.23)]
    rows = [[n] + [R(v, "f2", "m", S) for v in vs] for n, *vs in d]
    rows.append(("sum", ["Round trip <var>R</var> (found to new chains running)", R(6.5, "f1", "m", S), R(8.0, "f1", "m", S),
                         R(5.0, "f1", "m", S), R(6.5, "f1", "m", S)]))
    return T("run0", "Run 0 (<var>D</var> = 40, 64 × 64 keys, one machine, chain mode): where the time between two accepted matches goes, in seconds. "
             "<var>n</var> = 56 to 64 intervals per cell. Measured.",
             [("Part", "", ""), ("Vast, RTX 4080", "median", "r"), ("", "90th pct", "r"), ("RunPod, RTX 5080", "median", "r"), ("", "90th pct", "r")], rows,
             "Design assumption for <var>R</var>: about 6–7 s typical, under 10 s at worst. Source: RUN0 §1.")


def p1_runs_table():
    def row(name, rid, D, mode, fleet, kern, goal, msgs, tries, est, ew, usd, key):
        return [name, rid, str(D), mode, fleet, kern, R(goal, "f1", "m", f"RS {key} goal_clock_min"),
                R(msgs / 1024, "f2", "d", f"P1R / SYN messages ({msgs}) over 1,024 solutions"),
                R(tries, "e2p", "e" if est > 0.5 else "m", f"RS {key} tries_searched_mid"),
                (R(est, "pct", "e", f"RS {key} tries_estimated_share") if est else "0%"),
                R(ew, "f2", "d", f"RS {key} tries_over_EW" if key != "run1" else "FP §4"),
                R(usd, "usd", "a", f"SPEND {name}")]
    rows = [
        row("run 1", "155101-46f3a2", 52, "chain", "11 × RTX 4080, Vast (12 asked)", "mont32", 139.646, 26544, 2.816927e13, 0.053, 3.15, 5.826, "run1"),
        row("R1", "170017-4d5868", 52, "rotate", "15 × RTX 5080, Vast (14 asked)", "mont32", 26.113, 1056, 7.854873e12, 0.300, 0.878, 2.266, "R1"),
        row("run 3", "172815-265d20", 52, "rotate", "21 × RTX 5080: 16 Vast, 5 Salad (30 asked, held at 20)", "mont32", 21.3435, 1059, 1.017961e13, 0.622, 1.138, 2.974, "run3"),
        row("scale", "180908-dacfb4", 52, "rotate", "32 × RTX 5080, Salad", "eo", 15.7885, 1042, 6.528400e12, 1.0, 0.730, 3.291, "scale"),
        row("P1", "175959-dcc264", 56, "rotate", "21 × RTX 5080: 16 Vast, 5 Salad (26 asked, held at 20)", "eo", 312.553, 1026, 2.131154e14, 0.040, 1.489, 24.55, "P1-D56"),
    ]
    return T("p1runs", "Phase-1 runs to the goal of 1,024 solved groups (3,072–5,120 keys each). Goal clock; fleets as rented over the run. "
             "E[<var>W</var><sub>all</sub>] is 2<sup>43.02</sup> tries at <var>D</var> = 52 and 2<sup>47.02</sup> at <var>D</var> = 56.",
             [("Run", "", "nw"), ("Id", "20261221-", "id"), ("<var>D</var>", "", "r"), ("Mode", "", ""), ("Fleet", "", ""), ("Kernel", "", ""),
              ("Time to goal", "min, measured", "r"), ("Messages per solution", "derived", "r"), ("Tries searched", "2<sup><var>x</var></sup>", "r"),
              ("of which estimated", "", "r"), ("Tries / E[<var>W</var><sub>all</sub>]", "derived", "r"), ("Accounted", "$, assumed", "r")], rows,
             "The scale run's tries are wholly estimated (no task finished before the goal), so its ratio is an estimate. Sources: RS; P1R; SPEND; the scale run's message count is the audit's (SYN errata).")


def p1_rates_table():
    rows = [
        ["RTX 4080", "Vast", "mont32", "run 1", "30 tasks, 10 machines", R(0.384, "g2p", "m", "MID §1"), R("0.18–0.38", "raw", "m", "MID §1 ($0.182-0.382)"), R(0.18, "c40", "d", "MID §1")],
        ["RTX 5080", "Vast", "mont32", "run 5", "12 tasks, 11 machines", R(0.499, "g2p", "m", "MID §1"), R("0.18–0.30", "raw", "m", "MID §1 ($0.182-0.302)"), R(0.15, "c40", "d", "MID §1")],
        ["RTX 5080", "Vast", "eo", "P1", "15 machines", R(0.567, "g2p", "m", "FP §2") + " (" + R(0.557, "g2p", "m", "FP §2") + " to " + R(0.628, "g2p", "m", "FP §2") + ")",
         R(0.248, "f3", "m", "FP §2"), R(0.119, "c40", "d", "FP §2")],
        ["RTX 5080", "Salad", "eo", "P1", "5 machines", R(0.608, "g2p", "m", "FP §2") + " (" + R(0.566, "g2p", "m", "FP §2") + " to " + R(0.643, "g2p", "m", "FP §2") + ")",
         R(0.15, "f2", "a", "FP §2"), R(0.069, "c40", "a", "FP §2")],
    ]
    return T("p1rates", "Phase 1: in-task rate per card (median over machines of each machine's median task; interval is a 95% bootstrap over machines where given) and in-task cost.",
             [("Card", "", "nw"), ("Provider", "", ""), ("Kernel", "", ""), ("Run", "", "nw"), ("<var>n</var>", "", ""),
              ("Rate", "2<sup><var>x</var></sup> tries/s, measured", "r"), ("Price", "$/h", "r"), ("In-task cost", "$ per 2<sup>40</sup> tries, derived", "r")], rows,
             "The first report's table gave the Vast RTX 5080 on eo as 0.63 × 10<sup>9</sup> tries/s from one box of a tiny run; the fleet median is used here (Appendix B).")


def defects_table():
    rows = [
        ["Live passes waited behind the loop's tick work", "Run 0: messages delayed up to 35 s; 7.4% of that run", "Pass moved to its own thread (found by review first)"],
        ["Salad boot never worked on a bare CUDA image (no curl, wget or python3)", "A Salad check run sat “booting” for 18.6 min; Salad absent from runs 1 and 5", "Boot command installs a fetcher only when none works"],
        ["A fixed fleet was capped at the optimiser's default of 20 machines", "Run 3 (30 asked) and P1 (26 asked) held at 20", "Cap is now the larger of the two settings"],
        ["Salad offered 4 machines per search", "Scale run: 14.5 min to rent 32", "A search offers half the availability estimate, up to 32"],
        ["A goal reached mid-tick was applied a tick late", "Found in re-review", "Applied by the same tick"],
        ["<code class=\"k\">shoup</code> hung on a vote over exited threads; then spilled registers on one architecture", "Two probes never finished; then correct but 16 times too slow", "Both fixed before use"],
        ["The probe's forced switch could not fire on cards with more than about 96 SMs", "RTX 4090 and 5090 probes exited before their GPU-against-CPU list check", "Probe fixed; cards re-probed"],
        ["The provider SDK's listing crashed on a stopped rental", "Blinded the reconcile pass while any stopped bid rental existed (found by review)", "Paged listing everywhere"],
        ["A restarted worker re-numbered its messages and the loop dropped them", "58 matches lost on open groups in four <var>D</var> = 56 runs; about 3% of D5's work redone", "Message identity now includes a content digest (§5.6)"],
        ["Salad RTX 3090 boxes unstable", "All three probe boxes had 3–10× slow spells; one lost its GPU", "None (operational); the optimiser replaces slow boxes"],
    ]
    return T("defects", "Defects found by running on real machines, phases 1 and 2.",
             [("Defect", "", ""), ("How it showed", "", ""), ("Resolution", "", "")], rows, "Source: FB §4; P2R.")


# ---------------------------------------------------------------- phase 2
def hwprobe_table():
    d = [("RTX 5080", "Salad", "sm_120", 84, 0.1500, 0.749, 60), ("RTX 3090", "Salad", "sm_86", 82, 0.0900, 0.402, 60),
         ("RTX 5090", "Salad", "sm_120", 170, 0.2500, 1.019, 120), ("RTX 4070 Ti", "Vast", "sm_89", 60, 0.1367, 0.444, 480),
         ("RTX 5090", "Vast", "sm_120", 170, 0.4579, 1.409, 120), ("RTX 3080", "Vast", "sm_86", 68, 0.1017, 0.307, 60),
         ("RTX 4090", "Vast", "sm_89", 128, 0.3550, 0.948, 120), ("RTX 3090", "Vast", "sm_86", 82, 0.1500, 0.391, 540),
         ("RTX 5060 Ti", "Vast", "sm_120", 36, 0.1017, 0.261, 60), ("RTX 4070 Ti Super", "Vast", "sm_89", 66, 0.1683, 0.419, 60),
         ("RTX 5070 Ti", "Vast", "sm_120", 70, 0.1550, 0.293, 180)]
    rows = []
    for card, v, arch, sm, dph, rate, boot in d:
        cost = dph / (rate * 1e9 * 3600) * 2**40
        rows.append([card, v, arch, R(sm, "n", "m", "HWP §2"), R(dph, "f3", "a" if v == "Salad" else "m", "HWP §3"),
                     R(rate, "g2p", "m", "HWP §3 (eo, full step)"),
                     R(round(cost, 4), "f3", "a" if v == "Salad" else "d", "HWP §3: $/h ÷ (rate × 3,600 s) × 2^40"),
                     R(boot, "n", "m", "HWP §3 (60 s granularity)")])
    return T("hwprobe", "Hardware probes of 21 December, <code class=\"k\">eo</code> kernel, full step at <var>D</var> = 52, one host per row, best value first. "
             "Probe rates overstate sustained in-task rates (see text).",
             [("Card", "", "nw"), ("Provider", "", ""), ("Arch.", "", ""), ("SMs", "", "r"), ("Price", "$/h", "r"),
              ("Probe rate", "2<sup><var>x</var></sup> tries/s, measured", "r"), ("Probe cost", "$ per 2<sup>40</sup> tries, derived", "r"), ("Boot", "s", "r")], rows,
             "The RTX 5070 Ti host ran at about half the model's rate on two probes of the same machine and should be read as unmeasured on a healthy host. Salad had no stock of the RTX 4090, 4070 Ti or 4070 Ti Super at batch priority during the probes; 2 of 8 Salad launches were never placed. Probes cost $1.12. Source: HWP.")


def kernel_table():
    S = "FP §3"
    def g(v, lo=None, hi=None):
        s = ("+" if v > 0 else "") + R(v, "f1", "d", S) + "%"
        if lo is not None:
            s += " (" + R(lo, "f1", "d", S) + " to " + R(hi, "f1", "d", S) + ")"
        return s
    rows = [
        ("grp", [("<code class=\"k\">eo</code> against <code class=\"k\">mont32</code>", 3)]),
        ["RTX 3090", g(42.8, 42.4, 44.5), "7 / 6"], ["RTX 4080", g(42.3), "3 / 2"], ["RTX 4090", g(43.0), "4 / 3"],
        ["RTX 5080", g(30.1, 27.0, 30.4), "9 / 6"], ["RTX 5090", g(30.1, 25.5, 30.4), "3 / 3"],
        ("grp", [("<code class=\"k\">shoup</code> against <code class=\"k\">eo</code>", 3)]),
        ["RTX 5080", g(15.8, 15.3, 15.8), "3 / 2"], ["RTX 4080", g(22.7), "2 / 1"], ["RTX 4090", g(22.5, 21.8, 25.4), "3 / 3"],
        ["RTX 5090", g(12.9), "1 / 1"], ["RTX 3090", g(-17.9, -21.0, -15.6), "5 / 4"],
        ("grp", [("<code class=\"k\">shoup</code>, lookup schedule against the plain lookup", 3)]),
        ["RTX 3090, pipe", g(37, 33, 39), "3 boxes"], ["RTX 4090, pipe", g(9.1, 7.8, 10.5), "2 boxes"], ["RTX 5080, pipe", g(4.4), "1 box"],
        ["RTX 3090, pipe + csb + fence", g(75.7) + "; " + g(48.3) + " over eo with the plain lookup", "1 box"],
        ["RTX 4090, pipe + fence", g(16.6), "1 box"],
    ]
    return T("kernel", "Kernel gains as paired ratios on the same box: median over probes, range over probes in brackets. Derived from measured probe rates.",
             [("Card", "", ""), ("Gain", "", ""), ("Probes / boxes", "", "")], rows,
             "Back-to-back repeats on one box agree to 0.04–0.9%; one box changed speed by 17% between repeats, so a single-box gain of a few percent can be drift. Source: FP §3.")


def p2_runs_table():
    d = [("P1", "175959-dcc264", 56, "21 × RTX 5080 (Vast, Salad); eo", 312.553, 21, 1, 19.9, 2.131154e14, 0.040, 1.489, 11.3642, 23.50, 24.55, 0.110252, "P1-D56"),
         ("D1", "195857-f9f1d7", 52, "40 × RTX 5080: Salad batch, Vast bids and unverified hosts; eo", 9.15015, 41, 5, 39.5, 7.184733e12, 1.0, 0.803, 13.0867, 1.17, 3.977, 0.16239, "D1"),
         ("D2", "203415-f5e513", 56, "48 × RTX 5080: Salad batch, Vast bids; shoup", 78.028, 56, 4, 47.9, 1.406287e14, 0.265, 0.983, 30.0381, 10.73, 14.311, 0.0763271, "D2"),
         ("D3", "203500-3967d2", 52, "16 × RTX 5090, Vast bids only; shoup", 11.1889, 21, 8, 15.8, 7.014324e12, 1.0, 0.784, 10.4484, 1.27, 2.548, 0.181696, "D3"),
         ("D4", "231839-20e3bf", 56, "optimiser, ≤ 48 Salad: 34 × RTX 3090, 30 × 5080, 18 × 5090; shoup, eo on the 3090", 150.705, 83, 1, 47.5, 2.290715e14, 0.174, 1.601, 25.3334, 16.42, 22.74, 0.0716908, "D4"),
         ("D5", "015309-78a1a8", 56, "as D4: 31 × RTX 3090, 47 × 5080; lookup kernel", 148.272, 78, 1, 47.2, 2.420929e14, 0.205, 1.692, 27.2127, 14.49, 19.58, 0.0598645, "D5")]
    rows = []
    for n, rid, D, fleet, goal, rent, dead, mean, tries, est, ew, agg, musd, ausd, per, key in d:
        k = "e" if est >= 0.99 else "m"
        rows.append([n, rid, str(D), fleet, R(goal, "f1", "m", f"RS {key} goal_clock_min"),
                     R(rent, "n", "m", f"RS {key} machines_rented") + " (" + R(dead, "n", "m", f"RS {key} dead_launches") + ")",
                     R(mean, "f1", "m", f"FP §1 ({key})"),
                     R(tries, "e2p", "e" if est >= 0.99 else "m", f"RS {key} tries_searched_mid"), R(est, "pct", "e", f"RS {key} tries_estimated_share"),
                     R(ew, "f2", "e" if est >= 0.99 else "d", f"RS {key} tries_over_EW"), R(agg, "g2p", "d", f"RS {key} agg_rate_G_per_s_goal_clock"),
                     R(musd, "usd", "a", f"FP §1 ({key}); RS machine_usd"), R(ausd, "usd", "a", f"FP §1 ({key}); RS accounted_usd"),
                     R(per, "c40", "a", f"RS {key} usd_machine_per_1e12_searched")])
    return T("p2runs", "End-to-end runs of phase 2, with P1 for comparison. Goal clock. All ran rotate mode on 1,024 groups of 3,072–5,120 keys and reached the goal.",
             [("Run", "", ""), ("Id", "2026122x-", "id"), ("<var>D</var>", "", "r"), ("Fleet and kernel", "", ""), ("Time to goal", "min, measured", "r"),
              ("Rented (dead launches)", "measured", "r"), ("Mean rented", "", "r"), ("Tries searched", "2<sup><var>x</var></sup>", "r"),
              ("of which estimated", "", "r"), ("Tries / E[<var>W</var><sub>all</sub>]", "derived", "r"),
              ("Aggregate rate", "2<sup><var>x</var></sup> tries/s, derived", "r"), ("Machine $", "assumed", "r"), ("Accounted $", "assumed", "r"),
              ("Machine $ per 2<sup>40</sup> tries", "", "r")], rows,
             "D5 started on 22 December; the others on 21 December. D1 and D3 ended before any task finished: their tries and ratios are estimates. "
             "The Tries / E[<var>W</var><sub>all</sub>] column is the performance analysis's; the statistics analysis, calibrating the estimated part per run, gives 1.44, 1.01, 1.56 and 1.53 for P1, D2, D4 and D5 (§6.1, Appendix B). Source: RS; FP §1.")


def decomp_table():
    S = "FP §4"
    d = [("Run time, total", 4.01, 0.52, 1.02, "sum"),
         ("Tries needed (luck, and any lost work)", 1.52, 0.61, 0.95, ""),
         ("Machines rented, time-averaged", 2.41, 0.99, 0.99, ""),
         ("Share of rented time searching", 0.92, 1.03, 0.98, ""),
         ("Per-card rate at fixed mix (kernel, hosts)", 1.19, 1.01, 1.21, ""),
         ("Card and provider mix of searching time", 1.01, 0.82, 0.92, ""),
         ("Machine $, total", 2.19, 0.65, 1.13, "sum"),
         ("Tries needed", 1.52, 0.61, 0.95, ""), ("Price, $/h", 1.36, 1.23, 1.11, ""),
         ("Per-card rate", 1.20, 0.83, 1.11, ""), ("Searched share of billed time", 0.89, 1.05, 0.97, "")]
    rows = [(c, [n] + [R(v, "f2", "d", S) for v in (a, b, e)]) for n, a, b, e, c in d]
    return T("decomp", "Why one run was faster or cheaper than another: each cell is the ratio earlier run / later run, and the factors under a total multiply to it. Above 1 means the later run was faster (or cheaper). Derived.",
             [("Factor", "", ""), ("P1 → D2", "", "r"), ("D2 → D4", "", "r"), ("D4 → D5", "", "r")], rows, "Source: FP §4.")


def machine_time_table():
    S = "FP §1"
    d = [("P1", 104.1, 96.5, 1.1, 2.1, 0.0, 0.3, 4), ("D2", 64.6, 85.7, 6.4, 3.8, 0.5, 3.6, 25),
         ("D4", 121.3, 89.9, 3.3, 3.7, 1.4, 1.7, 28), ("D5", 118.9, 87.5, 4.2, 4.2, 2.2, 1.9, 26)]
    rows = [[n, R(h, "f1", "m", S)] + [R(v, "f1", "m", S) for v in vs[:-1]] + [R(vs[-1], "n", "a", S)] for n, h, *vs in d]
    return T("mtime", "Where the rented machine time went in the four <var>D</var> = 56 runs (percent of billed machine-hours), and the assumed tails' share of accounted cost.",
             [("Run", "", ""), ("Machine-hours", "measured", "r"), ("Searching before the goal", "%", "r"), ("Boot, incl. dead launches", "%", "r"),
              ("Idle or start-up", "%", "r"), ("Restart or unaccounted", "%", "r"), ("After the goal", "%", "r"), ("Tail share of accounted $", "%, assumed", "r")], rows, "Source: FP §1.")


def card_cost_table():
    S = "FP §2"
    d = [("RTX 3090", "Salad", "shoup + pipe, csb, fence", "D5", "28 / 31", 0.557, 0.547, 0.566, 0.09, 0.046, 0.045, 0.047, 0.051, 0.066, 2.0),
         ("RTX 5080", "Salad", "shoup + pipe", "D5", "32 / 47", 0.735, 0.724, 0.756, 0.15, 0.057, 0.056, 0.058, 0.066, 0.091, 1.3),
         ("RTX 5090", "Salad", "shoup", "D4", "14 / 18", 1.202, 1.139, 1.327, 0.25, 0.057, 0.053, 0.060, 0.072, 0.109, 1.0),
         ("RTX 5080", "Salad", "shoup", "D4", "24 / 30", 0.705, 0.688, 0.730, 0.15, 0.058, 0.056, 0.060, 0.064, 0.087, 1.3),
         ("RTX 5080", "Salad", "shoup", "D2", "37 / 38", 0.709, 0.683, 0.725, 0.15, 0.059, 0.058, 0.060, 0.067, 0.094, 1.3),
         ("RTX 5080", "Salad", "eo", "P1", "5 / 5", 0.608, 0.566, 0.643, 0.15, 0.069, 0.066, 0.072, 0.071, 0.078, 5.2),
         ("RTX 3090", "Salad", "eo", "D4", "32 / 34", 0.328, 0.319, 0.348, 0.09, 0.076, 0.073, 0.078, 0.081, 0.105, 1.8),
         ("RTX 5080", "Vast", "shoup", "D2", "11 / 18", 0.707, 0.702, 0.723, 0.223, 0.085, 0.078, 0.091, 0.107, 0.127, 1.2),
         ("RTX 5080", "Vast", "eo", "P1", "15 / 16", 0.567, 0.557, 0.628, 0.248, 0.119, 0.111, 0.127, 0.124, 0.128, 5.2)]
    rows = []
    for card, v, k, run, n, r, rl, rh, dph, it, il, ih, ar, tl, life in d:
        kd = "a" if v == "Salad" else "d"
        rows.append([card, v, k, run, n, R(r, "g2p", "m", S) + " (" + R(rl, "g2p", "m", S) + " to " + R(rh, "g2p", "m", S) + ")",
                     R(dph, "f3" if v == "Vast" else "f2", "a" if v == "Salad" else "m", S),
                     R(it, "c40", kd, S) + " (" + R(il, "c40", kd, S) + " to " + R(ih, "c40", kd, S) + ")",
                     R(ar, "c40", kd, S), R(tl, "c40", "a", S), R(life, "f1", "m", S)])
    return T("cardcost", "Rate and cost per try by card, provider and kernel in the <var>D</var> = 56 runs of phases 1 and 2. Intervals are 95% bootstrap over machines. Cost in dollars per 2<sup>40</sup> tries, converted from the audit's dollars per 10<sup>12</sup>.",
             [("Card", "", "nw"), ("Provider", "", ""), ("Kernel", "", ""), ("Run", "", ""), ("Machines with a rate / rented", "", "r"),
              ("In-task rate", "2<sup><var>x</var></sup> tries/s, measured", "r"), ("Price", "$/h", "r"), ("In-task", "", "r"), ("All rented time", "no tail", "r"),
              ("With tail", "1,860 s Salad, 600 s Vast; assumed", "r"), ("Median life", "h", "r")], rows,
             "Every Salad cost is assumed (list price). Vast prices are the median billed price. Source: FP §2.")


def detect12_table():
    S = "FS §1"
    d = [("P1", "RTX 5080", "eo, plain lookup", 1025, 1070.7, 0.957, 0.900, 1.018), ("D2", "RTX 5080", "shoup, plain", 951, 919.9, 1.034, 0.969, 1.102),
         ("D4", "RTX 3090", "eo, plain", 442, 456.5, 0.968, 0.880, 1.063), ("D4", "RTX 5080", "shoup, plain", 345, 347.2, 0.994, 0.892, 1.104),
         ("D4", "RTX 5090", "shoup, plain", 132, 135.6, 0.973, 0.814, 1.154), ("D5", "RTX 3090", "shoup, pipe + csb + fence", 460, 468.8, 0.981, 0.894, 1.075),
         ("D5", "RTX 5080", "shoup, pipe", 410, 443.8, 0.924, 0.837, 1.018)]
    rows = [[a, b, c, R(o, "n", "m", S), R(e, "f1", "d", S), R(r, "f3", "d", S) + " (" + R(lo, "f3", "d", S) + " to " + R(hi, "f3", "d", S) + ")"]
            for a, b, c, o, e, r, lo, hi in d]
    rows.append(("sum", ["All", "", "", R(3765, "n", "m", "FS (Answers first)"), R(3842, "n", "d", "FS (Answers first)"),
                         R(0.980, "f3", "d", "FS (Answers first)") + " (" + R(0.949, "f3", "d", "FS (Answers first)") + " to " + R(1.012, "f3", "d", "FS (Answers first)") + ")"]))
    return T("detect12", "Match lines recorded by verified tasks against the number expected from their measured tries, <var>D</var> = 56 runs of phases 1 and 2. Interval: exact Poisson, 95%.",
             [("Run", "", ""), ("Card", "", "nw"), ("Kernel and lookup", "", ""), ("Observed", "measured", "r"), ("Expected", "derived", "r"), ("Ratio", "", "r")], rows, "Source: FS §1.")


def d64_p2_table():
    S = "FP §5"
    d = [("Salad RTX 3090, lookup kernel", 0.045, 1965, 1880, 2090, 3116, "16.6 days on 48 slots (12.7 to 22.3)"),
         ("Salad RTX 5080, shoup + pipe", 0.057, 2223, 2149, 2300, 3524, "12.5 days on 48 slots (9.5 to 16.8)"),
         ("Salad RTX 5090, shoup", 0.058, 2534, 2280, 2971, 4017, "7.9 days on 48 slots (6.1 to 10.7)"),
         ("Vast RTX 5080, shoup", 0.088, 3594, 3409, 4073, 5698, "13.5 days on 48 slots (10.3 to 18.1)")]
    rows = [[n, R(c, "c40", "a" if "Salad" in n else "d", S), R(m, "usd0", "p", S) + " (" + R(lo, "usd0", "p", S) + " to " + R(hi, "usd0", "p", S) + ")",
             R(q, "usd0", "p", S), dur] for n, c, m, lo, hi, q, dur in d]
    rows.append(["50 Salad RTX 3090 + 200 Salad RTX 5080 (needs a quota raise)", "–", R(2182, "usd0", "p", S), R(3460, "usd0", "p", S), "2.5 days on 250 slots (1.9 to 3.4)"])
    return T("d64p2", "The projection at the end of phase 2 for solving all 1,024 groups of 3,072–5,120 keys at <var>D</var> = 64, with boot, churn and one assumed tail per rental. Projected; superseded by Table §T:proj§.",
             [("Fleet", "", ""), ("In-task cost", "$ per 2<sup>40</sup> tries", "r"), ("Machine $ at the mean tries", "interval: rate and churn", "r"),
              ("At the 99th percentile of tries", "$", "r"), ("Duration", "5th to 95th percentile of tries", "")], rows,
             "Durations transcribed as given. Source: FP §5.")


# ---------------------------------------------------------------- phase 3
def endings_table():
    S = "FS §3"
    d = [("P1", 217.7, 167, 291, 312.6, 97.3, 1.44, 4), ("D2", 77.8, 61, 103, 78.0, 58.8, 1.01, 26),
         ("D4", 107.5, 88, 136, 150.7, 98.8, 1.56, 18), ("D5", 101.4, 80, 133, 148.3, 98.6, 1.53, 20)]
    rows = [[n, R(e, "f1", "d", S), R(lo, "n", "d", S) + " to " + R(hi, "n", "d", S), R(o, "f1", "m", S), R(p, "f1", "d", S),
             R(w, "f2", "d", "FS §2; SYN Excess tries"), R(est, "n", "e", "FS (Clocks)")] for n, e, lo, hi, o, p, w, est in d]
    CHART["wew_old"] = [{"name": n, "v": w, "pct": p} for n, e, lo, hi, o, p, w, est in d]
    return T("endings", "The four early <var>D</var> = 56 runs against the law. Each run was simulated 50,000 times with its own reconstructed fleet, ramp included (derived); the last column is the share of its tries that had to be estimated.",
             [("Run", "", ""), ("Expected time to goal", "min", "r"), ("5th to 95th percentile", "min", "r"), ("Observed", "min, measured", "r"),
              ("Percentile of observed", "", "r"), ("Tries used / mean need", "calibrated", "r"), ("Tries estimated", "%", "r")], rows,
             "Combined probability of the four tries ratios under the law: 8.6 × 10<sup>−4</sup> (statistics analysis, calibrated); 2.6 to 3 × 10<sup>−4</sup> uncalibrated (performance analysis). Source: FS §2–3; SYN.")


def e_plan_table():
    d = [("E1", "145947-e21b88", "Salad batch, optimiser, RTX 5080 / 3090 / 5090 / 4090, at most 48 (D5's setup)", 2, 4192516, 28, "14:59"),
         ("E2", "145839-a37830", "Vast only, 48 × RTX 5080 fixed, bids and unverified hosts", 3, 4156118, 30, "14:58"),
         ("E3", "163515-8c744e", "as E1", 4, 4211940, 28, "16:35"), ("E4", "175056-cbb33b", "as E1; to run only if within the cap", 5, 4194694, 28, "17:50")]
    rows = [[n, rid, fl, str(seed), R(K, "n", "m", "I2A Runs"), R(b, "usd0", "m", "I2P"), t] for n, rid, fl, seed, K, b, t in d]
    return T("eplan", "Phase 3 runs: <var>D</var> = 56, rotate mode, 1,024 groups of 3,072–5,120 keys, tasks of 2<sup>40</sup> tries, a stat line every epoch.",
             [("Run", "", ""), ("Id", "20261222-", "id"), ("Fleet", "", ""), ("Key seed", "", "r"), ("<var>K</var>", "keys", "r"), ("Budget", "", "r"), ("Launched", "UTC", "r")], rows,
             "Source: I2P; I2L; I2A.")


def rules_table():
    rows = [
        ["1 Detection", "Σ matches / (Σ tries × <var>K</var> / 2<sup>56</sup>) per bin of open groups (&gt; 200, 51–200, 11–50, 3–10, 1–2, and ≤ 50 pooled), exact Poisson interval", "1",
         "Interval below 1 with ≤ 50 groups open: a card-side detection problem; investigate kernel or lookup before <var>D</var> = 64"],
        ["2 Mask", "Matches a task filtered as “already solved” whose group was in fact open more than 5 s before the line's time", "0",
         "Any case: the worker's solved mask is wrong; fix before <var>D</var> = 64"],
        ["3 Delivery", "Per attempt incarnation, match lines written against match messages delivered", "equal",
         "Any loss: fix the worker or outbox path before <var>D</var> = 64"],
        ["4 Run level", "<var>W</var><sub>all</sub>/E[<var>W</var><sub>all</sub>] from measured tries and its percentile by (5); solution rate with ≤ 50 open relative to the bulk", "unremarkable",
         "Measures 1–3 clean but ratio high again: the accounting or the exposure definition is suspect"],
        ("sum", [("Measures 1–3 clean and run level unremarkable: chance plus selection, no defect; plan <var>D</var> = 64 at 1.0 × E[<var>W</var>] with the model's spread", 4)]),
    ]
    return T("rules", "Pre-registered measures and decision rules of phase 3.",
             [("Measure", "", "nw"), ("Definition", "", ""), ("Expected", "", ""), ("If not: meaning", "", "")], rows, "Source: I2P; I2O (fixed 22 December before any E-run data).")


def e_results_table():
    d = [("E1", 47.1, 1.055, 69, 90.5, 14.50, 1.017, 0.9904, 1.045, 1.106, 0.8208, 1.458),
         ("E2", 46.8, 0.835, 17, 72.0, 26.16, 1.015, 0.9814, 1.049, 1.07, 0.7945, 1.411),
         ("E3", 46.6, 0.771, 6, 72.7, 11.76, 1.012, 0.9771, 1.048, 1.30, 0.9649, 1.714),
         ("E4", 46.7, 0.807, 11, 74.0, 11.65, 1.019, 0.9847, 1.055, 1.787, 1.327, 2.357)]
    rows = []
    for n, w, r, p, mn, usd, dr, dl, dh, er, el, eh in d:
        rows.append([n, R(w, "p21", "m", "I2V"), R(r, "f3", "d", "I2V"), R(p, "n", "d", "I2V"), R(mn, "f1", "m", "I2V"), R(usd, "usd", "a", "I2L"),
                     R(dr, "f3", "d", "I2A §1") + " (" + R(dl, "f3", "d", "I2A §1") + " to " + R(dh, "f3", "d", "I2A §1") + ")",
                     R(er, "f2", "d", "I2A §4") + " (" + R(el, "f2", "d", "I2A §4") + " to " + R(eh, "f2", "d", "I2A §4") + ")"])
    rows.append(("sum", ["Pooled", "", "", "", "", R(64.07, "usd", "a", "I2L"),
                         R(1.016, "f3", "d", "I2A §1") + " (" + R(1.000, "f3", "d", "I2A §1") + " to " + R(1.032, "f3", "d", "I2A §1") + ")",
                         R(1.263, "f2", "d", "I2A §4") + " (" + R(1.094, "f2", "d", "I2A §4") + " to " + R(1.451, "f2", "d", "I2A §4") + ")"]))
    CHART["wew_new"] = [{"name": n, "v": r, "pct": p} for n, w, r, p, *_ in d]
    return T("eresults", "Phase 3 results. <var>W</var><sub>all</sub> from measured tries; E[<var>W</var><sub>all</sub>] = 2<sup>47.0</sup> for each run's own group sizes. Minutes and dollars are the lab's run clock and accounted spend.",
             [("Run", "", ""), ("<var>W</var><sub>all</sub>", "2<sup><var>x</var></sup>, measured", "r"), ("<var>W</var><sub>all</sub> / E[<var>W</var><sub>all</sub>]", "derived", "r"),
              ("Percentile", "eq. (5)", "r"), ("Minutes", "measured", "r"), ("Accounted", "$, assumed", "r"),
              ("Detection, ≤ 50 groups open", "ratio, exact Poisson 95%", "r"), ("End-phase rate / bulk rate", "exploratory", "r")], rows,
             "Model 95% range of <var>W</var><sub>all</sub>/E[<var>W</var><sub>all</sub>]: 0.735 to 1.447. Sources: I2V; I2A §1, §4; I2L.")


# ---------------------------------------------------------------- phase 4
def blocks_table():
    def n_in(b, smoke=False):
        return sum(1 for r in RUNS if r["block"] == b and (r["smoke"] == smoke))
    rows = [
        ["Smoke", "Does the orchestration work end to end? (also block 2's Salad RTX 5080, <var>D</var> = 52 entry)", "RTX 5080, Salad, 3 machines; <var>K</var> ≈ 2<sup>22</sup>", "1", "52",
         "1,537 matches or 1,200 s", P("cost.smoke.ledger_delta", "usd")],
        ["3", "Table size and split", "<var>K</var> = 2<sup>18</sup> to 2<sup>26</sup> at <var>N</var> = 2<sup>10</sup> on RTX 5080 and 3090, 2<sup>22</sup> and 2<sup>24</sup> on RTX 5090; two further splits of 2<sup>22</sup>; Salad, 3 machines each",
         str(n_in("block3")), "52", "1,200 s", P("cost.block3.ledger_delta", "usd")],
        ["2", "Hardware and price", "RTX 3090, 4090, 5080, 5090 × Salad, Vast × <var>D</var> ∈ {52, 64}; 3 machines each; <var>K</var> ≈ 2<sup>22</sup> (3,072–5,120 keys)",
         str(n_in("block2")) + " + 2 cancelled", "52, 64", "1,537 matches or 1,200 s", P("cost.block2.ledger_delta", "usd")],
        ["4", "Machine count", "RTX 5080, <var>K</var> = 2<sup>22</sup>; 1, 4, 16, 64 and 165 machines asked; Salad, then Salad and Vast",
         str(n_in("block4")), "52", "1,500 s", P("cost.block4.ledger_delta", "usd")],
        ["5", "The law at <var>D</var> = 64", "RTX 5080, Salad and Vast, 165 machines asked; <var>K</var> = 2<sup>26</sup> by the pre-registered rule",
         str(n_in("block5")), "64", "1,537 matches (not before 3,600 s; cap 39,600 s)", P("cost.block5.ledger_delta", "usd")],
        ("sum", ["All", "", "", R(36, "n", "m", "L4 Cleanup"), "", "", P("cost.total_ledger", "usd")]),
    ]
    return T("blocks", "Blocks of the programme in the order run. Window: 2026-12-22 19:40 to 2026-12-23 00:32 UTC (" + P("cost.window_hours", "f1") + " h of the 16 allowed). Times are counted from a run's first stat line.",
             [("Block", "", ""), ("Question", "", ""), ("Setups", "", ""), ("Runs", "", "r"), ("<var>D</var>", "", ""), ("Stopping rule", "", ""), ("Accounted", "$, assumed", "r")], rows,
             "Worst-case budget before the window: $486 of $500 (blocks 2 to 5: $40, $35, $51, $360). Source: L4; programme facts.json, cost.*.")


def solved52_note():
    ex = [r for r in RUNS if r["D"] == 52 and not r["solved_lower_bound"]]
    lb = [r for r in RUNS if r["D"] == 52 and r["solved_lower_bound"]]
    # exclude saturated runs (expected band degenerate at N)
    live = [r for r in ex if r["solved_hi"] - r["solved_lo"] > 1.0]
    inside = [r for r in live if r["solved_lo"] <= r["solved_obs"] <= r["solved_hi"]]
    src = "A4 all/setups.csv solved_groups_observed, solved_groups_expected (card=run)"
    return ("<p>The <var>D</var> = 52 runs repeat the comparison. In " + R(len(lb), "n", "d", src) + " of the 26 the per-line list of matches hit its cap, so the solved count is only a lower bound, and "
            + R(len(ex) - len(live), "n", "d", src) + " others had solved every group. In the remaining " + R(len(live), "n", "d", src) + " runs the final solved count lay inside the ±1.96 sd band of (3) in "
            + ("every case" if len(inside) == len(live) else R(len(inside), "n", "d", src) + " cases") + " (derived by this report from the programme's per-run table; Table §T:regA4§ lists each run).</p>")


CARDS = [("3090", "RTX 3090"), ("4090", "RTX 4090"), ("5080", "RTX 5080"), ("5090", "RTX 5090")]


def b2_table():
    rows = []
    rate_rows, cost_rows = [], []
    for c, name in CARDS:
        for v in ("salad", "vast"):
            pre = f"hw.{c}.{v}"
            if c == "4090" and v == "salad":
                rows.append([name, "Salad", ("no supply: both runs cancelled, nothing rented, $0", 7)])
                continue
            dkind = "list" if v == "salad" else "billed"
            from build import P4
            d52, d64 = P4[f"{pre}.D52.dph"]["value"], P4[f"{pre}.D64.dph"]["value"]
            dph = P(f"{pre}.D52.dph", "f3") if abs(d52 - d64) < 5e-4 else P(f"{pre}.D52.dph", "f3") + ", " + P(f"{pre}.D64.dph", "f3")
            rows.append([name, v.capitalize(), dph + f" ({dkind})",
                         P(f"{pre}.D52.rate", "p2"), P(f"{pre}.D64.rate", "p2"),
                         P(f"{pre}.D52.usd_per_2p40_in_task", "f3"), P(f"{pre}.D64.usd_per_2p40_in_task", "f3"),
                         P(f"{pre}.mean.usd_per_2p40_in_task", "f3"),
                         P(f"{pre}.mean.usd_per_2p40_all_rented_tail.lo", "f3") + " to " + P(f"{pre}.mean.usd_per_2p40_all_rented_tail.hi", "f3")])
            lab = f"{name} · {v.capitalize()}"
            def tri(k):
                f = P4[k]
                return [f["value"], f["ci_lo"], f["ci_hi"]]
            rate_rows.append({"label": lab, "a": tri(f"{pre}.D52.rate"), "b": tri(f"{pre}.D64.rate")})
            cost_rows.append({"label": lab, "a": tri(f"{pre}.D52.usd_per_2p40_in_task"), "b": tri(f"{pre}.D64.usd_per_2p40_in_task")})
    CHART["rate"] = rate_rows
    CHART["cost"] = cost_rows
    return T("b2hw", "Block 2: each card on each provider, two replicate runs of three machines (<var>D</var> = 52 and <var>D</var> = 64). Rate is the median over a run's machines. "
             "Salad prices are its batch list price, assumed to be what Salad bills, so all Salad costs are assumed.",
             [("Card", "", "nw"), ("Provider", "", ""), ("Price", "$/h", "r"), ("Rate, <var>D</var> = 52 run", "2<sup><var>x</var></sup> tries/s", "r"), ("Rate, <var>D</var> = 64 run", "", "r"),
              ("In-task, <var>D</var> = 52 run", "$ per 2<sup>40</sup> tries", "r"), ("In-task, <var>D</var> = 64 run", "", "r"), ("In-task, mean", "", "r"),
              ("Rented + tail, the two runs", "assumed", "r")], rows,
             "Source: programme facts.json, keys hw.*; intervals for each run are in Figures §F:rate§ and §F:cost§.")


def b5_table():
    def trio(q, f, withci=True):
        out = []
        for v in ("salad", "vast", "all"):
            s = P(f"b5.{v}.{q}", f)
            if withci:
                s += " (" + P(f"b5.{v}.{q}.lo", f) + " to " + P(f"b5.{v}.{q}.hi", f) + ")"
            out.append(s)
        return out
    rows = [
        ["Machines rented", *trio("machines_rented", "n", False)],
        ["Machines that searched", *trio("machines_searching", "n", False)],
        ["Launch yield", P("b5.salad.launch_yield", "pct"), P("b5.vast.launch_yield", "pct"),
         R(135 / 175, "pct", "d", "F4 b5.all.machines_searching / b5.all.machines_rented")],
        ["Bid (interruptible) rentals", *trio("machines_bid", "n", False)],
        ["Tries", *trio("log2_tries", "p2", False)],
        ["Rate per machine, 2<sup><var>x</var></sup> tries/s", *trio("rate", "p2")],
        ["Price, $/h (median)", P("b5.salad.dph", "f3") + " (list, assumed)", P("b5.vast.dph", "f3") + " (" + P("b5.vast.dph.lo", "f3") + " to " + P("b5.vast.dph.hi", "f3") + ")", "–"],
        ["In-task, $ per 2<sup>40</sup> tries", *trio("usd_per_2p40_in_task", "f3")],
        ["All rented time, no tail", *trio("usd_per_2p40_all_rented", "f3")],
        ["All rented time + one tail", *trio("usd_per_2p40_all_rented_tail_k1", "f3")],
        ["Median machine life, min", *trio("life_min_median", "f0", False)],
        ["Matches observed", *trio("matches_observed", "n", False)],
        ["Observed / expected matches", *trio("match_ratio", "f3")],
    ]
    return T("b5prov", "Block 5 by provider: the same card (RTX 5080), the same table, the same " + P("b5.elapsed_min", "f0") + " minutes. Intervals are 95% bootstrap over machines (rates, costs) or exact Poisson (match ratio). "
             "Salad's column and the fleet's dollar figures are assumed (list price); tails are assumed for both.",
             [("Quantity", "", ""), ("Salad", "", "r"), ("Vast", "", "r"), ("Fleet", "", "r")], rows,
             "Source: programme facts.json, keys b5.salad.*, b5.vast.*, b5.all.*.")


def k_table():
    from build import P4
    rows = []
    series = {}
    spec = [("RTX 5080", "5080", [(18, 1024), (20, 1024), (22, 1024), (24, 1024), (26, 1024)]),
            ("RTX 3090", "3090", [(18, 1024), (20, 1024), (22, 1024), (24, 1024), (26, 1024)]),
            ("RTX 5090", "5090", [(22, 1024), (24, 1024)]),
            ("RTX 5080, other splits of 2<sup>22</sup>", "5080", [(22, 16384), (22, 64)])]
    for title, c, ks in spec:
        rows.append(("grp", [(title, 7)]))
        for k, N in ks:
            pre = f"k.{c}.K{k}.N{N}"
            M = 2**k // N
            rows.append([f"2<sup>{k}</sup>", f"2<sup>{int(math.log2(N))}</sup>", f"2<sup>{int(math.log2(M))}</sup>",
                         P(f"{pre}.rate", "p2") + " (" + P(f"{pre}.rate.lo", "p2") + " to " + P(f"{pre}.rate.hi", "p2") + ")",
                         P(f"{pre}.match_ratio", "f3") + " (" + P(f"{pre}.match_ratio.lo", "f3") + " to " + P(f"{pre}.match_ratio.hi", "f3") + "); " + P(f"{pre}.match_ratio.n", "n"),
                         P(f"{pre}.usd_per_2p40_in_task", "f3"),
                         R(math.log2(P4[f"{pre}.matches_per_usd_in_task_D52"]["value"]), "p2", "a", f"F4 [{pre}.matches_per_usd_in_task_D52], log2")])
            if N == 1024:
                f = P4[f"{pre}.rate"]
                series.setdefault(c, []).append([k, f["value"], f["ci_lo"], f["ci_hi"]])
    CHART["krate"] = series
    return T("kruns", "Block 3: rate, match ratio and yield against table size and split. Salad, <var>D</var> = 52, three machines and 1,200 s per run. Rate: median over machines, 95% bootstrap. Match ratio: exact Poisson 95%, then <var>n</var> matches. Costs assume Salad's list price.",
             [("<var>K</var>", "", ""), ("<var>N</var>", "", ""), ("<var>M</var>", "", ""), ("Rate", "2<sup><var>x</var></sup> tries/s, derived", "r"), ("Observed / expected matches; <var>n</var>", "derived", "r"),
              ("In-task", "$ per 2<sup>40</sup> tries", "r"), ("Expected matches per $", "at <var>D</var> = 52, 2<sup><var>x</var></sup>", "r")], rows,
             "Source: programme facts.json, keys k.*.")


def scaling_table():
    from build import P4
    spec = [("n1", "1", "b4.6dfe66.machines", "Salad"), ("n4", "4", "b4.ac29f4.machines", "Salad"), ("n16", "16", "b4.a71c6a.machines", "Salad"),
            ("n62", "64", "b4.c0e1d6.machines", "Salad + Vast"), ("n94", "165", "b4.61816f.machines", "Salad + Vast"), ("n115", "165 (block 5)", "b5.all.machines_rented", "Salad + Vast")]
    rows = []
    pts, ticks = [], []
    for key, asked, rk, prov in spec:
        pre = f"scale.{key}"
        eff_kind = P4[f"{pre}.efficiency"]["kind"]
        rows.append([asked, prov, P(rk, "n"), P(f"{pre}.machines_alive", "n"), P(f"{pre}.log2_aggregate", "p2"), P(f"{pre}.log2_per_machine", "p2"),
                     P(f"{pre}.efficiency", "f3") + (" (est.)" if eff_kind == "estimated" else ""),
                     P(f"{pre}.tick_s_p50_scheduled", "f1"), P(f"{pre}.tick_s_p95_scheduled", "f1"),
                     P(f"{pre}.up_s_p50", "f1"), P(f"{pre}.down_s_p50", "f1"), P(f"{pre}.pass_s_p50", "f1")])
        n = P4[f"{pre}.machines_alive"]["value"]
        pts.append([n, P4[f"{pre}.log2_aggregate"]["value"]])
        ticks.append([n, P4[f"{pre}.tick_s_p50_scheduled"]["value"], P4[f"{pre}.tick_s_p95_scheduled"]["value"]])
    CHART["scale"] = {"pts": pts, "ref": P4["scale.n1.log2_aggregate"]["value"]}
    CHART["tick"] = {"pts": ticks, "slope": P4["scale.tick_p50_slope"]["value"], "icpt": P4["scale.tick_p50_intercept"]["value"]}
    return T("scaling", "Fleet size: throughput, loop tick and live latency. RTX 5080; block 4 at <var>K</var> = 2<sup>22</sup>, <var>D</var> = 52, block 5 at <var>K</var> = 2<sup>26</sup>, <var>D</var> = 64. "
             "Machines alive is the median over steady minutes. Efficiency is the aggregate over <var>n</var> times the one-machine rate; the last three are estimated because no one-machine reference of the same setup exists.",
             [("Asked", "", "r"), ("Providers", "", "nw"), ("Rented", "measured", "r"), ("Alive", "median", "r"), ("Aggregate rate", "2<sup><var>x</var></sup> tries/s, derived", "r"),
              ("Per machine", "2<sup><var>x</var></sup> tries/s", "r"), ("Efficiency", "derived", "r"), ("Tick, median", "s, measured", "r"), ("Tick, 95th pct", "s", "r"),
              ("Line to referee", "median s", "r"), ("Publish to worker", "median s", "r"), ("Live pass", "median s", "r")], rows,
             "Source: programme facts.json, keys scale.*, b4.*.")


def proj_table():
    def c(q, f):
        out = []
        for M in ("M2p12", "M2p16"):
            s = P(f"proj.{M}.{q}", f)
            out.append(s + " (" + P(f"proj.{M}.{q}.lo", f) + " to " + P(f"proj.{M}.{q}.hi", f) + ")")
        return out
    rows = [
        ["Tries to solve all groups, 2<sup><var>x</var></sup>", *c("tries_all_solved", "p2")],
        ["Tries for 90% solved; for 99% solved", P("proj.M2p12.tries_90pct_solved", "p2") + "; " + P("proj.M2p12.tries_99pct_solved", "p2"),
         P("proj.M2p16.tries_90pct_solved", "p2") + "; " + P("proj.M2p16.tries_99pct_solved", "p2")],
        ["Card-hours, RTX 5080", *c("card_hours", "n")],
        ["Wall time at 135 cards, h", *c("wall_hours_135", "f1")],
        ["Cost, in-task", *c("usd_in_task", "usd0")],
        ["Cost, all rented time + tail", *c("usd_rented_tail", "usd0")],
        ["Salad only: in-task; with tail", P("proj.M2p12.usd_in_task_salad", "usd0") + "; " + P("proj.M2p12.usd_rented_tail_salad", "usd0"),
         P("proj.M2p16.usd_in_task_salad", "usd0") + "; " + P("proj.M2p16.usd_rented_tail_salad", "usd0")],
    ]
    from build import P4
    CHART["proj"] = {"obs": [[p["log2_tries"], p["obs"] / 1024.0] for p in PH4["solved_t"]],
                     "band": [[p["log2_tries"], p["lo"] / 1024.0, p["hi"] / 1024.0] for p in PH4["solved_t"]],
                     "end": P4["b5.log2_tries"]["value"],
                     "marks": [["90%", P4["proj.M2p16.tries_90pct_solved"]["value"]], ["99%", P4["proj.M2p16.tries_99pct_solved"]["value"]],
                               ["E[all]", P4["proj.M2p16.tries_all_solved"]["value"]]]}
    return T("proj", "Projected cost of solving all <var>N</var> = 2<sup>10</sup> equal groups at <var>D</var> = 64 on RTX 5080s at block 5's rate and unit costs. "
             "Intervals are the 2.5% to 97.5% spread of the random completion time, price held at its point value. Projected; dollar figures also rest on the assumed Salad price and tails.",
             [("Quantity", "", ""), ("<var>M</var> = 2<sup>12</sup> (<var>K</var> = 2<sup>22</sup>)", "", "r"), ("<var>M</var> = 2<sup>16</sup> (<var>K</var> = 2<sup>26</sup>)", "", "r")], rows,
             "Source: programme facts.json, keys proj.*.")


# ---------------------------------------------------------------- cost, decisions, registers
def cost_table():
    def sub(label, v, kind, src, f="usd"):
        return ["", label, "", R(v, f, kind, src)]
    rows = [
        ("grp", ["Phase 1", "", R(100, "usd0", "m", "L1"), R(42.50, "usd", "a", "P1R Spend; SYN Money")]),
        sub("first <var>D</var> = 56 run (P1)", 24.55, "a", "SPEND"), sub("run 1, chain mode", 5.826, "a", "SPEND"), sub("run 5, cancelled", 2.575, "a", "SPEND"),
        sub("other runs, probes and the watcher droplet", round(42.50 - 24.55 - 5.826 - 2.575, 2), "a", "OWN 42.50 − 24.55 − 5.83 − 2.58"),
        ("grp", ["Phase 2", "", R(100, "usd0", "m", "L1"), R(67.34, "usd", "a", "P2R Spend")]),
        sub("end-to-end runs D1 to D5", 63.16, "a", "P2R Spend"), sub("vendor validation runs", 1.55, "a", "P2R Spend"),
        sub("hardware probes", 1.12, "a", "P2R Spend"), sub("kernel probes, two rounds", 0.88 + 0.64, "a", "P2R Spend (0.88 + 0.64)"),
        ("grp", ["Phase 3", "", R(91, "usd0", "m", "I2P"), R(64.07, "usd", "a", "I2L")]),
        sub("E1; E2; E3; E4", "14.50; 26.16; 11.76; 11.65", "a", "I2L", "raw"),
        ("grp", ["Phase 4", "", P("cost.cap", "usd0"), P("cost.total_ledger", "usd")]),
        ["", "smoke", "", P("cost.smoke.ledger_delta", "usd")], ["", "block 3", "", P("cost.block3.ledger_delta", "usd")],
        ["", "block 2", "", P("cost.block2.ledger_delta", "usd")], ["", "block 4", "", P("cost.block4.ledger_delta", "usd")],
        ["", "block 5", "", P("cost.block5.ledger_delta", "usd")],
        ("sum", ["Campaign", "", total_caps(), total_spend()]),
    ]
    return T("cost", "Accounted spend by phase. Assumed throughout: billed or list price times time held, plus the lab's billing tail per machine.",
             [("Phase", "", "nw"), ("Item", "", ""), ("Cap", "", "r"), ("Accounted", "$", "r")], rows,
             "Phase 1 is $42.50 by the ledger and $42.58 by the lab's manifests; the ledger figure is used (Appendix B). The phase-2 items sum to $67.35 because of rounding in the source. Sources: SPEND; P2R; SYN; I2L; programme facts.json cost.*.")


def decisions_table():
    O, C = "Owner", "Coordinator"
    rows = [
        ["21 Dec", "Build live tasks and the benchmark; work independently; at most five agents; $100 hard cap", O, "L1 mandate"],
        ["21 Dec ~14:45", "RunPod has no RTX 4080: its part of run 0 uses an RTX 5080", C, "L1 R-L7"],
        ["21 Dec 15:51", "Start run 1 before the last review round returns (the open issue costs cents)", C, "L1 R-L11"],
        ["21 Dec ~16:30", "Replace the chain by a rotating value", O, "L1"],
        ["21 Dec ~16:45", "The value must never repeat; rotate mode is the proof of concept; cancel the chain <var>D</var> = 56 run", O, "L1"],
        ["21 Dec ~16:50", "Let run 1 finish as the chain baseline", C, "L1 R-L17"],
        ["21 Dec 18:00", "Start the <var>D</var> = 56 run without waiting for the fleet-cap fix", C, "L1 R-L20"],
        ["21 Dec ~18:15", "Second $100 budget for vendor support, kernels and hardware; existing three providers only", O, "L1; P2P"],
        ["21 Dec 18:30", "Twelve hours unattended; complete the plan with results, validations and conclusions", O, "L1"],
        ["21 Dec ~18:40", "Read the providers' terms before any large phase-2 run; publish no container image", C, "L1 R-L23, R-L24"],
        ["21 Dec ~18:55", "Wrote to Vast; workload reported approved; Vast may be used at any scale within budget", O, "L1"],
        ["21 Dec 23:18", "Run the optimiser on mixed Salad cards (D4); then repeat it on the lookup kernel (D5) and let D5 run to its goal", C, "L1 rulings"],
        ["22 Dec, early", "Fix the re-run defect at once, on the loop side", C, "L1 ruling"],
        ["22 Dec", "Merge the phase-1 and phase-2 branch (PR #28) after review", O, "HO"],
        ["22 Dec", "Investigate the slow endings (“do 1 and 2”); $43–91, hard cap $91", O, "I2P"],
        ["22 Dec, before 14:58", "Measures, computation and decision rules fixed before any data", C, "I2P; I2O"],
        ["22 Dec 19:07", "Verdict by the pre-registered rule: no defect; <var>D</var> = 64 planned at 1.0 × E[<var>W</var>]", "The rule", "I2V; L4"],
        ["22 Dec", "Programme goals: matches through time, hardware per dollar, <var>N</var> and <var>M</var>, linearity; both providers; $500; one 16 h window", O, "HO"],
        ["22 Dec", "Design: paired <var>D</var> = 52 and <var>D</var> = 64 runs per setup, one long <var>D</var> = 64 run (proposed; alternatives rejected on cost)", C + ", approved by owner", "HO; L4"],
        ["22 Dec", "Specification approved; build, then run the window without further input", O, "L4 mandate"],
        ["22 Dec, before 20:05", "Block 5's <var>K</var>: largest of 2<sup>22</sup>, 2<sup>24</sup>, 2<sup>26</sup> keeping ≥ 0.8 of the 2<sup>22</sup> rate; run order smoke, 3, 2, 4, 5", C, "L4 R-M16, R-M17"],
        ["22 Dec 20:32", "<var>K</var> = 2<sup>26</sup> (ratio 0.98)", "The rule", "L4"],
        ["22 Dec, during block 4", "Drop the exhaustive offline recomputation of listed matches from the programme", C, "L4 R-M18"],
        ["23 Dec 00:32", "Block 5 stops at 1,537 matches", "The stopping rule", "L4"],
        ["23 Dec", "One full report of the entire campaign", O, "L4"],
    ]
    return T("decisions", "Decisions, in order. Times UTC.", [("When", "", "nw"), ("Decision", "", ""), ("By", "", ""), ("Record", "", "")], rows,
             "Open with the owner at the end of the campaign: read Salad's Billing &amp; Usage for two named runs; ask Salad for a larger replica quota; a paid RunPod tier only if RunPod is wanted at scale; "
             "a neutral name for the benchmark before anything is published; and whether to run a full <var>D</var> = 64 solve (SYN; R4).")


def regA1_table():
    S = "SPEND"
    d = [
        ("grp", "Phase 1, 21 December"),
        ("run 0, Vast", "151043-bb854f", 40, "64 × 64", "chain", "1 × RTX 4080, Vast", "mont32", "10 × 2<sup>36</sup>", 1, 0.0900, "goal reached"),
        ("run 0, RunPod", "151055-198eb3", 40, "64 × 64", "chain", "1 × RTX 5080, RunPod", "mont32", "10 × 2<sup>36</sup>", 1, 0.1203, "goal reached"),
        ("run 0, Salad", "151107-47caae", 40, "64 × 64", "chain", "1 × RTX 4080, Salad batch", "", "", 1, 0.00, "cancelled: no stock"),
        ("run 0, Salad", "151731-93432e", 40, "64 × 64", "chain", "1 × RTX 4080, Salad low", "", "", 1, 0.00, "cancelled: account had no credits"),
        ("run 0, Salad", "154456-b52a9e", 40, "64 × 64", "chain", "1 × RTX 4080, Salad low", "", "", 1, 0.05, "cancelled: boot defect"),
        ("run 1", "155101-46f3a2", 52, "1,024 × 3,072–5,120", "chain", "12 × RTX 4080, Vast or RunPod; 11 rented", "mont32", "400 × 2<sup>38</sup>", 10, 5.826, "goal reached"),
        ("run 5", "160552-eccb63", 56, "1,024 × 3,072–5,120", "chain", "12 × RTX 5080, Vast or RunPod; 13 rented", "mont32", "700 × 2<sup>39</sup>", 35, 2.575, "cancelled by the owner at 226 groups"),
        ("Salad boot check", "162131-84dc16", 40, "64 × 64", "chain", "1 × RTX 4080, Salad low", "mont32", "", 1, 0.1202, "goal reached in 759 s"),
        ("R0", "165437-d1db66", 40, "64 × 64", "rotate", "1 × RTX 5080, Vast", "mont32", "", 1, 0.046, "goal reached"),
        ("R1", "170017-4d5868", 52, "1,024 × 3,072–5,120", "rotate", "14 × RTX 5080, Vast or RunPod; 15 rented", "mont32", "50 × 2<sup>39</sup>", 5, 2.266, "goal reached"),
        ("run 3", "172815-265d20", 52, "1,024 × 3,072–5,120", "rotate", "30 × RTX 5080, three providers; 21 rented", "mont32", "100 × 2<sup>39</sup>", 8, 2.974, "goal reached"),
        ("R0b", "175441-26824c", 40, "64 × 64", "rotate", "1 × RTX 5080, Vast", "eo", "", 1, 0.043, "goal reached"),
        ("P1", "175959-dcc264", 56, "1,024 × 3,072–5,120", "rotate", "26 × RTX 5080, three providers; 21 rented", "eo", "300 × 2<sup>40</sup>", 25, 24.55, "goal reached"),
        ("scale", "180908-dacfb4", 52, "1,024 × 3,072–5,120", "rotate", "32 × RTX 5080, Salad batch", "eo", "100 × 2<sup>39</sup>", 8, 3.291, "goal reached"),
        ("grp", "Phase 2, 21–22 December"),
        ("Vast bids A", "185833-fa0e9b", 40, "64 × 64", "rotate", "2 × RTX 4090, Vast bids", "–", "", 1, 0.2014, "goal reached; 2 of 4 bid machines stopped and replaced"),
        ("Vast bids B", "190040-253920", 40, "64 × 64", "rotate", "2 × RTX 5080, Vast bids", "–", "", 1, 0.0864, "goal reached"),
        ("Salad ramp", "190516-18c2fe", 40, "64 × 64", "rotate", "8 × RTX 5080, Salad batch", "–", "", 3.50, 0.673, "goal reached; all 8 rented in the first tick"),
        ("boot timeline", "190532-ad1870", 40, "64 × 64", "rotate", "1 × RTX 5080, Vast", "–", "", 1, 0.0493, "goal reached"),
        ("boot timeline", "190544-685efd", 40, "64 × 64", "rotate", "1 × RTX 5080, RunPod", "–", "", 1, 0.0682, "goal reached"),
        ("Vast bids C", "191117-59f11d", 40, "64 × 64", "rotate", "4 × RTX 4090, Vast bids", "–", "", 1, 0.1996, "goal reached"),
        ("Vast unverified", "192839-879555", 40, "64 × 64", "rotate", "4 × RTX 5080, Vast incl. unverified hosts", "–", "", 1, 0.1821, "goal reached"),
        ("Salad rent path", "194225-68a2cb", 40, "64 × 64", "rotate", "1 × RTX 5080, Salad batch", "–", "", 1, 0.0881, "goal reached"),
        ("D1", "195857-f9f1d7", 52, "1,024 × 3,072–5,120", "rotate", "40 × RTX 5080, Salad batch and Vast bids; 41 rented", "eo", "150 × 2<sup>39</sup>", 10, 3.977, "goal reached"),
        ("kernel, end to end", "200301-af7eff", 40, "64 × 64", "rotate", "1 × RTX 5080", "auto", "", 1, 0.0447, "goal reached"),
        ("D2", "203415-f5e513", 56, "1,024 × 3,072–5,120", "rotate", "48 × RTX 5080, Salad batch and Vast bids; 56 rented", "shoup", "400 × 2<sup>40</sup>", 25, 14.311, "goal reached"),
        ("D3", "203500-3967d2", 52, "1,024 × 3,072–5,120", "rotate", "16 × RTX 5090, Vast bids; 21 rented", "shoup", "100 × 2<sup>40</sup>", 5, 2.548, "goal reached"),
        ("D4", "231839-20e3bf", 56, "1,024 × 3,072–5,120", "rotate", "optimiser, ≤ 48 Salad batch, four card models; 83 rented", "shoup; eo on RTX 3090", "280 × 2<sup>40</sup>", 35, 22.74, "goal reached"),
        ("D5", "015309-78a1a8", 56, "1,024 × 3,072–5,120", "rotate", "as D4; 78 rented", "shoup + lookup schedules", "280 × 2<sup>40</sup>", 30, 19.58, "goal reached"),
    ]
    rows = []
    for r in d:
        if r[0] == "grp":
            rows.append(("grp", [(r[1], 11)]))
            continue
        name, rid, D, nm, mode, fleet, kern, tasks, bud, usd, out = r
        rows.append([name, rid, str(D), nm, mode, fleet, kern, tasks, R(bud, "usd", "m", S), R(usd, "usd", "a", S), out])
    return T("regA1", "Live runs of phases 1 and 2 with their parameters. Ids are prefixed 20261221- (D5: 20261222-). All used 30 s epochs in rotate mode and 2 s live polls.",
             [("Run", "", "nw"), ("Id", "", "id"), ("<var>D</var>", "", "r"), ("<var>N</var> × <var>M</var>", "", "nw"), ("Mode", "", ""), ("Fleet asked", "", ""), ("Kernel", "", ""),
              ("Tasks × tries", "", "nw"), ("Budget", "$", "r"), ("Accounted", "$, assumed", "r"), ("Outcome", "", "")], rows,
             "Task counts and kernels are given where the ledger records them. Source: SPEND; RS for machines rented.")


def _hw_counts():
    t = open(f"{W}/measure/research/20-live-tasks/spend.md").read()
    ids = set()
    for line in t.splitlines():
        if "hw-probe" in line and "total" not in line:
            ids.update(re.findall(r"\b20261221-\d{6}-[0-9a-f]{6}\b", line))
    h = open(f"{W}/measure/research/20-live-tasks/hardware-probes.md").read()
    got = len(re.findall(r"^### RTX", h, flags=re.M))
    return (R(len(ids), "n", "d", "SPEND distinct run ids in rows marked hw-probe") + " launched, " + R(got, "n", "d", "HWP §2 result sections")
            + " returned rates; the rest found no Salad stock or were never placed")


def regA2_table():
    S = "SPEND"
    rows = [
        ["1", "GPU kernel probes on one card (static runs)", "3 run, 1 cancelled (no RunPod RTX 4080)", "RTX 4080 Vast ×2, RTX 5080 RunPod",
         R(0.0557 + 0.0579 + 0.0525, "usd", "a", "SPEND probes 1–3"), "First on-card checks; found a missing CUDA library"],
        ["1", "Kernel probes, <code class=\"k\">eo</code> round", "5", "RTX 5080 Vast ×4, RTX 4080 Vast ×1",
         R(0.0652 + 0.0512 + 0.0514 + 0.0514 + 0.0397, "usd", "a", "SPEND kernel probes 1–4 and fix round"), "eo +28% (RTX 5080), +42% (RTX 4080); all checks pass"],
        ["2", "Hardware probes (workstream A)", _hw_counts(), "11 card and provider pairs (Table §T:hwprobe§)",
         R(1.12, "usd", "a", "SPEND hw-probe total"), "Ranking by price per try; no GPU-against-CPU mismatch"],
        ["2", "Kernel probes, <code class=\"k\">shoup</code> round", "11, of which 2 cancelled (hang)", "RTX 5080, 4080, 3090, 4090, 5090, Vast",
         R(0.88 - 0.0447, "usd", "a", "SPEND shoup probes (0.88 less the end-to-end run listed in the live-run register)"), "shoup +13 to +27% on newer cards, −18% on the RTX 3090"],
        ["2", "Lookup round", "8, of which 1 failed (box lost its GPU)", "RTX 3090 ×4, RTX 5080 ×2, RTX 4090 ×2",
         R(0.639, "usd", "a", "SPEND lookup round total"), "RTX 3090 +48%, RTX 4090 +16.5%, RTX 5080 +4.7% over the previous default"],
    ]
    return T("regA2", "Probe runs of phases 1 and 2 by group. A probe is a static fleet run of one machine with a $1 budget that times the kernel variants and checks them against the CPU reference.",
             [("Phase", "", ""), ("Group", "", ""), ("Runs", "", ""), ("Cards", "", ""), ("Accounted", "$, assumed", "r"), ("Result", "", "")], rows,
             "Run counts are read from the ledger's rows. Source: SPEND.")


def regA4_table():
    rows = []
    order = [("block2", True, "Smoke (also a block-2 entry)"), ("block3", False, "Block 3: table size and split"), ("block2", False, "Block 2: hardware and price"),
             ("block4", False, "Block 4: machine count"), ("block5", False, "Block 5: the law at <var>D</var> = 64")]
    funnel = []
    for b, smoke, title in order:
        rows.append(("grp", [(title, 14)]))
        for r in RUNS:
            if r["block"] != b or r["smoke"] != smoke:
                continue
            S = f"A4 all/summary.json + setups.csv [{r['run']}]"
            m = r["M"].split("-")
            M = f"2<sup>{int(math.log2(int(m[0])))}</sup>" if m[0] == m[1] else "3,072–5,120"
            N = f"2<sup>{int(math.log2(r['N']))}</sup>"
            prov = " + ".join(p["vendor"].capitalize() for p in r["parts"])
            rate = " / ".join(R(p["rate"], "p2", "d", S) for p in r["parts"])
            dph = " / ".join(R(p["dph"], "f3", "a" if p["dph_kind"] == "assumed" else "m", S) for p in r["parts"])
            if r["exp"] >= 20:
                ratio = R(r["ratio"], "f3", "d", S) + " (" + R(r["lo"], "f3", "d", S) + " to " + R(r["hi"], "f3", "d", S) + ")"
                funnel.append({"exp": r["exp"], "r": r["ratio"], "lo": r["lo"], "hi": r["hi"], "d64": r["D"] == 64})
            else:
                ratio = "–"
            if r["solved_obs"] is None:
                solved = "–"
            else:
                solved = ("≥ " if r["solved_lower_bound"] else "") + R(r["solved_obs"], "n", "m", S) + " / " + R(r["solved_exp"], "f0", "d", S)
            rows.append([r["run"][9:], str(r["D"]), N, M, R(r["log2_K"], "f2", "d", S), ", ".join(c.replace("RTX ", "") for c in r["cards"]), prov,
                         R(r["machines"], "n", "m", S) + " / " + R(r["searching"], "n", "m", S),
                         R(r["log2_tries"], "p2", "m", S), R(r["obs"], "n", "m", S), R(r["exp"], "f1", "d", S), ratio, solved, rate, dph,
                         R(r["spent"], "usd", "a", S)][:16])
        if b == "block2" and not smoke:
            rows.append(["not in the files", "52", "2<sup>10</sup>", "3,072–5,120", "≈ 22", "4090", "Salad", "0 / 0", "–", "–", "–", "–", "–", "–", "–", R(0, "usd", "m", "F4 cost.cancelled_spend")])
            rows.append(["not in the files", "64", "2<sup>10</sup>", "3,072–5,120", "≈ 22", "4090", "Salad", "0 / 0", "–", "–", "–", "–", "–", "–", "–", R(0, "usd", "m", "F4 cost.cancelled_spend")])
    CHART["funnel"] = funnel
    return T("regA4", "The 36 runs of the programme: 34 measured and 2 cancelled. Ids are prefixed 20261222-. All: measure mode, rotate mode with 30 s epochs, code commit 638173a, lab version 0.15.1, "
             "a key seed per run (6401 to 6436), tasks of 2<sup>38</sup> tries (blocks 2 and 3 at <var>D</var> = 52), 2<sup>40</sup> (block 2 at <var>D</var> = 64, block 5) or 2<sup>41</sup> (block 4). "
             "Match ratio with its exact Poisson 95% interval where at least 20 matches were expected. Solved: observed / expected groups at the end; ≥ marks a lower bound (list cap reached).",
             [("Id", "", "id"), ("<var>D</var>", "", "r"), ("<var>N</var>", "", ""), ("<var>M</var>", "", "nw"), ("log<sub>2</sub> <var>K</var>", "", "r"), ("Card", "RTX", ""), ("Provider", "", "nw"),
              ("Machines", "rented / searching", "r"), ("Tries", "2<sup><var>x</var></sup>, measured", "r"), ("Matches", "measured", "r"), ("Expected", "eq. (1)", "r"),
              ("Observed / expected", "derived", "r"), ("Solved", "groups", "r"), ("Rate", "2<sup><var>x</var></sup> tries/s", "r"), ("Price", "$/h", "r"), ("Accounted", "$", "r")], rows,
             "Where a run used both providers, rate and price are given as Salad / Vast. Salad prices are list prices (assumed). The two cancelled runs' ids are not in the results files; key seeds 6405 and 6406 are the two missing from the series. "
             "Source: programme analysis, all/summary.json, all/setups.csv.")


def disagree_table():
    rows = [
        ("grp", [("Found while writing this report", 4)]),
        ["Phase-1 spend", "$42.50 (spend ledger, five duplicated probe rows counted once); $42.58 (lab manifests); $42.38 (coordinator's ledger note at 23:18)", "$42.50", "The audit's synthesis names it canonical; the difference is $0.08"],
        ["Tries used over the mean need, early <var>D</var> = 56 runs", "1.49, 0.98, 1.60, 1.69 (performance analysis, searched tries); 1.44, 1.01, 1.56, 1.53 (statistics analysis, calibrated per run)",
         "Calibrated values for the question of luck (§6); searched-tries values in Table §T:p2runs§ and the decomposition", "The synthesis rules for the calibrated set; the decomposition was computed on the other and is internally consistent"],
        ["Luck-free speed-up P1 to D2", "2.6 (time to search E[<var>W</var>]); 2.8 (simulation with ramp)", "Both, as a range", "Two valid methods"],
        ["Matches lost to the re-run defect", "58 (line-by-line comparison); 56 or 55 (coarser method with a time margin)", "58", "Exact method; both are lower bounds"],
        ["Bids preempted in D3", "5 of 14 (phase-2 report and ledger); 6 machines marked (audit)", "6 marked, 5 within about 6.5 min", "The sixth was probably seen after the goal"],
        ["Machines in run 1", "12 (first report's table); 10 (mid-run note); 11 rented (audit's run table)", "11 rented, 12 asked", "Audit read the run files"],
        ["Messages in the scale run", "1,060 (first report); 1,042 (audit)", "1,042", "Audit erratum"],
        ["E[<var>W</var><sub>all</sub>] constant", "1.988 × 10<sup>−3</sup> × 2<sup><var>D</var></sup> (reports, Monte Carlo); 1.98581 × 10<sup>−3</sup> (exact integral)", "Exact value", "0.1% apart"],
        ["Largest block-4 fleet", "“94 of 165” (ledger note); 113 rented, 101 searching, 94 alive at the steady median (analysis)", "All three, named", "The ledger note counted alive machines"],
        ["Live latency against fleet size", "“stays flat” (ledger note); line-to-referee grows 1.9 to 5.0 s, publish-to-worker flat (analysis)", "The analysis", "Ledger corrected itself later"],
        ["RTX 3090 slow-down at <var>K</var> = 2<sup>26</sup>", "19% (one pair of three-machine runs); 11% (against 24 earlier machines)", "“10 to 20%”", "Neither estimate is strong alone"],
        ["Per-machine spread", "0.127 log<sub>2</sub> units “(9%)” in the programme report; “~0.12 log<sub>2</sub> (8%)” in a note of its facts file", "0.127, about 9%", "2<sup>0.127</sup> = 1.092"],
        ["Block 5's duration", "99.6 min (manifest, first stat line to stop); 104 minute marks (curve from the run's start); 111 min (ledger, launch to done)", "99.6 min for rates; the curve's own clock in the figures", "Three clocks, not a conflict"],
        ["Salad against Vast for the same card", "1.5–1.9× (phase-2 report, probes); 1.3–1.7× (audit, live runs); 1.5–2.0× in-task and 1.30× with tails (phase 4)", "Each with its basis", "Different days, hosts and bases; all assume Salad's list price"],
        ["Programme plan against outcome", "Plan: ±5% at <var>K</var> = 2<sup>24</sup> in about 4 h for about $150; outcome: 99.6 min and $57.73 at <var>K</var> = 2<sup>26</sup>", "Outcome", "The table-size result allowed the larger <var>K</var>"],
        ("grp", [("Errors in the phase reports, from the audit (followed here)", 4)]),
        ["D2 against P1", "“3.9× faster (81 vs 313 min)”", "4.0× on one clock; 2.6–2.8× with luck removed", "Mixed clocks; luck omitted from the causes"],
        ["End phases", "“not systematically slow” (pooled nine runs)", "Not supported for <var>D</var> = 56 at the time; settled by phase 3", "Five of the nine runs had no reconstructible tries"],
        ["Re-run defect", "“lengthened those runs”", "Realised cost 0 s; expected 0.1–2.8%", "No lost match was on a last group"],
        ["Fleet rates", "D2 “33.7”, D4 “44.6” × 10<sup>9</sup> tries/s", "30.0 and 25.3 (means over the goal clock)", "Reports summed every machine's median as if all ran at once"],
        ["“Search-alone” predictions", "11,217 s (P1), 3,922 s (D2)", "7.7% too low", "Formula assumed equal groups of the mean size"],
        ["D5 against D4", "“33% faster to the 1,022nd solution”", "13% with luck removed", "D4 was at the 99th percentile before that point"],
        ["Kernel gains from single boxes", "RTX 4090 shoup “+27%”; RTX 5080 eo “+37% live”", "+22 to +25%; +27 to +30% paired", "One box, or two different boxes"],
        ["Probe tries per dollar", "e.g. Salad RTX 5080 “18.0 × 10<sup>12</sup> per $”", "14.5 in-task", "Short benchmarks read 10–25% above sustained rates"],
        ["Rotate mode vs chain mode", "“5–8× faster”", "3.2–3.6× from the mode itself", "Card and fleet size changed with it"],
        ["GPU against CPU", "“checked on every card”", "True on a 128-key table at <var>D</var> = 16", "The full table was checked only by a host replica and by statistics"],
    ]
    return T("disagree", "Quantities on which the sources disagree, and the value used.",
             [("Quantity", "", ""), ("Values in the sources", "", ""), ("Used here", "", ""), ("Why", "", "")], rows,
             "Sources: SYN (report errata); FP §6; FS §6; FB; L4; R4; programme facts.json.")


def sources_table():
    from build import SRC
    desc = {
        "P1R": "Phase-1 report", "RUN0": "Analysis of the first two live runs", "MID": "Mid-run analysis of runs 1 and 5; rotate-mode configuration",
        "SPEND": "Spend ledger, phases 1 and 2", "P2P": "Phase-2 plan", "P2R": "Phase-2 report", "HWP": "Hardware probes", "HWR": "Hardware desk research",
        "PA": "Probe analysis and run predictions", "VR": "Vendor desk research", "VT": "Vendor terms check",
        "SYN": "Coordinator's synthesis of the audit (canonical numbers, errata)", "FB": "Audit: what was built and how it was checked",
        "FP": "Audit: performance and cost", "FS": "Audit: statistics and correctness", "RS": "Audit data: one row per run", "MS": "Audit data: the model's constants",
        "L1": "Decision ledger, phases 1 and 2", "L4": "Decision ledger, phase 4", "HO": "Handoff note of 22 December",
        "I2V": "Phase 3 verdict", "I2A": "Phase 3 analysis summary", "I2P": "Phase 3 run plan and pre-registered rules", "I2O": "Phase 3 measures made exact", "I2L": "Phase 3 ledger",
        "F4": "Programme facts file (520 facts with kind and source)", "R4": "Programme results report", "A4": "Programme analysis outputs (CSV, JSON)",
    }
    rows = [[k, desc[k], SRC[k]] for k in desc]
    return T("sources", "Source files and the keys used for them in the text. Paths are relative to the project's worktrees directory.",
             [("Key", "", "nw"), ("Content", "", ""), ("File", "", "")], rows)


def chart_data():
    S = "MID §2"
    CHART["chain"] = {"pts": [[0.47, 5.46, 178, 1], [0.61, 5.62, 412, 1], [1.41, 5.67, 13, 1], [3.55, 9.40, 154, 5], [4.81, 11.16, 69, 5]],
                      "bands": [{"x": [0, 2.0], "R": [5.0, 5.3], "name": "run 1"}, {"x": [2.6, 6.0], "R": [5.9, 6.4], "name": "run 5"}], "Rmax": 6.0}
    for x, y, n, _ in CHART["chain"]["pts"]:
        R(x, "f2", "d", S, "chart: expected search time, s"); R(y, "f2", "m", S, "chart: mean interval, s"); R(n, "n", "m", S, "chart: intervals in bin")
    CHART["wew"] = {"old": CHART.pop("wew_old"), "new": CHART.pop("wew_new"), "band": [0.735, 1.447], "p99": 1.585}
    I = "I2A §1 pooled_all"
    CHART["detect"] = {"bins": ["> 200", "51–200", "11–50", "3–10", "1–2"],
                       "e": [[0.9898, 0.9668, 1.013], [0.9922, 0.9678, 1.017], [1.024, 0.9961, 1.052], [1.021, 0.9964, 1.045], [0.9963, 0.9634, 1.03]],
                       "old": [0.991, 0.963, 0.909, 1.04, None]}
    for t in CHART["detect"]["e"]:
        for v in t:
            R(v, "f3", "d", I, "chart")
    for v in CHART["detect"]["old"]:
        if v is not None:
            R(v, "f3", "d", "FS §1 (detection_by_bin.csv, pooled)", "chart")
    CHART["matches"] = [[m["min"], m["obs"], m["exp"], m["lo"], m["hi"]] for m in PH4["matches_t"]]
    CHART["solved"] = [[round(p["t_min"], 2), p["obs"], round(p["exp"], 2), round(p["lo"], 2), round(p["hi"], 2)] for p in PH4["solved_t"]]
    return CHART
