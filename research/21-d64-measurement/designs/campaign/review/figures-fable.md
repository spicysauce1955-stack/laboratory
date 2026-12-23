# Figure review against STANDARD.md (reviewer: fable)

Judged: all 45 figures, plain theme, at 1280 px and 400 px, with their specs (`data/*-figures.json`),
the text around each `<!-- figure: ID -->` marker and the facts files. Five seconds per figure.

**Result: 0 keep as is, 31 fix, 1 split, 4 merge, 9 cut. 45 figures become 33.**

No figure passes the standard as rendered, for one structural reason that applies to all 45 and is
not repeated below:

- The bold `title` slot holds a label ("Live-path latency per phase-1 run"); the finding sits in
  the grey `headline` under it, usually 25 to 40 words and often two findings joined by a
  semicolon. Standard item 1 wants the finding, with its number, in at most 15 words, as the title.
  **Fix for every figure: put the replacement title below into `title`, delete `headline`.**
- No figure has a "What it shows" or a "Why it matters" sentence. The caption is a methods note
  (estimator, file, bootstrap). **Fix for every figure: caption = "What it shows" sentence, then
  "Why it matters" sentence, then at most one line of method.** The texts are given below.
- Number facts are cited as `fact.id`. Where an interval bound has no id of its own I cite the fact
  it belongs to, or the table that prints it.

Conventions used in the replacement axis titles: tries and rates as 2^x; seconds, minutes and
dollars as plain numbers, never as 2^x (2^7 minutes is not a tick a reader can use).

---

## Campaign figures

### CMP-F1 — Every run of the campaign (timeline)
**Verdict: fix (collapse to one bar per phase).** 117 slivers support no conclusion; the only readable fact is the dates.

Problems
- 117 bars, most a few pixels wide; phase 2 and phase 4 are columns of dashes. Nothing can be read from an individual mark.
- The y-axis has no title and no meaning inside a phase (vertical position is only a packing order).
- The x-axis title is "UTC"; ticks mix "18:00" with "22 Dec". Two unlabelled vertical lines are the midnights.
- The headline's second half ("the two watcher droplets ran beside the Salad runs") is a second message nobody needs.
- At 400 px the group headers overprint the bars and the midnight line ("Phase 1: proof of concept" runs through marks).

Replacement
- Title: "117 runs in four phases over 34 hours, 21 to 23 December"
- What it shows: "Each bar spans one phase from its first run's start to its last run's end; the number on the bar is the phase's run count."
- Why it matters: "The four phases ran in sequence, each building on the one before; phases 1 and 2 overlap by one run."
- x-axis: "Time, UTC (21 to 23 December 2026)"; ticks every 6 hours, dates under the midnight ticks.
- y-axis: none; four rows labelled "1. Live tasks proved", "2. Vendors, kernels, hardware", "3. Slow D=56 endings", "4. D=64 measurement".
- On the bars: "23 runs", "54 runs", "4 runs", "36 runs". Drop the watcher droplets (they belong in the cost table).
- Highlight: nothing; four muted bars. This is an orientation figure, keep it under 150 px tall.
- Facts: `cmp.runs.total`, `cmp.span.hours`, `cmp.runs.p1`, `cmp.runs.p2`, `cmp.runs.en`, `cmp.runs.d64`; phase start and end times as in the paragraph under `#summary-timeline`.

Chart type: a four-row Gantt. If the editor will not collapse it, cut it; the per-run list is already in the appendix.

### CMP-F2 — Accounted spend by phase and component
**Verdict: fix.** It carries conclusion 11 (a fifth of the money is an assumption) but does not show it.

Problems
- y-axis title "Accounted $": "accounted" is the lab's private word. The reader cannot tell it means "the lab's own estimate, not an invoice".
- The Salad tail, the point of the figure, is one of three equally loud colours. Machine time (blue) dominates.
- A fifth bar, "Watcher droplets", is $0.209 on a $120 axis: an invisible mark with a label.
- The caps ($100, $100, $91, $500), which the text uses for "every phase stayed inside its cap", are not on the chart.
- The x-axis says "Phase 1 … Phase 4" with no names.

Replacement
- Title: "$57 of the $274 spent, 21%, is an assumed Salad billing tail nobody measured"
- What it shows: "Each bar is one phase's cost in the lab's own accounting, split into machine time (billed price times rented time) and the billing the lab assumes after each delete; the label at the end gives the total and its share of the phase's cap."
- Why it matters: "If Salad stops billing at the delete the campaign cost $217.53, if it bills twice as long $331.59; read Salad's real billing before budgeting a long Salad run."
- x-axis: "Dollars, the lab's accounting (not invoices)".
- y-axis: none; rows "1. Live tasks proved", "2. Vendors, kernels, hardware", "3. Slow D=56 endings", "4. D=64 measurement", "All 117 runs".
- End labels: "$42.46, 43% of $100 cap", "$67.34, 67% of $100", "$64.07, 70% of $91", "$100.58, 20% of $500", "$274.44".
- Highlight: the Salad-tail segment in the accent colour; machine time and the other tails in two greys. Callout on the total row: "Salad tail $57.03, assumed 1,860 s per machine".
- Drop the watcher-droplet bar.
- Facts: `cmp.cost.runs`, `cmp.cost.machine`, `cmp.cost.tails`, `cmp.cost.salad_tail`, `cmp.cost.salad_tail_share`, `cmp.cost.salad_tail_x0`, `cmp.cost.salad_tail_x2`, `cmp.cost.p1.share_of_cap`, `cmp.cost.p2.share_of_cap`, `cmp.cost.en.share_of_cap`, `cmp.cost.d64.share_of_cap`, `p2.salad_tail_s`; per-phase totals from table CMP-T1.

Chart type: horizontal stacked bars (as it already becomes at 400 px), five rows.

### CMP-F3 — Try rate per card through the kernel versions
**Verdict: fix (cut to the RTX 5080 and RTX 3090, colour by kernel).** 17 rows, one colour, and a caption that tells the reader not to read it the way it is drawn.

Problems
- 17 rows (limit 15). The RTX 4080 group is one dot with no interval and no comparison.
- Row labels are run codes plus kernel codes ("D5, Salad, shoup + pipe_csb_fence", "Block 3, Salad, K = 2^22", "R0b"). A reader cannot tell which rows are the old kernel and which the new.
- Every dot is the same blue. The two rows the headline names (run 5 at 2^28.91, D5 at 2^29.45) are not marked.
- Ticks at 2^28.25, 2^28.75, 2^29.25: seven crowded tick labels with superscripts; at 400 px the figure is 1,240 px tall with labels stacked above the marks.
- The caption says "a step between two rows is not a paired kernel gain". Then the figure should not be the place a reader looks for the gain; it shows only that the rate went up and that phase 4 reproduced phase 2.
- Headline holds two findings.

Replacement
- Title: "The RTX 5080 ran 1.46 times faster on the final kernel than on the first"
- What it shows: "Each dot is the median tries per second of one run's machines of that card, with its 95% interval over machines where there is one; colour is the kernel generation; rows run in time order."
- Why it matters: "The D=64 programme ran at the rate phase 2 ended on (0.99 of it), so its cost projection rests on a rate measured twice."
- x-axis: "Tries per second per card, 2^x (log scale)"; ticks at 2^28, 2^28.5, 2^29, 2^29.5 only.
- y-axis: none; group headers "RTX 5080" and "RTX 3090"; row labels as "phase 1, first kernel", "phase 1, second kernel", "phase 2, third kernel", "phase 2, final kernel", "phase 4, final kernel", with vendor and run code in grey after it.
- Callouts: "2^28.91" on the run-5 row, "2^29.45, 1.46 times" on the D5 row, "0.99 of D5" on the block-5 Salad row.
- Highlight: those three rows; mute the rest. Drop the RTX 4080 row and the one-machine rows R0 and R0b.
- Facts: `p1.run5.vast_rate_log2`, `p2.rate.d5_5080_salad_log2`, `cmp.rate.5080.mont32_to_shoup_pipe`, `cmp.rate.5080.d5_to_b5_salad`, `d64.b5.salad.rate`.

Chart type: dot plot is right; it needs kernel colour and 12 rows.

### CMP-F4 — Dollars per 2^40 tries of every D=56 run and the D=64 main run
**Verdict: fix (absorbs P1-F8).** It carries conclusion 4 and half of conclusion 5 and labels neither.

Problems
- Rows are run codes (P1-D56, D2, D4, D5, E1 … Block 5). What separates them, the vendor mix and the kernel, is only in the headline.
- Two bars per run. The orange "accounted" bar is the blue one plus an assumption; it doubles the ink and hides the ordering.
- E2 is the visual event of the chart and is not labelled "Vast only".
- The fall from $0.121 to $0.066, the finding, is two unmarked bars among nine.
- Value labels absent; the reader must read $0.066 off a $0.05 grid.

Replacement
- Title: "Machine cost per 2^40 tries fell from $0.121 to $0.066; a Vast-only fleet paid $0.194"
- What it shows: "Each bar is one run's machine-time dollars divided by the tries it searched, in units of 2^40 tries; the label beside each run gives its vendor mix and kernel."
- Why it matters: "Kernel work and Salad's price nearly halved the cost of a try; the D=64 main run paid $0.125 because most of its machines were Vast's, so the next long run should be Salad first."
- x-axis: "Machine-time dollars per 2^40 tries".
- y-axis: none; rows "P1-D56 (phase 1, mostly Vast, second kernel)", "D2", "D4", "D5 (Salad only, final kernel)", "E1, E3, E4 (Salad, final kernel)", "E2 (Vast only)", "D=64 main run (mostly Vast)".
- Value label at the end of every bar. Callouts: "$0.121" (P1-D56), "$0.066" (D5), "$0.194, Vast only" (E2), "$0.125" (D=64 main run).
- Highlight: those four bars; colour Salad-only runs and Vast-heavy runs differently, grey for mixed. Drop the "accounted" series to the table (its range, $0.089 to $0.242, goes in the text as now).
- Facts: `cmp.cpt.p1d56.machine`, `cmp.cpt.d2.machine`, `cmp.cpt.d4.machine`, `cmp.cpt.d5.machine`, `cmp.cpt.e1.machine`, `cmp.cpt.e2.machine`, `cmp.cpt.e3.machine`, `cmp.cpt.e4.machine`, `cmp.cpt.block5.machine`, `cmp.cpt.d5.accounted`, `cmp.cpt.e2.accounted`.

Chart type: single-series horizontal bars, coloured by vendor mix.

---

## Phase 1

### P1-F1 — Live-path latency per phase-1 run
**Verdict: fix.** The claim is "latency does not grow from 1 to 32 machines" and the chart has no machine count anywhere.

Problems
- 22 rows (limit 15): the same 11 runs listed twice, once under "up" and once under "down", so a run's two latencies are 11 rows apart.
- "up" and "down" as group headers, undefined on the chart.
- Rows are in time order. The finding is about fleet size; no row says how many machines it had.
- The one exception the headline names (run 0, 35.4 s) is "off this scale" and unmarked.
- The 1.5 to 3.2 s range of the title is not drawn.

Replacement
- Title: "From 1 to 32 machines both live paths stayed near 2 s at the median"
- What it shows: "Each row is one run, labelled with its machine count; the filled dot is the median seconds for a worker's message to reach the referee (up), the hollow dot the median seconds for a new value to reach a worker (down); bars span the 10th to 90th percentile."
- Why it matters: "The live channel adds about 2 s each way whatever the fleet size up to 32 machines, so it does not limit rotate mode at this scale."
- x-axis: "Seconds (median; bar = 10th to 90th percentile)".
- y-axis: none; 11 rows sorted by machines alive, labelled "scale (32 machines)", "run 3 (20)", … "R0 (1)".
- Band: shade 1.5 to 3.2 s, labelled "all medians: 1.5 to 3.2 s".
- Callout on run 0 (Vast): "before the fix: worst message 35.4 s (off scale)", drawn with an arrow at the right edge; mute that row.
- Direct labels "up" and "down" beside the first row's two dots; no group headers.
- Facts: `p1.saladfix.up_med`, `p1.run3.up_med`, `p1.scale.down_med`, `p1.r0.down_med`, `p1.run0v.up_max`; machine counts from `p1.*.machines_rented` / `p1.*.alive_mean`.

Chart type: paired dot plot, 11 rows. Better still, see D64-F12: one line chart of median latency against machines from 1 to 115 would carry conclusion 1 whole; the phase-1 runs could be its left-hand points.

### P1-F2 — Chain mode, run 1: swap interval against expected search time
**Verdict: fix.** The figure that explains why chain mode was dropped reads as three near-identical lines with algebra in the legend.

Problems
- Axis titles: "Expected search time E[X] (s)" and "Interval between accepted solutions (s)". E[X] is a symbol; "swap" (title) and "accepted solution" (axis) are the same thing under two names.
- Ticks are 2^−1, 2^1, 2^3, 2^5 seconds and 2^2 … 2^7 seconds. Seconds as powers of 2 are unreadable; nobody knows 2^5 s is 32 s at a glance.
- Legend: "additive model R + E[X]", "overlap model E[max(R, X)]". R is never defined on the chart. Three series, so they should be labelled at their ends.
- The round trip of 5.07 s, the number in the headline, is not drawn. It is the floor all three curves start from (2^2.3) and nothing says so.
- The observed line jumps to 2^6.7 at the second-to-last bin and falls back. Unexplained; a reader assumes an error. The number of swaps per bin is not shown.
- The region where the two models differ (2 to 16 s) is not marked.

Replacement
- Title: "In chain mode every accepted solution cost a 5.07 s round trip besides its search"
- What it shows: "Each point is the mean time between two accepted solutions, for solutions grouped by how long their search was expected to take; the two model lines are 'round trip plus search' and 'whichever is longer'; the horizontal line is the fitted round trip."
- Why it matters: "The channel, not the fleet, set chain mode's pace: 62% of run 1 was round trips, which is why the owner replaced chain mode with rotate mode."
- x-axis: "Expected search time for the next solution, seconds (log scale)"; ticks 0.5, 2, 8, 32.
- y-axis: "Seconds between accepted solutions (mean of the bin, log scale)"; ticks 4, 8, 16, 32, 64, 128.
- Reference line: horizontal at 5.07 s, labelled "round trip: 5.07 s".
- Band: shade x from 2 to 16 s, labelled "here the 'whichever is longer' model is 34 to 40% too low".
- End labels: "observed", "round trip + search", "whichever is longer (rejected)".
- Highlight: observed in the dark colour with larger points; the rejected model in grey. Print n (swaps) under each observed point, or draw the last two bins hollow with the note "few swaps".
- Facts: `p1.run1.R_fit`, `p1.run1.R_fit_se`, `p1.run1.R_fit_n`, `p1.run1.rt_share`, `p1.run1.bins_mid_n`, `p1.run1.bins_mid_overlap_short_lo`, `p1.run1.bins_mid_overlap_short_hi`.

Chart type: keep; fix scales and labels.

### P1-F3 — P1-D56: groups solved through time against the law
**Verdict: fix (change the y-axis to groups still unsolved, log scale).** The finding is the last three groups; on a 0 to 1,024 axis they are a hairline.

Problems
- From minute 100 to minute 313 the curve is a flat line at the top of the plot. 1,021 and 1,024 differ by a third of a pixel. The 128.9 minutes the title is about are invisible.
- Observed, expected and band overprint for the whole run; the legend names three things the eye sees as one.
- The spec has an annotation "last group" at minute 312.6; it is not rendered (clipped at the right edge). Only "1,021 solved" shows, without a time.
- x-axis "Minutes since version 0": "version 0" is internal.
- "the law" in the title is undefined on the figure.
- The lower panel has no stated purpose.

Replacement
- Title: "P1-D56's last three groups took 128.9 minutes; the law expects 59.6"
- What it shows: "The step line is the number of groups still unsolved at each minute, on a log scale; the thin line and band are the count the match law expects for the tries searched so far and its 95% range; the lower strip is the number of machines searching."
- Why it matters: "The run was on pace until three groups were left, then ended at the law's 98th percentile with a steady fleet; this is the slow ending phase 3 was set up to explain."
- x-axis: "Minutes since the run started".
- y-axis: "Groups still unsolved (of 1,024), log scale"; ticks 1, 3, 10, 100, 1,000.
- Band label on the chart: "95% range under the law".
- Callouts: "3 left at 183.7 min" at the step; a bracket from 183.7 to 312.6 min: "last three groups: 128.9 min (expected 59.6)"; on the final step: "last group alone: 117.4 min (expected 32.8)".
- Highlight: the observed step from 3 to 0 in the accent colour.
- Lower strip label: "machines searching (steady at about 20)".
- Facts: `p1.d56.t1021_min`, `p1.d56.last3_min`, `p1.d56.last3_exp_min`, `p1.d56.last_group_min`, `p1.d56.last_group_exp_min`, `p1.d56.goal_min`, `p1.d56.pow_cdf`, `p1.d56.alive_mean`.

Chart type: survival-style curve on a log y-axis instead of a cumulative count. The same change is needed in P2-F7.

### P1-F4 — Groups solved against tries searched (five panels)
**Verdict: fix (five panels into one).** Four panels show a black line lying on a blue line; the fifth shows the finding.

Problems
- Five small multiples; in four of them observed and expected are indistinguishable, so 80% of the area says nothing.
- At 400 px the panels stack to more than 2,000 px.
- x-axis "Tries searched / E[W]": E[W] is a symbol; the definition is in the caption as "1.9858 × 10^−3 × 2^D".
- The number in the headline (3.15) is where run 1's line ends and it is not marked. The rotate runs' end points (0.73 to 1.49) are not marked either.
- Panel titles are run codes; nothing says which is chain mode.
- The panels' x-axes all run to 3.2 so the rotate curves occupy the left third.

Replacement
- Title: "Chain mode needed 3.15 times the expected work; the four rotate runs 0.73 to 1.49"
- What it shows: "Each line is one run: groups solved against the tries it had searched, in units of the work the law expects to solve all 1,024 groups; the grey curve and band are the law; each line ends where the run solved its last group."
- Why it matters: "In chain mode most tries were searched under a value already replaced and counted for nothing, so the same problem cost three times the work; rotate mode does not waste them."
- x-axis: "Tries searched ÷ tries the law expects for all 1,024 groups".
- y-axis: "Groups solved (of 1,024)".
- Reference: vertical line at 1, labelled "expected work".
- End labels with the end value: "chain, run 1: 3.15", "P1-D56: 1.49", "run 3: 1.14", "R1: 0.88", "scale: 0.73".
- Highlight: run 1 in the accent colour, the four rotate runs in one muted colour, the law's curve grey with its band labelled "95% range under the law".
- Facts: `p1.run1.searched_over_ew`, `p1.d56.searched_over_ew`, `p1.run3.searched_over_ew`, `p1.r1.searched_over_ew`, `p1.scale.searched_over_ew`.

Chart type: one panel, five overlaid lines. Five lines is over the four-label limit, so label run 1 and P1-D56 individually and the other three as "rotate runs" with their values.

### P1-F5 — Time to the last solution: projections, law and observed
**Verdict: fix.** Fourteen marks in one colour with four different meanings of "bar", on an axis of 2^3 to 2^9 minutes.

Problems
- x-axis ticks are 2^3 … 2^9 minutes. The reader must compute that 2^8 is 256 minutes; the headline's 313 and 210 cannot be found on it.
- The y-axis has an empty title. Rows repeat "projection before the run / law for this fleet / observed" five times.
- The bar means "overlap to additive model" in one row, "low to high estimate" in two, "5th to 95th percentile" in four, "±1.96 sd" in one. All drawn identically.
- "Observed", the dot the others are judged against, looks like every other dot.
- The finding (P1-D56 beyond its 95th percentile) is the bottom row and not marked.

Replacement
- Title: "Three runs ended within 15% of their projection; P1-D56 took 313 minutes against 210 expected"
- What it shows: "For each run the diamond is the observed minutes to the last solution, the band is the 5th to 95th percentile the law gives for the fleet that actually ran, and the hollow dot is the projection written before the run."
- Why it matters: "Projections from the law were good enough to budget D=52 runs; a D=56 run can end well past its 95th percentile, so a budget needs the law's spread, not only its mean."
- x-axis: "Minutes from the run's start to its last solution (log scale)"; ticks 15, 30, 60, 120, 240, 480.
- y-axis: none; one row per run (5 rows), all three marks on the same row.
- Labels in place: "observed" beside the first diamond, "law for this fleet, 5th to 95th percentile" beside the first band, "projection made before the run" beside the first hollow dot.
- Callout on P1-D56: "313 min observed, 210 expected".
- Highlight: observed diamonds dark; P1-D56's in the accent colour.
- Facts: `p1.d56.goal_min`, `p1.d56.exp_mean_min`, `p1.d56.exp_p05_min`, `p1.d56.exp_p95_min`, `p1.proj.r1_vs_obs`, `p1.proj.run3_vs_obs`, `p1.proj.run1_vs_obs`, `p1.proj.d56_rl20_h`.

Chart type: range plot with the observation overlaid on the same row (5 rows instead of 14).

### P1-F6 — Referee verdicts per accepted solution
**Verdict: fix.** Right chart; the reader cannot tell which rows are chain mode.

Problems
- Eleven rows in time order, mode not shown. The five long bars are chain runs and the six short ones rotate runs, and nothing on the chart says so.
- Legend words "stale" and "already solved" are defined only in the caption.
- The ideal value (one message per solution) is not drawn.
- "run 5" (2.88, cancelled at 226 solutions) and the D=40 runs sit among the full runs unexplained.
- The headline's "15,916 stale" has no mark.

Replacement
- Title: "Chain mode sent 25.9 messages per solution; rotate mode sent 1.0 to 1.2"
- What it shows: "Each bar is the number of messages the referee judged per accepted solution in one run, split into the accepted one, messages found under a value already replaced (stale), and matches on a group already solved."
- Why it matters: "Chain mode spent the channel and the fleet on messages that could not count; this is the second reason, with the round trip, for the move to rotate mode."
- x-axis: "Messages judged per accepted solution".
- y-axis: none; two group headers, "Chain mode" (run 0 Vast, run 0 RunPod, run 1, run 5, Salad fix check) and "Rotate mode" (R0, R1, run 3, R0b, P1-D56, scale).
- Reference line at 1, labelled "ideal: one message per solution".
- Legend in words: "accepted", "stale: found under a value already replaced", "late: group already solved".
- Callout on run 1: "25.9 per solution, 15,916 of them stale". Note after run 5: "cancelled at 226 solutions".
- Highlight: run 1; the rotate group needs no colour, its bars are the point by being short.
- Facts: `p1.run1.msgs_per_solution`, `p1.run1.stale`, `p1.r1.msgs_per_solution`, `p1.run3.msgs_per_solution`, `p1.scale.msgs_per_solution`, `p1.d56.msgs_per_solution`, `p1.r0b.msgs_per_solution`, `p1.speedup.msgs_ratio`.

Chart type: keep (stacked horizontal bars), grouped by mode.

### P1-F7 — Budget, accounted spend and machine time per run
**Verdict: cut (numbers to a table).** "Every run stayed inside its budget" is a yes/no per row; 18 bars do not add to it.

Problems
- Run 5's $35 budget (a cancelled run) sets the scale and is the tallest mark on the chart.
- Three series per run, of which "accounted" and "machine time" differ by cents in four of six runs.
- The one number of interest ($0.45 left of $25) is the gap between two bars of nearly equal height, unmarked.
- No decision follows from it.

Replacement: a six-row table "Run | Budget | Spent (lab's accounting) | Left", with P1-D56's row reading $25.00 / $24.55 / $0.45, and one sentence. Facts: `p1.*.budget`, `p1.*.spent`, `p1.money.d56_left`.

### P1-F8 — Cost per 2^40 tries searched (phase 1)
**Verdict: merge with CMP-F4.** Its first message (P1-D56 at $0.121) is CMP-F4's first row; its second (the assumed tail quadruples a short run's cost) belongs with CMP-F2.

Problems
- Two findings in the headline, about two different runs and two different series.
- Six runs on different cards, kernels and modes with nothing but run codes on the x-axis; the caption lists the differences in a sentence.
- The tall orange "scale" bar is an assumption (100% of that run's tries are estimated and its tail is assumed), yet it is the loudest mark.

Replacement: none as a figure. Keep `p1.d56.usd2p40_machine` as the first bar of CMP-F4. Move the tail point to the text beside CMP-F2 as one sentence: "In the 16-minute scale run the assumed Salad tail made the accounted cost 4.1 times the machine cost ($0.554 against $0.137 per 2^40 tries)." Facts: `p1.scale.tail_factor`, `p1.scale.usd2p40_accounted`, `p1.scale.usd2p40_machine`.

---

## Phase 2

### P2-F1 — Probe rate per card through the kernel versions
**Verdict: fix.** The story is the RTX 3090's dip and recovery; it is one of five equal lines.

Problems
- Five series identified only by a legend; the two the headline names are not emphasised.
- The 3090's fall at "shoup" and jump at "shoup + lookup" (the reason the lookup round exists) is unannotated.
- "Probe rate" is undefined on the chart; the reader does not know it is a short benchmark on one or a few boxes that reads 11 to 31% above a real run.
- Whiskers are min to max over boxes, drawn one-sided and offset from the points; on the 5090 they look like an error.
- x-axis "Kernel version" with code names mont32, eo, shoup, shoup + lookup; at 400 px the last tick label drops below the others.
- y ticks 2^28.5, 2^29.5, 2^30.5 crowd the axis.

Replacement
- Title: "The third kernel cost the RTX 3090 18%; the lookup round made it 48% faster"
- What it shows: "Each line is one card model: its tries per second on a short benchmark, for the four kernel generations in the order they were written; a missing point means that card was not benchmarked on that kernel."
- Why it matters: "The kernel is chosen per card: without the lookup round the cheapest card on Salad would have been left on the old kernel."
- x-axis: "Kernel generation (1 and 2: phase 1; 3 and 4: phase 2)"; tick labels "1 mont32", "2 eo", "3 shoup", "4 shoup + lookup".
- y-axis: "Tries per second on the short benchmark, 2^x (log scale)"; ticks at whole powers only.
- End labels: card names at the right end of each line (five lines: label the RTX 3090 and RTX 5080 in full, the others in grey).
- Callouts on the 3090 line: "−18%" at generation 3, "+48% over generation 2" at generation 4.
- Note on the chart: "short benchmark: reads 11 to 31% above a real run".
- Highlight: RTX 3090 in the accent colour, RTX 5080 dark, the other three grey. Drop the whiskers; the ranges are in table P2-T5.
- Facts: `p2.kg.shoup_eo_3090`, `p2.kg.auto_3090`, `p2.kr.3090_v2_log2`, `p2.kr.3090_v4_log2`, `p2.kr.5080_v2_log2`, `p2.kr.5080_v4_log2`, `p2.kg.probe_above_lo`, `p2.kg.probe_above_hi`.

Chart type: slope chart with direct labels; keep.

### P2-F2 — Kernel gains: paired probe ratios and live in-task ratios
**Verdict: fix (keep the five live rows, move the 13 benchmark rows to table P2-T5).** 18 rows; the finding is in the bottom five.

Problems
- 18 rows (limit 15). The first 13 are benchmark ratios already printed in table P2-T5.
- The bar means min to max over boxes in the top group and a bootstrap 95% interval in the bottom group.
- Row labels: "RTX 3090: new auto vs eo", "pipe vs plain (D4 to D5)". Kernel code names and run codes.
- The dashed line at 1 has no label on the chart.
- x-axis "Ratio, later over earlier": ratio of what?
- The 1.70 row, the headline's number, is the last row and unmarked. The control row (same kernel, 0.99) is not identified as a control.

Replacement
- Title: "In real runs the final kernel made the Salad RTX 3090 1.70 times faster"
- What it shows: "Each dot is the speed of a card's machines in one run divided by their speed in an earlier run on the older kernel, with its 95% interval over machines; the line at 1 means no change."
- Why it matters: "The gains measured on single boxes held in fleets, so the price-per-try ranking of phase 2 can be used to choose cards."
- x-axis: "Speed on the newer kernel ÷ speed on the older (tries per second in a run)".
- y-axis: none; five rows: "RTX 3090, Salad: generation 2 to 4", "RTX 5080, Vast: 2 to 3", "RTX 5080, Salad: 2 to 3", "RTX 5080, Salad: 3 to 4", "RTX 5080, Salad: same kernel, two runs (control)".
- Reference line: "1 = no change", labelled at the top of the line.
- Value labels at every dot: 1.70, 1.25, 1.16, 1.04, 0.99.
- Highlight: the RTX 3090 row; draw the control row hollow.
- Facts: `p2.live.salad3090_new` (+`_lo`, `_hi`), `p2.live.vast5080_shoup`, `p2.live.salad5080_shoup` (+`_lo`, `_hi`), `p2.live.salad5080_pipe`, `p2.live.salad5080_same` (+`_lo`, `_hi`).

Chart type: keep, five rows.

### P2-F3 — Machine dollars per 2^40 tries on the probe, by card and vendor
**Verdict: fix (labels only).** The clearest chart in the report; still a label for a title and a private vocabulary.

Problems
- Title words "machine dollars", "on the probe", "(eo kernel)" are internal.
- Value labels have inconsistent precision ($0.0612, $0.0750, $0.102, $0.162).
- One box per bar and no interval; the chart does not say so, and the caption's "lower bounds" warning is not on the chart.
- The split the headline describes (Salad $0.061 to $0.075, Vast $0.094 to $0.16) is carried by colour alone.

Replacement
- Title: "Benchmarked, Salad's cards cost $0.061 to $0.075 per 2^40 tries; Vast's $0.094 to $0.162"
- What it shows: "Each bar is one card model at one vendor: its hourly price divided by its speed on a short benchmark, one box each, in dollars per 2^40 tries."
- Why it matters: "The vendor's price separates cards more than the card does, so phase 2 built its fleets on Salad."
- x-axis: "Dollars of machine time per 2^40 tries (short benchmark, one box per bar)".
- y-axis: none; rows as now, sorted.
- Bracket labels: "Salad: $0.061 to $0.075" beside the top three bars, "Vast: $0.094 to $0.162" beside the rest.
- Value labels to three decimals throughout.
- Note on the chart: "a real run costs 11 to 31% more than these".
- Facts: `p2.pp.5080_salad_usd40`, `p2.pp.5090_salad_usd40`, `p2.pp.4070ti_vast_usd40`, `p2.pp.5070ti_vast_usd40`, `p2.kg.probe_above_lo`, `p2.kg.probe_above_hi`.

Chart type: keep.

### P2-F4 — Dollars per 2^40 tries by card, vendor and kernel, on four bases
**Verdict: fix (two marks per row instead of four bars).** 28 bars with error bars; the message is one row.

Problems
- Seven configurations times four cost bases. The eye cannot hold "basis" as a variable; it sees 28 bars.
- Row labels are codes: "3090 Salad, shoup+pipe_csb_fence (D5)", "5080 Salad, shoup+plain (D4)".
- The legend's four bases ("in-task", "all rented time", "rented + 1 x assumed tail", "rented + 2 x assumed tail") are defined only in the caption. Two of them are assumptions stacked on an assumption.
- The winning row is first but not marked; its three numbers from the headline are not on the chart.
- At 400 px it is seven blocks of four bars, 1,000 px tall.

Replacement
- Title: "The Salad RTX 3090 on the final kernel was the cheapest: $0.050 per 2^40 tries"
- What it shows: "Each row is one card, vendor and kernel in one run; the filled dot is its hourly price divided by its speed while searching, the hollow dot the same after paying for boot, idle time, dead launches and one assumed billing tail; bars are 95% intervals over machines."
- Why it matters: "The cheapest tries are Salad RTX 3090s, but the lead over the Salad RTX 5080 shrinks from 20.5% to 12% once the assumed tail is paid, so the choice between them waits on Salad's real billing."
- x-axis: "Dollars per 2^40 tries".
- y-axis: none; seven rows in plain words: "RTX 3090, Salad, final kernel", "RTX 5080, Salad, final kernel", "RTX 5090, Salad", "RTX 5080, Salad, third kernel (two runs)", "RTX 3090, Salad, second kernel", "RTX 5080, Vast, third kernel".
- Labels in place: "while searching" beside the first filled dot, "everything rented + one assumed tail" beside the first hollow dot.
- Value labels on the first row: "$0.050" and "$0.073".
- Highlight: first row in the accent colour. Move "all rented time" and "+ 2 × tail" to table P2-T8, where they already are.
- Facts: `p2.cp.d5_3090_salad.intask` (+`_lo`, `_hi`), `p2.cp.d5_3090_salad.tail1`, `p2.cp.d5_5080_salad.intask`, `p2.cp.d5_5080_salad.tail1`, `p2.lead3090.tail0`, `p2.lead3090.tail1`, `p2.cp.d4_3090_salad.intask`.

Chart type: dumbbell (two dots per row joined by a line), seven rows.

### P2-F5 — In-task rate of each machine in D2, D4 and D5
**Verdict: merge with D64-F9.** Same chart type, same message (machines of one card differ by about a tenth), a smaller sample.

Problems
- The message "spread is between boxes, not over time" cannot be seen: the chart has no time in it.
- Row labels are codes ("D5 3090 Salad shoup+pipe_csb_fence").
- "Coefficient of variation" in the headline; the chart shows no number for the spread.
- D64-F9 shows 403 machines to this figure's roughly 180, with the same axes.

Replacement: none. Keep one sentence in the text: "Machines of one card and vendor differed by 4 to 12%; one machine's tasks agreed to within 0.1%." Facts: `p2.rate.machine_cv_lo`, `p2.rate.machine_cv_hi`, `p2.rate.task_cv_max`.

### P2-F6 — Boot time of each machine in D1–D5
**Verdict: cut (numbers to table P2-T4).** No conclusion or decision in the report uses a boot time.

Problems
- x-axis is 2^5 … 2^11 seconds. A boot of "2^7 s" means nothing to a reader; the headline speaks in 106 to 168 s.
- Dots sit in vertical columns (boot times are read on status polls). It looks like a rendering fault and is explained only by "read on the loop's status polls".
- Machines that never became ready, the ones that cost money, are left out by construction.
- The 1,659 s outlier of the headline is unmarked.

Replacement: add "median boot, s" and "slowest boot, s" columns to table P2-T4 (they are already in the facts) and keep the sentence on dead launches. Facts: `p2.boot.d*_salad_med`, `p2.boot.d*_vast_med`, `p2.boot.d5_salad_max`, `p2.vast.d2_dead`, `p2.vast.d2_rents`.
If the editor keeps it: x-axis "Seconds from rent to ready (log scale)", ticks 30, 60, 120, 240, 480, 960, 1,800; a vertical line "boot allowance 1,200 s" (`p2.boot.allowance_s`); callout "1,659 s" on the D5 outlier.

### P2-F7 — Groups solved against the goal clock, D2, D4 and D5
**Verdict: fix (one panel, groups still unsolved on a log axis).** Same failure as P1-F3, three times.

Problems
- The headline says D4 and D5 "fell below the law in their last groups". On a 0 to 1,024 axis the last groups are the top pixel row. The three panels look identical.
- Title: "against the goal clock … with the expected count for the tries searched". 18 words, no finding.
- The band is not visible; observed and expected overprint.
- "1.60 and 1.69 times the mean tries" in the headline: on a time axis there is nowhere to see a multiple of tries.
- x-axis "Minutes since version 0".

Replacement
- Title: "D4 and D5 needed 1.60 and 1.69 times the expected work; D2 needed 0.98"
- What it shows: "Each line is one run: the number of groups still unsolved, on a log scale, against the tries searched in units of the work the law expects for all 1,024 groups; the grey curve and band are the law and its 95% range."
- Why it matters: "Two more D=56 runs ended slowly in their last few groups, the pattern of P1-D56; three slow endings in four runs is what triggered the phase-3 investigation."
- x-axis: "Tries searched ÷ tries the law expects for all 1,024 groups".
- y-axis: "Groups still unsolved (of 1,024), log scale"; ticks 1, 3, 10, 100, 1,000.
- Reference: vertical line at 1, "expected work"; band labelled "95% range under the law".
- End labels: "D2: 0.98", "D4: 1.60", "D5: 1.69".
- Highlight: D4 and D5 in the accent colour, D2 muted.
- Facts: `p2.d2.tries_over_EW`, `p2.d4.tries_over_EW`, `p2.d5.tries_over_EW`, `p2.d4.last_group_obs_min`, `p2.d4.last_group_exp_min`.

Chart type: one panel of three survival-style curves against work, not three cumulative panels against time.

### P2-F8 — Fleet try rate per minute, D2, D4 and D5
**Verdict: fix (zoom the y-axis; low priority).** Ten powers of 2 of axis for a difference of 0.6.

Problems
- The y-axis runs 2^26 to 2^36 to include the first minute's ramp. The finding (2^34.3 against 2^34.9) lives in a 6% slice of the height.
- Three line styles and a legend for three series; no end labels.
- The moment the headline describes (the optimiser swapping the old-kernel 3090s out) is not marked.
- "Fleet rate (tries/s)" is fine; "version 0" on the x-axis is not.

Replacement
- Title: "D4 ran at 2^34.32 tries per second for an hour, on old-kernel RTX 3090s"
- What it shows: "Each line is one run's whole-fleet tries per second, minute by minute, from the fifth minute on."
- Why it matters: "A slot given to a slow card is held until its task ends (about 55 minutes on an RTX 3090), so the opening mix decides the first hour's cost."
- x-axis: "Minutes since the run started".
- y-axis: "Tries per second, whole fleet, 2^x (log scale)"; range 2^34 to 2^35.25.
- End labels: "D2", "D4", "D5".
- Callouts: "D4, minutes 10 to 60: 2^34.32, 51% of the searching on RTX 3090s"; "D4, last 30 minutes: 2^34.95".
- Highlight: D4; D2 and D5 muted.
- Facts: `p2.d4.log2_rate_after_ramp`, `p2.d4.log2_rate_last30`, `p2.d4.share_3090_search_pct`, `p2.d4.task_min_3090`.

Chart type: keep. If space is short this is the first of the "fix" figures to cut.

### P2-F9 — Run time against the time simulated for each fleet
**Verdict: fix (put each run's observed dot on its own simulated range).** The comparison is split across two groups, three rows apart.

Problems
- "simulated" rows and "observed" rows are separate groups. To compare D4 observed with D4 simulated the reader matches row 2 to row 5 by eye.
- The percentiles in the headline (59th, 99th) are not on the chart.
- x-axis "Minutes" from 0; 40% of the width is empty.
- It repeats, in minutes, what EN-F4 shows in units of work for the same runs.

Replacement
- Title: "D4 and D5 finished at the 99th percentile of the time simulated for their fleets"
- What it shows: "For each run the band is the 5th to 95th percentile of the finishing time simulated for the fleet it actually had, the tick is the simulated mean and the diamond is the observed time."
- Why it matters: "The slow endings were not explained by smaller or slower fleets; the fleets were as planned and the runs still took 40 to 50 minutes longer."
- x-axis: "Minutes from the run's start to its last solution"; range 50 to 160.
- y-axis: none; three rows D2, D4, D5.
- Labels in place: "simulated, 5th to 95th percentile", "observed".
- Callouts: "59th percentile" (D2), "99th" (D4), "99th" (D5); values "150.7 min against 107.5" on D4.
- Highlight: the D4 and D5 diamonds.
- Facts: `p2.d2.sim_pct`, `p2.d4.sim_pct`, `p2.d5.sim_pct`, `p2.d4.goal_min`, `p2.d4.sim_min`, `p2.d4.sim_q05`, `p2.d4.sim_q95`, `p2.d5.goal_min`, `p2.d5.sim_min`.

Chart type: three-row range plot with the observation overlaid.

### P2-F10 — Phase-2 spend by workstream and run
**Verdict: cut (numbers to the existing cost table).** The table above it has the same nine rows; its tail message is CMP-F2's.

Problems
- Four of nine bars are under $2 on a $25 axis.
- Row labels "A probes", "B vendor checks", "C shoup round", "C lookup round" are workstream codes.
- Value labels of mixed precision ($0.882, $0.639, $14.31).
- No decision depends on which workstream spent what.

Replacement: none. One sentence stays: "D1 to D5 took $63.15 of phase 2's $67.34; $18.17 of the phase is assumed Salad tail." Facts: `p2.ws.d.accounted`, `p2.spend.accounted`, `p2.spend.tail_salad`.

---

## Phase 3: slow endings

### EN-F1 — Law of the work to solve all 1,024 groups, and where the eight runs fell
**Verdict: merge with EN-F4.** Both figures put the same eight runs on the same axis (work ÷ expected work) against the same law.

Problems
- A histogram of eight runs: y-axis "Runs" from 0 to 2, bars of height 1 and 2. Eight observations are not a distribution.
- The "Expected" step line is a fractional number of runs per bin (0.07, 0.73, 1.8 …): "1.8 runs expected" is not a quantity a reader holds.
- x-axis "W / E[W]", two undefined symbols.
- The bars do not say which runs are the four earlier ones and which the four pre-registered ones, which is the whole point of phase 3.
- The 99th percentile (1.59) named in the headline is not drawn.

Replacement: see EN-F4, which takes this figure's law curve as its background.

### EN-F4 — Work to solve every group, for the eight D=56 runs
**Verdict: fix (absorbs EN-F1).** This is the figure for conclusion 6, and its bars mislead.

Problems
- Each row has a dot and a bar, and the bar is not the dot's interval. It is the law's central 95% range, the same 0.735 to 1.448 in all eight rows. The reader sees eight identical error bars with the dot off-centre, and two dots (D4, D5) outside "their own interval".
- Axis and title: "W/E[W]".
- Group headers: "Phases 1–2: effective tries, calibrated, partly estimated" and "E1–E4: measured tries (pre-registered)". Method notes in the place where "earlier runs" and "new runs" should be. At 1280 px the first header overprints the dashed line.
- The dashed line at 1 is unlabelled. The percentiles of the headline (97th to 99th) are not on the chart.
- Nothing is highlighted; the three slow runs look like the others.

Replacement
- Title: "Three earlier runs needed 1.44 to 1.56 times the expected work; four new runs 0.77 to 1.06"
- What it shows: "The shaded curve is the law's distribution of the work needed to solve all 1,024 groups, in units of its mean, with its central 95% range and 99th percentile marked; each dot is one run, the earlier four on the upper row and the four pre-registered runs on the lower."
- Why it matters: "The slow endings did not recur on fresh keys with every try measured (combined P = 0.93 against 8.6 × 10^−4 before), so D=64 is planned at the law's mean with the law's spread, without the 1.44 × hedge."
- x-axis: "Work to solve every group ÷ work the law expects"; range 0.6 to 1.7.
- y-axis: none; two rows labelled "Earlier runs (phases 1 and 2)" and "Pre-registered runs (phase 3)".
- Reference marks, labelled on the chart: band "95% of runs under the law: 0.73 to 1.45"; line "expected = 1"; line "99th percentile: 1.59".
- Dot labels: P1 1.44, D2 1.01, D4 1.56, D5 1.53; E1 1.06, E2 0.83, E3 0.77, E4 0.81.
- Highlight: P1, D4, D5 in the accent colour; everything else muted.
- Note under the rows: "earlier runs: 4 to 26% of tries estimated; new runs: measured".
- Facts: `en.prior.P1.w_over_ew`, `en.prior.D2.w_over_ew`, `en.prior.D4.w_over_ew`, `en.prior.D5.w_over_ew`, `en.E1.w_over_ew`, `en.E2.w_over_ew`, `en.E3.w_over_ew`, `en.E4.w_over_ew`, `en.law.q025`, `en.law.q975`, `en.law.q99`, `en.prior.fisher_p`, `en.verdict.fisher_p`, `en.d64.excess`.

Chart type: a density curve with a two-row dot strip under it (a "raincloud" without the cloud of points). Not a histogram, not a forest plot.

### EN-F2 — Matches found against expected, by groups open
**Verdict: fix (absorbs EN-F3).** The deciding number of the investigation, 1.016 (1.000 to 1.032), is row six of eleven.

Problems
- The pooled "≤50" row, on which the pre-registered rule turns, sits at the bottom of the first group in the same style as the bins it pools.
- The earlier runs' "3–10" interval (0.71 to 1.48) sets the x-range, so the new runs' intervals, the evidence, are squeezed into the middle fifth.
- "Detection" in the headline; "groups open" on the y-axis; neither is plain. The dashed line at 1 is unlabelled.
- Group header "P1, D2, D4, D5, verified tasks only (fact base)".
- The figure makes two points (no shortfall now; the old logs could not tell) without separating them.

Replacement
- Title: "Late in the run the new runs found 1.016 times the expected matches: no shortfall"
- What it shows: "Each dot is matches found divided by the matches the law expects for the tries made, with its exact 95% interval, for tries made while a given number of groups was still unsolved; the upper block is the four pre-registered runs (every try counted), the lower block the earlier runs (verified tasks only)."
- Why it matters: "A worker that missed matches late in a run would have explained the slow endings; with every try counted there is no such loss, so the worker and the loop go to D=64 unchanged."
- x-axis: "Matches found ÷ matches the law expects"; range 0.75 to 1.15, intervals that leave it drawn with an arrow and their bound printed.
- y-axis: "Groups still unsolved when the tries were made".
- Reference line: "1 = the law", labelled at the top.
- First row, set apart and bold: "50 or fewer, four runs pooled: 1.016 (1.000 to 1.032), 15,327 matches". Under it, four thin rows E1 to E4 (from EN-F3: 1.017, 1.015, 1.012, 1.019).
- Then the bins for the new runs (>200, 51–200, 11–50, 3–10, 1–2), then one row for the earlier runs: "earlier runs, 3 to 50: 0.928 (0.802 to 1.068), too wide to decide".
- Highlight: the pooled row. Mute the earlier-runs row.
- Facts: `en.det.pooled.le50`, `en.det.E*.le50`, `en.det.pooled.gt200`, `en.det.pooled.51-200`, `en.det.pooled.11-50`, `en.det.pooled.3-10`, `en.det.pooled.1-2`, `en.prior.detection_3_50`; match count from the detection table's ≤50 row.

Chart type: keep (interval dots), 11 rows, reordered, with a clipped axis.

### EN-F3 — Matches found against expected with ≤ 50 groups open, per run
**Verdict: merge with EN-F2.** Five rows, four of them 1.012 to 1.019 with overlapping intervals; the table beside it prints the same numbers.

Problems
- A whole figure for "each interval contains 1".
- The axis is zoomed to 0.97 to 1.06, so intervals look wide here and narrow in EN-F2 for the same data.
- The dashed line is unlabelled; the pooled row is not distinguished.

Replacement: four thin rows under the pooled row of EN-F2 (above). Facts: `en.det.E1.le50` … `en.det.E4.le50`.

### EN-F5 — Solution rate with ≤ 50 groups open, relative to each run's bulk rate
**Verdict: fix.** Sound chart; "bulk rate" and the interval names shut the reader out.

Problems
- "Bulk rate" is never defined on the figure. x-axis "Rate relative to bulk".
- Group headers carry "(fact base; Gamma interval)" and "(pre-registered; Garwood interval)"; at 1280 px one of them overprints the reference line.
- The two pooled rows, which are the finding (0.85 and 1.26), look like the per-run rows.
- The dashed line at 1 is unlabelled.
- E4 at 1.79 stretches the axis to 2.5; the caption does not say this ending was unusually fast.

Replacement
- Title: "The earlier runs ended at 0.85 of their own pace; the new runs ended at 1.26"
- What it shows: "Each dot is the rate at which a run solved its last 50 groups divided by the rate the law predicts from that run's own earlier pace, with a 95% interval; diamonds pool four runs."
- Why it matters: "The late slowdown of the earlier runs did not recur; the new runs ended faster than their own pace, which is also unexplained, so neither is built into the D=64 plan."
- x-axis: "Rate of solving the last 50 groups ÷ rate expected from the rest of the run".
- y-axis: none; headers "Earlier runs (phases 1 and 2)" and "Pre-registered runs (phase 3)".
- Reference line: "1 = same pace as the rest of the run".
- Value labels on the diamonds: "0.85" and "1.26 (1.09 to 1.45)".
- Highlight: the two pooled diamonds, larger and dark; per-run rows muted. Callout on E4: "1.79, the fastest ending".
- Facts: `en.prior.end_ratio_pooled`, `en.end.pooled`, `en.end.pooled_gamma_lo`, `en.end.pooled_gamma_hi`, `en.E4.end_ratio`, `en.prior.end_p_pooled`.

Chart type: keep.

### EN-F6 — Solution rate relative to bulk, by groups open (exploratory)
**Verdict: cut (numbers to a table).** The section says it "carries no decision"; standard item 8 says such a figure goes.

Problems
- Exploratory, outside the sealed list, by the report's own words.
- The ">200" rows are "near 1 by construction": two of ten rows are not data.
- The "1–2" interval for E1–E4 runs from 0.7 to 3.0 and sets the axis.
- Same vocabulary problems as EN-F5.

Replacement: a five-row table "Groups still unsolved | earlier runs | new runs" with the ten ratios. Facts: `en.prior.rate_bin.*`, `en.expl.rate_bin.*`.

### EN-F7 — Groups solved through time, E1–E4
**Verdict: cut (numbers to a table).** Four panels of a black line on a blue line; nothing can be seen and the caption says "the band is not a test".

Problems
- Observed, expected and band overprint in all four panels. The finding ("91% of points inside the band, largest excursion −3.25 sd") is not visible anywhere.
- At 400 px it is four stacked panels, 1,600 px.
- Supports no decision; it sits in the exploratory section.

Replacement: a four-row table "Run | share of minutes inside the 95% band | largest excursion (sd)". Facts: `en.solved_t.frac_in_band`, `en.E*.solved_t.max_z`.

---

## Phase 4: D=64 measurement

### D64-F1 — Cumulative matches against time, block 5 (D=64)
**Verdict: fix (plot the ratio, not the cumulative count).** The headline D=64 result is drawn as a diagonal line.

Problems
- On a 0 to 1,750 axis the observed count, the expected count and the band are one thick stroke. The reader cannot see how close "inside the band" is, only that a line goes up.
- "Block 5" in the title; the summary calls it "the D=64 main run".
- The end values (1,537 against 1,505) and the ratio with its interval, 1.021 (0.971 to 1.073), are not on the chart.
- Legend "Observed / Expected / 95% band" instead of labels at the line ends.
- "Machines reporting" panel: axis to 200 for a line at about 115; no value marked.

Replacement
- Title: "At D=64 the run found 1,537 matches against 1,505 expected: ratio 1.021 (0.971 to 1.073)"
- What it shows: "The line is matches found so far divided by the matches the law expects for the tries made so far, minute by minute; the funnel is the 95% range the law allows around 1; the lower strip is the number of machines reporting."
- Why it matters: "The match law holds at D=64 to within 5% through the whole run, so the cost of solving every group follows from the law by arithmetic."
- x-axis: "Minutes since the run started".
- y-axis: "Matches found ÷ matches expected (cumulative)"; range 0.8 to 1.2, starting once at least 100 matches are expected.
- Reference line: "1 = the law". Band label: "95% range under the law".
- Callout at the right end: "1,537 found, 1,505.3 expected". Callout in the lower strip: "about 115 machines".
- Highlight: the observed line dark; funnel light grey.
- Facts: `d64.b5.matches_observed`, `d64.b5.matches_expected`, `d64.b5.match_ratio` (interval in the D64 ratio table), `d64.b5.matches_t.frac_in_band`, `d64.b5.matches_t.minutes`, `d64.b5.rescaling_p`, `d64.scale.n115.machines_alive`.

Chart type: ratio (or observed minus expected) with a funnel band. A cumulative count hides exactly the deviation the figure is about.

### D64-F2 — Solved groups against time, block 5 (D=64)
**Verdict: fix.** The one curve in the report where observed and expected visibly part, with no number on it.

Problems
- Headline of 30 words with three numbers and "pointwise band".
- The gap at the end (809 against 789) is the point; it is not labelled, nor is the band's end (762 to 815).
- The run stopped at 79% solved on purpose; the chart does not say so and a reader takes the unfinished curve for a failure.
- Legend instead of direct labels; "block 5".

Replacement
- Title: "809 of 1,024 groups solved against 789 expected: 1.5 sd high, inside chance"
- What it shows: "The step line is the number of groups with at least one match, the smooth line the number the law expects for the tries made, and the band its 95% range at each moment."
- Why it matters: "Solved groups is the only quantity that leaned away from the law; one run cannot exclude a bias of a few percent, so the projection quotes a spread and not a single cost."
- x-axis: "Minutes since the run started".
- y-axis: "Groups solved (of 1,024)".
- End labels: "observed: 809", "expected: 788.6"; band label "95% range: 762 to 815".
- Callout at the right edge: "run stopped here by design (match rate known to ±5%)".
- Highlight: observed line dark, expected line and band muted.
- Facts: `d64.b5.solved_observed`, `d64.b5.solved_expected`, `d64.b5.solved_z`, `d64.b5.solved_ratio`, `d64.b5.solved_t.frac_above_band`, `d64.b5.match_ratio_half_width`; band ends from table D64-T7.

Chart type: keep.

### D64-F3 — Cumulative matches against time, block 4 largest rung (D=52)
**Verdict: cut.** A single line: with 79,381 matches the band is thinner than the stroke.

Problems
- Nothing but a rising line is visible; the legend names a band that cannot be seen.
- Its number, 0.9993 (0.9924 to 1.0063), is one row of D64-F5.
- "Largest rung" is internal.

Replacement: none; the sentence in the text and the row in the ratio table carry it. Facts: `d64.b4.61816f.match_ratio`.

### D64-F4 — Solved groups against time, block 4 largest rung (D=52)
**Verdict: cut.** The curve saturates at minute 6 and is a flat line for the remaining 23.

Problems
- Blocky steps for five minutes, then nothing. The y-axis runs to 1,200 for a maximum of 1,024.
- The caption's justification ("shows the law at the other end of the range") is not a conclusion.

Replacement: none. One sentence: "At D=52 the largest fleet solved all 1,024 groups within its band."

### D64-F5 — Observed/expected matches for every run (forest plot)
**Verdict: split.** 36 rows; the seven loudest are the seven that say nothing; the two that carry conclusion 3 are at the bottom.

Problems
- 36 rows (limit 15), labelled with run ids ("b3-rtx5080-k22-g16384").
- Seven block-2 D=64 runs with 0 to 2 matches are drawn as full-width arrows with hollow dots. They dominate the figure and are "uninformative" by the text's own word.
- The pooled rows, the finding, are the last two rows in the same small blue dots.
- The dashed line at 1 is unlabelled.
- Headline: "within 0.6% and within 7%" gives interval half-widths in place of the ratios.
- At 400 px: 1,150 px tall, labels in 11 px type.

Replacement, figure A (new; the figure for conclusion 3, belongs in the summary)
- Title: "Matches found over matches expected: 1.002 at D=52, 1.021 at D=64, 1.016 and 0.980 at D=56"
- What it shows: "Each dot is matches found divided by the matches the law expects for the tries made, pooled over a set of runs, with its exact 95% interval; the number of matches counted is printed beside each row."
- Why it matters: "The law held wherever enough matches were counted, at three difficulties and on three vendors, so costs can be projected from it."
- x-axis: "Matches found ÷ matches the law expects"; range 0.94 to 1.08.
- y-axis: none; four rows: "D=52, 26 runs of phase 4 (260,761 matches)", "D=64 main run (1,537)", "D=56, four pre-registered runs, last 50 groups (15,327)", "D=56, four earlier runs, verified tasks (3,765)".
- Reference line: "1 = the law".
- Value labels: "1.002 (0.998 to 1.006)", "1.021 (0.971 to 1.073)", "1.016 (1.000 to 1.032)", "0.980 (0.949 to 1.012)".
- Highlight: the D=64 row.
- Facts: `d64.all.D52.match_ratio`, `d64.all.D52.matches_observed`, `d64.all.D52.runs`, `d64.b5.match_ratio`, `d64.b5.matches_observed`, `en.det.pooled.le50`, `p2.detect.pooled`, `p2.detect.pooled_lo`, `p2.detect.pooled_hi`, `p2.detect.pooled_obs`.

Replacement, figure B (replaces the 36 rows in the D=64 part)
- Title: "All 26 D=52 runs have an interval that contains 1"
- What it shows: "Each dot is one run: its matches found ÷ expected against the number of matches it counted (log scale), with its 95% interval; the funnel is the range the law allows at each count."
- Why it matters: "No single card, vendor, table size or fleet size departs from the law, so the pooled ratio is not an average over disagreeing runs."
- x-axis: "Matches expected in the run (log scale)".
- y-axis: "Matches found ÷ matches expected"; reference line "1 = the law"; funnel labelled "95% range under the law".
- Callout: "largest run: 79,381 matches, 0.999". Note: "the seven 20-minute D=64 runs counted 4 matches in all against 5.02 expected; they are in the table, not here."
- Facts: `d64.all.D52.runs_ci_contains_1`, `d64.all.D52.runs_total`, `d64.b4.61816f.match_ratio`, `d64.b2.D64.matches_observed`, `d64.b2.D64.matches_expected`.

Chart type: A is a four-row interval plot; B is a funnel plot. The per-run list stays in the table that already has every row.

### D64-F6 — Sustained rate per machine against table size K
**Verdict: fix.** It carries the choice of K = 2^26 and of the RTX 5080 over the RTX 3090; five series and no decision line.

Problems
- Five legend entries; two of them ("large fleets") are single points that the caption calls "confounded by hosts, hour and D", and their markers overprint the block-3 points at 2^22 and 2^26.
- The RTX 5090 has two points and is not part of the message.
- The pre-registered rule (keep K if the rate is at least 0.8 of the 2^22 rate) is not drawn; the ratios 0.98 and 0.81 are not on the chart.
- y ticks every quarter power (2^29.25, 2^29.75).
- Whiskers are one-sided and long at 2^24; with three machines per point the reader should be told so on the chart.

Replacement
- Title: "At 2^26 keys the RTX 5080 kept 0.98 of its speed; the RTX 3090 0.81"
- What it shows: "Each point is the median tries per second of three Salad machines of one card at one table size, with its 95% interval; table size is the total number of keys a try is checked against."
- Why it matters: "A table 16 times larger costs the RTX 5080 nothing, so D=64 runs use 2^26 keys, and they use RTX 5080s: the RTX 3090 loses its price advantage at that size."
- x-axis: "Keys in the table, 2^x (log scale)".
- y-axis: "Tries per second per machine, 2^x (log scale)"; ticks at 2^28.5, 2^29, 2^29.5.
- End labels: "RTX 5080", "RTX 3090"; RTX 5090 in grey or dropped.
- Callouts at 2^26: "0.98 of its 2^22 rate (rule: at least 0.8)" on the 5080; "0.81" on the 3090.
- Note on the chart: "three machines per point".
- Highlight: both named lines; drop the two "large fleets" series to the text.
- Facts: `d64.k.5080.ratio_2p26_over_2p22.block3`, `d64.k.rule.threshold`, `d64.k.3090.ratio_2p26_over_2p22`, `d64.k.5080.K22.N1024.rate`, `d64.k.5080.K26.N1024.rate`, `d64.k.3090.K22.N1024.rate`, `d64.k.3090.K26.N1024.rate`.

Chart type: keep (two lines).

### D64-F7 — Rate of three splits of K = 2^22 into N groups of M keys
**Verdict: cut (the table above it has the three rows).** Three dots, a null result, and an interval on the first row three times wider than the effect.

Problems
- Title and labels in K, N, M with no words.
- Ticks 2^29.3, 2^29.4 … 2^29.8.
- "At most 14%" comes from a row whose interval spans 2^29.32 to 2^29.73.

Replacement: table D64-T12 and one sentence: "How the keys are divided into groups did not slow the RTX 5080." Facts: `d64.split.*`, `d64.split.range_log2`, `d64.split.range_in_run_sds`.

### D64-F8 — In-task cost per 2^40 tries by card and provider
**Verdict: fix (one row per card, two dots).** 26 rows to say "Salad is cheaper on every card".

Problems
- 26 rows (limit 15): two replicate runs and their mean for each of seven card and provider pairs, plus two block-5 rows.
- The "mean of the two runs" rows carry a bar that is "the two runs' values, not an interval", drawn like the bootstrap intervals above it.
- Salad and Vast for the same card are three rows apart; the comparison the title makes needs them on one row.
- "In-task" is undefined on the chart.
- At 400 px the labels move above the marks and the figure is 1,150 px tall.
- The block-5 rows (the better test, by the text) are buried in the RTX 5080 group.

Replacement
- Title: "On every card both vendors rent, Salad cost half to two thirds of Vast per try"
- What it shows: "Each row is one card; the two dots are the hourly price divided by the measured speed while searching, on Salad and on Vast, in dollars per 2^40 tries (mean of two 20-minute runs of three machines each)."
- Why it matters: "The same card runs at the same speed on both, so the price decides: rent Salad first and use Vast for what Salad cannot supply."
- x-axis: "Dollars per 2^40 tries while searching".
- y-axis: none; rows "RTX 3090", "RTX 5080", "RTX 5090", "RTX 4090 (Vast only; Salad had none)", and a fifth row set apart, "RTX 5080, D=64 main run".
- Direct labels "Salad" and "Vast" on the first row; value labels on every dot: 0.053 / 0.106, 0.062 / 0.095, 0.057 / 0.098, 0.085, 0.063 / 0.119.
- Note on the chart: "Salad's price is its list price, assumed billed; two runs differ by up to a factor of 1.13 from noise alone".
- Highlight: the main-run row.
- Facts: `d64.hw.3090.salad.mean.usd_per_2p40_in_task`, `d64.hw.3090.vast.mean.usd_per_2p40_in_task`, `d64.hw.5080.salad.mean.usd_per_2p40_in_task`, `d64.hw.5080.vast.mean.usd_per_2p40_in_task`, `d64.hw.5090.salad.mean.usd_per_2p40_in_task`, `d64.hw.5090.vast.mean.usd_per_2p40_in_task`, `d64.hw.4090.vast.mean.usd_per_2p40_in_task`, `d64.b5.salad.usd_per_2p40_in_task`, `d64.b5.vast.usd_per_2p40_in_task`, `d64.noise.cost_two_run_95pct_factor`.

Chart type: dumbbell, five rows.

### D64-F9 — Sustained rate of every machine, by card and provider
**Verdict: fix (absorbs P2-F5).** The rows are ordered so that no card's Salad and Vast rows are adjacent.

Problems
- Row order is 5080 Salad, 3090 Salad, 5090 Salad, 3090 Vast, 4090 Vast, 5080 Vast, 5090 Vast. The headline compares the RTX 5080 across providers; those two rows are five apart.
- The headline holds two findings (spread of 9%; same rate on both providers).
- No number on the chart: neither the medians nor the machine counts.
- "Sustained rate" is undefined on the chart.

Replacement
- Title: "The RTX 5080 searched at 2^29.43 tries per second on Salad and on Vast alike"
- What it shows: "Each dot is one machine's steady tries per second; the black tick is the median of its card and vendor; a card's Salad row sits directly above its Vast row."
- Why it matters: "A card is the same card on either vendor, so vendors are compared on price alone; machines of one card still differ by about 9%, which is why per-card figures need tens of machines."
- x-axis: "Tries per second per machine, 2^x (log scale)".
- y-axis: none; rows paired by card: "RTX 3090 Salad / Vast", "RTX 5080 Salad / Vast", "RTX 5090 Salad / Vast", "RTX 4090 Vast"; machine count after each label.
- Callout on the 5080 pair: "2^29.43 on both (139 and 75 machines, blocks 2 to 4)".
- Highlight: the 5080 pair; other rows muted.
- Facts: `d64.machine_rate.5080.salad.K_le_2p24`, `d64.machine_rate.5080.vast.K_le_2p24`, `d64.machine_rate.sd_pooled`; machine counts from the table above the figure; `p2.rate.machine_cv_lo`, `p2.rate.machine_cv_hi` for the text.

Chart type: keep (strip plot), reordered.

### D64-F10 — Aggregate rate against machines alive
**Verdict: fix.** The data line and the ideal line coincide, which is the message, but the labels collide and say nothing by themselves.

Problems
- Point labels 0.997, 1.085, 0.967, 0.976, 0.98, 0.95 have no stated meaning on the chart; "0.98" and "0.95" run into each other and into the frame at the top right; at 400 px "0.997" overprints the line.
- The label "perfect scaling" is set along the line at the 16-machine point and collides with "0.967".
- y-axis "Aggregate tries/s".
- The slope and its interval, the deciding number, are in the caption only.
- Six points span eight powers of 2 on y, so a 5% loss at 115 machines is a hair.

Replacement
- Title: "Fleet speed grew almost in proportion from 1 to 115 machines (slope 0.979, 0.948 to 1.010)"
- What it shows: "Each point is one fleet: its tries per second per machine divided by the speed of one machine alone, against the number of machines alive; the line at 1 is perfect scaling and the band is the spread of a single machine."
- Why it matters: "Adding machines adds speed in proportion up to 115, so the wall time of a D=64 solve can be bought down with fleet size."
- x-axis: "Machines alive (log scale)"; ticks 1, 4, 16, 64, 128.
- y-axis: "Speed per machine ÷ speed of one machine alone"; range 0.8 to 1.2.
- Reference line: "1 = perfect scaling". Band: "±0.1: spread of one machine".
- Value labels above each point: 1.00, 1.08, 0.97, 0.98, 0.98, 0.95. Callout on the last: "115 machines: 0.95".
- Hollow markers for the three estimated points (62, 94, 115), with "estimated" in the key.
- Facts: `d64.scale.loglog_slope` (interval in the text under the table), `d64.scale.n1.efficiency`, `d64.scale.n4.efficiency`, `d64.scale.n16.efficiency`, `d64.scale.n62.efficiency`, `d64.scale.n94.efficiency`, `d64.scale.n115.efficiency`, `d64.scale.per_machine_loss_1_to_115`.

Chart type: efficiency against machines, not total rate against machines. On a log-log plot of totals every scaling result looks like a straight line.

### D64-F11 — Laptop loop scheduled tick against machines alive
**Verdict: fix.** Carries conclusion 9's warning; the loudest mark is a 95th-percentile line that is not part of it.

Problems
- The orange 95th-percentile line (peak 142 s at 94 machines, then down to 98) is the visual event and has no role in the finding.
- "Scheduled tick" is undefined on the chart.
- The word "fit" sits in the middle of the plot beside the line; at 400 px "projection at 135: 84 s" overprints the orange line.
- 73 s at 115 machines, the title's number, is not marked.
- The consequence (a fleet well past 150 machines needs a cheaper loop) is nowhere on the figure.

Replacement
- Title: "The laptop's control loop slows 0.57 s per machine: 73 s a pass at 115 machines"
- What it shows: "Each point is the median time of one pass of the laptop's control loop at one fleet size; the dashed line is the straight-line fit, drawn on to 135 machines."
- Why it matters: "The loop did not limit any run, but it is the first part that will: before a fleet well past 150 machines the loop must be made cheaper or split."
- x-axis: "Machines alive".
- y-axis: "Seconds per pass of the control loop (median)".
- Line label at its right end: "fit: 7.2 s + 0.57 s per machine".
- Callouts: "73 s at 115 machines" on the last point; "projected, untested: 84 s at 135" on the extension.
- Highlight: the median points and the fit. Drop the 95th-percentile series to table D64-T14, or draw it as a thin grey line labelled "95th percentile".
- Facts: `d64.scale.tick_p50_slope`, `d64.scale.tick_p50_intercept`, `d64.scale.n115.tick_s_p50_scheduled`, `d64.scale.tick_p50_at135`, `d64.scale.tick_p50_at300`, `d64.scale.tick_p50_r2`.

Chart type: keep (scatter with a fit).

### D64-F12 — Live latency against machines alive
**Verdict: fix (two lines instead of five).** Five series and a legend; the finding is two of them.

Problems
- Five series in five colours with a legend; the two medians of the headline are not emphasised.
- "up", "down" and "lab pass" are defined only in the caption.
- A linear x-axis puts the 1, 4 and 16 machine points in the first eighth of the width, where five lines cross.
- The end values (5.0 s, 1.9 s) are not marked.
- D64-F10 next to it uses a log x-axis for the same fleets.

Replacement
- Title: "At 115 machines a message took 5.0 s to reach the referee; replies stayed near 2 s"
- What it shows: "Each point is the median delay at one fleet size: up is from a worker writing a message to the referee judging it, down is from the referee publishing a value to a worker reading it."
- Why it matters: "Latency grows with fleet size on the up path only and lost nothing (20,106 lines judged, 0 invalid), so the live channel does not limit a fleet of this size in rotate mode."
- x-axis: "Machines alive (log scale)"; ticks 1, 4, 16, 64, 128.
- y-axis: "Median delay, seconds".
- End labels: "up: 5.0 s", "down: 1.9 s".
- Highlight: "up" in the accent colour, "down" dark. Drop the two 95th-percentile series and the pass series to table D64-T15.
- Facts: `d64.scale.up_s_p50.min`, `d64.scale.up_s_p50.max`, `d64.scale.down_s_p50.min`, `d64.scale.down_s_p50.max`, `d64.scale.n115.up_s_p50`, `d64.scale.n115.down_s_p50`, `d64.b5.stat_lines`, `d64.b5.invalid_stat_lines`.

Chart type: keep. Option: add P1-F1's medians as the 1 to 32 machine points of the same two lines and retire P1-F1; that single figure would be the evidence for conclusion 1.

### D64-F13 — Spend by invocation, split by provider into rented time and assumed tail
**Verdict: cut (the table above it has every number).** "Block 5 is 57%" is one sentence.

Problems
- Five bars, four stack segments, two of the bars under $6 on a $60 axis; "smoke" is $0.405.
- x-axis "Invocation", in run order (block 3 before block 2), which reads as a mistake.
- No decision depends on it; the tail assumption is CMP-F2's subject.

Replacement: the table and the sentence that are already there. Facts: `d64.cost.block5.share_of_total`, `d64.cost.total_ledger`, `d64.cost.blocks_2_to_4_share_of_total`.

### D64-F14 — Block 5 cost per 2^40 tries by provider and cost basis
**Verdict: fix.** Conclusion 5's deciding numbers (1.89 and 1.30) are the ratios of bar heights and are not written on it.

Problems
- A third series, "all", is the weighted mix of the other two; it adds a bar per group and no information.
- The ratios in the headline are not on the chart; the reader divides bar heights.
- x-axis "Cost basis" with "in-task / all rented / all rented + one tail", undefined.
- Why the gap narrows (61% of Salad rentals ever produced work against 92% of Vast's) is in the caption only.
- Error bars on one group of three.
- y-axis has no "$".

Replacement
- Title: "On the same card Vast cost 1.89 times Salad while searching, 1.30 times all told"
- What it shows: "Each pair of bars is the D=64 main run's dollars per 2^40 tries on Salad and on Vast RTX 5080s, counted three ways: only time spent searching; all rented time, dead launches included; and all rented time plus one assumed billing tail per machine."
- Why it matters: "Salad is cheaper on every count, but its dead launches and assumed tail eat most of the advantage: use Salad first, and measure its real billing before relying on the 1.30."
- x-axis (horizontal bars): "Dollars per 2^40 tries".
- y-axis: none; three groups "Searching time only", "All rented time", "All rented time + one assumed tail".
- Value labels on every bar: 0.063 / 0.119, 0.095 / 0.151, 0.132 / 0.172. Ratio label between each pair: "× 1.89", (middle unlabelled), "× 1.30 (1.13 to 1.49)".
- Note on the chart: "rentals that ever produced work: Salad 61%, Vast 92%".
- Highlight: the first and third groups' ratio labels. Drop the "all" series.
- Facts: `d64.b5.salad.usd_per_2p40_in_task`, `d64.b5.vast.usd_per_2p40_in_task`, `d64.b5.salad.usd_per_2p40_all_rented`, `d64.b5.vast.usd_per_2p40_all_rented`, `d64.b5.salad.usd_per_2p40_all_rented_tail_k1`, `d64.b5.vast.usd_per_2p40_all_rented_tail_k1`, `d64.b5.vast_over_salad.intask`, `d64.b5.vast_over_salad.tail`, `d64.b5.salad.launch_yield`, `d64.b5.vast.launch_yield`.

Chart type: grouped horizontal bars, two series.

### D64-F15 — Expected fraction of the 1,024 groups solved against tries, D=64
**Verdict: fix.** The explanation of why group size decides the cost; the reference labels collide and "M" is never said in words.

Problems
- Series are "M = 2^12" and "M = 2^16" in a legend. M (keys per group) is undefined on the chart.
- Three vertical lines labelled "block 5 stop", "all, M = 2^16", "all, M = 2^12"; at 400 px the three labels overprint each other and the curves.
- The headline has two findings; the second ("90% costs 31% of all") has no mark.
- x-axis "Tries".
- The 16 times of the title is a horizontal distance between two lines that nothing points at.

Replacement
- Title: "With 2^16 keys per group every group is solved in 16 times fewer tries"
- What it shows: "Each curve is the share of the 1,024 groups the law expects to be solved after a given number of tries, for groups of 2^16 keys and of 2^12 keys; the vertical marks are where the main run stopped and where each curve is expected to reach every group."
- Why it matters: "Group size, not fleet size, decides whether a full D=64 solve fits the $500 cap: choose 2^16 keys per group."
- x-axis: "Tries, 2^x (log scale)".
- y-axis: "Share of the 1,024 groups solved (expected)".
- End labels on the curves: "2^16 keys per group", "2^12 keys per group".
- Reference marks, labels staggered in height so they never touch: "main run stopped: 2^48.56 (79% solved)", "all solved: 2^50.91", "all solved: 2^54.91". A double arrow between the last two: "16 times".
- Optional point on the 2^16 curve at 90%: "90% solved at 2^49.20, 31% of the cost".
- Highlight: the 2^16 curve.
- Facts: `d64.proj.ratio_M16_over_M12_cost`, `d64.proj.M2p16.tries_all_solved`, `d64.proj.M2p16.tries_90pct_solved`, `d64.proj.M2p16.cost_frac_90pct_vs_all`, `d64.b5.log2_tries`, `d64.b5.solved_fraction_observed`; 2^54.91 from table D64-T17.

Chart type: keep.

### D64-F16 — Projected cost to solve every group at D=64
**Verdict: fix.** The decision figure of the whole report. Four small dots, no dollar figures on them, labels in M, K and "in-task".

Problems
- The four values that are the conclusion ($192, $295, $3,069, $4,718) are not printed at the dots; the reader interpolates on a log axis with three ticks ($100, $1,000, $10,000).
- Group labels "M = 2^12 (K = 2^22)" and "M = 2^16 (K = 2^26)"; row labels "in-task", "all rented + one tail".
- The bar is "the 2.5% to 97.5% spread of the random completion time with the price at its point value": a reader takes it for an uncertainty on the estimate. It should be named luck.
- The $500 cap is a thin dashed line with a small label; which side is affordable is not marked.
- Time (6.3 hours against 4.2 days) is absent.
- All of it is a projection resting on Salad's assumed price; the chart does not say so.

Replacement
- Title: "A full D=64 solve costs $192 to $295 with 2^16-key groups; $3,069 to $4,718 with 2^12"
- What it shows: "Each dot is the projected cost of solving all 1,024 groups at the main run's speed and prices, counted two ways (searching time only; everything rented plus one billing tail); the bar is the range from a lucky to an unlucky run (2.5% to 97.5%); the line is the $500 cap."
- Why it matters: "With 2^16 keys per group the solve fits under the cap with room for an unlucky run, in about 6.3 hours on 135 cards; with 2^12 it cannot. Buying it is the owner's decision."
- x-axis: "Projected dollars (log scale)"; ticks 100, 200, 500, 1,000, 2,000, 5,000.
- y-axis: none; groups "2^16 keys per group: about 6.3 hours on 135 cards" (first) and "2^12 keys per group: about 4.2 days"; rows "searching time only" and "everything rented + one assumed tail".
- Reference: line "cap: $500"; shade the region to its right, labelled "over the cap".
- Value labels at every dot: "$192 (144 to 271)", "$295 (221 to 417)", "$3,069", "$4,718". Bar label once: "lucky to unlucky run".
- Note on the chart: "projection; Salad's price and all tails assumed".
- Highlight: the 2^16 group in the accent colour, the 2^12 group grey.
- Facts: `d64.proj.M2p16.usd_in_task`, `d64.proj.M2p16.usd_rented_tail`, `d64.proj.M2p12.usd_in_task`, `d64.proj.M2p12.usd_rented_tail`, `d64.proj.M2p16.wall_hours_135`, `d64.proj.M2p12.wall_days_135`, `d64.cost.cap`; ranges from table D64-T17.

Chart type: keep (four-row range plot); it must be legible without the caption.

---

## Patterns across the figures

The five most common failures, with how many of the 45 show each.

1. **The title is a label and the finding is a grey subtitle (45 of 45).** "Kernel gains: paired probe ratios and live in-task ratios" tells the reader what was plotted, not what was found. The finding sits below it in lighter type, at 25 to 40 words, and in about half the figures it is two findings joined by a semicolon. No figure has a "what it shows" or a "why it matters" sentence; every caption is a methods note (estimator, bootstrap, source file). This alone accounts for "I don't see cutting conclusions".

2. **Private vocabulary on axes, rows and legends (about 38 of 45).** Symbols: W/E[W], E[X], R + E[X], E[max(R, X)], K, M, N, D. Lab words: "in-task", "accounted", "bulk rate", "detection", "probe", "version 0", "scheduled tick", "block 5", "largest rung", "fact base". Row labels are run ids and kernel code names (b3-rtx5080-k22-g16384; shoup+pipe_csb_fence). Seconds and minutes are drawn as powers of 2 in P1-F2, P1-F5 and P2-F6 (the powers-of-2 rule is for tries, not for time). Empty or one-word axis titles: "UTC", "Minutes", "Run", "Cost", "Spend", "".

3. **Nothing is marked (about 40 of 45).** Every dot in a dot plot is the same blue; the number in the title is not annotated on the chart in 43 figures; dashed reference lines at 1 carry no label in EN-F2 to EN-F6, P2-F2 and D64-F5; series are identified by a legend above the plot even when there are two or three; bands are named only in the legend. The mark that carries the finding is typically the last row (P2-F2, D64-F5, P1-F5) or a point that looks like its neighbours.

4. **The chart form hides the finding (12 figures).** Cumulative curves where observed, expected and band are one stroke: P1-F3, P1-F4 (four of five panels), P2-F7, EN-F7, D64-F1, D64-F3, D64-F4. The deviation is the result and a cumulative plot on a full-range axis makes it sub-pixel; plot the ratio, the difference, or the groups still unsolved on a log axis. Related: bars that are not the dot's interval (EN-F4 draws the law's range as an error bar; D64-F8's "mean" rows; P1-F5 mixes four meanings of the same whisker), a histogram of eight runs (EN-F1), log-log totals for scaling (D64-F10), comparisons split across groups (P2-F9, P1-F1).

5. **An inventory instead of an argument (17 figures).** Everything measured is plotted: 117 run bars (CMP-F1), a 36-row forest (D64-F5), 26 cost rows (D64-F8), 28 bars (P2-F4), 22 latency rows (P1-F1), 18 ratio rows (P2-F2), 17 rate rows (CMP-F3), small multiples of identical curves (P1-F4, P2-F7, EN-F7). Figures that redraw the table next to them (P1-F7, P2-F10, D64-F7, D64-F13). The same point drawn twice in different phases (P2-F5 and D64-F9; EN-F1 and EN-F4; EN-F2 and EN-F3; P1-F8 and CMP-F4). At 400 px these become 1,100 to 2,000 px tall, and annotation text collides in D64-F10, D64-F11, D64-F15 and CMP-F1.

Two further points for the editors. First, conclusion 3 (the match law holds at three difficulties) has no figure of its own; D64-F5 figure A above is that figure and belongs in the summary. Second, conclusion 7 (the lost-message defect: 58 hits lost, 0 s of run time) has no figure and does not need one.

## The ten figures whose fix matters most

Ranked by how much of the report's conclusions rests on them.

1. **D64-F16** — the only figure a decision hangs on (buy the D=64 solve or not; conclusion 10). Print the four dollar figures, the cap region, the hours.
2. **D64-F5** — split; figure A is the evidence for conclusion 3 ("the law holds"), on which every projection rests. Today it is 36 rows led by seven empty ones.
3. **EN-F4 (with EN-F1)** — conclusion 6 and the removal of the 1.44 × hedge. Today its bars read as error bars and are not.
4. **D64-F14 (with D64-F8)** — conclusion 5: which vendor to rent. The ratios 1.89 and 1.30 must be on the chart.
5. **D64-F1** — conclusion 8: the D=64 measurement itself. Plot the ratio with its funnel; the cumulative line shows nothing.
6. **CMP-F4** — conclusion 4: the cost of a try nearly halved, and why the D=64 run paid more. Label the vendor mix.
7. **D64-F11** — conclusion 9: the one named scaling limit and the one engineering task the report hands on. Remove the 95th-percentile line from the foreground.
8. **CMP-F2** — conclusion 11: a fifth of the money is an assumption. Make the Salad tail the highlighted segment and show the caps.
9. **P1-F4 (with P1-F6)** — conclusion 2 and the first of the campaign's three decisions (chain replaced by rotate). One panel, run 1 highlighted, "3.15" on it.
10. **P1-F3 (with P2-F7)** — the slow ending that set phase 3 in motion. On the present axis the finding cannot be seen at all; a log axis of groups still unsolved shows it at once.

Next in line: D64-F12 with P1-F1 (conclusion 1), EN-F2 (the pre-registered rule's deciding number), D64-F6 (the choice of 2^26 keys and of the RTX 5080).
