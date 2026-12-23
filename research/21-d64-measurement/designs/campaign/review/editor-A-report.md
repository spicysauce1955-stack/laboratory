# Editor A report, round 2

Status: **DONE_WITH_CONCERNS**. Every check is clean. The concerns are layout limits in the chart
library, worked around through the specs and listed under Deviations.

Files changed: `data/build_p1.py`, `data/build_cmp.py` (and, by re-running them, `data/p1*.json`
and `data/cmp*.json`), `content/00-front.md`, `content/20-phase1.md`, `content/60-campaign.md` and
`content/90-appendix.md`. I touched nothing under `build/` or `themes/`.

## Figures

### CMP-F2 (front, `summary-spend`). Conclusion 5

- **Headline.** "$57.03 of the runs' $274.44 (21%) is Salad billing time that was assumed, never read"
- **Reads.** "Each bar is one phase's spend in the lab's accounting, split into machine time and the billing assumed after each machine was deleted."
- **Why.** "Conclusion 5: if Salad bills no tail the campaign cost $217.53, and if it bills twice the assumed tail it cost $331.59, so one Salad invoice settles the true spend."
- **Caption.** "Tails: Salad 1,860 s, Vast 600 s, RunPod 300 s per machine, assumed."
- **Axes.** x "Spend in the lab's accounting", $, linear, 0 to 140. y "Phase", with the rows renamed "1. Proof of concept" … "4. D=64 measurement".
- **Marks.** Horizontal stacked bars of `component`. Machine time and the Vast/RunPod tails use slot 6. The Salad tail uses slot 4 and is highlighted.
- **Callouts.** The four phase totals sit east of each bar end: "$42.46 of a $100 cap", "$67.34 of $100", "$64.07 of $91" and "$100.58 of $500" (from `d64.cost.total_ledger`). One more points at the phase-4 Salad segment: "Salad tails, all phases: $57.03 = 21% of $274.44".
- **References and zones.** None. `value_labels: false`.
- **Data view.** `cmp_spend`: 12 rows, the 4 phases × 3 components.

### CMP-F4 (campaign, `cmp-cost`). Conclusions 4 and 3. Absorbs P1-F8

- **Headline.** "Machine cost per 2^40 tries fell 46%, $0.121 to $0.066, on Salad with kernel 4"
- **Reads.** "Each bar is one run's machine time per 2^40 tries, in time order, coloured by the providers it rented."
- **Why.** "Conclusions 4 and 3: the Salad-only runs repeat D5's $0.066–0.073 while the Vast-only control costs $0.194, so vendor, not the ending, sets the price of a run."
- **Axes.** x "Machine time per 2^40 tries", $, linear, 0 to 0.25, value labels to 3 decimals. y "Run, in time order".
- **Marks.** The series is the new column `vendor_mix`: "Salad only" slot 1, "Vast only" slot 2, "Salad and Vast" slot 5. The runs fall as follows.
  - Salad and Vast: P1-D56, D2 and the D=64 main run.
  - Salad only: D4, D5, E1, E3 and E4.
  - Vast only: E2.
- **Callouts.** E2: "E2, Vast only: $0.194". D=64 main run: "$34.59 of its $57.73 on Vast". Both are pinned above their bar ends.
- **Data view.** `cmp_cost_per_try`, filtered to `basis = Machine time` (9 rows). "Block 5" is shown as "D=64 main run"; the fact keys are unchanged. The accounted values moved to a new column of CMP-T3.

### P1-F2 (phase 1, `p1-run1`). Conclusion 9

- **Headline.** "Every chain-mode solution paid a 5.07 s round trip on top of its search"
- **Reads.** "Each point is the mean time between solutions minus the search time the law expects, for solutions grouped by expected search time, with its 95% range."
- **Why.** "Conclusion 9: the round trip took 62% of chain run 1's 139.7 minutes, so chain mode measures the round trip, not the search."
- **Axes.** x "Expected search time per solution" (s), log2, plain ticks, 0.25 to 16. y "Time added beyond the expected search" (s), linear, 0 to 14.
- **Marks.** "observed" uses slot 4 and is highlighted, with whiskers ±1.96 E[X]/√n. "if search and round trip overlapped (rejected)" uses slot 6 and has no whiskers.
- **Reference.** y = 5.07: "round trip R = 5.07 s (fit on 774 swaps)".
- **Zone.** x 2 to 16: "overlap model 34–40% below observed (136 swaps)".
- **Point labels.** Swaps on the three bins under 2 s (189, 446, 139).
- **Data view.** New dataset `p1_chain_excess`: 6 bins ≤ 16 s × 2 series. Columns: `expected_search_s`, `series`, `excess_s`, `lo`, `hi`, `swaps`, `swaps_labelled`. `swaps` is shown in the data table through `table_columns`.

### P1-F4 (phase 1, `p1-rotate52`). Conclusion 9

- **Headline.** "Chain mode needed 3.15 times the law's mean work; rotate mode 0.73 to 1.14"
- **Reads.** "Each line is one D=52 run's groups solved against the tries it searched, in units of the law's mean work, with the law's 95% band in grey."
- **Why.** "Conclusion 9: rotate mode reached the goal 5.3 to 8.8 times sooner for 39–56% of the money, so every later run used it."
- **Axes.** x "Tries searched ÷ the law's mean work", 0 to 3.25. y "Groups solved (of 1,024)", 0 to 1,150.
- **Marks.** Chain run 1 uses slot 4 and is highlighted. The three rotate runs use slot 6. The law uses slot 7, with its band. Direct labels are off.
- **Reference.** x = 1: "the law's mean work".
- **Callouts.** "chain run 1: 3.15; 1.95 of it searched under a value already replaced", and "rotate runs: 0.73–1.14", the latter on rotate run 3's end.
- **Data view.** New long dataset `p1_solved_vs_work_long`: 1,006 rows; P1-D56 is dropped.

### P1-F3 (phase 1, `p1-d56`). Conclusion 3

- **Headline.** "The phase-1 D=56 run's last three groups took 128.9 min; the law expects 59.6"
- **Reads.** "The step line counts the groups still unsolved minute by minute, on a log scale, against the law's expected count and its 95% band."
- **Why.** "Conclusion 3: this slow ending, with two more like it in D4 and D5, triggered the pre-registered tests that found no defect."
- **Axes.** x "Minutes since the run started", 0 to 320. y "Groups still open", log2, plain ticks, 2^−6 to 1,024, note "log scale, base 2; 0 is drawn at the floor". The aux panel is "Machines searching; cap 20 (19.9 alive on average)".
- **Marks.** A step line (observed), the law's expected count and its 95% band; the aux panel shows machines searching. `aspect` is 0.9.
- **Zone.** 183.656 to 312.573 min: "last three groups: 128.9 min; law 59.6".
- **Callouts.** "1,021 solved; the law expected 1,022.6", and "last group alone: 117.4 min against the law's 32.8 (P = 0.028)".
- **Data view.** New dataset `p1_d56_open_t`: 314 rows. Columns: `minute`, `open`, `expected_open`, `open_lo`, `open_hi`, `machines_searching`. Values below 2^−6 are drawn at 2^−6.

### Cut through the builders

CMP-F1, CMP-F3, P1-F1, P1-F5, P1-F6, P1-F7 and P1-F8. `p1-figures.json` now holds P1-F2, P1-F4 and P1-F3; `cmp-figures.json` holds CMP-F2 and CMP-F4. The datasets behind the cut figures remain as sources for the new tables.

## New tables and columns

All are generated from the datasets, so every cell matches a dataset value.

- **P1-T16 "Referee verdicts per phase-1 live run".**
  - Columns: Run, Mode, D, Groups, Accepted, Stale, Already solved, Messages per accepted solution.
  - 11 runs, in time order, from `p1_verdicts`, `p1_params` and `p1.*.msgs_per_solution`.
  - It has a lead-in paragraph in `sec:p1-chain-rotate` that replaces P1-F6.
- **P1-T17 "Live-path latency per phase-1 live run".**
  - Columns: Run, Machines, Up median / 10th–90th / n, Down median / 10th–90th / n, Worst up.
  - 11 runs, from `p1_latency`. It replaces P1-F1.
- **P1-T18 "Money per main phase-1 run".**
  - Columns: Run, Budget, Spent (the lab's accounting), Machine time, $ per 2^40 tries on machine time, and on the lab's accounting.
  - 6 runs, from `p1_spend` and `p1_usd_per_2p40`. It replaces P1-F7 and P1-F8.
- **CMP-T7 "Speed while searching by run, card, provider and kernel".**
  - Columns: Run, Phase, Card, Provider, Kernel (1 to 4), Speed in 2^x tries/s (95% interval), Machines, Method.
  - 17 rows, from `cmp_card_rates`. The caption names the kernel code names once and warns that a step between rows is not a paired kernel gain. It replaces CMP-F3.
- **CMP-T3, new column.** "$ per 2^40 tries, machine time + one assumed tail" (`cmp.cpt.*.accounted`). The caption gives the D=64 main run's $0.125 and $0.153, as in D64-T10. The headers now use the glossary terms: "Work ÷ the law's mean work", "End-phase rate ÷ the run's earlier pace" and "$ per 2^40 tries, machine time".

## Builder data changes

- **`build_cmp.py`, `cmp_cost_per_try`.** New column `vendor_mix`, and "Block 5" is shown as "D=64 main run".
- **`build_cmp.py`, `cmp_card_rates`.**
  - The phase-1 machine counts that were blank are filled: run 1 11, run 5 11, P1-D56 Vast 15, P1-D56 Salad 5. They come from `p1.run1.machines_rented` and `facts/perf/claims.csv`.
  - Run 1's method now reads "in-task (run's tries over its machines' search time)".
  - New column `kernel_no` (mont32 1, eo 2, shoup 3, shoup with the lookup schedule 4).
- **`build_cmp.py`, `cmp_spend`.** The watcher-droplet row is removed (see deviation 3). The droplets remain as facts `cmp.cost.droplet1` and `cmp.cost.droplet2`.
- **`build_p1.py`.** New datasets `p1_chain_excess`, `p1_solved_vs_work_long` and `p1_d56_open_t`.

## Facts added

- `p1.run1.bins_mid_r_in_range` = 3: the number of mid bins (E[X] from 2 to 16 s) whose 95% range of a mean of exponential searches contains R.

No fact id was removed or renamed. No existing fact value changed; I checked this by diffing `p1-facts.json` and `cmp-facts.json` against HEAD.

## Text changes

### Basis fix (plan section 2)

Every phase-1 text now gives P1-D56's work as 1.44 × the law's mean work, the 97th percentile (`en.prior.P1.w_over_ew`, `en.prior.P1.pct`). The changes:

- `sec:p1-d56`: "1.489 E[W] … 98th percentile" is replaced.
- `sec:p1-time`: "needed 1.49 E[W] of tries" becomes "needed 1.44 × the law's mean work instead of 1 (its 97th percentile) and took 1.49 times that expectation". That 1.49 is the time ratio `p1.d56.obs_over_law`.
- `sec:p1-costs`: "1.49 E[W]" becomes "1.44 ×".
- P1-T10's work row now gives the calibrated 1.438 (97th percentile) first and the verified 1.429 as a lower bound. The searched 1.489 is left to P1-T9.
- The tries rows of P1-T8, P1-T9 and P1-T11 are headed "Tries searched ÷ the law's mean work". P1-T9's caption says it uses tries searched and points to P1-T10 for the calibrated value.

### Glossary

"E[W]" becomes "the law's mean work" in my prose and tables. The exceptions are the appendix's symbol definition and verbatim quotes of sources in APP-T4. The definition row now names the term ("E[W], the law's mean work").

### Phase-1 prose

- **Around P1-F2.** All three mid bins' 95% ranges contain R (new fact), while the overlap model lies outside them. This replaces "the remaining excess at mid-range searches is not explained by these data", which the ranges contradict.
- **Around P1-F4.** New text: chain run 1's curve lies far right of the law (0.90 × at 512 solved, where the law needs 0.086; `p1.run1.x_at_512`, `p1.law.x_for_512`).
- **Phase-1 conclusion.** It now carries the 3.15 against 0.73–1.14 tries-searched contrast that P1-F4 draws.

### Campaign

- The CMP-F4 paragraph is rewritten for the machine-time basis and the vendor colours.
- It adds "the Salad RTX 5080 kept 0.99 × its speed" from D5 to the main run (`cmp.rate.5080.d5_to_b5_salad`, citing CMP-T7).
- The card-speed finding names kernels by number with their code names.
- The campaign conclusion gains one sentence on cost per try, consistent with CMP-F4 and Conclusion 4.

### Front

One table cell changed from "× E[W]" to "× the law's mean work". The CMP-F2 sentence was already done before this session.

### Appendix D (APP-T4)

- I added two rows.
  - "P1-D56 work": the basis change above.
  - "Machines behind the phase-1 card speeds": the counts filled in `cmp_card_rates`.
- The intro sentence now reads "…the next two from the review of its conclusions, and the rows after them from the review of its figures."
- I did not merge `appendixD-B.md` or `appendixD-C.md`.

## References removed

| File | Removed or replaced |
|---|---|
| 00-front.md | CMP-F1 directive and `[[fig:CMP-F1]]`; the sentence now points to `[[sec:app-runs]]` |
| 20-phase1.md | P1-F1 directive and reference (now P1-T17); P1-F5 directive; P1-F6 directive (now P1-T16); P1-F7 directive and reference (now P1-T18); P1-F8 directive and reference (now P1-T18) |
| 60-campaign.md | CMP-F3 directive and reference (now CMP-T7); "Probe rates are not in the figure" became "…in the table" |
| 90-appendix.md | "`[[fig:CMP-F1]]` draws the same list against time" removed; `[[fig:EN-F6]]` became `[[tab:EN-T11]]` (Editor B created it); `[[fig:D64-F2]]`, `[[fig:D64-F9]]` and `[[fig:CMP-F3]]` are named in words as "three figures cut in the second review…", keeping `[[fig:D64-F8]]` |

No reference to CMP-F1, CMP-F3, P1-F1, P1-F5–F8, EN-F6, D64-F2 or D64-F9 remains in any content file.

## Deviations

1. **CMP-F2: no labels on the Salad segments.** The plan wanted value labels on the Salad segments, but the library labels only stack totals, so `value_labels` is false. The per-phase Salad tails are in the data table and CMP-T1.
2. **CMP-F2: layout.** I set the x max to 140 and pinned the four total callouts east of their bars, keeping the Salad callout at "ne". Without this, at 1280 px the Salad callout's leader struck through "$100.58 of $500".
3. **CMP-F2: droplet row removed.** The library builds a stack's legend from every row, filtered or not, so the legend listed "Watcher droplets" even though the filter left that row out. I removed the row from `cmp_spend` and dropped the filter. The droplets remain as facts.
4. **CMP-F4: D=64 callout text and layout.** The callout reads "$34.59 of its $57.73 on Vast", without the plan's "$0.125:" prefix. Any placement right of the bar made its leader strike through the bar's own "$0.125" value label, and placed above, the full text sat beside E4's label. Both callouts are pinned with `dx`/`dy`. I set the x max to 0.25 and `decimals` to 3, so value labels read $0.084 rather than $0.0839 and match the text.
5. **CMP-F4: D2's provider mix.** The plan names `p2.cp.d2_5080_salad` and `p2.cp.d2_5080_vast`, which do not exist. I used `p2.d2.rented_salad` (38) and `p2.d2.rented_vast` (18).
6. **P1-F2: point labels only on the three short bins.** A label is drawn 8 px above its point, so the long whiskers of the 81-, 37- and 18-swap bins ran through those numbers. Those counts are in the data table through `table_columns`.
7. **P1-F2: bins above 16 s.** These have 14, 5 and 3 swaps; the plan says "5 and 3". The data table shows filtered rows only, so they are named in the source line and the dataset note rather than through a `table_columns` note.
8. **P1-F2 at 400 px: reference label crossed by whiskers.** The reference label is crossed by the two longest whiskers. Its halo keeps it legible, and the library offers no free position at that width.
9. **P1-F4: y max 1,150, not 1,024.** This gives room above the plateau for the reference label and the rotate callout. At 1,024 the callout overlapped the rotate curves at 400 px.
10. **P1-F3: cap line in the aux label.** The aux panel takes no reference and does not render `aux_axis.note`, so the cap text is in the aux label.
11. **P1-F3: layout.** `aspect` 0.9 makes the plot taller at 400 px (no change at 1280). Both callouts are pinned, because unpinned placement differed between light and dark at 400 px, once below the chart and once with a leader through the other callout. At 400 px the "last group alone" callout wraps to six short lines.
12. **CMP-F4: long title.** The title is 12 words; I kept the plan's text.

## Checks

The figures were last re-run after the final builder change.

| Check | Result |
|---|---|
| `python3 -B data/build_p1.py` | datasets 12, figures 3, facts 1156, runs 24 |
| `python3 data/build_cmp.py` | ran clean; re-run last, after the other parts' facts |
| `python3 build/build.py --theme d00` | 0 errors, 0 warnings (127 sections, 18 figures, 77 tables) |
| `python3 build/check_numbers.py` | 0 of 9,133 numbers unmatched (20,324 source values) |
| `python3 build/check.py reports/d00-plain.html --widths 1280,400 --themes light,dark --shots figures` | PASS: 4 configs, 18 figures drawn, 0 console errors |

- **A transient failure.** One intermediate `check.py` run failed on D64-F5 and D64-F16 (clipped labels at 400 px). These are Editor C's figures and were being edited at the time; later runs passed.
- **Visual check.** I looked at CMP-F2, CMP-F4, P1-F2, P1-F4 and P1-F3 at 1280 and 400 px in light and dark. With the deviations above, the labels do not collide and the highlighted marks stand out.
- **Screenshots.** They are in `/tmp/claude-1000/s/351547249423/scratchpad/editor-A/r11/d00-plain/`.

## Round 2c

Status: **DONE_WITH_CONCERNS**. The concerns are the deviations below; none is a number left wrong.

### What changed

- **`00-front.md`, rewritten under FIX-RULINGS** (copy of the round-2 file:
  `/tmp/claude-1000/s/351547249423/scratchpad/editor-A/00-front.before-2c.md`).
  - "What to do next" comes first (R10). It says D=64 was run and measured: the D=64 main run,
    99.6 min on about 115 machines, 1,537 matches (1.021 × the law), 809 of 1,024 groups solved,
    stopped by design at ±5%. Only a complete D=64 solve (all 1,024 groups) is left to buy:
    $295, or $417 if unlucky, under a fresh $500 cap with a hard stop. The report recommends it
    only if the solved instance is wanted (coordinator addition, R3/R4).
  - That wording is also used in statement 1, the CON-T1 go-ahead row, Key figures and the Summary.
    "The solve" never appears alone.
  - Statements, one per ruling or critic item:
    - 1: R3 and R5; "16 times the tries".
    - 2: no "104 minute marks".
    - 3: R2. Established / Likely / Open; the basis of the 1.44 × hedge is named; no budget
      percentiles.
    - 4: R6. 1.89 is Established; 1.30 and level at twice the Salad tail are Open.
    - 5: on the runs' basis, $217.41 / $331.47, and all three providers' bills.
    - 6: R7. Slots: 2^28.76 against 2^29.34, $0.060 against $0.068, and 0.81 with its crude
      interval.
    - 7: R8. No "150"; a rung at the target size.
    - 8: m3.
    - 9: M8. 3.15 against 0.73–1.14 leads; tries are 76% of the time ratio.
  - CON-T1 gets two new rows (R9): reading Vast's and RunPod's bills, and the table-size probe. The
    99%/90% row and the Salad-only row now carry their numbers.
  - Spend is $274.44 everywhere (R1). The watcher droplet is named only beside totals.
  - CMP-T1's header is now "The lab's accounting".
- **`20-phase1.md`**
  - $42.46 for the runs and 42% of the cap; $42.58 only where the droplet is named (R1).
  - M8: rotate mode's speed-up is attributed mostly to fewer tries.
  - P1-D56 sent 1.00 messages per solution (m1).
  - "28 live runs of phases 1 and 2".
  - R11 vocabulary in the text and in the P1-T13 and P1-T15 headers.
- **`60-campaign.md`**
  - CMP-T2: "0.07 apart (unrounded)" (m13).
  - Cap shares are on the runs' basis (42/67/70/20%), and the Salad-tail scenarios are $217.41 /
    $331.47.
  - CMP-F4 paragraph: provider and card mix change together; the provider's own share comes from
    the main run's same-card 1.89 (rigor M7).
  - cmp-rates: mont32 → eo is 1.13 on Vast, 1.21 against Salad (m14).
  - CMP-T7: three-machine rows are marked "range of 3 machines" (m18); the caption names the
    in-task estimator.
  - The law's spread is left open in cmp-d56 and CMP-T5.
  - cmp-open finding and CMP-T6: no "150" and no "$192 to $295".
  - The conclusion is rewritten per critic M10, on the runs' basis.
  - No "in-task", "accounted", "bulk", "block 5" or "E[W]" outside the estimator's name.
- **`90-appendix.md`**
  - APP-T2 names the report's terms with the sources' terms in brackets: while searching, machine
    time, machine time + one assumed tail, the lab's accounting, kernels 1–4, and block 5 = the D=64
    main run.
  - The crude interval and the three-machine range are defined in the "intervals" row (rigor m12).
  - The rename sentence is now true: it says where each old word still survives (the estimator's
    name, quotations, equations and symbol definitions, run lists).
  - Old words in the APP-T3/APP-T4 rows are renamed. Values are unchanged; quoted source text is
    unchanged where the quote is the point.
  - The Salad-tail row is updated to $217.41 / $331.47.
  - **APP-T4: 13 rows of mine, plus 9 merged from Editors B and C.** Both of their reports had a
    "Round 2c" section when I merged.
    - B: the RTX 3090 lead, Vast against Salad in phase 2, the $2,830/$2,832 hedge, the law's
      spread in plans and EN-F4, and rate notation.
    - C: groups of 2^12 keys, per-machine speed at 115 machines, Vast's range in D64-F8, and the
      main run's three clocks.
    - C's RTX 3090 and threshold changes, and B's and C's "$192 to $295", are folded into my
      statement-6, fleet-size and solve-price rows.
    - The rows cite their facts. The table's intro sentence now names the fix round.
- **Figures**
  - CMP-F2 adds an "All 117 runs" bar with the Salad callout. The why gives $217.41 / $331.47.
  - CMP-F4: one message, Salad-only $0.066–0.079 against Vast-only $0.194. The why names
    conclusion 4.
  - P1-F2's zone now reads "51–87% too low", on the quantity drawn. R is a pinned callout. The
    18-solution bin's callout reads "consistent with 5.07".
  - P1-F4: the law's line has no flat connector; rotate runs are in grey, chain in colour.
  - P1-F3: 19.3 searching; a "law's mean end" line; ticks 1/8/64/512.
  - Every source line is now in words (controller note 4).
- **Facts added** (no id removed or renamed, no value changed):
  - `build_p1.py`:
    - `p1.run1.bins_mid_added_gap_lo/hi`
    - `p1.run1.bins_fit_n`
    - `p1.run1.top_bin.{swaps,added_s,added_lo_s,added_hi_s}`
    - `p1.d56.law_end3_min`
  - `build_cmp.py`:
    - `cmp.cost.salad_tail_x0_runs/x2_runs`
    - `cmp.rate.5080.mont32_to_eo_vast`
    - `cmp.cost.{p1,p2,en,d64}.runs_share_of_cap`

### Deviations

1. **CMP-F4 keeps one callout, the D=64 main run's "$34.59 of its $57.73 on Vast".** No callout
   could go on D5's "46% below P1-D56". The library's new `legal()` rule forbids a leader that
   crosses the bar's own value label, so it always fell back onto the bars. The 46% stays in the
   text. I also dropped the group role (Salad-only / Vast-only bands), because the bands made the
   remaining callout illegal too.
2. **P1-F4's legend still lists the three rotate runs separately.** The library cannot merge
   entries. They share one grey and one dash.
3. **P1-F2 has no point labels.** The plan asked for all six labels or none; the values are in the
   data table, and the 18-solution bin has a callout.
4. **P1-F3's y axis has no "0" tick.** It is log scale, and the axis note says "0 is drawn at the
   floor".
5. **CMP-F2's caption no longer names the droplets** (R1). They appear only in CMP-T1/CMP-T2 and
   in the Summary's total.
6. **CON-T1's 99% row gives $181 and 61%, not "39%".** No fact holds a saving of 39%.
7. **Key figures: "Chain mode's waste, D=52 runs".** The word "runs" was added because
   `check_numbers` read "D=52 | 3.15" as one number glued across the table cell.

### Checks (final run, after the Appendix D merge)

| Check | Result |
|---|---|
| `python3 -B data/build_p1.py` | datasets 12, figures 3, facts 1164, runs 24 |
| `python3 data/build_cmp.py` | exit 0 |
| `python3 build/build.py --theme d00` | 0 errors, 0 warnings |
| `python3 build/check_numbers.py` | 0 of 9,650 numbers unmatched (20,375 source values) |
| `check.py … --widths 1280,400 --themes light,dark --shots figures` | PASS: 4 configs, 18 figures drawn, 0 console errors |

Visual check: I looked at CMP-F2, CMP-F4, P1-F2, P1-F3 and P1-F4 at 400 and 1280 px, in light and
dark, plus the first page. No labels collide.

Screenshots: `/tmp/claude-1000/s/351547249423/scratchpad/editor-A/c5/d00-plain/` (figures) and
`/tmp/claude-1000/s/351547249423/scratchpad/editor-A/c4/d00-plain/` (pages).

## Final (critic-fable-final N2, N1; Appendix D)

Status: **DONE**.

- **N2, what the stop meters.** It is the lab's accounting, which assumes one Salad tail. Until
  Salad's bill is read, a stop at $423 on that meter keeps the invoice under $500 even at twice
  the tail, and still lets the run reach the $417 unlucky end. The value comes from the fact
  `d64.proj.stop_on_lab_meter` (422.52) and is cited beside its inputs.
  - Statement 1 now says this in full.
  - "What to do next" says it in short and points to statement 1.
  - The CON-T1 go-ahead recommendation ends: "read Salad's bill first, or set the hard stop at
    $423 on the lab's meter, which assumes one Salad tail".
  - The wording matches Editor C's D64-F16 why and the D=64 opening and conclusion.
- **N1, aligned without being quoted.** Statement 7 did not quote the 0.91; it rests on the
  log-log slope. I added one sentence so it agrees with the fixed D64-F10: fleets of 16 to 94
  machines ran at 0.97 of one machine's speed. The main run's 0.91 mixes in K = 2^26 (the RTX 5080
  kept 0.98 there) and Vast's machines (84 of 135 searching, at 0.93 of Salad's), while the
  one-machine run was on Salad. The facts are cited, including C's new `n16_to_n94`. The Summary
  does not quote the 0.91.
- **Appendix D (APP-T4):**
  - New row: the hard stop. Its "Where" covers my three places and Editor C's D=64 ones.
  - New row from C's "Final" section: speed per machine in the D=64 main run. It states why no
    adjusted value is printed.
  - The intro sentence now names the final review.

Checks:

| Check | Result |
|---|---|
| `build_p1.py` | datasets 12, figures 3, facts 1164, runs 24 |
| `build_cmp.py` | exit 0 |
| `build.py --theme d00` | 0 errors, 0 warnings |
| `check_numbers.py` | 0 of 9,720 numbers unmatched |
| `check.py` at 1280/400, light/dark | PASS: 4 configs, 18 figures, 0 console errors |

Screenshots: `/tmp/claude-1000/s/351547249423/scratchpad/editor-A/final/d00-plain/`.
Deviation: the stop is printed as $423, the fact rounded, not "about $420". `check_numbers`
would reject $420, since the fact is 422.52.
