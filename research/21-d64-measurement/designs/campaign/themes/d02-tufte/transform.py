"""d02-tufte: restructure the shared document into a Tufte handout.

Moves only; never changes text or numbers (the build compares the numbers):
- front matter (title block + the unnumbered sections before section 1) and the body are
  wrapped separately, so the shell's contents list sits between them (CSS order);
- each figure keeps its finding (the headline) as the line above the chart, the most prominent
  line of the figure; its label, short title, "what it shows" sentence, caption and
  data line go into one figcaption that the CSS sets in the margin beside the chart (main-column
  figures), below the chart (full-width figures), or under the chart in the margin (margin
  figures, genre.js); the "why it matters" sentence stays in the main column under the chart;
  time series, timelines and strips are full width;
- a table's source line joins its caption, which the CSS sets in the margin;
- footnotes become numbered sidenotes beside the paragraph that cites them;
- equation references read "equation (3)", spelled with a capital at a sentence start.
"""
import html as _html
import re

FULL_TYPES = {"timeseries_band", "timeline", "strip"}


def _plain(h: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", h))


def _needs_stop(h: str) -> bool:
    t = _plain(h).rstrip()
    return bool(t) and not re.search(r"[.?!][\"”’)\]]*$", t)


# ---------------------------------------------------------------- front / body split
_FIRST_NUMBERED = re.compile(
    r'<section class="c-section c-level-1(?: [^"]*)?" data-section="[^"]*" data-level="1" '
    r'data-number="')


def _split(h: str) -> str:
    m = _FIRST_NUMBERED.search(h)
    if not m:
        return '<div class="t-front">' + h + "</div>"
    return ('<div class="t-front">' + h[:m.start()] + '</div>\n<div class="t-matter">'
            + h[m.start():] + "</div>")


# ---------------------------------------------------------------- figures
_FIG = re.compile(r'<figure class="c-figure"(?P<attrs>[^>]*)>(?P<body>.*?)</figure>', re.S)
_HEAD = re.compile(
    r'<header class="c-fig-head">\s*<p class="c-fig-title">\s*'
    r'(?:<span class="c-fig-label c-fig-label-head">[^<]*</span>\s*)?'
    r'<span class="c-fig-title-text">(?P<title>.*?)</span></p>\s*'
    r'(?:<p class="c-fig-headline">(?P<head>.*?)</p>\s*)?</header>\s*', re.S)
_CAP = re.compile(
    r'<figcaption class="c-fig-caption"(?P<cattrs>[^>]*)>'
    r'(?P<label><span class="c-fig-label c-fig-label-cap">[^<]*</span>)\s*'
    r'(?P<text>.*?)</figcaption>\s*', re.S)
_SRC = re.compile(r'<p class="c-fig-source">.*?</p>\s*', re.S)


_READS = re.compile(r'<p class="c-fig-reads">(?P<inner>.*?)</p>\s*', re.S)


def _figure(m: re.Match) -> str:
    attrs, body = m.group("attrs"), m.group("body")
    rd = _READS.search(body)
    if rd and _CAP.search(body):
        body = body[:rd.start()] + body[rd.end():]
    else:
        rd = None
    hd, cap = _HEAD.search(body), _CAP.search(body)
    if not cap:
        return m.group(0)
    title = hd.group("title") if hd else ""
    head = hd.group("head") if hd else ""
    text = cap.group("text")
    if _needs_stop(text):
        text = text.replace('<span class="c-fig-caption-text">',
                            '<span class="c-fig-caption-text t-stop">', 1)
    src = _SRC.search(body)
    parts = [f'<figcaption class="c-fig-caption"{cap.group("cattrs")}>', cap.group("label"), " "]
    if title and _plain(title).strip():
        parts.append(f'<span class="t-cap-title{" t-stop" if _needs_stop(title) else ""}">'
                     f"{title}</span> ")
    if rd:
        parts.append(f'<span class="c-fig-reads t-cap-reads{" t-stop" if _needs_stop(rd.group("inner")) else ""}">'
                     f'{rd.group("inner")}</span> ')
    parts.append(text)
    if src:
        parts.append(src.group(0).strip())
    parts.append("</figcaption>\n")
    if head and _plain(head).strip():
        parts.append('<header class="c-fig-head"><p class="c-fig-headline'
                     f'{" t-stop" if _needs_stop(head) else ""}">{head}</p></header>\n')
    rest = body
    for span in sorted([x for x in (hd, cap, src) if x], key=lambda x: -x.start()):
        rest = rest[:span.start()] + rest[span.end():]
    tm = re.search(r'data-type="([^"]*)"', attrs)
    kind = "t-full" if tm and tm.group(1) in FULL_TYPES else "t-main"
    attrs = attrs  # class is set on the element itself below
    return (f'<figure class="c-figure {kind}"{attrs}>\n' + "".join(parts) + rest.strip()
            + "\n</figure>")


# ---------------------------------------------------------------- tables
_TAB = re.compile(r'(<figure class="c-tablefig"[^>]*>)(?P<body>.*?)</figure>', re.S)


def _table(m: re.Match) -> str:
    body = m.group("body")
    src = re.search(r'<p class="c-tab-source">.*?</p>\s*', body, re.S)
    if not src or "</figcaption>" not in body:
        return m.group(0)
    body = body[:src.start()] + body[src.end():]
    body = body.replace("</figcaption>", " " + src.group(0).strip() + "</figcaption>", 1)
    return m.group(1) + body + "</figure>"


# ---------------------------------------------------------------- footnotes -> sidenotes
_FN_SECTION = re.compile(r'<section class="c-footnotes"[^>]*>.*?</section>\s*', re.S)
_FN_ITEM = re.compile(r'<li id="fn-(?P<n>\d+)" class="c-fn"[^>]*>(?P<body>.*?)\s*'
                      r'<a class="c-fn-back"[^>]*>[^<]*</a></li>', re.S)


def _sidenotes(h: str) -> str:
    sec = _FN_SECTION.search(h)
    if not sec:
        return h
    notes = {int(x.group("n")): x.group("body") for x in _FN_ITEM.finditer(sec.group(0))}
    if not notes:
        return h
    h = h[:sec.start()] + h[sec.end():]
    left = {}
    for n in sorted(notes):
        aside = f'<aside class="t-sn" id="fn-{n}" data-fn="{n}">{notes[n]}</aside>'
        ref = re.search(rf'<sup class="c-fn-ref" data-fn="{n}">', h)
        if not ref:
            left[n] = notes[n]
            continue
        before = h[:ref.start()]
        p_open = before.rfind("<p")
        p_close = before.rfind("</p>")
        li_open, li_close = before.rfind("<li"), before.rfind("</li>")
        if p_open > max(p_close, li_open):
            end = h.find("</p>", ref.end())
            h = (h[:p_open] + '<div class="t-nr">' + aside + h[p_open:end + 4] + "</div>"
                 + h[end + 4:])
        elif li_open > li_close:
            end = h.find("</li>", ref.end())
            h = h[:end] + aside + h[end:]
        else:
            fig = before.rfind("<figure")
            if fig > before.rfind("</figure>"):
                h = h[:fig] + aside + h[fig:]
            else:
                left[n] = notes[n]
    if left:  # anything that could not be placed stays as an endnote
        items = "".join(f'<li id="fn-{n}" class="c-fn" data-fn="{n}">{b}</li>'
                        for n, b in sorted(left.items()))
        h += f'<section class="c-footnotes"><ol>{items}</ol></section>'
    return h


# ---------------------------------------------------------------- equation references
_EQREF = re.compile(r'(<a class="c-xref" data-xref="eq:[^"]*" href="[^"]*">)(\([^<]*\))(</a>)')
_BLOCK_OPEN = re.compile(r'<(?:p|li|td|th|dd|dt|blockquote|figcaption|h[1-6])\b[^>]*>\s*$'
                         r'|<span class="[^"]*">\s*$')
_ABBREV = re.compile(r"\b(?:e\.g|i\.e|cf|vs|Figs?|Eqs?|Secs?|Refs?|approx|al|No)\.$")


def _sentence_start(pre: str) -> bool:
    if not pre.strip() or _BLOCK_OPEN.search(pre):
        return True
    text = _plain(pre)
    if not re.search(r"\s$", text):
        return False
    t = text.rstrip()
    if not re.search(r"[.?!][\"”’)\]]*$", t):
        return False
    return not _ABBREV.search(re.sub(r"[\"”’)\]]+$", "", t))


def _eqrefs(h: str) -> str:
    out, last = [], 0
    for m in _EQREF.finditer(h):
        pre = h[max(0, m.start() - 400):m.start()]
        before = _plain(pre).rstrip().lower()
        word = None
        if not re.search(r"(?:\beqs?\.|\bequations?)$", before):
            word = "Equation" if _sentence_start(pre) else "equation"
        out.append(h[last:m.start()])
        out.append(m.group(1) + (word + " " if word else "") + m.group(2) + m.group(3))
        last = m.end()
    out.append(h[last:])
    return "".join(out)


def transform(html: str, doc: dict) -> str:
    html = _FIG.sub(_figure, html)
    html = _TAB.sub(_table, html)
    html = _sidenotes(html)
    html = _eqrefs(html)
    html = _split(html)
    return html
