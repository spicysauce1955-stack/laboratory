# Figures plan: the single decision for every figure

Editor-in-chief ruling on the 45 figures, against `review/STANDARD.md`, the two reviews
(`figures-opus.md`, `figures-fable.md`) and the nine verdicts in `content/00-front.md`
(`# Conclusions and recommendations`). Conclusion numbers below are those nine (C1 to C9), not the
older numbering the two reviews use. Three editors implement this without re-deciding anything.

**Result: 18 figures survive, out of 45. All keep their old ids and there are no new ids.** Of the
27 that go, 5 are merged into a surviving figure and 22 are cut. Each cut figure's numbers are
named in a table below.

Every number that a figure draws as text must exist in a facts file. That covers the headline,
`reads`, `why`, axis titles and notes, reference and zone labels, and callouts. Fact ids are given
in backticks. `check_numbers.py` checks this. Do not print a number you computed yourself. If a
value needed for a label has no fact, leave the number out of the label.

---

## 0. Field mapping (build/README.md, "Reading aids")

| Standard item | Spec field | Rule |
|---|---|---|
| Title = the finding, at most 15 words, with its number | `headline` | The README says that "the `headline` stays the figure's title (the finding)". The headline texts below are final. |
| Short label | `title` | At most 8 words, neutral, no number. It is printed after "Figure N". |
| What it shows | `reads` | One sentence, final text below. |
| Why it matters | `why` | One sentence that names the conclusion, final text below. |
| Method | `caption` | At most one sentence, on method only. Delete every other sentence in the current captions. |
| Axis | `x` / `y`: `label`, `unit`, `scale`, `min`, `max`, `ticks`, `note` | Plain words. Use 2^x for tries. Use `ticks: "plain"` where this plan says so. |
| Reference lines | `reference`: a list of `{kind, value, label}` | Always the object form, always with a label. |
| Shaded ranges | `zones`: `{axis, from, to, label}` | Default style only. Do not use the `accent` or `warn` styles until the theme fix in section 9 (item 5) lands. |
| The point the title names | `callouts` | Use the targets given per figure. |
| Finding stands out | `highlight` and `colors` | See section 3. |
| Long row charts | `roles.group` and `collapse` | Only where stated. |

Delete every `annotations` entry in the surviving specs and use `callouts` instead.

---

## 1. Glossary: one vocabulary, used in figures, tables and text

| Say | Instead of | Meaning |
|---|---|---|
| the match law | "the law", "the model" (first use) | A try matches with probability K / 2^D. After first use, "the law" is fine. |
| the law's mean work | E[W] | The expected tries to solve every group. Always written as "× the law's mean work". |
| work | W | The tries a run actually needed to solve every group. |
| matches found ÷ matches expected | detection, observed/expected | 1 means exactly as the law predicts. |
| the run's own earlier pace | bulk rate | Avoid where possible. It appears only in tables (EN-T8, EN-T11). |
| while searching | in-task | $ per 2^40 tries, counting only the time a machine was searching. |
| machine time | all rented time | Billed $/h × the whole rental: boot, idle and dead launches. |
| machine time + one assumed tail | accounted, "rented + 1 × tail" | Machine time plus one assumed billing tail per machine. |
| the lab's accounting | accounted spend | Spend on the "machine time + one assumed tail" basis. |
| assumed billing tail | tail | Billing assumed after each delete: Salad 1,860 s (`p2.salad_tail_s`), Vast 600 s, RunPod 300 s (CMP-T1 note). |
| keys in the table (K), groups (N), keys per group (M), difficulty D | bare letters | Spell the words out at first use in each figure. |
| kernel 1 (mont32), kernel 2 (eo), kernel 3 (shoup), kernel 4 (shoup + lookup) | eo, shoup, pipe, pipe_csb_fence, "new auto" | Figure text uses the numbers only. Give the code name once, in the caption. |
| short benchmark on one box | probe | |
| loop tick | scheduled tick | One scheduled pass of the laptop's control loop. |
| minutes since the run started | "version 0", wall | |
| the phase-1 D=56 run | P1-D56 | P1-D56 is allowed as a row label. |
| D2, D4, D5 | | The phase-2 D=56 runs. |
| the pre-registered runs | E1–E4 | |
| the D=64 main run | block 5 | "block 5" is allowed only in D=64 tables. |
| chain run 1; rotate runs R1, run 3, scale | | The phase-1 D=52 runs. |
| earlier runs | "prior runs" | P1-D56, D2, D4 and D5. |
| 2^x tries, 2^x tries per second, $ per 2^40 tries | G tries/s, plain large numbers | Power-of-2 units throughout. |

---

## 2. One basis per quantity

| Quantity | The basis used | Fact ids | Forbidden in figures and conclusions |
|---|---|---|---|
| Work to solve every group, D=56 | Calibrated work ÷ the law's mean work, with its percentile under the law | `en.prior.{P1,D2,D4,D5}.w_over_ew` (1.438 / 1.005 / 1.559 / 1.530), `en.prior.*.pct` (97.34 / 58.82 / 98.84 / 98.61), `en.E{1..4}.w_over_ew`, `en.E*.pct` | Tries-searched multiples: `p1.d56.searched_over_ew` 1.489, `p2.d2/d4/d5.tries_over_EW` 0.983 / 1.601 / 1.692, and "98th percentile" for P1-D56. These appear only in P1-T9 and P2-T9, in a column headed "tries searched ÷ the law's mean work". P1-D56 is everywhere "1.44 ×, 97th percentile". Fix the phase-1 sentence "needed 1.49 E[W] of tries" to say this. |
| Work, phase-1 D=52 runs | Tries searched ÷ the law's mean work. This is the only basis, because no calibration exists. | `p1.run1.searched_over_ew` 3.15, `p1.r1/run3/scale.searched_over_ew` | Used in P1-F4 only. The axis says "tries searched". |
| Law's spread for D=56 work | The law's quantiles | `en.law.q025` 0.735, `en.law.q975` 1.448, `en.law.q95` 1.344, `en.law.q99` 1.585 | |
| Matches found ÷ expected, D=64 | The D=64 main run alone | `d64.b5.match_ratio` 1.021 (0.971–1.073), n 1,537 | The 8-run D=64 pool |
| Matches found ÷ expected, D=52 | The 26 runs pooled | `d64.all.D52.match_ratio` 1.002 (0.998–1.006), 260,761 | |
| Matches found ÷ expected, D=56 | The pre-registered test (50 or fewer groups open), plus the earlier runs | `en.det.pooled.le50` 1.016 (1.000–1.032), 15,327; earlier runs on verified tasks `p2.detect.pooled` 0.980 (0.949–1.012), 3,765; earlier runs with 3 to 50 open `en.prior.detection_3_50` 0.928 (0.802–1.068) | |
| Cost per try | Three named bases only: **while searching**, **machine time**, **machine time + one assumed tail** | D=64 main run: `d64.b5.{salad,vast,all}.usd_per_2p40_in_task` / `_all_rented` / `_all_rented_tail_k1`. Phase 2: `p2.cp.*.intask` / `.rented` / `.tail1`. Hardware: `d64.hw.*.mean.usd_per_2p40_in_task`. Campaign: `cmp.cpt.*.machine` / `.accounted` (accounted = machine time + one assumed tail; `cmp.cpt.block5.accounted` 0.1534 equals `d64.b5.all.usd_per_2p40_all_rented_tail_k1`) | Two-tail values appear in tables only. The one exception is the text of the 3090's lead "3%" (`p2.lead3090.tail2`). |
| Spend | The lab's accounting | `cmp.cost.*.runs`, total `cmp.cost.runs` $274.44, Salad tails `cmp.cost.salad_tail` $57.03 (`cmp.cost.salad_tail_share` 21%) | Ledger totals (`cmp.cost.ledgers`) |
| Speed | 2^x tries per second while searching. Changes are given as "× speed". | `p2.live.*`, `d64.k.*.rate`, `d64.scale.*` | G tries/s |
| Table-size effect | The ratio to the same card's speed at 2^22 keys, in the block-3 runs | `d64.k.5080.ratio_2p26_over_2p22.block3` 0.98, `d64.k.3090.ratio_2p26_over_2p22` 0.81 (0.75–1.07), `d64.k.3090.machines.ratio_2p26_over_le2p24` 0.89 (0.82–0.98) | |
| D=64 projection | M = 2^16 against 2^12. The interval is completion-time luck (2.5–97.5%). Price uncertainty is a separate note. | `d64.proj.M2p16.*`, `d64.proj.M2p12.*`, `d64.proj.M2p16.usd_in_task_price_ci_rel_lo/hi` (−22% / +8%) | Salad-only projections (`*_salad`) belong in tables and text only |
| Fleet scaling | Efficiency = aggregate speed ÷ (machines × one machine's speed) | `d64.scale.n*.efficiency`, `d64.scale.loglog_slope` 0.979 (0.948–1.010) | Log-log aggregate plots |
| Loop tick | The median scheduled tick | `d64.scale.n*.tick_s_p50_scheduled`, `d64.scale.tick_p50_slope` / `_intercept` / `_at135` / `_at300` | p95 in figures |
| Time | Minutes since the run started, by the laptop's receive time | | "version 0" |

---

## 3. Fixed colour roles (every theme, every figure)

| Slot | Role | Used by |
|---|---|---|
| 1 | **Salad**: blue family in every theme | Provider marks only: D64-F8, D64-F14, CMP-F4 |
| 2 | **Vast**: orange family in every theme | Same |
| 3 | **RunPod**: reserved, green family | No surviving figure uses it. Keep it in every `colorMap`. |
| 4 | **Accent**: the finding's marks in figures that do not compare providers | All other figures, through `colors` |
| 5 | **Mixed fleet (Salad and Vast)**: a mid neutral | CMP-F4 |
| 6 | **Secondary comparison marks**: a dark neutral | Non-provider figures, usually muted by `highlight` as well |
| 7 | **The law / expected, drawn as a `lines` series**: mid grey, dashed | P1-F4, D64-F15 |
| 8 | unused | |

- **Observed** in `timeseries_band` is ink (`--c-observed`, unchanged).
- **Expected / law** in `timeseries_band` is grey and dashed (`--c-expected`).
- **Band** is light grey (`--c-band`).
- **Zones** use the default style, which is light grey.
- **Projection** is drawn in the colour of its basis, as a dashed line or an open marker.
- **Muted** marks come from `highlight`; never from a hand-picked pale colour.
- A provider colour is never used for anything but that provider. Each spec sets `colors`
  explicitly, so a colour never depends on the order in which series first appear.

---

## 4. Figure list in report order (45 → 18)

For a cut figure, "Cx" is the conclusion its numbers touch. "Ctx" means method or context.

| # | Id | Part | Serves | Opus | Fable | **Ruling** | Reason, in one line | A cut figure's numbers go to |
|---|---|---|---|---|---|---|---|---|
| 1 | CMP-F1 | Front | Ctx | fix | fix (4 bars) or cut | **cut** | Both critics agree it supports no conclusion. The dates already sit in APP-T1 and the timeline paragraph. | APP-T1 (exists) |
| 2 | CMP-F2 | Front | C5 | fix | fix | **keep, fix** | It is the only picture of the unread $57.03. | |
| 3 | P1-F2 | Phase 1 | C9 | fix | fix | **keep, fix** | It proves the 5.07 s round trip. | |
| 4 | P1-F4 | Phase 1 | C9 | fix | fix | **keep, fix** | Chain mode's 3.15 against rotate mode's 0.73–1.14. | |
| 5 | P1-F3 | Phase 1 | C3 (the trigger) | fix | fix | **keep, fix** | The slow ending that started phase 3. | |
| 6 | P1-F6 | Phase 1 | C9 | fix | fix | **cut** (both said fix) | Its one number for C9, 25.9 messages per solution, fits in a table. P1-F2 and P1-F4 already carry C9. | New P1-T16 |
| 7 | P1-F5 | Phase 1 | C9 | fix | fix | **cut** (both said fix) | Projections against observed time are tabled already. No conclusion uses the projections. | P1-T8, P1-T9, P1-T10 (exist) |
| 8 | P1-F1 | Phase 1 | Ctx | cut | fix | **cut** | Latency is in no conclusion, and D=64's latency is in D64-T15. Opus is right. | New P1-T17 |
| 9 | P1-F7 | Phase 1 | Ctx | cut | cut | **cut** | Both agree. | New P1-T18 |
| 10 | P1-F8 | Phase 1 | C4 | cut | merge into CMP-F4 | **merged into CMP-F4** | Its key value, P1-D56 at $0.121, is CMP-F4's first bar. The rest goes to a table. | CMP-F4 (first row) and new P1-T18 |
| 11 | P2-F6 | Phase 2 | Ctx | cut | cut | **cut** | Both agree. | P2-T4 (exists) |
| 12 | P2-F1 | Phase 2 | C6 (method) | fix | fix | **merged into P2-F2** (both said fix) | The 3090's benchmark gain becomes P2-F2's open diamond. The full card × kernel grid is table data. | P2-F2 and new P2-T17 |
| 13 | P2-F2 | Phase 2 | C6 (method) | fix | fix | **keep, fix** | Kernel 4 really made the 3090 1.70 × faster. | |
| 14 | P2-F3 | Phase 2 | C6 (method) | fix | fix | **cut** (both said fix) | It shows a one-box lower bound. C6 rests on live costs, which P2-F4 and D64-F8 show. | P2-T7 (exists) |
| 15 | P2-F4 | Phase 2 | C6 | fix | fix | **keep, fix** | The 3090's $0.050. | |
| 16 | P2-F5 | Phase 2 | Ctx | cut | merge into D64-F9 | **cut** | D64-F9 is cut too. The spread is one sentence. | Sentence (`p2.rate.machine_cv_lo/hi`, 4–12%) and P2-T10 (exists) |
| 17 | P2-F7 | Phase 2 | C3 | cut | fix | **cut** | It is on the forbidden tries-searched basis (1.60 / 1.69). EN-F4 carries the calibrated values. | P2-T9 (exists), EN-T1, EN-F4 |
| 18 | P2-F9 | Phase 2 | C3 | cut | fix | **cut** | The same percentiles appear in EN-F4 and P2-T9. | P2-T9 (exists) |
| 19 | P2-F8 | Phase 2 | Ctx | fix | fix (low priority) | **cut** (both said fix) | It serves no conclusion. Its two readable numbers go to a table. | P2-T9: two new columns |
| 20 | P2-F10 | Phase 2 | C5 | cut | cut | **cut** | Both agree. The tail message is CMP-F2's. | P2-T15: rows D1–D5 |
| 21 | EN-F1 | Endings | C3 | merge into EN-F4 | merge into EN-F4 | **merged into EN-F4** | Both agree. | EN-F4 (law zone and quantile lines) |
| 22 | EN-F2 | Endings | C3 | fix | fix (absorbs EN-F3) | **keep, fix** | The test, 1.016 (1.000–1.032). | |
| 23 | EN-F3 | Endings | C3 | cut | merge into EN-F2 | **merged into EN-F2** | The pooled row becomes EN-F2's test row. The per-run rows are already in EN-T6. | EN-F2 and EN-T6 (exists) |
| 24 | EN-F4 | Endings | C3 | fix | fix | **keep, fix** | 1.44–1.56 against 0.77–1.06. | |
| 25 | EN-F5 | Endings | C3 (secondary) | merge with EN-F6 | fix | **cut** | C3 rests on the work multiples and the detection test. No decision rule uses the end-phase rate. | EN-T8 (exists) |
| 26 | EN-F6 | Endings | Ctx | merge with EN-F5 | cut | **cut** | The report calls it exploratory, so it carries no decision (standard item 8). | New EN-T11 |
| 27 | EN-F7 | Endings | Ctx | cut | cut | **cut** | Both agree. | The existing en-exploratory sentence |
| 28 | D64-F5 | D=64 | C2 | split | split (A + funnel B) | **keep as a new 4-row pooled figure** | Of the split, keep part A only. Fable's funnel B would repeat D64-T5. | Per-run rows stay in D64-T5 |
| 29 | D64-F1 | D=64 | C2 | fix | fix | **keep, fix** | 1.021, inside the band at all 104 minutes. | |
| 30 | D64-F2 | D=64 | C2 | fix | fix | **merged into D64-F15** (both said fix) | Its one number (809 solved against 788.6 expected) becomes the main-run point on D64-F15. | D64-F15 and D64-T7 (exists) |
| 31 | D64-F3 | D=64 | C2 | cut | cut | **cut** | Both agree. | D64-T5 (exists) |
| 32 | D64-F4 | D=64 | C2 | cut | cut | **cut** | Both agree. | D64-T5 (exists) and a sentence |
| 33 | D64-F8 | D=64 | C4, C6 | fix | fix | **keep, fix** | Salad is cheaper on every card. | |
| 34 | D64-F9 | D=64 | Ctx | fix | fix (absorbs P2-F5) | **cut** (both said fix) | C4 is about price, not speed. The plotted population also contradicts the headline's 0.93. | D64-T9 (exists) |
| 35 | D64-F14 | D=64 | C4, C5 | fix | fix | **keep, fix** | 1.89 × and 1.30 ×. | |
| 36 | D64-F6 | D=64 | C6, C1 | fix | fix | **keep, fix** | 0.98 against 0.81 at 2^26 keys. | |
| 37 | D64-F7 | D=64 | Ctx | fix | cut | **cut** | It is a null result of three rows, and D64-T12 prints them. Fable is right. | D64-T12 (exists) and a sentence |
| 38 | D64-F10 | D=64 | C7 | fix | fix | **keep, fix** | Slope 0.979. | |
| 39 | D64-F11 | D=64 | C7 | fix | fix | **keep, fix** | +0.57 s per machine. | |
| 40 | D64-F12 | D=64 | C7 (secondary) | fix | fix | **cut** (both said fix) | C7's limit is the tick, not latency. Latency is flat and tabled. | D64-T15 (exists) |
| 41 | D64-F15 | D=64 | C1 | fix | fix | **keep, refocused** | The decision between every group, 99% and 90%. | |
| 42 | D64-F16 | D=64 | C1 | fix | fix | **keep, fix** | $192–295 against $3,069–4,718. | |
| 43 | D64-F13 | D=64 | Ctx | cut | cut | **cut** | Both agree. | D64-T18 (exists) |
| 44 | CMP-F4 | Campaign | C4, C3 | fix | fix (absorbs P1-F8) | **keep, fix** | The cost per try fell 46%. | |
| 45 | CMP-F3 | Campaign | C6 (method) | cut | fix (cut down) | **cut** | Its cross-host ratios read as kernel gains. P2-F2 shows the paired gains. | New CMP-T7. CMP-F4's text gets "D5 to the main run, Salad RTX 5080: 0.99 × speed" (`cmp.rate.5080.d5_to_b5_salad`). |

**Coverage.**

| Conclusion | Figures |
|---|---|
| C1 | D64-F16, D64-F15 (and D64-F6) |
| C2 | D64-F5, D64-F1 |
| C3 | EN-F4, EN-F2 (P1-F3 is the trigger) |
| C4 | D64-F14, D64-F8, CMP-F4 |
| C5 | CMP-F2, D64-F14 |
| C6 | P2-F4, D64-F6, D64-F8 (P2-F2 is the method) |
| C7 | D64-F10, D64-F11 |
| C8 | No figure, on purpose. It is a count of zeros, carried by P2-T12 and D64-T16. |
| C9 | P1-F2, P1-F4 |

---

## 5. The 18 surviving figures

The format is the same for every figure. The `headline` is final text. Lengths: `reads` and
`why` are one sentence each, and every headline has 15 words or fewer.

### 5.1 CMP-F2 (front, `summary-spend`). Serves C5. Editor A.

- **Type and data.** `bars`, horizontal, stacked. Dataset `cmp_spend`, with
  `filter {col: phase, ne: "Watcher droplets"}`. Rows are the 4 phases, renamed through
  `labels` to the CMP-T1 row names: "1. Proof of concept", "2. Vendors, kernels, hardware",
  "3. Slow D=56 endings", "4. D=64 measurement". The stack is `component`.
- **Colours.**
  - "Machine time" uses slot 6.
  - "Assumed Salad tail" uses slot 4, the accent, because it is the finding.
  - "Assumed Vast and RunPod tails" uses slot 6, muted.
  - Set `highlight {series: ["Assumed Salad tail"]}`.
- **title.** "Spend by phase in the lab's accounting".
- **headline.** "$57.03 of the runs' $274.44 (21%) is Salad billing time that was assumed, never read"
  (`cmp.cost.salad_tail`, `cmp.cost.runs`, `cmp.cost.salad_tail_share`).
- **reads.** "Each bar is one phase's spend in the lab's accounting, split into machine time and the
  billing assumed after each machine was deleted."
- **why.** "Conclusion 5: if Salad bills no tail the campaign cost $217.53, and if it bills twice the
  assumed tail it cost $331.59, so one Salad invoice settles the true spend"
  (`cmp.cost.salad_tail_x0`, `cmp.cost.salad_tail_x2`).
- **x.** "Spend in the lab's accounting", `unit "$"`, linear, from 0.
- **y.** "Phase".
- **References.** None.
- **Zones.** None.
- **Callouts.**
  - One per row at the stack total: "$42.46 of a $100 cap" (`cmp.cost.p1.runs`, `cmp.cost.p1.cap`),
    "$67.34 of $100" (`cmp.cost.p2.runs`), "$64.07 of $91" (`cmp.cost.en.runs`, `cmp.cost.en.cap`),
    "$100.58 of $500" (`d64.cost.total_ledger`, `cmp.cost.d64.cap`).
  - One on the phase-4 Salad segment: "Salad tails, all phases: $57.03 = 21% of $274.44".
- **Value labels.** On the Salad-tail segments only.
- **Drop.** The droplet row and the old headline. The caption keeps one method line: "Tails:
  Salad 1,860 s, Vast 600 s, RunPod 300 s per machine, assumed."

### 5.2 P1-F2 (phase 1, `p1-run1`). Serves C9. Editor A.

- **Type and data.** `lines`. New dataset `p1_chain_excess`, built in `build_p1.py` from
  `p1_chain_swaps`.
  - Columns: `expected_search_s`, `series`, `excess_s`, `lo`, `hi`, `swaps`.
  - Keep only `expected_search_s <= 16`: 6 bins, 0.474 to 10.56 s.
  - Series "observed": `excess_s = interval_s − expected_search_s`, and
    `lo/hi = excess_s ∓ 1.96 · expected_search_s / sqrt(swaps)`, the 95% range of a mean of
    exponential searches.
  - Series "if search and round trip overlapped (rejected)": `excess_s = interval_s(overlap model) − expected_search_s`, with no whiskers.
  - Drop the additive-model series. It is the constant reference line below.
  - `point_label` is `swaps` on the observed series.
- **Colours.** "observed" uses slot 4. The overlap series uses slot 6, muted by
  `highlight {series: ["observed"]}`.
- **title.** "Chain mode, run 1: time added to each search".
- **headline.** "Every chain-mode solution paid a 5.07 s round trip on top of its search"
  (`p1.run1.R_fit`).
- **reads.** "Each point is the mean time between solutions minus the search time the law expects,
  for solutions grouped by expected search time, with its 95% range."
- **why.** "Conclusion 9: the round trip took 62% of chain run 1's 139.7 minutes, so chain mode
  measures the round trip, not the search" (`p1.run1.rt_share`, `p1.run1.goal_min`).
- **x.** "Expected search time per solution (s)". `scale log2`, `ticks "plain"`, min 0.25, max 16.
- **y.** "Time added beyond the expected search (s)". Linear, 0 to 14.
- **Reference.** `{kind: y, value: 5.07, label: "round trip R = 5.07 s (fit on 774 swaps)"}`
  (`p1.run1.R_fit`, `p1.run1.R_fit_n`).
- **Zone.** `{axis: x, from: 2, to: 16, label: "overlap model 34–40% below observed (136 swaps)"}`
  (`p1.run1.bins_mid_overlap_short_lo/hi`, `p1.run1.bins_mid_n`). The zone covers exactly the
  three bins behind `bins_mid_*`: 2.833, 5.611 and 10.56 s.
- **Callout.** None. The reference label carries the point.
- **Drop.** The log y axis, the algebra in the legend, and the bins above 16 s (5 and 3 swaps).
  They stay in the data table through a `table_columns` note.

### 5.3 P1-F4 (phase 1, `p1-rotate52`). Serves C9. Editor A.

- **Type and data.** `lines`, one panel. New long dataset `p1_solved_vs_work_long`, built in
  `build_p1.py` from `p1_solved_vs_work`.
  - Series "chain run 1", "rotate R1", "rotate run 3" and "rotate scale": x is `tries_over_ew`,
    y is `solved`.
  - Series "the law": run 1's `expected`, with `lo`/`hi` = `band_lo`/`band_hi`. In these units
    the law is the same curve for every N = 1,024 run.
  - **Drop P1-D56.** It is on the forbidden basis, and EN-F4 carries it.
- **Colours.**
  - "chain run 1" uses slot 4.
  - The rotate runs use slot 6.
  - "the law" uses slot 7.
  - Set `highlight {series: ["chain run 1"]}`.
- **title.** "Groups solved against tries searched, phase-1 D=52 runs".
- **headline.** "Chain mode needed 3.15 times the law's mean work; rotate mode 0.73 to 1.14"
  (`p1.run1.searched_over_ew`, `p1.scale.searched_over_ew`, `p1.run3.searched_over_ew`).
- **reads.** "Each line is one D=52 run's groups solved against the tries it searched, in units of
  the law's mean work, with the law's 95% band in grey."
- **why.** "Conclusion 9: rotate mode reached the goal 5.3 to 8.8 times sooner for 39–56% of the
  money, so every later run used it" (`p1.speedup.run1_r1`, `p1.speedup.run1_scale`,
  `p1.speedup.money_r1_share`, `p1.speedup.money_scale_share`).
- **x.** "Tries searched ÷ the law's mean work". Linear, 0 to 3.25.
- **y.** "Groups solved (of 1,024)". Linear, 0 to 1,024.
- **Reference.** `{kind: x, value: 1, label: "the law's mean work"}`.
- **Callouts.**
  - On series "chain run 1" at its last point: "chain run 1: 3.15; 1.95 of it searched under a
    value already replaced" (`p1.run1.stale_work_over_ew`).
  - On series "rotate run 3" at its last point: "rotate runs: 0.73–1.14".
- **Direct labels.** Off. The callouts name the lines and the legend covers the rest.
- **Drop.** The five panels and P1-D56.

### 5.4 P1-F3 (phase 1, `p1-d56`). Serves C3 (the trigger). Editor A.

- **Type and data.** `timeseries_band`. New dataset `p1_d56_open_t`, built in `build_p1.py` from
  the same source as `p1_d56_solved_t`.
  - `open = 1024 − solved`.
  - `expected_open = 1024 − expected`, computed at full precision from the source. The dataset's
    rounding to 0.1 breaks the tail.
  - `open_lo = 1024 − band_hi` and `open_hi = 1024 − band_lo`.
  - Values below 2^−6 are drawn at 2^−6, the axis floor. The law's open count at the end is
    0.019 groups (`p1.d56.exp_open_end`).
  - The aux panel is `machines_searching`.
- **title.** "The phase-1 D=56 run: groups still open".
- **headline.** "The phase-1 D=56 run's last three groups took 128.9 min; the law expects 59.6"
  (`p1.d56.last3_min`, `p1.d56.last3_exp_min`).
- **reads.** "The step line counts the groups still unsolved minute by minute, on a log scale,
  against the law's expected count and its 95% band."
- **why.** "Conclusion 3: this slow ending, with two more like it in D4 and D5, triggered the
  pre-registered tests that found no defect."
- **x.** "Minutes since the run started". Linear, 0 to 320.
- **y.** "Groups still open". `scale log2`, `ticks "plain"`, min 2^−6, max 1,024. Note: "log scale,
  base 2; 0 is drawn at the floor".
- **aux_axis.** `{label: "Machines searching", scale: linear}`.
- `observed_label` "Observed", `expected_label` "The law's expected count", `band_label` "The law's
  95% band".
- **Zone.** `{axis: x, from: 183.656, to: 312.573, label: "last three groups: 128.9 min; law 59.6"}`
  (`p1.d56.t1021_min`, `p1.d56.goal_min`).
- **Callouts.**
  - `{x: 183.656, text: "1,021 solved; the law expected 1,022.6", side: nw}` (`p1.d56.exp_at_1021`).
  - `{x: 312.573, text: "last group alone: 117.4 min against the law's 32.8 (P = 0.028)", side: w}`
    (`p1.d56.last_group_min`, `p1.d56.last_group_exp_min`, `p1.d56.last_group_p`).
- **Aux reference.** A cap line at 20, labelled "cap: 20 machines (19.9 alive on average)"
  (`p1.d56.cap20`, `p1.d56.alive_mean`). If the aux panel takes no reference, put this in the aux
  axis `note`.
- **Drop.** The 0 to 1,024 linear axis.

### 5.5 P2-F2 (phase 2, `p2-kernel-live`). Serves C6 (method). Editor B.

- **Type and data.** `interval_dots`. New dataset `p2_kernel_live`, built in `build_p2.py`, with
  columns `label`, `series`, `ratio`, `lo`, `hi`.
  - It has 5 rows from the live rows of `p2_kernel_gains`. Each row gets a "live" point, and four
    of them also get a "benchmark" point with no whiskers.

    | Row label | Live (in-task) | Benchmark |
    |---|---|---|
    | "RTX 3090, Salad: kernel 2 → 4 (D4 → D5)" | 1.70 (1.59–1.75) (`p2.live.salad3090_new*`) | 1.48 (`p2.kg.auto_3090_ratio`) |
    | "RTX 5080, Salad: kernel 2 → 3 (phase 1 → D2)" | 1.16 (1.08–1.26) (`p2.live.salad5080_shoup*`) | 1.16 (`p2.kg.shoup_eo_5080_ratio`) |
    | "RTX 5080, Vast: kernel 2 → 3 (phase 1 → D2)" | 1.25 (1.14–1.28) (`p2.live.vast5080_shoup*`) | 1.16 (same fact) |
    | "RTX 5080, Salad: kernel 3 → 4 (D4 → D5)" | 1.04 (1.00–1.09) (`p2.live.salad5080_pipe*`) | 1.04 (`p2.kg.pipe_5080_ratio`) |
    | "RTX 5080, Salad: same kernel, D2 → D4 (control)" | 0.99 (0.96–1.04) (`p2.live.salad5080_same*`) | none |

  - The 13 benchmark-only rows are dropped. They are in P2-T5 and in the new P2-T17.
- **Colours.** "in real runs" uses slot 4 (filled). "short benchmark on one box" uses slot 6 (open
  diamond). Set `highlight {rows: ["RTX 3090, Salad: kernel 2 → 4 (D4 → D5)"]}`.
- **title.** "Speed gained by each kernel change, live and benchmarked".
- **headline.** "In real runs kernel 4 made the Salad RTX 3090 1.70 times faster"
  (`p2.live.salad3090_new`).
- **reads.** "Each row is one card's speed while searching after a kernel change ÷ before it, with a
  95% range, beside the short one-box benchmark's prediction."
- **why.** "Conclusion 6: the 3090's cheap tries come from this real gain, which the benchmark
  under-predicted, and the control row shows that runs alone do not move speed."
- **x.** "Speed after ÷ speed before, same card and provider". Linear, 0.9 to 1.8.
- **y.** "Card, provider and kernel change".
- **Reference.** `{kind: value, value: 1, label: "no change"}`.
- **Callouts.**
  - On the 3090 row: "1.70 (1.59–1.75), 32 → 28 machines; benchmark 1.48"
    (`p2.live.salad3090_new_n_from`, `_n_to`).
  - On the control row: "control: 0.99 (0.96–1.04)".
- **Caption.** "Kernel 1 = mont32, 2 = eo, 3 = shoup, 4 = shoup + lookup (pipe, pipe_csb_fence)."

### 5.6 P2-F4 (phase 2, `p2-price`). Serves C6. Editor B.

- **Type and data.** `interval_dots`. Dataset `p2_card_price`, with
  `filter {col: basis, in: ["in-task", "rented + 1 x assumed tail"]}`.
  - Rows are the 7 configurations, relabelled in plain words, in this order (ascending cost while
    searching):

    | Row | Source label in `p2_card_price` |
    |---|---|
    | "RTX 3090, Salad, kernel 4 (D5)" | 3090 Salad, shoup+pipe_csb_fence (D5) |
    | "RTX 5090, Salad, kernel 3 (D4)" | 5090 Salad, shoup+plain (D4) |
    | "RTX 5080, Salad, kernel 4 (D5)" | 5080 Salad, shoup+pipe (D5) |
    | "RTX 5080, Salad, kernel 3 (D4)" | 5080 Salad, shoup+plain (D4) |
    | "RTX 5080, Salad, kernel 3 (D2)" | 5080 Salad, shoup+plain (D2) |
    | "RTX 3090, Salad, kernel 2 (D4)" | 3090 Salad, eo+plain (D4) |
    | "RTX 5080, Vast, kernel 3 (D2)" | 5080 Vast, shoup+plain (D2) |

  - The series are the two bases, renamed through `labels`:
    - "while searching" is filled and has whiskers.
    - "machine time + one assumed tail" is an open marker. Set its `lo`/`hi` to null in the
      derived view, so it has no whiskers.
- **Colours.** "while searching" uses slot 4 and the tail basis uses slot 6. Set
  `highlight {rows: ["RTX 3090, Salad, kernel 4 (D5)"]}`.
- **title.** "Cost per try by card, provider and kernel, phase 2".
- **headline.** "At 2^22 keys the Salad RTX 3090 gave the cheapest tries: $0.050 per 2^40"
  (`p2.cp.d5_3090_salad.intask`).
- **reads.** "Each row is one card, provider and kernel. The filled dot is the cost per 2^40 tries
  while searching, with its 95% range, and the open dot adds one assumed billing tail per machine."
- **why.** "Conclusion 6: the 3090's lead over the RTX 5080 is real while searching, but it shrinks
  once tails are paid and does not survive the larger table that D=64 needs."
- **x.** "Cost per 2^40 tries", `unit "$"`, linear, from 0.
- **y.** "Card, provider and kernel".
- **References.** None.
- **Callouts.**
  - On the 3090 kernel-4 row, value side: "$0.050 (0.049–0.051), 28 machines; $0.073 with one
    tail" (`p2.cp.d5_3090_salad.intask_lo/hi`, `.machines_rate`, `.tail1`).
  - On the same row, tail side: "lead over the RTX 5080: 20.5% with no tail, 12% with one, 3% with
    two" (`p2.lead3090.tail0/1/2`).
  - On the 3090 kernel-2 row: "$0.083 on kernel 2" (`p2.cp.d4_3090_salad.intask`).
- **Drop.** The "all rented time" and "+ 2 × tail" bars. They are in P2-T8.

### 5.7 EN-F2 (endings, `en-m1`). Serves C3. Editor B.

- **Type and data.** `interval_dots`, 7 rows in 3 groups. New dataset `en_detection_test`, built in
  `build_en.py` from `en_detection_bins` and facts.
  - Group "The pre-registered test":
    - "E1–E4, 50 or fewer groups open": 1.016 (1.000–1.032) (`en.det.pooled.le50`).
  - Group "E1–E4 by groups open":
    - "more than 200" (`en.det.pooled.gt200`)
    - "51–200" (`en.det.pooled.51-200`)
    - "11–50" (`en.det.pooled.11-50`)
    - "3–10" (`en.det.pooled.3-10`)
    - "1–2" (`en.det.pooled.1-2`)
  - Group "Earlier runs (verified tasks only)":
    - "3–50 groups open": 0.928 (0.802–1.068) (`en.prior.detection_3_50`).
- **Highlight.** `{rows: ["E1–E4, 50 or fewer groups open"]}`. Every other row is muted.
- **title.** "Matches found against expected, by groups still open".
- **headline.** "With 50 or fewer groups open, matches found met the law: 1.016 (1.000–1.032)".
- **reads.** "Each row is matches found ÷ matches the law expects, with an exact 95% range, pooled
  over the runs and grouped by how many groups were still open."
- **why.** "Conclusion 3: a defect that slowed endings would push the 50-or-fewer row below 1, and
  it sits at 1.016."
- **x.** "Matches found ÷ matches expected". Linear, 0.75 to 1.15. Note: "1 = exactly as the law
  predicts".
- **y.** "Groups still open".
- **Zone.** `{axis: value, from: 0.75, to: 1, label: "a defect: the whole interval would lie here"}`.
- **Reference.** `{kind: value, value: 1, label: "the law"}`.
- **Callouts.**
  - On the test row: "15,327 matches: 1.016 (1.000–1.032)".
  - On the earlier row: "0.928 (0.802–1.068), verified tasks only".
- **Drop.** The mismatched earlier-run bins (other than 3–50) and the per-run rows. EN-T6 keeps
  the per-run rows.

### 5.8 EN-F4 (endings, `en-m4`). Absorbs EN-F1. Serves C3. Editor B.

- **Type and data.** `interval_dots`, 8 rows in 2 groups. Dataset `en_wew`, with **no `lo`/`hi`**.
  The law's range is a zone, not each run's uncertainty.
  - The series is the `set`, in display:
    - "Earlier runs, chosen because they ended slowly" uses slot 4.
    - "Pre-registered runs" uses slot 6.
  - Group headers:
    - "Earlier runs, chosen because they ended slowly (calibrated work, 4–26% estimated)"
      (`en.prior.P1.est_share`, `en.prior.D2.est_share`).
    - "Pre-registered runs E1–E4 (work measured)".
- **Highlight.** `{rows: ["P1-D56", "D4", "D5"], label: "The three slow endings", others: "Other runs"}`.
- **title.** "Work to solve every group, eight D=56 runs".
- **headline.** "Three earlier D=56 runs needed 1.44–1.56 × the law's mean work; four new runs 0.77–1.06"
  (`en.prior.P1.w_over_ew`, `en.prior.D4.w_over_ew`, `en.E.w_over_ew_min/max`).
- **reads.** "Each dot is one run's work to solve every group ÷ the law's mean work, with its
  percentile under the law; the grey zone is the law's central 95%."
- **why.** "Conclusion 3: the earlier excess (Fisher P = 8.6 × 10^−4) does not recur in unselected
  runs (P = 0.93), so plans budget the law with its spread and drop the 1.44 × hedge"
  (`en.prior.fisher_p`, `en.verdict.fisher_p`, `en.d64.excess`).
- **x.** "Work ÷ the law's mean work". Linear, 0.6 to 1.7.
- **y.** "Run".
- **Zone.** `{axis: value, from: 0.735, to: 1.448, label: "law: central 95%"}` (`en.law.q025`, `en.law.q975`).
- **References.**
  - `{value: 1, label: "the law's mean"}`.
  - `{value: 1.344, label: "95th percentile"}` (`en.law.q95`).
  - `{value: 1.585, label: "99th percentile"}` (`en.law.q99`).
- **Callouts.** One per row at the dot, giving its percentile: "97th" (`en.prior.P1.pct`), "59th",
  "99th", "99th", "69th", "17th", "6th", "11th" (`en.prior.*.pct`, `en.E*.pct`).
- **Drop.** The per-row law whiskers and EN-F1's histogram.

### 5.9 D64-F5 (D=64, `d64-ratio`). Serves C2. Editor C.

- **Type and data.** `interval_dots`, 4 rows. New dataset `d64_law_pooled`, built in
  `build_d64.py` from facts. Run `build_en.py` and `build_p2.py` first, then read
  `data/en-facts.json` and `data/p2-facts.json` read-only.

  | Row | Value | Fact |
  |---|---|---|
  | "D=52, 26 runs pooled (260,761 matches)" | 1.002 (0.998–1.006) | `d64.all.D52.*` |
  | "D=64 main run (1,537 matches)" | 1.021 (0.971–1.073) | `d64.b5.match_ratio` |
  | "D=56 pre-registered runs, 50 or fewer groups open (15,327)" | 1.016 (1.000–1.032) | `en.det.pooled.le50` |
  | "D=56 earlier runs, verified tasks (3,765)" | 0.980 (0.949–1.012) | `p2.detect.pooled*` |

- **Highlight.** `{rows: ["D=64 main run (1,537 matches)"]}`. Value labels are on.
- **title.** "Matches found against expected, pooled by difficulty".
- **headline.** "Matches found met the law at D=64 as at D=52: 1.021 and 1.002".
- **reads.** "Each row is matches found ÷ matches the law expects, with an exact 95% range, for one
  pooled set of runs."
- **why.** "Conclusion 2: the law holds at the difficulty to be bought, so the D=64 cost projection
  can use it as it stands."
- **x.** "Matches found ÷ matches expected". Linear, 0.94 to 1.08. Note: "1 = exactly as the law
  predicts".
- **y.** "Pooled runs".
- **Reference.** `{kind: value, value: 1, label: "the law"}`.
- **Callout.** On the D=64 row: "±5% at 95%: inside the price's own −22% to +8%"
  (`d64.b5.match_ratio_half_width`, `d64.proj.M2p16.usd_in_task_price_ci_rel_lo/hi`).
- **Drop.** The 36 per-run rows, which stay in D64-T5. The text adds one sentence: all 26 D=52
  runs contain 1 (`d64.all.D52.runs_ci_contains_1`).

### 5.10 D64-F1 (D=64, `d64-time`). Serves C2. Editor C.

- **Type and data.** `timeseries_band`. New dataset `d64_b5_ratio_t`, built in `build_d64.py`
  from `d64_b5_matches_t`.
  - Keep minutes 16 to 104, the first minute with expected ≥ 100 onward.
  - `ratio = observed / expected`, `lo = band_lo / expected`, `hi = band_hi / expected`, and
    `law = 1`.
  - The aux panel is `machines_reporting`.
- `observed_label` "Matches found ÷ expected", `expected_label` "The law", `band_label` "The law's
  95% range".
- **title.** "The D=64 main run: matches found against expected".
- **headline.** "At D=64 matches stayed inside the law's 95% range all 104 minutes: 1.021"
  (`d64.b5.matches_t.frac_in_band`, `d64.b5.matches_t.minutes`).
- **reads.** "The line is the running total of matches found ÷ matches the law expects, minute by
  minute, inside the law's 95% range for that total."
- **why.** "Conclusion 2: the law held at every point of the run, not only at its end, so stopping
  when the range narrowed to ±5% lost nothing."
- **x.** "Minutes since the run started". Linear, 0 to 104.
- **y.** "Matches found ÷ expected". Linear, 0.8 to 1.2.
- **aux_axis.** `{label: "Machines reporting", scale: linear}`.
- **Callout.** `{x: 104, text: "1,537 matches, 1.021 (0.971–1.073): range ±5%, run stopped", side: w}`.
- **Drop.** The cumulative-count view.

### 5.11 D64-F8 (D=64, `d64-hardware`). Serves C4 and C6. Editor C.

- **Type and data.** `interval_dots` dumbbell. Dataset `d64_cost_card_provider`, with
  `filter {col: run, eq: "mean"}`.
  - The label is the card, as "RTX 3090", "RTX 5080", "RTX 5090" and "RTX 4090 (Vast only)"
    (`d64.hw.4090.salad.missing`).
  - The series is `provider_name`.
  - The value is `in_task`, with no whiskers.
- **Colours.** `colors {"Salad": 1, "Vast": 2}`. No highlight.
- **title.** "Cost per try while searching, by card and provider".
- **headline.** "While searching, Salad cost $0.053–0.062 per 2^40 tries on every card; Vast $0.085–0.106"
  (`d64.hw.{3090,5080,5090}.salad.mean.usd_per_2p40_in_task`, `d64.hw.{4090,5080,5090,3090}.vast.mean.usd_per_2p40_in_task`).
- **reads.** "Each pair of dots is one card's cost per 2^40 tries while searching on Salad and on
  Vast, each the mean of one D=52 and one D=64 run of three machines."
- **why.** "Conclusions 4 and 6: Salad is cheaper on every card, by more than noise, which lets two
  single runs differ by up to 1.13 ×" (`d64.noise.cost_two_run_95pct_factor`).
- **x.** "Cost per 2^40 tries while searching", `unit "$"`, linear, from 0.
- **y.** "Card".
- **Callout.** On the RTX 3090 Vast dot: "Vast: about twice Salad on the same card".
- **Drop.** The 23-row, three-estimator view and the per-run rows (D64-T9 and D64-T10 keep them).

### 5.12 D64-F14 (D=64, `d64-hardware`). Serves C4 and C5. Editor C.

- **Type and data.** `interval_dots`. There are 3 rows, one per basis, renamed through `labels`
  to "while searching", "machine time" and "machine time + one assumed tail". The series is the
  provider (Salad, Vast).
  - Values:
    - `d64.b5.salad.usd_per_2p40_in_task` / `_all_rented` / `_all_rented_tail_k1`
    - `d64.b5.vast.usd_per_2p40_in_task` / `_all_rented` / `_all_rented_tail_k1`
  - Drop the "all" series and the whiskers.
- **Colours.** `colors {"Salad": 1, "Vast": 2}`.
- **title.** "The D=64 main run: cost per try by provider and basis".
- **headline.** "Vast cost 1.89 times Salad while searching, 1.30 times once launches and tails are paid"
  (`d64.b5.vast_over_salad.intask`, `.tail`).
- **reads.** "Each row is one way of counting the cost per 2^40 tries in the D=64 main run, with
  Salad's and Vast's dots side by side."
- **why.** "Conclusions 4 and 5: Salad stays cheaper on every basis, but its lead depends on launches
  that never search and on a billing tail that has never been read."
- **x.** "Cost per 2^40 tries", `unit "$"`, linear, from 0.
- **y.** "Cost basis".
- **Callouts.**
  - On the "while searching" Vast dot: "1.89 × Salad (1.76–2.02)".
  - On the tail-row Vast dot: "1.30 × (1.13–1.49)".
  - On the "machine time" Salad dot: "only 61% of Salad rentals ever searched; Vast 92%"
    (`d64.b5.salad.launch_yield`, `d64.b5.vast.launch_yield`).
- **Drop.** The legend clipping. That is a theme item.

### 5.13 D64-F6 (D=64, `d64-nm`). Serves C6 and C1. Editor C.

- **Type and data.** `lines`. New dataset `d64_rate_ratio_k`, built in `build_d64.py` from
  `d64_rate_vs_k`.
  - Block-3 rows only, for RTX 5080 and RTX 3090 (`d64.k.{5080,3090}.K*.N1024.rate`).
  - `ratio = 2^(log2_rate − log2_rate at K=2^22 of the same card)`.
  - `lo = 2^(ci_lo − ci_hi at 2^22)` and `hi = 2^(ci_hi − ci_lo at 2^22)`. These are the "CIs'
    ends", the same method as `d64.k.3090.ratio_2p26_over_2p22`.
  - There is no whisker at 2^22, where the ratio is 1 by definition.
  - Extra unconnected series "RTX 3090 against 24 earlier machines": a single point at 2^26,
    0.89 (0.82–0.98) (`d64.k.3090.machines.ratio_2p26_over_le2p24`).
  - Drop the RTX 5090 and the large-fleet series.
- **Colours.** The RTX 3090 and its extra point use slot 4. The RTX 5080 uses slot 6. Set
  `highlight {series: ["RTX 3090", "RTX 3090 against 24 earlier machines"]}`.
- **title.** "Speed against table size, relative to 2^22 keys".
- **headline.** "At 2^26 keys the RTX 5080 kept 0.98 of its speed, the RTX 3090 0.81"
  (`d64.k.5080.ratio_2p26_over_2p22.block3`, `d64.k.3090.ratio_2p26_over_2p22`).
- **reads.** "Each line is one card's speed while searching at each table size ÷ its own speed at
  2^22 keys, measured on three machines per size."
- **why.** "Conclusions 6 and 1: 2^26 keys (2^16 per group) costs the RTX 5080 almost nothing, which
  makes the cheap D=64 plan possible, while the 3090's cost lead at 2^22 does not carry over."
- **x.** "Keys in the table (K)". `scale pow2`, min 18, max 26.
- **y.** "Speed ÷ speed at 2^22 keys". Linear, 0.7 to 1.4.
- **References.**
  - `{kind: y, value: 1, label: "no change"}`.
  - `{kind: y, value: 0.8, label: "rule: a size is usable at 0.8 × or more"}` (`d64.k.rule.threshold`).
- **Callouts.**
  - `{series: "RTX 3090", x: 26, text: "0.81 (0.75–1.07), three machines"}`.
  - `{series: "RTX 3090 against 24 earlier machines", text: "0.89 (0.82–0.98) against 24 earlier machines"}`.
  - `{series: "RTX 5080", x: 26, text: "0.98"}`.
- **Drop.** Absolute rates.

### 5.14 D64-F10 (D=64, `d64-scaling`). Serves C7. Editor C.

- **Type and data.** `lines`, with points only (`unconnected` for both series). Dataset
  `d64_scaling`: x is `machines_alive`, y is `efficiency`, and the series is `efficiency_kind`,
  renamed to:
  - "measured against one machine" (n = 1, 4, 16)
  - "estimated (no one-machine reference)" (n = 62, 94, 115)
- **Colours.** "measured" uses slot 4 (filled). "estimated" uses slot 6 (open marker).
- **title.** "Fleet speed per machine against fleet size".
- **headline.** "Fleet speed grew in proportion to machines up to 115: slope 0.979 (1 = linear)"
  (`d64.scale.loglog_slope`).
- **reads.** "Each point is a fleet's total speed ÷ (machines × one machine's speed), so 1 means the
  fleet scaled perfectly."
- **why.** "Conclusion 7: the search itself scales, so a bigger D=64 fleet is limited by the control
  loop (next figure), not by the machines."
- **x.** "Machines searching". `scale log2`, `ticks "plain"`, 1 to 128.
- **y.** "Speed per machine ÷ one machine's speed". Linear, 0.85 to 1.15.
- **Reference.** `{kind: y, value: 1, label: "linear scaling"}`.
- **Zone.** `{axis: y, from: 0.916, to: 1.092, label: "one machine's own spread (±1 sd)"}`. The ends
  are 2^∓0.127 (`d64.machine_rate.sd_pooled`). The label has no number.
- **Callouts.**
  - `{x: 115, y: 0.950, text: "115 machines: 0.95"}` (`d64.scale.n115.efficiency`).
  - `{x: 16, y: 0.967, text: "slope 0.979 (0.948–1.010) over 6 fleets", side: s}`.
- **Drop.** The log-log aggregate view.

### 5.15 D64-F11 (D=64, `d64-tick`). Serves C7. Editor C.

- **Type and data.** `lines`, with points only. Dataset `d64_tick_vs_machines`: x is
  `machines_alive` and y is `tick_p50_s`. Drop `tick_p95_s`.
- **Colours.** Slot 4.
- **title.** "Control-loop tick against machines".
- **headline.** "The control loop's tick grows 0.57 s per machine: 73 s at 115 machines"
  (`d64.scale.tick_p50_slope`, `d64.scale.n115.tick_s_p50_scheduled`).
- **reads.** "Each point is the median time one pass of the laptop's control loop took at a given
  fleet size, with the fitted straight line."
- **why.** "Conclusion 7: the tick reaches about 84 s at 135 machines and 177 s at 300, so a larger
  fleet needs the loop sharded before it grows" (`d64.scale.tick_p50_at135`,
  `d64.scale.tick_p50_at300`).
- **x.** "Machines searching". Linear, 0 to 140.
- **y.** "Loop tick, median (s)". Linear, from 0.
- **Reference.** `{kind: slope, slope: 0.567, through: [0, 7.18], label: "fit: 7.2 s + 0.57 s per machine (R² 0.997)"}`
  (`d64.scale.tick_p50_intercept`, `d64.scale.tick_p50_r2`). The README puts the slope in display
  space, which equals data units on linear axes. Check that the drawn line passes 73.4 s at 115
  machines.
- **Zone.** `{axis: x, from: 115, to: 140, label: "beyond the largest fleet measured"}`.
- **Callouts.**
  - `{x: 115, y: 73.4, text: "73 s at 115 machines (measured)"}`.
  - `{x: 135, y: 83.8, text: "84 s at 135 cards: projected, untested"}`.
- **No 30 s line.** The 30 s period is a phase-1 setting (`p1.cfg.tick_s`), there is no phase-4
  fact for it, and the tick ran past it without limiting any run.

### 5.16 D64-F15 (D=64, `d64-projection`). Absorbs D64-F2. Serves C1. Editor C.

- **Type and data.** `lines`. New dataset `d64_proj_norm`, built in `build_d64.py` from
  `d64_projection_curves`.
  - `x = 2^(log2_tries − 50.909)`, using `d64.proj.M2p16.tries_all_solved`.
  - `y = 1024 × frac_solved_M2p16`.
  - Series "the law: groups solved, expected".
  - Extra unconnected series "the D=64 main run": one point at `x = 2^(d64.proj.block5_log2_tries_over_M16_all_solved)`,
    `y = 809` (`d64.b5.solved_observed`).
  - Drop the M = 2^12 curve. In these units it is the same curve, and only its unit cost is
    16 × higher (`d64.proj.ratio_M16_over_M12_cost`). Say so in the caption.
- **Colours.** The law curve uses slot 7. The main-run point uses slot 4.
- **title.** "Groups solved against tries, D=64 with 2^16 keys per group".
- **headline.** "Solving 90% of the groups takes 31% of a full solve's tries; 99% takes 61%"
  (`d64.proj.M2p16.cost_frac_90pct_vs_all`, `cost_frac_99pct_vs_all`).
- **reads.** "The curve is the number of groups the law expects solved against tries spent, in units
  of the tries expected for every group; the dot is where the main run stopped."
- **why.** "Conclusion 1: the last few groups cost most of the money, so choosing every group, 99%
  or 90% is the owner's main price lever."
- **x.** "Tries ÷ the law's mean tries to solve every group". Linear, 0 to 1.25. Note: "1 = 2^50.91
  tries with 2^16 keys per group".
- **y.** "Groups solved, of 1,024". Linear, 0 to 1,024.
- **Reference.** `{kind: x, value: 1, label: "the law's mean work for every group"}`.
- **Callouts.**
  - `{x: 0.307, y: 921.6, text: "90% of groups: 31% of the tries"}`.
  - `{x: 0.613, y: 1013.8, text: "99%: 61%"}`.
  - `{series: "the D=64 main run", text: "main run stopped here: 809 solved, 788.6 expected (+1.5 sd)"}`
    (`d64.b5.solved_expected`, `d64.b5.solved_z`).
  - The two callout y values are positions only. They are never printed.
- **Drop.** The M = 2^12 curve, the log x axis and the colliding reference labels.

### 5.17 D64-F16 (D=64, `d64-projection`). Serves C1. Editor C.

- **Type and data.** `interval_dots`, 4 rows in 2 groups, in this order:
  - Group "2^16 keys per group (K = 2^26): about 6.3 h on 135 cards" (`d64.proj.M2p16.wall_hours_135`).
  - Group "2^12 keys per group (K = 2^22): about 4.2 days on 135 cards" (`d64.proj.M2p12.wall_days_135`).
  - The rows in each group are "while searching" (`usd_in_task`) and "machine time + one assumed
    tail" (`usd_rented_tail`).
  - `lo/hi` are the facts' `ci_lo/ci_hi`, which measure completion-time luck from 2.5% to 97.5%.
  - Value labels are on.
  - There are no Salad-only rows.
- **Highlight.** `{groups: ["2^16 keys per group (K = 2^26): about 6.3 h on 135 cards"]}`.
- **title.** "Projected cost to solve every D=64 group".
- **headline.** "Solving every D=64 group costs $192–295 with 2^16-key groups, $3,069–4,718 with 2^12"
  (`d64.proj.M2p16.usd_in_task`, `.usd_rented_tail`, `d64.proj.M2p12.*`).
- **reads.** "Each dot is the projected dollars to solve all 1,024 groups on one cost basis; the
  whiskers are the luck of the completion time, 2.5% to 97.5%."
- **why.** "Conclusion 1: with 2^16 keys per group the full solve fits the D=64 budget with room to
  spare, and with 2^12 it cannot."
- **x.** "Projected cost to solve every group", `unit "$"`, `scale log10`, min 100, max 10,000,
  ticks $100, $200, $500, $1,000, $2,000, $5,000, $10,000. Note: "price uncertainty −22% to +8%
  on top" (`d64.proj.M2p16.usd_in_task_price_ci_rel_lo/hi`).
- **y.** "Keys per group and cost basis".
- **Reference.** `{kind: value, value: 500, label: "$500: the D=64 programme's cap ($100.58 spent)"}`
  (`d64.cost.cap`, `d64.cost.total_ledger`).
- **Zone.** `{axis: value, from: 500, to: null, label: "over the cap"}`.
- **Callouts.**
  - `{label: "machine time + one assumed tail", group: <2^16 group>, at: hi, text: "$417 if unlucky (97.5%): budget at least this"}`
    (`d64.proj.M2p16.usd_rented_tail` ci_hi).
  - `{label: "while searching", group: <2^16 group>, text: "the main run held about 115 alive: plan on more than 6.3 h"}`
    (`d64.scale.n115.machines_alive`).
- **Never write "under the cap" for $417.** $500 − $100.58 is less than $417.

### 5.18 CMP-F4 (campaign, `cmp-cost`). Absorbs P1-F8. Serves C4 and C3. Editor A.

- **Type and data.** `bars`, horizontal. Dataset `cmp_cost_per_try`, with
  `filter {col: basis, eq: "Machine time"}`.
  - There are 9 rows in time order: P1-D56, D2, D4, D5, E1, E2, E3, E4, and "D=64 main run".
    Rename Block 5 to "D=64 main run".
  - **Add a column `vendor_mix`** in `build_cmp.py`:
    - "Salad and Vast" for:
      - P1-D56 (`p1.d56.rented_vast` 16, `p1.d56.rented_salad` 5)
      - D2 (`p2.cp.d2_5080_salad`, `p2.cp.d2_5080_vast`)
      - the D=64 main run (`d64.cost.block5.salad`, `.vast`)
    - "Salad only" for D4, D5, E1, E3 and E4 (from `p2_params_d.providers` and the E-run
      records).
    - "Vast only" for E2.
  - The series is `vendor_mix`. Value labels are on.
  - The accounted bars leave the chart and go to CMP-T3 (section 6).
- **Colours.** `colors {"Salad only": 1, "Vast only": 2, "Salad and Vast": 5}`.
- **title.** "Machine cost per try, every D=56 run and the D=64 main run".
- **headline.** "Machine cost per 2^40 tries fell 46%, $0.121 to $0.066, on Salad with kernel 4"
  (`p2.p1d5.machine_fall_pct`, `cmp.cpt.p1d56.machine`, `cmp.cpt.d5.machine`).
- **reads.** "Each bar is one run's machine time per 2^40 tries, in time order, coloured by the
  providers it rented."
- **why.** "Conclusions 4 and 3: the Salad-only runs repeat D5's $0.066–0.073 while the Vast-only
  control costs $0.194, so vendor, not the ending, sets the price of a run"
  (`cmp.cpt.e1.machine`, `cmp.cpt.e3.machine`, `cmp.cpt.e2.machine`).
- **x.** "Machine time per 2^40 tries", `unit "$"`, linear, from 0.
- **y.** "Run, in time order".
- **Callouts.**
  - On E2: "E2, Vast only: $0.194".
  - On the D=64 main run: "$0.125: $34.59 of its $57.73 on Vast" (`d64.cost.block5.vast`,
    `d64.cost.block5.ledger_delta`).
- **Text, not chart.** "D5 to the main run, Salad RTX 5080: 0.99 × speed"
  (`cmp.rate.5080.d5_to_b5_salad`). This replaces CMP-F3's only valid point.

---

## 6. Tables that receive the cut figures' numbers

All of these are built from existing datasets, so `check_numbers.py` passes on dataset cells.
"Exists" means no change except removing the figure reference.

| Table | Editor | Columns (in order) | Source |
|---|---|---|---|
| **P1-T16** "Referee verdicts per run" (new) | A | Run · Mode · D · Groups · Accepted · Stale · Already solved · Messages per accepted solution | `p1_verdicts`, `p1_params`, `p1.*.msgs_per_solution` |
| **P1-T17** "Live-path latency per run" (new) | A | Run · Machines · Up: median / 10th–90th / n · Down: median / 10th–90th / n · Worst up | `p1_latency` |
| **P1-T18** "Money per run" (new) | A | Run · Budget · Spent (the lab's accounting) · Machine time · $ per 2^40, machine time · $ per 2^40, the lab's accounting | `p1_spend`, `p1_usd_per_2p40`, for the 6 runs |
| **CMP-T3** (exists) | A | Add the column "$ per 2^40, machine time + one assumed tail" | `cmp.cpt.*.accounted` (the D=64 main run's value is also D64-T10's "all" row) |
| **CMP-T7** "Speed while searching by run, card, provider and kernel" (new) | A | Label · Phase · Card · Provider · Kernel (number) · Speed, 2^x tries/s [95%] · Machines · Method | `cmp_card_rates` |
| **P2-T17** "Benchmark speed per card and kernel" (new) | B | Card · Kernel 1 / 2 / 3 / 4: speed in 2^x tries/s [range] · Boxes | `p2_kernel_rates` |
| **P2-T9** (exists) | B | Add "Fleet speed after 10 min (2^x tries/s)" (`p2.d2/d4/d5.log2_rate_after_ramp`) and "Minutes to the law's mean work" (`p2.d*.EW_fleet_min`). Head the existing tries column "tries searched ÷ the law's mean work". | |
| **P2-T15** (exists) | B | Add sub-rows D1–D5 under the D=56 workstream | `p2_costs` |
| **EN-T11** "End-phase rate by groups open" (new) | B | Groups open · Earlier four runs: ratio, 95%, solutions · E1–E4: ratio, 95%, solutions | `en_rate_bins` |
| APP-T1, P1-T8/T9/T10, P2-T4/T7/T10, EN-T6/T8, D64-T5/T7/T9/T12/T15/T18 | — | Unchanged | |

---

## 7. References to remove (every `<!-- figure: ID -->` and `[[fig:ID]]` of the 27)

| File | Ids | Editor |
|---|---|---|
| 00-front.md | CMP-F1 | A |
| 20-phase1.md | P1-F1, P1-F5, P1-F6, P1-F7, P1-F8 | A |
| 60-campaign.md | CMP-F3 | A |
| 90-appendix.md | CMP-F1, CMP-F3, EN-F6, D64-F2, D64-F9 | **A, for all parts**, so that only one editor touches this file |
| 30-phase2.md | P2-F1, P2-F3, P2-F5, P2-F6, P2-F7, P2-F8, P2-F9, P2-F10 | B |
| 40-endings.md | EN-F1, EN-F3, EN-F5, EN-F6, EN-F7 | B |
| 50-d64.md | D64-F2, D64-F3, D64-F4, D64-F7, D64-F9, D64-F12, D64-F13 | C |

Where a sentence pointed at a cut figure, point it at the table named in section 4. Delete the
cut specs from `data/*-figures.json` by editing the generator (`data/build_<p>.py`), never the
JSON. Then run `python3 build/build.py --all`, `build/check.py` and `build/check_numbers.py`;
all three must be clean.

---

## 8. Editors' split (by build script, so no two editors edit one file)

| Editor | Owns | Figures | Tables |
|---|---|---|---|
| **A** | `build_cmp.py`, `build_p1.py`; `00-front.md`, `20-phase1.md`, `60-campaign.md`, `90-appendix.md` | CMP-F2, P1-F2, P1-F4, P1-F3, CMP-F4 (**5**) | P1-T16, P1-T17, P1-T18, a CMP-T3 column, CMP-T7. Also the fix to "1.49 E[W]" in 20-phase1. |
| **B** | `build_p2.py`, `build_en.py`; `30-phase2.md`, `40-endings.md` | P2-F2, P2-F4, EN-F2, EN-F4 (**4**) | P2-T17, P2-T9 columns, P2-T15 rows, EN-T11 |
| **C** | `build_d64.py`; `50-d64.md` | D64-F5, D64-F1, D64-F8, D64-F14, D64-F6, D64-F10, D64-F11, D64-F15, D64-F16 (**9**) | None new. D64-F5 reads the en and p2 facts files, so B's builders run first. |

---

## 9. Theme and library issues (for the theme fixer, separate from the editors)

1. **The finding must lead every figure.** In every theme, `p.c-fig-headline` (the finding) is
   the most prominent line above the chart, and `p.c-fig-title` (label + short title) is
   secondary.
   - d00 prints the headline as a grey subtitle.
   - d01 prints no title above the figure and puts the finding in the caption.
2. **d01: the running head covers figure tops.** The fixed page header hides the top of a figure
   after an anchor jump and in captures. This clips the legends of D64-F14 and the EN-F4 group
   header. Fix it with `scroll-margin-top` (or the equivalent offset) on `figure.c-figure` and
   headings, and keep y-axis titles horizontal.
3. **d09 draws every mark in one red.** That red is also d09's emphasis colour and Salad's
   slot 1. Give slots 1 and 2 the provider hue families (Salad blue, Vast orange) and move the red
   to slot 4, the accent.
4. **d07, d08 and d10 build the front-page "main points" from the Summary.** They must build them
   from `#conclusions`: each verdict sentence with its Established / Likely / Open label, and the
   CON-T1 decisions table.
   - d07 currently uses the summary findings list and the keyfigures column.
   - d08 renames Summary to "Main points".
   - d10 puts the summary in its gutter.
5. **Colour roles (section 3), all ten themes.**
   - `--c-expected` and `--c-band` currently derive from slot 1, Salad's blue. Make them neutral
     greys, dashed and light respectively.
   - The zone style `accent` tints with slot 1; map it to slot 4. `warn` must not use slot 2,
     Vast's colour.
   - Every `colorMap` gets `{"Salad": 1, "Vast": 2, "RunPod": 3, "Salad and Vast": 5}`.
   - Slot 5 is a mid neutral, slot 6 a dark neutral, and slot 7 a mid grey with a dashed pattern.
   - Provider hue families must match across all ten themes.
6. **Library, at 400 px width.** In `interval_dots`, row labels used to run into the plot, with
   reference lines crossing them. The README now gives a labelled value line its own lane above
   the first row. Check EN-F4 (three labelled lines plus a zone), P2-F4 and D64-F16 at 400 px in
   every theme. Fix any row label that still overlaps the plot in the library, not in a spec.
