"""d07 research note: restructure the shared document as a bank-style research note.

Form only; no text or number is added, removed or changed.

- Masthead: the authors and date lines go on the rule line above the headline; the title
  block's meta rows move into the key-data column.
- Front page: the conclusions (`#conclusions`). Its list becomes the front-page points: each
  item's verdict sentence as the bold lead, its Established / Likely / Open label as the tag
  over it (the item's own emphasised word, printed from `data-verdict`), the deciding number
  and consequence under it. The key figures (the summary's `<!-- keyfigures -->` section) are
  the key-data column beside them; the decisions table (`#conclusions-open`) follows.
- Exhibits: figures and tables are numbered as one "Exhibit n" sequence in document order
  (labels and cross-references only, which are numbering elements); source lines read
  "Source: ..." (the structural word "Data:" is replaced); a table caption's first sentence is
  wrapped as its title.
- Dense body: adjacent charts are paired side by side, a short text run is set beside the chart
  that follows it, a medium text run is set in two columns (CSS stacks all three when narrow).
- Back section: the caveats and limits sections and the provenance sections are moved, whole
  and in document order, to a disclosures-style band at the end.
"""
from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
        "track", "wbr"}


# ----------------------------------------------------------------------------- a small tree
class El:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None, children=None):
        self.tag = tag
        self.attrs = [list(a) for a in (attrs or [])]
        self.children = []
        self.parent = None
        for c in children or []:
            self.append(c)

    # attributes
    def get(self, k, default=None):
        for a in self.attrs:
            if a[0] == k:
                return a[1] if a[1] is not None else ""
        return default

    def set(self, k, v):
        for a in self.attrs:
            if a[0] == k:
                a[1] = v
                return
        self.attrs.append([k, v])

    def classes(self):
        return (self.get("class") or "").split()

    def has(self, c):
        return c in self.classes()

    def add_class(self, *cs):
        cur = self.classes()
        self.set("class", " ".join(cur + [c for c in cs if c not in cur]))

    # tree
    def append(self, c):
        if isinstance(c, str):
            c = Text(c)
        c.parent = self
        self.children.append(c)
        return c

    def insert(self, i, c):
        if isinstance(c, str):
            c = Text(c)
        c.parent = self
        self.children.insert(i, c)
        return c

    def remove(self, c):
        self.children.remove(c)
        c.parent = None
        return c

    def elements(self):
        return [c for c in self.children if isinstance(c, El)]

    def first(self, pred):
        for c in self.children:
            if isinstance(c, El) and pred(c):
                return c
        return None

    def walk(self):
        for c in self.children:
            if isinstance(c, El):
                yield c
                yield from c.walk()

    def text(self):
        out = []
        for c in self.children:
            out.append(c.text() if isinstance(c, El) else html.unescape(c.raw))
        return "".join(out)

    def html(self):
        if self.tag == "#root":
            return "".join(c.html() for c in self.children)
        a = "".join(f' {k}' if v is None else f' {k}="{html.escape(v, quote=True)}"'
                    for k, v in self.attrs)
        if self.tag in VOID:
            return f"<{self.tag}{a}>"
        return f"<{self.tag}{a}>" + "".join(c.html() for c in self.children) + f"</{self.tag}>"


class Text:
    __slots__ = ("raw", "parent")

    def __init__(self, raw):
        self.raw = raw
        self.parent = None

    def html(self):
        return self.raw

    def text(self):
        return html.unescape(self.raw)


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.root = El("#root")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        el = self.cur.append(El(tag, attrs))
        if tag not in VOID:
            self.cur = el

    def handle_startendtag(self, tag, attrs):
        self.cur.append(El(tag, attrs))

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def _text(self, raw):
        last = self.cur.children[-1] if self.cur.children else None
        if isinstance(last, Text):
            last.raw += raw  # one text node per run, so a sentence end next to an entity is seen
        else:
            self.cur.append(Text(raw))

    def handle_data(self, data):
        self._text(data)

    def handle_entityref(self, name):
        self._text(f"&{name};")

    def handle_charref(self, name):
        self._text(f"&#{name};")

    def handle_comment(self, data):
        self.cur.append(Text(f"<!--{data}-->"))


def parse(h):
    p = _Parser()
    p.feed(h)
    p.close()
    return p.root


def E(tag, cls=None, children=None, **attrs):
    a = [["class", cls]] if cls else []
    a += [[k.replace("_", "-"), v] for k, v in attrs.items()]
    return El(tag, a, children)


# ----------------------------------------------------------------------------- helpers
def is_section(n, level=None):
    return isinstance(n, El) and n.tag == "section" and n.has("c-section") and (
        level is None or n.has(f"c-level-{level}"))


def heading_of(sec):
    return sec.first(lambda c: c.has("c-h"))


def detach(n):
    if n.parent is not None:
        n.parent.remove(n)
    return n


def is_ws(n):
    return isinstance(n, Text) and not n.raw.strip()


SENT_END = re.compile(r"(?<=[^\s.][.])\s+(?=[A-Z\"“(]|&quot;|&ldquo;|&#)")


def wrap_first_sentence(el, cls):
    """Wrap the children of `el` up to the end of its first sentence in span.cls (text unchanged).
    Returns True when a sentence boundary was found in a text node of `el` itself."""
    for i, c in enumerate(el.children):
        if not isinstance(c, Text):
            continue
        m = SENT_END.search(c.raw)
        if not m:
            continue
        head, tail = c.raw[:m.start()], c.raw[m.start():]
        lead = E("span", cls)
        for k in el.children[:i]:
            lead.append(k)
        lead.append(Text(head))
        rest = el.children[i + 1:]
        el.children = []
        el.append(lead)
        el.append(Text(tail))
        for k in rest:
            el.append(k)
        return True
    return False


def load_figure_specs():
    data_dir = Path(__file__).resolve().parents[2] / "data"
    out = {}
    for p in sorted(data_dir.glob("*-figures.json")):
        try:
            for s in json.loads(p.read_text()):
                out[s.get("id")] = s
        except Exception:  # noqa: BLE001 -- a broken file means no pairing hints, never a failure
            continue
    return out


VERDICTS = ("Established", "Likely", "Open")


def points(lst):
    """The conclusions list as front-page points (structure only; no text is written)."""
    lst.add_class("rn-points")
    for li in lst.elements():
        strong = next((c for c in li.children if isinstance(c, El) and c.tag == "strong"), None)
        if strong is None:
            continue
        strong.add_class("rn-verdict")
        rest = li.children[li.children.index(strong) + 1:]
        wrap = E("span", "rn-detail")
        for c in rest:
            li.remove(c)
            wrap.append(c)
        li.append(wrap)
        li.add_class("rn-pt")
        label = next((e for e in wrap.walk() if e.tag == "em" and e.text().strip() in VERDICTS), None)
        if label is not None:
            label.add_class("rn-label")
            li.set("data-verdict", label.text().strip())


# ----------------------------------------------------------------------------- exhibits
def renumber_exhibits(root, word):
    """One 'Exhibit n' sequence over figures and tables in document order (labels and
    cross-references only; both are numbering elements)."""
    num, n = {}, 0
    for el in root.walk():
        if el.tag == "figure" and (el.has("c-figure") or el.has("c-tablefig")):
            key = ("fig:" + (el.get("data-figure") or "")) if el.has("c-figure") else (
                "tab:" + (el.get("data-table") or ""))
            n += 1
            num[key] = n
            lab = f"{word} {n}"
            el.set("data-label", lab)
            el.set("data-exhibit", str(n))
            for sub in el.walk():
                if sub.has("c-fig-label") or sub.has("c-tab-label"):
                    sub.children = []
                    sub.append(lab)
                if sub.has("c-fig-caption") or sub.has("c-tab-caption"):
                    sub.set("data-label", lab)
    for a in root.walk():
        if a.tag == "a" and a.has("c-xref"):
            key = a.get("data-xref") or ""
            if key in num:
                a.children = []
                a.append(f"{word} {num[key]}")


def style_exhibit(fig):
    """Source lines read 'Source: ...'; a table caption's first sentence becomes its title."""
    for p in fig.walk():
        if p.tag == "p" and (p.has("c-fig-source") or p.has("c-tab-source")):
            first = p.children[0] if p.children else None
            if isinstance(first, Text) and first.raw.startswith("Data: "):
                first.raw = first.raw[len("Data: "):]
            p.insert(0, E("span", "rn-src", ["Source: "]))
        if p.has("c-tab-text"):
            if not wrap_first_sentence(p, "rn-ex-title"):
                p.add_class("rn-ex-title-all")


# ----------------------------------------------------------------------------- two-column body
TEXT_TAGS = {"p", "ul", "ol", "blockquote"}


def kind_of(n, specs):
    if not isinstance(n, El):
        return "ws" if is_ws(n) else "other"
    if n.tag in TEXT_TAGS and not n.has("c-finding"):
        return "text"
    if n.tag == "figure" and n.has("c-figure"):
        s = specs.get(n.get("data-figure")) or {}
        wide = (n.get("data-type") == "timeline" or (s.get("roles") or {}).get("facet"))
        return "wide" if wide else "chart"
    return "other"


def text_len(nodes):
    return sum(len(n.text()) for n in nodes if isinstance(n, El))


def densify(container, specs):
    """Pair adjacent charts side by side; set a short text run beside the chart that follows it;
    set a medium text run in two columns. Widths below the breakpoint stack (CSS)."""
    kids = [c for c in container.children if not is_ws(c)]
    kinds = [kind_of(c, specs) for c in kids]
    out, i = [], 0
    while i < len(kids):
        k = kinds[i]
        if k == "chart" and i + 1 < len(kids) and kinds[i + 1] == "chart":
            out.append(E("div", "rn-pair", [kids[i], kids[i + 1]]))
            i += 2
            continue
        if k == "text":
            j = i
            while j < len(kids) and kinds[j] == "text":
                j += 1
            run = kids[i:j]
            n = text_len(run)
            nxt_chart = j < len(kids) and kinds[j] == "chart" and not (
                j + 1 < len(kids) and kinds[j + 1] == "chart")
            if nxt_chart and 250 <= n <= 1500:
                out.append(E("div", "rn-side", [E("div", "rn-side-text", run), kids[j]]))
                i = j + 1
                continue
            if len(run) >= 2 and 700 <= n <= 3200:
                out.append(E("div", "rn-cols", run))
            else:
                out.extend(run)
            i = j
            continue
        out.append(kids[i])
        i += 1
    container.children = []
    for n in out:
        container.append(n)


# ----------------------------------------------------------------------------- transform
def transform(h: str, doc: dict) -> str:
    root = parse(h)
    specs = load_figure_specs()
    parts = [c for c in root.children if is_section(c, 1)]
    tb = root.first(lambda c: c.has("c-titleblock"))

    # masthead: authors and date on the rule line above the headline
    meta_dl = None
    if tb is not None:
        authors = tb.first(lambda c: c.has("c-doc-authors"))
        date = tb.first(lambda c: c.has("c-doc-date"))
        meta_dl = tb.first(lambda c: c.has("c-doc-meta"))
        mast = E("div", "rn-mast", [detach(x) for x in (authors, date) if x is not None])
        tb.insert(0, mast)
        if meta_dl is not None:
            detach(meta_dl)

    # front page: key data column beside the summary
    front = next((p for p in parts if heading_of(p) is not None
                  and heading_of(p).has("c-unnumbered") and not p.has("c-appendix")), None)
    if front is not None:
        front.add_class("rn-front-sec")
        # key data: the key-figures section, wherever it stands in the front matter (the summary)
        kf_sec = next((s for p in parts if heading_of(p) is not None
                       and heading_of(p).has("c-unnumbered") and not p.has("c-appendix")
                       for s in p.walk() if is_section(s, 2)
                       and s.first(lambda c: c.has("c-keyfigures")) is not None), None)
        aside = E("aside", "rn-kd")
        if kf_sec is not None:
            detach(kf_sec)
            aside.append(kf_sec)
        if meta_dl is not None:
            aside.append(meta_dl)
        own = [c for c in front.children if not is_section(c)]
        subs = [c for c in front.children if is_section(c)]
        main = E("div", "rn-summary")
        for c in own:
            if isinstance(c, El) and c.tag in ("ol", "ul"):
                points(c)
            main.append(c)
        front.children = []
        front.append(E("div", "rn-front", [aside, main]))
        for s in subs:
            front.append(s)

    # back section: caveats and provenance, moved (in document order) to the end
    moved_cav, moved_prov = [], []
    for s in [n for n in root.walk() if is_section(n, 2)]:
        sid = s.get("data-section") or ""
        if re.search(r"-(caveats|limits)$", sid):
            moved_cav.append(s)
        elif re.search(r"-provenance$", sid):
            moved_prov.append(s)
    if moved_cav or moved_prov:
        back = E("div", "rn-disclosures", [detach(s) for s in moved_cav + moved_prov],
                 aria_label="Caveats and provenance")
        for s in back.elements():
            s.add_class("rn-moved")
        last = parts[-1] if parts else None
        idx = root.children.index(last) + 1 if last is not None and last.parent is root else len(
            root.children)
        root.insert(idx, back)

    # exhibits: one sequence, source lines, table titles
    word = "Exhibit"
    renumber_exhibits(root, word)
    for el in list(root.walk()):
        if el.tag == "figure" and (el.has("c-figure") or el.has("c-tablefig")):
            style_exhibit(el)

    # dense body: every section (and part intro) outside the front page and the back section
    for sec in [n for n in root.walk() if is_section(n)]:
        if sec is front or sec.has("rn-moved") or any(
                isinstance(a, El) and a.tag == "aside" for a in _ancestors(sec)):
            continue
        densify(sec, specs)

    # long tables: a bounded box with the column heads kept in view
    for t in root.walk():
        if t.tag == "table" and t.has("c-table"):
            body = t.first(lambda c: c.tag == "tbody")
            nrows = len([r for r in body.elements() if r.tag == "tr"]) if body else 0
            if nrows > 20 and isinstance(t.parent, El) and t.parent.has("c-scroll"):
                t.parent.add_class("rn-long")
    return root.html()


def _ancestors(n):
    p = n.parent
    while p is not None:
        yield p
        p = p.parent
