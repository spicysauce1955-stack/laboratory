# Theme contract

A theme turns the one shared document (`build/doc.html` + `build/doc.json` + the page data) into
one of the ten designs. It never contains content: no number, finding, caption or label text is
typed into a theme. A correction to `content/` or `data/` reaches every theme on rebuild.

    python3 build/build.py --theme d03          # -> reports/d03-techreport.html
    python3 build/build.py --all                # every themes/dNN-*/
    python3 build/check.py reports/d03-techreport.html   # 1280/720/400 px x light/dark

`themes/d00-plain/` is the reference implementation (plain serif document); copy it to start.

## Files of a theme: `themes/dNN-<slug>/`

| file | required | what |
|---|---|---|
| `shell.html` | yes | the page with placeholders (below) |
| `theme.css` | yes | all styling; inlined after `build/charts.css` |
| `theme.json` | no | `labels`, `search`, `charts` options (below) |
| `genre.js` | no | inlined last, after charts.js and the boot script; wrapped in `{ }` by the build |
| `transform.py` | no | build-time restructuring hook (below) |

The report is written to `reports/dNN-<slug>.html` (the directory name). Nothing else in the
theme folder is read. No remote images, iframes, `alert`, downloads; fonts only from
`fonts.googleapis.com` (+ `fonts.gstatic.com` preconnect); scripts only inline (the build adds
KaTeX 0.16.9 from cdnjs). The build refuses other remote URLs.

### shell.html placeholders

| placeholder | filled with |
|---|---|
| `{{LANG}}` | `lang` from front matter (default `en`) |
| `{{TITLE}}` | the document title as plain text |
| `{{SEARCH}}` | the `claude:search` text (attribute-escaped): `theme.json` `search` (may contain `{title}`), else front matter `search` |
| `{{HEAD}}` | KaTeX CSS link (if the document has math) + one `<style>` with charts.css and theme.css. Put it last in `<head>`. |
| `{{TITLEBLOCK}}` | `<header class="c-titleblock">` built from `00-front.md` front matter |
| `{{TOC}}` | `<nav class="c-toc">` with levels 1 and 2 |
| `{{BODY}}` | the document: all sections + footnotes, without the title block |
| `{{DOC}}` | title block + body (what `transform.py` sees and returns) |
| `{{SCRIPTS}}` | data JSON, KaTeX JS, charts.js, boot, genre.js. Must be last in `<body>`. |

Use either `{{TITLEBLOCK}}` + `{{BODY}}` or `{{DOC}}` (the build refuses both). If the theme has
a `transform.py`, use `{{DOC}}` (the transform applies to it only). `<head>` must be: charset,
viewport meta, `<title>{{TITLE}}</title>`, then directly `<meta name="claude:search"
content="{{SEARCH}}">`, then font links, then `{{HEAD}}`. Copy d00's shell.

### theme.json

```json
{
  "slug": "techreport",
  "search": "{title}: ... 2-4 plain sentences on what the page is and how it looks, < 600 chars",
  "labels": {"figure": "Figure", "table": "Table", "section": "Section", "appendix": "Appendix",
             "reads": "What it shows", "why": "Why it matters"},
  "charts": { "frame": "box", "ticks": "in", "grid": "both", "table": "details", "colorMap": {"Salad": 1, "Vast": 2} }
}
```

`labels` renames the numbered things everywhere (labels, captions, cross-references): e.g.
`{"figure": "Exhibit"}` makes every "Figure 7" read "Exhibit 7". `reads` and `why` are the
run-in labels of a figure's two reading sentences (d10 says "How to read it", d07 "Implication").
`colorMap` is `{"Salad": 1, "Vast": 2, "RunPod": 3, "Salad and Vast": 5}` in every theme;
charts.js merges it over the same built-in map, so a provider has the same slot in every figure
even if a theme leaves it out. Do not map anything else to slots 1, 2, 3 or 5.

### transform.py (optional)

```python
def transform(html: str, doc: dict) -> str: ...
```

Receives the `{{DOC}}` fragment and `doc.json` (as a dict); returns the fragment restructured:
wrap, move, reorder or duplicate elements (a key-data sidebar beside the summary, findings into
the margin, sections into notebook entries, footnotes into sidenotes). It must not change text or
numbers: the build compares the multiset of numbers in the visible text before and after
(numbering elements excluded) and fails the build if they differ. Use only the standard library
(`re`, `html.parser`). Prefer CSS and genre.js when they can do it.

## The document: doc.html

Every class starts with `c-`. Numbers are already in the text; themes style or hide labels.

| element | class / attributes | notes |
|---|---|---|
| title block | `header.c-titleblock` > `h1.c-doc-title`, `p.c-doc-subtitle`, `p.c-doc-authors`, `p.c-doc-date`, `dl.c-doc-meta` > `div.c-doc-meta-row[data-key]` > `dt`, `dd`; `div.c-doc-abstract` | from front matter |
| section | `section.c-section.c-level-N[data-section=id][data-level=N][data-number]` (+ `.c-appendix`, `.c-sec-<class>`) | nested: a level-2 section is inside its level-1 section |
| heading | `hN.c-h.c-hN#id[data-level][data-number]` > `span.c-secnum` + `span.c-title` | unnumbered: `.c-unnumbered`, no `c-secnum` |
| finding | `p.c-finding[data-for=section id]` | directly after its heading; one per results/decision `##` |
| paragraph, list | `p`, `ul.c-list`, `ol.c-list`, `li` | may carry `data-facts="id id"` |
| note | `blockquote.c-note` | a `>` block in the source |
| figure | `figure.c-figure#fig-ID[data-figure=ID][data-number][data-type][data-dataset][data-label="Figure 7"][data-section][data-facts]` | children below |
| | `header.c-fig-head` > `p.c-fig-title` > `span.c-fig-label.c-fig-label-head` + `span.c-fig-title-text`; `p.c-fig-headline` | head label hidden by default (charts.css) |
| | `p.c-fig-reads` > `span.c-fig-note-label.c-fig-reads-label` + `span.c-fig-reads-text` | "What it shows", between the head and the chart; only when the spec has `reads` |
| | `div.c-chart[data-figure=ID][data-state=ok/error]` | charts.js draws here |
| | `p.c-fig-why` > `span.c-fig-note-label.c-fig-why-label` + `span.c-fig-why-text` | "Why it matters", right after the chart; only when the spec has `why` |
| | `figcaption.c-fig-caption[data-label]` > `span.c-fig-label.c-fig-label-cap` + `span.c-fig-caption-text` | |
| | `p.c-fig-source` | "Data: ..." |
| | `details.c-data` > `summary` + `div.c-scroll` > `table.c-table.c-data-table` | added by charts.js after the chart |
| table | `figure.c-tablefig#tab-ID[data-table=ID][data-number][data-label][data-section][data-facts]` > `figcaption.c-tab-caption[data-label]` > `span.c-tab-label` + `span.c-tab-text`; `div.c-scroll` > `table.c-table`; `p.c-tab-source` | caption above the table; numeric cells `th.c-num`/`td.c-num` (right-aligned, no wrap); short or space-free cells `.c-nw` (no wrap, so ids and ranges stay whole and the table scrolls) |
| bare table | `div.c-scroll` > `table.c-table` | a pipe table without a directive |
| equation | `div.c-eq#eq-ID[data-eq][data-number]` > `div.c-eq-body` > `span.c-math.c-math-display[data-tex]`; `span.c-eq-num` "(3)" | unnumbered: `div.c-eq.c-eq-unnumbered` |
| inline math | `span.c-math[data-tex]` | holds a plain-text fallback; KaTeX renders into it (`.c-math-done`) |
| power | `sup.c-pow` | `2^48.56` in prose |
| key figures | `dl.c-keyfigures` > `div.c-kf[data-basis]` > `dt.c-kf-quantity`, `dd.c-kf-value`, `dd.c-kf-basis` | from `<!-- keyfigures -->` |
| cross-reference | `a.c-xref[data-xref="fig:ID"][href]` | text "Figure 7", "Table 4", "(3)", "Section 5.2" |
| footnotes | `sup.c-fn-ref[data-fn=n]` > `a[href="#fn-n"]`; `section.c-footnotes` > `ol` > `li.c-fn#fn-n[data-fn][data-section]` + `a.c-fn-back` | numbered in reference order; `data-section` = where defined |
| unresolved | `.c-unresolved`, `figure.c-missing` | only with `--lenient`; check.py fails on them |

`html.c-charts-js` is set once charts.js runs; `html.c-no-katex` if KaTeX did not load.

## In-page data

- `#lab-data` (JSON): `{"datasets": {id: {"columns", "rows"}}, "figures": {id: spec + number + label}}`,
  only the datasets and columns the figures use.
- `#lab-doc` (JSON): `{"sections": [{id, number, level, title, finding}], "figures": [{id, number,
  section, type, link, x_col}], "metadata": {...}}` for genre scripts (contents rails, scrubbers).
- `build/doc.json` (build time, for `transform.py`): sections (id, number, level, title,
  title_html, finding, finding_html, unnumbered, appendix, classes, file), figures (id, number,
  section, type, dataset, title, headline, caption, reads, why (+ `_html`), source, link, x_col), tables (id, number,
  section, caption, columns, rows, source), keyfigures (quantity, value, value_html, basis,
  section), equations (id, number, tex, section), metadata (front matter), footnotes (count),
  disagreements, facts_referenced, counts.

## charts.js

### Options (`theme.json` "charts")

| option | values (default first) | effect |
|---|---|---|
| `frame` | `axes`, `range`, `box`, `none` | axis lines; `range` = Tufte range frame (data extent, offset) |
| `ticks` | `out`, `in`, `none` | tick direction |
| `tickLength` | `5` | px |
| `grid` | `value`, `none`, `both` | gridlines across the value axis (y on xy charts, x on row charts) |
| `labels` | `direct`, `legend` | line-end labels when <= `maxDirect` series and they do not collide, else legend |
| `maxDirect` | `4` | |
| `legend` | `top`, `bottom` | HTML legend row above/below the plot |
| `table` | `details`, `open`, `plain`, `none` | data table under each figure: collapsed, open, always shown (no disclosure), none |
| `tablePosition` | `after-chart`, `after-caption`, `end` | where the table goes in the figure |
| `tableSummary` | `"Data table"` | summary text |
| `tooltip`, `crosshair` | `true` | hover readouts; crosshair on time series |
| `linkCursor` | `false` | hovering a time series moves the cursor on figures of the same link group |
| `xTitle` | `center`, `end` | x-axis title placement |
| `yTitle` | `top`, `side` | horizontal above the axis, or rotated |
| `numberFormat` | `{"thousands": ",", "decimal": ".", "minus": "−"}` | |
| `observedStep` | `true` | observed curve as a step line |
| `pointRadius` | `3.5` | |
| `barThickness` | `18` | capped at 24 |
| `barRadius` | `4` | rounded data end of bars in px; `0` = square ends (timeline bars use at most 2) |
| `rowHeight` | `22` | row charts (interval_dots, bars, strip) |
| `aspect`, `minPlotHeight`, `maxPlotHeight` | `0.56`, `170`, `330` | plot height = width x aspect, clamped |
| `fontSize` | `13` | must match `--c-font-size` (used for layout) |
| `caps` | `3` | half-length in px of whisker caps (lines, scatter, interval_dots); `0` = none |
| `shapes`, `dashes` | `true` | marker shape and dash per palette slot (identity never by colour alone) |
| `colorMap` | `{}` | series display name -> slot 1..8 |
| `scaleNotes` | `{"log2": "log scale, base 2", "pow2": ..., "log10": "log scale, base 10"}` | automatic second line of a log axis title; `false` = none |
| `calloutWidth` | `210` | widest callout text block (px) before it wraps |
| `highlightLabel`, `mutedLabel` | `"Highlighted"`, `"Others (muted)"` | no longer drawn: a legend lists data series only (kept so old theme.json files still load) |
| `tableHighlightNote`, `tableCollapseNote` | see charts.js | notes above the data table when rows are highlighted or groups collapsed (`""` = none) |

### CSS custom properties (set on `:root` in theme.css)

`--c-bg`, `--c-ink`, `--c-ink-2` (secondary text), `--c-grid`, `--c-axis`, `--c-rule`, `--c-hover`,
`--c-tip-bg`, `--c-tip-border`, `--series-1` .. `--series-8` (or `--c-s1`..`--c-s8`), `--c-observed`,
`--c-expected`, `--c-band`, `--c-ref`, `--c-font`, `--c-font-size`, `--c-tick-size`,
`--c-line-width`, `--c-observed-width`, `--c-zone` (zone fill), `--c-muted-opacity` (default .3),
`--c-hist-hl` (a highlighted histogram bin), `--c-warn` (the `warn` zone tint; slot 8). `--c-bg` must be the page colour: label halos use it.

**Colour roles are fixed (build/README.md, "Colour roles").** A theme sets `--series-1..8` in
these roles and nothing else: 1 a blue (Salad), 2 an orange (Vast), 3 a green (RunPod), 4 the
theme's own accent, 5 a mid neutral, 6 a dark neutral (the strong neutral: light on a dark
page), 7 a mid grey, 8 a warning hue that is neither the accent nor an orange.
`--c-observed` is ink, `--c-expected` a neutral grey (the library draws it dashed), `--c-band`
a light neutral; none may derive from a series slot. The tone is the theme's (muted for the
journal, saturated for the Swiss sheet), the hue family is not. After changing slots 1-4, run
the dataviz validator on both surfaces, all pairs:
`node <dataviz>/scripts/validate_palette.js "#s1,#s2,#s3,#s4" --mode light|dark --surface <--bg> --pairs all`
(no FAIL; OKLCH lightness 0.43-0.78 light / 0.48-0.70 dark, chroma >= 0.10).

| theme | accent (slot 4) | warning (slot 8) |
|---|---|---|
| d00 plain | plum | red |
| d01 journal | brick red | purple |
| d02 tufte | red | purple |
| d03 techreport | purple | red |
| d04 swiss | red | purple |
| d05 datasheet | deep green (slot 3 is a yellow-green) | red |
| d06 labnotebook | red (the pen) | purple |
| d07 research note | burgundy | purple |
| d08 bulletin | teal | red |
| d09 data desk | red | purple |
| d10 explorable | magenta | red |
 Use `light-dark()` and set
`:root{color-scheme:light dark}:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}`.

Chart classes (all inside `svg.c-svg`): `c-axis`, `c-axis-x`, `c-axis-y`, `c-axis-top`, `c-domain`,
`c-tick`, `c-tick-label`, `c-grid`, `c-frame`, `c-axis-title`, `c-facet-title`, `c-aux`,
`c-aux-title`, `c-aux-line`, `c-panel`, `c-marks`, `c-mark` (every data mark; check.py counts these),
`c-series`, `c-s1`..`c-s8`, `c-line`, `c-observed`, `c-expected`, `c-band`, `c-area`, `c-dot`,
`c-dot-open`, `c-marker-open`, `c-strip-dot`, `c-median`, `c-interval`, `c-errorbar`,
`c-clip-arrow`, `c-bar`, `c-zero-bin`, `c-timeline-bar`, `c-ref`, `c-ref-label`, `c-annot`,
`c-annot-dot`, `c-point-label`, `c-value-label`, `c-direct-label`, `c-direct-key`, `c-cat-label`,
`c-group-label`, `c-sup`, `c-dash-N`; reading aids: `c-axis-note` (axis title's second line),
`c-labels` (layer of placed labels), `c-halo` (page-colour outline on placed labels), `c-zone`,
`c-zone-N`, `c-zone-<style>`, `c-zone-edge`, `c-zone-label`, `c-callout-g` > `c-callout-ring`,
`c-callout-leader`, `c-callout-rule`, `c-callout` (text lines), `c-hl` / `c-muted` (highlight;
on series groups, marks and labels), `c-group-rule`, `c-summary` > `c-summary-range`,
`c-summary-dot`, `c-summary-label` (a collapsed group's row); hover: `c-crosshair`, `c-hover-dot`, `c-row-highlight`,
`c-mark-highlight`. HTML: `div.c-legend` > `span.c-legend-item[.c-legend-hl|.c-legend-muted]` > `span.c-key.c-key-{line,step,
linedot,dot,rect,band,median}[.c-sN][.c-shape-N|.c-dash-N][.c-key-neutral]` + `span.c-legend-label`;
data table: `p.c-data-note`, `tr.c-row-hl`; tooltip
`div.c-tip` > `div.c-tip-title`, `div.c-tip-row` > key, `span.c-tip-value`, `span.c-tip-label`;
error box `div.c-chart-error`.

### API (`window.LabCharts`) for genre.js

| call | does |
|---|---|
| `LabCharts.ready` | Promise, resolved after the first render (`{ok, failed}`) |
| `LabCharts.renderAll()` / `LabCharts.render(id)` | (re)draw all / one figure (after moving a figure in the DOM) |
| `LabCharts.setCursor(x, {group, source})` | crosshair at x on every time-series figure of that link group (all groups if omitted); `null` clears |
| `LabCharts.clearCursor({group})` | |
| `LabCharts.on(name, fn)` | events `hover` `{id, x, row, group}`, `leave`, `cursor` `{x, group, source}`, `render` `{id, ok, error}`, `ready`; returns an unsubscribe function. Also dispatched on `document` as `labcharts:<name>` |
| `LabCharts.spec(id)`, `LabCharts.rows(id)`, `LabCharts.figures()` | figure spec, its filtered rows, all ids |
| `LabCharts.options()` | the merged options |
| `LabCharts.format.number(v, decimals)`, `.cell(v)`, `.time(ms)` | the library's number formatting |

The link group of a figure is its spec's `link` (e.g. the D=64 block-5 figures share `"d64-b5"`),
else `x:<x column>`. A minute scrubber (d10): read `#lab-doc` figures with the same `link`, put a
`<input type=range>` before the first of them (genre.js), call `LabCharts.setCursor(v, {group})`
on input, and listen to `hover` to move the slider. Re-render with `LabCharts.render(id)` after
moving a figure into a new container; the ResizeObserver also re-renders on width changes.

## Recipes for the ten specimens (designs/d01..d10)

- Journal (d01), tech report (d03): label in the caption below (`.c-fig-label-head` stays hidden),
  `ticks: "in"`, `frame: "box"`; captions above tables are already the structure.
- Tufte (d02): `frame: "range"`, `grid: "none"`, `labels: "direct"`; sidenotes = footnotes moved
  beside their reference (genre.js or transform.py); findings as margin notes via CSS grid.
- Swiss (d04), bulletin (d08), data desk (d09): show `.c-fig-label-head` and the headline above the
  chart (`.c-fig-label-head{display:inline}`), caption below as a note; d08 wants
  `table: "details"` with summary "Show the data".
- Datasheet (d05): key figures and findings as a characteristics table: transform.py can gather
  `p.c-finding` into a table at the top (text unchanged).
- Lab notebook (d06): wrap each `section.c-level-2` as an entry; times come only from content or
  the runs datasets (`#lab-data` does not carry them unless a figure uses them).
- Research note (d07): key-data column = `dl.c-keyfigures` floated beside the summary (CSS grid,
  or moved by transform.py).
- Explorable (d10): `linkCursor: true` and a scrubber (above).

## The finding leads every figure

`p.c-fig-headline` (the finding) is the most prominent line of a figure and stands above the
chart in every theme; the label and short title (`p.c-fig-title`) are secondary. A theme that
moves the title into its caption keeps a `header.c-fig-head` holding the headline alone.

| theme | the finding (headline) | label + short title |
|---|---|---|
| d00 plain | semibold line above the chart | grey line under it ("Figure n. Title") |
| d01 journal | bold line above the chart | opens the caption below ("FIG. n. Title.") |
| d02 tufte | larger italic line above the chart | opens the margin caption |
| d03 techreport | condensed semibold line on a rule, above the chart | opens the caption below |
| d04 swiss | 22 px bold in the grid's first row, label in the margin column | quiet line under it |
| d05 datasheet | condensed semibold line on the green rule, above the chart | centred under the chart |
| d06 labnotebook | 18 px semibold line above the pasted chart | grey line under the chart |
| d07 research note | 18 px bold under the small blue "Exhibit n: title" line | that small line |
| d08 bulletin | 21 px bold under the figure label | description line under it |
| d09 data desk | 19 px bold under the small label | dek line under it |
| d10 explorable | serif 21 px line above the chart | opens the caption below |

## Front-page main points (d07, d08, d10)

The front page is built from `#conclusions` (content/00-front.md), never from the Summary: its
ordered list is restructured in place (a transform cannot duplicate a sentence that carries
numbers). Each item's bold verdict sentence gets the class `<p>-verdict`, the rest of the item
is wrapped in `span.<p>-detail`, and the item carries its own label (the emphasised
*Established* / *Likely* / *Open* of its closing sentence, classed `<p>-label`) as
`data-verdict`, which the CSS prints as the item's tag (`::before`). `#conclusions-open` (the
decisions table CON-T1) follows as the next unit. d07 and d10 set the key figures (the
summary's key-figures section, moved) in a column beside the points; d08 labels the section
with its genre's "Main points" kicker and leaves the heading's own words.

## Reading aids: how each theme shows them

The build emits `p.c-fig-reads` before the chart and `p.c-fig-why` after it (build/README.md,
"Reading aids"); charts.css gives them a bold run-in label with a colon. A theme keeps the
reader's order (title, what it shows, chart, why it matters) or its genre's equivalent, and
styles the parts in its own voice. It may move them (a transform or CSS `order`), never drop
them; a figure without `reads`/`why` simply has no paragraphs. What each design does:

| theme | what it shows | why it matters |
|---|---|---|
| d00 plain | paragraph under the headline and title, .95rem | paragraph under the chart |
| d01 journal | runs in after the caption's title (`span.c-fig-reads.j-cap-reads`, italic label) | line under the caption, caption size, italic label |
| d02 tufte | in the margin caption after its title (`t-cap-reads`, small-caps label) | main column under the chart, italic |
| d03 techreport | runs in after the caption's title, bold label | own line under the caption |
| d04 swiss | label in the grid's margin column, sentence beside it (grid row 3, above the chart) | same, row 5 (under the chart), sentence in semibold; inline when the grid collapses |
| d05 datasheet | opens the centred caption's description (condensed label) | line under the caption |
| d06 labnotebook | a note after the pasted chart and its title (flex `order`) | next note, label in the notebook blue |
| d07 research note | under the exhibit title | after the chart, labelled "Implication", blue label |
| d08 bulletin | under the title and description, 17px | after the chart, orange rule at the left |
| d09 data desk | the chart's dek under the headline | the takeaway line after the chart |
| d10 explorable | "How to read it" kicker above the chart | tinted box with an accent rule after the chart |

Chart-level reading aids need no theme work: zones, labelled references, callouts, highlights,
axis notes and group rules are styled by charts.css from the theme's custom properties
(`--c-bg` for halos, `--c-ink`/`--c-ink-2`, the series slots). Restyle `.c-zone-accent`, `.c-callout`
or `.c-muted` in theme.css if the genre needs it; keep labels at 12 px or more.

## Checks a theme must pass

`python3 build/check.py reports/dNN-<slug>.html`: no console errors, no sideways scroll at 1280,
720 and 400 px, every figure drawn, KaTeX rendered with no errors, no unresolved references or
directives, no visible text under 12 px, no chart labels overlapping or running past the chart,
light and dark. Body text 16-18 px. Look at the
screenshots in `/tmp/claude-1000/s/351547249423/scratchpad/campaign-checks/<report>/` once.
