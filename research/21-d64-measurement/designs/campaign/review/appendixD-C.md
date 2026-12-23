# Appendix D input from Editor C (D=64)

Every number that changed in `content/50-d64.md` and in the figures built by `data/build_d64.py`
in round 2: old → new, why, where. No fact value changed, and no fact id was removed or renamed
(checked against the pre-edit `d64-facts.json`: 0 removed, 0 values changed, 3 added).

## Changed numbers (basis corrections)

The plan (section 2) makes the D=64 main run alone the basis for matches found ÷ expected at D=64
(`d64.b5.match_ratio` 1.021, 0.971–1.073, n 1,537). The 8-run D=64 pool (`d64.all.D64.match_ratio`
1.020, 0.970–1.073, n 1,541) is forbidden in figures and conclusions.

| Where | Old | New | Why |
|---|---|---|---|
| 50-d64.md, summary paragraph *D=64 and D=52* | "Pooled over the 8 D=64 runs it is 1.020 (0.970–1.073, n = 1,541), dominated by block 5." | "At D=64 the main run alone reads 1.021 (0.971–1.073, n = 1,537); the seven short D=64 runs add only 4 matches." | Basis: 8-run pool → the main run (`d64.b5.match_ratio`, `d64.b5.matches_observed`; 4 = `d64.b2.D64.matches_observed`) |
| 50-d64.md, finding of `#d64-ratio` | "pooled over the 8 D=64 runs 1.020 (0.970–1.073)" | "the D=64 main run reads 1.021 (0.971–1.073)" | Same |
| 50-d64.md, `#d64-ratio` intro | "the pooled D=64 row, dominated by block 5, is the D=64 result" | "the D=64 main run (block 5) is the D=64 result, and the pooled D=64 row adds only their 4 matches" | Same. The pooled row stays in D64-T5, where tables may show it. |
| D64-F5 headline | "…pooled D=52 is within 0.6% and D=64 within 7%." | "Matches found met the law at D=64 as at D=52: 1.021 and 1.002" | The plan's headline. The figure is now 4 pooled rows. The D=64 row is the main run, not the 8-run pool. |

## Corrected statement

| Where | Old | New | Why |
|---|---|---|---|
| 50-d64.md, `#d64-projection`, *Assumptions* | "M = 2^16 fits under the $500 cap with room for the unlucky tail of the spread, M = 2^12 does not." | "with M = 2^16, budget at least $417, the unlucky end of the spread; that fits a fresh $500 but not the $399.42 left of this programme's cap after its $100.58. M = 2^12, at $3,069 to $4,718, fits neither." | The plan says never to write "under the cap" for $417: $500 − $100.58 = $399.42 < $417. Facts: `d64.proj.M2p16.usd_rented_tail` (ci_hi 416.6), `d64.cost.cap`, new `d64.cost.cap_left`, `d64.cost.total_ledger`, `d64.proj.M2p12.*`. |

## Numbers newly printed (from existing facts; no new measurement)

| Where | Numbers | Source |
|---|---|---|
| 50-d64.md, finding of `#d64-projection` | "($417 if unlucky)" added after $192 to $295 | `d64.proj.M2p16.usd_rented_tail` ci_hi |
| 50-d64.md, Conclusion | "($417 if unlucky)" added after $192 to $295 | Same. This keeps the Conclusion in line with D64-F16. |

## Figure text: numbers that changed (old → new)

All the numbers below are formatted in `build_d64.py` from facts. None is typed.

| Figure | Old | New | Why |
|---|---|---|---|
| D64-F1 | Headline "Block 5 found 1,537 matches against 1,505 expected, inside the 95% band at every minute." Drew counts against expected. | Headline "At D=64 matches stayed inside the law's 95% range all 104 minutes: 1.021". Draws the running ratio, from minute 16. End callout "1,537 matches, 1.021 (0.971–1.073): range ±5%, run stopped". | The plan's view. The ratio starts at the first minute with 100 or more matches expected (new facts `d64.b5.ratio_t.first_minute` 16 and `d64.b5.ratio_t.min_expected` 100). The builder checks the final ratio against `d64.b5.match_ratio`. |
| D64-F5 | No callouts. Reference unlabelled. | Callout on the main run: "±5% at 95%: inside the price's own −22% to +8%". Rows: 260,761 matches: 1.002; 1,537: 1.021; 15,327: 1.016; 3,765: 0.980. | Facts: `d64.b5.match_ratio_half_width`, `d64.proj.M2p16.usd_in_task_price_ci_rel_lo/hi`, `d64.all.D52.*`, `en.det.pooled.le50` (range 1.000–1.032 read from `en_detection_bins` "≤50", checked against the fact), `p2.detect.pooled*`. Values are as read from B's facts on the final run. |
| D64-F8 | "Salad cost between half and two thirds of Vast for every card both carry." | "While searching, Salad cost $0.053–0.062 per 2^40 tries on every card; Vast $0.085–0.106" | The plan's headline. Values are exact fact ranges (`d64.hw.*.mean.usd_per_2p40_in_task`). |
| D64-F14 | "Vast cost 1.9 times Salad in-task and 1.3 times with dead launches and tails." | "Vast cost 1.89 times Salad while searching, 1.30 times once launches and tails are paid". Callouts "1.89 × Salad (1.76–2.02)", "1.30 × (1.13–1.49)", "only 61% of Salad rentals ever searched; Vast 92%". | Rounded to the fact's two decimals (`d64.b5.vast_over_salad.intask`, `.tail`, `d64.b5.*.launch_yield`). The "all" rows were dropped from the figure's dataset view. |
| D64-F6 | "Rate is flat in K for the RTX 5080 and 5090 and drops for the RTX 3090 at 2^26." Absolute rates. | "At 2^26 keys the RTX 5080 kept 0.98 of its speed, the RTX 3090 0.81". Ratios to 2^22 with callouts "0.81 (0.75–1.07), three machines", "0.89 (0.82–0.98) against 24 earlier machines", "0.98". | The plan's view. The builder checks the ratios against `d64.k.3090.ratio_2p26_over_2p22` (with ci) and `d64.k.5080.ratio_2p26_over_2p22.block3`. |
| D64-F10 | "log-log slope 0.98". Absolute rate, reference "perfect scaling". | "slope 0.979 (1 = linear)". Speed per machine ÷ one machine's speed, with callouts "115 machines: 0.95" and "slope 0.979 (0.948–1.010) over 6 fleets". Zone 0.916–1.092 "one machine's own spread (±1 sd)". | 0.98 → 0.979 is the fact at its own precision (`d64.scale.loglog_slope`). The zone is 2^±`d64.machine_rate.sd_pooled` (0.127 log2). |
| D64-F11 | Reference label "fit". Annotation "projection at 135: 84 s". | Reference "fit: 7.2 s + 0.57 s per machine (R² 0.997)". Callouts "73 s at 115 machines (measured)" and "84 s at 135 cards: projected, untested". | Facts `d64.scale.tick_p50_intercept/slope/r2`, `d64.scale.n115.tick_s_p50_scheduled`, `d64.scale.tick_p50_at135`. The builder checks intercept + slope × 135 = 84 and × 300 = 177. |
| D64-F15 | "Solving the groups at M = 2^16 needs 16 times fewer tries than at M = 2^12; 90% costs 31% of all." x in log2 tries, three references. | "Solving 90% of the groups takes 31% of a full solve's tries; 99% takes 61%". x is tries ÷ the law's mean work (1 = 2^50.91). The main run's point is at 0.196 with "main run stopped here: 809 solved, 788.6 expected (+1.5 sd)". | The plan's view (absorbs D64-F2). Facts `d64.proj.M2p16.cost_frac_90pct_vs_all/99pct`, `d64.proj.M2p16.tries_all_solved`, `d64.proj.block5_log2_tries_over_M16_all_solved`, `d64.b5.solved_*`. The builder checks the curve against `d64.b5.solved_expected` and the report-data projection curves. |
| D64-F16 | "All groups at M = 2^16 cost $192 to $295; at M = 2^12 $3,069 to $4,718." Reference "$500 cap". | Headline "Solving every D=64 group costs $192–295 with 2^16-key groups, $3,069–4,718 with 2^12". Zone label "over the $500 D=64 cap ($100.58 spent)". Callout "$417 if unlucky (97.5%): budget at least this". 2^16 group header "…about 6.3 h on 135 cards; plan on more: the main run held about 115 alive". | Facts `d64.proj.M2p16.*`, `d64.proj.M2p12.*`, `d64.cost.cap`, `d64.cost.total_ledger`, `d64.scale.n115.machines_alive`. |

## Renamed terms (no value changed)

These are glossary renames in `50-d64.md` summary paragraphs, findings, the projection method and
the Conclusion:

- "Block 5" → "the D=64 main run". The first use keeps "(block 5: …)" as the key.
- "observed/expected" → "matches found ÷ expected".
- "in-task" → "while searching".
- "rented + one tail" → "machine time + one assumed tail".
- Rulings in the `#d64-decisions` finding: "a shorter block 5" → "a shorter main run".

## Facts added (`d64-facts.json`)

- `d64.cost.cap_left` 399.42 $. Assumed: `cost.cap` − `cost.total_ledger`.
- `d64.b5.ratio_t.first_minute` 16 min. Derived from `block5/matches_t.csv`.
- `d64.b5.ratio_t.min_expected` 100 matches. Assumed: D64-F1's display rule.

## Datasets added (`d64.json`)

The plan's figure views, each built from the same sources and checked against the facts:

- `d64_b5_ratio_t`
- `d64_rate_ratio_k`
- `d64_proj_norm`
- `d64_law_pooled`

`d64_projection_cost` is rebuilt from facts, 2^16 first. `d64_b5_provider_cost` drops its "all"
rows. `d64_cost_card_provider` gains a `card_label` column. Every other dataset is unchanged.

## Round 2c

Every value below is printed from a fact, and no existing fact id changed value or was removed
(checked by comparing `d64-facts.json` with its round-2 copy).

### New facts (`d64-facts.json`, built by `round2c_facts` / `round2c_ds_facts` in `build_d64.py`)

FIX-RULINGS ids:

| id | value | basis | from |
|---|---|---|---|
| `d64.proj.M2p16.usd_rented_tail_2x` | 348.98 (261.55–492.98) $ | projected | `b5.all.usd_per_2p40_all_rented_tail_k2` × 2^(`proj.M2p16.tries_all_solved` − 40); same completion-time spread |
| `d64.proj.M2p16.usd_90pct` | 90.43 $ | projected | `unit_usd_rented_tail` × 2^(tries for 90% − 40) |
| `d64.proj.M2p16.usd_99pct` | 180.85 $ | projected | same at 99% |
| `d64.proj.M2p16.wall_hours_115` | 7.415 (5.557–10.474) h | projected | `card_hours` ÷ `scale.n115.machines_alive` |
| `d64.proj.M2p16.wall_hours_salad_lo` / `_hi` | 17.05 / 18.95 h | projected | `card_hours` ÷ `p2.d64.quota_left_hi` (50) / `_lo` (45) |
| `d64.scale.per_machine_vs_one.n115` | 0.9107 | derived | 2^(`scale.n115.log2_per_machine` − `scale.n1.log2_per_machine`) |
| `d64.scale.per_machine_vs_one.n62` / `n94` | 0.9679 / 0.9718 | derived | same |

Added for my figures and text:

| id | value | basis | from |
|---|---|---|---|
| `d64.scale.per_machine_vs_one.n4` / `n16` | 1.0880 / 0.9698 | derived | same as n115 |
| `d64.b5.vast_over_salad.rented` | 1.5928 | assumed | `b5.vast` ÷ `b5.salad` `usd_per_2p40_all_rented` |
| `d64.b5.vast_over_salad.tail_salad2x` | 1.0126 | assumed | Vast `…tail_k1` ÷ Salad `…tail_k2` |
| `d64.hw.3090/5080/5090.vast_over_salad.in_task` | 1.9841 / 1.5244 / 1.7225 | assumed | `hw.<card>.vast.mean` ÷ `hw.<card>.salad.mean` `usd_per_2p40_in_task` |
| `d64.k.5080.ratio_2p26_over_2p22.block3_crude` | 0.9792 (0.8055–1.086) | derived | the `d64_rate_ratio_k` row; same crude method as the 3090's |
| `d64.k.3090.machines.drop_2p26_vs_le2p24` | 0.1067 (0.0241–0.1824) | derived | 1 − `k.3090.machines.ratio_2p26_over_le2p24` |

`d64.cost.cap_left` (399.42) is unchanged. It moved into `round2c_facts` so the figures can read it.

### Datasets (`d64.json`)

- **New:** `d64_b5_vast_over_salad` (D64-F14: Vast ÷ Salad on four bases).
- **New:** `d64_scaling_vs_one` (D64-F10: speed per machine ÷ the one-machine run, six fleets).
- **Rebuilt:** `d64_projection_cost` (D64-F16).
  - 2^16 rows: machine time + one assumed tail $295; two assumed tails $349; while searching only, a floor, $192.
  - 2^12 rows: only the while-searching floor, $3,069. The $4,718 with-tail row is gone from the figure (R5; it stays in D64-T17).
- **Changed:** `d64_cost_card_provider` gains `card_group` ("RTX 3090: Vast 2.0 × Salad"). Its main-run rows are labelled "the D=64 main run".

### Changed numbers in figures (old → new, why, where)

- **D64-F16**
  - Headline: "$192–295 … $3,069–4,718 with 2^12" → "$295 …, $417 if unlucky" (R3; $192 is no longer the low end of a range).
  - Rows: + $349 (two assumed tails); − $4,718.
  - Group headers: + "7.4 h on 115"; "cards" → "machines".
  - References: "over the $500 D=64 cap ($100.58 spent)" → "$399.42 left of this programme's cap" + "a fresh $500 cap" (rigor B2, controller note 1).
  - Callout: "$417 if unlucky (97.5%): budget at least this" → "$417 if unlucky (97.5%)", no ring.
  - Axis: max $10,000 → $5,000, ticks $100, 200, 500, 1,000, 2,000, 5,000.
- **D64-F15**
  - Callouts: + $90 / $181. The main-run callout reads "stopped here by design … (1.5 standard deviations above)".
  - x reference label: + ", $295".
- **D64-F14**
  - Before: dollars per provider.
  - After: Vast ÷ Salad, 1.89 (1.76–2.02), 1.59, 1.30 (1.13–1.49), 1.01 (R6).
- **D64-F10**
  - Before: efficiency 0.997–0.950, with an "estimated" series.
  - After: per machine ÷ one machine, 1.00 / 1.09 / 0.97 / 0.97 / 0.97 / 0.91.
  - Callout: "115 machines: 0.95" → "the main run, 115 machines: 0.91" (R8, rigor M6).
  - The slope moved to the caption.
- **D64-F6**
  - The 5080 callout "0.98" gains its crude interval (0.81–1.09).
  - The 3090 three-machine callout gains "includes no change".
  - Headline "RTX 3090 0.81" → "0.89" (the 24-machine figure, rigor M5).
- **D64-F8**
  - The headline's Vast range drops the 4090: $0.085–0.106 → $0.095–0.106, "on the same cards".
  - New whiskers from the two runs.
- **D64-F11:** the 135 callout reads "machines", not "cards". The why drops "300 / shard the loop" (R8).
- **D64-F5:** the callout now reads "±5% (95%): smaller than the price uncertainty, −22% to +8%" (controller note 3).
- **D64-F1:** the headline reads "from minute 16 to 104" (rigor m9). New zone: "before minute 16: under 100 matches expected".

### Changed numbers in `50-d64.md` (old → new, why, where)

- **Opening "The decision", d64-projection finding, Conclusion**
  - "$192 to $295" → "$295 …, $417 if unlucky; $192, a floor no run reaches" (R3).
  - "$3,069 to $4,718" → "16 times the tries: $3,069 while searching alone" (R5).
  - Added: 7.4 h at 115; the main run's 1,537 matches, 809 of 1,024 groups, ±5% (coordinator).
- **Opening hardware, d64-hardware:** added Vast ÷ Salad on machine time 1.59, level 1.01, and $0.170 against $0.172 (R6). Added per-card ratios of 1.5 to 2.0.
- **Opening "N and M", d64-nm finding and text, caveat 7**
  - "10–20%" / "10 to 20%" → "about 11% (2–18%)", from the new drop fact (R7, rigor M5).
  - The 0.81's crude interval now carries "includes no change".
- **Opening "Machines":** "(9%), within the spread of single machines" → "0.91 … just outside one machine's ±1 sd, inside 2 sd". "about 150" → dropped (R8, rigor M6/M8).
- **D64-T13:** new column, per machine ÷ the one-machine run (1.000, 1.088, 0.970, 0.968, 0.972, 0.911).
- **d64-time:** three clocks, 99.6 / 104 / 111.2 min (rigor m9).
- **d64-projection**
  - New: "$417 leaves out" (price interval; $0.182 against $0.153, so $349, 262–493).
  - New: $181 / $90.
  - New: 6.3 h (4.7–8.9), 7.4 h (5.6–10.5), 17 to 19 h on 45 to 50 Salad replicas.
  - New: the R5 paragraph ($3,069 / $4,718 at the main run's prices; 0.960, 0.942–0.977, n = 343; phase 2's $1,965 to $2,223; $0.067 against $0.062 against the main run's Salad $0.132 against $0.063).
  - Assumptions: "a 3090 would lose 10 to 20%" → "slowed to 0.89".
- **Vocabulary (R11)**
  - Cost-basis definitions are renamed.
  - Headers renamed in D64-T5/T6/T7/T8/T10/T11/T17.
  - "block 5" is replaced by "the main run" everywhere outside run tables, the run order and its first use.
  - "Observed/expected" → "matches found ÷ expected".
  - "in-task" → "while searching".

## Final

These changes answer `critic-fable-final.md` N1 and N2. No existing fact id changed value or was
removed.

### New facts

| id | value | basis | from |
|---|---|---|---|
| `d64.proj.stop_on_lab_meter` | 422.52 $ | derived | `cost.cap` × `b5.all.usd_per_2p40_all_rented_tail_k1` ÷ `…_k2`, explained in the note below |
| `d64.scale.per_machine_vs_one.n16_to_n94` | 0.9698 | derived | mean of `per_machine_vs_one.n16`, `.n62` and `.n94` (each 0.968 to 0.972) |
| `d64.b5.vast.share_of_searching` | 0.6222 | measured | `b5.vast.machines_searching` (84) ÷ `b5.all.machines_searching` (135); added for others, not printed by me |

The note on `d64.proj.stop_on_lab_meter` reads: the stop on the lab's accounting, which assumes
one Salad tail per machine. It keeps the invoice under the $500 cap if Salad bills twice that tail.
It assumes the main run's provider mix and machine lives, Salad's list price and Vast's 600 s tail.

I added no combined adjustment of the 0.91. The main run's Salad machines already searched at the
one-machine run's rate, so multiplying a provider-mix factor by a table factor would count the
table twice.

### Changed numbers

| where | old → new | why |
|---|---|---|
| D64-F10 headline | "Speed per machine fell 9% from one machine to 115: 0.91" → "Per machine, fleets of 16 to 94 ran at 0.97 of one machine's speed" | N1 |
| D64-F10 callout | "the main run, 115 machines: 0.91" → "… 0.91 (K = 2^26; 84 of 135 machines on Vast, which ran at 0.93 of Salad's speed)" | N1 |
| D64-F10 caption | + "and 84 of its 135 searching machines were Vast's, at 0.93 of Salad's speed, while the one-machine run was on Salad" | N1 |
| `50-d64.md` opening "Machines" | "0.91 of the one-machine run (9%; …)" → "fleets of 16 to 94 machines ran at 0.97 …; 115 fell to … 0.91 …, but that fleet is the main run, at K = 2^26 and with 84 of its 135 searching machines on Vast, which ran at 0.93 of Salad's speed …" | N1 |
| `d64-scaling`, after D64-T13 | "part of that loss may be the table" → "… the table and the provider mix …" (+ 84 of 135 on Vast at 0.93; + the 16 to 94 fleets at 0.97) | N1 |
| D64-F16 why | "fits a fresh $500 cap even at its unlucky end, $417, but not the $399.42 left …" → "fits a fresh $500 cap at its unlucky end on the assumed tail ($417; $493 at twice the tail), so stop it at $423 on the lab's meter, which assumes one tail; the $399.42 left of this cap is too little …" | N2 |
| `d64-projection` assumptions | + the stop meters the lab's accounting (one Salad tail); 0.182 ÷ 0.153 per metered dollar at twice the tail; $493; stop at $423 until Salad's bill is read; $417 on the meter still finishes | N2 |
| `50-d64.md` opening "The decision" and Conclusion | "a fresh $500 cap with a hard stop at it" + "$423 on the lab's meter … until Salad's bill is read" | N2, so the three places agree |

The builder checks that the unlucky end on the lab's meter ($417) fits under the stop ($423).
