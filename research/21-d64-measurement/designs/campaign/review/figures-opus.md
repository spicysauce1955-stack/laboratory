# Figure review against STANDARD.md (round 2)

Reviewer: Opus. Read for every figure: the 1280 px and 400 px light renders of d00-plain, the spec in
`data/*-figures.json`, the text around `<!-- figure: ID -->`, the facts files. Also d01-journal and
d09-datadesk renders. Judged as an expert reader with five seconds per figure.

**Bottom line.** No figure passes all ten points of the standard. 27 fix, 1 split, 3 merge (into 2
figures), 14 cut. That leaves 29 figures, each carrying one conclusion. Not one spec annotates the
point its headline names (two specs have annotations, and one of those two does not render). 38 of 45
headlines run past 15 words. Eleven figures hide their finding through the axis scale they use.

Conventions below:
- Facts are cited as `id` (value). Intervals come from the fact's `ci_lo/ci_hi` or `lo/hi` fields.
- "Title" is the replacement for the spec's `title`. The finding moves there, at most 15 words; the
  word count is checked. The old neutral title becomes the caption's first clause, or is dropped.
- "What it shows" and "Why it matters" are the two caption sentences the standard requires.
- Colours: "accent" means the one emphasis colour of the theme and "muted" means grey. Provider
  colours are Salad = blue and Vast = orange in every theme (see the note on designs at the end).

## Verdict index (report order)

| ID | Figure · section id | Verdict | Reason in one line |
|---|---|---|---|
| CMP-F1 | Fig. 1 · `summary-timeline` | fix | Shows when runs happened, not why that matters. Mark the three decisions. |
| CMP-F2 | Fig. 2 · `summary-spend` | fix | The right chart for conclusion 11, but the unmeasured Salad tail looks like any other cost. |
| P1-F2 | Fig. 3 · `p1-run1` | fix | Log-log axes squeeze the constant 5.07 s round trip, which is the finding, into an invisible gap. |
| P1-F4 | Fig. 4 · `p1-rotate52` | fix | Five panels to show one deviant curve. Overlay them on one normalised axis. |
| P1-F3 | Fig. 5 · `p1-d56` | fix | The finding is the last 3 groups, and a 0–1,024 linear axis flattens them into one pixel row. |
| P1-F6 | Fig. 6 · `p1-chain-vs-rotate` | fix | The rows do not say chain or rotate, and that is the whole comparison. |
| P1-F5 | Fig. 7 · `p1-time` | fix | Three estimates per run drawn as identical dots. The observed value does not stand out. |
| P1-F1 | Fig. 8 · `p1-latency` | cut | 22 rows that all say "about 2 s". Numbers to a table. D64-F12 covers latency against fleet size. |
| P1-F7 | Fig. 9 · `p1-costs` | cut | Budget drawn as a bar. The one message is a sentence that is already in the text. |
| P1-F8 | Fig. 10 · `p1-costs` | cut | Two messages, phase-1 scope only. Its key value is the first row of CMP-F4. |
| P2-F6 | Fig. 11 · `p2-supply` | cut | Plots the boots that worked and drops the never-ready machines that cost money. P2-T4 has it all. |
| P2-F1 | Fig. 12 · `p2-kernels` | fix | The RTX 3090 story is one of five equal lines. |
| P2-F2 | Fig. 13 · `p2-kernel-live` | fix | 13 of 18 rows repeat P2-T5. The live confirmation is buried at the bottom. |
| P2-F3 | Fig. 14 · `p2-probes` | fix | A one-box lower bound shown as a price. Same-card pairs are not linked. |
| P2-F4 | Fig. 15 · `p2-price` | fix | 28 bars to make one point. |
| P2-F5 | Fig. 16 · `p2-price` | cut | The per-machine spread is drawn again, better, in D64-F9. The 3090 jump is in P2-F2. |
| P2-F7 | Fig. 17 · `p2-runs` | cut | Cannot show its own finding. Gives D4/D5 on a different basis from EN-F4 (1.60/1.69 against 1.559/1.530). |
| P2-F9 | Fig. 18 · `p2-runs` | cut | The same percentiles are in EN-F4 and P2-T9. |
| P2-F8 | Fig. 19 · `p2-d4` | fix | A 10-octave y-axis flattens a 0.6-octave story. |
| P2-F10 | Fig. 20 · `p2-costs` | cut | P2-T15 prints the same split, and the tail message belongs to CMP-F2. |
| EN-F1 | Fig. 21 · `en-law` | merge with EN-F4 | A histogram of 8 runs is 8 dots. EN-F4 draws the same runs against the same law. |
| EN-F2 | Fig. 22 · `en-m1` | fix | The pre-registered row looks like every other row, and the two series' bins do not match. |
| EN-F3 | Fig. 23 · `en-m1` | cut | Four intervals that all contain 1. Already the last row of EN-T6. |
| EN-F4 | Fig. 24 · `en-m4` | fix | The conclusion-6 figure, but the law's range is drawn eight times as if it were each run's uncertainty. |
| EN-F5 | Fig. 25 · `en-m4` | merge with EN-F6 | One comparison (earlier against new endings) split over two figures and 20 rows. |
| EN-F6 | Fig. 26 · `en-exploratory` | merge with EN-F5 | Same as above. |
| EN-F7 | Fig. 27 · `en-exploratory` | cut | Four identical panels. The report itself says the band "is not a test". |
| D64-F5 | Fig. 28 · `d64-ratio` | split | 36 rows duplicating D64-T5, 7 of them uninformative. The result (the pooled rows) sits at the bottom. |
| D64-F1 | Fig. 29 · `d64-time` | fix | A line from 0 to 1,537 cannot show a 2% deviation. Plot the ratio. |
| D64-F2 | Fig. 30 · `d64-time` | fix | The one quantity that leaned away from the law, drawn so the lean is a sliver. |
| D64-F3 | Fig. 31 · `d64-time` | cut | The band and expected curve are hidden under the observed line. Adds nothing to the D=52 pooled ratio. |
| D64-F4 | Fig. 32 · `d64-time` | cut | Saturates by minute 7. The other 22 minutes are a flat line. |
| D64-F8 | Fig. 33 · `d64-hardware` | fix | 23 rows from three estimators. The Salad-against-Vast comparison needs rows 2–6 apart. |
| D64-F9 | Fig. 34 · `d64-hardware` | fix | Providers are not paired, and the plotted population is not the one the headline's number comes from. |
| D64-F14 | Fig. 35 · `d64-hardware` | fix | A third "all" series. The ratios in the title and the reason the gap shrinks are not on the chart. |
| D64-F6 | Fig. 36 · `d64-nm` | fix | Absolute rates hide the 3090's 0.81×. The decision rule it fed (0.8×) is not drawn. |
| D64-F7 | Fig. 37 · `d64-nm` | fix | Framed as "up to 14%" when the finding is "no effect". Fractional 2^x ticks. |
| D64-F10 | Fig. 38 · `d64-scaling` | fix | On log-log axes the data and the ideal line coincide. Plot efficiency. |
| D64-F11 | Fig. 39 · `d64-tick` | fix | Growth with no threshold, so the reader cannot tell whether 73 s is fine or fatal. |
| D64-F12 | Fig. 40 · `d64-tick` | fix | Five equal lines. The capacity that matters, the live pass against its period, is not marked. |
| D64-F15 | Fig. 41 · `d64-projection` | fix | Two messages. The measured point that ties the projection to data is not drawn. Labels collide at 400 px. |
| D64-F16 | Fig. 42 · `d64-projection` | fix | The decision figure, but the recommended option sits second, values are unlabelled, and the safe-tail fact is missing. |
| D64-F13 | Fig. 43 · `d64-cost` | cut | D64-T18 prints identical numbers. |
| CMP-F4 | Fig. 44 · `cmp-cost` | fix | Run names only. The two drivers of cost (vendor mix, kernel) are invisible. |
| CMP-F3 | Fig. 45 · `cmp-rates` | cut | 17 rows. The headline presents a cross-host, cross-vendor ratio as a kernel gain. Paired gains are in P2-F2. |

Counts: keep as is 0 · fix 27 · split 1 · merge 3 (EN-F1 into EN-F4; EN-F5 with EN-F6) · cut 14.

---

## Summary (front matter)

### CMP-F1: every run of the campaign (timeline): fix

**Verdict.** Fix. It shows when runs happened but supports no conclusion. Turn it into the map of
the three decisions the Summary names. If the chart library cannot draw labelled vertical markers on
a timeline, cut it instead, since Appendix A lists every run.

**Problems.**
- The headline has no finding: "117 runs in four phases over 34 hours; the two watcher droplets ran
  beside the Salad runs". The second clause is trivia.
- 117 unlabelled bars are packed into staircases. The height of a staircase is an artefact of the
  packing, not a quantity. No run can be identified.
- The x ticks read "18:00, 22 Dec, 06:00, 12:00, 18:00, 23 Dec", so the start day (21 Dec) is never
  named. At 400 px only "22 Dec, 12:00, 23 Dec" remain.
- Lane labels sit inside the plot. At 400 px the "22 Dec" gridline runs through "Phase 3: slow D=56
  endings" and "Phase 4: D=64 measurement".
- The watcher lane is as loud as the four phases.
- The decisions are not marked: rotate mode (≈16:45, 21 Dec), the sealed pre-registration (14:56,
  22 Dec) and the D=64 stop (00:32, 23 Dec).

**Replacement.**
- Title: **Three decisions in 34.1 hours: rotate mode, the no-defect verdict, the D=64 stop** (13 words).
- What it shows: Each bar is one run from its start to its end, in its phase's lane, in UTC. The
  three vertical lines mark the campaign's decisions.
- Why it matters: Every later result was produced after a decision it depends on. Everything after
  16:45 on 21 December ran in rotate mode, and D=64 was planned at the law's mean only after the
  sealed investigation.
- x-axis: "Time, UTC, 21–23 December 2026". Tick every 6 h, with the day named at each midnight:
  "21 Dec 12:00 · 18:00 · 22 Dec 00:00 · …".
- y-axis: no title. Put the lane labels left of the plot area, not on gridlines: "1 Proof of concept
  (23 runs)", "2 Vendors, kernels, hardware (54)", "3 Slow D=56 endings (4)", "4 D=64 measurement (36)".
- Reference lines, each labelled at the top:
  - "≈16:45: rotate mode replaces chain mode"
  - "14:56: investigation sealed; E1–E4 follow"
  - "00:32: main D=64 run stops at 1,537 matches"
- Highlight: the runs that carry results (P1-D56, D2, D4, D5, E1–E4, block 5) in full colour.
  Probes and short runs in a pale tint. Watcher droplets as a thin grey line under the lanes, with no
  legend entry.
- Facts:
  - `cmp.runs.total` (117), `cmp.span.hours` (34.1)
  - `cmp.runs.p1/p2/en/d64` (23/54/4/36)
  - `p1.time.decide_norepeat` (~16:45), `en.prereg.sealed_utc` (14:56:26Z)
  - `d64.b5.matches_observed` (1,537)
  - block 5 `end_utc` 00:32:15 from `d64-runs.json` (Appendix A)

**Chart type.** Keep the timeline, but use one row per phase and draw overlapping runs
semi-transparent instead of stacking them.

### CMP-F2: accounted spend by phase and component: fix

**Verdict.** Fix. It is the right chart for conclusion 11, but it leads with totals and gives the
unmeasured assumption, which decides a fifth of the money, the same visual weight as measured cost.

**Problems.**
- The title is neutral. The headline has three numbers and no consequence.
- The Salad tail segment is one of three equally saturated colours. Only the legend word "Assumed"
  says it was never measured.
- Caps are not drawn, although the text's first sentence is "Each phase stayed inside its own cap".
- The "Watcher droplets $0.209" bar uses 20% of the x-axis for $0.21.
- The y title "Accounted $" is jargon on the figure.
- At 400 px the axis runs to $200 for a largest bar of $100.58, leaving half the panel empty.

**Replacement.**
- Title: **$57.03 of the $274.44 rests on Salad's assumed billing tail, never measured** (12 words).
- What it shows: Each bar is one phase's spend in the lab's accounting, in three parts: machine
  time (billed $/h × rented time, grey), Salad's assumed 1,860 s of billing after each delete
  (accent), and the other providers' assumed tails (light grey). The tick on each bar is the phase's
  cap.
- Why it matters: Reading Salad's Billing & Usage page for two runs settles 21% of the campaign's
  cost. The total is $217.53 if Salad stops billing at the delete and $331.59 if it bills twice as
  long.
- x-axis: phases "1 Proof of concept", "2 Vendors, kernels, hardware", "3 Slow D=56 endings",
  "4 D=64 measurement".
- y-axis: "Spend in the lab's accounting, USD (linear, from 0)".
- Reference marks: a short horizontal tick per bar labelled "cap $100", "cap $100", "cap $91", and
  for phase 4 an off-scale arrow labelled "cap $500 ↑". At 400 px use horizontal bars with the axis
  cut at $120.
- Callouts: the Salad segment values "$3.42", "$18.17", "$14.47", "$20.97", plus one bracket
  "Salad tails $57.03 = 21% of all runs".
- Highlight: the Salad tail in the accent colour, everything else grey. Remove the watcher bar and
  say in the caption "watcher droplets, $0.21, not shown".
- Facts:
  - `cmp.cost.salad_tail` (57.03), `cmp.cost.runs` (274.44), `cmp.cost.salad_tail_share` (0.208)
  - `cmp.cost.salad_tail_x0` (217.53), `cmp.cost.salad_tail_x2` (331.59)
  - `cmp.cost.p1.salad_tail` (3.42), `cmp.cost.p2.salad_tail` (18.17), `cmp.cost.en.salad_tail`
    (14.47), `cmp.cost.d64.salad_tail` (20.97)
  - `cmp.cost.p1.cap`/`p2.cap`/`en.cap`/`d64.cap` (100/100/91/500)
  - `p2.salad_tail_s` (1,860), `cmp.cost.droplets` (0.209)

**Chart type.** Stacked bars are right. Horizontal bars at 400 px.

---

## Phase 1

### P1-F2: chain mode, swap interval against expected search: fix

**Verdict.** Fix. The data prove the round-trip model, but log-log axes compress the constant 5 s
offset that is the finding.

**Problems.**
- Both axes are log2 over seven octaves. An additive 5 s looks large at E[X] = 0.5 s and invisible
  at 90 s, so the reader cannot see "the same 5.07 s every swap".
- The overlap model's 34–40% shortfall is a gap of a few pixels between two lines.
- Bins hold 189 down to 3 swaps but are drawn alike. The spike at E[X] ≈ 47 s (observed 102.8 s) is
  5 swaps and the last bin is 3. Nothing on the chart says so.
- R = 5.07 s, the number in the headline, is not on the chart.
- "Swap" and "E[X]" are undefined on the figure.

**Replacement.**
- Title: **Every chain-mode swap paid a 5.07 s round trip on top of its search** (14 words).
- What it shows: Each dot is one bin of swaps grouped by expected search time. Its value is the
  interval between accepted solutions minus that expected search, averaged over the swaps in the bin,
  with n swaps printed beside it. The flat line is the additive model's constant round trip
  R = 5.07 s. The falling curve is the overlap model.
- Why it matters: Chain mode's pace was set by the live channel, not by the fleet. Round trips were
  62% of run 1, which is why rotate mode replaced chain mode.
- x-axis: "Expected search time per swap, seconds (log2 scale)", ticks 0.5, 1, 2, 4, 8, 16, 32.
- y-axis: "Interval minus expected search, seconds (linear)", 0–15.
- Reference lines: horizontal "additive model: R = 5.07 s (s.e. 0.045, 774 swaps)". The curve
  R + E[X](e^(−R/E[X]) − 1) labelled "overlap model".
- Callouts: over the 2–16 s range, "136 swaps: overlap model 34–40% short".
- Highlight: observed dots dark, model lines thin. Leave out the two bins with fewer than 10 swaps
  and give them in the data table.
- Facts: `p1.run1.R_fit` (5.07), `p1.run1.R_fit_se` (0.045), `p1.run1.R_fit_n` (774),
  `p1.run1.bins_mid_n` (136), `p1.run1.bins_mid_overlap_short_lo/hi` (34–40%), `p1.run1.rt_share` (0.62).

**Chart type.** A residual plot (excess over the search) instead of raw intervals on log-log axes.

### P1-F4: groups solved against tries, in units of E[W]: fix

**Verdict.** Fix. Five near-identical panels are used to show one deviant curve. The x-axis is
normalised, so one overlaid panel works.

**Problems.**
- The four rotate panels look identical. The expected curve and band are hidden under the observed
  line at both widths.
- The finding (run 1) is panel 5 of 5. At 400 px it starts about 1,400 px down a 2,064 px stack.
- E[W] is undefined on the figure.
- The headline says "the four rotate runs followed the law's curve". P1-D56 used 1.49 E[W], the
  law's 98th percentile, and `en-earlier` treats that run as slow. The claim holds only for the bulk.
- Two bases for one run: P1-D56 is 1.489 here (tries searched) and 1.438 in EN-F4 (calibrated
  effective tries).

**Replacement.**
- Title: **Chain mode needed 3.15 times the law's mean tries; rotate runs 0.73–1.49** (12 words).
- What it shows: Each line is one run's groups solved against tries searched, in units of the law's
  mean total E[W]. The blue curve is what the law expects and the band its 95% range. A line ends
  where its run finished.
- Why it matters: In chain mode 1.95 of the 3.15 E[W] were searched under a value already replaced
  and counted for nothing. Rotate mode removed that waste, which is why every later run could be read
  against the law.
- x-axis: "Tries searched ÷ the law's mean total E[W] (linear)", 0–3.5.
- y-axis: "Groups solved (of 1,024)".
- Reference: the law curve "law (expected)", its band "95% band", and a vertical line at 1 "mean
  total E[W]".
- Callouts: end labels "run 1 (chain) 3.15", "scale 0.73", "R1 0.88", "run 3 1.14",
  "P1-D56 1.49 (D=56)".
- Highlight: run 1 thick in the accent colour, rotate runs thin grey.
- Facts: `p1.run1.searched_over_ew` (3.15), `p1.run1.stale_work_over_ew` (1.95),
  `p1.scale.searched_over_ew` (0.73), `p1.r1.searched_over_ew` (0.88), `p1.run3.searched_over_ew`
  (1.14), `p1.d56.searched_over_ew` (1.49). Say "tries searched, partly estimated" in the caption so
  the basis differs openly from EN-F4.

**Chart type.** One overlaid panel.

### P1-F3: P1-D56 groups solved through time: fix

**Verdict.** Fix. The finding is the last three groups, and a 0–1,024 linear y-axis flattens them
into the top pixel row.

**Problems.**
- After minute ≈120 the plot is a flat line at 1,021–1,024. The 128.9-minute tail is invisible, and
  so is the band, at both widths.
- The spec's second annotation ("last group", x = 312.57) does not render at either width. "1,021
  solved" sits on top of the line.
- "P1-D56", "version 0" and "the law" are undefined in the title.
- The lower panel (machines searching) is the control that rules out a shrinking fleet, but its
  label does not say so.

**Replacement.**
- Title: **The phase-1 D=56 run's last three groups took 128.9 min, not 59.6** (12 words).
- What it shows: The step line is the number of groups still unsolved after each minute, on a log2
  scale. The blue line is what the law expects for the tries searched by then, with its 95% band. The
  lower panel is machines searching.
- Why it matters: The slowness sat entirely in the ending, with a full fleet. That pattern made the
  slow-endings investigation a gate for D=64.
- x-axis: "Minutes since version 0 was published (linear)".
- y-axis: "Groups still unsolved (log2 scale)", from 1,024 down to 1/64. The law expects 0.02 at the
  end.
- Reference: "law, 95% band".
- Callouts:
  - at 183.7 min: "1,021 solved; law expected 1,022.6"
  - a bracket over 183.7–312.6 min: "last 3 groups 128.9 min; law 59.6"
  - at the end: "last group alone 117.4 min against 32.8 (P = 0.028)"
  - lower panel: "machines searching held near the cap of 20 to the end"
- Highlight: the observed line dark and the tail bracket in the accent colour.
- Facts: `p1.d56.last3_min` (128.9), `p1.d56.last3_exp_min` (59.6), `p1.d56.t1021_min` (183.7),
  `p1.d56.exp_at_1021` (1,022.6), `p1.d56.last_group_min` (117.4), `p1.d56.last_group_exp_min`
  (32.8), `p1.d56.last_group_p` (0.028), `p1.d56.exp_open_end` (0.019), `p1.d56.cap20` (20),
  `p1.d56.goal_min` (312.6).

**Chart type.** Groups still unsolved on a log scale (a survival view). It is the only view in which
an ending can be seen.

### P1-F6: referee verdicts per accepted solution: fix

**Verdict.** Fix. The bars are clear, but the rows do not say which mode each run used, and that is
the comparison.

**Problems.**
- 11 rows of codenames ("run 0 (Vast)", "Salad fix check", "R0b", "scale"). Chain cannot be told
  from rotate, D=40 from D=52/56, or 64 groups from 1,024.
- "Stale" and "already solved" get two strong colours. The finding is the stale segment.
- Value labels mix "1" and "1.03".
- Run 5's 2.88 (chain mode, but D=56, where the search is long against the round trip) gets no
  comment and looks like a contradiction.

**Replacement.**
- Title: **Chain mode sent 25.9 messages per solution; rotate mode 1.00 to 1.23** (12 words).
- What it shows: Each bar is one run's messages judged by the referee per accepted solution, split
  into three parts. Accepted is one per solution. Stale was found under a value already replaced.
  Already solved hit a group solved before the message arrived.
- Why it matters: In chain mode the round trip, not the search, filled the referee (15,916 stale
  messages in run 1). In rotate mode one message is one solution, which every later run relied on.
- y-axis: two labelled groups:
  - "Chain mode: v changes at every accepted match": "run 1 · D=52 · 1,024 groups", "run 0 · D=40 ·
    Vast", "run 0 · D=40 · RunPod", "Salad check · D=40", "run 5 · D=56, cancelled".
  - "Rotate mode: v changes every 30 s": R0, R0b (D=40), R1, run 3, scale (D=52), P1-D56 (D=56).
- x-axis: "Messages judged per accepted solution (linear, from 0)". Labels to two decimals.
- Callouts: "run 1: 15,916 stale" and "run 5 at D=56: 2.88, because the search is long against the
  round trip".
- Highlight: stale in the accent colour, accepted dark grey, already solved light grey.
- Facts: `p1.run1.msgs_per_solution` (25.9), `p1.run1.stale` (15,916), `p1.d56.msgs_per_solution`
  (1.00), `p1.r0b.msgs_per_solution` (1.23), `p1.run5.msgs_per_solution` (2.87), `p1.cfg.epoch_s` (30).

**Chart type.** Keep stacked horizontal bars, grouped.

### P1-F5: time to the last solution, projected, law and observed: fix

**Verdict.** Fix. Three kinds of estimate per run are drawn as identical dots on separate rows. The
observed value does not stand out, and every comparison needs eye travel between rows.

**Problems.**
- 14 rows. Projection, model and observed are rows of the same blue dot.
- At 400 px each label is on one line and its dot on the next, so pairing them is guesswork.
- The title is neutral. The headline's "scale below it" has no referent.
- The x ticks are 2^3…2^9 minutes. The powers-of-2 rule is for tries, not minutes.
- No percentile is shown on the observed values.

**Replacement.**
- Title: **Projections held within 15% at D=52; the D=56 run took 313 min, not 174** (14 words).
- What it shows: One row per run. The grey bar is the law's 5–95% range for the fleet that actually
  ran (for run 1, the chain model ±1.96 sd), and the tick in it is the law's mean. The open diamond is
  the projection written before the run. The filled dot is the observed time.
- Why it matters: A time projection holds only for the fleet actually rented and must carry the
  law's spread. The cap held P1-D56 to 20 machines (law: 210 min), and the run's draw then took it to
  313 min.
- x-axis: "Minutes from version 0 to the last solution (log scale)", ticks 15, 30, 60, 120, 240.
- y-axis: "run 1 · chain · D=52", "R1 · rotate · D=52", "run 3 · rotate · D=52", "scale · rotate ·
  D=52", "P1-D56 · rotate · D=56".
- Reference: the grey band labelled once, "law for this fleet, 5–95%".
- Callouts: "P1-D56: 312.6 min, 97th percentile; the 174-min projection assumed 22 machines" and
  "scale: below its 5th percentile (16.7 min)".
- Highlight: observed dots in the accent colour, everything else grey.
- Facts: `p1.proj.run1_vs_obs` (+3.5%), `p1.proj.r1_vs_obs` (−14.6%), `p1.proj.run3_vs_obs`
  (+14.9%), `p1.proj.d56_rl20_h` (2.9 h, printed as 174 min in P1-T9), `p1.d56.goal_min` (312.6),
  `p1.d56.exp_mean_min` (210.3), `p1.d56.stats_percentile` (97.3), `p1.d56.cap20` (20),
  `p1.ledger.rl20_cards` (22), `p1.scale.exp_p05_min` (16.7).

**Chart type.** A range plot with one row per run (band, tick, diamond, dot).

### P1-F1: live-path latency per phase-1 run: cut

**Verdict.** Cut and move the numbers to a table. All 22 rows say "about 2 s", no decision depends
on phase-1 latency, and D64-F12 shows latency against fleet size up to 115 machines.

**Problems.**
- Codename rows split into up and down groups.
- The one notable value (run 0's 35.4 s up maximum) is off-scale and only mentioned in the caption.
- p10–p90 bars of 1–3 s make every row look the same.
- At 400 px the figure is 1,049 px tall.

**Where the numbers go.** A table "P1-Tn. Live-path latency per run": run, mode, mean machines alive,
and up and down median, p10, p90 and n. Keep the sentence already in `p1-latency`: "From 1 to 32 machines
both live paths stayed near 2 s at the median (up 1.5–2.6 s, down 1.7–3.2 s); only run 0, before
the pass-thread fix, reached 35.4 s up." Facts: `p1.saladfix.up_med`, `p1.run3.up_med`,
`p1.scale.down_med`, `p1.r0.down_med`, `p1.run0v.up_max`.

### P1-F7: budget, accounted spend and machine time per run: cut

**Verdict.** Cut. A budget is a ceiling and is drawn here as a bar of the same kind as the spend
next to it. The one message (P1-D56 came within $0.45 of $25) is already a sentence in `p1-costs`.

**Problems.**
- Run 5's $35 bar (a cancelled run) sets the scale.
- Machine time against accounted spend is a third message.
- There is no finding beyond "inside budget".

**Where the numbers go.** P1-T9 already has "Spend / budget" for the rotate runs. Add run 1 ($5.83 of
$10) and run 5 ($2.57 of $35, cancelled). Facts: `p1.run1.spent`, `p1.run1.budget`, `p1.run5.spent`,
`p1.run5.budget`, `p1.money.d56_left` (0.45).

### P1-F8: cost per 2^40 tries searched: cut

**Verdict.** Cut. It has two messages and phase-1 scope only, and the run that matters (P1-D56,
$0.121) is the first row of CMP-F4.

**Problems.**
- The headline couples "P1-D56 was cheapest" with "tails quadrupled the scale run".
- Card, kernel and vendor drive the cost but appear only in the caption.
- Tries are 100% estimated for scale, 62% for run 3 and 30% for R1, yet these bars are drawn exactly
  like measured ones.

**Where the numbers go.** Add a "$ per 2^40 tries, machine / accounted" column to P1-T11 and P1-T9.
Keep the sentence on the tail: "the scale run's accounted cost per try is 4.1 times its machine-time
cost" (`p1.scale.tail_factor`).

---

## Phase 2

### P2-F6: boot time of each machine: cut

**Verdict.** Cut. It plots the boots that worked and leaves out the machines that cost money.

**Problems.**
- The text's point is that dead launches were a Vast cost, and that machines still booting at the
  goal cost 35% of D3. The figure excludes every never-ready machine (D1 5, D2 4, D3 8, D4 1, D5 1).
- The x ticks are 2^5…2^11 seconds. Powers of 2 are the unit rule for tries, not for seconds.
- The 1,659 s maximum named in the headline is not annotated.
- All medians are about 2 min on both vendors, so no decision follows from the chart.

**Where the numbers go.** P2-T4, which already prints boot medians by vendor, the slowest ready boot,
dead launches, cut-short machines and dead-launch dollars. Nothing is lost.

### P2-F1: probe rate per card through the kernel versions: fix

**Verdict.** Fix. The RTX 3090 story, which explains how the cheapest card became cheapest, is one
of five equal lines.

**Problems.**
- Five saturated series with a legend. The 3090's dip (shoup −18%) and jump (+48% over eo) are not
  annotated.
- At 400 px the tick label "shoup + lookup" drops below the axis, out of line with the other ticks.
- "Probe" is undefined on the figure, and the fact that probes read 11–31% high is only in the caption.
- The 4080 and 5090 lines stop at shoup without saying "not probed".
- The headline gives four 2^x numbers, which a reader will not retain.

**Replacement.**
- Title: **Lookup schedules made the RTX 3090 48% faster after shoup had cost it 18%** (14 words).
- What it shows: Each line is one card's probe rate through the four kernel versions, in the order
  they were adopted. The value is the median over probed boxes, with whiskers from minimum to
  maximum. A probe is a short benchmark on one box and reads 11–31% above a sustained in-task rate.
- Why it matters: This kernel round moved the Salad RTX 3090 from last but one to first in cost per
  try ($0.083 to $0.050 in-task, P2-F4).
- x-axis: "Kernel version, in order of adoption", categories "mont32", "eo", "shoup", "shoup +
  lookup schedule".
- y-axis: "Probe rate per card, tries per second (2^x, log scale)", ticks every 0.5.
- Callouts:
  - on the 3090 line at shoup: "−18% (4 boxes)"
  - at shoup + lookup: "+48% over eo, same box"
  - a direct end label for each card, and "not probed" at the 4080 and 5090 line ends
- Highlight: RTX 3090 thick in the accent colour, other cards grey.
- Facts: `p2.kg.shoup_eo_3090` (−17.9%), `p2.kg.shoup_eo_3090_boxes` (4), `p2.kg.auto_3090`
  (+48.3%), `p2.kg.probe_above_lo/hi` (11/31%), `p2.cp.d4_3090_salad.intask` (0.083),
  `p2.cp.d5_3090_salad.intask` (0.050).

**Chart type.** A line (slope) chart is right.

### P2-F2: kernel gains, probe and live: fix

**Verdict.** Fix. 13 of its 18 rows repeat P2-T5 and P2-F1. The five live rows, which are the actual
confirmation, are at the bottom.

**Problems.**
- Two estimators that look identical: one-box probe ratios with min–max bars, and fleet ratios with
  bootstrap intervals.
- "new auto" and "pipe vs plain" are undefined.
- The reference line at 1 is unlabelled. At 400 px the labels move into the plot and the line runs
  through all 18 of them.
- The section's comparison (live against probe for the same change) needs two rows far apart.

**Replacement.**
- Title: **Live runs confirmed the kernel gains: Salad RTX 3090 1.70 times faster** (11 words).
- What it shows: One row per kernel change seen in live runs. The filled dot is the ratio of median
  in-task rates between two runs, with the bootstrap 95% interval over machines. The open diamond is
  the probe's paired gain for the same change on one box. The line at 1 is no change.
- Why it matters: The probe gains survived contact with real fleets. Per-try costs priced on the new
  kernel (P2-F4 and the D=64 projection) therefore rest on measured fleet speed, not on probes.
- y-axis rows:
  - "RTX 3090, Salad: eo → shoup + lookup (D4 → D5)"
  - "RTX 5080, Salad: eo → shoup (P1-D56 → D2)"
  - "RTX 5080, Vast: eo → shoup (P1-D56 → D2)"
  - "RTX 5080, Salad: shoup → shoup + pipe (D4 → D5)"
  - "RTX 5080, Salad: same kernel (D2 → D4), control"
- x-axis: "Rate after ÷ rate before, same card (linear)", 0.9–1.8.
- Reference: "no change = 1". Place the row labels left of the plot so the line never crosses them.
- Callouts: "1.70 (1.59–1.75) live vs 1.48 probe" and "control 0.99 (0.96–1.04)".
- Highlight: the 3090 row in the accent colour and the control row grey.
- Facts: `p2.live.salad3090_new` (1.70; 1.59–1.75), `p2.kg.auto_3090_ratio` (1.48),
  `p2.live.salad5080_shoup` (1.16; 1.08–1.26), `p2.kg.shoup_eo_5080_ratio` (1.16),
  `p2.live.vast5080_shoup` (1.25; 1.14–1.28), `p2.live.salad5080_pipe` (1.04; 1.00–1.09),
  `p2.kg.pipe_5080_ratio` (1.04), `p2.live.salad5080_same` (0.99; 0.96–1.04).

**Where the probe rows go.** P2-T5, which is already printed.

**Chart type.** A paired dot plot (live against probe), 5 rows.

### P2-F3: machine dollars per 2^40 tries on the probe: fix

**Verdict.** Fix. The ranking is clean, but it does not say that these are one-box lower bounds, and
it does not link the two cards sold on both vendors.

**Problems.**
- The title is neutral and the headline is 29 words.
- The same-card pairs (RTX 3090 and 5090) are split across the ranking, so the reader must assemble
  the vendor effect the text claims.
- Bars carry four significant figures ($0.0612) for one-box probes that read 11–31% high.
- Nothing on the figure says "lower bound", so it will be read as a price list.

**Replacement.**
- Title: **Probe screen: Salad cards cost $0.061–0.075 per 2^40 tries, Vast $0.094–0.162** (11 words).
- What it shows: Each bar is one card on one vendor: billed $/h divided by a one-box probe rate on
  the eo kernel. Probes read 11–31% above sustained rates, so every bar is a lower bound.
- Why it matters: This screen sent phase 2's runs to Salad RTX 5080s and 3090s. The run-measured
  prices that replaced it are P2-F4 and D64-F8.
- x-axis: "Machine cost, USD per 2^40 tries (probe rate, lower bound; linear from 0)".
- y-axis: card and vendor, sorted by cost.
- Callouts: two brackets, "RTX 3090: Salad $0.068, Vast $0.117" and "RTX 5090: Salad $0.075, Vast
  $0.099". Round values to three decimals.
- Highlight: Salad in blue, Vast in grey.
- Facts: `p2.pp.5080_salad_usd40` (0.061), `p2.pp.3090_salad_usd40` (0.068), `p2.pp.5090_salad_usd40`
  (0.075), `p2.pp.3090_vast_usd40` (0.117), `p2.pp.5090_vast_usd40` (0.099), `p2.pp.4070ti_vast_usd40`
  (0.094), `p2.pp.5070ti_vast_usd40` (0.162), `p2.kg.probe_above_lo/hi`.

**Chart type.** Sorted bars are fine. A dot plot with connectors between same-card pairs would be
slightly better.

### P2-F4: dollars per 2^40 tries by card, vendor and kernel, four bases: fix

**Verdict.** Fix. 28 bars to make one point.

**Problems.**
- 7 rows × 4 bases. The figure is 948 px tall at 1280 and 1,244 px at 400. The "2 × tail" basis is
  a sensitivity case, not a result.
- Labels are code names ("shoup+pipe_csb_fence", "shoup+plain").
- The finding row (Salad 3090, D5) is not highlighted. Its earlier self (3090 on eo, D4, $0.083),
  which shows what the kernel did, is not linked to it.
- The tail bases carry bootstrap intervals that make an assumed tail look measured.

**Replacement.**
- Title: **On the new kernel the Salad RTX 3090 was cheapest: $0.050 per 2^40 tries in-task** (15 words).
- What it shows: One row per card, vendor and kernel in D2, D4 and D5. The filled dot is the in-task
  cost (billed $/h over the in-task rate, with the bootstrap 95% interval over machines). The open dot
  is all rented time plus one assumed billing tail per machine.
- Why it matters: This made the Salad RTX 3090 the card of the phase-2 D=64 projection. Its lead over
  the Salad RTX 5080 rests on the unmeasured tail: 20.5% with no tail, 12% at the assumed 1,860 s and
  3% at twice that. Phase 4 later found the Salad cards within noise of each other (D64-F8).
- x-axis: "Cost, USD per 2^40 tries (linear, from 0)".
- y-axis rows:
  - "RTX 3090 · Salad · shoup + lookup (D5)"
  - "RTX 5080 · Salad · shoup + pipe (D5)"
  - "RTX 5090 · Salad · shoup (D4)"
  - "RTX 5080 · Salad · shoup (D4)"
  - "RTX 5080 · Salad · shoup (D2)"
  - "RTX 3090 · Salad · eo (D4)"
  - "RTX 5080 · Vast · shoup (D2)"
- Callouts: on the top row, "$0.050 (0.049–0.051), 28 machines; $0.073 with the tail". An arrow
  from the "RTX 3090 · eo (D4) $0.083" row to the top row labelled "kernel change".
- Highlight: both 3090 rows in the accent colour, others grey.
- Facts: `p2.cp.d5_3090_salad.intask` (0.050; 0.049–0.051), `p2.cp.d5_3090_salad.machines_rate`
  (28), `p2.cp.d5_3090_salad.tail1` (0.073), `p2.cp.d4_3090_salad.intask` (0.083),
  `p2.lead3090.tail0/tail1/tail2` (20.5/12/3%), `p2.salad_tail_s` (1,860).

**Where the other two bases go.** "All rented, no tail" and "2 × tail" to P2-T8, which is already
printed.

**Chart type.** A dumbbell (two points per row).

### P2-F5: in-task rate of each machine in D2, D4, D5: cut

**Verdict.** Cut. D64-F9 shows the per-machine spread with 403 machines, and P2-F2 shows the 3090's
jump.

**Problems.**
- Two messages (a coefficient of variation of 4–12%, and "between boxes, not over time"). Neither is
  visible: the chart has no time axis at all.
- Code-name labels.
- Fractional x ticks (2^27.5…2^31).

**Where the numbers go.** A table "In-task rate per machine: median, CV, machines, per card × vendor
× run". The 4–12% and 0.1% sentence stays in `p2-price`. Facts: `p2.rate.machine_cv_lo/hi`,
`p2.rate.task_cv_max`.

### P2-F7: groups solved against the goal clock, D2, D4, D5: cut

**Verdict.** Cut. It cannot show its own finding, and it reports D4/D5 on a different basis from
EN-F4.

**Problems.**
- Three panels on 0–1,024 linear axes. The late shortfall the headline claims ("fell below it in
  their last groups") is invisible at both widths.
- The headline gives "1.60 and 1.69 times the mean tries". Those are tries searched, 17–27%
  estimated and "not calibrated". EN-F4, CMP-T3 and the Summary give the same runs as 1.559 and 1.530
  (calibrated effective tries). A reader meets two numbers for one quantity.
- 1,364 px tall at 400 px.

**Where the numbers go.** P2-T9 already holds both bases. Point readers to EN-F4. The text must name
the basis every time it states a D4/D5 multiple. Facts: `p2.d4.tries_over_EW` (1.60),
`p2.d5.tries_over_EW` (1.69), `en.prior.D4.w_over_ew` (1.559), `en.prior.D5.w_over_ew` (1.530).

### P2-F9: run time against the time simulated for each fleet: cut

**Verdict.** Cut. The same percentiles (58.8, 98.8, 98.6) are in EN-F4 and P2-T9.

**Problems.**
- Simulated and observed values are in two separate groups, so D4's simulation must be matched to
  D4's observation across the chart.
- The observed dots carry no percentile labels.

If it is kept anyway, use one row per run: the band, the observed dot and the percentile label.

**Where the numbers go.** P2-T9. Facts: `p2.d2/d4/d5.sim_pct`.

### P2-F8: fleet try rate per minute, D2, D4, D5: fix

**Verdict.** Fix. A 10-octave y-axis flattens a story told in 0.6 of an octave.

**Problems.**
- The y-axis spans 2^26–2^36 because of the first-minute ramp. D4's gap (2^34.32 against 2^34.95) is
  about 10 px. At 400 px six tick labels crowd the axis.
- The optimiser's swap, which is the event the headline names, is not marked.
- The three lines are told apart only by dash pattern, through a legend.

**Replacement.**
- Title: **D4's optimiser opened on slow RTX 3090s: 2^34.32 tries/s until it swapped them** (13 words).
- What it shows: Each line is one run's fleet tries per second, minute by minute after the first 10
  minutes. D2 ran 48 RTX 5080s. D4 let the optimiser choose among Salad cards. D5 repeated D4 on the
  lookup kernel.
- Why it matters: An optimiser started without measured rates rents the card that is cheapest per
  hour, which on the old kernel was the dearest per try. D4's fleet needed 106 minutes to search the
  mean work, against D5's 94.
- x-axis: "Minutes since version 0 (linear)", starting at minute 10.
- y-axis: "Fleet tries per second (2^x, log scale)", 2^33.5–2^35.5, ticks every 0.5.
- Callouts:
  - a D4 bracket over minutes 10–60: "2^34.32: 24 RTX 3090s on the old kernel; 51% of D4's searching"
  - D4's last 30 minutes: "2^34.95 after 14 swaps"
  - direct end labels "D2", "D4", "D5"
- Highlight: D4 in the accent colour, D2 and D5 grey.
- Facts: `p2.d4.log2_rate_after_ramp` (34.32), `p2.d4.log2_rate_last30` (34.95),
  `p2.d4.opening_3090` (24), `p2.d4.share_3090_search_pct` (51), `p2.d4.optimiser_swapped` (14),
  `p2.d4.EW_fleet_min` (106), `p2.d5.EW_fleet_min` (94), `p2.d4.window_lo/hi` (10–60).

**Chart type.** Line chart with a zoomed y-axis.

### P2-F10: phase-2 spend by workstream and run: cut

**Verdict.** Cut. P2-T15 prints the same split, and the tail message belongs to CMP-F2.

**Problems.**
- Workstream codes ("A probes", "C lookup round").
- Four bars of $0.64–$1.55 sit next to bars of $14–23.
- The title is neutral.

**Where the numbers go.** P2-T15. Add D1–D5 as rows under workstream D, using the spend figures
already in P2-T9 and `p2-runs`. Facts: `p2.ws.*`, `p2.spend.tail_salad`.

---

## Slow D=56 endings

### EN-F1: law of the work to solve all groups, and the eight runs: merge with EN-F4

**Verdict.** Merge with EN-F4. A histogram of 8 runs is 8 dots, and EN-F4 draws the same runs
against the same law.

**Problems.**
- Bins of 0.1 hold 0–2 runs.
- The observed bars do not separate the earlier runs from E1–E4, so the reader cannot see which runs
  sit in the tail.
- "Expected" is a step in fractions of a run out of eight, which reads oddly.
- The 99th percentile (1.59) named in the headline is not drawn.

**What survives.** The law's shape becomes the band and percentile lines in EN-F4 (spec below).

### EN-F2: matches found against expected, by groups open: fix

**Verdict.** Fix. The test is right, but the pre-registered row looks like every other row and the
two series use different bins.

**Problems.**
- The deciding row (E1–E4, 50 or fewer groups open: 1.016, 1.000–1.032) is row 6 of 11 and drawn
  like the rest. "≤50" overlaps the three bins above it but is drawn as one of them.
- The earlier series' pooled row is "3–50", not "≤50", and it has no "1–2" bin. Neither difference
  is explained.
- The reference line at 1 is unlabelled. At 400 px it crosses both group headers.
- "Detection" (in the headline) is undefined, and the x title "Observed / expected" does not say of
  what.

**Replacement.**
- Title: **With 50 or fewer groups open, matches found met the law: 1.016** (12 words).
- What it shows: Each dot is matches found divided by matches expected (tries × keys ÷ 2^56) in one
  band of groups still open, with its exact Poisson 95% interval. The top series is E1–E4 with every
  try counted. The bottom series is the earlier runs' verified tasks, the only tries counted then.
- Why it matters: The pre-registered rule flags a defect only if the ≤ 50 interval lies wholly below
  1. It does not, so late detection is cleared and D=64 needs no correction for it.
- x-axis: "Matches found ÷ matches expected (linear)", 0.7–1.5.
- y-axis: bins "more than 200", "51–200", "11–50", "3–10", "1–2", then, set apart, "50 or fewer,
  pooled: the pre-registered test".
- Reference: a line at 1 labelled "law". The region left of 1 shaded and labelled "the rule fires
  only if the whole interval is here".
- Callouts: on the test row, "15,327 matches: 1.016 (1.000–1.032)". On the earlier series, "3–50
  open: 0.928 (0.802–1.068), verified tasks only".
- Highlight: the test row in the accent colour with a larger dot. Everything else grey.
- Facts: `en.det.pooled.le50` (1.016; 1.000–1.032; n 15,327), `en.det.pooled.gt200` (0.990),
  `en.det.pooled.51-200` (0.992), `en.det.pooled.11-50` (1.024), `en.det.pooled.3-10` (1.021),
  `en.det.pooled.1-2` (0.996), `en.prior.detection_3_50` (0.928; 0.802–1.068).

**Chart type.** A forest plot is right.

### EN-F3: matches against expected with ≤ 50 groups open, per run: cut

**Verdict.** Cut. Four intervals that all contain 1, already printed in EN-T6's last row.

**Problems.**
- The headline's "(1.012–1.019)" is the range of four point estimates, written like an interval.
- The x-axis runs 0.97–1.06, which makes ±1% look like a large spread.
- The "pooled" row duplicates EN-F2.

**Where the numbers go.** EN-T6, row "≤50". Keep the sentence "Each run's own ≤ 50 interval contains
1 (point values 1.012–1.019)". Facts: `en.det.E1.le50` … `en.det.E4.le50`.

### EN-F4 (absorbs EN-F1): work to solve every group, the eight D=56 runs: fix

**Verdict.** Fix. This is the figure behind conclusion 6, but the law's range is drawn on every row
as if it were each run's uncertainty.

**Problems.**
- The bar on every row is the same law range (0.735–1.448), not an interval on the dot. Readers of
  forest plots will read it as a confidence interval.
- The headline is about percentiles, but the dots carry none.
- The basis difference (calibrated, 4–26% estimated, against measured) appears only in group headers.
- The reference line is unlabelled. At 400 px it crosses the header text.
- D4 (1.559) and D5 (1.530) sit beyond the drawn range, but the 95th and 99th percentile lines are
  not drawn.

**Replacement.**
- Title: **Three earlier D=56 runs needed 1.44–1.56× the mean work; four new runs 0.77–1.06×** (13 words).
- What it shows: Each dot is one run's work to solve all 1,024 groups (W) divided by the law's mean
  (E[W]). The shaded band is the law's central 95% (0.735–1.448), the dashed lines are its 95th and
  99th percentiles, and each dot is labelled with its percentile.
- Why it matters: The four unselected runs were ordinary (Fisher P = 0.93). D=64 is therefore planned
  at 1.0 × E[W] with the law's spread, without the 1.441× hedge carried until then.
- x-axis: "Work to solve every group ÷ the law's mean, W/E[W] (linear)", 0.6–1.7.
- y-axis, two groups:
  - "Earlier runs, chosen because they ended slowly (calibrated tries, 4–26% estimated)": P1-D56,
    D2, D4, D5.
  - "Pre-registered runs (measured tries)": E1–E4.
- Reference: the band "law: central 95%". Dashed lines "95th percentile 1.344" and "99th 1.585". A
  line at 1 labelled "law's mean". Optionally, EN-F1's expected density as a thin shape along the top
  edge, with no second axis.
- Callouts: percentile labels on the dots (97th, 59th, 99th, 99th; 69th, 17th, 6th, 11th). Group
  notes: "combined P = 8.6 × 10^−4, but selected" and "Fisher P = 0.93".
- Highlight: earlier runs in the accent colour, E1–E4 in blue.
- Facts: `en.prior.P1/D2/D4/D5.w_over_ew` (1.438/1.005/1.559/1.530), `en.prior.*.pct`
  (97.3/58.8/98.8/98.6), `en.E.w_over_ew_min/max` (0.771/1.055), `en.E1..E4.pct`
  (68.6/16.6/5.8/11.1), `en.law.q025/q975` (0.735/1.448), `en.law.q95` (1.344), `en.law.q99` (1.585),
  `en.prior.fisher_p` (8.6 × 10^−4), `en.verdict.fisher_p` (0.93), `en.d64.excess` (1.441).

**Chart type.** A dot plot over one shared reference band.

### EN-F5 and EN-F6: end-phase solution rate (merge into one figure)

**Verdicts.** EN-F5: merge with EN-F6. EN-F6: merge with EN-F5. One comparison (earlier against new
endings) is split over two figures and 20 rows.

**Problems (both).**
- "Bulk rate" is undefined on both figures. It is calibrated on solutions 2–974.
- EN-F5's per-run rows (50 solutions each) all overlap. The finding is the pooled pair, 0.854 against
  1.263.
- EN-F6's most striking values are not annotated: the last two groups ran at 0.42 (earlier) and 1.64
  (new), from 8 solutions each.
- ">200 is near 1 by construction" is disclosed only in the caption.
- Unlabelled reference lines cross the headers at 400 px.

**New figure (keep id EN-F5; place it in `en-exploratory` and cross-refer from `en-m4`).**
- Title: **Earlier runs ended at 0.85 of their own pace; new runs at 1.26** (12 words).
- What it shows: For each band of groups still open, the two dots are the pooled solution rate
  relative to each run's own rate over solutions 2–974. Accent marks the four earlier runs and blue
  marks E1–E4, each with a 95% interval. The bottom row is the ≤ 50-open measure that was
  pre-registered.
- Why it matters: Neither ending is explained, and no decision rule used this measure. The D=64 plan
  therefore carries no ending factor, and this remains an open analysis item.
- x-axis: "Solution rate ÷ the run's own bulk rate (linear)", 0–3.
- y-axis: "more than 200 (calibration span, ≈ 1 by construction)", "51–200", "11–50", "3–10", "1–2
  (8 solutions per series)", then, set apart, "50 or fewer, pooled (pre-registered)". Mark the E1–E4
  values in the bins as exploratory.
- Reference: a line at 1 labelled "same pace as the bulk".
- Callouts: "last two groups: 0.42 vs 1.64" and "≤ 50: 0.854 (0.740–0.977) vs 1.263 (1.094–1.451)".
- Highlight: the ≤ 50 row and the 1–2 row.
- Facts: `en.prior.end_ratio_pooled` (0.854; 0.740–0.977), `en.end.pooled` (1.263; 1.094–1.451),
  `en.prior.rate_bin.*` (1.006/0.970/0.886/0.925/0.424), `en.expl.rate_bin.*`
  (1.003/0.975/1.295/1.068/1.641).

**Where the per-run rows go.** EN-T8, which is already printed.

**Chart type.** A paired dot plot by bin, with the two series offset.

### EN-F7: groups solved through time, E1–E4: cut

**Verdict.** Cut. Four indistinguishable panels, the report itself says the band "is not a test",
and no conclusion rests on the figure.

**Problems.**
- 1,603 px tall at 400 px.
- Excursions of ±3 sd are invisible at a 0–1,024 scale.
- "91% of points inside" counts serially correlated points.

If it must stay, use one panel: (observed − expected) ÷ sd against minutes for the four runs
overlaid, lines at ±1.96 labelled "pointwise 95%", and "E1 −3.25 sd (early)" annotated. Facts:
`en.solved_t.frac_in_band` (0.907), `en.E1.solved_t.max_z` (−3.25).

**Where the numbers go.** The existing sentence in `en-exploratory`.

---

## D=64 programme

### D64-F5: observed/expected matches for every run: split

**Verdict.** Split. Its 36 rows duplicate D64-T5, which is printed directly above it, seven of the
rows are uninformative, and the two rows that carry the result are at the bottom.

**Problems.**
- Row labels are run ids ("b2-rtx3090-salad-d64").
- Seven block-2 D=64 rows have 0–2 matches. Their intervals run off both edges (up to 18.665), and
  the zero-match rows put an open circle on the left edge that touches the label at 400 px.
- The pooled rows are last, the same size as every other row, and not highlighted.
- The axis is cut at 0.7–1.4, and the clipping is disclosed only in the caption.
- The reference line is unlabelled.

**New figure A (keep the id; better placed in `cmp-known` or next to conclusion 3).**
- Title: **Matches followed the law at every D: 1.002 at D=52, 1.021 at D=64** (13 words).
- What it shows: Each dot is observed ÷ expected matches (expected = tries × K ÷ 2^D) for one body of
  evidence, with its exact Poisson 95% interval. The line at 1 is the law, and the ±5% band is the
  precision the D=64 stop rule aimed for.
- Why it matters: Run time and cost at D=64 follow from tries per second and price per try by
  arithmetic. The projection (D64-F16) needs no correction factor for detection.
- Rows:
  - "D=52 · 26 runs pooled (phase 4) · 260,761 matches": 1.002 (0.998–1.006)
  - "D=56 · E1–E4, ≤ 50 groups open (phase 3) · 15,327": 1.016 (1.000–1.032)
  - "D=56 · verified tasks of four runs (phases 1–2) · 3,765": 0.980 (0.949–1.012)
  - "D=64 · main run, block 5 · 1,537": 1.021 (0.971–1.073)
- x-axis: "Matches found ÷ matches expected (linear)", 0.9–1.1.
- Reference: "law = 1". A shaded band at 0.95–1.05 labelled "±5%: the stop rule's target".
- Highlight: the D=64 row in the accent colour.
- Facts: `d64.all.D52.match_ratio` (1.002; 0.998–1.006), `d64.all.D52.matches_observed` (260,761),
  `en.det.pooled.le50` (1.016), `p2.detect.pooled` (0.980; 0.949–1.012), `p2.detect.pooled_obs`
  (3,765), `d64.b5.match_ratio` (1.021; 0.971–1.073), `d64.b5.matches_observed` (1,537),
  `d64.b5.match_ratio_half_width` (0.050).

**Part B.** Per-run rows stay in D64-T5. Add one sentence: "26 of 26 D=52 runs' intervals contain
1; block 2's seven D=64 runs found 4 matches against 5.02 expected." Facts:
`d64.all.D52.runs_ci_contains_1`, `d64.b2.D64.matches_observed`, `d64.b2.D64.matches_expected`.

**Chart type.** A 4-row forest plot.

### D64-F1: cumulative matches against time, block 5: fix

**Verdict.** Fix. A line rising from 0 to 1,537 cannot show a 2% deviation. Plot the ratio.

**Problems.**
- On a 0–1,750 count axis, observed and expected overlap for 100 minutes. "Inside the band at every
  minute" cannot be checked by eye.
- The decision this run supports (stop at ±5%) is not on the chart.
- The lower panel's purpose (showing the ramp) is unstated.

**Replacement.**
- Title: **The D=64 main run matched the law: 1,537 matches found, 1,505.3 expected** (12 words).
- What it shows: The line is cumulative observed ÷ expected matches at each minute. The funnel is the
  95% Poisson range of that ratio, which narrows as matches accumulate. The line at 1 is the law, and
  the dashed lines are ±5%.
- Why it matters: The run stopped when its interval reached ±5% (1.021, 0.971–1.073), the precision
  the D=64 projection's premise ("the law holds") needed. The lower panel shows the fleet's ramp.
- x-axis: "Minutes since the run started (linear)". Start at the first minute with at least 32
  expected matches, because earlier ratios are noise.
- y-axis: "Observed ÷ expected matches, cumulative (linear)", 0.8–1.2.
- Reference: "law = 1" and dashed "±5%".
- Callouts: at the end, "1.021 (0.971–1.073): stop rule met". Somewhere visible: "inside the 95%
  band at all 104 minute marks".
- Highlight: the observed line dark, the funnel light.
- Facts: `d64.b5.matches_observed` (1,537), `d64.b5.matches_expected` (1,505.3),
  `d64.b5.match_ratio` (+CI), `d64.b5.match_ratio_half_width` (0.050),
  `d64.b5.matches_t.frac_in_band` (1.0), `d64.b5.matches_t.minutes` (104).

**Chart type.** A running-ratio (funnel) plot.

### D64-F2: solved groups against time, block 5: fix

**Verdict.** Fix. This is the one quantity that leaned away from the law, and it is drawn so the
lean is a sliver.

**Problems.**
- On a linear 0–1,000 axis the lead is a thin band. The claim that the curve "left its band
  upward at 5.6% of lines" cannot be seen.
- The headline is 27 words in two clauses.

**Replacement.**
- Title: **Solved groups ended 1.5 standard deviations above the law: 809 against 788.6** (12 words).
- What it shows: The line is observed minus expected solved groups, in standard deviations of the
  expected count, at each of 300 times. The band is ±1.96 (pointwise 95%). Points are serially
  correlated, so the chart describes one trajectory and is not a test.
- Why it matters: It is the only D=64 quantity that leaned away from the law. The lean is within
  chance, but a bias of a few percent cannot be excluded from one run. That is why a second long D=64
  run is listed as open.
- x-axis: "Minutes since the run started".
- y-axis: "Observed − expected solved groups (standard deviations)", −3 to +5.
- Reference: the band "±1.96: pointwise 95%" and a line at 0 labelled "law".
- Callouts: z at 26, 52, 78 and 104 min: +1.55, +1.88, +1.38, +1.52. "Above the band for 5.6% of
  lines, never below." "Largest after the first 100 expected solves: 2.3 sd."
- Highlight: the line in the accent colour.
- Facts: `d64.b5.solved_observed` (809), `d64.b5.solved_expected` (788.6), `d64.b5.solved_z` (1.52),
  `d64.b5.solved_t.at25/at50/at75/at100.z`, `d64.b5.solved_t.frac_above_band` (0.056),
  `d64.b5.solved_t.frac_below_band` (0), `d64.b5.solved_t.max_z_after_100` (2.34).

**Chart type.** A z-score residual line.

### D64-F3: cumulative matches, block 4 largest rung: cut

**Verdict.** Cut. At an 80,000-match scale the band and the expected curve are hidden under the
observed line. All the figure says is "the line goes up".

**Where the numbers go.** The D=52 law is shown by the pooled D=52 row of the new D64-F5 (1.002), and
this rung's own ratio, 0.999, is in D64-T5. Facts: `d64.all.D52.match_ratio`,
`d64.b4.61816f.match_ratio`.

### D64-F4: solved groups, block 4 largest rung: cut

**Verdict.** Cut. The curve saturates by minute 7, and 22 of its 29 minutes are a flat line.

**Problems.**
- Stat lines arrive in batches, which makes the observed curve jump in steps (100 → 470 → 750 →
  910). The steps look like misses.
- The y-axis runs to 1,200 for a quantity capped at 1,024.
- The caption admits the figure's role is only "the law at the other end of the range", and the
  pooled D=52 ratio already shows that.

**Where the numbers go.** One sentence: "at D=52 the largest fleet solved all 1,024 groups inside the
pointwise band".

### D64-F8: in-task cost per 2^40 tries by card and provider: fix

**Verdict.** Fix. 23 rows from three different estimators. The comparison in the title needs rows
2–6 apart.

**Problems.**
- Rows mix per-run values (three-machine bootstrap), "mean of the two runs" whose range is drawn like
  an interval, and block-5 values that duplicate D64-F14.
- At 400 px labels sit above their dots and the figure is 1,449 px tall.

**Replacement.**
- Title: **In-task, Salad cost $0.053–0.062 per 2^40 tries; Vast $0.085–0.106** (10 words).
- What it shows: One row per card. The blue dot is Salad's in-task cost and the orange dot Vast's,
  each the mean of a D=52 and a D=64 run of three machines. The whisker spans the two runs' values;
  it is not a confidence interval.
- Why it matters: The provider moves the price more than the card does. Every Vast card costs more
  than every Salad card, while the three Salad cards are within the run-to-run noise factor of 1.13
  of each other. Choose the provider first.
- x-axis: "In-task cost, USD per 2^40 tries (linear, from 0)".
- y-axis rows: "RTX 3090", "RTX 4090 (no Salad supply)", "RTX 5080", "RTX 5090".
- Callouts: the value beside each dot.
- Highlight: provider colours, with a grey connector between the two dots of a row.
- Facts: `d64.hw.3090.salad.mean.usd_per_2p40_in_task` (0.053), `d64.hw.3090.vast.mean…` (0.106),
  `d64.hw.4090.vast.mean…` (0.085), `d64.hw.5080.salad.mean…` (0.062), `d64.hw.5080.vast.mean…`
  (0.095), `d64.hw.5090.salad.mean…` (0.057), `d64.hw.5090.vast.mean…` (0.098),
  `d64.noise.cost_two_run_95pct_factor` (1.13), `d64.hw.4090.salad.missing`.

**Where the other rows go.** Per-run rows to D64-T8, which is already printed. Block-5 rows to
D64-F14.

**Chart type.** A dumbbell.

### D64-F9: sustained rate of every machine: fix

**Verdict.** Fix. Providers are not paired by card, and the plotted population is not the one the
headline's number comes from.

**Problems.**
- Rows are ordered Salad cards, then Vast cards. The 5080 pair named in the headline sits four rows
  apart.
- Population mismatch:
  - The figure plots 403 machines in 34 runs, block 5 at K = 2^26 included.
  - The "same rate on each" claim comes from D64-T9: blocks 2–4, K ≤ 2^24, 262 machines.
  - In block 5 Vast ran at 0.93 of Salad, so the figure's own Vast 5080 cloud contains the
    counter-example.
- The headline carries two messages (a spread of about 9%, and provider parity).

**Replacement.**
- Title: **RTX 5080s ran at the same rate on Salad and Vast: 2^29.43 each** (11 words).
- What it shows: Each dot is one machine's median sustained rate over blocks 2–4 (K up to 2^24).
  Rows pair the two providers for each card, and the tick is the mean of the machines.
- Why it matters: Speed does not separate the providers, so choosing a provider is a price decision
  (D64-F14). The machine-to-machine spread of about 9% (one sd) is also why three-machine runs cannot
  rank cards closer than that.
- x-axis: "Sustained tries per second per machine (2^x, log scale)", ticks every 0.5.
- y-axis: "RTX 3090 · Salad / Vast", "RTX 4090 · Vast", "RTX 5080 · Salad / Vast", "RTX 5090 · Salad /
  Vast".
- Callouts: "Salad 139 machines, 2^29.43 (29.41–29.45); Vast 75, 2^29.43 (29.40–29.45)". A footnote
  mark: "block 5 (K = 2^26, same hours): Vast at 0.93 of Salad, see D64-F14".
- Highlight: the 5080 rows in provider colours, the other cards grey.
- Facts: `d64.machine_rate.5080.salad.K_le_2p24` (29.43; n 139; CI), `d64.machine_rate.5080.vast.K_le_2p24`
  (29.43; n 75; CI), `d64.machine_rate.sd_pooled` (0.127 log2, about 9%), `d64.b5.vast_over_salad.rate`
  (0.93; 0.90–0.99).

**Chart type.** A strip chart is right.

### D64-F14: block 5 cost per 2^40 tries by provider and basis: fix

**Verdict.** Fix. The ratios in the title and the reason the gap shrinks are not on the chart, and a
third series adds ink without meaning.

**Problems.**
- The "all" series (the fleet blend) adds nothing to a Salad-against-Vast comparison and takes a
  third of the ink.
- The 1.9× and 1.3× in the title appear nowhere on the chart.
- Only the third basis has intervals.
- The cause of the narrowing (Salad's 61% launch yield against Vast's 92%) is only in the caption.
- Provider colours change by theme: blue/orange in d00, slate/black in d01, red/grey in d09.

**Replacement.**
- Title: **Salad's lead shrinks from 1.89× in-task to 1.30× once dead launches and tails are paid** (15 words).
- What it shows: One row per cost basis for the main D=64 run (RTX 5080, same hours): tries performed
  (in-task), all rented time including boot and dead launches, and all rented plus one assumed
  billing tail per machine. The blue dot is Salad and the orange dot Vast.
- Why it matters: Salad stays cheaper on every basis, but the margin that decides it depends on
  Salad's 61% launch yield and its unmeasured 1,860 s tail. A plan priced on in-task cost alone
  understates Salad's real cost.
- x-axis: "Cost, USD per 2^40 tries (linear, from 0)".
- y-axis rows: "In-task (tries performed)", "All rented time (boot, idle, dead launches)", "All
  rented + one assumed tail".
- Callouts:
  - values at every dot: $0.063 / $0.119, $0.095 / $0.151, $0.132 / $0.172
  - ratios at the right end of rows 1 and 3: "Vast 1.89× (1.76–2.02)" and "1.30× (1.13–1.49)"
  - beside row 2: "only 61% of Salad rentals ever counted a line; Vast 92%"
- Highlight: provider colours. Drop "all".
- Facts: `d64.b5.salad.usd_per_2p40_in_task` (0.063), `d64.b5.vast.usd_per_2p40_in_task` (0.119),
  `d64.b5.salad.usd_per_2p40_all_rented` (0.095), `d64.b5.vast.usd_per_2p40_all_rented` (0.151),
  `d64.b5.salad.usd_per_2p40_all_rented_tail_k1` (0.132), `d64.b5.vast.usd_per_2p40_all_rented_tail_k1`
  (0.172), `d64.b5.vast_over_salad.intask` (1.89; 1.76–2.02), `d64.b5.vast_over_salad.tail` (1.30;
  1.13–1.49), `d64.b5.salad.launch_yield` (0.61), `d64.b5.vast.launch_yield` (0.92). No fact gives the
  ratio on the middle basis, so label values there, not a ratio.

**Chart type.** A horizontal dumbbell per basis.

### D64-F6: sustained rate per machine against table size K: fix

**Verdict.** Fix. Absolute rates make the RTX 3090's drop look like the 5080's wobble, and the
decision rule this figure fed is not drawn.

**Problems.**
- Five series in a legend. The large-fleet 5080 markers sit on top of the block-3 points at 2^22 and
  2^26 at both widths.
- The pre-registered rule (K is allowed if the rate is at least 0.8 × the K = 2^22 rate) is missing.
  It is the decision that set K = 2^26.
- The headline says "drops for the RTX 3090 at 2^26" without saying how much.
- Quarter-octave y ticks (2^28.50, 2^28.75, …).
- At 400 px the legend wraps to three lines.

**Replacement.**
- Title: **At 2^26 keys the RTX 5080 kept 0.98× its rate; the 3090 0.81×** (13 words).
- What it shows: Each line is one card's median sustained rate at table size K, divided by its own
  rate at K = 2^22 (three Salad machines per point, D=52), with bootstrap intervals. The line at 1 is
  no change, and the dashed line at 0.8 is the pre-registered threshold for choosing K.
- Why it matters: K = 2^26 (groups of 2^16 keys for the D=64 solve) costs the RTX 5080 nothing. The
  RTX 3090, cheapest in-task, drops to 0.81× there with an untested cause. Price the solve on 5080s,
  or re-test the 3090 at 2^26 first.
- x-axis: "Table size K, keys (2^x)", ticks 2^18, 2^20, 2^22, 2^24, 2^26.
- y-axis: "Rate ÷ the same card's rate at 2^22 keys (linear)", 0.7–1.2.
- Reference: "no change = 1" and "rule R-M16: K usable if ≥ 0.8×".
- Callouts: at 2^26, "RTX 5080 0.98×" and "RTX 3090 0.81× (0.75–1.07); 0.89× over all 24 earlier
  3090 machines". At the RTX 5090's last point (2^24): "1.08×".
- Highlight: RTX 3090 in the accent colour, RTX 5080 dark, RTX 5090 grey. Move the large-fleet points
  to the text, since they are confounded by hosts, hour and D.
- Facts: `d64.k.5080.ratio_2p26_over_2p22.block3` (0.979), `d64.k.3090.ratio_2p26_over_2p22` (0.814;
  0.747–1.074), `d64.k.3090.machines.ratio_2p26_over_le2p24` (0.893), `d64.k.rule.threshold` (0.8),
  `d64.k.5090.ratio_2p24_over_2p22` (1.08).

**Chart type.** A ratio-to-reference line chart.

### D64-F7: rate of three splits of K = 2^22: fix

**Verdict.** Fix. It is framed as "changes the rate by at most 14%" when the finding is no effect,
and the axis uses fractional exponents.

**Problems.**
- The x ticks are 2^29.3…2^29.8, which nobody reads.
- The 1.144 row (N = 2^14) is 2.1 sd of a three-machine median, which is noise, yet it is the number
  in the headline.
- The row the D=64 recommendation uses (M = 2^16) is not highlighted.

**Replacement.**
- Title: **Splitting 2^22 keys into 2^16-key groups left the RTX 5080's rate unchanged (1.02×)** (13 words).
- What it shows: Each dot is the median sustained rate of three Salad RTX 5080 machines for one way of
  splitting K = 2^22 keys into N groups of M keys, divided by the (N = 2^10, M = 2^12) split's rate,
  with bootstrap intervals.
- Why it matters: The group size M can be chosen for cost alone, so the D=64 projection's M = 2^16
  carries no speed penalty.
- x-axis: "Rate ÷ the (2^10 groups × 2^12 keys) split's rate (linear)", 0.8–1.3.
- y-axis: "2^14 groups × 2^8 keys", "2^10 × 2^12 (reference)", "2^6 × 2^16".
- Reference: "no change = 1".
- Callouts: values 1.144, 1.000, 1.021, and "range = 2.1 sd of a three-machine median".
- Highlight: the 2^16-key row in the accent colour.
- Facts: `d64.split.N64_M65536.over_ref` (1.021), `d64.split.N16384_M256.over_ref` (1.144),
  `d64.split.range_in_run_sds` (2.1).

**Chart type.** A three-row forest plot on a ratio axis.

### D64-F10: aggregate rate against machines alive: fix

**Verdict.** Fix. On log-log axes the data and the ideal line coincide, so any deviation under 10% is
invisible.

**Problems.**
- The figure is a diagonal line that any fleet would draw.
- Efficiency labels collide at the top right ("0.98", "0.95"). At 400 px the "perfect scaling" label
  overlaps the line and the "0.967" label.
- The three estimated efficiencies (no same-setup one-machine reference) look exactly like the three
  measured ones.
- y ticks run 2^29…2^37.

**Replacement.**
- Title: **Fleets scaled linearly to 115 machines: efficiency 0.950–1.085, log-log slope 0.979** (11 words).
- What it shows: Each dot is the fleet's aggregate tries per second divided by (machines × one
  machine's rate), the median over steady minutes. Hollow dots have no same-setup one-machine
  reference. The line at 1 is perfect scaling, and the band is one machine's own spread (about 9%).
- Why it matters: The D=64 projection can price time by card count (6.3 h on 135 cards). 135 is
  beyond the largest fleet measured, so that wall time extrapolates this line.
- x-axis: "Machines alive (log2 scale)", ticks 1, 2, 4, 8, 16, 32, 64, 128.
- y-axis: "Scaling efficiency: aggregate ÷ (n × one machine) (linear)", 0.8–1.2.
- Reference: "linear scaling = 1" and a shaded ±9% band "one machine's spread".
- Callouts: the value on each dot, plus "slope 0.979 (0.948–1.010), n = 6 fleets".
- Facts: `d64.scale.n1/n4/n16/n62/n94/n115.efficiency` (0.997/1.085/0.967/0.976/0.980/0.950),
  `d64.scale.loglog_slope` (0.979; 0.948–1.010), `d64.machine_rate.sd_pooled`,
  `d64.proj.M2p16.wall_hours_135` (6.3).

**Chart type.** An efficiency plot instead of log-log.

### D64-F11: laptop loop scheduled tick against machines alive: fix

**Verdict.** Fix. It shows growth with no threshold, so the reader cannot tell whether 73 s is fine
or fatal.

**Problems.**
- The designed tick interval (30 s) is not drawn.
- The 95th percentile zig-zags (101 → 142 → 98 s) and is as loud as the median.
- At 400 px "projection at 135: 84 s" collides with the p95 line, and "fit" sits on top of the fitted
  line.
- The Summary's "past about 150 machines" recommendation has no visible basis on the figure.

**Replacement.**
- Title: **The laptop loop's tick grows 0.57 s per machine: 73 s at 115** (12 words).
- What it shows: Dots are the median duration of the loop's scheduled ticks at each fleet size, with
  the 95th percentile in grey. The line is the straight-line fit, 7.2 s + 0.567 s per machine, dashed
  beyond 115. The horizontal line is the 30 s interval the tick was designed for.
- Why it matters: The tick passed its 30 s interval between the 16- and 62-machine rungs without
  slowing throughput (all 20,106 block-5 lines judged). Past about 150 machines the loop must be made
  cheaper or sharded before a fleet grows further.
- x-axis: "Machines alive (linear)", 0–140.
- y-axis: "Scheduled tick duration, seconds (linear, from 0)".
- Reference: "designed tick interval 30 s" (confirm that lab 0.15.1 still uses 30 s; the fact is
  phase 1's configuration) and the fit line.
- Callouts: "73.4 s at 115" and a hollow dot at 135 "84 s, projected (untested)". Place labels above
  the median line, never on the p95 line.
- Highlight: median dots and fit in the accent colour, p95 thin grey.
- Facts: `d64.scale.tick_p50_slope` (0.567; 0.522–0.613), `d64.scale.tick_p50_intercept` (7.2),
  `d64.scale.n115.tick_s_p50_scheduled` (73.4), `d64.scale.n16.tick_s_p50_scheduled` (18.3),
  `d64.scale.n62.tick_s_p50_scheduled` (43.3), `d64.scale.tick_p50_at135` (84), `p1.cfg.tick_s` (30),
  `d64.b5.stat_lines` (20,106).

**Chart type.** A line chart with a threshold.

### D64-F12: live latency against machines alive: fix

**Verdict.** Fix. Five equal lines, and the capacity that matters (the live pass against its
period) is not marked.

**Problems.**
- Five colours with markers. At 400 px the legend wraps to three lines.
- The p95 lines are as loud as the medians.
- The loop's own pass time shares the axis with path latencies without explanation.
- There is no reference for what latency is acceptable.

**Replacement.**
- Title: **Up latency rose to 5.0 s at 115 machines; down stayed 1.9–2.7 s** (12 words).
- What it shows: Lines are medians at each fleet size. "Up" is the worker reading a hit to the
  referee's call. "Down" is the publish of a new value to a worker seeing it. The lower grey line is
  the loop's own live pass, and the light bands are the 95th percentiles.
- Why it matters: In rotate mode no run's length depends on these latencies (CMP-T4), so neither
  limited the run. The capacity to watch before a larger fleet is the loop's live pass: 1.9 s at 115
  machines against its 2 s period.
- x-axis: "Machines alive (linear)".
- y-axis: "Seconds (linear, from 0)".
- Reference: a dashed line at 2 s on the pass line, labelled "live-pass period 2 s" (confirm the
  period for lab 0.15.1; the fact is the phase-1 setting).
- Callouts: direct end labels "up 5.0 s", "down 1.9 s", "live pass 1.9 s". Drop the legend.
- Highlight: the up median in the accent colour and the pass line dark grey.
- Facts: `d64.scale.up_s_p50.min/max` (1.86/4.96), `d64.scale.down_s_p50.min/max` (1.94/2.65),
  `d64.scale.pass_s_p50.max` (1.88), `p1.cfg.pass_s` (2), `p1.ledger.pass_capacity` (40, for the text).

**Chart type.** A line chart with direct labels.

### D64-F15: expected fraction of groups solved against tries, D=64: fix

**Verdict.** Fix. It carries two messages, the measured point that ties the projection to data is
missing, and labels collide at 400 px.

**Problems.**
- The headline has two messages: 16× fewer tries, and "90% costs 31% of all".
- At 400 px the labels "all, M = 2^16" and "all, M = 2^12" overlap each other and the curves, and
  "block 5 stop" crosses the dashed curve.
- The main run's outcome (809 of 1,024 solved at its stop, on the M = 2^16 curve) is not plotted.
- The axis is "Tries" with no unit words, and M is undefined on the figure.

**Replacement.**
- Title: **Groups of 2^16 keys need 16 times fewer tries than groups of 2^12** (13 words).
- What it shows: Each curve is the expected fraction of 1,024 equal groups solved against tries at
  D=64, for groups of M = 2^12 keys (grey) and M = 2^16 keys (accent). The dot is what the main run
  actually solved when it stopped. Dashed lines mark the expected tries to solve every group.
- Why it matters: The main run's own result sits on the M = 2^16 curve (809 solved against 788.6
  expected). D64-F16's cost is therefore a reading of a curve the data confirm, not an untested
  extrapolation.
- x-axis: "Tries (2^x, log scale)", 2^44–2^58.
- y-axis: "Expected fraction of the 1,024 groups solved", 0–1.
- Reference: dashed verticals "all solved, expected: 2^50.91 (M = 2^16)" and "2^54.91 (M = 2^12)".
  Labels go at the top margin, staggered, never on a curve.
- Callouts: a horizontal arrow between the curves at 0.5 labelled "×16". A dot at 2^48.56, 0.79
  labelled "main run stopped here: 809 of 1,024".
- Highlight: the M = 2^16 curve in the accent colour and M = 2^12 grey.
- Facts: `d64.proj.ratio_M16_over_M12_cost` (16), `d64.proj.M2p16.tries_all_solved` (50.91),
  `d64.proj.M2p12.tries_all_solved` (54.91), `d64.b5.log2_tries` (48.56), `d64.b5.solved_observed`
  (809), `d64.b5.solved_expected` (788.6), `d64.b5.solved_fraction_observed` (0.79).

**Where the other message goes.** "90% of the groups take 30.7% of the all-solved tries"
(`d64.proj.M2p16.cost_frac_90pct_vs_all`) goes to the text, or to an option row in D64-T17.

**Chart type.** A line chart, with the measured point added.

### D64-F16: projected cost to solve every group at D=64: fix

**Verdict.** Fix. This is the owner's decision figure, but the recommended option is drawn second,
the values are not on it, and the fact that makes the recommendation safe is missing.

**Problems.**
- M = 2^12 (to reject) is the first group and M = 2^16 (to choose) the second.
- The dot values ($192, $295, $3,069, $4,718) and the wall times (6.3 h, 4.2 days) are not on the
  chart.
- The bars show the completion-time spread, but the headline's "$192 to $295" is the spread between
  price bases. A reader reading "$192–295" off the bars gets $144–417 instead.
- The unlucky end of the recommended option ($417 at 97.5%, still under the cap) is not annotated.
- The x title is "Cost": no unit, no mention of the log scale, and ticks only at $100, $1,000 and
  $10,000.
- Price uncertainty (−22% to +8% in-task) is neither shown nor mentioned.

**Replacement.**
- Title: **Solving every D=64 group costs $192–295 with 2^16-key groups, $3,069–4,718 with 2^12** (12 words).
- What it shows: For each group size, the two dots are the projected cost on two price bases: tries
  performed only, and all rented time plus one assumed billing tail. Both use the main run's per-card
  rate and prices on 135 cards. Each bar is the 2.5–97.5% spread of the random completion time, and
  the dashed line is the $500 cap.
- Why it matters: Only M = 2^16 fits the $500 cap, even at its unlucky end ($417). The go-ahead and
  the budget for that solve are the owner's first open decision.
- x-axis: "Projected cost, USD (log scale)", ticks $100, $200, $500, $1,000, $2,000, $5,000.
- y-axis groups: "Groups of 2^16 keys (K = 2^26): about 6.3 h on 135 cards" first, then "Groups of
  2^12 keys (K = 2^22): about 4.2 days". Within each: "tries performed (in-task)" and "all rented +
  one tail".
- Reference: "$500 cap", as now.
- Callouts: the value beside each dot. At the upper end of the M = 2^16 rented-plus-tail bar: "$417
  if unlucky (97.5%): under the cap". A small note: "price uncertainty adds −22% to +8% (in-task)".
- Highlight: M = 2^16 rows in colour, M = 2^12 rows grey.
- Facts: `d64.proj.M2p16.usd_in_task` (191.8; 143.7–270.9), `d64.proj.M2p16.usd_rented_tail` (294.9;
  221.0–416.6), `d64.proj.M2p12.usd_in_task` (3,068.7), `d64.proj.M2p12.usd_rented_tail` (4,718.4),
  `d64.proj.M2p16.wall_hours_135` (6.3), `d64.proj.M2p12.wall_days_135` (4.2), `d64.cost.cap` (500),
  `d64.proj.M2p16.usd_in_task_price_ci_rel_lo/hi` (−22%/+8%), `d64.b5.all.machines_searching` (135).

**Chart type.** A range plot is right. Reorder and label it.

### D64-F13: spend by invocation: cut

**Verdict.** Cut. D64-T18, directly above it, prints identical numbers, and "block 5 is 57%" is not
a decision.

**Problems.**
- Invocations appear in run order (smoke, 3, 2, 4, 5), which reads as an error.
- Four stacked colours for $0.41–$57.73.

**Where the numbers go.** D64-T18. CMP-F2 carries the phase-4 tail share.

---

## Across the campaign

### CMP-F4: dollars per 2^40 tries of every D=56 run and the D=64 main run: fix

**Verdict.** Fix. The rows are run names only, so the two drivers of cost (vendor mix and kernel)
are invisible.

**Problems.**
- Vendor appears in the headline for only 3 of 9 rows, and the kernel for none.
- The two bases are paired bars of equal weight. The accounted basis adds a tail assumption that
  differs by vendor, which contaminates the comparison.
- The headline is 25 words, with three numbers and "sat between".

**Replacement.**
- Title: **Machine cost per 2^40 tries fell from $0.121 (P1-D56) to $0.066 (D5)** (12 words).
- What it shows: One dot per long run, every D=56 run and the D=64 main run, in time order. The value
  is machine time (billed $/h × rented time) over tries searched. Colour is the vendor mix and the
  label gives the kernel. A small open tick to the right adds the assumed billing tails.
- Why it matters: Kernel work and the move to Salad nearly halved the price of a try. The main D=64
  run's $0.125 is the price of buying speed from Vast ($34.59 of its $57.73), not a kernel
  regression: its Salad RTX 5080s ran at 0.99 of D5's rate.
- x-axis: "Machine cost, USD per 2^40 tries (linear, from 0)".
- y-axis rows:
  - "P1-D56 · eo · Vast 16 of 21"
  - "D2 · shoup · Salad + Vast"
  - "D4 · shoup, eo on 3090 · Salad"
  - "D5 · shoup + lookup · Salad"
  - "E1 · as D5 · Salad"
  - "E2 · as D5 · Vast only"
  - "E3 · as D5 · Salad"
  - "E4 · as D5 · Salad"
  - "Main D=64 run · as D5 · Salad + Vast"
- Reference: a vertical line at $0.121 labelled "phase-1 start".
- Callouts: "$0.066 (D5)", "E2, Vast only: $0.194", "D=64 main run $0.125: $34.59 of $57.73 on Vast".
- Highlight: Salad-only runs blue, Vast-only orange, mixed grey.
- Facts: `cmp.cpt.p1d56/d2/d4/d5/e1/e2/e3/e4/block5.machine`
  (0.121/0.084/0.079/0.066/0.067/0.194/0.073/0.069/0.125), `cmp.cpt.*.accounted`,
  `p1.d56.rented_vast` (16), `p1.d56.machines_rented` (21), `d64.cost.block5.vast` (34.59),
  `d64.cost.block5.manifest_sum` (57.73), `cmp.rate.5080.d5_to_b5_salad` (0.99).

**Chart type.** A dot plot in time order. It replaces paired bars and absorbs the useful part of
CMP-F3.

### CMP-F3: try rate per card through the kernel versions: cut

**Verdict.** Cut. It is the third figure on kernel gains, and its headline presents a non-paired
ratio as a kernel gain.

**Problems.**
- 17 rows from three cards and two estimators.
- The headline's "1.46 times" compares a Vast mont32 fleet (run 5) with a Salad shoup + pipe fleet
  (D5). Host and vendor change along with the kernel, as the caption concedes. The paired gains are
  in P2-F2 and P2-T5.
- The 0.99 estimator check is a methods sentence and is now a CMP-F4 callout.
- At 400 px labels separate from their dots, and the axis is drawn at both top and bottom.

**Where the numbers go.** The `cmp-rates` paragraph already lists every RTX 5080 value. If a table is wanted,
use six rows: run, vendor, kernel, rate in 2^x tries/s. Facts:
`cmp.rate.5080.mont32_to_shoup_pipe`, `cmp.rate.5080.d5_to_b5_salad`.

---

## Patterns: the five most common failures

1. **The title describes; the finding is somewhere else.**
   - All 45 `title` fields are neutral ("X against Y").
   - The finding sits in `headline`: 38 of 45 headlines exceed 15 words, and about 12 carry two
     messages (CMP-F3, CMP-F4, P1-F8, P2-F7, D64-F2, D64-F9, D64-F15, EN-F1 …).
   - d00 shows the headline as a grey subtitle. d01 shows it only as the last sentence of the caption,
     below the chart.
   - Undefined symbols and jargon in titles and axes: E[W], W, E[X], K, M, N, "bulk", "detection",
     "in-task", "version 0", "accounted".
   - No caption states a consequence. The standard's "why it matters" sentence is missing from all 45.
2. **The axis scale hides the deviation the figure is about.** 11 figures:
   - Cumulative curves on full linear axes, where 1–3% deviations or the last three groups are
     invisible: P1-F3, P1-F4, P2-F7, EN-F7, D64-F1, D64-F2, D64-F3, D64-F4.
   - Log-log axes that squeeze an offset or an efficiency into a single line: P1-F2, D64-F10.
   - A 10-octave axis for a 0.6-octave story: P2-F8.
   - The fix is always to plot the quantity of interest: a ratio, a residual in sd, groups still
     unsolved, an efficiency, or an excess over the search time.
3. **Nothing stands out.**
   - Only 2 of 45 specs carry an annotation, and P1-F3's "last group" does not render.
   - Every series and row has equal weight. No spec uses a highlight.
   - Reference lines at 1 are unlabelled in 7 figures (P2-F2, EN-F2 to EN-F6, D64-F5). The labelled
     ones collide at 400 px (D64-F10, D64-F11, D64-F15).
   - Four-series legends appear where direct end labels fit.
4. **Tables drawn as figures.**
   - Per-run lists of 14–36 rows: D64-F5 (36), P2-F4 (28 bars), D64-F8 (23), P1-F1 (22), P2-F2 (18),
     CMP-F3 (17), P1-F5 (14).
   - Six figures repeat a table printed beside them: D64-F5/T5, D64-F13/T18, P2-F6/T4, P2-F10/T15,
     P2-F9/T9, EN-F3/T6.
   - Rows are labelled with codenames ("b2-rtx3090-salad-d64", "R0b", "Salad fix check",
     "shoup+pipe_csb_fence", "A probes") instead of card, vendor, mode and D.
5. **One finding drawn two or three times, sometimes with different numbers.**
   - D=56 work and percentiles: EN-F1, EN-F4, P2-F7 and P2-F9. D4/D5 appear as 1.60/1.69 against
     1.559/1.530, and P1-D56 as 1.49 against 1.438.
   - Kernel gains: CMP-F3, P2-F1 and P2-F2.
   - Per-machine spread: P2-F5 and D64-F9.
   - Spend: P1-F7, P2-F10, D64-F13 and CMP-F2.
   - Provider price: D64-F8 and D64-F14, which both carry the block-5 rows.
   - Choose one figure per finding and one basis per quantity, and say the basis in the title or the
     axis.

A sixth failure, shared through `build/charts.js`, affects many figures at once at 400 px:
- In `interval_dots` the row labels move into the plot, so the reference line at 1 crosses every
  label (P2-F2, EN-F2, EN-F4, EN-F5, EN-F6).
- Labels sit on one line and their dots on the next (CMP-F3, P1-F5, D64-F8).
- Small multiples stack to 1,364–2,064 px (P1-F4, P2-F7, EN-F7).

**Library features the fixes need.**
- A label on every reference line.
- An x-range band reference for `interval_dots` (EN-F4).
- Per-point value labels.
- A `highlight` role that greys everything else.
- Direct end labels for `lines`.
- A dumbbell connector for two series per row (D64-F8, D64-F14, P2-F4).
- Annotation placement that avoids lines and other labels.
- At 400 px, row labels kept in their own column to the left of the plot.

## Ranked: the ten figures whose fix matters most to the conclusions

1. **D64-F16**: the owner's go/no-go. The recommended option comes first, the safe tail ($417 under
   the $500 cap) is annotated, and values and wall times go on the chart.
2. **D64-F5 → new 4-row match-law figure**: conclusion 3, the programme's main result. Today it is
   the last two of 36 rows.
3. **EN-F4 (+EN-F1)**: conclusion 6 and the dropped 1.441× hedge. The law band is drawn once, with
   percentile labels.
4. **D64-F14**: conclusion 5. Salad's 1.89× in-task lead becomes 1.30× once its 61% launch yield is
   paid for. This is the provider choice for the solve.
5. **D64-F1**: conclusion 8, and the decision to stop the main run at ±5%. The ratio funnel makes the
   precision visible.
6. **CMP-F2**: conclusion 11. $57.03 (21%) rests on the unmeasured Salad tail. This is the owner's
   cheapest open check.
7. **D64-F11**: conclusion 9's "past ~150 machines, shard the loop" has no visible basis without the
   30 s line.
8. **D64-F6**: the RTX 3090's 0.81× at K = 2^26 decides which card the solve is priced on. The rule
   line shows why K = 2^26 was allowed.
9. **CMP-F4**: conclusion 4 (cost per try halved). It needs vendor and kernel on the rows, or the
   main D=64 run's $0.125 reads as a regression.
10. **D64-F2**: the one D=64 quantity that leaned away from the law (+1.5 sd). It is the reason for
    the open "second long D=64 run".

## Note on the two other designs

- **d01-journal.**
  - There is no title above a figure. The finding is the caption's last sentence, under the chart and
    after the method text, so a five-second reader never sees it. Promote `headline` above the plot,
    as d09 does.
  - In the element captures the fixed running head covers the top of the figure. D64-F12's legend
    shows only "lab pass, median", D64-F14 shows no legend at all, and EN-F4's first group header is
    clipped.
  - Check this in a browser by following a `[[fig:…]]` link: the anchor jump will put the figure top
    under the running head.
  - The rotated y-axis titles are harder to read than d00's horizontal ones.
- **d09-datadesk.** It gets the hierarchy right: the headline is the title and the neutral title is
  the subtitle. But it uses one red for every data mark.
  - In EN-F4 the law bars and the observed dots are the same red, so the finding does not stand out.
  - In D64-F14 red means Salad, while red is also the theme's emphasis colour.
- **All designs.** Provider colours differ by theme: Salad is blue in d00, slate in d01 and red in
  d09. Make "Salad" and "Vast" semantic colour tokens shared by all ten themes, and keep the theme's
  accent for the one mark each figure highlights.
