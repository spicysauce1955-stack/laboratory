#!/usr/bin/env python3
"""Build report.html and facts.json from src/*.html, phase4.json and the programme's facts.json.

Every number in the prose is written in the source as a placeholder

    [[value;format;kind;source;note]]      a number transcribed from a source file
    [[@key;format]]                         a fact of research/21-d64-measurement/facts.json
    [[@key.lo;format]] / .hi / .n           that fact's interval ends or n

so the build records value, kind and source of each one in facts.json. Tables and chart data
generated here (tables.py) record their cells the same way. Nothing is fetched; nothing outside
this folder is written.

kind: m measured, d derived, e estimated, a assumed, p projected.
format: p2 (value is log2 -> 2^x.xx), p21 (2^x.x), g2p (10^9 tries/s -> 2^x), e2p (a count -> 2^x),
        c40 ($ per 10^12 tries -> $ per 2^40 tries), n, f0..f4, usd, usd0, pct, pct1, x, x1, raw.
"""
import glob, html, json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
W = "/home/user/.superset/projects/laboratory/.worktrees"
P4 = json.load(open(f"{W}/measure/research/21-d64-measurement/facts.json"))

SRC = {
    "P1R": "research/20-live-tasks/phase1-report.md",
    "RUN0": "research/20-live-tasks/run0.md",
    "MID": "research/20-live-tasks/run1-run5-midrun.md",
    "SPEND": "research/20-live-tasks/spend.md",
    "P2P": "research/20-live-tasks/phase2-plan.md",
    "P2R": "research/20-live-tasks/phase2-report.md",
    "HWP": "research/20-live-tasks/hardware-probes.md",
    "HWR": "research/20-live-tasks/hardware-research.md",
    "PA": "research/20-live-tasks/probe-analysis.md",
    "VR": "research/20-live-tasks/vendor-research.md",
    "VT": "research/20-live-tasks/vendor-terms.md",
    "SYN": "handoff-2026-12-22/facts/SYNTHESIS.md",
    "FB": "handoff-2026-12-22/facts/build/findings.md",
    "FP": "handoff-2026-12-22/facts/perf/findings.md",
    "FS": "handoff-2026-12-22/facts/stats/findings.md",
    "RS": "handoff-2026-12-22/facts/perf/data/run_summary.csv",
    "MS": "handoff-2026-12-22/facts/stats/data/model_summary.csv",
    "L1": "live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md",
    "L4": "measure/.superpowers/sdd/2026-12-22-powchain-d64-measurement/progress.md",
    "HO": "handoff-2026-12-22/HANDOFF.md",
    "I2V": "handoff-2026-12-22/item2/VERDICT.md",
    "I2A": "handoff-2026-12-22/item2/analysis-summary.md",
    "I2P": "handoff-2026-12-22/item2/run-plan.md",
    "I2O": "handoff-2026-12-22/item2/analysis-operationalised.md",
    "I2L": "handoff-2026-12-22/item2/ledger.md",
    "F4": "research/21-d64-measurement/facts.json",
    "R4": "research/21-d64-measurement/report.md",
    "A4": "d64-run/programme/analysis",
    "OWN": "this report (build.py / tables.py)",
}
KIND = {"m": "measured", "d": "derived", "e": "estimated", "a": "assumed", "p": "projected",
        "measured": "measured", "derived": "derived", "estimated": "estimated",
        "assumed": "assumed", "projection": "projected", "projected": "projected"}

FACTS = []
MINUS = "−"


def _num(s):
    return float(str(s).replace(",", ""))


def grp(x, dp=0):
    s = f"{abs(x):,.{dp}f}"
    return (MINUS if x < 0 and float(s.replace(",", "")) != 0 else "") + s


def fmt(v, f):
    if f == "raw":
        return str(v)
    x = _num(v)
    if f == "p2":
        return f"2<sup>{grp(x, 2)}</sup>"
    if f == "p21":
        return f"2<sup>{grp(x, 1)}</sup>"
    if f == "g2p":
        return f"2<sup>{math.log2(x * 1e9):.2f}</sup>"
    if f == "e2p":
        return f"2<sup>{math.log2(x):.2f}</sup>"
    if f == "c40":
        return f"{x * 2**40 / 1e12:.3f}"
    if f == "n":
        return grp(round(x))
    if f in ("f0", "f1", "f2", "f3", "f4"):
        return grp(x, int(f[1]))
    if f == "usd":
        return "$" + grp(x, 2)
    if f == "usd0":
        return "$" + grp(x, 0)
    if f == "pct":
        return grp(100 * x, 0) + "%"
    if f == "pct1":
        return grp(100 * x, 1) + "%"
    if f == "pct2":
        return grp(100 * x, 2) + "%"
    if f == "x":
        return grp(x, 2) + "×"
    if f == "x1":
        return grp(x, 1) + "×"
    raise ValueError(f"unknown format {f!r}")


def src_full(s):
    s = s.strip()
    head, _, rest = s.partition(" ")
    if head in SRC:
        return SRC[head] + (" " + rest if rest else "")
    return s


def rec(value, f, kind, source, note="", where=""):
    """Record one fact and return its typeset form."""
    shown = fmt(value, f)
    FACTS.append({
        "id": len(FACTS) + 1,
        "shown": re.sub(r"<sup>(.*?)</sup>", r"^\1", shown),
        "value": value if isinstance(value, (int, float)) else str(value),
        "format": f,
        "kind": KIND[kind],
        "source": src_full(source),
        "note": note,
        "where": where,
    })
    return shown


def p4(key, f, where=""):
    """A fact of the programme's facts.json: [[@key;fmt]] or [[@key.lo;fmt]] etc."""
    part = "value"
    k = key
    if k not in P4:
        base, _, suf = k.rpartition(".")
        if base in P4 and suf in ("lo", "hi", "n"):
            k, part = base, {"lo": "ci_lo", "hi": "ci_hi", "n": "n"}[suf]
        else:
            raise KeyError(key)
    fact = P4[k]
    v = fact[part]
    if v is None:
        raise ValueError(f"{key}: no value")
    note = (fact.get("note") or "")
    return rec(v, f, fact["kind"], f"F4 [{k}{'' if part == 'value' else ' ' + part}] <- {fact['source']}",
               note, where)


PH = re.compile(r"\[\[(.+?)\]\]", re.S)


def expand(text, where):
    def one(m):
        parts = [p.strip() for p in m.group(1).split(";")]
        if parts[0].startswith("@"):
            return p4(parts[0][1:], parts[1], where)
        if len(parts) < 4:
            raise ValueError(f"placeholder needs value;format;kind;source: {m.group(0)}")
        return rec(parts[0], parts[1], parts[2], parts[3], parts[4] if len(parts) > 4 else "", where)
    return PH.sub(one, text)


def main():
    import tables
    tables.init(rec, p4, fmt, grp)
    out = []
    for path in sorted(glob.glob(f"{HERE}/src/*.html")):
        where = os.path.basename(path)
        t = open(path).read()
        if not where.startswith("90_"):      # the script file holds JavaScript arrays, not placeholders
            t = expand(t, where)
        def gen(m):
            if m.group(1) == "kind_counts":
                return m.group(0)
            return expand(getattr(tables, m.group(1))(), where + ":" + m.group(1))
        t = re.sub(r"<<(\w+)>>", gen, t)
        out.append(t)
    page = "".join(out)
    data = json.dumps(tables.chart_data(), separators=(",", ":"))
    page = page.replace("/*REPORT_DATA*/", data.replace("</", "<\\/"))
    # number tables and figures in order of appearance; resolve references
    for tag, word in (("T", "table"), ("F", "figure")):
        names = []
        for n in re.findall(rf"<!--{tag}:(\w+)-->", page):
            if n in names:
                sys.exit(f"{word} {n} defined twice")
            names.append(n)
        def ref(m, names=names, word=word):
            if m.group(1) not in names:
                sys.exit(f"reference to undefined {word} {m.group(1)}")
            return str(names.index(m.group(1)) + 1)
        page = re.sub(rf"§{tag}:(\w+)§", ref, page)
    kinds = {}
    for f in FACTS:
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    page = page.replace("<<kind_counts>>", ", ".join(f"{k} {grp(v)}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])))
    left = PH.search(page.split('<script type="application/json"')[0]) or re.search(r"<<\w+>>", page) or re.search(r"§[TF]:", page)
    if left:
        sys.exit(f"unexpanded placeholder: {left.group(0)[:80]}")
    open(f"{HERE}/report.html", "w").write(page)
    json.dump({"about": "Every number typeset in report.html: value as read from its source, the "
                        "form shown, kind and source. Paths are relative to .worktrees/ (or to "
                        ".worktrees/measure/ for research/, to .worktrees/hit-stats/.superpowers/ "
                        "for handoff-2026-12-22/).",
               "counts_by_kind": kinds, "facts": FACTS},
              open(f"{HERE}/facts.json", "w"), indent=1, ensure_ascii=False)
    print(f"report.html {len(page)/1024:.0f} KiB; {len(FACTS)} facts {kinds}")
    print("figures", len(re.findall(r'<figure class="fig"', page)),
          "tables", len(re.findall(r"<table", page)),
          "equations", len(re.findall(r'class="eq"', page)),
          "sections", len(re.findall(r"<h2", page)))


if __name__ == "__main__":
    main()
