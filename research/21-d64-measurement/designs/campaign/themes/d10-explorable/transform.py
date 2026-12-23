"""d10 explorable: build-time restructuring of the shared document into an interactive article.

Moves, wraps and structural labels only; no sentence or number of the content is written here.

1. Title block -> article head: title, the subtitle as the description, a byline row (the date
   as "Published", then the front-matter rows); the authors line follows.
2. "Contents" after the byline: every part, with its sections run in after it. Entries copy the
   headings' own number and title and are marked as cross-references (c-xref), so the build's
   number check skips them like any other generated reference.
3. The summary's own text gets a right gutter holding its key figures (the key-figures section is
   moved into the gutter).
4. Figures: one caption under the chart, as the article's figures have: the label, the neutral
   title, the headline and the caption text, then the source line.
5. Time-series figures (x is minutes) are gathered per link group and section into a "lead"
   block (figures of one cluster side by side); genre.js puts the scrubber and the readout at its
   head. Without scripts the block is simply the figures.
"""
from html.parser import HTMLParser
import re

VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "col", "source", "area", "base",
        "embed", "param", "track"}


# ------------------------------------------------------------------ a lossless little tree
class Node:
    __slots__ = ("tag", "start", "end", "children", "text", "parent", "attrs")

    def __init__(self, tag=None, start="", end="", text=None, attrs=None):
        self.tag, self.start, self.end, self.text = tag, start, end, text
        self.children: list[Node] = []
        self.parent: Node | None = None
        self.attrs = dict(attrs or [])

    # attributes are read from the parsed tag; a changed start tag is written as a new string
    def cls(self) -> set:
        return set((self.attrs.get("class") or "").split())

    def has(self, c: str) -> bool:
        return c in self.cls()

    def html(self) -> str:
        if self.text is not None:
            return self.text
        return self.start + "".join(c.html() for c in self.children) + self.end

    def append(self, n: "Node"):
        n.parent = self
        self.children.append(n)

    def insert(self, i: int, n: "Node"):
        n.parent = self
        self.children.insert(i, n)

    def remove(self):
        if self.parent is not None:
            self.parent.children.remove(self)
            self.parent = None
        return self

    def index(self) -> int:
        return self.parent.children.index(self)

    def elements(self):
        return [c for c in self.children if c.tag]

    def walk(self):
        for c in self.children:
            if c.tag:
                yield c
                yield from c.walk()

    def find_all(self, pred):
        return [n for n in self.walk() if pred(n)]

    def find(self, pred):
        for n in self.walk():
            if pred(n):
                return n
        return None


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.root = Node(tag="#root")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, self.get_starttag_text(), "" if tag in VOID else f"</{tag}>", attrs=attrs)
        self.cur.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.append(Node(tag, self.get_starttag_text(), "", attrs=attrs))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is self.root:          # stray end tag: keep it as text
            self.cur.append(Node(text=f"</{tag}>"))
            return
        self.cur = n.parent

    def handle_data(self, data):
        self.cur.append(Node(text=data))

    def handle_entityref(self, name):
        self.cur.append(Node(text=f"&{name};"))

    def handle_charref(self, name):
        self.cur.append(Node(text=f"&#{name};"))

    def handle_comment(self, data):
        self.cur.append(Node(text=f"<!--{data}-->"))

    def handle_decl(self, decl):
        self.cur.append(Node(text=f"<!{decl}>"))


def parse(h: str) -> Node:
    b = _Builder()
    b.feed(h)
    b.close()
    return b.root


def frag(h: str) -> list[Node]:
    r = parse(h)
    out = list(r.children)
    for n in out:
        n.parent = None
    return out


def el(h: str) -> Node:
    return [n for n in frag(h) if n.tag][0]


def retag(n: Node, tag: str, add_cls: str = "", extra: str = ""):
    """Change an element's tag (and optionally add classes / attributes) keeping its attributes."""
    start = n.start
    m = re.match(r"<\s*([a-zA-Z0-9]+)", start)
    start = "<" + tag + start[m.end():]
    if add_cls:
        if re.search(r'\sclass="', start):
            start = re.sub(r'\sclass="([^"]*)"', lambda k: f' class="{k.group(1)} {add_cls}"', start, 1)
        else:
            start = start[:-1] + f' class="{add_cls}">'
        n.attrs["class"] = ((n.attrs.get("class") or "") + " " + add_cls).strip()
    if extra:
        start = start[:-1] + " " + extra + ">"
    n.start = start
    n.tag = tag
    if n.end:
        n.end = f"</{tag}>"


def add_class(n: Node, c: str):
    retag(n, n.tag, add_cls=c)


def is_sec(n: Node, level=None) -> bool:
    if n.tag != "section" or not n.has("c-section"):
        return False
    return level is None or n.attrs.get("data-level") == str(level)


def heading_of(sec: Node):
    for c in sec.elements():
        if c.tag in ("h1", "h2", "h3", "h4", "h5", "h6") and c.has("c-h"):
            return c
        if c.tag == "hgroup":
            return next((k for k in c.elements() if k.has("c-h")), None)
    return None


def head_block(sec: Node):
    """The heading, or the hgroup that holds it (what the part contents go after)."""
    h = heading_of(sec)
    return h.parent if h is not None and h.parent is not sec else h


def inner(n: Node) -> str:
    return "".join(c.html() for c in n.children)




def xref_entry(sec: Node, tag: str = "li") -> str:
    h = heading_of(sec)
    sid = h.attrs.get("id", "")
    num = h.find(lambda n: n.has("c-secnum"))
    title = h.find(lambda n: n.has("c-title"))
    lead = f'<span class="c-secnum">{inner(num)}</span> ' if num is not None else ""
    app = " x-app" if sec.has("c-appendix") else ""
    return (f'<{tag} class="x-toc-item{app}"><a class="c-xref x-toc-link" data-xref="sec:{sid}" '
            f'href="#{sid}">{lead}<span class="c-title">{inner(title) if title else inner(h)}'
            f'</span></a></{tag}>')


TIME_X = re.compile(r"minute|hour|time|elapsed", re.I)


def transform(h: str, doc: dict) -> str:
    root = parse(h)
    top = root.elements()
    header = next((n for n in top if n.tag == "header" and n.has("c-titleblock")), None)
    parts = [n for n in top if is_sec(n, 1)]
    summary = next((s for s in parts if s.attrs.get("data-section") == "summary"), None)

    # --- 4. figure captions
    for fig in root.find_all(lambda n: n.tag == "figure" and n.has("c-figure")):
        head = next((c for c in fig.elements() if c.tag == "header" and c.has("c-fig-head")), None)
        cap = next((c for c in fig.elements() if c.has("c-fig-caption")), None)
        src = next((c for c in fig.elements() if c.has("c-fig-source")), None)
        if head is None or cap is None:
            continue
        title = head.find(lambda n: n.has("c-fig-title-text"))
        hl = head.find(lambda n: n.has("c-fig-headline"))
        ctext = cap.find(lambda n: n.has("c-fig-caption-text"))
        label = cap.find(lambda n: n.has("c-fig-label-cap"))
        pieces = []
        if title is not None:
            title.remove()
            add_class(title, "x-cap-title")
            pieces.append(title)
            t = re.sub(r"<[^>]+>", "", title.html()).strip()
            if t and t[-1] not in ".?!:":
                title.append(Node(text='<span class="x-stop">.</span>'))
        if hl is not None:
            hl.remove()
            span = Node("span", hl.start.replace("<p", "<span", 1), "</span>", attrs=hl.attrs)
            for c in list(hl.children):
                span.append(c)
            add_class(span, "x-cap-headline")
            t = re.sub(r"<[^>]+>", "", span.html()).strip()
            if t and t[-1] not in ".?!:":
                span.append(Node(text='<span class="x-stop">.</span>'))
            pieces.append(span)
        # caption: label, title, headline, then the caption's own text
        cap.children = []
        if label is not None:
            cap.append(label)
        for p in pieces:
            cap.append(Node(text=" "))
            cap.append(p)
        if ctext is not None:
            cap.append(Node(text=" "))
            cap.append(ctext)
        head.remove()
        if src is not None and src.index() < cap.index():
            src.remove()
            fig.insert(cap.index() + 1, src)

    # --- 5. time-series clusters -> lead blocks
    figs_by_id = {f["id"]: f for f in doc.get("figures", [])}
    clusters: dict = {}
    order = []
    for fig in root.find_all(lambda n: n.tag == "figure" and n.has("c-figure")):
        fid = fig.attrs.get("data-figure")
        f = figs_by_id.get(fid) or {}
        if f.get("type") not in ("timeseries_band", "lines"):
            continue
        if not TIME_X.search(str(f.get("x_col") or "")):
            continue
        group = f.get("link") or ("x:" + str(f.get("x_col")))
        key = (group, f.get("section") or fig.attrs.get("data-section"))
        if key not in clusters:
            clusters[key] = []
            order.append(key)
        clusters[key].append(fig)
    for key in order:
        figs = clusters[key]
        first = figs[0]
        parent = first.parent
        cls = "x-lead x-pair" if len(figs) > 1 else "x-lead"
        ids = " ".join(f.attrs.get("data-figure", "") for f in figs)
        wrap = el(f'<div class="{cls}" data-group="{key[0]}" data-figures="{ids}"></div>')
        pos = first.index()
        for f in figs:
            f.remove()
            wrap.append(Node(text="\n"))
            wrap.append(f)
        wrap.append(Node(text="\n"))
        parent.insert(pos, wrap)

    # --- tables: wide ones get the page width, long ones a scroll box with a sticky head
    for tf in root.find_all(lambda n: n.tag == "figure" and n.has("c-tablefig")):
        head = tf.find(lambda n: n.tag == "thead")
        ncols = len([c for c in head.find(lambda n: n.tag == "tr").elements()]) if head is not None else 0
        if ncols >= 7:
            add_class(tf, "x-wide")
        body = tf.find(lambda n: n.tag == "tbody")
        rows = [r for r in body.elements() if r.tag == "tr"] if body is not None else []
        if len(rows) > 15:
            sc = tf.find(lambda n: n.has("c-scroll"))
            if sc is not None:
                add_class(sc, "x-tall")
                retag(sc, sc.tag, extra='tabindex="0" role="region" aria-label="'
                      + (tf.attrs.get("data-label") or "Table") + '"')

    # --- 3. summary gutter with the key figures
    if summary is not None:
        kf = next((s for s in summary.elements()
                   if is_sec(s) and s.find(lambda n: n.tag == "dl" and n.has("c-keyfigures"))), None)
        hd = heading_of(summary)
        own = [c for c in summary.children if not (c.tag and (is_sec(c) or c is hd))]
        grid = el('<div class="x-with-gutter"></div>')
        main = el('<div class="x-main"></div>')
        for c in own:
            c.remove()
            main.append(c)
        grid.append(main)
        if kf is not None:
            kf.remove()
            aside = el('<aside class="x-gutter x-keyfig"></aside>')
            add_class(kf, "x-kf-sec")
            aside.append(kf)
            grid.append(aside)
        first_sub = next((c for c in summary.elements() if is_sec(c)), None)
        at = summary.children.index(first_sub) if first_sub is not None else len(summary.children)
        summary.insert(at, grid)
        summary.insert(at, Node(text="\n"))

    # --- 1. article head
    if header is not None:
        add_class(header, "x-head")
        date = header.find(lambda n: n.has("c-doc-date"))
        authors = header.find(lambda n: n.has("c-doc-authors"))
        meta = header.find(lambda n: n.tag == "dl" and n.has("c-doc-meta"))
        if meta is None:
            meta = el('<dl class="c-doc-meta"></dl>')
            header.append(meta)
        if date is not None:
            date.remove()
            row = el('<div class="c-doc-meta-row" data-key="published"><dt>Published</dt><dd></dd></div>')
            dd = row.find(lambda n: n.tag == "dd")
            for c in list(date.children):
                dd.append(c)
            meta.insert(0, row)
        if authors is not None:
            authors.remove()
            header.insert(meta.index() + 1, authors)
            header.insert(meta.index() + 1, Node(text="\n"))

    # --- 2. contents
    items = []
    for n in root.elements():
        if not is_sec(n, 1):
            continue
        subs = [s for s in n.elements() if is_sec(s, 2)]
        if n is summary:
            # the key figures moved into the gutter: still listed
            subs = [s for s in n.walk() if is_sec(s, 2)]
        head_entry = xref_entry(n, "span")
        sub_html = "".join(xref_entry(s) for s in subs)
        items.append(f'<li class="x-toc-part">{head_entry}'
                     + (f'<ul class="x-toc-sub">{sub_html}</ul>' if sub_html else "") + '</li>')
    nav = el('<nav class="x-toc" id="contents" aria-labelledby="contents-h">'
             '<h2 class="x-toc-h" id="contents-h">Contents</h2>'
             f'<ol class="x-toc-list">{"".join(items)}</ol></nav>')
    at = header.index() + 1 if header is not None else 0
    root.insert(at, nav)
    root.insert(at, Node(text="\n"))
    return root.html()
