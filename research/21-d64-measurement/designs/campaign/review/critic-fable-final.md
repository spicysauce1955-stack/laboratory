# Final verification (fable-final), round 2c

Checked against `reports/d00-plain.html` (rendered at 1280 px, light and dark), `content/*.md`,
`data/*-figures.json`, `data/d64-facts.json`, and the figure screenshots at 1280 and 400 px.

## Verdict

The owner would no longer say "no cutting conclusions". The first screen opens with "What to do
next", says in its second sentence that D=64 was run and measured (99.6 min, 1,537 matches, 809 of
1,024 groups) and that only the complete solve is open, gives its price ($295 / $417), the
configuration, and a recommendation. Each of the nine statements leads with a verdict and labels
what is Established, Likely and Open; CON-T1 has a recommendation in every row. All eight Blockers
from the three critics are fixed. Two new Majors remain: D64-F10's headline still reads as a 9%
scaling loss against conclusion 7's "linear", and the "$500 cap with a hard stop" does not say
that the stop meters the lab's accounting, which assumes the very tail that is open.

## 1. Blocker verification

| Critic / id | Subject | Status | Evidence |
|---|---|---|---|
| figures B1 | D64-F16 "room to spare", cap line | FIXED | Why now: "fits a fresh $500 cap even at its unlucky end, $417, but not the $399.42 left"; two labelled reference lines ($399.42, $500); "$100.58 spent" zone label gone. |
| figures B2 | P2-F4 callout contradicts dots | FIXED | Callouts are D5 as run: "20% below the RTX 5080" and "$0.073: 27% below the RTX 5080's $0.100"; the model's 20.5/12/3% is only in text, labelled a multi-day model. |
| conclusions B1 | Statement 3 "Established" on the law's spread | FIXED | Split labels (no match lost: Established; mean: Likely; spread: Open); 1.34 ×/1.59 × gone from the front; `en-conclusion` and the phase-3 opening say "the law's spread is not shown"; "planning basis" wording gone. |
| conclusions B2 | "$192 to $295, budget to $417" | FIXED | $295 leads, $417 named as 97.5% of completion time, $192 "search time only; no run reaches it", $349/$493 at twice the tail (facts match: 348.98 / 492.98), 6.3 h (4.7–8.9), 7.4 h at 115. No "$192 to $295" left outside the appendix's change log. |
| conclusions B3 | Sign of Vast-vs-Salad rests on the bill; $254 Salad-only | FIXED | Statement 4: "level, $0.170 against $0.172", "Open once tails are paid"; CON-T1 row "up to $254 if a long run pays the main run's overheads … which phase 2's model puts far lower"; `d64-projection` says the two models are not reconciled. |
| opus B1 | P2-F4 (same as figures B2), C6, p2 text | FIXED | As above; C6 and `p2-conclusion` say "in phase 2's model of a multi-day run". (20.5% vs the drawn 20% is still two bases; Minor, not re-listed.) |
| opus B2 | D64-F16 why and reference | FIXED | Same as figures B1. |
| opus B3 | "exactly 16 times as much, $3,069 to $4,718"; two prices for 2^12; `en-verdict` present tense | FIXED | Front says "16 times the tries"; `d64-projection` explains the ratio is a little under 16 while searching and sets $4,718 beside phase 2's $1,965–2,223 with the reason; `en-verdict` ends "phase 4 then priced groups of 2^16 keys on RTX 5080s instead". |

Blockers: 8 of 8 FIXED, 0 PARTLY, 0 NOT FIXED.

## 2. First two screens and "Conclusions and recommendations"

- What was measured: clear on the first screen (paragraph 1, statement 1 sentence 2, statement 2).
  The misreading "D=64 was never run" is no longer possible: it is stated three times that the
  main run ran, measured the law, solved 809 groups and stopped by design.
- What to do next: clear (read the bills, ask for quota, then the solve only if the instance is
  wanted). The contents list is collapsed, so the conclusions start on screen one.
- Decided vs open: clear per statement and in CON-T1.
- Nothing found wrong against the facts (spot-checked: $295/$417/$349/$493, 6.3/7.4 h, 17–19 h
  Salad-only, $181/$90 for 99%/90%, 1.89/1.30/level, $217.41/$331.47, slope 0.979).
- Still weak: the two Majors below.

## 3. Figures at 1280 and 400 px

| Figure | 1280 | 400 | Note |
|---|---|---|---|
| D64-F16 | passes | readable | At 400 the two dashed cap lines run through four row labels; legible, Minor. See N2 for the why-sentence. |
| D64-F14 | passes | passes | Four bases, values in the row labels, "same price" line, the level case drawn. |
| D64-F10 | fails on headline | same | See N1. |
| P2-F4 | passes | passes | Callouts now match the dots. |
| EN-F4 | passes | passes | Zone, percentiles and selection ("studied because three ended slowly") all on the chart. |
| CMP-F2 | passes | passes | Headline, bars and why all on the runs basis ($274.44). |

## New findings

| # | Rank | Where | What is wrong | Why it matters | Exact fix |
|---|---|---|---|---|---|
| N1 | Major | D64-F10 headline, caption; `d64-scaling` paragraph after D64-T13; `content/50-d64.md` line 15 | The headline is "Speed per machine fell 9% from one machine to 115: 0.91", and the ringed dot sits below the shaded band. Conclusion 7 and the figure's own why say "scale linearly". The reader sees a loss the conclusion denies. The 0.91 is also not a fleet-size effect alone: the 115-machine point is the only one at K = 2^26 (0.98, named in the caption) and the only one where 84 of the 135 searching machines were Vast's, which ran at 0.93 of Salad's speed in that run [d64.b5.vast_over_salad.rate, d64.b5.vast.machines_searching, d64.b5.salad.machines_searching]; the one-machine reference is Salad. My arithmetic, not a fact: 1 − 0.62 × 0.07 ≈ 0.96, × 0.98 ≈ 0.94, leaving about 0.97, the same as the 16-, 62- and 94-machine fleets. The Vast mix is named nowhere in the figure or the section. | This is the figure behind "run the 135-card solve on the loop as it is". Its headline argues against its own conclusion, and the confound that explains the low dot is missing. | Headline: "Fleets from 16 to 94 machines ran at 0.97 of one machine's speed; the main run's 0.91 mixes in a larger table and Vast's slower machines". Callout: "the main run, 115 machines: 0.91 (K = 2^26; 84 of 135 machines on Vast, which ran at 0.93 of Salad's speed)". Caption: add after "kept 0.98 of its speed": "and 84 of its 135 searching machines were Vast's, at 0.93 of Salad's speed, while the one-machine run was on Salad". Same clause in the paragraph after D64-T13 ("so part of that loss may be the table and the provider mix rather than the fleet") and at line 15. Optionally add fact `d64.scale.per_machine_vs_one.n115_adjusted` if a number is wanted in print. |
| N2 | Major | "What to do next"; statement 1; CON-T1 row "Go-ahead"; D64-F16 why ("fits a fresh $500 cap even at its unlucky end") | "A fresh $500 cap with a hard stop at it" does not say what the stop meters. The lab's cap is counted in the lab's accounting, which already assumes one Salad tail (the programme's $100.58 includes $20.97 of assumed Salad tails, CMP-T1). If Salad bills twice the assumed tail, a run stopped at $500 on the lab's meter is invoiced about $590 (500 × 0.1815 / 0.1534, [d64.b5.all.usd_per_2p40_all_rented_tail_k2, …_k1]); the stop does not bound the one risk statement 1 names. Statement 1 itself gives $493 at twice the tail, and the figure's own axis note adds up to +8% on price, so "fits even at its unlucky end" is true only on the assumed tail. | The owner is told the hard stop is the protection that replaces the law's percentiles (statements 1 and 3). As written it protects the lab's estimate, not the bill. | Statement 1, after "a fresh cap with a hard stop at it": "The stop acts on the lab's accounting, which assumes one tail: until Salad's bill is read, a stop at $420 on that meter keeps the invoice under $500 even at twice the tail; once the bill is read, set it from the measured tail." (needs fact: 500 × k1 / k2 ≈ $423.) CON-T1 Go-ahead recommendation: append "read Salad's bill first, or stop at $420 on the lab's meter". D64-F16 why: "…fits a fresh $500 cap at its unlucky end on the assumed tail ($417; $493 at twice the tail), but not the $399.42 left of this one; …". |

## Count

New: Blocker 0 · Major 2. (Minors not re-listed, per the brief.)
Earlier Blockers: 8 FIXED, 0 PARTLY, 0 NOT FIXED.
