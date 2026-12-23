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
on log2/pow2 axes is perfect scaling). `annotations`: `{x, y, text, dx, dy, anchor}`; without
`y` a vertical marker. `filter`: `{col, eq|ne|in|nin|lt|lte|gt|gte|notnull}`.

Ticks: whole exponents print as 2^30 (2^29.5 keeps its decimal); an axis whose values are all integers ticks only at integers; exponent axes spanning 3 or more use whole steps. Whiskers (lo/hi, xlo/xhi, ylo/yhi) carry small caps in lines, scatter and interval_dots (an end cut by the axis gets an arrow instead).

Series colour follows the entity: palette slot by `theme colorMap`, then spec `colors`, then
first appearance in the unfiltered dataset, so filtering never repaints. Every slot also has a
marker shape and a dash pattern (secondary encoding), mirrored in legend and tooltip keys.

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
- `build/doc.json`: `metadata`, `sections`, `figures`, `tables`, `keyfigures`, `equations`,
  `footnotes`, `disagreements` (file, line, markdown, html), `facts_referenced`,
  `runs_datasets`, `counts`, `warnings`, `errors`.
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
(outside KaTeX and closed `<details>`). Network failures (fonts, CDN) are reported, not failed.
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
math (`--include-code`, `--include-math`).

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
- KaTeX is loaded from cdnjs at view time; check.py needs network for it (it reports, rather
  than fails, when KaTeX is absent).
