"""d04-swiss: build-time restructuring for the Swiss theme.

Two things, both moves or wraps of existing markup; no text is written here.

1. One headline number per part, set very large (the specimen's hero). For the summary the
   first key figure whose value starts with a number is moved out of the key-figure list
   into a hero under the summary heading (its value split into the leading number and the
   rest; quantity and basis go beside it). For every other part one finding becomes the hero:
   the finding paragraph stays where it is, and the number, read from the finding's own text,
   is set beside it from a data attribute (CSS draws it; the element is aria-hidden, so the
   number is not read twice). Which finding: a preferred section per part, the number picked
   by a context pattern; otherwise the first finding of the part with a decimal, dollar or
   percent quantity. A part with no findings has no hero.
2. Key-figure values are split into a leading number and the rest, so the number can sit in
   the grid's left column, as in the specimen's key-figure list.
"""
import html
import re

D = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
N = r"\$?" + D + r"%?"
# preferred hero per part: (section id of the finding, pattern with one group around the number)
PREF = {
    "p1": [("p1-d56", r"in (" + N + r") minutes")],
    "p2": [("p2-hardware", r"at (" + N + r") per")],
    "en": [("en-m4", r"combined P was (" + N + r")")],
    "d64": [("d64-time", r"observed/expected (" + N + r")")],
    "cmp": [("cmp-cost", r"cost (" + N + r")")],
}
# a quantity that is not part of an identifier (D=56, R-L22, E1, P1-D56, 2^40)
GENERIC = re.compile(r"(?<![\w=\-.^/])(\$" + D + r"|(?:\d{1,3}(?:,\d{3})+|\d+)\.\d+%?|" + D + r"%)(?![\w.]\d|\w)")
# a leading number or range, followed by a space or the end (a number glued to a comma stays whole)
LEAD = re.compile(r"^(" + N + r"(?:\s(?:to|–)\s" + N + r"|–" + N + r")?)")


def text_of(h: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", h))


def part_spans(h: str):
    """(start, end, id) of every level-1 section (they are siblings in the fragment)."""
    starts = [(m.start(), m.group(1)) for m in
              re.finditer(r'<section class="c-section c-level-1[^"]*" data-section="([^"]+)"', h)]
    out = []
    for i, (s, sid) in enumerate(starts):
        e = starts[i + 1][0] if i + 1 < len(starts) else len(h)
        out.append((s, e, sid))
    return out


FINDING = re.compile(r'<p class="c-finding" data-for="([^"]+)">(.*?)</p>', re.S)


def pick_number(text: str, pattern: str | None):
    if pattern:
        m = re.search(pattern, text)
        if m:
            return m.group(1)
        return None
    m = GENERIC.search(text)
    return m.group(1) if m else None


def hero_for_part(chunk: str, pid: str):
    """Return (finding match, number) for this part, or None."""
    findings = list(FINDING.finditer(chunk))
    if not findings:
        return None
    by_id = {m.group(1): m for m in findings}
    for sid, pat in PREF.get(pid, []):
        m = by_id.get(sid)
        if m:
            n = pick_number(text_of(m.group(2)), pat) or pick_number(text_of(m.group(2)), None)
            if n:
                return m, n
    for m in findings:
        n = pick_number(text_of(m.group(2)), None)
        if n:
            return m, n
    return None


def split_lead(value_html: str):
    """Split a key-figure value into (lead number html, the space after it, rest html)."""
    m = LEAD.match(value_html)
    if m and m.end() < len(value_html) and not value_html[m.end()].isspace():
        m = None
    if not m:
        return "", "", value_html
    rest = value_html[m.end():]
    ws = rest[:len(rest) - len(rest.lstrip())]
    return m.group(1), ws, rest.lstrip()


KF = re.compile(r'<div class="c-kf" data-basis="([^"]*)"><dt class="c-kf-quantity">(.*?)</dt>'
                r'<dd class="c-kf-value">(.*?)</dd><dd class="c-kf-basis">(.*?)</dd></div>\n?', re.S)


def transform(h: str, doc: dict) -> str:
    # --- 1a. summary hero from the first key figure with a leading number (a move)
    kf_hero = ""
    dl = re.search(r'<dl class="c-keyfigures"[^>]*>(.*?)</dl>', h, re.S)
    if dl:
        for m in KF.finditer(dl.group(1)):
            lead, _, rest = split_lead(m.group(3))
            if lead:
                kf_hero = (
                    '<div class="d04-hero d04-hero-kf">'
                    f'<p class="d04-hero-num d04-hero-num-text">{lead}</p>'
                    '<div class="d04-hero-side">'
                    + (f'<p class="d04-hero-int">{rest}</p>' if rest else "")
                    + f'<p class="d04-hero-lbl">{m.group(2)}</p>'
                    f'<p class="d04-hero-basis">{m.group(4)}</p>'
                    '</div></div>\n')
                start = dl.start(1) + m.start()
                end = dl.start(1) + m.end()
                h = h[:start] + h[end:]
                break
    if kf_hero:
        # under the heading of the level-1 section that holds the key figures
        pos = h.find('<dl class="c-keyfigures"')
        sec = None
        for s, e, sid in part_spans(h):
            if s <= pos < e:
                sec = (s, e)
        if sec:
            hm = re.compile(r"</h1>\n?").search(h, sec[0], sec[1])
            if hm:
                h = h[:hm.end()] + kf_hero + h[hm.end():]

    # --- 1b. one hero per numbered part, from one of its findings (number via attribute)
    out, last = [], 0
    for s, e, pid in part_spans(h):
        chunk = h[s:e]
        if "d04-hero" in chunk:
            continue
        r = hero_for_part(chunk, pid)
        if not r:
            continue
        m, num = r
        a, b = s + m.start(), s + m.end()
        para = h[a:b].replace('<p class="c-finding"', '<p class="c-finding d04-hero-finding"', 1)
        out.append(h[last:a])
        out.append('<div class="d04-hero d04-hero-part">'
                   f'<p class="d04-hero-num" aria-hidden="true" data-n="{html.escape(num, True)}"></p>'
                   f'{para}</div>')
        last = b
    out.append(h[last:])
    h = "".join(out)

    # --- 2. key-figure values: leading number and the rest, for the grid
    def kf_row(m):
        lead, ws, rest = split_lead(m.group(3))
        val = ((f'<span class="d04-kf-lead">{lead}</span>{ws}' if lead else "")
               + (f'<span class="d04-kf-rest">{rest}</span>' if rest else ""))
        cls = "c-kf" + ("" if lead else " d04-kf-nolead")
        return (f'<div class="{cls}" data-basis="{m.group(1)}"><dt class="c-kf-quantity">{m.group(2)}'
                f'</dt><dd class="c-kf-value">{val}</dd><dd class="c-kf-basis">{m.group(4)}</dd></div>\n')
    h = KF.sub(kf_row, h)
    return h
