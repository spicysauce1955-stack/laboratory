# Editor C report: D=64, round 2

Status: **DONE_WITH_CONCERNS**. All nine figures in my share of `figures-plan.md` are built, the
seven cut specs are gone, and their references are removed from `50-d64.md`. The concerns are:

- library limits, worked around in my specs only (listed under Deviations);
- "block 5" still appears in the D=64 method and appendix-style prose;
- one plan sentence in D64-F16's `why` that reads correctly only for a fresh $500 budget.

## Files

- **Changed:** `data/build_d64.py`, `content/50-d64.md`, and the generated `data/d64.json`,
  `d64-figures.json`, `d64-facts.json` and `d64-runs.json`.
- **Written:** `review/appendixD-C.md`, which lists every changed number, and this report.
- **Not touched:** anything under `build/` or `themes/`, and `content/90-appendix.md`.
- **Read only:** `data/en-facts.json`, `data/p2-facts.json` and `data/en.json`. The builder
  re-reads them on every run and retries if a file is mid-write. The final run picked up B's
  current values, which match the plan's.

## Figures (report order)

Every number drawn as text is formatted in the builder from a fact. The builder checks each figure
view against the facts that state it and stops on a mismatch, for example:

- the D64-F1 end ratio against `b5.match_ratio`;
- the D64-F6 ratios at 2^26 against `k.*.ratio_2p26_over_2p22` and their ci;
- the D64-F15 curve against `b5.solved_expected` and the report-data projection curves;
- the D64-F11 fit against `tick_p50_at135` and `at300`;
- the D64-F5 ≤50 row against `en_detection_bins`.

### D64-F5: matches found against expected, pooled by difficulty (C2)

- **Type and data.** `interval_dots` on the new `d64_law_pooled`: 4 rows from facts (D=52 pool,
  the D=64 main run, D=56 pre-registered ≤50 open, D=56 earlier verified tasks).
  - The ≤50 fact has no ci, so its range is read from `en.json` `en_detection_bins` "≤50" after
    checking that row's ratio against the fact.
  - The ≤50 row's "50" is the fact `en.def.end_n`.
- **Text.** Headline, reads, why, title and axis are as in the plan.
  - x runs 0.94 to 1.08, with the note "1 = exactly as the law predicts".
  - Reference 1 is labelled "the law".
- **Highlight and callout.**
  - Highlight: the group "D=64 main run", in the accent colour.
  - Callout: "±5% at 95%: inside the price's own −22% to +8%".
- **Layout.** Each set's description is a group header, and its row is "N matches: ratio". See
  Deviations.

### D64-F1: the D=64 main run, matches found against expected through time (C2)

- **Type and data.** `timeseries_band` on the new `d64_b5_ratio_t`.
  - Minutes 16 to 104: 16 is the first minute with expected ≥ 100 (new facts).
  - `ratio`, `law = 1`, and `lo`/`hi` = band ÷ expected.
  - The aux panel is machines reporting.
- **Text.** Legend names, headline, reads, why, axes and the end callout are as in the plan.
- **Change.** The figure now draws the ratio instead of cumulative counts.

### D64-F8: cost per try while searching, by card and provider (C4, C6)

- **Type and data.** `interval_dots`, filter `run = mean`.
  - Groups are cards, with RTX 4090 last as "RTX 4090 (Vast only)".
  - Rows are Salad and Vast.
  - `colors {Salad: 1, Vast: 2}`.
- **Text.** Headline "While searching, Salad cost $0.053–0.062 per 2^40 tries on every card; Vast
  $0.085–0.106".
- **Callout.** On the RTX 3090 Vast dot, as in the plan.
- **Change.** The old global provider label map was dropped.

### D64-F14: the D=64 main run, cost per try by provider and basis (C4, C5)

- **Type and data.** `interval_dots`, groups = the three bases, renamed to the glossary names.
  - Rows are Salad and Vast. The "all" rows were dropped from the dataset view.
  - No whiskers. `colors {Salad: 1, Vast: 2}`.
- **Text.** Headline and why are as in the plan. The caption carries the assumed tails (1,860 s
  Salad, 600 s Vast) from facts.
- **Callouts.** The three in the plan: "1.89 × Salad (1.76–2.02)", "1.30 × (1.13–1.49)", and
  "only 61% of Salad rentals ever searched; Vast 92%".

### D64-F6: speed against table size, relative to 2^22 keys (C6, C1)

- **Type and data.** `lines` on the new `d64_rate_ratio_k`.
  - Block 3 only, RTX 3090 and RTX 5080, as ratios to 2^22.
  - Whiskers are the ends of the two CIs, with none at 2^22.
  - Plus the unconnected "RTX 3090 against 24 earlier machines" point, 0.89 (0.82–0.98).
  - The RTX 5090 and the large-fleet series are dropped.
- **Colours and highlight.** 3090 and its extra point use slot 4; the 5080 uses slot 6. Both 3090
  series are highlighted.
- **References.** "no change" at 1, and "rule: a size is usable at 0.8 × or more" (from
  `k.rule.threshold`).
- **Callouts.** The three in the plan.
- **Dodge.** The extra point is drawn a quarter step right of 2^26. See Deviations.

### D64-F10: fleet speed per machine against fleet size (C7)

- **Type and data.** `lines`, unconnected points of speed per machine ÷ one machine's speed.
  - x is log2, 1 to 128, plain ticks.
  - Series "measured against one machine" (slot 4) and "estimated (no one-machine reference)"
    (slot 6).
- **References and zones.**
  - Reference 1, "linear scaling".
  - Zone 2^±sd_pooled (0.916–1.092), "one machine's own spread (±1 sd)".
- **Callouts.** "115 machines: 0.95" and "slope 0.979 (0.948–1.010) over 6 fleets".
- **Text.** The headline now gives the slope as 0.979, the fact's precision.

### D64-F11: control-loop tick against machines (C7)

- **Type and data.** `lines`, unconnected median ticks (slot 4).
  - y runs 0 to 100 s, so that the 135-card projection sits inside the plot.
- **References and zones.**
  - Fitted slope reference "fit: 7.2 s + 0.57 s per machine (R² 0.997)".
  - Zone from 115 machines on, "beyond the largest fleet measured".
- **Callouts.** "73 s at 115 machines (measured)", and "84 s at 135 cards: projected, untested"
  placed below its point.

### D64-F15: groups solved against tries, 2^16 keys per group (C1; absorbs D64-F2)

- **Type and data.** `lines` on the new `d64_proj_norm`.
  - The law's curve, 1,024·(1−e^(−x·H_N)), for x from 0 to 1.25 in units of the law's mean work
    (1 = 2^50.91 tries).
  - The main run's stopping point is at x = 0.196, 809 solved.
- **Reference.** x = 1, "the law's mean work for every group".
- **Callouts.** "90% of groups: 31% of the tries", "99%: 61%", and "main run stopped here: 809
  solved, 788.6 expected (+1.5 sd)".
- **Colours.** The law uses slot 7 (dashed) and the main run slot 4. A legend replaces direct
  labels.
- **Caption.** It gives the closed form and the 2^12 statement (16 times the price per unit).

### D64-F16: projected cost to solve every D=64 group (C1, the go/no-go chart)

- **Type and data.** `interval_dots` on `d64_projection_cost`, rebuilt from facts.
  - The 2^16 group comes first and is highlighted in the accent colour. The 2^12 group is muted.
  - Rows are "while searching: $192" and "machine time + one assumed tail: $295", and the same
    for 2^12.
  - Whiskers run from 2.5% to 97.5% of completion-time luck.
- **Axis.** log10, $100 to $10,000, with the note "price uncertainty −22% to +8% on top".
- **The cap.** A $500 line, and a zone beyond it labelled "over the $500 D=64 cap ($100.58
  spent)".
- **Callout.** On the 2^16 tail row's high end: "$417 if unlucky (97.5%): budget at least this".
- **Group header.** The 2^16 header carries the plan's second callout: "…about 6.3 h on 135
  cards; plan on more: the main run held about 115 alive".
- **Text.** Headline, reads and why are as in the plan.

### Cut specs

D64-F2, F3, F4, F7, F9, F12 and F13 are no longer emitted by `build_figures()`; no JSON was edited
by hand. Their datasets stay in `d64.json`, because tables and other builders may use them.

## Facts added (no id removed or renamed, no value changed)

- `d64.cost.cap_left` 399.42 $ (assumed: cap − ledger total).
- `d64.b5.ratio_t.first_minute` 16 (derived).
- `d64.b5.ratio_t.min_expected` 100 (assumed: the display rule).

## References removed (`50-d64.md`)

- The `<!-- figure: -->` lines for D64-F2, F3, F4, F7, F9, F12 and F13.
- `[[fig:D64-F4]]` is replaced by a pointer to D64-T5 (the max rung's 0.999) and to D64-F15's
  main-run dot.

No `[[fig:]]` to a cut figure remains in any content file (grep: 0).

## Text changes in `50-d64.md`

- **8-run pool replaced by the main run.** In the summary paragraph *D=64 and D=52*, the
  `#d64-ratio` finding and its intro, the 8-run D=64 pool (1.020) is replaced by the main run
  (1.021, 0.971–1.073, n 1,537). This follows plan section 2.
- **The cap sentence.** "M = 2^16 fits under the $500 cap…" becomes: budget at least $417; that
  fits a fresh $500 but not the $399.42 left of this programme's cap after its $100.58;
  M = 2^12 fits neither.
- **"$417 if unlucky".** Added to the projection finding and the Conclusion, which now agrees with
  D64-F16.
- **Glossary terms.** Applied in the summary paragraphs, the findings, the projection method and
  the Conclusion: "the D=64 main run", "matches found ÷ expected", "while searching",
  "machine time + one assumed tail".

## Deviations

1. **No dumbbell in `interval_dots` (D64-F8, D64-F14).** Each card or basis is a group with Salad
   and Vast on separate rows. D64-F14's `reads` says "one above the other" where the plan says
   "side by side".
2. **No value labels in `interval_dots` (D64-F5, D64-F16).** Each value is written into its row
   label, e.g. "1,537 matches: 1.021" and "while searching: $192".
3. **D64-F5 row labels.** The plan's single-line labels clipped at 400 px, so each set's
   description is now a group header and the row reads "N matches: ratio".
   - The highlight targets the group "D=64 main run".
   - A colour series ("pooled ratio", slot 4) makes the highlight the accent colour.
4. **No explicit log10 ticks (D64-F16).** The axis shows $100, $1,000 and $10,000 only, not the
   plan's $200, $500, $2,000 and $5,000. The $500 line is drawn and labelled.
5. **D64-F16 cap label.** The plan's reference label and zone label are merged into one zone
   label, "over the $500 D=64 cap ($100.58 spent)". The plan's reference label clipped at 400 px,
   and the two labels did not fit side by side.
6. **D64-F16 second callout.** It moved into the 2^16 group header, so that group's name (and
   the highlight target) is longer than the plan's. As a callout it covered the tail row's label
   at 400 px in every placement I tried: the default, side `e`, and width 330.
7. **D64-F6 dodge.** The "24 earlier machines" point is drawn a quarter step right of 2^26
   (`x_drawn`). The axis is extended to 2^26.5, and both the axis note and the data table say so.
   Otherwise its whisker hid the three-machine whisker.
8. **D64-F11.**
   - y max is 100 s, so the 135-card point sits inside the plot.
   - The fitted line passes 72.4 s at 115 machines against 73.4 s measured; the callout names the
     measured value.
9. **D64-F15.** Direct labels are off and a legend is used, because the main run's point is not
   at the line's end.
10. **"block 5" outside D=64 tables.** It remains in about 70 places in the D=64 Method,
    Parameters, Checks, Caveats, Decisions and Cost accounting prose. Blocks 2 to 4 are named
    alongside it there. I renamed it only in the summaries, findings, the projection method and
    the Conclusion. This is left open for the controller.
11. **Concern on D64-F16's `why`.** The plan's verbatim "fits the D=64 budget with room to spare"
    holds for a fresh $500 budget ($417 < $500) but not for the $399.42 this programme's cap had
    left. The prose now states both.

## Checks (final run)

| Check | Result |
|---|---|
| `python3 data/build_d64.py` | ok, run last, with B's current en and p2 facts |
| `python3 build/build.py --theme d00` | 0 errors, 0 warnings |
| `python3 build/check_numbers.py --section d64` | 0 of 2,525 unmatched |
| `python3 build/check_numbers.py` (all) | 0 of 9,133 unmatched |
| `build/check.py` on a copy of d00, widths 1280 and 400, light and dark, `--shots figures` | PASS: 4 configs, 18 figures drawn, 0 console errors, KaTeX rendered |

I looked at all nine figures at 1280 and 400 px, light and dark. The screenshots are in
`/tmp/claude-1000/s/351547249423/scratchpad/editor-C/shots/d00-plain/`.

Minor marks remain that are not label-on-label collisions:

- At 400 px, the D64-F5 and D64-F14 callouts sit on a group's rule line.
- The D64-F11 fit label passes over the 94-machine point at 400 px.
- At 400 px, the long D64-F16 2^16 header wraps across the plot.

## Round 2c

Status: **DONE_WITH_CONCERNS**. The concerns are cosmetic, listed under "Deviations and limits".

### Order

1. **New facts first.**
   - Added to `build_d64.py` and built before any figure work: every FIX-RULINGS id, plus the
     facts my figures and text need. They are listed in `appendixD-C.md` under "Round 2c".
   - No existing fact id changed value, and none was removed.
   - The builder checks each new fact against the facts it extends:
     - unit price × tries reproduces `usd_rented_tail`;
     - `card_hours` / 135 reproduces `wall_hours_135`;
     - each Vast ÷ Salad ratio is checked against its view row;
     - the 5080 crude row is checked against `block3`.
2. **Figures**, all nine:
   - **D64-F16 (R3):**
     - $295 leads, $417 is the unlucky end, and $349 (two tails) is shown. $192 is labelled "while searching only, a floor".
     - 2^12 shows its floor only, $3,069.
     - References: "$399.42 left of this programme's cap" and "a fresh $500 cap".
     - The why follows R3. The caption says the main run stopped by design at 1,537 matches, 809 of 1,024 groups.
     - Ticks $100–$5,000, including $500.
   - **D64-F15:** gains $90 / $181 / $295; "stopped here by design"; sd written out; the main run's stop in the why and caption.
   - **D64-F14 (R6):** now a Vast ÷ Salad ratio view: 1.89, 1.59, 1.30 and 1.01 (level with Salad's tail doubled), with a "same price" line.
   - **D64-F10 (R8):** per machine ÷ the one-machine run for all six fleets; callout 0.91; slope in the caption; ticks 1–128.
   - **D64-F11:** "Machines alive"; the why per R8 (no "300 / shard").
   - **D64-F8:**
     - whiskers span the two runs;
     - group headers carry each card's Vast ÷ Salad ratio;
     - the "about twice" callout is gone;
     - the why reads "at 95%".
   - **D64-F6:**
     - 5080 in the accent colour, 3090 in the dark neutral, no highlight, x from 2^17.5;
     - three callouts, including the 5080's crude interval and "includes no change" on the 3090's 0.81.
   - **D64-F5:** both D=52 and D=64 highlighted; callout per controller note 3.
   - **D64-F1:** headline "from minute 16 to 104"; zone "before minute 16".
   - **Every source line** names the measurement in words; no fact ids remain.
3. **Text** (`50-d64.md`): R3, R4, R5 (reconciliation paragraph), R6, R7, R8, R11, rigor m9/m12/m16 and conclusions B2/B3/m6.
   - Every place that prices "a complete D=64 solve (all 1,024 groups)" says the main run happened and stopped by design at 1,537 matches and 809 of 1,024 groups. This covers the opening, `d64-projection` and the Conclusion.
   - Cost-basis definitions are renamed.
   - Table headers follow the glossary.
   - "block 5" is kept only as a key: first use, run tables, run order. 10 uses remain, against 52 before.
   - `[[fig:]]` citations added for all nine figures.

### Checks (final run)

- `python3 data/build_d64.py`: OK.
- `python3 build/build.py --theme d00`: 0 errors, 0 warnings.
- `check_numbers --section d64`: 0 of 2,678 unmatched.
- `check_numbers` overall: 0 of 9,562 unmatched.
  - The run before reported 1 of 9,466. Another editor's file was mid-edit; the rerun was clean.
  - The total keeps changing while the other editors work.
- `check.py` on a copy of d00, 1280 and 400 px × light and dark: PASS, 18 figures, 0 console errors.
  - I looked at all nine figures in all four configurations.
  - Once, while iterating, P1-F2 (Editor A's figure) failed at 400 px light with a clipped label. It passed on the final run.

### Deviations and limits

- **D64-F6 at 400 px:** the three 2^26 callouts are placed by the library and their leaders cross. At 1280 px they are clean.
  - The 5080 callout uses a forced `dx`/`dy` offset at 1280 px.
  - At 400 px the library rejects that offset and places all three itself.
- **D64-F15 at 1280 px:** the "99%" callout sits at the top-left on the 1,000 gridline, with a long leader. The `side` hint was not honoured. It is legible and does not overlap anything.
- **D64-F5:** the callout is a numbered note below the chart at both widths, because the D=64 row has no free place.
- **D64-F1:** the aux axis was left on the library's 0–200.
- **The 2^12 with-tail cost:** $4,718 is out of D64-F16 but kept in D64-T17 and the text, beside the R5 reconciliation.
- **D64-T13:** kept the old "efficiency" column, now headed "against the run's own reference", beside the new per-machine column.

## Final round (critic-fable-final N1, N2)

Status: **DONE**.

1. I added `d64.proj.stop_on_lab_meter` first ($422.52; printed as $423) and re-ran `build_d64.py`, so Editor A can cite it.
2. **N1:** D64-F10's headline, callout and caption are changed, and so are the two text places (the opening "Machines" paragraph and `d64-scaling`).
   - They name both confounds of the 0.91: K = 2^26, and 84 of 135 machines on Vast at 0.93 of Salad's speed, against a Salad reference.
   - The headline is now the 16–94 fleets' 0.97 (new fact). It is kept to 15 words, so the critic's longer headline went into the callout and caption.
   - There is no combined "adjusted" number. It would double-count the table, because the main run's Salad machines already ran at the one-machine rate.
3. **N2:** the D64-F16 why and `d64-projection` now say the stop meters the lab's accounting (one assumed Salad tail). They give $423 from the new fact, and "$417; $493 at twice the tail". The opening and the Conclusion carry the same $423.

Checks:
- `build_d64.py`: OK.
- `build.py --theme d00`: 0 errors, 0 warnings.
- `check_numbers --section d64`: 0 of 2,710 unmatched.
- `check_numbers` overall: 0 of 9,691 unmatched.
- `check.py`, 1280 and 400 px × light and dark: PASS, 18 figures, 0 console errors. I looked at D64-F10 and D64-F16 in all four configurations.
- At 400 px the D64-F10 callout becomes a numbered note under the chart.
