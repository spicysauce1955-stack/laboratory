#!/usr/bin/env python3
"""Build the campaign report from content/*.md + data/*.json.

    python3 build/build.py                 # build/doc.html, build/doc.json, build/page-data.json
    python3 build/build.py --theme d00     # + reports/d00-plain.html
    python3 build/build.py --all           # + every theme in themes/
    python3 build/build.py --lenient ...   # errors become warnings (while writers are working)

The content syntax is SPEC.md "Content syntax"; build/README.md documents the output
(classes, data attributes, doc.json) and the theme contract is themes/README.md.
Requires only the system python3 with markdown_it.
"""
from __future__ import annotations

import argparse
import fnmatch
import html
import importlib.util
import json
import re
import sys
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent
KATEX_VER = "0.16.9"
KATEX_CSS = f"https://cdnjs.cloudflare.com/ajax/libs/KaTeX/{KATEX_VER}/katex.min.css"
KATEX_JS = f"https://cdnjs.cloudflare.com/ajax/libs/KaTeX/{KATEX_VER}/katex.min.js"
DEFAULT_LABELS = {"figure": "Figure", "table": "Table", "section": "Section",
                  "appendix": "Appendix", "equation": "",
                  # run-in labels of a figure's "reads" and "why" sentences (theme.json may relabel)
                  "reads": "What it shows", "why": "Why it matters"}

# Figure types: (required roles, optional roles). x/y roles may also come from x.col / y.col.
TYPES = {
    "timeseries_band": (["x", "observed"], ["expected", "lo", "hi", "aux", "facet"]),
    "interval_dots": (["label", "value"], ["lo", "hi", "group", "reference", "series"]),
    "bars": (["label"], ["value", "lo", "hi", "series", "stack", "group"]),
    "lines": (["x", "y"], ["series", "lo", "hi", "point_label", "reference"]),
    "scatter": (["x", "y"], ["series", "label", "xlo", "xhi", "ylo", "yhi"]),
    "strip": (["category", "value"], ["series"]),
    "timeline": (["label", "start", "end"], ["group", "note"]),
    "histogram": (["bin_lo", "bin_hi", "count"], ["expected"]),
}
SCALES = {"linear", "log2", "pow2", "log10", "time", "band", None}

T0, T1 = "", ""
TOKEN_RE = re.compile("([A-Z]+)(\\d+)")
BLOCK_KINDS = ("HEAD", "FIND", "FIG", "TABO", "TABC", "KF", "EQ")
BLOCK_P_RE = re.compile(r"<p>(" + "|".join(BLOCK_KINDS) + r")(\d+)</p>\n?")


def tok(kind: str, i: int) -> str:
    return f"{T0}{kind}{i}{T1}"


# ----------------------------------------------------------------------------- diagnostics
class Diag:
    def __init__(self, lenient: bool):
        self.lenient = lenient
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, msg: str, where: str = ""):
        m = f"{where}: {msg}" if where else msg
        (self.warnings if self.lenient else self.errors).append(m)

    def warn(self, msg: str, where: str = ""):
        self.warnings.append(f"{where}: {msg}" if where else msg)

    def report(self, quiet=False):
        if not quiet:
            for w in self.warnings:
                print(f"warning: {w}", file=sys.stderr)
        for e in self.errors:
            print(f"ERROR: {e}", file=sys.stderr)


# ----------------------------------------------------------------------------- inline text
INLINE_MATH_RE = re.compile(r"(?<![\\$])\$(?![\s$])((?:\\.|[^$\\\n])+?)(?<![\s\\])\$(?!\d)")
# in a pipe-table row, math never spans a cell boundary (pandoc splits cells before inline parsing)
INLINE_MATH_CELL_RE = re.compile(r"(?<![\\$])\$(?![\s$])((?:\\.|[^$\\\n|])+?)(?<![\s\\])\$(?!\d)")
XREF_RE = re.compile(r"\[\[(fig|tab|eq|sec):([^\]\s|]+)\]\]")
FNREF_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
FACTS_INLINE_RE = re.compile(r"<!--\s*facts\s*:(.*?)-->", re.S)
COMMENT_RE = re.compile(r"<!--(.*?)-->", re.S)
CODESPAN_RE = re.compile(r"(`+)(.+?)\1", re.S)
POW_RE = re.compile(
    r"(?<![\w.^\\])(\d+|[A-Za-z])\^(\{[^{}]*\}|[−-]?\d+(?:\.\d+)?|[A-Za-z](?![A-Za-z0-9]))")


def nests(tex: str) -> bool:
    """() and {} open before they close and all close (escaped \\{ \\} ignored)."""
    depth = {"(": 0, "{": 0}
    pair = {")": "(", "}": "{"}
    t = re.sub(r"\\[{}]", "", tex)
    for ch in t:
        if ch in depth:
            depth[ch] += 1
        elif ch in pair:
            depth[pair[ch]] -= 1
            if depth[pair[ch]] < 0:
                return False
    return all(v == 0 for v in depth.values())


def sub_math(rx: re.Pattern, s: str, repl) -> str:
    """Like rx.sub, but a candidate whose parentheses do not balance is not math (currency such
    as "$295, a ($)"): scanning resumes at its closing $."""
    out, pos = [], 0
    while True:
        m = rx.search(s, pos)
        if not m:
            break
        body = m.group(1)
        if not nests(body):
            out.append(s[pos:m.end() - 1])
            pos = m.end() - 1
            continue
        out.append(s[pos:m.start()])
        out.append(repl(m))
        pos = m.end()
    out.append(s[pos:])
    return "".join(out)


def pow_html(m: re.Match) -> str:
    base, exp = m.group(1), m.group(2)
    if exp.startswith("{"):
        exp = exp[1:-1]
    exp = exp.replace("-", "−") if re.fullmatch(r"-?[\d.]+", exp) else exp
    return f'{base}<sup class="c-pow">{exp}</sup>'


SKIP_TEXT_TAGS = {"code", "pre", "script", "style", "kbd", "samp"}
TAG_SPLIT_RE = re.compile(r"(<[^>]*>)")


def transform_text(h: str) -> str:
    """Apply text-level typesetting (powers) to text nodes, skipping code."""
    out, skip = [], 0
    for part in TAG_SPLIT_RE.split(h):
        if part.startswith("<"):
            m = re.match(r"<(/?)([a-zA-Z0-9]+)", part)
            if m and m.group(2).lower() in SKIP_TEXT_TAGS:
                skip += -1 if m.group(1) else (0 if part.endswith("/>") else 1)
            out.append(part)
        elif skip > 0 or "^" not in part:
            out.append(part)
        else:
            out.append(POW_RE.sub(pow_html, part))
    return "".join(out)


# ----------------------------------------------------------------------------- TeX fallback
GREEK = {"alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
         "zeta": "ζ", "eta": "η", "theta": "θ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
         "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "varphi": "φ", "chi": "χ",
         "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ",
         "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω"}
SYMBOLS = {"sum": "Σ", "prod": "Π", "int": "∫", "infty": "∞", "le": "≤", "leq": "≤", "ge": "≥",
           "geq": "≥", "pm": "±", "mp": "∓", "times": "×", "cdot": "·", "approx": "≈", "ne": "≠",
           "neq": "≠", "to": "→", "rightarrow": "→", "leftarrow": "←", "ldots": "…", "dots": "…",
           "cdots": "⋯", "in": "∈", "sim": "∼", "propto": "∝", "partial": "∂", "nabla": "∇",
           "lbrace": "{", "rbrace": "}", "{": "{", "}": "}", "%": "%", "$": "$", "#": "#",
           "&": "&", "_": "_", "|": "‖", "mid": "|", "lvert": "|", "rvert": "|", "langle": "⟨",
           "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
           "quad": " ", "qquad": "  ", ",": " ", ";": " ", ":": " ",
           "!": "", " ": " ", "colon": ":", "star": "*", "ast": "*", "circ": "∘", "prime": "′",
           "equiv": "≡", "leftrightarrow": "↔", "Rightarrow": "⇒", "forall": "∀", "exists": "∃"}
FUNCS = {"ln", "log", "exp", "min", "max", "sin", "cos", "tan", "Pr", "det", "lim", "sup", "inf",
         "arg", "deg", "dim", "gcd", "mod"}
DROP = {"left", "right", "bigl", "bigr", "Bigl", "Bigr", "big", "Big", "biggl", "biggr",
        "displaystyle", "textstyle", "limits", "nolimits"}
WRAP = {"text", "mathrm", "operatorname", "textrm", "mathit", "textit", "mathbf", "textbf",
        "boldsymbol", "mathsf", "hat", "bar", "tilde", "overline", "underline", "vec",
        "mathcal", "mbox"}
BB = {"E": "𝔼", "R": "ℝ", "N": "ℕ", "Z": "ℤ", "P": "ℙ", "Q": "ℚ", "C": "ℂ"}


class TexFallback:
    """TeX -> legible HTML text (used when KaTeX does not load)."""

    def __init__(self, s: str):
        self.s, self.i = s, 0

    def convert(self) -> str:
        return self.seq(stop=None)

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def group(self) -> str:
        self.skip_ws()
        c = self.peek()
        if c == "{":
            self.i += 1
            r = self.seq(stop="}")
            self.i += 1
            return r
        if c == "\\":
            return self.command()
        self.i += 1
        return html.escape(c.replace("-", "−"))

    def skip_ws(self):
        while self.peek() == " ":
            self.i += 1

    def command(self) -> str:
        self.i += 1
        m = re.match(r"[A-Za-z]+|.", self.s[self.i:])
        name = m.group(0) if m else ""
        self.i += len(name)
        if name in ("frac", "tfrac", "dfrac"):
            a, b = self.group(), self.group()
            return f"({a})/({b})"
        if name == "sqrt":
            return f"√({self.group()})"
        if name == "mathbb":
            g = self.group()
            return BB.get(g, g)
        if name in WRAP:
            return self.group()
        if name in DROP:
            return ""
        if name in GREEK:
            return GREEK[name]
        if name in SYMBOLS:
            return html.escape(SYMBOLS[name])
        if name in FUNCS:
            return name
        if name == "chi":
            return "χ"
        return html.escape(name)

    def seq(self, stop) -> str:
        out = []
        while self.i < len(self.s):
            c = self.peek()
            if stop and c == stop:
                break
            if c == "{":
                self.i += 1
                out.append(self.seq("}"))
                self.i += 1
            elif c == "\\":
                out.append(self.command())
            elif c in "^_":
                self.i += 1
                tag = "sup" if c == "^" else "sub"
                out.append(f"<{tag}>{self.group()}</{tag}>")
            elif c == "-":
                self.i += 1
                out.append("−")
            elif c == "&":
                self.i += 1
            elif c == "~":
                self.i += 1
                out.append(" ")
            else:
                self.i += 1
                out.append(html.escape(c))
        return "".join(out)


def tex_fallback(tex: str) -> str:
    try:
        return re.sub(r"\s+", " ", TexFallback(tex.strip()).convert()).strip()
    except Exception:
        return html.escape(tex)


# ----------------------------------------------------------------------------- html helpers
class _TextCollector(HTMLParser):
    SKIP_CLASSES = {"c-fig-label", "c-tab-label", "c-secnum", "c-eq-num", "c-xref", "c-fn-ref",
                    "c-fig-note-label"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[bool] = []
        self.parts: list[str] = []

    VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "col", "source", "area"}

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        cls = set((dict(attrs).get("class") or "").split())
        skip = tag in ("script", "style") or bool(cls & self.SKIP_CLASSES)
        self.stack.append(skip or (self.stack[-1] if self.stack else False))

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if not (self.stack and self.stack[-1]):
            self.parts.append(data)


NUM_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")  # "295," is 295: trailing punctuation is not part of it


def visible_numbers(h: str) -> Counter:
    p = _TextCollector()
    p.feed(h)
    return Counter(NUM_RE.findall(" ".join(p.parts)))


def strip_tags(h: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", h)).strip()


def attr(v) -> str:
    return html.escape(str(v), quote=True)


# ----------------------------------------------------------------------------- data
class Data:
    def __init__(self, data_dir: Path, diag: Diag):
        self.datasets: dict[str, dict] = {}
        self.figures: dict[str, dict] = {}
        self.facts: dict[str, dict] = {}
        self.runs: list[str] = []
        if not data_dir.is_dir():
            diag.warn(f"no data directory {data_dir}")
            return
        for p in sorted(data_dir.glob("*.json")):
            where = f"data/{p.name}"
            try:
                obj = json.loads(p.read_text())
            except Exception as e:  # noqa: BLE001
                diag.error(f"invalid JSON: {e}", where)
                continue
            stem = p.stem
            if stem.endswith("-figures"):
                if not isinstance(obj, list):
                    diag.error("a figures file must be a JSON list of figure specs", where)
                    continue
                for spec in obj:
                    fid = spec.get("id") if isinstance(spec, dict) else None
                    if not fid:
                        diag.error("figure spec without an id", where)
                        continue
                    if fid in self.figures:
                        diag.error(f"figure id {fid} defined twice", where)
                    spec = dict(spec)
                    spec["_file"] = where
                    self.figures[fid] = spec
            elif stem.endswith("-facts"):
                if not isinstance(obj, dict):
                    diag.error("a facts file must be a JSON object", where)
                    continue
                for k, v in obj.items():
                    if k in self.facts:
                        diag.error(f"fact id {k} defined twice", where)
                    self.facts[k] = v
            else:
                if not isinstance(obj, dict):
                    diag.error("a dataset file must be a JSON object of datasets", where)
                    continue
                for k, d in obj.items():
                    if not isinstance(d, dict) or "columns" not in d or "rows" not in d:
                        diag.error(f"dataset {k} needs 'columns' and 'rows'", where)
                        continue
                    if k in self.datasets:
                        diag.error(f"dataset id {k} defined twice", where)
                    d = dict(d)
                    d["_file"] = where
                    self.datasets[k] = d
                    if stem.endswith("-runs"):
                        self.runs.append(k)

    def fact_exists(self, fid: str) -> bool:
        if "*" in fid or "?" in fid:
            return any(fnmatch.fnmatchcase(k, fid) for k in self.facts)
        return fid in self.facts


def role_columns(spec: dict) -> dict[str, list[str]]:
    """role -> list of column names (x/y may come from the axis objects)."""
    roles = dict(spec.get("roles") or {})
    for ax in ("x", "y"):
        a = spec.get(ax)
        if ax not in roles and isinstance(a, dict) and a.get("col"):
            roles[ax] = a["col"]
    out = {}
    for r, v in roles.items():
        if r == "reference" and isinstance(v, (int, float)):
            continue
        if isinstance(v, str):
            out[r] = [v]
        elif isinstance(v, list) and all(isinstance(c, str) for c in v):
            out[r] = list(v)
    return out


def figure_columns(spec: dict) -> list[str]:
    cols: list[str] = []
    for v in role_columns(spec).values():
        cols += v
    for f in spec.get("filter") or []:
        if isinstance(f, dict) and f.get("col"):
            cols.append(f["col"])
    cols += [c for c in spec.get("table_columns") or [] if isinstance(c, str)]
    seen, out = set(), []
    for c in cols:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _filtered_rows(spec: dict, d: dict) -> list[dict]:
    cols = d["columns"]
    rows = [dict(zip(cols, r)) for r in d["rows"]]
    for f in spec.get("filter") or []:
        if not isinstance(f, dict) or not f.get("col"):
            continue
        c = f["col"]

        def keep(r, f=f, c=c):
            v = r.get(c)
            try:
                if "eq" in f:
                    return v == f["eq"]
                if "ne" in f:
                    return v != f["ne"]
                if "in" in f:
                    return v in f["in"]
                if "nin" in f:
                    return v not in f["nin"]
                if "lt" in f:
                    return v < f["lt"]
                if "lte" in f:
                    return v <= f["lte"]
                if "gt" in f:
                    return v > f["gt"]
                if "gte" in f:
                    return v >= f["gte"]
                if "notnull" in f:
                    return v is not None
            except TypeError:
                return False
            return True
        rows = [r for r in rows if keep(r)]
    return rows


def _names(spec: dict, values) -> set[str]:
    """raw values and their display names (labels / series_labels), as strings"""
    lab = spec.get("labels") or {}
    sl = spec.get("series_labels") or {}
    out = set()
    for v in values:
        if v is None:
            continue
        k = str(v) if not isinstance(v, float) or not v.is_integer() else str(int(v))
        out.add(str(v))
        out.add(k)
        for m in (lab, sl):
            if str(v) in m:
                out.add(str(m[str(v)]))
            if k in m:
                out.add(str(m[k]))
    return out


SIDES = {"e", "ne", "se", "n", "s", "nw", "w", "sw"}


def validate_reading_aids(spec: dict, d: dict | None, diag: "Diag", where: str) -> list[str]:
    """Problems with the reading-aid fields (reads, why, zones, callouts, highlight, collapse,
    labelled references, axis notes). Names are checked against the figure's filtered rows."""
    fid, t = spec.get("id"), spec.get("type")
    pr: list[str] = []
    for k in ("reads", "why"):
        v = spec.get(k)
        if v is None:
            continue
        if not isinstance(v, str) or not v.strip():
            pr.append(f"figure {fid}: {k!r} must be a non-empty string (one sentence)")
        elif re.search(r"[.!?]\s+[A-Z]", v.strip().rstrip(".")):
            diag.warn(f"figure {fid}: {k!r} reads as more than one sentence", where)
    for ax in ("x", "y", "aux_axis"):
        a = spec.get(ax)
        if isinstance(a, dict) and "note" in a and not (isinstance(a["note"], str) or a["note"] is False):
            pr.append(f"figure {fid}: {ax}.note must be a string (\"\" or false = no note)")
    if "direct_labels" in spec and (t != "lines" or not isinstance(spec["direct_labels"], bool)):
        pr.append(f"figure {fid}: direct_labels is a true/false option of lines (false = legend)")
    refs = spec.get("reference")
    for r in (refs if isinstance(refs, list) else [refs]):
        if isinstance(r, dict):
            if r.get("kind") not in ("x", "y", "value", "slope"):
                pr.append(f"figure {fid}: reference kind {r.get('kind')!r} (x, y, value or slope)")
            if "label" in r and not isinstance(r["label"], str):
                pr.append(f"figure {fid}: reference label must be a string")
    zones = spec.get("zones")
    if zones is not None:
        if not isinstance(zones, list):
            pr.append(f"figure {fid}: zones must be a list of {{axis, from, to, label}}")
            zones = []
        for i, z in enumerate(zones, 1):
            if not isinstance(z, dict):
                pr.append(f"figure {fid}: zone {i} must be an object")
                continue
            if z.get("axis", "value") not in ("x", "y", "value"):
                pr.append(f"figure {fid}: zone {i} axis {z.get('axis')!r} (x, y or value)")
            ends = [z.get("from"), z.get("to")]
            ok_end = (lambda v: v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))
                      or (t == "timeline" and isinstance(v, str)))
            if not all(ok_end(v) for v in ends) or all(v is None for v in ends):
                pr.append(f"figure {fid}: zone {i} needs numeric from/to (null = the axis end"
                          f"{'; ISO times on a timeline' if t == 'timeline' else ''})")
            if "label" in z and not isinstance(z["label"], str):
                pr.append(f"figure {fid}: zone {i} label must be a string")
    rows = _filtered_rows(spec, d) if d is not None else None
    rc = role_columns(spec)

    def colvals(role):
        cs = rc.get(role) or []
        return [r.get(cs[0]) for r in rows] if rows is not None and len(cs) == 1 else []
    ids = {
        "rows": _names(spec, colvals("label") + colvals("category")),
        "groups": _names(spec, colvals("group")),
        "facets": _names(spec, colvals("facet")),
        "series": _names(spec, colvals("series") + (colvals("stack") if len(rc.get("stack") or []) == 1 else [])),
    }
    if len(rc.get("y") or []) > 1:
        ids["series"] |= _names(spec, rc["y"])
    if len(rc.get("stack") or []) > 1:
        ids["series"] |= _names(spec, rc["stack"])
    anyname = set().union(*ids.values())
    h = spec.get("highlight")
    if h is not None and rows is not None:
        if isinstance(h, (str, int, float)) and not isinstance(h, bool):
            h = [h]
        if isinstance(h, list):
            for n in h:
                if str(n) not in anyname:
                    pr.append(f"figure {fid}: highlight {n!r} matches no series, row, group or facet "
                              f"of the chart")
        elif isinstance(h, dict):
            for k, v in h.items():
                kind = "rows" if k in ("rows", "categories", "labels") else k
                if kind in ids:
                    for n in (v if isinstance(v, list) else [v]):
                        if str(n) not in ids[kind]:
                            pr.append(f"figure {fid}: highlight {k} {n!r} matches nothing in the chart")
                elif k == "range":
                    if t != "histogram" or not (isinstance(v, list) and len(v) == 2
                                                and all(isinstance(x, (int, float)) for x in v)):
                        pr.append(f"figure {fid}: highlight range is [lo, hi] on a histogram")
                elif k not in ("label", "others"):
                    pr.append(f"figure {fid}: unknown highlight key {k!r} (series, rows, groups, "
                              f"facets, range, label, others)")
        else:
            pr.append(f"figure {fid}: highlight must be a list of names or an object")
    col = spec.get("collapse")
    if col not in (None, False):
        if t not in ("interval_dots", "bars") or not rc.get("group"):
            pr.append(f"figure {fid}: collapse needs an interval_dots or bars figure with a group role")
        else:
            names = col.get("groups", True) if isinstance(col, dict) else col
            if isinstance(names, (str, int)) and not isinstance(names, bool):
                names = [names]
            if isinstance(names, list):
                for n in names:
                    if str(n) not in ids["groups"]:
                        pr.append(f"figure {fid}: collapse group {n!r} is not a group of the chart")
            elif names is not True:
                pr.append(f"figure {fid}: collapse is true, a list of groups or {{groups, label}}")
    calls = spec.get("callouts")
    if calls is not None:
        if not isinstance(calls, list):
            pr.append(f"figure {fid}: callouts must be a list")
            calls = []
        for i, c in enumerate(calls, 1):
            if not isinstance(c, dict) or not isinstance(c.get("text"), str) or not c["text"].strip():
                pr.append(f"figure {fid}: callout {i} needs a non-empty 'text'")
                continue
            if c.get("side") is not None and str(c["side"]).lower() not in SIDES:
                pr.append(f"figure {fid}: callout {i} side {c['side']!r} (one of {', '.join(sorted(SIDES))})")
            has_x = c.get("x") is not None
            if t in ("interval_dots", "bars", "strip") and "label" not in c:
                pr.append(f"figure {fid}: callout {i} needs 'label' (the row or category it points at)")
            elif t in ("timeseries_band", "histogram") and not isinstance(c.get("x"), (int, float)):
                pr.append(f"figure {fid}: callout {i} needs a numeric 'x'")
            elif t == "lines" and not has_x and "series" not in c:
                pr.append(f"figure {fid}: callout {i} needs 'x' or 'series'")
            elif t in ("scatter", "timeline") and not has_x and "label" not in c:
                pr.append(f"figure {fid}: callout {i} needs 'label' or 'x'")
            if rows is not None and "label" in c and str(c["label"]) not in (ids["rows"] | ids["groups"]):
                pr.append(f"figure {fid}: callout {i} label {c['label']!r} is not a row of the chart")
            if rows is not None and "group" in c and str(c["group"]) not in ids["groups"]:
                pr.append(f"figure {fid}: callout {i} group {c['group']!r} is not a group of the chart")
            if rows is not None and "series" in c and str(c["series"]) not in ids["series"]:
                pr.append(f"figure {fid}: callout {i} series {c['series']!r} is not a series of the chart")
    return pr


def validate_figure(spec: dict, data: Data, diag: Diag, where: str) -> list[str]:
    """Return a list of problems (also reported through diag)."""
    problems = []
    fid = spec.get("id")
    t = spec.get("type")
    if t not in TYPES:
        problems.append(f"figure {fid}: unknown figure type {t!r} (allowed: {', '.join(TYPES)})")
    ds = spec.get("dataset")
    d = data.datasets.get(ds)
    if d is None:
        problems.append(f"figure {fid}: dataset {ds!r} not found in data/*.json")
    if t in TYPES:
        req, opt = TYPES[t]
        rc = role_columns(spec)
        roles = spec.get("roles") or {}
        for r in req:
            if r not in rc:
                problems.append(f"figure {fid} ({t}): required role {r!r} missing")
        for r in roles:
            if r not in req and r not in opt and r not in ("x", "y"):
                problems.append(f"figure {fid} ({t}): unknown role {r!r}")
        if t == "bars" and "value" not in rc and not isinstance(roles.get("stack"), list):
            problems.append(f"figure {fid} (bars): needs role 'value' or a list 'stack'")
    for ax in ("x", "y"):
        a = spec.get(ax)
        if isinstance(a, dict) and a.get("scale") not in SCALES:
            problems.append(f"figure {fid}: unknown {ax} scale {a.get('scale')!r}")
    if d is not None:
        cols = set(d["columns"])
        for c in figure_columns(spec):
            if c not in cols:
                problems.append(f"figure {fid}: column {c!r} not in dataset {ds} "
                                f"(has {', '.join(d['columns'])})")
    if not problems:
        problems += validate_reading_aids(spec, d, diag, where)
    for p in problems:
        diag.error(p, where)
    return problems


# ----------------------------------------------------------------------------- content model
class Doc:
    def __init__(self, labels: dict, diag: Diag, data: Data):
        self.labels = labels
        self.diag = diag
        self.data = data
        self.md = MarkdownIt("commonmark", {"html": True, "typographer": False})
        self.md.enable(["table", "strikethrough"])
        self.math: list[dict] = []
        self.xrefs: list[dict] = []
        self.fnrefs: list[dict] = []
        self.facts_tokens: list[list[str]] = []
        self.headings: list[dict] = []
        self.findings: list[dict] = []
        self.figures: list[dict] = []
        self.tables: list[dict] = []
        self.keyfigs: list[dict] = []
        self.equations: list[dict] = []
        self.footnote_defs: dict[tuple, dict] = {}
        self.footnote_order: list[tuple] = []
        self.meta: dict = {}
        self.disagreements: list[dict] = []
        self.ids: dict[str, str] = {}
        self.sec_counter = [0, 0, 0]
        self.appendix = False
        self.parent_unnumbered = False
        self.current_section: str | None = None
        self.facts_used: set[str] = set()

    # ------------------------------------------------------------------ id registry
    def claim(self, kind: str, id_: str, where: str):
        key = f"{kind}:{id_}"
        if key in self.ids:
            self.diag.error(f"duplicate {kind} id {id_!r} (first at {self.ids[key]})", where)
        else:
            self.ids[key] = where

    # ------------------------------------------------------------------ inline protection
    def protect_inline(self, text: str, where: str) -> str:
        """Replace inline math, xrefs, footnote refs and facts comments by tokens."""
        parts = []
        last = 0
        for m in CODESPAN_RE.finditer(text):
            parts.append((False, text[last:m.start()]))
            parts.append((True, m.group(0)))
            last = m.end()
        parts.append((False, text[last:]))
        out = []
        math_re = INLINE_MATH_CELL_RE if text.lstrip().startswith("|") else INLINE_MATH_RE
        for is_code, s in parts:
            if is_code:
                out.append(s)
                continue
            s = FACTS_INLINE_RE.sub(lambda m: self.facts_token(m.group(1), where), s)
            s = sub_math(math_re, s, lambda m: self.math_token(m.group(1), False, where))
            s = XREF_RE.sub(lambda m: self.xref_token(m.group(1), m.group(2), where), s)
            s = FNREF_RE.sub(lambda m: self.fnref_token(m.group(1), where), s)
            s = COMMENT_RE.sub(lambda m: self.inline_comment(m.group(1), where), s)
            out.append(s)
        return "".join(out)

    def inline_comment(self, body: str, where: str) -> str:
        b = body.strip()
        if re.match(r"^[A-Za-z][\w-]*\s*(:|$)", b):
            self.diag.error(f"directive <!-- {b[:40]} --> is not allowed inside a line", where)
            return f"<!--{body}-->"
        return ""  # free-text author comment

    def math_token(self, tex: str, display: bool, where: str) -> str:
        self.math.append({"tex": tex.strip(), "display": display, "where": where})
        return tok("M", len(self.math) - 1)

    def xref_token(self, kind: str, id_: str, where: str) -> str:
        self.xrefs.append({"kind": kind, "id": id_, "where": where})
        return tok("XR", len(self.xrefs) - 1)

    def fnref_token(self, label: str, where: str) -> str:
        self.fnrefs.append({"label": label, "file": where.split(":")[0], "where": where})
        return tok("FN", len(self.fnrefs) - 1)

    def facts_token(self, ids_text: str, where: str) -> str:
        ids = self.parse_fact_ids(ids_text, where)
        self.facts_tokens.append(ids)
        return tok("FACT", len(self.facts_tokens) - 1)

    def parse_fact_ids(self, ids_text: str, where: str) -> list[str]:
        ids = [x.strip() for x in re.split(r"[,\s]+", ids_text) if x.strip()]
        for fid in ids:
            self.facts_used.add(fid)
            if not self.data.fact_exists(fid):
                self.diag.warn(f"fact id {fid!r} not found in data/*-facts.json", where)
        return ids

    def inline_md(self, text: str, where: str) -> str:
        t = self.protect_inline(text, where)
        h = self.md.renderInline(t)
        return transform_text(h)

    # ------------------------------------------------------------------ headings
    def heading(self, level: int, raw: str, where: str) -> str:
        m = re.search(r"\s*\{([^{}]*)\}\s*$", raw)
        attrs = m.group(1) if m else ""
        title = raw[: m.start()] if m else raw
        title = title.strip().rstrip("#").strip()
        id_, classes = None, []
        for a in attrs.split():
            if a.startswith("#"):
                id_ = a[1:]
            elif a.startswith("."):
                classes.append(a[1:])
        if not id_:
            self.diag.error(f"heading without an id: {'#' * level} {title}  (add {{#id}})", where)
            id_ = re.sub(r"[^a-z0-9]+", "-", strip_tags(title).lower()).strip("-") or "h"
            id_ = f"auto-{id_}-{len(self.headings)}"
        if re.search(r"^\s*(\d+(\.\d+)+|\d+[.)]|[A-Z][.)])\s", title):
            self.diag.warn(f"heading text starts with a number; the build numbers headings: "
                           f"{title!r}", where)
        self.claim("sec", id_, where)
        unnumbered = "unnumbered" in classes
        number, appendix_letter = None, None
        if level == 1:
            self.appendix = "appendix" in classes
            self.parent_unnumbered = unnumbered or self.appendix
            if not unnumbered and not self.appendix:
                self.sec_counter[0] += 1
                self.sec_counter[1] = self.sec_counter[2] = 0
                number = str(self.sec_counter[0])
            elif self.appendix:
                self.sec_counter[1] = self.sec_counter[2] = 0
        elif level <= 3:
            if self.appendix:
                if not unnumbered:
                    if level == 2:
                        self.sec_counter[1] += 1
                        self.sec_counter[2] = 0
                        number = chr(64 + self.sec_counter[1])
                        appendix_letter = number
                    else:
                        self.sec_counter[2] += 1
                        number = f"{chr(64 + max(self.sec_counter[1], 1))}.{self.sec_counter[2]}"
            elif not unnumbered and not self.parent_unnumbered:
                self.sec_counter[level - 1] += 1
                for k in range(level, 3):
                    self.sec_counter[k] = 0
                number = ".".join(str(x) for x in self.sec_counter[:level])
        title_html = self.inline_md(title, where)
        h = {"id": id_, "level": level, "number": number, "title_html": title_html,
             "unnumbered": number is None, "classes": classes, "appendix": self.appendix,
             "appendix_letter": appendix_letter, "where": where, "finding": None,
             "file": where.split(":")[0]}
        self.headings.append(h)
        self.current_section = id_
        return tok("HEAD", len(self.headings) - 1)

    # ------------------------------------------------------------------ parse one file
    def parse_file(self, path: Path, rel: str) -> str:
        text = path.read_text()
        lines = text.split("\n")
        # front matter
        if lines and lines[0].strip() == "---":
            end = next((i for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")),
                       None)
            if end is None:
                self.diag.error("front matter opened with --- but never closed", f"{rel}:1")
            else:
                try:
                    import yaml  # system python has PyYAML
                    fm = yaml.safe_load("\n".join(lines[1:end])) or {}
                except Exception as e:  # noqa: BLE001
                    self.diag.error(f"front matter is not valid YAML: {e}", f"{rel}:1")
                    fm = {}
                if not isinstance(fm, dict):
                    self.diag.error("front matter must be a mapping", f"{rel}:1")
                    fm = {}
                for k, v in fm.items():
                    if k in self.meta and self.meta[k] != v:
                        self.diag.warn(f"front matter key {k!r} set twice; keeping the first",
                                       f"{rel}:1")
                    else:
                        self.meta[k] = v
                lines = [""] * (end + 1) + lines[end + 1:]
        # disagreements block (to end of file)
        for i, line in enumerate(lines):
            s = line.strip()
            if re.match(r"^<!--\s*disagreements\b", s):
                body = lines[i + 1:]
                if not re.match(r"^<!--\s*disagreements\s*-->$", s):
                    # multi-line comment form: <!-- disagreements ... -->
                    joined = "\n".join([s[s.index("disagreements") + 13:]] + body)
                    body = joined.split("-->")[0].split("\n")
                self.disagreements.append({"file": rel, "line": i + 1,
                                           "markdown": "\n".join(body).strip()})
                lines = lines[:i]
                break
        return self.preprocess(lines, rel)

    def preprocess(self, lines: list[str], rel: str) -> str:
        out: list[str] = []
        i, n = 0, len(lines)
        fence = None
        prev_kind = None          # 'heading' | 'text' | 'table' | 'object' | None
        prev_obj = None           # (kind, index) of the last block object (table/fig/eq/kf)
        pending_eq = None
        open_table = None         # index of a numbered table whose close token is pending
        in_bare_table = False

        def emit_block(t: str):
            out.extend(["", t, ""])

        def close_table():
            nonlocal open_table
            if open_table is not None:
                emit_block(tok("TABC", open_table))
                open_table = None

        while i < n:
            line = lines[i]
            where = f"{rel}:{i + 1}"
            s = line.strip()
            # fenced code
            if fence:
                out.append(line)
                if s.startswith(fence):
                    fence = None
                i += 1
                continue
            if re.match(r"^(```|~~~)", s):
                fence = s[:3]
                out.append(line)
                i += 1
                continue
            # table continuation / end
            if (open_table is not None or in_bare_table) and not s.startswith("|"):
                if open_table is not None:
                    # an optional source comment directly below the table
                    j = i
                    while j < n and not lines[j].strip():
                        j += 1
                    if j < n and re.match(r"^<!--\s*source\s*:", lines[j].strip()):
                        src, j2 = self.read_comment(lines, j)
                        body = re.sub(r"^\s*source\s*:", "", src, flags=re.S).strip()
                        self.tables[open_table]["source_html"] = self.inline_md(
                            body, f"{rel}:{j + 1}")
                        for k in range(i, j2):
                            lines[k] = ""
                        i = j2
                    close_table()
                    prev_kind, prev_obj = "object", ("table", len(self.tables) - 1)
                in_bare_table = False
                if i >= n:
                    break
                line = lines[i]
                s = line.strip()
                where = f"{rel}:{i + 1}"
            # comments (directives); may span lines
            if s.startswith("<!--"):
                body, j = self.read_comment(lines, i)
                if body is None:
                    self.diag.error("unterminated <!-- comment", where)
                    i += 1
                    continue
                rest_after = lines[j - 1].split("-->", 1)[1].strip() if j - 1 < n else ""
                if rest_after:
                    # comment followed by text on the same line: treat as inline text
                    out.append(self.protect_inline(line, where))
                    prev_kind = "text"
                    i += 1
                    continue
                handled = self.directive(body, where, out, lines, j, emit_block)
                kind = handled[0]
                if kind == "finding":
                    if prev_kind != "heading":
                        self.diag.error("<!-- finding --> must sit directly under a heading", where)
                    i = j
                    continue
                if kind == "eq":
                    pending_eq = handled[1]
                    i = j
                    continue
                if kind == "table":
                    open_table = handled[1]
                    prev_kind = "object"
                    i = j
                    # the table must follow
                    k = i
                    while k < n and not lines[k].strip():
                        k += 1
                    if k >= n or not lines[k].strip().startswith("|"):
                        self.diag.error(f"table directive {self.tables[open_table]['id']} is not "
                                        "followed by a pipe table", where)
                        close_table()
                    elif not (k + 1 < n and re.fullmatch(r"\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?",
                                                          lines[k + 1].strip())):
                        self.diag.error(f"table {self.tables[open_table]['id']}: the line after the "
                                        "header is not a delimiter row (|---|---:|)", f"{rel}:{k + 2}")
                    elif len(split_row(lines[k])) != len(split_row(lines[k + 1])):
                        self.diag.error(f"table {self.tables[open_table]['id']}: header has "
                                        f"{len(split_row(lines[k]))} cells, delimiter row "
                                        f"{len(split_row(lines[k + 1]))}", f"{rel}:{k + 1}")
                    else:
                        out.append("")
                        i = k
                    continue
                if kind == "keyfigures":
                    i = handled[1]
                    prev_kind, prev_obj = "object", ("kf", len(self.keyfigs) - 1)
                    continue
                if kind in ("figure",):
                    prev_kind, prev_obj = "object", ("figure", handled[1])
                    i = j
                    continue
                if kind == "facts":
                    ids = handled[1]
                    self.attach_facts(ids, out, prev_kind, prev_obj, where)
                    i = j
                    continue
                if kind == "source":
                    if prev_obj and prev_obj[0] == "figure" and prev_kind == "object":
                        self.figures[prev_obj[1]]["extra_source_html"] = self.inline_md(
                            handled[1], where)
                    else:
                        self.diag.error("<!-- source --> must sit directly below a table", where)
                    i = j
                    continue
                i = j  # dropped comment / error already reported
                continue
            # display math
            if s.startswith("$$"):
                tex_lines = [s[2:]]
                j = i
                if s.endswith("$$") and len(s) >= 4:
                    tex_lines = [s[2:-2]]
                    j = i + 1
                else:
                    j = i + 1
                    while j < n and not lines[j].strip().endswith("$$"):
                        tex_lines.append(lines[j])
                        j += 1
                    if j >= n:
                        self.diag.error("display math $$ never closed", where)
                        i += 1
                        continue
                    tex_lines.append(lines[j].strip()[:-2])
                    j += 1
                tex = "\n".join(tex_lines).strip()
                m_idx = len(self.math)
                self.math.append({"tex": tex, "display": True, "where": where})
                eq = {"id": pending_eq, "math": m_idx, "number": None, "where": where,
                      "section": self.current_section, "tex": tex}
                if pending_eq:
                    self.claim("eq", pending_eq, where)
                    eq["number"] = sum(1 for e in self.equations if e["number"]) + 1
                self.equations.append(eq)
                pending_eq = None
                emit_block(tok("EQ", len(self.equations) - 1))
                prev_kind, prev_obj = "object", ("eq", len(self.equations) - 1)
                i = j
                continue
            if pending_eq and s:
                self.diag.error(f"<!-- eq: {pending_eq} --> is not followed by a $$ block", where)
                pending_eq = None
            # headings
            m = re.match(r"^(#{1,6})\s+(.*)$", line)
            if m:
                emit_block(self.heading(len(m.group(1)), m.group(2), where))
                prev_kind, prev_obj = "heading", None
                i += 1
                continue
            # footnote definitions
            m = re.match(r"^\[\^([^\]\s]+)\]:\s*(.*)$", line)
            if m:
                body = [m.group(2)]
                j = i + 1
                while j < n and (lines[j].startswith("    ") or lines[j].startswith("\t")):
                    body.append(lines[j].strip())
                    j += 1
                key = (rel, m.group(1))
                if key in self.footnote_defs:
                    self.diag.error(f"footnote [^{m.group(1)}] defined twice", where)
                self.footnote_defs[key] = {"text": " ".join(body), "where": where,
                                           "section": self.current_section}
                i = j
                continue
            # tables (bare)
            if s.startswith("|") and open_table is None and not in_bare_table:
                in_bare_table = True
                self.diag.warn("pipe table without a <!-- table: ID | caption --> directive "
                               "(rendered unnumbered)", where)
            if s:
                out.append(self.protect_inline(line, where))
                prev_kind = "table" if s.startswith("|") else "text"
                if not s.startswith("|"):
                    prev_obj = None
            else:
                out.append(line)
            i += 1
        if open_table is not None:
            close_table()
        if pending_eq:
            self.diag.error(f"<!-- eq: {pending_eq} --> at end of file without a $$ block", rel)
        return "\n".join(out) + "\n"

    @staticmethod
    def read_comment(lines, i):
        """Return (comment body, index after the comment's last line)."""
        s = lines[i].strip()
        start = s.index("<!--") + 4
        if "-->" in s[start:]:
            return s[start:s.index("-->", start)], i + 1
        body = [s[start:]]
        j = i + 1
        while j < len(lines):
            if "-->" in lines[j]:
                body.append(lines[j].split("-->", 1)[0])
                return "\n".join(body), j + 1
            body.append(lines[j])
            j += 1
        return None, i + 1

    def attach_facts(self, ids, out, prev_kind, prev_obj, where):
        if prev_kind == "object" and prev_obj:
            kind, idx = prev_obj
            target = {"table": self.tables, "figure": self.figures, "eq": self.equations,
                      "kf": self.keyfigs}[kind][idx]
            target.setdefault("facts", []).extend(ids)
            return
        # attach to the previous text line (paragraph or list item)
        for k in range(len(out) - 1, -1, -1):
            if out[k].strip():
                if TOKEN_RE.fullmatch(out[k].strip()) and out[k].strip()[1:5] == "HEAD":
                    break
                self.facts_tokens.append(ids)
                t = tok("FACT", len(self.facts_tokens) - 1)
                line = out[k].rstrip()
                if prev_kind == "table" and line.endswith("|"):
                    out[k] = line[:-1].rstrip() + " " + t + " |"   # into the last cell
                else:
                    out[k] = line + " " + t
                return
        self.diag.error("<!-- facts --> with nothing above it to attach to", where)

    def directive(self, body, where, out, lines, j, emit_block):
        b = body.strip()
        m = re.match(r"^([A-Za-z][\w-]*)\s*(?::(.*))?$", b, re.S)
        if not m:
            return ("comment",)  # free-text author comment: dropped
        name, arg = m.group(1).lower(), (m.group(2) or "").strip()
        if name == "finding":
            if not self.headings:
                self.diag.error("finding before any heading", where)
                return ("finding",)
            h = self.headings[-1]
            if h["finding"]:
                self.diag.error(f"second finding under heading {h['id']}", where)
            h["finding"] = self.inline_md(arg, where)
            self.findings.append({"section": h["id"], "html": h["finding"]})
            emit_block(tok("FIND", len(self.headings) - 1))
            return ("finding",)
        if name == "figure":
            fid = arg.strip()
            self.claim("fig", fid, where)
            fig = {"id": fid, "where": where, "section": self.current_section,
                   "number": len(self.figures) + 1}
            self.figures.append(fig)
            emit_block(tok("FIG", len(self.figures) - 1))
            return ("figure", len(self.figures) - 1)
        if name == "table":
            if "|" in arg:
                tid, cap = arg.split("|", 1)
            else:
                tid, cap = arg, ""
                self.diag.error(f"table {tid.strip()} has no caption (<!-- table: ID | "
                                "caption -->)", where)
            tid = tid.strip()
            self.claim("tab", tid, where)
            t = {"id": tid, "caption_html": self.inline_md(" ".join(cap.split()), where),
                 "number": len(self.tables) + 1, "where": where,
                 "section": self.current_section, "source_html": None}
            # read the header row for doc.json
            k = j
            while k < len(lines) and not lines[k].strip():
                k += 1
            rows = []
            while k < len(lines) and lines[k].strip().startswith("|"):
                rows.append(split_row(lines[k]))
                k += 1
            t["columns"] = [strip_tags(self.md.renderInline(c)) for c in rows[0]] if rows else []
            t["rows"] = max(0, len(rows) - 2)
            self.tables.append(t)
            emit_block(tok("TABO", len(self.tables) - 1))
            return ("table", len(self.tables) - 1)
        if name == "keyfigures":
            k = j
            while k < len(lines) and not lines[k].strip():
                k += 1
            rows = []
            first = k
            while k < len(lines) and lines[k].strip().startswith("|"):
                rows.append(split_row(lines[k]))
                k += 1
            if len(rows) < 3:
                self.diag.error("<!-- keyfigures --> must sit directly above a pipe table "
                                "Quantity | Value | Basis", where)
                return ("keyfigures", k)
            head = [c.strip().lower() for c in rows[0]]
            if head[:3] != ["quantity", "value", "basis"]:
                self.diag.error(f"key figures table needs columns Quantity | Value | Basis, "
                                f"got {' | '.join(rows[0])}", where)
            items = []
            for r_i, r in enumerate(rows[2:]):
                r = (r + ["", "", ""])[:3]
                wl = f"{where.split(':')[0]}:{first + 3 + r_i}"
                items.append({"quantity_html": self.inline_md(r[0], wl),
                              "value_html": self.inline_md(r[1], wl),
                              "basis": strip_tags(self.md.renderInline(r[2])).strip()})
            self.keyfigs.append({"items": items, "where": where,
                                 "section": self.current_section})
            emit_block(tok("KF", len(self.keyfigs) - 1))
            return ("keyfigures", k)
        if name == "eq":
            if not arg:
                self.diag.error("<!-- eq: id --> needs an id", where)
            return ("eq", arg or None)
        if name == "facts":
            return ("facts", self.parse_fact_ids(arg, where))
        if name == "source":
            return ("source", arg)
        if name == "disagreements":
            return ("comment",)
        self.diag.error(f"unknown directive <!-- {name}: ... -->", where)
        return ("unknown",)

    # ------------------------------------------------------------------ assembly
    def render(self, md_text: str) -> str:
        h = self.md.render(md_text)
        h = transform_text(h)
        h = h.replace("<blockquote>", '<blockquote class="c-note">')
        h = re.sub(r'<(th|td) style="text-align:right">', r'<\1 class="c-num">', h)
        h = re.sub(r'<(th|td) style="text-align:center">', r'<\1 class="c-center">', h)
        h = re.sub(r'<(th|td) style="text-align:left">', r'<\1 class="c-left">', h)
        h = re.sub(r"<(td|th)( class=\"([^\"]*)\")?>(.*?)</\1>", nowrap_cell, h, flags=re.S)
        h = h.replace("<table>", '<div class="c-scroll"><table class="c-table">')
        h = h.replace("</table>", "</table></div>")
        h = h.replace("<ul>", '<ul class="c-list">').replace("<ol>", '<ol class="c-list">')
        # block tokens + section nesting
        out, pos, open_levels = [], 0, []
        for m in BLOCK_P_RE.finditer(h):
            out.append(h[pos:m.start()])
            pos = m.end()
            kind, idx = m.group(1), int(m.group(2))
            if kind == "HEAD":
                hd = self.headings[idx]
                while open_levels and open_levels[-1] >= hd["level"]:
                    out.append("</section>\n")
                    open_levels.pop()
                open_levels.append(hd["level"])
                out.append(self.section_open(hd))
                out.append(self.heading_html(hd))
            else:
                out.append(self.block_html(kind, idx))
        out.append(h[pos:])
        out.extend("</section>\n" for _ in open_levels)
        h = "".join(out)
        h = self.apply_facts_tokens(h)
        return h

    def section_open(self, hd):
        a = [f'class="c-section c-level-{hd["level"]}'
             + (" c-appendix" if hd["appendix"] else "")
             + "".join(f" c-sec-{attr(c)}" for c in hd["classes"]) + '"',
             f'data-section="{attr(hd["id"])}"', f'data-level="{hd["level"]}"']
        if hd["number"]:
            a.append(f'data-number="{attr(hd["number"])}"')
        return f"<section {' '.join(a)}>\n"

    def heading_html(self, hd):
        lv = min(hd["level"], 6)
        num = (f'<span class="c-secnum">{attr(hd["number"])}</span> '
               if hd["number"] else "")
        cls = f"c-h c-h{lv}" + (" c-unnumbered" if not hd["number"] else "")
        dn = f' data-number="{attr(hd["number"])}"' if hd["number"] else ""
        return (f'<h{lv} id="{attr(hd["id"])}" class="{cls}" data-level="{hd["level"]}"{dn}>'
                f'{num}<span class="c-title">{hd["title_html"]}</span></h{lv}>\n')

    def facts_attr(self, obj) -> str:
        f = obj.get("facts")
        return f' data-facts="{attr(" ".join(f))}"' if f else ""

    def block_html(self, kind, idx) -> str:
        L = self.labels
        if kind == "FIND":
            hd = self.headings[idx]
            return f'<p class="c-finding" data-for="{attr(hd["id"])}">{hd["finding"]}</p>\n'
        if kind == "TABO":
            t = self.tables[idx]
            lab = f'{L["table"]} {t["number"]}'.strip()
            return (f'<figure class="c-tablefig" id="tab-{attr(t["id"])}" '
                    f'data-table="{attr(t["id"])}" data-number="{t["number"]}" '
                    f'data-label="{attr(lab)}" data-section="{attr(t["section"] or "")}"'
                    f'{self.facts_attr(t)}>\n'
                    f'<figcaption class="c-tab-caption" data-label="{attr(lab)}">'
                    f'<span class="c-tab-label">{html.escape(lab)}</span> '
                    f'<span class="c-tab-text">{t["caption_html"]}</span></figcaption>\n')
        if kind == "TABC":
            t = self.tables[idx]
            src = (f'<p class="c-tab-source">{t["source_html"]}</p>\n'
                   if t.get("source_html") else "")
            return f"{src}</figure>\n"
        if kind == "KF":
            kf = self.keyfigs[idx]
            rows = "".join(
                f'<div class="c-kf" data-basis="{attr(it["basis"].lower())}">'
                f'<dt class="c-kf-quantity">{it["quantity_html"]}</dt>'
                f'<dd class="c-kf-value">{it["value_html"]}</dd>'
                f'<dd class="c-kf-basis">{html.escape(it["basis"])}</dd></div>\n'
                for it in kf["items"])
            return f'<dl class="c-keyfigures"{self.facts_attr(kf)}>\n{rows}</dl>\n'
        if kind == "EQ":
            e = self.equations[idx]
            m = self.math[e["math"]]
            body = self.math_html(m)
            if e["number"]:
                return (f'<div class="c-eq" id="eq-{attr(e["id"])}" data-eq="{attr(e["id"])}" '
                        f'data-number="{e["number"]}"{self.facts_attr(e)}>'
                        f'<div class="c-eq-body">{body}</div>'
                        f'<span class="c-eq-num">({e["number"]})</span></div>\n')
            return (f'<div class="c-eq c-eq-unnumbered"{self.facts_attr(e)}>'
                    f'<div class="c-eq-body">{body}</div></div>\n')
        if kind == "FIG":
            return self.figure_html(self.figures[idx])
        return ""

    def figure_html(self, fig) -> str:
        L = self.labels
        fid = fig["id"]
        spec = self.data.figures.get(fid)
        lab = f'{L["figure"]} {fig["number"]}'.strip()
        if spec is None:
            self.diag.error(f"figure {fid} placed but not defined in data/*-figures.json",
                            fig["where"])
            return (f'<figure class="c-figure c-missing" id="fig-{attr(fid)}" '
                    f'data-figure="{attr(fid)}" data-number="{fig["number"]}">'
                    f'<div class="c-chart-error" role="alert">Figure {html.escape(fid)}: no spec '
                    f'in data/*-figures.json.</div></figure>\n')
        problems = validate_figure(spec, self.data, self.diag, spec["_file"])
        fig["problems"] = problems
        w = spec["_file"]
        title = self.inline_md(spec.get("title") or "", w)
        headline = self.inline_md(spec.get("headline") or "", w)
        caption = self.inline_md(spec.get("caption") or "", w)
        source = self.inline_md(spec.get("source") or "", w)
        reads = self.inline_md(spec.get("reads") or "", w) if isinstance(spec.get("reads"), str) else ""
        why = self.inline_md(spec.get("why") or "", w) if isinstance(spec.get("why"), str) else ""
        fig.update({"title_html": title, "headline_html": headline, "caption_html": caption,
                    "source_html": source, "reads_html": reads, "why_html": why,
                    "type": spec.get("type"), "dataset": spec.get("dataset")})
        for fid_ in spec.get("facts") or []:
            fig.setdefault("facts", []).append(fid_)
        extra = fig.get("extra_source_html")
        parts = [
            f'<figure class="c-figure" id="fig-{attr(fid)}" data-figure="{attr(fid)}" '
            f'data-number="{fig["number"]}" data-type="{attr(spec.get("type"))}" '
            f'data-dataset="{attr(spec.get("dataset"))}" data-label="{attr(lab)}" '
            f'data-section="{attr(fig["section"] or "")}"{self.facts_attr(fig)}>',
            '<header class="c-fig-head">',
            f'<p class="c-fig-title"><span class="c-fig-label c-fig-label-head">'
            f'{html.escape(lab)}</span> <span class="c-fig-title-text">{title}</span></p>',
            f'<p class="c-fig-headline">{headline}</p>' if headline else "",
            "</header>",
            # what it shows: between the title and the chart (a theme may move it into its caption)
            (f'<p class="c-fig-reads"><span class="c-fig-note-label c-fig-reads-label">'
             f'{html.escape(L.get("reads") or "")}</span> <span class="c-fig-reads-text">{reads}'
             f'</span></p>') if reads else "",
            f'<div class="c-chart" data-figure="{attr(fid)}"><p class="c-chart-fallback">'
            f'Chart drawn by script.</p></div>',
            # why it matters: right after the chart, before the caption's method detail
            (f'<p class="c-fig-why"><span class="c-fig-note-label c-fig-why-label">'
             f'{html.escape(L.get("why") or "")}</span> <span class="c-fig-why-text">{why}'
             f'</span></p>') if why else "",
            f'<figcaption class="c-fig-caption" data-label="{attr(lab)}">'
            f'<span class="c-fig-label c-fig-label-cap">{html.escape(lab)}</span> '
            f'<span class="c-fig-caption-text">{caption}</span></figcaption>',
            f'<p class="c-fig-source">{source}</p>' if source else "",
            f'<p class="c-fig-source">{extra}</p>' if extra else "",
            "</figure>\n"]
        return "\n".join(p for p in parts if p)

    def apply_facts_tokens(self, h: str) -> str:
        block_open = re.compile(
            r"<(p|li|td|th|blockquote|figure|dd|dt|h[1-6]|div|section|table|figcaption)\b"
            r"([^>]*)>")
        tok_re = re.compile("\ue000FACT(\\d+)\ue001")
        while True:  # fresh search each time: every edit shifts the offsets after it
            m = tok_re.search(h)
            if not m:
                break
            ids = self.facts_tokens[int(m.group(1))]
            start, end = m.start(), m.end()
            if start > 0 and h[start - 1] == " ":
                start -= 1
            h = h[:start] + h[end:]
            opens = list(block_open.finditer(h, 0, start))
            if not opens:
                continue
            o = opens[-1]
            tag_attrs = o.group(2)
            fm = re.search(r'data-facts="([^"]*)"', tag_attrs)
            if fm:
                new_attrs = tag_attrs.replace(
                    fm.group(0), f'data-facts="{attr(fm.group(1) + " " + " ".join(ids))}"')
            else:
                new_attrs = f'{tag_attrs} data-facts="{attr(" ".join(ids))}"'
            h = h[:o.start()] + f"<{o.group(1)}{new_attrs}>" + h[o.end():]
        return h

    def math_html(self, m) -> str:
        cls = "c-math c-math-display" if m["display"] else "c-math"
        return (f'<span class="{cls}" data-tex="{attr(m["tex"])}">'
                f'{tex_fallback(m["tex"])}</span>')

    # ------------------------------------------------------------------ token resolution
    def resolve_tokens(self, h: str) -> str:
        sections = {hd["id"]: hd for hd in self.headings}
        figs = {f["id"]: f for f in self.figures}
        tabs = {t["id"]: t for t in self.tables}
        eqs = {e["id"]: e for e in self.equations if e["id"]}
        L = self.labels

        def sub(m):
            kind, idx = m.group(1), int(m.group(2))
            if kind == "M":
                return self.math_html(self.math[idx])
            if kind == "XR":
                x = self.xrefs[idx]
                k, i_ = x["kind"], x["id"]
                text, href = None, None
                if k == "fig" and i_ in figs:
                    text, href = f'{L["figure"]} {figs[i_]["number"]}', f"#fig-{i_}"
                elif k == "tab" and i_ in tabs:
                    text, href = f'{L["table"]} {tabs[i_]["number"]}', f"#tab-{i_}"
                elif k == "eq" and i_ in eqs and eqs[i_]["number"]:
                    text, href = f'({eqs[i_]["number"]})', f"#eq-{i_}"
                elif k == "sec" and i_ in sections:
                    hd = sections[i_]
                    if hd["number"] and hd["appendix"]:
                        text = f'{L["appendix"]} {hd["number"]}'
                    elif hd["number"]:
                        text = f'{L["section"]} {hd["number"]}'
                    else:
                        text = strip_tags(hd["title_html"])
                    href = f"#{i_}"
                if text is None:
                    self.diag.error(f"unresolved cross-reference [[{k}:{i_}]]", x["where"])
                    return (f'<span class="c-xref c-unresolved" data-xref="{attr(k)}:{attr(i_)}">'
                            f'[[{html.escape(k)}:{html.escape(i_)}]]</span>')
                return (f'<a class="c-xref" data-xref="{attr(k)}:{attr(i_)}" '
                        f'href="{attr(href)}">{html.escape(text.strip())}</a>')
            if kind == "FN":
                r = self.fnrefs[idx]
                key = (r["file"], r["label"])
                if key not in self.footnote_defs:
                    self.diag.error(f"footnote [^{r['label']}] has no definition", r["where"])
                    return f'<sup class="c-fn-ref c-unresolved">[^{html.escape(r["label"])}]</sup>'
                if key not in self.footnote_order:
                    self.footnote_order.append(key)
                num = self.footnote_order.index(key) + 1
                fid = f"fn-{num}"
                first = sum(1 for rr in self.fnrefs[:idx]
                            if (rr["file"], rr["label"]) == key) == 0
                rid = f' id="fnref-{num}"' if first else ""
                return (f'<sup class="c-fn-ref" data-fn="{num}"><a href="#{fid}"{rid}>{num}</a>'
                        f'</sup>')
            return m.group(0)

        for _ in range(3):  # tokens can contain tokens (math inside headings, etc.)
            h2 = TOKEN_RE.sub(sub, h)
            if h2 == h:
                break
            h = h2
        return h

    def footnotes_html(self) -> str:
        if not self.footnote_order:
            return ""
        items = []
        for num, key in enumerate(self.footnote_order, 1):
            d = self.footnote_defs[key]
            body = self.resolve_tokens(self.inline_md(d["text"], d["where"]))
            items.append(f'<li id="fn-{num}" class="c-fn" data-fn="{num}" '
                         f'data-section="{attr(d["section"] or "")}">{body} '
                         f'<a class="c-fn-back" href="#fnref-{num}" aria-label="back to text">'
                         f'↩</a></li>')
        for key, d in self.footnote_defs.items():
            if key not in self.footnote_order:
                self.diag.warn(f"footnote [^{key[1]}] defined but never referenced", d["where"])
        return ('<section class="c-footnotes" data-section="footnotes">\n<ol>\n'
                + "\n".join(items) + "\n</ol>\n</section>\n")


def nowrap_cell(m: re.Match) -> str:
    """Short cells and cells without spaces (run ids, ranges) do not wrap; the table scrolls."""
    tag, cls, inner = m.group(1), (m.group(3) or ""), m.group(4)
    text = strip_tags(inner)
    if "c-num" not in cls.split() and text and (len(text) <= 20 or not re.search(r"\s", text)):
        cls = (cls + " c-nw").strip()
    c = f' class="{cls}"' if cls else ""
    return f"<{tag}{c}>{inner}</{tag}>"


def split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, esc = [], [], False
    for ch in s:
        if ch == "|" and not esc:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        esc = ch == "\\" and not esc
    cells.append("".join(cur).strip())
    return cells


# ----------------------------------------------------------------------------- the whole build
DEFAULT_META = {"title": "Campaign report", "subtitle": None}


def build_doc(content_dir: Path, data: Data, diag: Diag, labels: dict):
    doc = Doc(labels, diag, data)
    files = sorted(content_dir.glob("*.md")) if content_dir.is_dir() else []
    if not files:
        diag.warn(f"no content files in {content_dir}")
    chunks = []
    for p in files:
        rel = f"content/{p.name}"
        chunks.append(doc.parse_file(p, rel))
    body = doc.render("\n".join(chunks))
    meta = {**DEFAULT_META, **doc.meta}
    titleblock = titleblock_html(doc, meta)
    footnotes = doc.footnotes_html()
    body = doc.resolve_tokens(body)
    titleblock = doc.resolve_tokens(titleblock)
    footnotes = doc.resolve_tokens(footnotes)
    # figure specs placed / unplaced
    placed = {f["id"] for f in doc.figures}
    for fid, spec in data.figures.items():
        if fid not in placed:
            diag.warn(f"figure {fid} is defined but not placed in any content file",
                      spec["_file"])
    # every numbered table must have rendered as a table
    for t in doc.tables:
        m = re.search(r'<figure class="c-tablefig" id="tab-' + re.escape(t["id"]) + r'".*?</figure>',
                      body, re.S)
        if m and "<table" not in m.group(0):
            diag.error(f"table {t['id']} did not render as a table (a row with a different number "
                       "of cells, or math/markup swallowing a |?)", t["where"])
    # leftover checks
    leftover_checks(body + titleblock + footnotes, diag)
    return doc, meta, titleblock, body, footnotes


def leftover_checks(h: str, diag: Diag):
    text = re.sub(r"<(script|style)\b.*?</\1>", "", h, flags=re.S)
    if T0 in text or T1 in text:
        for m in re.finditer("([A-Z]+)(\\d+)", text):
            diag.error(f"internal token {m.group(1)}{m.group(2)} left in the output "
                       "(a directive inside a paragraph?)")
    for m in re.finditer(r"<!--(.*?)-->", text, re.S):
        diag.error(f"leftover directive/comment in output: <!--{m.group(1)[:60]}-->")
    plain = re.sub(r"<[^>]+>", " ", text)
    plain = re.sub(r'class="c-xref c-unresolved"', "", plain)
    for m in re.finditer(r"\[\[[^\]]*\]\]", plain):
        if "c-unresolved" in text and m.group(0) in text:
            continue  # already reported as unresolved cross-reference
        diag.error(f"leftover [[...]] in output: {m.group(0)[:60]}")
    for m in re.finditer(r"\{#[\w-]+[^}]*\}", plain):
        diag.error(f"leftover heading attribute in output: {m.group(0)[:60]}")
    for m in re.finditer(r"<p[^>]*>\s*(\|[^<]{0,80})", text):
        if m.group(1).count("|") >= 3:
            diag.error(f"pipe-table text left as a paragraph: {m.group(1)[:70]}")


def titleblock_html(doc: Doc, meta: dict) -> str:
    def il(v):
        return doc.inline_md(str(v), "content/00-front.md (front matter)")
    parts = ['<header class="c-titleblock">',
             f'<h1 class="c-doc-title">{il(meta.get("title") or "")}</h1>']
    if meta.get("subtitle"):
        parts.append(f'<p class="c-doc-subtitle">{il(meta["subtitle"])}</p>')
    authors = meta.get("authors") or meta.get("author")
    if authors:
        if isinstance(authors, list):
            authors = ", ".join(str(a) for a in authors)
        parts.append(f'<p class="c-doc-authors">{il(authors)}</p>')
    if meta.get("date"):
        parts.append(f'<p class="c-doc-date">{il(meta["date"])}</p>')
    rows = meta.get("meta") or []
    if isinstance(rows, dict):
        rows = [{"label": k, "value": v} for k, v in rows.items()]
    if rows:
        parts.append('<dl class="c-doc-meta">')
        for r in rows:
            if isinstance(r, dict) and "label" in r:
                parts.append(f'<div class="c-doc-meta-row" data-key="{attr(r.get("key", ""))}">'
                             f'<dt>{il(r["label"])}</dt><dd>{il(r.get("value", ""))}</dd></div>')
        parts.append("</dl>")
    if meta.get("abstract"):
        parts.append(f'<div class="c-doc-abstract">{doc.md.render(str(meta["abstract"]))}</div>')
    parts.append("</header>\n")
    return "\n".join(parts)


def toc_html(doc: Doc, max_level=2) -> str:
    items, cur = [], 0
    for hd in doc.headings:
        if hd["level"] > max_level:
            continue
        lv = hd["level"]
        while cur < lv:
            items.append('<ol class="c-toc-list">' if cur == 0 else '<ol class="c-toc-sub">')
            cur += 1
        while cur > lv:
            items.append("</ol>")
            cur -= 1
        num = f'<span class="c-secnum">{attr(hd["number"])}</span> ' if hd["number"] else ""
        items.append(f'<li data-level="{lv}"><a href="#{attr(hd["id"])}">{num}'
                     f'<span class="c-title">{doc.resolve_tokens(hd["title_html"])}</span></a>'
                     f'</li>')
    while cur > 0:
        items.append("</ol>")
        cur -= 1
    return '<nav class="c-toc" aria-label="Contents">\n' + "\n".join(items) + "\n</nav>\n"


def doc_json(doc: Doc, meta: dict, data: Data) -> dict:
    R = doc.resolve_tokens
    secs = []
    for hd in doc.headings:
        secs.append({"id": hd["id"], "number": hd["number"], "level": hd["level"],
                     "title": strip_tags(R(hd["title_html"])), "title_html": R(hd["title_html"]),
                     "finding": strip_tags(R(hd["finding"])) if hd["finding"] else None,
                     "finding_html": R(hd["finding"]) if hd["finding"] else None,
                     "unnumbered": hd["unnumbered"], "appendix": hd["appendix"],
                     "classes": hd["classes"], "file": hd["file"]})
    figs = []
    for f in doc.figures:
        spec = data.figures.get(f["id"], {})
        figs.append({"id": f["id"], "number": f["number"], "section": f["section"],
                     "type": spec.get("type"), "dataset": spec.get("dataset"),
                     "title": strip_tags(R(f.get("title_html", ""))),
                     "headline": strip_tags(R(f.get("headline_html", ""))),
                     "caption": strip_tags(R(f.get("caption_html", ""))),
                     "reads": strip_tags(R(f.get("reads_html", ""))),
                     "why": strip_tags(R(f.get("why_html", ""))),
                     "reads_html": R(f.get("reads_html", "")),
                     "why_html": R(f.get("why_html", "")),
                     "source": strip_tags(R(f.get("source_html", ""))),
                     "link": spec.get("link"), "x_col": (spec.get("x") or {}).get("col"),
                     "problems": f.get("problems", [])})
    tabs = [{"id": t["id"], "number": t["number"], "section": t["section"],
             "caption": strip_tags(R(t["caption_html"])), "columns": t["columns"],
             "rows": t["rows"], "source": strip_tags(R(t["source_html"] or ""))}
            for t in doc.tables]
    kfs = []
    for kf in doc.keyfigs:
        for it in kf["items"]:
            kfs.append({"quantity": strip_tags(R(it["quantity_html"])),
                        "value": strip_tags(R(it["value_html"])),
                        "value_html": R(it["value_html"]), "basis": it["basis"],
                        "section": kf["section"]})
    eqs = [{"id": e["id"], "number": e["number"], "tex": e["tex"], "section": e["section"]}
           for e in doc.equations]
    dis = []
    for d in doc.disagreements:
        dis.append({"file": d["file"], "line": d["line"], "markdown": d["markdown"],
                    "html": doc.md.render(d["markdown"])})
    return {"metadata": {k: v for k, v in meta.items()}, "sections": secs, "figures": figs,
            "tables": tabs, "keyfigures": kfs, "equations": eqs,
            "footnotes": len(doc.footnote_order), "disagreements": dis,
            "facts_referenced": sorted(doc.facts_used),
            "runs_datasets": data.runs,
            "counts": {"sections": len(secs), "figures": len(figs), "tables": len(tabs),
                       "equations": sum(1 for e in eqs if e["number"]),
                       "keyfigures": len(kfs)}}


def page_data(doc: Doc, data: Data) -> dict:
    used: dict[str, list[str]] = {}
    figs = {}
    for f in doc.figures:
        spec = data.figures.get(f["id"])
        if not spec:
            continue
        s = {k: v for k, v in spec.items() if not k.startswith("_")}
        s["number"] = f["number"]
        s["label"] = f'{doc.labels["figure"]} {f["number"]}'.strip()
        figs[f["id"]] = s
        ds = spec.get("dataset")
        if ds in data.datasets:
            cols = used.setdefault(ds, [])
            for c in figure_columns(spec):
                if c in data.datasets[ds]["columns"] and c not in cols:
                    cols.append(c)
    datasets = {}
    for ds, cols in used.items():
        d = data.datasets[ds]
        idx = [d["columns"].index(c) for c in cols]
        datasets[ds] = {"columns": cols, "rows": [[r[i] if i < len(r) else None for i in idx]
                                                  for r in d["rows"]]}
    return {"datasets": datasets, "figures": figs}


# ----------------------------------------------------------------------------- themes
def find_theme(themes_dir: Path, name: str) -> Path | None:
    if (themes_dir / name).is_dir():
        return themes_dir / name
    c = sorted(p for p in themes_dir.glob(f"{name}-*") if p.is_dir())
    return c[0] if c else None


def inline_script(js: str) -> str:
    """Wrap JS for inlining: block scope, and nothing that ends or confuses a <script>."""
    js = re.sub(r"</(script)", r"<\\/\1", js, flags=re.I).replace("<!--", "<\\!--")
    return "<script>{\n" + js + "\n}</script>"


def json_for_script(obj) -> str:
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return s.replace("</", "<\\/").replace("<!--", "<\\!--")


def check_hosting(page: str, name: str, diag: Diag):
    w = f"reports/{name}.html"
    if not page.startswith("<!DOCTYPE html>"):
        diag.error("report must start with <!DOCTYPE html>", w)
    head = page.split("</head>", 1)[0]
    if 'name="viewport"' not in head:
        diag.error("missing viewport meta", w)
    m = re.search(r"<title>(.*?)</title>\s*<meta name=\"claude:search\" content=\"([^\"]*)\"",
                  head, re.S)
    if not m:
        diag.error('<title> must be followed directly by <meta name="claude:search" ...>', w)
    elif len(html.unescape(m.group(2))) >= 600:
        diag.error(f"claude:search content is {len(m.group(2))} chars (must be < 600)", w)
    for m in re.finditer(r"<(script|link)\b[^>]*(?:src|href)=\"(https?:[^\"]+)\"", page):
        url = m.group(2)
        if not re.match(r"https://(cdnjs\.cloudflare\.com|fonts\.googleapis\.com|"
                        r"fonts\.gstatic\.com)(/|$)", url):
            diag.error(f"remote resource not allowed: {url}", w)
    if re.search(r"<iframe\b", page, re.I):
        diag.error("iframes are not allowed", w)
    if re.search(r"<img\b[^>]*src=\"https?:", page, re.I):
        diag.error("remote images are not allowed", w)
    if re.search(r"\balert\s*\(|window\.print\s*\(", page):
        diag.error("alert()/print() not allowed", w)
    if "{{" in re.sub(r"<script\b.*?</script>", "", page, flags=re.S):
        left = re.findall(r"\{\{[A-Z_]+\}\}", page)
        if left:
            diag.error(f"unfilled shell placeholders: {sorted(set(left))}", w)


def build_theme(tdir: Path, args, data: Data, diag: Diag) -> Path | None:
    theme = {}
    tj = tdir / "theme.json"
    if tj.exists():
        try:
            theme = json.loads(tj.read_text())
        except Exception as e:  # noqa: BLE001
            diag.error(f"invalid theme.json: {e}", str(tj))
    labels = {**DEFAULT_LABELS, **(theme.get("labels") or {})}
    tdiag = Diag(diag.lenient)
    doc, meta, titleblock, body, footnotes = build_doc(args.content, data, tdiag, labels)
    dj = doc_json(doc, meta, data)
    doc_html = titleblock + body + footnotes
    # transform hook
    tr = tdir / "transform.py"
    if tr.exists():
        spec = importlib.util.spec_from_file_location(f"theme_transform_{tdir.name}", tr)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        before = visible_numbers(doc_html)
        doc_html = mod.transform(doc_html, dj)
        after = visible_numbers(doc_html)
        if before != after:
            lost = before - after
            added = after - before
            diag.error(f"transform.py changed the numbers in the text: removed "
                       f"{dict(lost) or '{}'} added {dict(added) or '{}'}", str(tr))
    shell_p = tdir / "shell.html"
    if not shell_p.exists():
        diag.error("theme has no shell.html", str(tdir))
        return None
    shell = shell_p.read_text()
    css = (args.build / "charts.css").read_text() + "\n" + (
        (tdir / "theme.css").read_text() if (tdir / "theme.css").exists() else "")
    charts_js = (args.build / "charts.js").read_text()
    genre = (tdir / "genre.js").read_text() if (tdir / "genre.js").exists() else ""
    pdata = page_data(doc, data)
    has_math = bool(doc.math) or "c-math" in doc_html
    search = theme.get("search") or meta.get("search") or (
        f"{strip_tags(doc.inline_md(str(meta.get('title') or ''), 'meta'))}: the full report.")
    search = search.replace("{title}", strip_tags(doc.inline_md(str(meta.get("title") or ""),
                                                                "meta")))
    title_text = strip_tags(doc.resolve_tokens(doc.inline_md(str(meta.get("title") or ""),
                                                             "meta")))
    head = [f'<link rel="stylesheet" href="{KATEX_CSS}" crossorigin="anonymous">'
            if has_math else "",
            f"<style>\n{css}\n</style>"]
    boot = {
        "charts": theme.get("charts") or {},
        "math": has_math,
    }
    doc_meta = {"sections": [{k: s[k] for k in ("id", "number", "level", "title", "finding")}
                             for s in dj["sections"]],
                "figures": [{k: f[k] for k in ("id", "number", "section", "type", "link",
                                                "x_col")} for f in dj["figures"]],
                "metadata": {k: v for k, v in meta.items() if isinstance(v, (str, int, float))}}
    scripts = [
        f'<script type="application/json" id="lab-data">{json_for_script(pdata)}</script>',
        f'<script type="application/json" id="lab-doc">{json_for_script(doc_meta)}</script>',
        f'<script type="application/json" id="lab-theme">{json_for_script(boot)}</script>',
        f'<script src="{KATEX_JS}" crossorigin="anonymous"></script>' if has_math else "",
        inline_script(charts_js),
        inline_script(BOOT_JS),
        inline_script(genre) if genre.strip() else "",
    ]
    # split titleblock from body for themes that place them separately
    fills = {
        "{{TITLE}}": html.escape(title_text),
        "{{SEARCH}}": attr(" ".join(search.split())),
        "{{HEAD}}": "\n".join(x for x in head if x),
        "{{TITLEBLOCK}}": titleblock if "{{TITLEBLOCK}}" in shell else "",
        "{{TOC}}": toc_html(doc),
        "{{BODY}}": body + footnotes,
        "{{DOC}}": doc_html,
        "{{SCRIPTS}}": "\n".join(x for x in scripts if x),
        "{{LANG}}": attr(meta.get("lang") or "en"),
    }
    if "{{TITLEBLOCK}}" in shell and "{{DOC}}" in shell:
        diag.error("shell uses both {{TITLEBLOCK}} and {{DOC}} (DOC already contains the "
                   "title block; use TITLEBLOCK + BODY)", str(shell_p))
    if tr.exists() and "{{BODY}}" in shell:
        diag.warn("shell uses {{BODY}}; the transform hook only applies to {{DOC}}", str(shell_p))
    page = shell
    for k, v in fills.items():
        page = page.replace(k, v)
    out = args.reports / f"{tdir.name}.html"
    check_hosting(page, tdir.name, tdiag)
    diag.errors += [f"[{tdir.name}] {e}" for e in tdiag.errors if e not in diag.errors]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page)
    return out


BOOT_JS = r"""
const theme = JSON.parse(document.getElementById('lab-theme').textContent);
function renderMath() {
  if (!window.katex) { document.documentElement.classList.add('c-no-katex'); return; }
  document.querySelectorAll('.c-math[data-tex]').forEach(function (el) {
    try {
      window.katex.render(el.getAttribute('data-tex'), el, {
        displayMode: el.classList.contains('c-math-display'), throwOnError: false,
        strict: 'ignore', output: 'htmlAndMathml'});
      el.classList.add('c-math-done');
    } catch (e) { el.classList.add('c-math-failed'); }
  });
}
if (theme.math) renderMath();
window.LabCharts.init(theme.charts || {});
"""


# ----------------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--theme", action="append", default=[],
                    help="theme to build (dNN or dNN-slug); repeatable")
    ap.add_argument("--all", action="store_true", help="build every theme in themes/")
    ap.add_argument("--lenient", action="store_true", help="downgrade errors to warnings")
    ap.add_argument("--quiet", action="store_true", help="do not print warnings")
    ap.add_argument("--content", type=Path, default=ROOT / "content")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    ap.add_argument("--themes", type=Path, default=ROOT / "themes")
    ap.add_argument("--reports", type=Path, default=ROOT / "reports")
    ap.add_argument("--out", type=Path, default=ROOT / "build",
                    help="where doc.html/doc.json/page-data.json go")
    args = ap.parse_args(argv)
    args.build = Path(__file__).resolve().parent

    diag = Diag(args.lenient)
    data = Data(args.data, diag)
    doc, meta, titleblock, body, footnotes = build_doc(args.content, data, diag, DEFAULT_LABELS)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "doc.html").write_text(titleblock + body + footnotes)
    dj = doc_json(doc, meta, data)
    dj["warnings"] = list(diag.warnings)
    dj["errors"] = list(diag.errors)
    (args.out / "doc.json").write_text(json.dumps(dj, indent=1, ensure_ascii=False) + "\n")
    (args.out / "page-data.json").write_text(json.dumps(page_data(doc, data),
                                                        ensure_ascii=False) + "\n")
    c = dj["counts"]
    print(f"doc: {c['sections']} sections, {c['figures']} figures, {c['tables']} tables, "
          f"{c['equations']} numbered equations, {c['keyfigures']} key figures, "
          f"{dj['footnotes']} footnotes, {len(dj['disagreements'])} disagreement blocks "
          f"-> {args.out / 'doc.html'}")

    names = list(args.theme)
    if args.all:
        names = sorted(p.name for p in args.themes.iterdir()
                       if p.is_dir() and re.match(r"d\d\d-", p.name))
    for name in names:
        tdir = find_theme(args.themes, name)
        if not tdir:
            diag.error(f"theme {name!r} not found in {args.themes}")
            continue
        out = build_theme(tdir, args, data, diag)
        if out:
            print(f"theme {tdir.name}: {out} ({out.stat().st_size:,} bytes)")
    diag.report(args.quiet)
    n_e, n_w = len(diag.errors), len(diag.warnings)
    print(f"{n_e} error(s), {n_w} warning(s)" + (" (lenient)" if args.lenient else ""))
    return 1 if n_e else 0


if __name__ == "__main__":
    sys.exit(main())
