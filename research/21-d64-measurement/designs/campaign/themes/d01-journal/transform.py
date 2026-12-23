"""d01-journal: restructure the shared document into a journal preprint.

Moves only; never changes text or numbers (the build compares the numbers):
- front matter (title block + the unnumbered sections before section 1) and the body are
  wrapped separately, so the shell's contents list can sit between them (CSS order);
- each figure keeps its finding (the headline) as the line above the chart, the most
  prominent line of the figure; its label and short title move into the caption, journal
  fashion: "FIG. 7. Title. What it shows: .... Caption." (the caption label is uppercased
  in CSS); the "why it matters" sentence follows the caption as its own line;
- tables are numbered in Roman numerals (labels and cross-references), as the journal does;
- cross-references take the journal's forms: "Fig. 7", "Sec. 5.2", "Eq. (3)", spelled out
  ("Figure 7", "Section 5.2", "Equation (3)") at the start of a sentence.
"""
import html as _html
import re

_ROMAN = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
          (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]


def _roman(n: int) -> str:
    out = []
    for v, s in _ROMAN:
        while n >= v:
            out.append(s)
            n -= v
    return "".join(out)


def _plain(h: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", h))


def _needs_stop(h: str) -> bool:
    """True when the visible text does not already end a sentence."""
    t = _plain(h).rstrip()
    return bool(t) and not re.search(r"[.?!][\"\u201d\u2019)\]]*$", t)


# ---------------------------------------------------------------- front / body split
_FIRST_NUMBERED = re.compile(
    r'<section class="c-section c-level-1(?: [^"]*)?" data-section="[^"]*" data-level="1" '
    r'data-number="')


def _split(h: str) -> str:
    m = _FIRST_NUMBERED.search(h)
    if not m:
        return '<div class="j-front">' + h + "</div>"
    return ('<div class="j-front">' + h[:m.start()] + '</div>\n<div class="j-matter">'
            + h[m.start():] + "</div>")


# ---------------------------------------------------------------- figures
_FIG = re.compile(r'<figure class="c-figure"[^>]*>.*?</figure>', re.S)
_HEAD = re.compile(
    r'<header class="c-fig-head">\s*<p class="c-fig-title">\s*'
    r'(?:<span class="c-fig-label c-fig-label-head">[^<]*</span>\s*)?'
    r'<span class="c-fig-title-text">(?P<title>.*?)</span></p>\s*'
    r'(?:<p class="c-fig-headline">(?P<head>.*?)</p>\s*)?</header>\s*', re.S)
_CAP = re.compile(
    r'(?P<label><span class="c-fig-label c-fig-label-cap">[^<]*</span>)\s*'
    r'(?P<body>.*?)(?P<end></figcaption>)', re.S)


_READS = re.compile(r'<p class="c-fig-reads">(?P<inner>.*?)</p>\n?', re.S)
_WHY = re.compile(r'<p class="c-fig-why">(?P<inner>.*?)</p>\n?', re.S)


def _figure(m: re.Match) -> str:
    fig = m.group(0)
    if not _HEAD.search(fig) or not _CAP.search(fig):
        return fig
    rd, wy = _READS.search(fig), _WHY.search(fig)
    for x in sorted([x for x in (rd, wy) if x], key=lambda x: -x.start()):
        fig = fig[:x.start()] + fig[x.end():]
    hd = _HEAD.search(fig)
    cap = _CAP.search(fig)
    title, head = hd.group("title"), hd.group("head")
    body = cap.group("body")
    if _needs_stop(body):
        body = body.replace('<span class="c-fig-caption-text">',
                            '<span class="c-fig-caption-text j-stop">', 1)
    parts = [cap.group("label"), " "]
    if _plain(title).strip():
        parts.append(f'<span class="j-cap-title{" j-stop" if _needs_stop(title) else ""}">'
                     f"{title}</span> ")
    if rd:
        parts.append(f'<span class="c-fig-reads j-cap-reads{" j-stop" if _needs_stop(rd.group("inner")) else ""}">'
                     f'{rd.group("inner")}</span> ')
    parts.append(body)
    parts.append(cap.group("end"))
    if wy:
        parts.append(f'\n<p class="c-fig-why">{wy.group("inner")}</p>')
    new_cap = "".join(parts)
    fig = fig[:cap.start()] + new_cap + fig[cap.end():]
    lead = ""
    if head and _plain(head).strip():
        lead = ('<header class="c-fig-head"><p class="c-fig-headline'
                f'{" j-stop" if _needs_stop(head) else ""}">{head}</p></header>\n')
    fig = fig[:hd.start()] + lead + fig[hd.end():]
    return fig


# ---------------------------------------------------------------- tables
_TABFIG = re.compile(r'(<figure class="c-tablefig" id="tab-(?P<id>[^"]+)"[^>]*'
                     r'data-number="(?P<n>\d+)"[^>]*>)')


def _table_numbers(h: str) -> dict:
    return {m.group("id"): int(m.group("n")) for m in _TABFIG.finditer(h)}


def _roman_tab_labels(h: str) -> str:
    def fix(m):
        return re.sub(r"\d+$", lambda d: _roman(int(d.group(0))), m.group(0))
    return re.sub(r'(?<=<span class="c-tab-label">)[^<]*\d+(?=</span>)', fix, h)


# ---------------------------------------------------------------- cross-references
_XREF = re.compile(r'<a class="c-xref" data-xref="(?P<kind>fig|sec|eq|tab):(?P<id>[^"]*)" '
                   r'href="(?P<href>[^"]*)">(?P<text>[^<]*)</a>')
_BLOCK_OPEN = re.compile(
    r'<(?:p|li|td|th|dd|dt|blockquote|figcaption|h[1-6])\b[^>]*>\s*$'
    r'|<span class="(?:c-fig-caption-text|c-tab-text|j-cap-title|j-cap-headline)[^"]*">\s*$'
    r'|<span class="c-fig-label c-fig-label-cap">[^<]*</span>\s*$'
    r'|<span class="c-tab-label">[^<]*</span>\s*$')
_ABBREV = re.compile(r"\b(?:e\.g|i\.e|cf|vs|Figs?|Eqs?|Secs?|Refs?|approx|al|No)\.$")


def _sentence_start(pre: str) -> bool:
    if not pre.strip() or _BLOCK_OPEN.search(pre):
        return True
    text = _plain(pre)
    if not re.search(r"\s$", text):
        return False
    t = text.rstrip()
    if not re.search(r"[.?!][\"\u201d\u2019)\]]*$", t):
        return False
    return not _ABBREV.search(re.sub(r"[\"\u201d\u2019)\]]+$", "", t))


def _xrefs(h: str, tabnums: dict) -> str:
    out, last = [], 0
    for m in _XREF.finditer(h):
        kind, text = m.group("kind"), _html.unescape(m.group("text"))
        pre = h[max(0, m.start() - 400):m.start()]
        start = _sentence_start(pre)
        new = text
        if kind == "tab":
            n = tabnums.get(_html.unescape(m.group("id")))
            if n is not None:
                new = re.sub(r"\d+$", _roman(n), text)
        elif kind == "fig" and start:
            new = re.sub(r"^Fig\.(?=\s)", "Figure", text)
        elif kind == "sec" and start:
            new = re.sub(r"^Sec\.(?=\s)", "Section", text)
        elif kind == "eq" and text.startswith("("):
            before = _plain(pre).rstrip().lower()
            if not re.search(r"(?:\beqs?\.|\bequations?)$", before):
                new = ("Equation\u00a0" if start else "Eq.\u00a0") + text
        if kind in ("fig", "sec"):
            new = re.sub(r"^(Fig\.|Sec\.|Figure|Section|Appendix) ", "\\1\u00a0", new)
        if kind == "tab":
            new = re.sub(r"^(Table) ", "\\1\u00a0", new)
        out.append(h[last:m.start()])
        out.append(f'<a class="c-xref" data-xref="{m.group("kind")}:{m.group("id")}" '
                   f'href="{m.group("href")}">{_html.escape(new, quote=False)}</a>')
        last = m.end()
    out.append(h[last:])
    return "".join(out)


def transform(html: str, doc: dict) -> str:
    tabnums = _table_numbers(html)
    html = _FIG.sub(_figure, html)
    html = _roman_tab_labels(html)
    html = _xrefs(html, tabnums)
    html = _split(html)
    return html
