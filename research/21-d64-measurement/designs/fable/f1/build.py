"""Build report.html, facts.json and facts_used.json from the sources. Run: python3 build.py"""
from __future__ import annotations

import json
import re
from pathlib import Path

import core
import facts
import figdata
import tables
from core import fx, ci
from facts import F, FACTS, V

HERE = Path(__file__).parent
PARTS = ["c1_front.html", "c2_phase12.html", "c3_phase34.html", "c4_back.html"]
WIDE = {"t-phases": "wide", "t-runs1": "xwide", "t-runs2": "xwide", "t-attr": "", "t-mtime": "wide", "t-cards": "xwide",
        "t-rules": "wide", "t-eruns": "wide", "t-blocks": "wide", "t-hw4": "wide", "t-b5prov": "", "t-k": "wide", "t-scale": "xwide",
        "t-proj": "", "t-dec": "wide", "t-reg12": "xwide", "t-regsmall": "wide", "t-reg3": "wide", "t-reg4": "xwide", "t-dis": "wide",
        "t-src": "wide", "t-b5": "wide", "t-cost": "wide", "t-old": "wide", "t-det": "", "t-probes": "", "t-kernel": ""}


BAD: list[str] = []


def macros(s: str) -> str:
    s = re.sub(r" ,&emsp;", ",&emsp;", s)
    s = re.sub(r" ([.,])$", r"\1", s)
    s = s.replace("{int}", '<span class="op int"><span class="lim">∞</span><span class="big">∫</span><span class="lim">0</span></span>')
    s = re.sub(r"\{sum:([^{}]*)\}", r'<span class="op"><span class="big">Σ</span><span class="lim">\1</span></span>', s)
    s = re.sub(r"\{prod:([^{}]*)\}", r'<span class="op"><span class="big">Π</span><span class="lim">\1</span></span>', s)
    s = re.sub(r"\{fr:([^{}|]*)\|([^{}|]*)\}", r'<span class="fr"><span>\1</span><span>\2</span></span>', s)
    return s


def placeholders(s: str) -> str:
    def rep(m):
        parts = m.group(1).split("|")
        fid = parts[0]
        f = parts[1] if len(parts) > 1 else "i"
        part = parts[2] if len(parts) > 2 else "value"
        try:
            if f.startswith("ci:"):
                return ci(fid, f[3:])
            return fx(fid, f, part)
        except (KeyError, ValueError) as e:
            BAD.append(f"{m.group(0)}: {e}")
            return "??"
    out = re.sub(r"\[\[([^\]\[]+)\]\]", rep, s)
    if BAD:
        raise SystemExit("bad placeholders:\n" + "\n".join(BAD))
    return out


def main():
    src = facts.build_all()
    data = figdata.build(src)
    F("my.speedup.stats", V("st.q.P1.expected_min") / V("st.q.D2.expected_min"), "x", "estimated",
      "build.py: st.q.P1.expected_min / st.q.D2.expected_min (simulated expected run times of the two fleets)")
    small = tables.parse_spend()
    F("my.small.p1", sum(1 for r in small if r["phase"] == 1), "runs", "measured",
      "build.py: rows of research/20-live-tasks/spend.md, phase-1 table, with a run id, other than the six end-to-end runs")
    F("my.small.p2", sum(1 for r in small if r["phase"] == 2), "runs", "measured",
      "build.py: rows of research/20-live-tasks/spend.md, phase-2 table, with a run id, other than D1-D5")

    T = {
        "runs1": tables.runs12(["run1", "run5", "R1", "run3", "P1-D56", "scale"]),
        "runs2": tables.runs12(["P1-D56", "D1", "D2", "D3", "D4", "D5"]),
        "probes": tables.probes(),
        "kernel": tables.kernel_table(data["kernel"]),
        "mtime": tables.machine_time(),
        "attr": tables.attribution(),
        "cards": tables.card_value(src["card_value"]),
        "hw4": tables.hw4(),
        "b5prov": tables.b5prov(),
        "ksweep": tables.ksweep_table(),
        "scale": tables.scaling_table(src["programme"]),
        "proj": tables.projection(),
        "b5": tables.b5_checkpoints(),
        "reg12": tables.register12(src["run_summary"]),
        "regsmall": tables.register_small(small),
        "reg3": tables.register3(src["item2"]),
        "reg4": tables.register4(src["programme"]),
    }

    text = "\n".join((HERE / p).read_text() for p in PARTS)

    # ---- pass 1: number tables, figures, equations in order of appearance
    labels: dict[str, str] = {}
    counts = {"TABLE": 0, "FIGURE": 0, "EQ": 0}
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"^\{\{(TABLE|FIGURE|EQ) (\S+) \| (.*)$", ln)
        if not m:
            out.append(ln)
            i += 1
            continue
        kind, lab, rest = m.groups()
        counts[kind] += 1
        n = counts[kind]
        if kind == "EQ":
            assert rest.endswith("}}"), ln
            labels[lab] = f"Eq.&nbsp;({n})"
            out.append(f'<div class="eq" id="{lab}"><div class="body">{macros(rest[:-2].strip())}</div><div class="no">({n})</div></div>')
            i += 1
        elif kind == "FIGURE":
            assert rest.endswith("}}"), ln
            labels[lab] = f"Figure&nbsp;{n}"
            out.append(f'<figure class="fig" id="{lab}"><div class="chart" data-fig="{lab}"></div>'
                       f'<figcaption><span class="lab">Figure {n}.</span> {rest[:-2].strip()}</figcaption></figure>')
            i += 1
        else:
            labels[lab] = f"Table&nbsp;{n}"
            body = []
            i += 1
            while lines[i].strip() != "}}":
                body.append(lines[i])
                i += 1
            i += 1
            b = "\n".join(body)
            b = re.sub(r"\{\{T:(\w+)\}\}", lambda mm: T[mm.group(1)], b)
            cls = WIDE.get(lab, "")
            out.append(f'<figure class="tab {cls}" id="{lab}"><figcaption><span class="lab">Table {n}.</span> {rest.strip()}</figcaption>'
                       f'<div class="tw"><table>{b}</table></div></figure>')
    html = "\n".join(out)

    def ref(m):
        lab = m.group(1)
        if lab not in labels:
            raise KeyError("unknown ref " + lab)
        return f'<a href="#{lab}">{labels[lab]}</a>'
    html = re.sub(r"\{\{ref:([\w-]+)\}\}", ref, html)

    # ---- ids on h3 and the table of contents
    toc, cur = [], None
    def h3id(m):
        no = m.group(1)
        return f'<h3 id="s{no.replace(".", "-")}"><span class="secno">{no}</span>'
    html = re.sub(r'<h3><span class="secno">([\w.]+)</span>', h3id, html)
    for m in re.finditer(r'<section id="(\w+)"[^>]*>\s*<h2><span class="secno">(\w+)</span> (.*?)</h2>|<h3 id="([\w-]+)"><span class="secno">([\w.]+)</span> (.*?)</h3>', html):
        if m.group(1):
            cur = {"id": m.group(1), "no": m.group(2), "title": m.group(3), "sub": []}
            toc.append(cur)
        elif cur is not None:
            cur["sub"].append((m.group(4), m.group(5), m.group(6)))
    t = "<ol>"
    for s in toc:
        app = "Appendix " if s["no"].isalpha() else ""
        t += f'<li><a href="#{s["id"]}"><span class="n">{s["no"]}</span>{app and ""}{s["title"]}</a>'
        if s["sub"] and not s["no"].isalpha():
            t += "<ol>" + "".join(f'<li><a href="#{a}"><span class="n">{b}</span>{c}</a></li>' for a, b, c in s["sub"]) + "</ol>"
        t += "</li>"
    t += "</ol>"
    html = html.replace("{{TOC}}", t)

    # ---- pass 2: numbers
    hold = {"[[my.nfacts|i]]": "@@NFACTS@@", "[[my.nused|i]]": "@@NUSED@@"}
    for k, v in hold.items():
        html = html.replace(k, v)
    html = placeholders(html)
    F("my.nfacts", len(FACTS) + 2, "facts", "measured", "build.py: entries of facts.json")
    F("my.nused", len(core.USED) + 2, "printed numbers", "measured", "build.py: entries of facts_used.json")
    html = html.replace("@@NFACTS@@", fx("my.nfacts", "i")).replace("@@NUSED@@", fx("my.nused", "i"))
    left = re.findall(r"\[\[[^\]]*\]\]|\{\{[^}]*\}\}", html)
    if left:
        raise SystemExit("unresolved: " + ", ".join(left[:12]))

    css = (HERE / "style.css").read_text()
    js = (HERE / "charts.js").read_text()
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    desc = ("Technical report of a three-day GPU benchmark campaign on Vast, Salad and RunPod: a 2048-bit modular multiplication, "
            "hash and key-table lookup run by the laboratory fleet runner. It gives every run and its parameters, the laws that "
            "predict matches, solved groups and work, each result against its prediction, costs, decisions and open questions. "
            "Tries are in powers of two and cost in dollars per 2^40 tries.")
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Throughput, cost and match statistics of a 2048-bit modular-multiplication benchmark on rented GPUs</title>
<meta name="claude:search" content="{desc}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=STIX+Two+Text:ital,wght@0,400;0,700;1,400;1,700&family=Source+Sans+3:wght@400;600&display=swap">
<style>
{css}
</style>
</head>
<body>
<main>
{html}
<footer>Generated by <code>build.py</code> from the sources of Appendix C. Numbers: <code>facts.json</code>, <code>facts_used.json</code>. Figures are drawn in the page from the data embedded in it.</footer>
</main>
<script>
{js.replace("/*DATA*/null", blob)}
</script>
</body>
</html>
"""
    (HERE / "report.html").write_text(page)
    (HERE / "facts.json").write_text(json.dumps(FACTS, indent=1, sort_keys=True, default=str))
    used = [{"fact": k[0], "format": k[1], "printed": re.sub(r"<[^>]+>", "^", v).replace("&nbsp;", " "),
             "value": FACTS[k[0]]["value"], "kind": FACTS[k[0]]["kind"], "source": FACTS[k[0]]["source"]}
            for k, v in sorted(core.USED.items())]
    (HERE / "facts_used.json").write_text(json.dumps(used, indent=1, default=str))
    print("report.html", len(page), "bytes;", len(FACTS), "facts;", len(used), "printed;", counts)


if __name__ == "__main__":
    main()
