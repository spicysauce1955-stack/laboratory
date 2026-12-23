# Editor B report: phase 2 and endings, round 2

Status: **DONE_WITH_CONCERNS**. Everything in my share of `figures-plan.md` is implemented. The
concerns are all library limits, worked around in my specs only. They are listed under
Deviations.

Files changed: `data/build_p2.py`, `data/build_en.py`, `content/30-phase2.md`,
`content/40-endings.md` (and their generated `data/p2*.json`, `data/en*.json`). Written:
`review/appendixD-B.md` (every changed number), this report. Nothing under `build/` or `themes/`
was touched.

## Figures

### P2-F2: speed gained by each kernel change (absorbs P2-F1's benchmark points)

- Type `interval_dots`. New dataset `p2_kernel_live`, built from the live and probe rows of
  `p2_kernel_gains`: columns `change, series, ratio, lo, hi, machines_from, machines_to, boxes,
  source_row`. Five changes in the plan's order. Each one has an "in real runs" row (live ratio
  with its bootstrap 95%) and, except the control, a "short benchmark on one box" row (paired
  probe ratio, no whiskers). The builder checks every drawn ratio against its fact and stops if
  they differ.
- title "Speed gained by each kernel change, live and benchmarked".
- headline "In real runs kernel 4 made the Salad RTX 3090 1.70 times faster".
- reads "Each group is one card's speed while searching after a kernel change ÷ before it, in
  real runs with a 95% range and as the short one-box benchmark predicted it."
- why "Conclusion 6: the 3090's cheap tries come from this real gain, which the benchmark
  under-predicted, and the control shows that runs alone do not move speed."
- x "Speed after ÷ speed before, same card and provider", linear 0.9–1.8. Reference value 1,
  "no change".
- Colours: "in real runs" slot 4, "short benchmark on one box" slot 6.
- Highlight: the group "RTX 3090, Salad: kernel 2 → 4 (D4 → D5)".
- Callouts:
  - 3090 live row: "1.70 (1.59–1.75), 32 → 28 machines; benchmark 1.48".
  - Control row: "control: 0.99 (0.96–1.04)".
- caption "Kernel 1 = mont32, 2 = eo, 3 = shoup, 4 = shoup + lookup (pipe, pipe_csb_fence)."
- Facts listed: the five `p2.live.*` ratios with lo/hi, `_n_from`/`_n_to`, and
  `p2.kg.auto_3090_ratio`, `p2.kg.shoup_eo_5080_ratio`, `p2.kg.pipe_5080_ratio`.

### P2-F4: cost per try by card, provider and kernel

- Type `interval_dots`. New dataset `p2_card_price_two_bases`, built from `p2_card_price` on two
  bases. It uses plain-word names: "while searching" for in-task, and "machine time + one assumed
  tail" for rented + 1 × tail, whose lo/hi are left null. The seven configurations are renamed as
  in the plan and sorted ascending by in-task cost. The builder stops if that order ever differs
  from the plan's.
- title "Cost per try by card, provider and kernel, phase 2".
- headline "At 2^22 keys the Salad RTX 3090 gave the cheapest tries: $0.050 per 2^40".
- reads "Each group is one card, provider and kernel: its first row is the cost per 2^40 tries
  while searching, with its 95% range, and its second adds one assumed billing tail per machine."
- why: as planned.
- x "Cost per 2^40 tries", unit $, linear from 0.
- Colours: slot 4 and slot 6.
- Highlight: the group "RTX 3090, Salad, kernel 4 (D5)".
- Callouts:
  - 3090 k4 "while searching" row: "$0.050 (0.049–0.051), 28 machines; $0.073 with one tail".
  - Tail row: "lead over the RTX 5080: 20.5% with no tail, 12% with one, 3% with two".
  - 3090 k2 row: "$0.083 on kernel 2".
- caption: bootstrap 95%; the tail lengths (1,860 s Salad, 600 s Vast; read from
  `p2.salad_tail_s`/`p2.vast_tail_s`); the assumed Salad $/h.
- The "all rented time" and "+ 2 × tail" bases are dropped from the figure. They remain in P2-T8.

### EN-F2: matches found against expected (absorbs EN-F3)

- Type `interval_dots`. New dataset `en_detection_test`: columns `group, label, ratio, lo, hi,
  observed, expected, series`, with 7 rows in 3 groups:
  - "The pre-registered test": "E1–E4, 50 or fewer groups open".
  - "E1–E4 by groups open": more than 200, 51–200, 11–50, 3–10, 1–2.
  - "Earlier runs (verified tasks only)": 3–50 groups open.

  The single-valued `series` column plus `colors` gives the marks the accent colour, slot 4. The
  builder checks the drawn rows against `en.det.pooled.le50` and `en.prior.detection_3_50`.
- Title, headline, reads and why: as planned. The why's 1.016 and every callout number are
  formatted from facts.
- x "Matches found ÷ matches expected", 0.75–1.15, note "1 = exactly as the law predicts".
- Zone 0.75–1, "a defect: the whole interval would lie here". Reference 1, "the law".
- Highlight: the test row.
- Callouts:
  - Test row: "15,327 matches: 1.016 (1.000–1.032)".
  - Earlier row: "0.928 (0.802–1.068), verified tasks only".
- caption: the two interval methods (Garwood for E1–E4, Poisson for the fact base).

### EN-F4: work to solve every group, eight D=56 runs (absorbs EN-F1)

- Dataset `en_wew` gains two columns:
  - `set`: the series. "Earlier runs, chosen because they ended slowly" uses slot 4,
    "Pre-registered runs" uses slot 6.
  - `group`: the row header. "Earlier runs, chosen because they ended slowly (calibrated work,
    4–26% estimated)" and "Pre-registered runs E1–E4 (work measured)". The 4–26% is computed
    from `en.prior.*.est_share`, and the builder stops if the min/max runs change.

  Row "P1" is now "P1-D56".
- No law whiskers per row.
- Title, headline, reads and why: as planned. The why's Fisher P values (8.6 × 10^−4, 0.93) and
  the 1.44 × hedge are formatted from `en.prior.fisher_p`, `en.verdict.fisher_p` and
  `en.d64.excess`.
- x "Work ÷ the law's mean work", 0.6–**1.8**. See Deviations.
- Zone `en.law.q025`–`en.law.q975`, "law: central 95%".
- References:
  - 1, "the law's mean".
  - `en.law.q95`, "95th percentile".
  - `en.law.q99`, "99th percentile".
- Highlight: rows P1-D56, D4 and D5, labelled "The three slow endings" (others "Other runs").
- Callouts: the percentile of each run (97th, 59th, 99th, 99th, 69th, 17th, 6th, 11th), each
  computed from its `.pct` fact, with `ring: false` and `side: "e"`. The builder checks the
  row/fact pairing.
- caption: the bases, and "differ by at most 0.13%", formatted from
  `en.law.seed_quantile_max_rel_diff`.

### Cut through the builders

`build_p2.py` now emits only P2-F2 and P2-F4. It deleted P2-F1, F3, F5, F6, F7, F8, F9 and F10.
`build_en.py` emits only EN-F2 and EN-F4. It deleted EN-F1, F3, F5, F6 and F7. The datasets the
cut figures drew stay in `p2.json`/`en.json`: tables, appendix and data tables cite them.

## Tables

- **P2-T17** "Benchmark speed per card and kernel". It replaces P2-F1's place in `#p2-kernels`.
  Columns: Card · Kernel 1–4 (tries/s, median 2^x with the min–max over boxes in brackets) · Boxes
  for kernels 1/2/3/4. Data from `p2_kernel_rates`; dashes mark cards not probed. Its facts
  comment cites every cell (`p2.kr.*_log2`, `_n`, new `_log2_lo`/`_log2_hi`).
- **P2-T9**:
  - New columns "Minutes to the law's mean work" (`p2.d*.EW_fleet_min`: 80/106/94) and "Fleet
    speed after 10 min (tries/s)" (`p2.d*.log2_rate_after_ramp`: 2^34.87/2^34.32/2^34.65,
    minutes 10–60). Both read "—" for D1 and D3.
  - The tries column is now headed "Tries searched ÷ the law's mean work (CDF)", and the caption
    says it is the basis used for no conclusion.
  - The calibrated column is now headed "Calibrated work ÷ the law's mean work (percentile)".
- **P2-T15**: new sub-rows D1–D5 under workstream D (machine, Salad tail, other tails, accounted)
  from `p2_costs`, with facts `p2.dN.machine`/`.tail_salad`/`.tail_vast`/`.accounted`. The
  caption notes that per-row rounding moves the sum by $0.01.
- **EN-T11** "End-phase rate by groups open". It replaces EN-F6's place in the exploratory
  section. Columns: Groups open · earlier four runs (ratio, 95%, solutions) · E1–E4 (ratio, 95%,
  solutions). Data from `en_rate_bins` (Gamma intervals for both, as the appendix row Editor A
  wrote says). It cites `en.prior.rate_bin.*`, `en.expl.rate_bin.*`, `en.end.pooled` and
  `en.def.calib_first/last`.

## References removed or redirected (plan section 7)

30-phase2.md:
- P2-F6 → P2-T4 sentence ("with each run's median and slowest boot").
- P2-F1 → P2-T17.
- P2-F3 → P2-T7 alone.
- P2-F5 → the coefficient-of-variation sentence plus P2-T10. P2-F4 is now introduced as drawing
  two of the four bases.
- P2-F7 and P2-F9 → P2-T9, EN-T1 and EN-F4.
- P2-F8 → P2-T9's new column.
- P2-F10 → P2-T15's sub-rows.

Every `<!-- figure: -->` placement of a cut figure was removed.

40-endings.md:
- EN-F1 → EN-F4 (it draws the law's central 95% and 95th/99th percentiles).
- EN-F3 → EN-T6 last row; EN-F2 now carries the comparison its paragraph describes.
- EN-F5 → EN-T8.
- EN-F6 (twice) → EN-T11.
- EN-F7: the sentence was rewritten without a figure ("Applying the law to each run's measured
  tries curve … (dataset `en_solved_t`), 90.7% of the 1,600 points lie inside").

All placements were removed.

Basis fixes in prose (plan section 2): the D=56 runs' tries-searched multiples (0.98, 1.60, 1.69)
became calibrated work (1.01, 1.56, 1.53) in the `#p2-runs` finding and the D2, D4 and D5
paragraphs. D1 and D3 (D=52, no calibrated value) keep their labelled estimates. Details are in
`appendixD-B.md`.

Conclusions:
- 30-phase2's Conclusion gained one clause: "a lead over the RTX 5080 that shrinks from 20.5% to
  12% once one assumed tail is paid" (existing facts). It now matches C6 and P2-F4.
- 40-endings' Conclusion already matched EN-F2/EN-F4 and was left as is.

## Facts

- No fact id was removed, renamed or changed in value: diffed against the pre-edit
  `p2-facts.json` and `en-facts.json`.
- `p2-facts.json` gained 68 published ids:
  - 40 already built (`p2.kr.*_log2`/`_n`, eight `p2.dN.tail_*`/`machine`), now cited by the new
    tables.
  - 28 new: `p2.kr.*_log2_lo`/`_log2_hi`.
- `en-facts.json`: unchanged (407).
- Retention, so cut figures cannot drop facts:
  - `build_p2.py` keeps the cut figures' facts (`RETIRED_FIG_FACTS`) and every id already in
    `p2-facts.json`.
  - Editor C's D64-F5 inputs are present and unchanged: `en.det.pooled.le50`,
    `p2.detect.pooled*`.
- Two keep-rule fixes in `build_p2.py`. The builder failed at the start of this round because
  the new p2 Conclusion cites d64, en and p1 facts:
  - Only `p2.` ids from the text are kept.
  - The `build_cmp.py` scan skips the file name `"p2.json"`.

## Deviations

1. **P2-F2 and P2-F4 are grouped rows, not one shared row per change or configuration.** The
   library's `interval_dots` gives every data row its own y position. Two series with the same
   label produce duplicate rows; I tested this in a sandbox copy, and there is no row merging in
   `build/charts.js` as of the end of this round.
   - Workaround: each change or configuration is a group, and its two series are rows inside it.
     Highlight goes through `groups`; callouts use `label` + `group`.
   - `reads` says "Each group is …" instead of "Each row is …".
2. **Marker shapes are fixed per colour slot.** Slot 4 is a filled diamond and slot 6 a cross.
   The plan's "filled dot / open dot" for P2-F4 cannot be set, so its `reads` names the rows
   rather than the dot styles.
3. **P2-F4 `reads` is one sentence.** The plan text had two, and the build warns on two.
4. **EN-F4 x-axis max is 1.8, not 1.7.** At 1.7 the "99th percentile" reference label could not
   fit in the label lane at 1280 px and dropped into the first group header row.
5. **EN-F4 percentile callouts are drawn without rings (`ring: false`).** With rings, all eight
   markers were hidden behind rings and the series shapes could not be seen.
6. **P2-T9's speed column and P2-T17 are headed "(tries/s)", with cells written "2^34.87".** This
   follows the phase-2 tables' existing convention instead of "(2^x tries/s)" with bare
   exponents.
7. **Library: the highlight legend in single-series charts shows a slot-1 colour.** In EN-F2 the
   legend's "Highlighted" dot is slot 1 (blue) while the marks are slot 4: `highlightLegend`
   passes slot 1 when there is one series. Not fixable from the spec; for the library agent.
8. **Library: group-header text has no halo against reference lines.** In P2-F2 at 1280 px, the
   "no change" line at x = 1 runs through the end of the longer group headers. The text stays
   legible and check.py does not flag it. For the library agent.

## Checks

- Builders:
  - `python3 data/build_p2.py`: "datasets 17, figures 2, facts 996 of 1590 built, runs 54".
  - `.venv/bin/python -I data/build_en.py`: "en: 9 datasets, 2 figures, 407 facts, 4 runs;
    analysis re-run reproduces analysis-summary.md".
- `python3 build/build.py --theme d00`: **0 errors, 0 warnings** (127 sections, 18 figures, 77
  tables). The last run was after all my edits.
- `python3 build/check_numbers.py`: **0 of 9,112 numbers unmatched** (whole report, so 0 in my
  parts).
- `python3 build/check.py reports/d00-plain.html --widths 1280,400 --themes light,dark --shots
  figures --out /tmp/claude-1000/s/351547249423/scratchpad/editor-B/final`:
  - P2-F2, P2-F4, EN-F2 and EN-F4 have no collisions or clipping at 1280 and 400 px, light and
    dark. I looked at all 16 screenshots.
  - The report as a whole FAILs on two figures that are not mine: **D64-F5** and **D64-F16**
    (Editor C), with labels clipped at 400 px.
  - An earlier sandbox run, with my figures at their current specs, passed all 25 figures then
    present.

## Round 2c

Fix round under `review/FIX-RULINGS.md`, covering every finding on my files in the three critic
files and `controller-notes.md`. Changed numbers are in `review/appendixD-B.md`, section "Round 2c".

### Figures

- **P2-F4 (R6).** The callouts now state the lead between the dots drawn:
  - while searching: "$0.050 (0.049–0.051): 20% below the RTX 5080 in D5";
  - with one assumed tail: "$0.073: 27% below the RTX 5080's $0.100".

  Both use the new facts `p2.lead3090.d5_intask` and `p2.lead3090.d5_tail1`. The renewal model's
  20.5/12/3% left the figure and now sit with P2-T13 in `#p2-d64`, labelled as a model of
  multi-day runs.
  - `why` names the RTX 5080 fill (R7).
  - `reads` names the runs.
  - The highlight states are named.
  - The source is in words.
- **P2-F2.**
  - The callout is now "1.70 (1.59–1.75); benchmark predicted 1.48". At 400 px it now stays
    inside its own group.
  - "32 → 28 machines" moved to the caption, formatted from facts.
  - `why` adds "possibly helped by a change of hosts".
  - `reads` names the runs.
  - The highlight states are named.
  - The source is in words.
- **EN-F2.**
  - `reads` names both interval methods (Garwood for E1–E4, Poisson for the earlier runs).
  - `why` ends with what it shows ("the current code loses no matches near the end").
  - The highlight states are named.
  - The source is in words.
- **EN-F4 (R2).**
  - The zone is now "above the law's 95th percentile", from q95 to the axis end. The
    central-95% zone and the 95th/99th reference lines are gone, so no percentile label can sit
    on the wrong side of its line.
  - Labels above the 95th carry one decimal (97.3rd, 98.8th, 98.6th).
  - The series are "Earlier runs (studied because three ended slowly)" and "Pre-registered runs
    E1–E4". D2 is no longer labelled as chosen for a slow ending.
  - The row highlight is removed, so the legend shows exactly the two series.
  - `why` states the mean, the dropped hedge with its basis, and the open spread (3 of 8 runs
    above the 95th, from the new facts `en.d56.above_p95` and `en.d56.runs`).
  - The caption's 0.13% now names the quantiles it applies to.

### Text

- **R11 vocabulary** across both files, in prose, table headers and captions; the full list is in
  appendix D, "Renamed".
  - E[W] stays only in symbol definitions and in the verbatim pre-registered quotes.
  - "Accounted" survives only inside fact ids, which may not be renamed.
- **R2 in the endings.**
  - The intro, `#en-verdict`, `#en-d64` and the Conclusion now plan at the law's mean with a hard
    budget stop.
  - They name the 1.44 × hedge's basis (tries searched ÷ the law's mean work, uncalibrated).
  - They state the spread as Open: 3 of 8 D=56 runs ended above the 95th percentile, and E1–E4's
    endings ran faster (P = 8.1 × 10^−4, found after the fact).
  - Upper percentiles are no longer a ceiling.
- **R5 in phase 2.**
  - `#p2-d64`'s finding and text say that phase 2's options price groups of about 2^12 keys in a
    multi-day model, and point to `[[sec:d64-projection]]` for the reconciliation.
  - The key-numbers bullet and the Conclusion do the same.
  - The "Machine $ at E[W], tail × 1" header is now "$ at the law's mean work, machine time + one
    assumed tail [95%]".
- **R3.** $192 no longer appears as the low end of a range with $295. The Conclusion leads with
  $295 and gives $417 at the unlucky end.
- **R6.**
  - Vast against Salad is stated for one card in one run (D2): 1.44 while searching, 1.34 with
    one assumed tail. The mixed "1.3–1.7" is gone.
  - The comparison with tails is stated to rest on Salad's assumed tail.
- **Phase-2 Conclusion** rewritten from critic M11 and adjusted to R3, R5, R6 and R7.
- **P2-T17 and P2-T9:**
  - Cells are bare exponents under "(2^x tries/s …)" headers. This reverses round-2 deviation 6,
    as the critics asked.
  - P2-T17's caption says steps between columns are not paired gains and points to P2-T5.

### Deviations (round 2c)

1. **Phase-2 hedge dollars now $2,832, not $2,830.** I cite `en.d64.salad3090_usd_x_excess` (×
   1.441) so phase 2 and the endings print the same figure; `p2.d64.s3090.usd_x144` (× 1.44) is
   still published.
2. **The R5 pointer targets `[[sec:d64-projection]]`, but Editor C's reconciliation paragraph was
   not yet in `50-d64.md` when I finished.** The link resolves to the section either way.
3. **`#p2-d64` cites the main run's median machine life (92 min, `d64.b5.all.life_min_median`).**
   This explains why phase 4's prices carry more overhead per try than phase 2's multi-day model.
   It is an existing fact; nothing was recomputed.
4. **Still open in the library:** two series with the same label cannot share a row, so P2-F2 and
   P2-F4 stay grouped. I did not use explicit `ticks: [..]`; the default ticks read cleanly in
   all four figures.

### Checks (round 2c)

- Builders:
  - `python3 data/build_p2.py`: "datasets 17, figures 2, facts 998 of 1592 built, runs 54".
  - `.venv/bin/python -I data/build_en.py`: "en: 9 datasets, 2 figures, 409 facts, 4 runs;
    analysis re-run reproduces analysis-summary.md".
  - Against the round-2 baseline, 0 fact ids were lost in `p2` and 0 in `en`.
- `python3 build/build.py --theme d00`: **0 errors, 0 warnings**.
- `python3 build/check_numbers.py`: **0 of 9,251 numbers unmatched**.
- `python3 build/check.py reports/d00-plain.html --widths 1280,400 --themes light,dark --shots
  figures --out /tmp/claude-1000/s/351547249423/scratchpad/editor-B/r2c`:
  - P2-F2, P2-F4, EN-F2 and EN-F4 are clean at 1280 and 400 px, light and dark. I looked at all
    16 screenshots.
  - The report FAILs on one figure that is not mine, **P1-F2** (phase 1), whose label "not used
    for the fit: here the overlap m…" is clipped at 400 px.
