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
  "labels": {"figure": "Figure", "table": "Table", "section": "Section", "appendix": "Appendix"},
  "charts": { "frame": "box", "ticks": "in", "grid": "both", "table": "details", "colorMap": {"Salad": 1, "Vast": 2} }
}
```

`labels` renames the numbered things everywhere (labels, captions, cross-references): e.g.
`{"figure": "Exhibit"}` makes every "Figure 7" read "Exhibit 7". Keep `colorMap` so a
provider has the same colour in every figure.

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
| | `div.c-chart[data-figure=ID][data-state=ok/error]` | charts.js draws here |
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
  section, type, dataset, title, headline, caption, source, link, x_col), tables (id, number,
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

### CSS custom properties (set on `:root` in theme.css)

`--c-bg`, `--c-ink`, `--c-ink-2` (secondary text), `--c-grid`, `--c-axis`, `--c-rule`, `--c-hover`,
`--c-tip-bg`, `--c-tip-border`, `--series-1` .. `--series-8` (or `--c-s1`..`--c-s8`), `--c-observed`,
`--c-expected`, `--c-band`, `--c-ref`, `--c-font`, `--c-font-size`, `--c-tick-size`,
`--c-line-width`, `--c-observed-width`. Use `light-dark()` and set
`:root{color-scheme:light dark}:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}`.

Chart classes (all inside `svg.c-svg`): `c-axis`, `c-axis-x`, `c-axis-y`, `c-axis-top`, `c-domain`,
`c-tick`, `c-tick-label`, `c-grid`, `c-frame`, `c-axis-title`, `c-facet-title`, `c-aux`,
`c-aux-title`, `c-aux-line`, `c-panel`, `c-marks`, `c-mark` (every data mark; check.py counts these),
`c-series`, `c-s1`..`c-s8`, `c-line`, `c-observed`, `c-expected`, `c-band`, `c-area`, `c-dot`,
`c-dot-open`, `c-marker-open`, `c-strip-dot`, `c-median`, `c-interval`, `c-errorbar`,
`c-clip-arrow`, `c-bar`, `c-zero-bin`, `c-timeline-bar`, `c-ref`, `c-ref-label`, `c-annot`,
`c-annot-dot`, `c-point-label`, `c-value-label`, `c-direct-label`, `c-direct-key`, `c-cat-label`,
`c-group-label`, `c-sup`, `c-dash-N`; hover: `c-crosshair`, `c-hover-dot`, `c-row-highlight`,
`c-mark-highlight`. HTML: `div.c-legend` > `span.c-legend-item` > `span.c-key.c-key-{line,step,
linedot,dot,rect,band,median}[.c-sN][.c-shape-N|.c-dash-N]` + `span.c-legend-label`; tooltip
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

## Checks a theme must pass

`python3 build/check.py reports/dNN-<slug>.html`: no console errors, no sideways scroll at 1280,
720 and 400 px, every figure drawn, KaTeX rendered with no errors, no unresolved references or
directives, no visible text under 12 px, light and dark. Body text 16-18 px. Look at the
screenshots in `/tmp/claude-1000/s/351547249423/scratchpad/campaign-checks/<report>/` once.
