# Theme and chart-library fixes: report

Scope: section 9 of `review/figures-plan.md` (items 1-6), the two library issues the
phase-2/endings editor found, and the six items from the critics' review (M12-M16, m1, m7, m8,
first screen). Files changed: `build/charts.js`, `build/charts.css`, `themes/**` (theme.css,
theme.json, transform.py, genre.js, two shell.html), `build/README.md`, `themes/README.md`.
`build/build.py`, `build/check.py`, `data/**` and `content/**` were not edited.

## Checks

| check | result |
|---|---|
| `python3 build/build.py --all` | 0 errors, 0 warnings (18 figures, 11 reports) |
| `python3 build/check.py --out /tmp/claude-1000/s/351547249423/scratchpad/theme-fix/` | 11/11 reports PASS: 6 configurations each (1280, 720, 400 px, light and dark), 18 figures drawn, 0 console errors, no sideways scroll, no colliding or clipped chart labels |
| the same check before this work | 0/11 PASS (label clashes or clipping in D64-F5, D64-F6, D64-F11, D64-F16; sideways scroll in d10 at 400 px) |
| palette validator, slots 1-4, all pairs, each theme's light and dark surface | 22 runs, 0 FAIL (table below) |
| muted marks against the chart background | worst 3.74:1 (light), 4.66:1 (dark) over all themes (table below) |

Screenshots looked at: front page of every theme at 1280 px light and 400 px dark; EN-F4,
P2-F4 and D64-F16 in every theme at 400 px (light and dark) and 1280 px; in d00 also P2-F2,
EN-F2, D64-F5, D64-F6, D64-F10, D64-F11, P1-F2, P1-F3, P1-F4, CMP-F2 at 400 px.
The log of the check is `/tmp/claude-1000/s/351547249423/scratchpad/theme-fix-log.txt`.
The editors were still changing specs while the last check ran; it passed on the state at
that time, and the build after it was again 0 errors, 0 warnings.

## Item 1: the finding leads every figure

`p.c-fig-headline` is now the most prominent line above the chart in all eleven reports; the
label and short title are secondary.

| theme | what changed |
|---|---|
| d00 | headline first, semibold 1.12rem ink; "Figure n. Title" under it in grey (it was the grey subtitle) |
| d01 | transform keeps a `header.c-fig-head` with the headline above the chart (bold); the title opens the caption below (there was no line above the figure) |
| d02 | headline stays above the chart, italic 1.16rem; no longer appended to the margin caption |
| d03 | headline above the chart, condensed semibold on a rule; title opens the caption |
| d04 | grid rows reordered: label + 22 px bold headline in row 1, quiet title in row 2, "what it shows" above the chart |
| d05 | headline alone in the head, on the green rule; title stays centred under the chart |
| d06 | 18 px semibold headline above the pasted chart; title in grey under the chart |
| d07 | small blue "Exhibit n: title" line, then the 18 px bold headline |
| d08 | unchanged (already label, bold headline, description) |
| d09 | unchanged (already label, 19 px bold headline, dek) |
| d10 | headline stays in the head above the chart (serif 21 px); title opens the caption |

`reads` and `why` are present and readable in every theme, light and dark (seen in the
captures; ink or ink-2 on the page colour, 12 px or more).

## Item 2: d01 running head, and the same fault elsewhere

- d01: `[id] { scroll-margin-top: calc(var(--rh-h) + 1em) }` (`--rh-h` set from the head's real
  height), and the running head hides while a figure or table starts inside its band, so it
  never covers a figure top after a jump or in a capture. `yTitle` is now `"top"`: y-axis
  titles are horizontal.
- d03, d04, d05, d07 had the same fault in captures (their fixed or sticky heads covered the
  headline). Each `genre.js` now adds `c-head-clear` to the head while a figure or table starts
  under it (`visibility: hidden`); their scroll margins were already in place.
- Left as it was: d03 and d05 keep `yTitle: "side"` (rotated y titles), part of their
  technical-report character; the plan asked for horizontal titles in d01 only.

## Item 3: d09 no longer draws everything in red

d09's slots are now blue (Salad), orange (Vast), green (RunPod) and red as slot 4, the accent.

## Item 4: main points from `#conclusions` (d07, d08, d10)

The front page of each is built from `#conclusions`, never from the Summary. The list is
restructured in place (the build forbids duplicating a sentence that carries numbers): bold
verdict sentence, detail, and the item's own Established / Likely / Open label, printed as the
item's tag from `data-verdict`. `#conclusions-open` with table CON-T1 follows.

| theme | layout |
|---|---|
| d07 | numbered points with a small-caps label above each verdict; the key figures (moved from the summary) in the left column |
| d08 | "Main points" kicker over the section's own heading; each point has a left border coloured by its label; the Summary keeps its own title and place; contents in document order |
| d10 | points with "n · LABEL" tags; key figures in the gutter beside them (the gutter moved from the Summary to the conclusions) |

## Item 5: colour roles

`build/charts.js` holds `PROVIDER_SLOTS` (Salad 1, Vast 2, RunPod 3, "Salad and Vast" 5) and
merges every theme's `colorMap` over it, so the map holds for every figure. A series with no
slot is assigned from 4, 6, 8, 7, 5, 3, 2, 1, so it never starts on a provider's colour; the
default slot for a single series is 4. `--c-expected` and `--c-band` are neutral greys in
`charts.css` and in every theme (the expected line and its legend key are dashed); zone style
`accent` uses slot 4 and `warn` uses `--c-warn` (slot 8); slot 5 is a mid neutral, 6 a dark
neutral, 7 a mid grey drawn dashed. All eleven `theme.json` files carry the same `colorMap`.

Slots 1-4 (light | dark), validator `--pairs all` on the theme's own surfaces:

| theme | light | dark | worst CVD dE (light / dark) | notes |
|---|---|---|---|---|
| d00 | `#2c6fae #b65e07 #51a371 #83346d` | `#579adc #c1681c #5dae7c #b15d97` | 10.3 / 10.5 | pass |
| d01 | `#2a669f #db8d42 #39824c #94221d` | `#5995d1 #cd8134 #5ba46c #b44238` | 9.9 / 7.3 | WARN: orange 2.66:1 on white; dark CVD in the 6-8 band |
| d02 | `#2b6ba3 #d59149 #458554 #a01916` | `#5696d1 #be7b32 #589967 #b6322b` | 9.9 / 6.8 | WARN: orange 2.63:1 on white; dark CVD in the 6-8 band |
| d03 | `#376fc0 #c05e05 #268e5d #75358f` | `#619aef #d67229 #3fa270 #a05fbb` | 9.2 / 9.3 | pass |
| d04 | `#005dca #e07a03 #007835 #db0118` | `#3789fd #e27b00 #037936 #dd0118` | 9.8 / 9.8 | pass |
| d05 | `#2469af #ad5300 #80a236 #067f60` | `#5094dd #b55804 #86a83d #028b69` | 10.1 / 10.5 | WARN: slot 3 2.94:1 on white |
| d06 | `#195cc7 #ce6d16 #339c6d #bc1e31` | `#5997ff #df7d2d #45ac7b #ce343f` | 10.0 / 10.0 | pass |
| d07 | `#0f55a2 #c56c21 #39966b #991e4b` | `#5a9cee #db8039 #4faa7e #be4469` | 9.4 / 9.2 | pass |
| d08 | `#3c65b1 #b85207 #83a651 #1d97a3` | `#507ac8 #af4e03 #749742 #3dadb9` | 11.5 / 8.7 | WARN: slot 3 2.79:1 on white |
| d09 | `#0e6ab4 #d37b0d #49a46e #bb081a` | `#4495e2 #da811b #50ab74 #d22e30` | 9.3 / 9.7 | pass |
| d10 | `#1762b6 #ce6d16 #2f9671 #a9246e` | `#4b92ea #df7d2d #4caf89 #c44085` | 10.0 / 10.3 | pass |

No FAIL. The four contrast WARNs are below 3:1 against white for one slot (Vast orange in d01
and d02; the RunPod green in d05 and d08, a slot no figure uses today); every series also has
its own marker shape and a legend or direct label, which is the relief the validator asks for.
The two CVD WARNs (d01 and d02 dark, green against orange) are inside the legal 6-8 band for
the same reason. Slot 8 (warning) is red in d00, d03, d05, d08, d10 and purple where slot 4 is
already a red (d01, d02, d04, d06, d07, d09).

## Item 6 and the library at 400 px

All in `build/charts.js`, none in a spec:

- Lane labels on row charts: each labelled value line and zone label is wrapped to the chart
  and packed into free lane rows above the first row (`laneLayout`); none is cut or overlaps.
- Stacked row labels wrap to the chart width, carry a halo and add their lines to the row;
  widths are measured as drawn (bold when highlighted).
- Line labels are slid back inside the chart; slope labels are set level under 560 px.
- A `timeseries_band` aux panel's title wraps (it was clipped in P1-F3 at 400 px).
- `.c-scroll` and `.c-eq-body` are positioned, and d10's read-out rows wrap: d10 no longer
  scrolls sideways at 400 px.

## The editor's two library issues

1. Legend swatch of a single-series highlight: first fixed to take the series' own slot, then
   made moot by the critics' item 2 (the entries are gone).
2. Group headers carry the halo and are drawn after the reference lines; group rules are
   obstacles for callouts.

Marker shapes per slot are unchanged.

## The critics' items

1. **Muted marks (M12).** Muting no longer uses opacity. A muted mark takes its slot's colour
   mixed 30% into a neutral (`--c-muted-ink: light-dark(#808080, #8e8e8e)`). Measured in a
   browser over every muted dot, whisker, plus mark and line of every figure: worst contrast
   against the chart background is 3.74:1 in light (d00) and 4.66:1 in dark (d02); every theme
   is at or above 3.7:1 light and 4.6:1 dark. Not included: histogram bins outside a
   highlighted range keep `opacity: .6` on their grey.
2. **Legend (m1).** "Highlighted" / "Others (muted)" are no longer drawn in any chart type; a
   legend lists data series only, and a one-series chart with a highlight has no legend.
   `highlight.label` / `others` in a spec are accepted and ignored.
3. **Ticks (m7, m8).** An axis never has fewer than three ticks (D64-F5 at 400 px now shows
   0.95, 1.00, 1.05). `"ticks": [100, 500, 1000, 5000]` gives an explicit list on linear, log2
   and log10 axes (documented in `build/README.md`). The specs of D64-F16 ($500) and D64-F10
   (128) still have to name their lists: that is an editor's change, not made here.
4. **Callouts (M13, M14, M16).** A callout is never set over other text, over a dot or
   whisker, across a line series, a horizontal reference or zone edge, or a group header's
   rule (text or leader), outside the plot's height, or in a group other than its target's.
   When no place keeps these rules it becomes a numbered note: the number at the ringed mark,
   the text under the chart. At 400 px in d00 this happens for one callout each in P2-F4,
   D64-F5 and EN-F2; the others found a legal place. Documented in `build/README.md`.
5. **Long group headers (M16).** Headers wrap and the first row starts under the last line
   (D64-F16 at 400 px: two lines, no collision).
6. **First screen.** Position of the "Conclusions and recommendations" heading at 1280 px:

| theme | before | after | change |
|---|---|---|---|
| d00 | 2,744 px | 457 px | contents list closed by default |
| d04 | 2,312 px | 675 px | contents is a closed `<details>` with the same heading style |
| d08 | 1,291 px | 583 px | contents list moved after the conclusions |
| d10 | 1,510 px | 495 px | contents list moved after the conclusions |
| d01, d02, d03, d05, d06, d07, d09 | 180-648 px | same | already on the first screen |

## Left undone or to note

- D64-F16 and D64-F10 need `ticks` lists in their specs (editors' files).
- The critics' wording changes (shorter headers and callouts, values in row labels, group
  order in P2-F4) are spec changes and were not made here.
- d04: the first verdict starts at 955 px at 1280 px width (heading and introduction are on
  the first screen; the title block is 577 px tall).
- d03 and d05 keep rotated y-axis titles.
- Validator WARNs listed under item 5 (no FAIL).
- d07 numbers figures and tables in one "Exhibit" series (D64-F16 is "Exhibit 82"); that is
  the theme's existing design and was left.
- `check.py` does not test callout placement rules or muted-mark contrast; both were measured
  with a scratch script. `check.py` was not among the files this task could edit.
