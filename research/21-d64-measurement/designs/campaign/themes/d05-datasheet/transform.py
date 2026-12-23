"""d05 datasheet: build-time restructuring of the shared document. Moves and wraps only.

1. The title block becomes the datasheet's header band (title, subtitle, document number and
   date) and a key-value table of the front matter's own rows (status, window, ... prepared by).
   The document number is the theme's identifier, drawn by CSS (it is not document text).
2. The summary's opening becomes the datasheet's two-column front: the opening paragraph, the
   list's lead-in and the list on the left; the key-value table, the other paragraphs and the
   key-figures subsection on the right.
3. Key figures (dl) become a gridded characteristics table with the content's column names.
4. Each figure keeps its finding (the headline) as the line above the chart, the most
   prominent line of the figure. Captions as the specimen: "Figure n. Title" centred, then the
   "what it shows" sentence and the caption as the figure's description ("why it matters"
   follows the caption as its own line); the figures of a section are gathered into one
   two-column "typical characteristics" grid where the first of them stood.
5. An empty container for the compact index goes before section 1 (genre.js fills it).
"""
import re
from html.parser import HTMLParser

VOID = {"br", "hr", "img", "col", "wbr", "input", "meta", "link", "source", "area", "base",
        "embed", "param", "track"}
REPORT_KEYS = ("report", "report_number", "number", "reference", "doc", "document", "datasheet")
WIDE_TYPES = {"timeline"}


class Node:
    __slots__ = ("tag", "attrs", "start", "children", "end", "parent")

    def __init__(self, tag, attrs, start, parent=None):
        self.tag, self.attrs, self.start, self.parent = tag, dict(attrs), start, parent
        self.children, self.end = [], ""

    def cls(self):
        return (self.attrs.get("class") or "").split()

    def html(self):
        return self.start + "".join(c if isinstance(c, str) else c.html() for c in self.children) + self.end

    def elements(self):
        return [c for c in self.children if isinstance(c, Node)]


class Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.root = Node("#root", {}, "")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, attrs, self.get_starttag_text(), self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, attrs, self.get_starttag_text(), self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is self.root:
            self.cur.children.append(f"</{tag}>")
            return
        n.end = f"</{tag}>"
        self.cur = n.parent

    def handle_data(self, d):
        self.cur.children.append(d)

    def handle_entityref(self, name):
        self.cur.children.append(f"&{name};")

    def handle_charref(self, name):
        self.cur.children.append(f"&#{name};")

    def handle_comment(self, d):
        self.cur.children.append(f"<!--{d}-->")


def parse(h):
    b = Builder()
    b.feed(h)
    b.close()
    return b.root


def walk(n):
    for c in n.children:
        if isinstance(c, Node):
            yield c
            yield from walk(c)


def find(n, pred):
    return next((x for x in walk(n) if pred(x)), None)


def frag(h):
    """Parse an HTML string into a list of nodes/strings to splice into the tree."""
    return parse(h).children


def inner(n):
    return "".join(c if isinstance(c, str) else c.html() for c in n.children)


def text(n):
    return re.sub(r"<[^>]+>", "", inner(n)).strip()


# ----------------------------------------------------------------------------- 1. band + kv
def band(tb: Node):
    els = tb.elements()
    get = lambda c: next((e for e in els if c in e.cls()), None)  # noqa: E731
    title, sub, authors, date = get("c-doc-title"), get("c-doc-subtitle"), get("c-doc-authors"), get("c-doc-date")
    meta, abstract = get("c-doc-meta"), get("c-doc-abstract")
    rows = []
    if meta:
        for r in meta.elements():
            dt = find(r, lambda x: x.tag == "dt")
            dd = find(r, lambda x: x.tag == "dd")
            rows.append((r.attrs.get("data-key", ""), inner(dt) if dt else "", inner(dd) if dd else ""))
    rep = next((r for r in rows if r[0].lower() in REPORT_KEYS), None)
    kv = []
    for r in rows:
        if r is rep:
            continue
        kv.append(f'<tr class="c-doc-meta-row" data-key="{r[0]}"><th scope="row">{r[1]}</th><td>{r[2]}</td></tr>')
    if authors:
        a = inner(authors)
        lead = re.match(r"(?i)(prepared by\s+)(.*)", a, re.S)
        val = f'<span class="ds-lead">{lead.group(1)}</span>{lead.group(2)}' if lead else a
        kv.append(f'<tr data-key="authors"><th scope="row">Prepared by</th><td>{val}</td></tr>')
    docno = (f'<b class="ds-docno" data-from="meta">{rep[2]}</b>' if rep
             else '<b class="ds-docno"><span class="ds-dsno"></span></b>')
    parts = ['<header class="c-titleblock ds-band">', '<div class="ds-band-main">',
             title.html() if title else "", sub.html() if sub else "", '</div>',
             f'<div class="ds-docid">{docno}', date.html() if date else "", '</div>', '</header>']
    if abstract:
        parts.append(f'<div class="ds-abstract">{abstract.html()}</div>')
    kv_html = ('<div class="c-scroll ds-kv"><table class="ds-kvt"><tbody>' + "".join(kv) +
               '</tbody></table></div>') if kv else ""
    return "\n".join(p for p in parts if p) + "\n", kv_html


# ----------------------------------------------------------------------------- 2. front
def front(summary: Node, kv_html: str) -> bool:
    kids = summary.children
    blocks = [c for c in kids if isinstance(c, Node) and c.tag in ("p", "ol", "ul", "blockquote", "div", "figure")]
    subs = [c for c in kids if isinstance(c, Node) and c.tag == "section"]
    lst = next((i for i, b in enumerate(blocks) if b.tag in ("ol", "ul")), None)
    if lst is None or not blocks:
        if kv_html:
            h = next((c for c in kids if isinstance(c, Node) and c.tag.startswith("h")), None)
            at = kids.index(h) + 1 if h else 0
            kids[at:at] = frag(kv_html)
        return False
    left = [blocks[0]]
    if lst - 1 > 0:
        left.append(blocks[lst - 1])
    left.append(blocks[lst])
    right = [b for b in blocks if b not in left]
    kf = next((s for s in subs if find(s, lambda x: "c-keyfigures" in x.cls())), None)
    # subsections with no wide figure follow the key figures into the right column, which
    # balances the long list on the left; a subsection with a wide figure stays full width
    side = [s for s in subs if s is kf or not find(
        s, lambda x: x.tag == "figure" and x.attrs.get("data-type") in WIDE_TYPES)]
    first = kids.index(blocks[0])
    for b in blocks:
        kids.remove(b)
    for s in side:
        kids.remove(s)
    col_l = Node("div", {"class": "ds-col ds-col-l"}, '<div class="ds-col ds-col-l">', summary)
    col_l.end = "</div>"
    col_l.children = ["\n"] + sum(([b, "\n"] for b in left), [])
    col_r = Node("div", {"class": "ds-col ds-col-r"}, '<div class="ds-col ds-col-r">', summary)
    col_r.end = "</div>"
    col_r.children = ["\n"] + (frag(kv_html) + ["\n"] if kv_html else []) + sum(([b, "\n"] for b in right), [])
    for s in side:
        col_r.children += [s, "\n"]
    wrap = Node("div", {"class": "ds-front"}, '<div class="ds-front">', summary)
    wrap.end = "</div>"
    wrap.children = ["\n", col_l, "\n", col_r, "\n"]
    kids.insert(first, wrap)
    return True


# ----------------------------------------------------------------------------- 3. key figures
def keyfigures(h: str) -> str:
    def one(m):
        attrs, body = m.group(1), m.group(2)
        trs = []
        for kf in re.finditer(r'<div class="c-kf" data-basis="([^"]*)"><dt class="c-kf-quantity">(.*?)</dt>'
                              r'<dd class="c-kf-value">(.*?)</dd><dd class="c-kf-basis">(.*?)</dd></div>', body, re.S):
            trs.append(f'<tr data-basis="{kf.group(1)}"><th scope="row" class="c-kf-quantity">{kf.group(2)}</th>'
                       f'<td class="c-kf-value">{kf.group(3)}</td><td class="c-kf-basis">{kf.group(4)}</td></tr>')
        if not trs:
            return m.group(0)
        return (f'<div class="c-keyfigures ds-kf"{attrs}><div class="c-scroll">'
                '<table class="c-table ds-kf-table"><thead><tr><th scope="col">Quantity</th>'
                '<th scope="col">Value</th><th scope="col">Basis</th></tr></thead><tbody>\n' +
                "\n".join(trs) + '\n</tbody></table></div></div>\n')
    return re.sub(r'<dl class="c-keyfigures"([^>]*)>(.*?)</dl>\n?', one, h, flags=re.S)


# ----------------------------------------------------------------------------- 4. figures
def caption(fig: Node):
    head = next((e for e in fig.elements() if e.tag == "header" and "c-fig-head" in e.cls()), None)
    cap = next((e for e in fig.elements() if e.tag == "figcaption"), None)
    if not head or not cap:
        return
    tp = find(head, lambda x: "c-fig-title" in x.cls())
    tt = find(head, lambda x: "c-fig-title-text" in x.cls())
    hl = find(head, lambda x: "c-fig-headline" in x.cls())
    lab = find(cap, lambda x: "c-fig-label-cap" in x.cls())
    ct = find(cap, lambda x: "c-fig-caption-text" in x.cls())
    rd = next((e for e in fig.elements() if e.tag == "p" and "c-fig-reads" in e.cls()), None)
    wy = next((e for e in fig.elements() if e.tag == "p" and "c-fig-why" in e.cls()), None)
    ft = '<span class="ds-ft">' + (lab.html() if lab else "") + " " + (tt.html() if tt else "") + "</span>"
    fx = '<span class="ds-fx">'
    if rd:
        rp = text(rd)
        fx += f'<span class="c-fig-reads{" ds-stop" if rp and rp[-1] not in ".?!" else ""}">{inner(rd)}</span> '
        fig.children.remove(rd)
    fx += (ct.html() if ct else "")
    fx += "</span>"
    cap.children = frag(ft + fx)
    for c in cap.children:
        if isinstance(c, Node):
            c.parent = cap
    if wy:   # "why it matters" follows the caption
        fig.children.remove(wy)
        fig.children.insert(fig.children.index(cap) + 1, wy)
        fig.children.insert(fig.children.index(cap) + 1, "\n")
    if hl and text(hl):   # the finding stays above the chart; label and title are in the caption
        head.children = [c for c in head.children if c is not tp]
        return
    i = fig.children.index(head)
    del fig.children[i]
    if i < len(fig.children) and isinstance(fig.children[i], str) and not fig.children[i].strip():
        del fig.children[i]


def gather(sec: Node):
    figs = [c for c in sec.children if isinstance(c, Node) and c.tag == "figure" and "c-figure" in c.cls()]
    if not figs:
        return
    at = sec.children.index(figs[0])
    for f in figs:
        sec.children.remove(f)
    n = len(figs)
    grid = Node("div", {}, f'<div class="ds-tpc{" ds-tpc-one" if n == 1 else ""}">', sec)
    grid.end = "</div>"
    for f in figs:
        if f.attrs.get("data-type") in WIDE_TYPES:
            f.start = f.start.replace('class="c-figure"', 'class="c-figure ds-fig-wide"', 1)
        grid.children += ["\n", f]
        f.parent = grid
    grid.children.append("\n")
    sec.children.insert(at, grid)


def transform(html: str, doc: dict) -> str:
    html = keyfigures(html)
    root = parse(html)
    tb = find(root, lambda x: x.tag == "header" and "c-titleblock" in x.cls())
    kv_html = ""
    if tb:
        band_html, kv_html = band(tb)
        i = tb.parent.children.index(tb)
        tb.parent.children[i:i + 1] = frag(band_html)
    summary = find(root, lambda x: x.tag == "section" and "c-sec-unnumbered" in x.cls()
                   and x.attrs.get("data-level") == "1")
    if summary:
        front(summary, kv_html)
    elif kv_html:
        root.children.insert(1, kv_html)
    for fig in [x for x in walk(root) if x.tag == "figure" and "c-figure" in x.cls()]:
        caption(fig)
    for sec in [x for x in walk(root) if x.tag == "section"]:
        gather(sec)
    out = root.html()
    first = re.search(r'<section class="c-section c-level-1"[^>]*data-number="[^"]+"', out)
    idx = '<div class="ds-index" id="ds-index"></div>\n'
    if first:
        out = out[:first.start()] + idx + out[first.start():]
    return out
