"""d03 techreport: build-time restructuring of the shared document. Moves and wraps only.

1. The title block becomes a title page: report line, title, subtitle, and two ruled tables,
   "Document control" (report number, date, status, version, prepared by) and "Campaign" (the
   other front-matter rows). Every value is the front matter's own element, moved; the report
   number is the theme's identifier, drawn by CSS (it is not document text).
2. A front-matter abstract, if any, follows the title page under "Abstract".
3. Key figures (dl) become a ruled three-column table with the content's own column names.
4. Each figure keeps its finding (the headline) as the line above the chart, the most
   prominent line of the figure. The caption under the chart is set in the report's style:
   "Figure n." then the short title, the "what it shows" sentence and the caption as one
   paragraph (the head label is dropped: it repeats the caption's label); "why it matters"
   follows as its own line.
5. An empty container for the contents page and the lists of figures and tables is placed
   before section 1 (genre.js fills it from the rendered headings and captions).
"""
import re

REPORT_KEYS = ("report", "report_number", "report-number", "number", "reference", "doc", "document")
CONTROL_KEYS = ("status", "version", "revision", "issue", "approved", "reviewed", "classification",
                "distribution")


def _inner(pat, s):
    m = re.search(pat, s, re.S)
    return m.group(1) if m else None


def _cover(block: str) -> str:
    title = _inner(r'(<h1 class="c-doc-title">.*?</h1>)', block) or ""
    subtitle = _inner(r'(<p class="c-doc-subtitle">.*?</p>)', block) or ""
    authors = _inner(r'<p class="c-doc-authors">(.*?)</p>', block)
    date = _inner(r'<p class="c-doc-date">(.*?)</p>', block)
    abstract = _inner(r'<div class="c-doc-abstract">(.*)</div>\s*</header>', block)
    rows = re.findall(r'<div class="c-doc-meta-row" data-key="([^"]*)"><dt>(.*?)</dt><dd>(.*?)</dd></div>',
                      block, re.S)

    def row(key, label, value, cls=""):
        k = f' data-key="{key}"' if key else ""
        c = f' class="{cls}"' if cls else ""
        return f'<tr{k}{c}><th scope="row">{label}</th><td>{value}</td></tr>'

    used = set()
    control = []
    rep = next((r for r in rows if r[0].lower() in REPORT_KEYS), None)
    if rep:
        used.add(id(rep))
        control.append(row(rep[0], rep[1], rep[2], "tr-dc-report"))
    else:
        control.append(row("", "Report", '<span class="tr-repno"></span>', "tr-dc-report"))
    if date:
        control.append(row("date", "Date", date))
    for key in CONTROL_KEYS:
        for r in rows:
            if r[0].lower() == key and id(r) not in used:
                used.add(id(r))
                control.append(row(r[0], r[1], r[2]))
    if authors:
        lead = re.match(r"(?i)(prepared by\s+)(.*)", authors, re.S)
        value = (f'<span class="tr-lead">{lead.group(1)}</span>{lead.group(2)}' if lead
                 else authors)
        control.append(row("authors", "Prepared by", value))
    other = [row(r[0], r[1], r[2]) for r in rows if id(r) not in used]

    def table(caption, trs):
        return (f'<div class="tr-dc-block"><h2 class="tr-dc-title">{caption}</h2>'
                f'<div class="c-scroll"><table class="tr-dc"><tbody>\n' + "\n".join(trs) +
                '\n</tbody></table></div></div>')

    parts = ['<header class="c-titleblock tr-cover">',
             '<div class="tr-cover-org"><span class="tr-cover-kind">Technical report</span>'
             '<span class="tr-cover-no"><span class="tr-repno"></span></span></div>',
             title, subtitle,
             '<div class="tr-cover-tables">', table("Document control", control)]
    if other:
        parts.append(table("Campaign", other))
    parts += ['</div>', '</header>']
    if abstract:
        parts += ['<section class="tr-abstract" aria-labelledby="tr-abstract-h">',
                  '<h2 class="tr-fh" id="tr-abstract-h">Abstract</h2>',
                  f'<div class="c-doc-abstract">{abstract}</div>', '</section>']
    return "\n".join(p for p in parts if p) + "\n"


def _keyfigures(m: re.Match) -> str:
    attrs, body = m.group(1), m.group(2)
    trs = []
    for kf in re.finditer(r'<div class="c-kf" data-basis="([^"]*)"><dt class="c-kf-quantity">(.*?)</dt>'
                          r'<dd class="c-kf-value">(.*?)</dd><dd class="c-kf-basis">(.*?)</dd></div>',
                          body, re.S):
        trs.append(f'<tr data-basis="{kf.group(1)}"><td class="c-kf-quantity">{kf.group(2)}</td>'
                   f'<td class="c-kf-value">{kf.group(3)}</td>'
                   f'<td class="c-kf-basis">{kf.group(4)}</td></tr>')
    if not trs:
        return m.group(0)
    return (f'<div class="c-keyfigures tr-kf"{attrs}><div class="c-scroll">'
            '<table class="c-table tr-kf-table"><thead><tr><th scope="col">Quantity</th>'
            '<th scope="col">Value</th><th scope="col">Basis</th></tr></thead><tbody>\n' +
            "\n".join(trs) + '\n</tbody></table></div></div>\n')


def _figure(m: re.Match) -> str:
    fig = m.group(0)
    if not re.search(r'<header class="c-fig-head">', fig) or '<figcaption class="c-fig-caption"' not in fig:
        return fig
    rd = re.search(r'<p class="c-fig-reads">(.*?)</p>\n?', fig, re.S)
    wy = re.search(r'<p class="c-fig-why">(.*?)</p>\n?', fig, re.S)
    for x in sorted([x for x in (rd, wy) if x], key=lambda x: -x.start()):
        fig = fig[:x.start()] + fig[x.end():]
    head = re.search(r'<header class="c-fig-head">(.*?)</header>\s*', fig, re.S)
    cap = re.search(r'(<figcaption class="c-fig-caption"[^>]*>)(.*?)(</figcaption>)', fig, re.S)
    title_p = _inner(r'<p class="c-fig-title">(.*?)</p>', head.group(1)) or ""
    title = re.sub(r'<span class="c-fig-label c-fig-label-head">[^<]*</span>\s*', "", title_p, count=1)
    headline = _inner(r'<p class="c-fig-headline">(.*?)</p>', head.group(1))
    plain = re.sub(r"<[^>]+>", "", title).strip()
    if plain and plain[-1] not in ".?!:":
        title = title.replace('<span class="c-fig-title-text">', '<span class="c-fig-title-text tr-stop">', 1)
    cap_inner = cap.group(2)
    lab = re.match(r'(\s*<span class="c-fig-label c-fig-label-cap">[^<]*</span>)\s*(.*)', cap_inner, re.S)
    reads = ""
    if rd:
        rp = re.sub(r"<[^>]+>", "", rd.group(1)).strip()
        reads = (f'<span class="c-fig-reads{" tr-stop" if rp and rp[-1] not in ".?!" else ""}">'
                 f'{rd.group(1)}</span> ')
    if lab:
        cap_inner = f"{lab.group(1)} {title} {reads}{lab.group(2)}"
    else:
        cap_inner = f"{title} {reads}{cap_inner}"
    lead = ""
    if headline:
        hp = re.sub(r"<[^>]+>", "", headline).strip()
        stop = " tr-stop" if hp and hp[-1] not in ".?!" else ""
        lead = f'<header class="c-fig-head"><p class="c-fig-headline{stop}">{headline}</p></header>\n'
    fig = fig[:head.start()] + lead + fig[head.end():]
    why = f'\n<p class="c-fig-why">{wy.group(1)}</p>' if wy else ""
    fig = re.sub(r'(<figcaption class="c-fig-caption"[^>]*>)(.*?)(</figcaption>)',
                 lambda c: c.group(1) + cap_inner + c.group(3) + why, fig, count=1, flags=re.S)
    return fig


def transform(html: str, doc: dict) -> str:
    html = re.sub(r'<header class="c-titleblock">.*?</header>\n?',
                  lambda m: _cover(m.group(0)), html, count=1, flags=re.S)
    html = re.sub(r'<dl class="c-keyfigures"([^>]*)>(.*?)</dl>\n?', _keyfigures, html, flags=re.S)
    html = re.sub(r'<figure class="c-figure"[^>]*>.*?</figure>', _figure, html, flags=re.S)
    first = re.search(r'<section class="c-section c-level-1"[^>]*data-number="[^"]+"', html)
    front = ('<div class="tr-front" id="tr-front" aria-label="Contents and lists">'
             '</div>\n')
    if first:
        html = html[:first.start()] + front + html[first.start():]
    else:
        html = front + html
    return html
