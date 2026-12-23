"""d09-datadesk: build-time restructuring for the newspaper data-desk theme.

Only moves, wraps and one structural relabel; no text is written here.

1. Standfirst: the first sentence of the summary's first paragraph is moved into the title
   block, where the piece's standfirst sits (the rest of the paragraph stays where it was).
2. Section headlines: a heading followed by its finding is wrapped with it in a
   `header.d09-head`; CSS sets the neutral title as the small label and the finding as the
   headline.
3. Figure source lines: the structural word "Data:" reads "Source:", as on a news chart.
4. Table captions: the first sentence becomes the table's bold title, the rest its muted
   subtitle (both inside the existing caption).
5. Key figures: the value's leading number is wrapped so it can be set large, as in the
   specimen's "numbers" box.
"""
import re

D = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
N = r"\$?" + D + r"%?"
LEAD = re.compile(r"^(" + N + r"(?:\s(?:to|–)\s" + N + r"|–" + N + r")?)")
SENT_END = re.compile(r"(?<=[a-z0-9)\]%])\.(\s+)(?=[A-Z0-9\"“]|&quot;)")
TOKEN = re.compile(r"<[^>]+>|[^<]+")
VOID = {"br", "img", "hr", "wbr", "input", "meta", "link"}


def split_first_sentence(h: str):
    """(first sentence incl. its full stop, whitespace, rest) split at depth 0, or None."""
    depth, pos = 0, 0
    for m in TOKEN.finditer(h):
        tok = m.group(0)
        if tok.startswith("<"):
            name = re.match(r"</?\s*([a-zA-Z0-9]+)", tok)
            name = name.group(1).lower() if name else ""
            if tok.startswith("</"):
                depth -= 1
            elif not tok.endswith("/>") and name not in VOID:
                depth += 1
        elif depth == 0:
            s = SENT_END.search(tok)
            if s:
                cut = m.start() + s.start() + 1
                ws_end = m.start() + s.end()
                rest = h[ws_end:]
                if rest.strip():
                    return h[:cut], h[cut:ws_end], rest
                return None
        pos = m.end()
    return None


def split_lead(value_html: str):
    m = LEAD.match(value_html)
    if m and m.end() < len(value_html) and not value_html[m.end()].isspace():
        m = None
    if not m:
        return "", "", value_html
    rest = value_html[m.end():]
    ws = rest[:len(rest) - len(rest.lstrip())]
    return m.group(1), ws, rest.lstrip()


KF = re.compile(r'<div class="c-kf" data-basis="([^"]*)"><dt class="c-kf-quantity">(.*?)</dt>'
                r'<dd class="c-kf-value">(.*?)</dd><dd class="c-kf-basis">(.*?)</dd></div>', re.S)


def transform(h: str, doc: dict) -> str:
    # 1. standfirst from the summary
    sm = re.search(r'<section class="c-section c-level-1[^"]*" data-section="summary"[^>]*>\s*'
                   r'<h1[^>]*>.*?</h1>\s*<p([^>]*)>(.*?)</p>', h, re.S)
    if sm and "</header>" in h[:sm.start()]:
        parts = split_first_sentence(sm.group(2))
        if parts:
            first, ws, rest = parts
            a, b = sm.start(2), sm.end(2)
            h = h[:a] + rest + h[b:]
            end = h.find("</header>")
            h = h[:end] + f'<p class="d09-standfirst">{first}</p>\n' + h[end:]

    # 2. heading + finding -> one headline block
    h = re.sub(r'(<h([23]) [^>]*class="c-h[^"]*"[^>]*>(?:(?!</h\2>).)*</h\2>)(\s*)'
               r'(<p class="c-finding"[^>]*>(?:(?!</p>).)*</p>)',
               r'<header class="d09-head">\1\3\4</header>', h, flags=re.S)

    # 3. source lines
    h = h.replace('<p class="c-fig-source">Data: ', '<p class="c-fig-source">Source: ')

    # 4. table titles
    def cap(m):
        parts = split_first_sentence(m.group(2))
        if not parts:
            return m.group(0)
        first, ws, rest = parts
        return (f'{m.group(1)}<span class="d09-tab-title">{first}</span>{ws}'
                f'<span class="d09-tab-sub">{rest}</span></span>')
    h = re.sub(r'(<span class="c-tab-text">)(.*?)</span>(?=</figcaption>)', cap, h, flags=re.S)

    # 5. key figures
    def kf_row(m):
        lead, ws, rest = split_lead(m.group(3))
        val = ((f'<span class="d09-kf-lead">{lead}</span>{ws}' if lead else "")
               + (f'<span class="d09-kf-rest">{rest}</span>' if rest else ""))
        cls = "c-kf" + ("" if lead else " d09-kf-nolead")
        return (f'<div class="{cls}" data-basis="{m.group(1)}"><dt class="c-kf-quantity">{m.group(2)}'
                f'</dt><dd class="c-kf-value">{val}</dd><dd class="c-kf-basis">{m.group(4)}</dd></div>')
    h = KF.sub(kf_row, h)
    return h
