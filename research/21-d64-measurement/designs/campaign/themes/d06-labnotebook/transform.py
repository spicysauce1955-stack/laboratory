"""d06 lab notebook: restructure the shared document into notebook entries.

Form only; no text or number is added, removed or changed.

- The summary (the unnumbered front part) becomes the first entry, the conclusion.
- Every numbered part opens with a part entry (its heading and any text before its first
  `##`), and every `##` section becomes one entry: a rail on the left (section number moved
  out of the heading, time stamp where the runs datasets give one) and a body on the right.
- Theory parts (before the first part with runs of its own) and appendices are styled as the
  notebook's reference pages (class `nb-ref`; the theory part opener's rail says Background).
- Field labels (Aim, Method, Parameters, Result, Decision) only where the section's own content
  is that: the section id names aims, method, parameters or decisions, or (Result) the section
  carries a finding; left out when the heading already says it ("Aims", "Method").
- Time stamps come only from `data/*-runs.json` (the datasets doc.json lists in
  `runs_datasets`), and only run starts are used: a part is stamped with its own runs' first
  start (a part owns a runs dataset named after it that holds a single phase); a `##`/`###`
  section only when its title names runs by label ("Run 1: ...", "..., P1-D56", "Runs D1–D5").
  A day row goes in wherever the date changes. Stamps are written as empty `<time datetime>`
  elements that genre.js prints, so the numbers in the text are unchanged.
"""
from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
        "track", "wbr"}
JOB_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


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

    def handle_data(self, data):
        self.cur.append(Text(data))

    def handle_entityref(self, name):
        self.cur.append(Text(f"&{name};"))

    def handle_charref(self, name):
        self.cur.append(Text(f"&#{name};"))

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


# ----------------------------------------------------------------------------- runs data
def load_runs(doc):
    want = set(doc.get("runs_datasets") or [])
    data_dir = Path(__file__).resolve().parents[2] / "data"
    out = {}
    for p in sorted(data_dir.glob("*-runs.json")):
        try:
            obj = json.loads(p.read_text())
        except Exception:  # noqa: BLE001 -- a broken file means no stamps, never a failed build
            continue
        for k, ds in obj.items():
            if k not in want or not isinstance(ds, dict):
                continue
            cols = ds.get("columns") or []
            rows = [dict(zip(cols, r)) for r in ds.get("rows") or []]
            # runs = lab jobs (job-id shaped); infrastructure rows (a watcher droplet) carry no
            # run time
            out[k] = [r for r in rows if JOB_ID.match(str(r.get("run") or ""))
                      and r.get("start_utc")]
    return out


def own_runs(sid, runs):
    rows = runs.get(f"{sid}_runs") or []
    phases = {r.get("phase") for r in rows}
    return rows if rows and len(phases) == 1 else []


def runs_named(title, rows):
    """Runs whose label the section title names: 'Run 1: ...', '..., P1-D56', 'Runs D1–D5'."""
    cands = [title.split(":", 1)[0].strip()]
    if "," in title:
        cands.append(title.rsplit(",", 1)[1].strip())
    for c in cands:
        m = re.match(r"^(?:Runs?\s+)?([A-Za-z]+)(\d+)\s*[–-]\s*([A-Za-z]+)?(\d+)$", c)
        if m and (not m.group(3) or m.group(3) == m.group(1)):
            names = [f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(4)) + 1)]
        else:
            names = [c]
        got = []
        for name in names:
            n = name.lower()
            got += [r for r in rows if str(r.get("label") or "").lower() == n
                    or str(r.get("label") or "").lower().startswith(n + " (")]
        if got:
            return got
    return []


def span(rows):
    s = min(r["start_utc"] for r in rows)
    ends = [r["end_utc"] for r in rows if r.get("end_utc")]
    return s, (max(ends) if ends else None)


def tm(iso, fmt):
    return E("time", f"nb-t nb-{fmt}", datetime=iso, data_nb=fmt)


def start_meta(s):
    """'19:59 UTC': the start of the first run a ### section names (beside its heading)."""
    return E("span", "nb-meta", [tm(s, "time"), " UTC"])


# ----------------------------------------------------------------------------- structure
LABELS = [(re.compile(r"-aims?$"), "Aim"), (re.compile(r"-method$"), "Method"),
          (re.compile(r"-param(eter)?s$"), "Parameters"), (re.compile(r"-decisions?$"), "Decision")]


def field_label(sid, has_finding):
    for rx, lab in LABELS:
        if rx.search(sid):
            return lab
    return "Result" if has_finding else None


def is_section(n, level=None):
    return isinstance(n, El) and n.tag == "section" and n.has("c-section") and (
        level is None or n.has(f"c-level-{level}"))


def heading_of(sec):
    return sec.first(lambda c: c.has("c-h"))


def take_secnum(h):
    """Remove span.c-secnum (and the space after it) from a heading; return it or None."""
    sn = h.first(lambda c: c.has("c-secnum"))
    if sn is None:
        return None
    i = h.children.index(sn)
    h.remove(sn)
    if i < len(h.children) and isinstance(h.children[i], Text) and not h.children[i].raw.strip():
        h.children.pop(i)
    return sn


def rail(times=None, secnum=None, kind=None):
    r = E("div", "nb-rail")
    for t in times or []:
        r.append(t)
    if secnum is not None:
        secnum.add_class("nb-num")
        r.append(secnum)
    if kind:
        r.append(E("span", "nb-kind", [kind]))
    return r


def day_row(iso_date):
    return E("div", "nb-day", [E("div", "nb-rail", [tm(iso_date, "date")])])


def stamp_subsections(sec, rows):
    """### sections inside an entry whose title names runs get a time span beside the head."""
    for sub in [n for n in sec.walk() if is_section(n, 3)]:
        h = heading_of(sub)
        if h is None:
            continue
        got = runs_named(h.first(lambda c: c.has("c-title")).text() if h.first(
            lambda c: c.has("c-title")) else h.text(), rows)
        if not got:
            continue
        i = sub.children.index(h)
        sub.remove(h)
        wrap = E("div", "nb-sub-h", [h, start_meta(span(got)[0])])
        sub.insert(i, wrap)


def mark_long_tables(root):
    for t in root.walk():
        if t.tag == "table" and t.has("c-table"):
            body = t.first(lambda c: c.tag == "tbody")
            n = len([r for r in body.elements() if r.tag == "tr"]) if body else 0
            if n > 20:
                sc = t.parent
                if isinstance(sc, El) and sc.has("c-scroll"):
                    sc.add_class("nb-long")


class State:
    def __init__(self):
        self.last_date = None


def entry_from_level2(sec, st, rows, ref):
    """Turn a level-2 section into a notebook entry in place."""
    sid = sec.get("data-section") or ""
    h = heading_of(sec)
    secnum = take_secnum(h) if h is not None else None
    title = h.first(lambda c: c.has("c-title")).text() if h is not None and h.first(
        lambda c: c.has("c-title")) else (h.text() if h is not None else "")
    got = runs_named(title, rows) if rows else []
    finding = sec.first(lambda c: c.has("c-finding"))
    times = [tm(span(got)[0], "time")] if got else []
    # body: heading row, then the content (under a field label where one applies)
    rest = [c for c in sec.children if c is not h]
    for c in list(sec.children):
        sec.remove(c)
    head = E("div", "nb-entry-h", [h])
    body = E("div", "nb-body", [head])
    label = None if ref else field_label(sid, finding is not None)
    if label and title.split()[:1] and title.split()[0].lower().startswith(label.lower()):
        label = None  # the heading already says it ("Aims", "Method", "Decisions and rulings")
    if label:
        dd = E("dd")
        for c in rest:
            dd.append(c)
        body.append(E("dl", "nb-fields", [E("dt", None, [label]), dd]))
    else:
        for c in rest:
            body.append(c)
    sec.add_class("nb-entry")
    if ref:
        sec.add_class("nb-ref")
    if label:
        sec.set("data-nb-label", label.lower())
    sec.append(rail(times, secnum))
    sec.append(body)
    stamp_subsections(sec, rows)
    if got:
        d = span(got)[0]
        if d[:10] != st.last_date:
            st.last_date = d[:10]
            return day_row(d[:10] + "T00:00:00Z")
    return None


def build_part(sec, kind, st, runs, meta):
    """A level-1 section: an opener entry, then its level-2 sections as entries."""
    sid = sec.get("data-section") or ""
    h = heading_of(sec)
    kids = list(sec.children)
    for c in kids:
        sec.remove(c)
    sec.add_class("nb-part", f"nb-part-{kind}")
    ref = kind in ("background", "appendix")
    if kind == "front":
        # the conclusion: one entry holding the whole front part
        body = E("div", "nb-body", [E("div", "nb-entry-h", [h])])
        for c in kids:
            if c is not h:
                body.append(c)
        date = str(meta.get("date") or "")
        times = [tm(date, "date")] if re.match(r"^\d{4}-\d{2}-\d{2}$", date) else []
        opener = E("div", "nb-entry nb-key nb-front", [rail(times), body])
        sec.append(opener)
        return
    rows = own_runs(sid, runs) if kind == "experiment" else []
    secnum = take_secnum(h) if h is not None else None
    times, pre = [], []
    if rows:
        s = span(rows)[0]
        times = [tm(s, "time")]
        if s[:10] != st.last_date:
            st.last_date = s[:10]
            pre.append(day_row(s[:10] + "T00:00:00Z"))
    intro = [c for c in kids if c is not h and not is_section(c, 2)]
    subs = [c for c in kids if is_section(c, 2)]
    body = E("div", "nb-body", [E("div", "nb-entry-h", [h])])
    for c in intro:
        body.append(c)
    opener = E("div", "nb-entry nb-opener" + (" nb-ref" if ref else ""),
               [rail(times, secnum, "Background" if kind == "background" else None), body])
    for p in pre:
        sec.append(p)
    sec.append(opener)
    for s2 in subs:
        day = entry_from_level2(s2, st, rows, ref)
        if day is not None:
            sec.append(day)
        sec.append(s2)


def transform(h: str, doc: dict) -> str:
    root = parse(h)
    runs = load_runs(doc)
    meta = doc.get("metadata") or {}
    parts = [c for c in root.children if is_section(c, 1)]
    if not parts:
        return h
    # classify the parts
    kinds = {}
    seen_numbered = seen_exp = False
    for p in parts:
        sid = p.get("data-section") or ""
        hd = heading_of(p)
        unnumbered = hd is not None and hd.has("c-unnumbered")
        if p.has("c-appendix") or p.has("c-sec-appendix"):
            kinds[id(p)] = "appendix"
        elif unnumbered and not seen_numbered:
            kinds[id(p)] = "front"
        elif own_runs(sid, runs):
            kinds[id(p)] = "experiment"
            seen_exp = True
        elif not seen_exp:
            kinds[id(p)] = "background"
        else:
            kinds[id(p)] = "other"
        if not unnumbered:
            seen_numbered = True
    # the log: every part in order, inside one rail container
    log = E("div", "nb-log")
    i = root.children.index(parts[0])
    for p in parts:
        root.remove(p)
    root.insert(i, log)
    st = State()
    for p in parts:
        build_part(p, kinds[id(p)], st, runs, meta)
        log.append(p)
    mark_long_tables(root)
    return root.html()
