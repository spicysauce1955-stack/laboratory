# Build pipeline (authoritative)

    python3 build/build.py                  # build/doc.html, doc.json, page-data.json
    python3 build/build.py --theme d00      # + reports/d00-plain.html
    python3 build/build.py --all            # every themes/dNN-*/
    python3 build/build.py --lenient ...    # errors become warnings (while writers work)
    python3 build/check.py [reports/x.html] [--widths 400] [--themes dark] [--shots pages|figures|none]
    python3 build/check_numbers.py [--section d64-] [--json out.json]
    python3 data/build_d64.py               # regenerate data/d64*.json from the D=64 sources

System `python3` only (markdown_it, PyYAML, stdlib). `build.py` reads only `content/*.md`,
`data/*.json`, `build/charts.{js,css}` and `themes/`; it never runs a writer's `build_*.py`.
Exit code 1 on any error. The theme contract is `themes/README.md`.

## Content syntax as implemented

Files `content/*.md` in filename order; a missing file is simply absent. CommonMark + GFM pipe
tables + strikethrough. Raw HTML passes through.

| syntax | result |
|---|---|
| `# Title {#id}` `## ... {#id}` `### ... {#id}` | numbered 1 / 1.1 / 1.1.1; every heading needs an id (error otherwise; `--lenient` invents one) |
| `{#id .unnumbered}` | no number; its children are unnumbered too |
| `# Appendices {#app .appendix}` | the `#` is unnumbered; its `##` are lettered A, B, ...; `###` A.1. `[[sec:x]]` reads "Appendix A" |
| `<!-- finding: sentence -->` | `p.c-finding` under the heading directly above (blank lines allowed; anything else between is an error) |
| `<!-- figure: ID -->` (own line) | the figure from `data/*-figures.json`, numbered in document order |
| `<!-- table: ID \| caption -->` then a pipe table | numbered table with caption; `<!-- source: text -->` directly below the table (blank lines allowed) adds a source line |
| `<!-- eq: id -->` then `$$ ... $$` | numbered display equation; `$$` without it is unnumbered |
| `$...$` | inline math (pandoc rule: no space after the opening `$`, none before the closing one, no digit after it, so `$192 to $295` is text). In a table row math never spans a `\|` cell boundary, so `Budget ($) \| Spent ($)` stays text; a candidate whose `()`/`{}` do not nest is text too. `\$` is a literal dollar |
| `[[fig:ID]] [[tab:ID]] [[eq:id]] [[sec:id]]` | "Figure 7", "Table 4", "(3)", "Section 5.2" (or the title of an unnumbered section), linked |
| `> text` | `blockquote.c-note` |
| `[^1]` + `[^1]: text` | footnote; labels are per file (two files may both use `[^1]`); numbered in order of first reference |
| `<!-- keyfigures -->` then table `Quantity \| Value \| Basis` | `dl.c-keyfigures` + doc.json `keyfigures` |
| `2^48.56`, `2^-38`, `2^x`, `10^9`, `R^2`, `2^{10}` | `<sup class="c-pow">` outside code and math |
| `<!-- facts: id, id -->` | inside or at the end of a paragraph / list item / table cell: `data-facts` on that block. On its own line: attached to the block above (paragraph, list item, numbered table, figure or equation). Globs (`d64.hw.*`) allowed. Unknown ids are warnings |
| `<!-- disagreements -->` | everything after it in that file is left out of the document and collected in doc.json `disagreements` (also the multi-line form `<!-- disagreements ... -->`) |
| other `<!-- free text -->` | dropped silently; `<!-- name: ... -->` with an unknown name is an error |

Front matter (YAML between `---` lines at the top of a file; meant for `00-front.md`):
`title`, `subtitle`, `authors` (string or list), `date`, `search` (claude:search text if the
theme gives none), `lang`, `abstract` (markdown), `meta`: list of `{label, value, key}` rows
(window, spend, runs, status...). Values may use inline markdown and `2^x`. All keys go to
doc.json `metadata`.

## Figure specs (`data/<p>-figures.json`) as implemented

SPEC's fields plus optional extras. Roles name columns; a role may also be a **list** of columns
where noted.

| type | roles (required; optional) |
|---|---|
| `timeseries_band` | x (or `x.col`), observed; expected, lo, hi, aux, facet |
| `interval_dots` | label, value; lo, hi, group (row headers), series (colour + marker shape), reference (number) |
| `bars` | label; value, lo, hi, series (grouped), stack (column of segment names, long form; or a **list** of columns, wide form), group |
| `lines` | x, y (a **list** of columns = one series per column); series, lo, hi, point_label, reference |
| `scatter` | x, y; series, label, xlo, xhi, ylo, yhi |
| `strip` | category, value; series |
| `timeline` | label, start, end (ISO UTC strings); group, note |
| `histogram` | bin_lo, bin_hi, count; expected |

Axes: `{"col", "label", "unit", "scale", "min", "max", "ticks": "plain", "decimals"}`.
`scale`: linear, log2 (raw values, ticks 2^k), pow2 (values are exponents, ticks 2^v), log10.
`unit: "$"` prefixes tick and value labels with `$`; other units are appended to the axis title
("Latency (s)"). `"ticks": "plain"` labels a log2/pow2 axis with plain numbers (1, 2, 4, ...).
`"ticks": [100, 500, 1000, 5000]` gives the tick list itself (raw values, on linear, log2 and
log10 axes; on pow2 the values are exponents): only those ticks are drawn, labelled as plain
numbers with the decimals they were written with; a value outside the axis is dropped, so set
`min`/`max` to include it. Without a list an axis never has fewer than three ticks: finer nice
steps are tried until three fall inside the axis (an all-integer axis stays on integers).
For interval_dots, bars and strip the **value axis** is the axis object whose `col` is the value
column, else the one with a `scale`/`unit`/`min`/`max`, else `x` for interval_dots and `y` for
bars and strip; the other object describes the categories. Rows are drawn horizontally
(categories as rows) unless a bar chart has few short categories (`"orientation": "v"|"h"`
forces it).

Extras: `labels` (raw value -> display name, for series, categories, groups, and numeric x tick values: `{"1": "mont32"}` names the tick at x = 1; names that collide go to a second row), `series_labels`
(column -> display name for list roles), `column_labels` (data-table headers), `colors`
(display name -> palette slot 1..8), `observed_label`, `expected_label`, `band_label` (legend of
timeseries_band and histogram; default "Observed", "Expected", "Band": set `band_label` to say
what the band is), `observed_style` (`step`|`line`; default step only for >= 200 points),
`aux_axis` (`{label, scale}` of the aux panel), `link` (cursor link group), `unconnected`
(series drawn as points only), `value_labels: false`, `height` (plot px), `aspect`,
`table_columns` (extra columns for the data table), `facts` (ids added to `data-facts`).
`reference`: a number (a line at that value on the value axis) or objects (or a list of them)
`{"kind": "y"|"x"|"value", "value": v, "label": "..."}` or `{"kind": "slope", "slope": 1,
"through": [x, y], "label": "...", "label_at": 0.12}`; slope is in display space (a slope-1 line
on log2/pow2 axes is perfect scaling); labels are placed clear of the marks (see Reading aids).
Also `reads`, `why`, `zones`, `callouts`, `highlight`, `collapse`, axis `note`,
`direct_labels`: see Reading aids below. `annotations`: `{x, y, text, dx, dy, anchor}`; without
`y` a vertical marker. `filter`: `{col, eq|ne|in|nin|lt|lte|gt|gte|notnull}`.

Ticks: whole exponents print as 2^30 (2^29.5 keeps its decimal, without trailing zeros); an axis whose values are all integers ticks only at integers; exponent axes spanning 3 or more use whole steps. Whiskers (lo/hi, xlo/xhi, ylo/yhi) carry small caps in lines, scatter and interval_dots (an end cut by the axis gets an arrow instead).

Series colour follows the entity: palette slot by `theme colorMap`, then spec `colors`, then
first appearance in the unfiltered dataset, so filtering never repaints. Every slot also has a
marker shape and a dash pattern (secondary encoding), mirrored in legend and tooltip keys.

## Reading aids (review/STANDARD.md, round 2)

Optional spec fields that let a figure pass the standard: say what it shows and why it matters,
label every reference line and band on the chart, point at the mark the title names, make the
marks that carry the finding stand out, and give every axis a plain-language title with its
scale. A spec without them renders as before. Everything below is validated by the build: a
wrong shape, or a name (highlight, callout label/series/group, collapse group) that matches
nothing in the figure's filtered rows, is an **error** naming the figure.

### `reads` and `why`: what it shows, why it matters

```json
"reads": "Each dot is one run's observed ÷ expected matches with its exact 95% interval; the dashed line at 1 is the law.",
"why": "So the D=64 cost projection can use the law as it stands."
```

One sentence each (the build warns when one reads as two); inline markdown and `2^x` work. The
`headline` stays the figure's title (the finding). The build emits, in this order:

    header.c-fig-head                      title + headline
    p.c-fig-reads                          > span.c-fig-note-label.c-fig-reads-label "What it shows"
                                           + span.c-fig-reads-text
    div.c-chart                            the chart (legend, svg)
    p.c-fig-why                            > span.c-fig-note-label.c-fig-why-label "Why it matters"
                                           + span.c-fig-why-text
    details.c-data                         the data table (after "why" when it follows the chart)
    figcaption.c-fig-caption, p.c-fig-source

so a reader meets title, what it shows, chart, why it matters. The run-in labels come from the
theme's `labels.reads` / `labels.why` (defaults "What it shows", "Why it matters"); charts.css
adds the colon. Themes may move the two paragraphs (themes/README.md, "Reading aids"). Both go
to doc.json `figures[].reads|why` (+ `_html`), the chart's `aria-label` carries `reads`, and
`check_numbers.py` checks their numbers like any text.

### Labelled reference lines: `reference[].label`

```json
"reference": [{"kind": "value", "value": 1, "label": "law = 1"},
              {"kind": "slope", "slope": 1, "through": [1, 29.453], "label": "ideal: linear", "label_at": 0.3}]
```

`kind` `y`, `x`, `value` (the value axis) or `slope`; `style` adds class `c-ref-<style>`. The
label is placed on the chart beside its line, at the first position that covers no marks or
other text (below/above the line end first for `y`; top right/left of the line for `x`; along
the line for `slope`, starting at `label_at`; on a chart narrower than 560 px a slope label is
set level beside its line), with a halo in the page colour, and is slid back inside the chart's
width if it would leave it. On row charts (interval_dots, bars, strip) labelled value lines and
zones get a label lane above the first row, so a label never sits on a dot or a row label: each
label is wrapped to the chart's width and packed into the lowest lane row that is free beside
its line (`laneLayout` in charts.js), so labels that share a place stack and none is cut at
400 px; the lane grows by the rows it needs. Use the object form: a bare number (`"reference": 1` or
`roles.reference`) draws an unlabelled line.

### `zones`: labelled shaded ranges

```json
"zones": [{"axis": "value", "from": 0.971, "to": 1.073, "label": "law's 95% range"},
          {"axis": "y", "from": 0, "to": 25, "label": "budget $25", "style": "accent"},
          {"axis": "x", "from": "2026-12-22T19:00:00Z", "to": null, "label": "D=64 programme"}]
```

`axis`: `x`, `y` or `value` (the value axis: x on row charts and histograms, y on xy charts and
vertical bars); `from`/`to` in data units (raw values on log axes; exponents on `pow2` axes; ISO
times on a timeline); `null` = the axis end. Drawn behind the marks (`rect.c-zone`, dotted
`c-zone-edge` at finite ends), the zone's ends are included in the axis range, and the label
is placed inside the zone's top corner when it is free (else beside it; row charts use the label
lane). `style`: `accent` (tinted with slot 4, the theme's accent), `warn` (tinted with
`--c-warn`, slot 8), or any name a theme styles as `.c-zone-<style>`. A zone never takes a
provider's colour (slots 1-3 and 5).

### `callouts`: the point the title names

```json
"callouts": [{"label": "pooled D=64 (8 runs)", "text": "D=64 pooled: 1.021 (0.971–1.073)"},
             {"x": 104, "on": "observed", "text": "1,537 matches at minute 104, against 1,505 expected"},
             {"label": "in-task", "group": "M = 2^16 (K = 2^26)", "text": "$192", "side": "w"}]
```

A short text with a leader line to its target, wrapped (up to `width` px, default theme
`calloutWidth` 210, at most 46% of the chart; a narrower wrap is tried for tight corners) and
placed at the first of many positions around the target that covers no marks, labels or other
text, inside the chart's width; the target gets a ring (`ring: false` drops it; bars, timeline
bars and histogram bins have none by default). `side` (`n ne e se s sw w nw`) is tried first;
`dx`/`dy` (px) force an offset. When no place near the target is free, the whole chart is scanned
for the nearest place that covers no text (a third, narrower wrap is tried; the leader gets
longer). A callout is never set over other text (a row label, a group header, a value label,
another callout), over a dot or whisker, across a group header's rule (its text or its leader),
or in a group other than its target's. When no place keeps those rules (typically at 400 px), it
becomes a numbered note: the number is printed at the ringed mark and the text is set under the
chart as "1  text", wrapped to the chart's width; the chart grows by the lines it needs. Forced
`dx`/`dy` offsets are subject to the same rules. Targets by type:

| type | target keys |
|---|---|
| `timeseries_band` | `x` (required) + `y`, or `on`: `observed` (default), `expected`, a role or a column; `facet` |
| `lines` | `x` + `y`; or `series` (+ `x`; without `x` its last point); `x` alone = a vertical marker |
| `scatter` | `label` (a point's label value), or `x` + `y` |
| `interval_dots` | `label` (row; in a collapsed group, its summary row) + optional `group`, `value`, `at`: `lo`/`hi` |
| `bars` | `label` (category) + optional `group`, `series` (a bar of a group or a stack segment; default the bar end / stack total) |
| `strip` | `label` (category) + optional `value` (default the median) |
| `timeline` | `label` (run: its bar's end, or `x`: a time on it); `x` alone = a time marker |
| `histogram` | `x` (the top of the bin holding it), or `x` + `y` |

To name a `timeseries_band`'s band on the chart itself (the legend says only `band_label`),
point a callout at its edge: `{"x": 60, "on": "hi", "ring": false, "text": "law's 95% range"}`
(`on` takes any role: `lo`, `hi`, `expected`).

The older `annotations` (`{x, y, text, dx, dy, anchor}`) still draw as before, without
placement; use `callouts` for new work.

### `highlight`: the marks that carry the finding

```json
"highlight": ["run 1"]
"highlight": {"series": ["in-task"]}
"highlight": {"rows": ["pooled D=52 (26 runs)", "pooled D=64 (8 runs)"], "label": "Pooled ratios", "others": "Single runs"}
"highlight": {"range": [1.4, 1.6], "label": "The three slow D=56 endings", "others": "Other runs"}
```

A list matches any series, row/category label, group or facet (raw or display name); the object
form names the kind: `series`, `rows` (= `categories`), `groups`, `facets`, `range` (histogram
bins inside `[lo, hi]`). Matching marks keep full strength (`c-hl`; highlighted lines draw a
little heavier, highlighted row labels bold), the rest get `c-muted`. Muting lowers saturation,
never contrast: a muted mark takes its slot's colour mixed 30% into a neutral
(`--c-muted-ink`, `--c-muted-mix`), which holds at least 3:1 against the page in light and
dark; no opacity is used. A legend lists data series only: a highlight of rows, groups or bins
adds no legend entry (`label`/`others` are accepted and ignored), and a chart with one series
and a highlight has no legend; the bold row labels, group headers and callouts name what is
highlighted. A highlighted series' legend entry is bold, and the data table sets highlighted
rows in bold under a note. Works for
every type: lines (series), scatter (series, point labels), interval_dots and strip (rows,
groups, series), bars (categories, groups, series or stack segments), timeline (runs, groups),
histogram (range), timeseries_band (facets).

### Colour roles (fixed in every theme and figure)

| slot | role |
|---|---|
| 1 | Salad: blue family |
| 2 | Vast: orange family |
| 3 | RunPod: green family (reserved) |
| 4 | the accent: the finding's marks in a figure that does not compare providers; the default for a figure with no series, and the first slot a series gets when the spec names none |
| 5 | "Salad and Vast" (mixed fleet): mid neutral |
| 6 | secondary comparison marks: dark neutral |
| 7 | the law drawn as a `lines` series: mid grey, dashed (`c-dash-7`), open marker |
| 8 | warning (`--c-warn`; the `warn` zone style) |

`charts.js` holds the provider map (`PROVIDER_SLOTS`: Salad 1, Vast 2, RunPod 3, "Salad and
Vast" 5) and merges a theme's `colorMap` over it, so it holds for every figure whatever the
theme lists. Slots are resolved as: the spec's `colors`, then the colour map, then the first
free slot in the order 4, 6, 8, 7, 5, 3, 2, 1, so an unnamed series never starts on a
provider's colour. In `timeseries_band` and `histogram`, observed is ink (`--c-observed`), the
law is grey and dashed (`--c-expected`) and its band light grey (`--c-band`). Slots 1-4 of every theme pass the dataviz palette validator
all-pairs on the theme's light and dark surface (review/theme-fix-report.md).

### Row labels and group headers in row charts

When a label column would take more than 42% of the width, the labels go above their rows
("stacked"): each is wrapped to the chart's width (never cut; the row grows by its extra lines)
and carries a halo, so a reference line does not strike through it. Label widths are measured
as drawn (bold when highlighted). Group headers carry the same halo and are drawn after the
reference lines. A `timeseries_band` aux panel's title wraps to the panel's width.

### Axis titles: plain language, a second line, never cut

```json
"y": {"label": "Tries per second per machine", "scale": "pow2"},
"x": {"label": "Observed matches ÷ matches the law expects", "note": "1 = exactly as the law predicts"}
```

`label` may be long: it wraps over as many balanced lines as the chart width needs (a rotated
title wraps to the plot height, its exponents kept inside the chart) and is never truncated;
space for the lines is reserved. `note`
is a second, smaller italic line (`text.c-axis-note`). A `log2` or `pow2` axis gets the note
"log scale, base 2" (`log10`: "log scale, base 10") unless the spec sets `note` (`""` or `false`
for none) or its label already says "log"; themes change the wording with the chart option
`scaleNotes` (`false` = no automatic note). Exponent ticks drop trailing zeros (2^29.5, not
2^29.50).

### Groups and collapsing long row charts

`roles.group` (interval_dots, bars) draws each group as a section: the group name in bold with a
rule to the plot's right edge, and a gap before every group after the first. A name wider than
the chart wraps over more lines (never cut); keep it short anyway, it is a header.

```json
"collapse": {"groups": ["block 2", "block 3"], "label": "{n} runs"}
```

`collapse: true` (every group), a list of groups, or `{groups, label}` draws each named group as
one summary row: every value as a small dot on a line from the smallest to the largest (stack
totals for stacked bars), labelled with `label` (`{n}` = rows in the group, `{group}` = its name;
default "{n} rows"); hovering it gives n, the range and the median. The data table keeps every
row, under a note naming the collapsed groups. Highlights and callouts reach a collapsed row
through its group or any of its row labels. Use it when a figure would pass about 15 rows: the
chart shows the pattern, the table lists the runs.

### Direct labels on `lines`

Series are labelled at their line ends when there are at most `maxDirect` (theme) and the labels
fit. Ends that would touch are nudged apart (an elbow from the line end to the label) only when
every series ends at the right edge, no two ends coincide and no label moves more than about a
line; otherwise a legend, as before. `"direct_labels": false` forces the legend.

### Checks for the reading aids

- build: errors for malformed fields and unmatched names (above); a warning when `reads`/`why`
  reads as more than one sentence.
- check.py: a figure fails when two placed labels (`.c-labels`, direct labels) overlap or any
  chart text runs past the chart's width (at every width and theme).
- check_numbers.py: `reads` and `why` (in doc.html) and every text drawn in a chart (axis titles
  and notes, reference/zone labels, callouts, annotations, legend names, collapse label), under
  the figure's section, context prefixed `[chart ID]`.

## Errors (`--lenient` makes them warnings)

Unknown figure type or role; missing dataset; missing column (role, axis `col`, filter); missing
required role; a placed figure with no spec; unresolved cross-reference; heading without id;
duplicate ids (section, figure placement, table, equation, figure spec, dataset, fact);
`finding` not under a heading; `table` not followed by a table, a header row whose cell count differs from its delimiter row, a numbered table that did not render as a table, pipe-table text left as a paragraph; `eq` not followed by `$$`;
unknown `<!-- name: -->` directive; a directive inside a line other than `facts`; unclosed
`$$`, comment or front matter; any directive, `[[...]]`, `{#...}` or internal token left in
the output; theme: hosting rules (doctype, viewport, title + claude:search order and length,
remote URLs other than cdnjs / Google Fonts, iframes, alert/print, unfilled placeholders), a
`transform.py` that changes the numbers in the text. Warnings: unplaced figure specs, unknown
fact ids, tables without a directive, heading text starting with a typed number, unused
footnote definitions. In lenient mode a broken reference renders as `.c-unresolved` and a
missing figure as `figure.c-missing` (check.py fails on both).

## Outputs

- `build/doc.html`: the semantic fragment (classes in `themes/README.md`).
- `build/doc.json`: `metadata`, `sections`, `figures` (with `reads`, `why` and their `_html`),
  `tables`, `keyfigures`, `equations`, `footnotes`, `disagreements` (file, line, markdown, html),
  `facts_referenced`, `runs_datasets`, `counts`, `warnings`, `errors`.
- `build/page-data.json`: what is embedded as `#lab-data` (used datasets, used columns only;
  rows are not altered).
- `reports/dNN-<slug>.html`: one self-contained file per theme. KaTeX 0.16.9 (cdnjs) renders
  `.c-math[data-tex]`; without it a plain-text fallback built from the TeX stays visible.

## check.py

Drives `google-chrome --headless=new` over the DevTools protocol (stdlib websocket client).
Widths are emulated (`Emulation.setDeviceMetricsOverride`) because the window will not go below
500 px; `data-theme` is set before the page's scripts run, and `prefers-color-scheme` follows.
Per report x width x theme it fails on: uncaught exceptions / `console.error` / non-network log
errors; `scrollWidth > innerWidth` (lists the offending elements); a figure with an error box,
`.c-missing` or no drawn `.c-mark`; `.katex-error` or unrendered math when KaTeX loaded;
`.c-unresolved`; `[[`, `<!--`, `{#` or tokens in the visible text; visible text under 12 px
(outside KaTeX and closed `<details>`); chart labels that overlap each other or run past the
chart's width. Network failures (fonts, CDN) are reported, not failed.
Screenshots are taken by scrolling a normal viewport (Chrome does not paint a viewport the height
of the whole page): the first `--max-segments` (default 6) viewports of 1,600 px per config,
one crop per figure per config, and one crop per table at 400 px, into
`/tmp/claude-1000/s/351547249423/scratchpad/campaign-checks/<report>/` with `results.json`. `--out DIR` writes
elsewhere (use it when another agent checks the same report at the same time: the folder is
cleared per run).

## check_numbers.py

Lists every number in the visible text of `doc.html` that matches no value in
`data/*-facts.json` (`value`, `ci_lo`, `ci_hi`, `n`) or any dataset cell, at its displayed
precision (half a unit of the last digit), grouped by section with context. Percentages also
match fractions; superscript exponents also match log2 of raw values. Skips numbering, xrefs,
dates, times, run ids, hashes, identifiers (RTX3090, R-M16, D2), bare card models, code and
math (`--include-code`, `--include-math`). Text drawn inside the charts (axis titles and notes,
reference and zone labels, callouts, annotations, legend names) is checked too, under the
figure's section with context `[chart ID] ...`.

## D=64 conversion

`data/build_d64.py` reads `designs/kit/report-data.json`, `research/21-d64-measurement/facts.json`,
`d64-run/programme.jsonl` and `d64-run/programme/analysis/all/matches_t.csv`, and writes
`d64.json` (17 datasets prefixed `d64_`, plus three reshaped ones: `d64_b5_provider_cost`,
`d64_projection_cost` long forms; label columns added to four), `d64-figures.json` (the 16
figures of content-full §11), `d64-facts.json` (520 facts as `d64.<key>`, `kind: projection`
mapped to `basis: projected`, source = facts.json key + its original source) and
`d64-runs.json` (36 runs; `machines_peak` = most machines with a stat line in one minute).
`content/10-benchmark.md` (§2) and `content/50-d64.md` (§1, §3-§10) were converted by hand,
form only; a number-multiset comparison against content-full.md found only the replaced
section-number references and caption/source text that restates existing values.

## Known limits

- One y-axis per chart by construction; `aux` is a separate panel with its own scale.
- `facet` is implemented for `timeseries_band` only (shared scales).
- Data tables show every row (inside `<details>` by default); the 300-row step-held series are
  long but complete.
- Label placement is greedy (references, then zones, then callouts, each taking the cheapest
  free spot). In a very crowded chart a label may still land on marks; check.py fails only when
  labels overlap each other or leave the chart. Steer one with `side`/`dx`/`dy`, a shorter
  text, `width`, or `label_at` on a slope line.
- KaTeX is loaded from cdnjs at view time; check.py needs network for it (it reports, rather
  than fails, when KaTeX is absent).
