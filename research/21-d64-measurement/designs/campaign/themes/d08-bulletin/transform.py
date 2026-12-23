"""d08 bulletin: build-time restructuring of the shared document into a statistics bulletin.

Moves, wraps and structural labels only; no sentence or number of the content is written here.

1. Title block -> bulletin release header: a "Statistical bulletin" line, the title, the
   subtitle as the lede, and a release list (the date as "Release date", then the front-matter
   rows); the authors line follows.
2. A "Table of contents" after the header: the top-level units of the bulletin, each linking to
   its heading. Every part opener (a numbered level-1 section) gets its own contents list of
   its level-2 sections. Entries copy the headings' own number and title; they are marked as
   cross-references (c-xref), which they are, so the build's number check skips them like any
   other generated reference.
3. "Main points" are the conclusions: `#conclusions` opens the bulletin under that genre label
   (a structural kicker; the heading keeps its own words), its list set as the main points:
   each item's verdict sentence as the lead, its Established / Likely / Open label as a tag,
   the deciding number and consequence under it; the decisions table (`#conclusions-open`)
   follows as its own unit. The summary keeps its title and order; its sub-sections are units.
4. "Things you need to know about this release": a wrapper around section 1 (the benchmark: the
   workload, the law, the statistics) and section 2 (live tasks), which already stand in this
   place, plus Appendix B (symbols and terms) moved in after them.
5. Every heading with a finding: the finding becomes the heading (the same element type and id)
   and the neutral number and title become a label above it, in an <hgroup>.
6. Figures: the label, the headline as the figure's title, then the neutral title as its
   description; the source line moves above the caption, which reads as the figure's notes.
7. "Back to table of contents" at the end of every level-2 section and summary unit; long
   tables get a scroll box with a sticky head.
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


VERDICTS = ("Established", "Likely", "Open")


def points(sec: Node, prefix: str):
    """The conclusions list as the front page's main points (structure only; no text is written).
    Each item's bold verdict sentence is classed `<prefix>-verdict`, the rest of the item is
    wrapped in `span.<prefix>-detail`, and the item carries its own label (the emphasised
    Established / Likely / Open of its last sentence) as `data-verdict`, which the CSS prints
    as the item's badge."""
    lst = next((k for k in sec.elements() if k.tag == "ol" and k.has("c-list")), None)
    if lst is None:
        return None
    add_class(lst, prefix + "-points")
    for li in [k for k in lst.elements() if k.tag == "li"]:
        strong = next((c for c in li.children if c.tag == "strong"), None)
        if strong is None:
            continue
        add_class(strong, prefix + "-verdict")
        rest = li.children[li.children.index(strong) + 1:]
        wrap = el(f'<span class="{prefix}-detail"></span>')
        for c in rest:
            c.remove()
            wrap.append(c)
        li.append(wrap)
        label = next((e for e in wrap.find_all(lambda n: n.tag == "em")
                      if re.sub(r"<[^>]+>", "", e.html()).strip() in VERDICTS), None)
        if label is not None:
            add_class(label, prefix + "-label")
            word = re.sub(r"<[^>]+>", "", label.html()).strip()
            retag(li, "li", add_cls=prefix + "-pt", extra=f'data-verdict="{word}"')
        else:
            add_class(li, prefix + "-pt")
    return lst


BACK = '<p class="b-back"><a href="#contents">Back to table of contents</a></p>\n'


def toc_entry(sec: Node, label_html: str | None = None) -> str:
    """One contents line for a section: its own number and title, as a cross-reference."""
    h = heading_of(sec)
    sid = h.attrs.get("id", "")
    if label_html is None:
        src = h
        if h.parent is not None and h.parent.tag == "hgroup":
            src = next((k for k in h.parent.elements() if k.has("b-label")), h)
        num = src.find(lambda n: n.has("c-secnum"))
        title = src.find(lambda n: n.has("c-title"))
        lead = ""
        if num is not None:
            app = " b-app-num" if sec.has("c-appendix") else ""
            lead = f'<span class="c-secnum b-toc-num{app}">{inner(num)}</span> '
        label_html = lead + f'<span class="c-title">{inner(title) if title else inner(h)}</span>'
    return (f'<li><a class="c-xref b-toc-link" data-xref="sec:{sid}" href="#{sid}">'
            f'{label_html}</a></li>')


# ------------------------------------------------------------------ the transform
def transform(h: str, doc: dict) -> str:
    root = parse(h)
    top = root.elements()

    header = next((n for n in top if n.tag == "header" and n.has("c-titleblock")), None)
    parts = [n for n in top if is_sec(n, 1)]
    summary = next((s for s in parts if s.attrs.get("data-section") == "summary"), None)
    conclusions = next((s for s in parts if s.attrs.get("data-section") == "conclusions"), None)

    # --- 5. findings become the headings; neutral number + title become the label
    for sec in root.find_all(lambda n: is_sec(n)):
        hd = heading_of(sec)
        if hd is None:
            continue
        kids = sec.elements()
        i = kids.index(hd)
        fd = kids[i + 1] if i + 1 < len(kids) else None
        if fd is None or not (fd.tag == "p" and fd.has("c-finding")):
            continue
        level = hd.tag
        # label: the heading's own inner html, in a paragraph
        label = el(f'<p class="b-label">{inner(hd)}</p>')
        # the heading keeps its tag, id and attributes; its content becomes the finding
        newh = Node(level, hd.start, hd.end, attrs=hd.attrs)
        retag(newh, level, add_cls="b-finding-h")
        fd_span = Node("span", fd.start.replace("<p", "<span", 1), "</span>", attrs=fd.attrs)
        for c in list(fd.children):
            fd_span.append(c)
        newh.append(fd_span)
        hg = el('<hgroup class="b-hgroup"></hgroup>')
        hg.append(Node(text="\n"))
        hg.append(label)
        hg.append(Node(text="\n"))
        hg.append(newh)
        hg.append(Node(text="\n"))
        pos = hd.index()
        hd.remove()
        fd.remove()
        sec.insert(pos, hg)

    # --- 6. figures: label, headline (the figure's title), neutral title (its description)
    for fig in root.find_all(lambda n: n.tag == "figure" and n.has("c-figure")):
        head = fig.find(lambda n: n.tag == "header" and n.has("c-fig-head"))
        if head is not None:
            ftitle = head.find(lambda n: n.has("c-fig-title"))
            fhl = head.find(lambda n: n.has("c-fig-headline"))
            flab = ftitle.find(lambda n: n.has("c-fig-label-head")) if ftitle else None
            if ftitle is not None and flab is not None:
                flab.remove()
                lab_p = el('<p class="b-fig-label"></p>')
                lab_p.append(flab)
                # drop the space that separated label and title
                while ftitle.children and ftitle.children[0].text is not None \
                        and not ftitle.children[0].text.strip():
                    ftitle.children.pop(0)
                head.children = [c for c in head.children if c.tag]   # whitespace only
                order = [lab_p] + ([fhl] if fhl is not None else []) + [ftitle]
                for c in order:
                    if c.parent is head:
                        head.children.remove(c)
                rest = head.children
                head.children = []
                for c in order + rest:
                    head.append(Node(text="\n"))
                    head.append(c)
                head.append(Node(text="\n"))
        src = next((c for c in fig.elements() if c.has("c-fig-source")), None)
        cap = next((c for c in fig.elements() if c.has("c-fig-caption")), None)
        if src is not None and cap is not None and src.index() > cap.index():
            src.remove()
            fig.insert(cap.index(), src)
            fig.insert(cap.index(), Node(text="\n"))

    # --- 7a. long tables: scroll box with a sticky head
    for tf in root.find_all(lambda n: n.tag == "figure" and n.has("c-tablefig")):
        body = tf.find(lambda n: n.tag == "tbody")
        rows = [r for r in body.elements() if r.tag == "tr"] if body is not None else []
        if len(rows) > 15:
            sc = tf.find(lambda n: n.has("c-scroll"))
            if sc is not None:
                add_class(sc, "b-tall")
                retag(sc, sc.tag, extra='tabindex="0" role="region" aria-label="'
                      + (tf.attrs.get("data-label") or "Table") + '"')

    # --- 3. Main points = the conclusions; the summary follows under its own title
    if conclusions is not None:
        add_class(conclusions, "b-mainpoints")
        points(conclusions, "b")
        hb = head_block(conclusions)
        if hb is not None:
            conclusions.insert(hb.index(), el('<p class="b-kicker">Main points</p>'))
    for unit in (conclusions, summary):
        if unit is None:
            continue
        # back link after the unit's own content, before its sub-sections
        subs = [k for k in unit.elements() if is_sec(k)]
        back = el(BACK)
        if subs:
            unit.insert(subs[0].index(), back)
        else:
            unit.append(back)
        for s in subs:
            add_class(s, "b-unit")

    # --- 4. Things you need to know about this release
    by_id = {p.attrs.get("data-section"): p for p in parts}
    know_secs = [by_id[k] for k in ("bm", "live") if k in by_id]
    app = by_id.get("app")
    app_terms = None
    if app is not None:
        app_terms = next((s for s in app.elements()
                          if is_sec(s) and s.attrs.get("data-section") == "app-terms"), None)
    know = None
    if know_secs:
        know = el('<div class="b-know" id="things-you-need-to-know"></div>')
        know.append(Node(text="\n"))
        know.append(el('<h1 class="b-know-h">Things you need to know about this release</h1>'))
        know.append(Node(text="\n"))
        pos = know_secs[0].index()
        for s in know_secs:
            s.remove()
            know.append(s)
            know.append(Node(text="\n"))
        if app_terms is not None:
            app_terms.remove()
            add_class(app_terms, "b-moved")
            know.append(app_terms)
            know.append(Node(text="\n"))
        root.insert(pos, know)

    # --- 7b. back links at the end of every level-2 section
    for s in root.find_all(lambda n: is_sec(n, 2)):
        s.append(el(BACK))

    # --- 2b. part openers: contents of the part
    for p in [n for n in root.walk() if is_sec(n, 1)]:
        if p is summary or p is conclusions:
            continue
        subs = [s for s in p.elements() if is_sec(s, 2)]
        if len(subs) < 2:
            continue
        hd = head_block(p)
        nav = el(f'<nav class="b-partnav" aria-label="Contents of this part"><ol class="b-partnav-list">'
                 + "".join(toc_entry(s) for s in subs) + '</ol></nav>')
        p.insert(hd.index() + 1, nav)
        p.insert(hd.index() + 1, Node(text="\n"))
        add_class(p, "b-part")

    # --- 1. the release header
    if header is not None:
        add_class(header, "b-release-head")
        title = header.find(lambda n: n.has("c-doc-title"))
        date = header.find(lambda n: n.has("c-doc-date"))
        authors = header.find(lambda n: n.has("c-doc-authors"))
        meta = header.find(lambda n: n.tag == "dl" and n.has("c-doc-meta"))
        if title is not None:
            header.insert(title.index(), el('<p class="b-kind">Statistical bulletin</p>'))
            header.insert(title.index(), Node(text="\n"))
        if meta is None and date is not None:
            meta = el('<dl class="c-doc-meta"></dl>')
            header.append(meta)
        if date is not None:
            date.remove()
            row = el('<div class="c-doc-meta-row" data-key="release-date"><dt>Release date</dt>'
                     '<dd></dd></div>')
            dd = row.find(lambda n: n.tag == "dd")
            for c in list(date.children):
                dd.append(c)
            meta.insert(0, row)
            meta.insert(0, Node(text="\n"))
        if authors is not None and meta is not None:
            authors.remove()
            header.insert(meta.index() + 1, authors)
            header.insert(meta.index() + 1, Node(text="\n"))

    # --- 2a. the table of contents
    entries = []
    for n in root.elements():
        if n is conclusions or n is summary:
            entries.append(toc_entry(n))
            for s in [k for k in n.elements() if is_sec(k)]:
                entries.append(toc_entry(s))
        elif n is know:
            sub = "".join(toc_entry(s) for s in n.elements() if is_sec(n=s))
            entries.append('<li><a class="c-xref b-toc-link" href="#things-you-need-to-know">'
                           '<span class="c-title">Things you need to know about this release</span>'
                           f'</a><ol class="b-toc-sub">{sub}</ol></li>')
        elif is_sec(n, 1):
            if n.has("c-appendix"):
                sub = "".join(toc_entry(s) for s in n.elements() if is_sec(s, 2))
                e = toc_entry(n)
                entries.append(e[:-5] + f'<ol class="b-toc-sub">{sub}</ol></li>')
            else:
                entries.append(toc_entry(n))
    nav = el('<nav class="b-toc" id="contents" aria-labelledby="contents-h">'
             '<h2 class="b-toc-h" id="contents-h">Table of contents</h2>'
             f'<ol class="b-toc-list">{"".join(entries)}</ol></nav>')
    # the contents list follows the conclusions, so the main points open the report
    if conclusions is not None and conclusions.parent is root:
        at = conclusions.index() + 1
    else:
        at = header.index() + 1 if header is not None else 0
    root.insert(at, nav)
    root.insert(at, Node(text="\n"))

    return root.html()
