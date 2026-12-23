# Appendix D input from Editor B (phase 2 and endings)

Every number that changed in `content/30-phase2.md`, `content/40-endings.md`, `data/build_p2.py`
and `data/build_en.py` in round 2: old → new, why, where. No fact value changed, and no fact id was
removed or renamed. Both builders reproduce every earlier fact unchanged (checked against the
pre-edit `p2-facts.json` and `en-facts.json`).

## Changed numbers (basis corrections)

The plan (section 2) keeps the tries-searched multiples (`p2.d2/d4/d5.tries_over_EW`) out of
figures and conclusions and uses the calibrated work (`p2.d2/d4/d5.eff_over_need`, the same values
as `en.prior.D2/D4/D5.w_over_ew`). Prose that used the tries-searched multiple for a D=56 run now
uses the calibrated one.

| Where | Old | New | Why |
|---|---|---|---|
| 30-phase2.md, finding of `#p2-runs` | D4 and D5 "needed 1.60 and 1.69 times the mean tries" | "needed 1.56 and 1.53 times the law's mean work" | basis: tries searched (`p2.d4/d5.tries_over_EW`) → calibrated work (`p2.d4/d5.eff_over_need`) |
| 30-phase2.md, `#p2-d2` | "after 0.98 E[W] tries" | "needing 1.01 times the law's mean work (calibrated)" | same; `p2.d2.tries_over_EW` 0.983 → `p2.d2.eff_over_need` 1.005 |
| 30-phase2.md, `#p2-d4` | "after 1.60 E[W] tries" | "needing 1.56 times the law's mean work (calibrated)" | same; 1.601 → 1.559 |
| 30-phase2.md, `#p2-d5` | "after 1.69 E[W] tries" | "needing 1.53 times the law's mean work (calibrated)" | same; 1.692 → 1.530 |
| 30-phase2.md, `#p2-runs` intro facts comment | cited `p2.d4/d5.tries_over_EW` | cites `p2.d4/d5.eff_over_need` | the sentence no longer uses the tries-searched values |

D1 and D3 (D=52) keep "0.80 E[W]" and "0.78 E[W]": they have no calibrated value, and the text
already labels them as estimates. The tries-searched multiples stay in P2-T9 only, under the
header "Tries searched ÷ the law's mean work (CDF)", with the caption noting the basis is used for
no conclusion.

## Renamed headers (no value changed)

| Where | Old | New |
|---|---|---|
| P2-T9 | "Tries / E[W] (CDF)" | "Tries searched ÷ the law's mean work (CDF)" |
| P2-T9 | "Effective / mean need (percentile)" | "Calibrated work ÷ the law's mean work (percentile)" |

## Numbers newly printed (from existing facts or datasets; no new measurement)

| Where | Numbers | Source |
|---|---|---|
| P2-T9, new column "Minutes to the law's mean work" | D2 80, D4 106, D5 94; D1/D3 "—" | `p2.d2/d4/d5.EW_fleet_min` (previously only in P2-F8/F9 and prose) |
| P2-T9, new column "Fleet speed after 10 min (tries/s)" | D2 2^34.87, D4 2^34.32, D5 2^34.65; D1/D3 "—" | `p2.d2/d4/d5.log2_rate_after_ramp` (minutes 10–60 of the goal clock; previously only in cut P2-F8) |
| P2-T15, new sub-rows D1–D5 | machine / Salad tail / Vast+RunPod tail / accounted: D1 1.17 / 2.56 / 0.25 / 3.98; D2 10.73 / 2.95 / 0.63 / 14.31; D3 1.27 / 0.00 / 1.27 / 2.55; D4 16.42 / 6.31 / 0.00 / 22.74; D5 14.49 / 5.08 / 0.00 / 19.58 | dataset `p2_costs`; facts `p2.dN.machine`, `.tail_salad`, `.tail_vast`, `.accounted` (previously only in cut P2-F10). Rounded per row, so the sums differ from the D row by $0.01 (44.08 vs 44.09 machine; 2.15 vs 2.16 other tails; 63.16 vs 63.15 accounted); the caption says so. |
| New P2-T17 (benchmark speed per card and kernel) | 18 medians 2^28.08 … 2^30.59 with min–max over boxes, and box counts | dataset `p2_kernel_rates`; facts `p2.kr.<card>_v<k>_log2`, `_n`, and new `_log2_lo`/`_log2_hi` (previously only in cut P2-F1) |
| New EN-T11 (end-phase rate by groups open) | earlier runs: 1.006 (0.971–1.040) 3,296; 0.970 (0.893–1.049) 600; 0.886 (0.754–1.028) 160; 0.925 (0.633–1.272) 32; 0.424 (0.183–0.764) 8. E1–E4: 1.003 (0.969–1.038); 0.975 (0.899–1.055); 1.295 (1.102–1.504); 1.068 (0.730–1.468); 1.641 (0.709–2.959) | dataset `en_rate_bins`; facts `en.prior.rate_bin.*`, `en.expl.rate_bin.*` (previously only in cut EN-F6) |
| 30-phase2.md, Conclusion | added "a lead over the RTX 5080 that shrinks from 20.5% to 12% once one assumed tail is paid" | `p2.lead3090.tail0`, `p2.lead3090.tail1` (already in the phase-2 text and P2-T8) |

## Figure numbers

All numbers drawn as text in P2-F2, P2-F4, EN-F2 and EN-F4 are formatted in the builders from
facts (`FACTS[...]` / `facts[...]`), never typed. No figure number differs from its fact.

## Facts added (ids only; no value changed)

- `p2-facts.json`: 68 ids newly published. 40 were built before but not kept (the filter keeps
  ids a figure or the text cites; P2-T17 and the P2-T15 sub-rows now cite them):
  `p2.kr.*_log2` and `p2.kr.*_n` for every probed card and kernel, and `p2.d1.tail_vast`,
  `p2.d2.tail_salad`, `p2.d2.tail_vast`, `p2.d3.machine`, `p2.d3.tail_salad`, `p2.d3.tail_vast`,
  `p2.d4.tail_vast`, `p2.d5.tail_vast`. 28 are new: `p2.kr.<card>_v<k>_log2_lo` / `_log2_hi`
  (min and max over boxes, for the 14 card/kernel cells probed on more than one box).
- `en-facts.json`: none added.

## Builder fixes that change no number

- `build_p2.py` keep rule: the phase-2 text now cites other parts' facts (d64, en, p1) in its
  Conclusion; the filter tried to keep them as p2 facts and failed ("cited facts not built"). It
  now keeps only `p2.` ids. Its scan of `build_cmp.py` also read the file name `"p2.json"` as a
  fact id; file names are skipped.
- `build_p2.py` retention: the cut figures' facts (`RETIRED_FIG_FACTS`) and every id in the
  previously published `p2-facts.json` stay published, so no id other parts cite can disappear.

## Round 2c

Fix round 2c, under `review/FIX-RULINGS.md`. No fact value changed, and no fact id was removed or
renamed. Both builders were checked against the round-2 baseline: `p2` lost no ids and `en` lost no
ids. Four facts were added (see the end of this section).

### Changed numbers in figures

| Where | Old | New | Why |
|---|---|---|---|
| P2-F4, callout on the RTX 3090 kernel 4 (D5) while-searching row | "$0.050 (0.049–0.051), 28 machines; $0.073 with one tail" | "$0.050 (0.049–0.051): 20% below the RTX 5080 in D5" | R6: the lead must be the one between the dots drawn. 20% is the new `p2.lead3090.d5_intask`, 19.9 |
| P2-F4, callout on the same group's tail row | "lead over the RTX 5080: 20.5% with no tail, 12% with one, 3% with two" | "$0.073: 27% below the RTX 5080's $0.100" | R6. 27% is the new `p2.lead3090.d5_tail1`, 27.0. The renewal model's 20.5/12/3% moved to the `#p2-d64` text beside P2-T13, labelled as a model of multi-day runs |
| P2-F2, callout on the RTX 3090's change | "1.70 (1.59–1.75), 32 → 28 machines; benchmark 1.48" | "1.70 (1.59–1.75); benchmark predicted 1.48" | At 400 px the callout landed in another group. The 32 and 28 machines moved to the caption, both formatted from facts |
| EN-F4, percentile labels of P1-D56, D4, D5 | 97th, 99th, 99th | 97.3rd, 98.8th, 98.6th | "99th" sat to the left of the drawn 99th-percentile line. One decimal is now used above the 95th; the other five labels are unchanged |
| EN-F4, shaded zone | the law's central 95%, 0.735–1.448 | above the law's 95th percentile, 1.344 to the axis end | R2: the law's spread is Open. The zone marks the runs above it |
| EN-F4, reference lines | 1, 1.344 (95th), 1.585 (99th) | 1 only (the law's mean) | The q95 line sat inside the central-95% zone. The q99 line is gone along with the claim it served |
| EN-F4, why | "the earlier excess (Fisher P = 8.6 × 10^−4) does not recur in unselected runs (P = 0.93), so plans budget the law with its spread and drop the 1.44 × hedge" | "0.77–1.06 × the law's mean work … 1.44 × hedge (set on tries searched); 3 of 8 runs above the 95th percentile" | R2 |

### Changed numbers in the text

| Where | Old | New | Why |
|---|---|---|---|
| 30-phase2.md, three readings, second | "its lead falls from 20.5% with no tail to 12% … and 3% at twice that" | "in D5 as run its lead … was 20% while searching and 27% on machine time + one assumed tail ($0.073 against $0.100)" | R6: D5 as run, the same numbers as the P2-F4 dots. The renewal model is in `#p2-d64` |
| 30-phase2.md, three readings, third | "Vast cost 1.3–1.7 times Salad … (1.44 in-task in D2; 1.34 with tails)" | "on the same card in the same run (D2), Vast cost 1.44 times Salad while searching and 1.34 on machine time + one assumed tail" | R6: 1.3–1.7 mixed runs and bases. The pair is in one run; the tail is assumed |
| 30-phase2.md, `#p2-d64` text beside P2-T13 | (new) | "20.5% on machine time, 12% with one assumed tail and 3% with two" | R6: the renewal model's lead, placed with P2-T13 and labelled a model of multi-day runs |
| 30-phase2.md, `#p2-d64` text | (new) | "machines lived a median of 92 minutes" | Supports the R5 pointer to `[[sec:d64-projection]]`. Fact `d64.b5.all.life_min_median`, 91.56 |
| 30-phase2.md, `#p2-d64` finding | "… 1.59 times that at the 99th percentile, and 1.44 times that if the D=56 excess persists; phase 4 later priced … at $192 to $295" | "… for groups of about 2^12 keys … phase 4 later priced groups of 2^16 keys on its main run's measured prices instead" | R2 (no upper percentile as a ceiling, hedge dropped); R3 ($192 is never the low end of a range with $295); R5 |
| 30-phase2.md, hedge sentence | "1.44 times E[W] on their mean … $2,830 and 23.9 days" | "the four earlier D=56 runs' mean tries searched ÷ the law's mean work: $2,832 and 23.9 days … Phase 3 found no defect and dropped that hedge" | R2 (the basis is named). $2,830 (`p2.d64.s3090.usd_x144`, × 1.44 rounded) → $2,832 (`en.d64.salad3090_usd_x_excess`, × 1.441), the value phase 3 and the endings use |
| 30-phase2.md, key-numbers bullet | "Every figure is 1.44 times larger if the D=56 excess persists." | "for 1,024 groups of about 2^12 keys … Phase 2 hedged every figure by 1.44 times (the earlier runs' tries searched ÷ the law's mean work); phase 3 dropped the hedge" | R2, R5 |
| 30-phase2.md, Conclusion | "Vast at 1.3 to 1.7 times"; "shrinks from 20.5% to 12%"; "$192 to $295" | "1.44 … while searching and 1.34 on machine time + one assumed tail"; "20% … 27% … a model of multi-day runs cuts that lead to 12% with one tail"; "$295 on its main run's measured prices ($417 at the unlucky end)" | Critic M11 adjusted to R3, R5, R6 and R7 |
| 30-phase2.md, P2-T17 cells | "2^28.08 [28.03, 28.14]" | "28.08 [28.03, 28.14]", header "(2^x tries/s [range])" | Notation only. The caption adds that steps between columns are not paired gains |
| 30-phase2.md, P2-T9 fleet speed | "2^34.87", "2^34.32", "2^34.65" | "34.87", "34.32", "34.65", header "Fleet speed, minutes 10–60 (2^x tries/s)" | Notation only. The header now names the window measured |
| 40-endings.md, `#en-d64` finding | "at 1.0 × E[W] with its 18.4% spread (99th percentile 1.59 × E[W])" | "at the law's mean work with a hard budget stop … the law's spread stayed unconfirmed" | R2 |
| 40-endings.md, `#en-d64` text | "planned at 1.0 × E[W] with the law's spread … the 95th percentile 1.344 × and the 99th 1.585 ×" | Same percentiles, now "not used as a ceiling", plus "3 of the campaign's 8 D=56 runs ended above its 95th percentile", "a hard budget stop", and the hedge basis named | R2 |
| 40-endings.md, `#en-verdict` | (new) | "3 of the campaign's 8 D=56 runs ended above it" | R2 (the law's spread is Open) |
| 40-endings.md, intro | (new) | "3 of the campaign's 8 D=56 runs ended above its 95th percentile" | R2 |
| 40-endings.md, Conclusion | "… plan D=64 at 1.0 × E[W] with the law's spread …" | Adds "3 of the campaign's 8 D=56 runs ended above its 95th percentile", "1.26 × their own earlier pace (probability 8.1 × 10^−4 …, found after the fact and not examined)" and "a hard budget stop, not its upper percentiles as a ceiling" | R2 |

### Renamed (R11; no value changed)

- "In-task" became "while searching", in prose and in the headers of P2-T6, P2-T8, P2-T10, P2-T13
  and P2-T14.
- "All rented time" became "machine time".
- "Accounted" became "the lab's accounting" or "machine time + one assumed tail", in P2-T2, P2-T9,
  P2-T15, EN-T10 and the cost findings.
- "Tail × 0/1/2" became "machine time / + one assumed tail / + two assumed tails" (P2-T8, P2-T13).
- "E[W]" became "the law's mean work", in prose and in the headers of EN-T1, EN-T2 and EN-T7. E[W]
  stays in symbol definitions and in the verbatim pre-registered quotes.
- "Bulk" became "the run's own earlier pace", in prose and in EN-T8.

### Facts added

| Id | Value | Basis |
|---|---|---|
| `p2.lead3090.d5_intask` | 19.8996 % | derived: 1 − `p2.cp.d5_3090_salad.intask` / `p2.cp.d5_5080_salad.intask` |
| `p2.lead3090.d5_tail1` | 27.0186 % | derived: 1 − `p2.cp.d5_3090_salad.tail1` / `p2.cp.d5_5080_salad.tail1` |
| `en.d56.above_p95` | 3 runs | derived: P1-D56, D4, D5 above the law's 95th percentile (same count as `cmp.d56.above_p95`) |
| `en.d56.runs` | 8 runs | P1-D56, D2, D4, D5, E1–E4 |
