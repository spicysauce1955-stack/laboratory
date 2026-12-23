# Critic opus-rigor: correctness and consistency after the figure cut

Scope: every number on the 18 surviving figures against its fact, the text and the tables; dangling
references; the new tables; vocabulary (figures-plan §1); statistical honesty; arithmetic spot
checks. Read: all of `content/*.md`, the 18 figure specs in `data/*-figures.json`, the datasets
behind P2-F4, `data/*-facts.json`, `review/figures-plan.md`, `review/STANDARD.md`. Gates run:
`build/check_numbers.py --doc build/doc.html` reports 0 of 9,161 numbers unmatched;
`build/check.py reports/d00-plain.html --shots figures --widths 1280,400 --themes light,dark`
reports PASS (18 figures drawn, 0 console errors). Every defect below is about basis or wording.
None is a transcription error, which is why the gates do not catch them.

## Verdict

The conclusions are now cutting. There are nine numbered verdicts, each labelled Established,
Likely or Open, a decision table (CON-T1), and every figure leads with a finding. The owner would
no longer say "no cutting conclusions." They would still say "not clear" in three places where a
figure's own sentence contradicts what it draws or what the text beside it says:

- **P2-F4.** The callout gives the RTX 3090's lead with one tail as 12%, but the dots show 27%.
  The why says the lead "shrinks once tails are paid," but the chart shows it growing from 20% to
  27%.
- **D64-F16.** The why says the solve "fits the D=64 budget with room to spare." The text says
  the unlucky $417 does not fit the $399.42 left.
- **D64-F10.** The callout gives 0.95 at 115 machines. The text says per-machine speed fell 9%
  (0.91).

They would also have reason to doubt C1's "M = 2^12 costs exactly 16 times as much, $3,069 to
$4,718." The report's own phase-2 and endings parts price the same table on the same named basis
at $1,965–2,223, and nothing reconciles the two. The decision (M = 2^16) survives either way.

The wider source of "not clear" is that the plan's vocabulary reached the figures only. The cost
tables next to the figures still say in-task, all rented + one tail, accounted, E[W], bulk and
block 5. The appendix claims the rename was made. The campaign's spend is quoted as both $274.44
and $274.56, sometimes in the same sentence.

## Findings

### Blocker

| # | Where | What is wrong | Why it matters to the owner | Exact fix |
|---|---|---|---|---|
| B1 | **P2-F4** callout and why; also C6 (`#conclusions` item 6), `p2-price` text, P2 conclusion (`30-phase2.md` l.453) | The callout on the RTX 3090 kernel-4 group reads "lead over the RTX 5080: 20.5% with no tail, 12% with one, 3% with two." Those are the renewal-model projections for a multi-day run (P2-T13: 0.051/0.059/0.067 against 0.065/0.067/0.069; `p2.lead3090.tail0/1/2`). The dots the callout annotates are D5 as run: with one tail the 3090 is $0.073 (`p2.cp.d5_3090_salad.tail1`) against $0.100 for the RTX 5080 (`p2.cp.d5_5080_salad.tail1`), a **27%** lead. While searching it is 0.0501 against 0.0626, a **20%** lead. The why says the lead "shrinks once tails are paid," but on the drawn data it grows from 20% to 27%. C6 and the P2 conclusion repeat "falls to 12% at the assumed tail" with no basis named. | The figure tells the owner the opposite of what its dots show. Whether the 3090 is worth renting rests on this lead. | Callout: "projected for a multi-day run (renewal model, [[tab:P2-T13]]): 21% / 12% / 3% with 0 / 1 / 2 tails; in D5 as run, 20% while searching and 27% with one tail". Why: "Conclusion 6: the 3090's lead is real while searching and held in D5 as run; it is projected to shrink over a long run, because a Salad 3090 ends about five times as often, and it narrows at the larger table". In C6, `p2-price` and the P2 conclusion, insert "projected for a long run (renewal model)" before "falls to 12%". Note that `p2.lead3090.tail0` (20.5%, check-summary:72) matches neither the drawn 19.9% nor P2-T13's 21.5%; quote one basis. |
| B2 | **D64-F16** why and reference line | The why reads "with 2^16 keys per group the full solve fits the D=64 budget with room to spare." The figure's own callout says "$417 if unlucky (97.5%): budget at least this", and its zone label says "($100.58 spent)". The cap has $399.42 left (`d64.cost.cap_left`). The projection text says "$417 … fits a fresh $500 but not the $399.42 left", and APP-T4 ("Room for the unlucky end") records that exact wording as settled in this review. The $500 reference line has no label; the plan specified "$500: the D=64 programme's cap ($100.58 spent)". | The figure reverses a settlement the appendix says was made. The owner budgets from it. | Why: "Conclusion 1: with 2^16 keys per group the solve costs $192–295 at the law's mean; its unlucky end, $417, fits a fresh $500 cap but not the $399.42 left of this one; with 2^12 it fits neither." Reference: `{kind: value, value: 500, label: "$500 cap: $399.42 left after $100.58"}`. Optionally add a second reference at 399.42. |
| B3 | **C1**, `d64` opening ("The decision"), `d64-projection` finding, D64-T17, D64-F16 headline, D64-F15 caption; against P2 intro bullet, `p2-d64`, P2-T13, `en` verdict (l.298) | (a) C1 says "M = 2^12 costs **exactly** 16 times as much, $3,069 to $4,718." Sixteen is the ratio of tries. The cost ratio also assumes the same price per try at K = 2^22 as at 2^26. The RTX 5080 runs at 0.960 × at 2^26 (0.942–0.977, n = 343), so at 2^22 it is about 4% cheaper per try, and the ratio while searching is about 15.4. (b) The report prices the same option twice and never reconciles the two. Phase 2 (P2-T13), for the same D=64 table (1,024 groups of about 2^12 keys, 2^55.02 tries), gives $2,223 for Salad RTX 5080 kernel 4 with one assumed tail ($0.067 per 2^40). Phase 4 gives $4,070 Salad-only with one tail ($0.132 per 2^40; `d64.proj.M2p12.usd_rented_tail_salad`): same card, same kernel, same named basis, 1.83 × apart. The cause is that the main run's tail-basis price (0.1534, `d64.proj.unit_usd_rented_tail`) pays boot, dead launches and a tail on about 90-minute machine lives. The projection text itself says "a run with longer machine lives pays less of that." A 101-hour run is the extreme case, so $4,718 overstates by the report's own reasoning. (c) The endings verdict still reads "D=64 is planned at 1.0 × E[W] … on the 48-card Salad RTX 3090 projection … $1,965", in the present tense, against C1 (2^16) and C6 (RTX 5080). | The most consequential conclusion carries a range whose upper end the report's own logic rejects, and the endings and phase-2 parts give a different price for the same thing. The decision does not change: every figure is over $500 and at least 6.6 × the 2^16 cost. | C1: "M = 2^12 needs 16 times the tries: $3,069 while searching at the main run's mix ($1,937 Salad only); with one assumed tail, phase 2's renewal model, which pays for multi-day machine lives, gave $1,965–2,223 on 48 Salad slots ([[tab:P2-T13]]); the main run's $4,718 applies its 90-minute machine lives to a 4-day run and overstates it." Apply the same change to the D64 opening, the projection finding and the D64-F16 headline ("$3,069 while searching with 2^12"). D64-F15 caption: "16 times the tries". End of `en-verdict`: "(superseded for the solve by [[sec:d64-projection]]: M = 2^16 on RTX 5080s)". |

### Major

| # | Where | What is wrong | Why it matters to the owner | Exact fix |
|---|---|---|---|---|
| M1 | Front `meta` "Spend $274.56"; key figures "Accounted spend $274.56"; Summary ¶1; C5; `cmp-cost` ¶3; **CMP-F2** why; `cmp-conclusion`; phase-1 intro, costs finding, P1-T13 and conclusion ($42.58) | §2 fixes spend as `cmp.cost.runs` = **$274.44**. The report also uses `cmp.cost.parts` = $274.56, which includes watcher droplet 1 ($0.12) but not droplet 2 ($0.09). The key figures table gives $274.56, then $196.31 + $78.12 = $274.43 two rows below. C5 has "$57.03 of the runs' $274.44 … the campaign's $274.56 would be $217.53" in one sentence. CMP-F2's headline is $274.44, but its why says "the campaign cost $217.53 … $331.59", which are 274.56 ∓ 57.03. On the runs basis they are $217.41 / $331.47. APP-T4 says "the basis is named beside them"; it is not named in CMP-F2 or `cmp-cost` ¶3. Phase 1 is $42.58 in its own part and $42.46 in CMP-T1/CMP-F2. | Two totals for one campaign, and a figure whose why does not add up against its own headline. | Use $274.44 as "the campaign's spend" everywhere. Name droplets separately: "$274.44 for the runs, plus $0.12 + $0.09 for the two watcher droplets". Give the scenarios on the runs basis, $217.41 and $331.47 (add facts `cmp.cost.salad_tail_x0_runs` / `_x2_runs` = `cmp.cost.runs` ∓ `cmp.cost.salad_tail`), in C5, CMP-F2's why, `cmp-cost` and `cmp-conclusion`. Key figures row: "The lab's accounting: $274.44 of $791 in caps". Phase-1 text: "$42.46 for its runs ($42.58 with the first watcher droplet)". |
| M2 | P2 intro bullet 4; `p2-d64` finding; "The options" bullets; P2 conclusion; P2-T13 header "Machine $ at E[W], tail × 1" | $1,965 / $2,223 / $2,182 include one assumed tail per machine (0.059 × 2^15.02 = $1,960; 0.067 × 2^15.02 = $2,226). They are called "machine time" / "Machine $", which the glossary reserves for billed $/h × rental *without* tails. `en-question` (l.13) labels the same $1,965 correctly ("one assumed billing tail per machine"). | The same dollar figure carries two bases in two parts. "Machine time" understates what the figure assumes about Salad's bill. | Replace "of machine time" with "on machine time + one assumed tail" in the four text places. Header: "$ at the law's mean work, machine time + one assumed tail [95%]". |
| M3 | C3 ("the 1.44 × hedge is dropped"); **EN-F4** why; `en-verdict`; P2 intro bullet 4; `p2-d64` ("1.44 times E[W] on their mean") | `en.d64.excess` = 1.441 is the mean of the four earlier runs' *tries searched* ÷ the law's mean work (its range 0.983–1.692 is `p2.d2.tries_over_EW` … `p2.d5.tries_over_EW`). §2 forbids that basis in figures and conclusions. On EN-F4, the why's "drop the 1.44 × hedge" sits next to P1-D56's dot at the *calibrated* 1.438, so the reader takes the hedge to be that dot. The calibrated mean of the four is (1.438 + 1.005 + 1.559 + 1.530) / 4 = 1.383. | A conclusion uses a basis the report says it no longer uses, and the coincidence with 1.438 hides that. | C3: "the 1.44 × hedge, which the handoff set from the earlier runs' tries searched, is dropped". EN-F4 why: "…so plans budget the law with its spread and drop the hedge set for the earlier excess". In P2, name the basis once: "1.44 times (the earlier runs' tries searched ÷ the law's mean work)". |
| M4 | Vocabulary across text and tables; APP-T2 "cost bases per try"; `p2-bases`; `d64-cost-bases`; APP closing paragraph (l.325) | The §1 glossary was applied to figures only. In text and table headers outside figures: "in-task"/"In-task" 81 times (P2 31, D64 15, CMP 17, APP 13); "Accounted" 29 (CMP-T1's column, key figures, P2, EN); "All rented" 12 (P2-T6/T8/T10/T13, D64-T8/T10/T11); "E[W]" 57 (EN 28, P2 16); "bulk" 25 (EN 19, Summary item 4 "own bulk rate (1.26 ×)"); "block 5" 29 in D64 prose (projection: "block 5's measured per-card rate", "Block 5 itself stopped", "as in block 5"; cost: "Block 5 alone is 57%"), 4 in `bm`, 1 in CMP. The definitions in APP-T2, `p2-bases` and `d64-cost-bases` give only In-task / All rented / All rented + one tail, with no mapping to the figure words. APP l.325 states that the review "renamed … in-task to while searching, and rented + one tail to machine time + one assumed tail", which is true only of figures. | D64-F14 says "machine time + one assumed tail" and D64-T10 under it says "All rented + one tail". The owner cannot tell they are the same column, and the appendix says otherwise. | Rename the three definitions: "**while searching** (in-task)", "**machine time** (all rented)", "**machine time + one assumed tail** (all rented + one tail; the lab's accounting)". Apply them to the headers of P2-T6/T8/T10/T13, D64-T8/T10/T11 and CMP-T1 ("Accounted" → "The lab's accounting"), key figures ("in-task" → "while searching"), C4/Summary item 3. In D64 prose outside tables, "block 5" → "the main run". "bulk rate" → "the run's own earlier pace" outside EN-T8/EN-T11. Keep "in-task rate" only as the rate estimator APP-T2 defines. Correct APP l.325 to "in figures". |
| M5 | **C6** headline ("loses 10–20% of its rate"); `d64-nm` (l.304, "a real drop of 10 to 20%"); **D64-F6** why ("does not carry over"); **P2-F4** why ("does not survive the larger table") | "10–20%" reads as an interval but joins two point estimates, 0.81 and 0.89. The 0.81 has 0.75–1.07, which includes no change, and C6 prints it as "(0.75–1.07, …)" with neither its method nor "crude". The method appears only in D64-F6's caption. The 24-machine 0.89 (0.82–0.98) means a 2–18% loss. The arithmetic does not support "does not survive" while searching. At K = 2^26 the 3090 costs 0.0501 / 0.893 = $0.056 against the 5080's 0.0626 / 0.979 = $0.064, still 12% cheaper; at 0.814 it costs $0.0616, still 4% cheaper. The lead disappears only with the renewal-model tail at 0.81 (0.059 / 0.814 = 0.072 against 0.067 / 0.979 = 0.068). | The claim is stronger than its interval, and it is the stated reason to exclude a card. The recommendation (count on no saving) still holds; the reason given for it does not. | C6 headline: "…and at the solve's table the RTX 3090 ran 11% slower (2–18%, against 24 earlier machines; 19% in one three-machine pair whose crude interval, 0.75–1.07, includes no change), which leaves it at most a few percent cheaper once a tail is paid." `d64-nm`: "a drop of about 11% (2–18%)". D64-F6 and P2-F4 why: "…narrows to a few percent at the larger table". |
| M6 | **D64-F10** callout "115 machines: 0.95"; `d64` opening "Per machine it falls … (9%)" | The 62/94/115 points are "estimated" against each run's own median machine, which cannot show a uniform per-machine slowdown. Against the one-machine run, the same facts give 2^(log2_per_machine − 29.453): 0.968, 0.972, **0.911** (`d64.scale.n62/n94/n115.log2_per_machine`). The text says 9% (`d64.scale.per_machine_loss_1_to_115` 0.089). The slope callout printed on the same chart, 0.979, implies 115^−0.021 = 0.905, which does not match the 0.95 dot beside it. 0.911 also lies just below the figure's own "one machine's ±1 sd" zone (0.916–1.092), while the text says "within the spread of single machines". | The figure shows a smaller scaling loss than the text and its own slope, and it is the evidence for C7. | Plot every point as per machine ÷ the one-machine run: 1.00, 1.09, 0.97, 0.97, 0.97, 0.91. Callout: "115 machines: 0.91, 9% below one machine". Drop the "estimated" series, or keep it in the table only. Text: "(9%; just outside one machine's ±1 sd, inside 2 sd)". |
| M7 | **CMP-F4** why; `cmp-cost` ¶4 | The why says "the Salad-only runs repeat D5's $0.066–0.073". D4 is Salad-only at $0.079 (`cmp.cpt.d4.machine`). The text says the phase-3 Salad runs ran "on D5's kernels and card mix", but E1/E3/E4 rented 20/10/12 RTX 5090s (APP-T1) and D5 rented none. "The vendor, not the ending, set its price": E2 was RTX 5080-only, the Salad runs mixed cheap 3090s, so vendor and card mix are confounded. `en-costs` itself says "not a same-card comparison". | A false statement on the chart, and a causal claim stronger than the design supports. The same-card evidence exists and is not cited. | Why: "Conclusion 4: on Salad with kernel 4, D5 and the three phase-3 Salad runs cost $0.066–0.073; the Vast-only E2 (RTX 5080s only) cost $0.194; on the same card, in the same hours, Vast costs 1.89 × Salad while searching ([[fig:D64-F14]])". Text: "on D5's kernels, with RTX 5090s added to the mix". |
| M8 | C7 ("before a fleet past about 150 machines"); `d64` opening; `cmp-open` finding; CMP-T6 | "150" is a decision threshold with no fact and no criterion. The fit gives 92 s at 150 and 84 s at 135 (`d64.scale.tick_p50_at135`), and nothing says why 84 s is fine and 92 s is not. The p95 tick at 94 machines was already 141.7 s (D64-T14). | The owner is given a hard number for an engineering trigger that the evidence does not contain. | Either state the limit, e.g. "the tick must stay under X s (the workers' heartbeat dead-man); the fit crosses X at N machines", with a new fact for X and N, or replace it everywhere with "past the 115 machines measured". |
| M9 | CON-T1 row "Salad only, or Salad with Vast"; C4 | The row says it settles "money against wall-clock time" but gives a time only for the mix (6.3 h on 135 cards). Salad-only on 45–50 replicas is 853 card-hours ÷ 48 ≈ **17.8 h** (`d64.proj.M2p16.card_hours`), almost 3 × longer. | The decision row omits one of the two quantities it trades. | Add "about 18 h on 48 Salad replicas (projected: 853 card-hours ÷ 48)" to CON-T1 and C4, with a new fact `d64.proj.M2p16.wall_hours_48`. |

### Minor

| # | Where | What is wrong | Exact fix |
|---|---|---|---|
| m1 | Summary item 2; `p1-chain-vs-rotate` | "rotate mode sent 1.02 to 1.03 messages per solution" (and "18 to 35 already-solved races"). CMP-T4 gives 1.00–1.09 for the 1,024-group runs, and P1-D56, also rotate with 1,024 groups, sent 1.00 with 2 races. | "the rotate D=52 runs sent 1.02 to 1.03 (P1-D56 1.00)". |
| m2 | **P1-F4** headline and callout | "Chain mode *needed* 3.15 times": 1.95 of it was searched under a replaced value, so the run searched that much, it did not need it. "Rotate mode 0.73 to 1.14": 0.73 is the scale run, whose tries are 100% estimated (caption). | "Chain mode searched 3.15 times the law's mean work …"; callout "rotate runs: 0.73 (scale, estimated) to 1.14". |
| m3 | **P1-F3** aux axis | "Machines searching; cap 20 (19.9 alive on average)" mixes searching and alive. | "Machines alive; cap 20 (19.9 on average)", or plot searching and say "19.x searching on average". |
| m4 | P2-T17 | Bracketed ranges give bare exponents with no "2^". Cross-kernel ratios read from it (e.g. RTX 3090 kernel 2 → 4 = 2^0.52 = 1.43) are medians across different boxes, not P2-F2's paired 1.48. | Header "2^x tries/s [range, 2^x]"; caption: "steps between columns are not paired gains; those are in [[tab:P2-T5]]". |
| m5 | P2-T9 | The new column is headed "Fleet speed after 10 min" but the caption says "over minutes 10–60". D4's whole-run rate (2^34.56) exceeds its 10–60 rate (2^34.32), so the header invites a wrong reading. | Header "Fleet speed, minutes 10–60 (2^x tries/s)". |
| m6 | **P2-F2** why | "the control shows that runs alone do not move speed": the control is the Salad 5080 population (D2 → D4). The 3090's D4 → D5 step also changed hosts (32 → 28 machines), which the control does not cover. | "…the control shows the Salad 5080 population did not move; the 3090's gain over the benchmark (1.70 against 1.48) may include a host change". |
| m7 | **EN-F4** series name | "Earlier runs, chosen because they ended slowly" includes D2 (59th percentile). All four earlier runs were studied; three had ended slowly. | "Earlier runs (studied because three ended slowly)". |
| m8 | **EN-F2** reads | "with an exact 95% range": the earlier-runs rows are plain Poisson intervals (caption). | "exact (Garwood) 95% range for E1–E4; Poisson for the earlier runs". |
| m9 | **D64-F1** headline; C2 | "all 104 minutes": the chart draws from minute 16. The main run is also 99.6 min searching (C2, Summary item 6), 104 min with stat lines and 111.2 min wall (APP-T1), and no text reconciles the three clocks. | Headline "…inside the law's 95% range at every minute drawn (16–104)". Add one sentence in `d64-time`: "99.6 min searching, 104 min with stat lines, 111.2 min launch to done". |
| m10 | **D64-F8** why | "lets two single runs differ by up to 1.13 ×": 1.13 is a 95% bound, not a maximum. | "…by up to 1.13 × at 95%". |
| m11 | Summary item 3; `d64` opening ("nearly the same speed … So the price decides") | APP-T4 says this was changed to "a small real gap", but the text still says "nearly the same speed" for 0.93 (0.90–0.99), whose interval excludes 1. | "Vast's ran 7% slower (0.93, crude interval 0.90–0.99), a small real gap that the 1.89 × price ratio already includes". |
| m12 | Summary item 3, `d64` opening, `d64-nm`, C6 | "crude interval" is never defined in text. The definition (low end of one bootstrap interval to the high end of the other) appears only in D64-F6's caption. | Add it to APP-T2's "intervals" row and at first use in `d64-method`. |
| m13 | CMP-T2 "Campaign" row | "0.07 apart" while the displayed cells differ by 0.08 (274.56 − 274.48). The unrounded value is 0.073 (`cmp.cost.ledger_vs_parts`). | "0.07 apart (unrounded)". |
| m14 | `cmp-rates` | "1.21 times from mont32 to eo" compares run 5 on Vast with P1-D56's 5 *Salad* machines (2^29.18). The same-vendor Vast row (2^29.08, 15 machines) gives 2^0.17 = 1.13. | "1.13 on Vast (1.21 against P1-D56's Salad machines)". |
| m15 | P2 `p2-d64` "$2,830" against `en-question` "$2,832" | The same quantity (1.441 × $1,965) is rounded two ways. | Use $2,832 in both, or $2,830 in both. |
| m16 | `d64` opening, "*Solved groups as a function of time (D=64).* … the observed curve ran above expectation"; D64 figure citations | The curve's figure was cut (APP-T4 names it), so the paragraph points at a picture that no longer exists. Separately, D64-F5, F1, F6, F10, F11, F14 and F16 are placed but never cited with [[fig:]], and D64-F8 is cited only from APP-T4. | "the observed count ([[tab:D64-T7]]) ran above expectation". Add "([[fig:D64-F1]])" etc. to the sentence each figure supports. |
| m17 | **D64-F10**, **D64-F11** x axis | "Machines searching": the tables (D64-T14, D64-T15) and facts (`d64.scale.n*.machines_alive`) count machines alive. | "Machines alive". |
| m18 | CMP-T7 three-machine rows | These rows are given a "bootstrap 95% interval over machines" (e.g. block 3 K = 2^22 RTX 3090 28.76–29.11). With 3 machines a percentile bootstrap of the median is just the min–max. | Mark those cells "range of 3 machines". The caption already says ranges of one run are min–max. |

### Dangling references and new tables

No [[fig:]] in any content file points at one of the 27 cut figures. All 17 [[fig:]] targets exist,
and every placed figure exists. The only prose references to a cut figure are m16 and the
benchmark's generic "the solved-groups figures", which is still true (P1-F3, P1-F4). The new tables
P1-T16, P1-T17, P1-T18, P2-T17, EN-T11 and CMP-T7, the new CMP-T3 column and the P2-T9/P2-T15
additions are all present, headed with units and introduced in the text. The defects in them are
the header and basis points above: m4, m5, m18 and M4.

## Arithmetic spot checks (inputs from `data/*-facts.json`)

| # | Check | Result |
|---|---|---|
| 1 | P1-T16 messages per accepted solution, every row (run 1 26,544 / 1,024 = 25.92; run 5 649 / 226 = 2.87; R0 73 / 64 = 1.14) | PASS |
| 2 | P1-T17 ranges against the text (up median 1.5–2.6, p90 2.4–4.2; down median 1.7–3.2, p90 2.2–4.4) | PASS |
| 3 | P1-T18 $ per 2^40: run 1 5.37 / 2^4.68 = 0.210 (0.227 with tails); P1-D56 23.50 / 2^7.594 = 0.121 | PASS |
| 4 | Scale-run factor 3.29 / 0.81 = 4.06 ("4.1") | PASS |
| 5 | Run 1 round-trip share 86.5 / 139.7 = 62% | PASS |
| 6 | Run 1 tries ratio 3.15 / 0.88 = 3.58 ("3.59" from unrounded) | PASS |
| 7 | ln 3.59 / ln 5.35 = 76% | PASS |
| 8 | Harmonic-bias corrections 1,756 → 1,902 and 11,217 → 12,152 | PASS |
| 9 | Kernel probe gain 2^0.46 = 1.375 (+37%) | PASS |
| 10 | Phase-1 costs sum 42.58, remainder 1.10 | PASS |
| 11 | P2-T15: D1–D5 rows and columns, totals 67.34 and 45.38 (within the stated $0.01) | PASS |
| 12 | Tail shares: D1 2.81 / 3.98 = 71%, D2 25%, D3 50% | PASS |
| 13 | D2 luck-free speed-up 210 / 80 = 2.6 | PASS |
| 14 | D4 against D5: 106 / 94 = 1.13 | PASS |
| 15 | EN-T10 $ per 2^40 (0.107, 0.242, 0.120, 0.113); E machine $ per 2^40 (0.067, 0.194, 0.073, 0.069) | PASS |
| 16 | D=64 solved: 809 / 788.6 = 1.026, band 762–815 → 0.993–1.061, z +1.51 | PASS |
| 17 | D=64 matches: (1,537 − 1,505.3) / √1,505.3 = +0.82; Garwood ≈ 1,537 ± 76.8 → 0.970–1.072 | PASS |
| 18 | D=52 pooled: 260,761 ± 1.96√260,761 → ±0.38% → 0.998–1.006 | PASS |
| 19 | Projection: H_1024 = 7.509; 90% → 0.3066, 99% → 0.6133; 2^50.91 / 2^40 = 1,923 × 0.0998 = $192, × 0.1534 = $295; 2^54.91 → 30,770 × 0.1534 = $4,718 | PASS |
| 20 | Price CI −22% / +8% on $191.8 → $149 / $208 | PASS |
| 21 | Block 5 short by 2^2.35 = 5.1 | PASS |
| 22 | 853 / 135 = 6.32 h; 13,643 / 135 = 101.1 h = 4.21 days | PASS |
| 23 | D64-F15 dot: 1,024 (1 − e^−(0.196 × 7.509)) = 789 against 788.6 | PASS |
| 24 | Tick fit 7.179 + 0.5673n: 84 s at 135, 177 s at 300 (92 s at 150: no criterion, M8) | PASS (M8) |
| 25 | Replicate noise factor exp(1.96 · √2 · 0.045) = 1.133 | PASS |
| 26 | D64-T18 sums: Salad tail 20.97, Vast tail 8.62, machine 70.99, ledger 100.58; block 5 Salad 23.14, Vast 34.60 (34.59 unrounded), rented 47.15 / 47.14, tails 10.59 | PASS |
| 27 | Block 5 share 57.73 / 100.58 = 57%, of budget 57.73 / 360 = 16%; blocks 2–4 with the smoke 43% | PASS |
| 28 | CMP-T1 columns: Salad tails 57.03, other tails 21.10, accounted 274.44 (274.45 on rounded cells) | PASS |
| 29 | Key figures: $196.31 + $78.12 = $274.43 against "Accounted spend $274.56" | **FAIL** (M1) |
| 30 | CMP-F2 why: 274.44 − 57.03 = 217.41, not the 217.53 printed under a $274.44 headline | **FAIL** (M1) |
| 31 | CMP-T2 campaign row: 274.56 − 274.48 = 0.08 against "0.07 apart" (0.073 unrounded) | PASS, display (m13) |
| 32 | Means of D=56 work: all eight 9.000 / 8 = 1.125; E1–E4 3.468 / 4 = 0.867; sd 0.065 × √8 = 0.184 per run, consistent with the law's central 95% width (1.448 − 0.735) / 3.92 = 0.182 | PASS |
| 33 | Machine $ per 2^40 fall: 1 − 0.0658 / 0.1212 = 45.7% ("46%") | PASS |
| 34 | `cmp-rates`: 2^0.27 = 1.21, 2^0.54 = 1.45 ("1.46" unrounded); same-vendor eo step 2^0.17 = 1.13 | PASS (m14) |
| 35 | C9 money: 2.27 / 5.83 = 39%, 3.29 / 5.83 = 56% | PASS |
| 36 | C4 D2 ratios: 0.0933 / 0.0648 = 1.44; 0.139 / 0.104 = 1.34 | PASS |
| 37 | Vast / Salad speed in block 5: 2^(29.34 − 29.44) = 0.933 against `d64.b5.vast_over_salad.rate` 0.932 | PASS |
| 38 | P2-T13 recomputed: 0.059 × 2^15.02 = $1,960 (1,965); 0.067 × 2^15.02 = $2,226 (2,223), so the column is tail × 1, not machine time | PASS (M2) |
| 39 | Same option across parts: Salad RTX 5080 kernel 4, D=64, about 2^12 keys, one tail: $2,223 (P2-T13) against $4,070 (`d64.proj.M2p12.usd_rented_tail_salad`), 1.83 × | **FAIL** (B3) |
| 40 | "Exactly 16 ×" cost: 16 × 0.960 (RTX 5080 at 2^26 over 2^22) = 15.4 × while searching | **FAIL** (B3) |
| 41 | 3090 lead drawn on P2-F4: 1 − 0.0728 / 0.0998 = 27% with one tail against the callout's 12%; 1 − 0.0501 / 0.0626 = 20% while searching | **FAIL** (B1) |
| 42 | 3090 at K = 2^26 while searching: 0.0501 / 0.893 = 0.056 against 0.0626 / 0.979 = 0.064 (still 12% cheaper) | **FAIL** against "does not survive" (M5) |
| 43 | D64-F10 at 115: 2^(29.318 − 29.453) = 0.911, and the slope gives 115^−0.021 = 0.905, against the 0.95 drawn | **FAIL** (M6) |
| 44 | Endings hedge: 1,965 × 1.441 = 2,832; +867; 16.6 × 1.441 = 23.9 days | PASS (m15 rounding) |
| 45 | Calibrated mean of the earlier four: (1.438 + 1.005 + 1.559 + 1.530) / 4 = 1.383, against the 1.441 hedge | basis differs (M3) |

## Counts

Blocker 3 · Major 9 · Minor 18
