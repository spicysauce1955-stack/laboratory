#!/usr/bin/env python3
"""List every number in the rendered text of build/doc.html that matches no source value.

    python3 build/check_numbers.py                 # grouped by section, with context
    python3 build/check_numbers.py --json out.json # machine-readable
    python3 build/check_numbers.py --section d64-  # only sections whose id starts with d64-

A displayed number matches when some value in data/*-facts.json (value, ci_lo, ci_hi, n) or in
any numeric cell of the datasets in data/*.json lies within half a unit of its last displayed
digit (1.021 matches 1.0211; 1,537 matches 1537.4). A percentage also matches a fraction
(94.4% matches 0.944), and an exponent shown as a superscript (2^48.56) also matches log2 of a
raw value. Signs are ignored. Not checked: section, figure, table, equation and footnote
numbers, cross-references, dates, times, run ids, commit hashes, numbers glued to letters
(RTX3090, R-M16, D2, b2-rtx5080), card models after "RTX", "#30", and text in code and math
(unless --include-code / --include-math). The list is for the fact check: an unmatched number
is not necessarily wrong (it may be a count in prose, or derived in the text).

Text drawn inside the charts is checked too, in the section that places the figure (context
starts "[chart ID]"): axis titles and notes, reference-line and zone labels, callouts,
annotations, legend names of observed / expected / band and of a highlight, and the collapse
label. A figure's "reads" and "why" sentences are in doc.html and are checked as text.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_CLASSES = {"c-fig-label", "c-tab-label", "c-secnum", "c-eq-num", "c-xref", "c-fn-ref",
                "c-fn-back", "c-chart-fallback", "c-fig-note-label"}
POW = re.compile(r"(?<![\w.^\\])(\d+|[A-Za-z])\^(\{[^{}]*\}|[−-]?\d+(?:\.\d+)?|[A-Za-z](?![A-Za-z0-9]))")


def chart_texts(spec: dict) -> list[str]:
    """Every string a figure spec makes charts.js draw (numbers in them are checked too)."""
    out: list[str] = []

    def add(v):
        if isinstance(v, str) and v.strip():
            out.append(v)
    for ax in ("x", "y", "aux_axis"):
        a = spec.get(ax)
        if isinstance(a, dict):
            add(a.get("label"))
            add(a.get("note"))
    refs = spec.get("reference")
    for r in (refs if isinstance(refs, list) else [refs]):
        if isinstance(r, dict):
            add(r.get("label"))
    for k in ("zones", "callouts", "annotations"):
        for z in spec.get(k) or []:
            if isinstance(z, dict):
                add(z.get("label") if k == "zones" else z.get("text"))
    for k in ("observed_label", "expected_label", "band_label"):
        add(spec.get(k))
    h = spec.get("highlight")
    if isinstance(h, dict):
        add(h.get("label"))
        add(h.get("others"))
    c = spec.get("collapse")
    if isinstance(c, dict) and isinstance(c.get("label"), str):
        add(re.sub(r"\{\w+\}", "", c["label"]))
    return out


def text_runs(t: str) -> list[tuple[str, bool]]:
    """split 2^40 into the base and an exponent run, as the rendered text has them"""
    runs, last = [], 0
    for m in POW.finditer(t):
        runs.append((t[last:m.start()] + m.group(1), False))
        e = m.group(2)
        runs.append((e[1:-1] if e.startswith("{") else e, True))
        last = m.end()
    runs.append((t[last:], False))
    return [r for r in runs if r[0]]
VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "col", "source", "area"}


def numeric_values(obj, out: list[float]):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        if math.isfinite(obj):
            out.append(abs(float(obj)))
    elif isinstance(obj, list):
        for v in obj:
            numeric_values(v, out)


def load_pool(data_dir: Path):
    vals: list[float] = []
    for p in sorted(data_dir.glob("*.json")):
        try:
            obj = json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            continue
        if p.stem.endswith("-facts") and isinstance(obj, dict):
            for f in obj.values():
                if isinstance(f, dict):
                    for k in ("value", "ci_lo", "ci_hi", "n"):
                        numeric_values(f.get(k), vals)
        elif p.stem.endswith("-figures"):
            continue
        elif isinstance(obj, dict):
            for d in obj.values():
                if isinstance(d, dict):
                    for r in d.get("rows") or []:
                        numeric_values(r, vals)
    vals = sorted(set(vals))
    logs = sorted({math.log2(v) for v in vals if v > 0})
    return vals, logs


def near(pool: list[float], x: float, tol: float) -> bool:
    i = bisect.bisect_left(pool, x - tol)
    return i < len(pool) and pool[i] <= x + tol


class Collector(HTMLParser):
    """Collect visible text runs with their section and whether they are an exponent."""

    def __init__(self, include_code: bool, include_math: bool):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, bool]] = []   # (tag, skip, exponent)
        self.runs: list[tuple[str, str, bool]] = []      # (section key, text, exponent)
        self.section = ("", "", "")
        self.sections: dict[str, tuple[str, str]] = {}
        self.sec_stack: list[tuple[str, str, str]] = []
        self.in_heading = False
        self.heading_text: list[str] = []
        self.include_code, self.include_math = include_code, include_math
        self.figure_sections: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        parent_skip = self.stack[-1][1] if self.stack else False
        skip = parent_skip or bool(cls & SKIP_CLASSES) or tag in ("script", "style")
        if not self.include_code and tag in ("code", "pre"):
            skip = True
        if not self.include_math and "c-math" in cls:
            skip = True
        exp = "c-pow" in cls or (tag == "sup" and "c-fn-ref" not in cls)
        self.stack.append((tag, skip, exp))
        if tag == "figure" and "c-figure" in cls and a.get("data-figure"):
            self.figure_sections.setdefault(a["data-figure"], self.section[0])
        if tag == "section" and a.get("data-section"):
            self.sec_stack.append((a.get("data-section"), a.get("data-number") or "", ""))
            self.section = self.sec_stack[-1]
        if re.fullmatch(r"h[1-6]", tag) and "c-h" in cls:
            self.in_heading = True
            self.heading_text = []

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        while self.stack:
            t, _, _ = self.stack.pop()
            if t == tag:
                break
        if re.fullmatch(r"h[1-6]", tag) and self.in_heading:
            self.in_heading = False
            sid, num, _ = self.section
            self.sections[sid] = (num, " ".join("".join(self.heading_text).split()))
        if tag == "section" and self.sec_stack:
            self.sec_stack.pop()
            self.section = self.sec_stack[-1] if self.sec_stack else ("", "", "")

    def handle_data(self, data):
        skip = self.stack[-1][1] if self.stack else False
        if self.in_heading and not skip:
            self.heading_text.append(data)
        if skip:
            return
        exp = any(e for _, _, e in self.stack[-2:]) if self.stack else False
        self.runs.append((self.section[0], data, exp))


IGNORE_RE = re.compile(
    r"\b\d{8}-\d{6}-[0-9a-f]{6}\b"                 # run ids
    r"|\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?"   # dates / ISO
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"               # times
    r"|\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b"     # commit hashes
    r"|\bRTX\s?\d{4}\b|#\d+\b"                     # card models, PR numbers
    r"|\b(?:3090|4080|4090|5080|5090|H100|L4)\b"      # bare card models
    r"|[A-Za-z_][\w-]*\d[\w-]*"                    # numbers glued to identifiers
    r"|\d+(?:\.\d+)?[A-Za-z_]\w*"                  # 5080s, 2x, 30s
)
NUM_RE = re.compile(r"(?<![\w.])([−+-])?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%)?")


def numbers_in(text: str):
    masked = IGNORE_RE.sub(lambda m: " " * len(m.group(0)), text)
    for m in NUM_RE.finditer(masked):
        if masked[m.end():m.end() + 1] == "^":
            continue  # the base of a power: 2^48.56 is checked through its exponent
        ip, frac, pct = m.group(2), m.group(3) or "", m.group(4)
        s = ip + frac
        dec = len(frac) - 1 if frac else 0
        v = float(s.replace(",", ""))
        yield m.start(), m.end(), s + ("%" if pct else ""), v, dec, bool(pct)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--doc", type=Path, default=ROOT / "build" / "doc.html")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--section", default="", help="only sections whose id starts with this")
    ap.add_argument("--include-code", action="store_true")
    ap.add_argument("--include-math", action="store_true")
    ap.add_argument("--context", type=int, default=60, help="characters of context")
    ap.add_argument("--json", type=Path, help="also write the list as JSON")
    args = ap.parse_args(argv)
    pool, logs = load_pool(args.data)
    col = Collector(args.include_code, args.include_math)
    col.feed(args.doc.read_text())
    # join runs per section into one text so context reads naturally, keeping exponent spans
    by_sec: dict[str, list[tuple[str, bool]]] = {}
    order: list[str] = []
    for sec, text, exp in col.runs:
        if sec not in by_sec:
            by_sec[sec] = []
            order.append(sec)
        by_sec[sec].append((text, exp))
    # text drawn inside the charts, in the section that places the figure
    specs = {}
    for fp in sorted(args.data.glob("*-figures.json")):
        try:
            for sp in json.loads(fp.read_text()):
                if isinstance(sp, dict) and sp.get("id"):
                    specs[sp["id"]] = sp
        except Exception:  # noqa: BLE001
            continue
    for fid, sec in col.figure_sections.items():
        texts = chart_texts(specs.get(fid) or {})
        if not texts:
            continue
        if sec not in by_sec:
            by_sec[sec] = []
            order.append(sec)
        for t in texts:
            by_sec[sec].append((f" [chart {fid}] ", False))
            by_sec[sec].extend(text_runs(t))
            by_sec[sec].append((" ", False))
    total = unmatched_n = 0
    report = []
    for sec in order:
        if args.section and not sec.startswith(args.section):
            continue
        parts = by_sec[sec]
        # an exponent run is prefixed with "^" so 2 and 48.56 stay two tokens
        full, offs, pos = "", [], 0
        for t, e in parts:
            if e:
                full += "^"
                pos += 1
            offs.append((pos, pos + len(t), e))
            full += t
            pos += len(t)
        items = []
        for a, b, shown, v, dec, pct in numbers_in(full):
            exp = any(s <= a < e and ex for s, e, ex in offs)
            total += 1
            tol = 0.5 * 10 ** (-dec) + 1e-9
            ok = near(pool, v, tol)
            if not ok and pct:
                ok = near(pool, v / 100, tol / 100)
            if not ok and exp:
                ok = near(logs, v, tol)
            if not ok and not pct and not exp:
                ok = near(pool, v / 100, tol / 100) if v > 1 and dec else False
            if ok:
                continue
            ctx_a, ctx_b = max(0, a - args.context), min(len(full), b + args.context)
            ctx = " ".join(full[ctx_a:ctx_b].split())
            items.append({"number": ("2^" if exp else "") + shown, "context": ctx})
        if items:
            unmatched_n += len(items)
            num, title = col.sections.get(sec, ("", ""))
            report.append({"section": sec, "number": num, "title": title, "unmatched": items})
    for r in report:
        print(f"\n§{r['number'] or '-'} {r['section']}  {r['title']}")
        for it in r["unmatched"]:
            print(f"   {it['number']:>12}   …{it['context']}…")
    print(f"\n{unmatched_n} of {total} numbers match no value in data/*-facts.json or the datasets "
          f"({len(pool):,} source values)")
    if args.json:
        args.json.write_text(json.dumps({"total": total, "unmatched": unmatched_n,
                                         "sections": report}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
