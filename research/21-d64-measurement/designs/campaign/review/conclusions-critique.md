# Critique of the two conclusion drafts

Checked against `review/STANDARD.md` ("Conclusions pass only if"), the report content and
`data/*-facts.json`. Every fact id cited by either draft exists (A: 135 ids, B: 114) and the values
quoted match the facts at their displayed precision, except where a block below says otherwise.
The faults are of three kinds: a number paired with the wrong basis, a verdict the cited section
does not carry, and labels that hedge by stacking.

## Faults common to both drafts

- **The Salad-tail scenarios are put on the wrong basis.** Both write "of the $274.44 the runs
  cost ... with no tail $217.53, with twice the tail $331.59". $217.53 and $331.59 are the parts'
  $274.56 (first watcher droplet included) minus and plus $57.03; $274.44 − $57.03 is $217.41.
  Appendix D already records exactly this slip in the old Summary. And "no tail" is wrong: it is
  no *Salad* tail; $21.10 of Vast and RunPod tails stay in.
- **Several labels per statement.** A2 carries three (Established, "Established to ±5%", Open), A6
  and A8 two each, both drafts' statement 3 two. The standard asks for one label per statement;
  stacking them is the hedging the owner complained about. Split the claim or scope the label.
- **The D=64 main run's cost per try is blamed on Vast alone.** A's campaign paragraph ("the rise
  ... from $0.066 in D5 to $0.125 ... is the Vast share of the fleet") and B4 ("paid nearly twice
  that because it bought speed on Vast") repeat a sentence of `cmp-cost` that the data do not
  carry. Block 5's Salad machines alone cost $0.095 per 2^40 tries on the same basis
  (`d64.b5.salad.usd_per_2p40_all_rented`), already 44% above D5. Block 5 also had no RTX 3090s
  (D5's were the cheapest card) and only 61% of its Salad rentals ever searched. Vast is part of
  the gap, not all of it. The clean number is the same-card, same-hours ratio, 1.89.
- **Too many numbers per statement.** A1 quotes nine figures, B1 eight. The standard wants the one
  number that decides it. The rest belongs in the section the statement links to.

## Draft A, verdict by verdict

**A1 (D=64 solve at M = 2^16).** True, the right section, the right numbers ($192/$295, spread
$144–271 and $221–417, 16×, 6.3 h, the 115-alive caveat). The label (Likely) is earned. Overreach:
"fits the $500 cap *only* with groups of 2^16 keys". Only M = 2^12 and 2^16 were projected; a
larger M is cheaper still, and M = 2^15 is unpriced in the report. The verdict the evidence
carries is "2^16, not 2^12". The 90%/99% lever is correct and decision-relevant, but it is a
second message; it belongs in the open decisions. "A target below 100% is the cheapest lever
left" is rhetoric. Keep the verdict, cut the numbers to the deciding pair plus the unlucky end.

**A2 (law at D=64).** The verdict and numbers are right. The label is wrong in form: three labels.
"Stopping the main run at ±5% was correct" is self-assessment, not a consequence. It also misses
the argument that actually decides "no more law runs": the ±5% is smaller than the projection's
own price uncertainty (−22% to +8% on the in-task figure, `d64.proj.M2p16.usd_in_task_price_ci_rel_*`),
so a tighter law would change no decision. The solved-group excess is better as a clause than as
an Open label hanging off an Established statement.

**A3 (no defect, drop the hedge).** The verdict, numbers and label are right. The consequence
illustrates the hedge with the phase-2 48-card RTX 3090 projection ($1,965 against $2,832), which
prices a different instance (groups of about 2^12 keys), next to A1's M = 2^16 projection. A reader
gets two incompatible D=64 prices in two consecutive statements. State the factor and the spread
instead. "Do not spend on it" is right and supported (`en-limits`, `cmp-known`).

**A4 (Salad first, Vast for speed).** Correct, well supported, honest label (Likely; the direction
is confirmed in D2, the size rests on Salad's price). Keep it. Add that a Salad-only fleet is
quota-bound (45–50 replicas), so it buys money with wall-clock time. A has the quota but not the
trade.

**A5 (Salad's bill).** The verdict and consequence are right; Open is right. The basis error is
above. "Moves the campaign's cost by a fifth" is fine. Add the short-run point the report
supports: in short Salad runs the assumed tail is most of the cost (71% of D1). Until the bill is
read, a setup must not be priced from a short run.

**A6 (chain mode).** The verdict, numbers and consequence ("use chain mode only when the round
trip itself is the question") are right. The two labels are unnecessary. Round-trip dominance is
Established on more than run 1: run 0's transport share and run 5's fitted R agree. The
5.3–8.8 × ratio is evidence, not a second verdict, and needs no label of its own.

**A7 (scaling; loop "will not scale").** Scaling to 115 machines is Established. "The laptop loop
is the part that will not scale further" is not: the tick limited no run, all 20,106 lines were
judged, and 177 s at 300 is a straight-line extrapolation. The consequence ("up to about 135 on the
current loop, shard before 150") is right and is the useful part. Say the loop is the cost that
grows, not that it fails.

**A8 (46% cut; "plan on $0.05 to $0.07 per 2^40 tries on Salad").** Reject the planning price. It
is an in-task figure: no boot, no dead launch, no tail. A Salad-only solve priced that way
undershoots the report's own Salad-only projection, whose with-tail unit price comes from block 5's
Salad machines at $0.132 per 2^40 tries. And $0.07 is not a fact (the nearest are 0.072 and 0.073,
on other bases). "Keep the automatic kernel choice" is not a decision anyone faces. The 46% belongs
in the Summary's evidence and the phase-2 conclusion, not in the list.

**A9 (live tasks correct).** Correct, Established, useful consequence (dedupe on content). Keep,
and point at `d64-checks` for the 115-machine evidence.

**A10 ("which Salad card is cheapest is not settled; do not choose a card on price").** Wrong as
stated. In-task at K = 2^22 the RTX 3090 *is* the cheapest: $0.050 (0.049–0.051, 28 machines) in
D5, and the phase-4 block-2 numbers lean the same way. What is open is (a) its lead once tails are
paid (20.5% → 12% → 3%) and (b) its rate at K = 2^26, the solve's table: 0.81 × (0.75–1.07) on the
run pair and 0.89 × (0.82–0.98) against the earlier machines, against 0.98 × for the RTX 5080. "Take
whichever of the two Salad supplies" ignores that the projection's rate is flat only for the 5080.
The decisive form is B9's: plan the solve on RTX 5080s. "Reading Salad's bill decides between them"
is half true: the bill settles the tail effect, not the K = 2^26 drop.

**A, open decisions.** Mostly right. Reject the row "More runs to explain the earlier slow D=56
endings, $43 to $91". That was phase 2's estimate for the very investigation phase 3 then ran
($64.07), so it is no longer an open purchase. "Make the loop's tick cheaper" is engineering, not
an owner decision. It lacks B's two real choices: all groups or 99%, and Salad-only or mixed.

**A, part conclusions.** Phase 1 is good (4 sentences). Phase 2 is good but presents the $1,965 D=64
price without saying that phase 4 changed the group size. Endings is good. D=64 has "stopping ...
was correct" and "the loop's tick ... is what limits a larger fleet" (see A7). The campaign
paragraph has the basis error ("the true figure lies between $217.53 and $331.59": not a bound, the
tail could be longer and the price different) and the Vast-only attribution. The benchmark and
live paragraphs are not asked for: those parts define the method and settle nothing.

**A, sharpenings.** Upheld: 2 (as a conditional, not a purchase advice), 3, 4, 5, 6, 7, 8, 9, 10,
11, 12, 13 (shortened: the paragraph already states 0.867 and P = 0.93 one sentence earlier). 14 is
upheld with a correction: the 3090's in-task lead is established and its lead after tails is not,
so "which card is cheapest is open" is wrong. Not applied: 1 (done by the conclusions themselves);
15 (the finding already says neither bears on the decision).

## Draft B, verdict by verdict

**B1 (solve at M = 2^16).** The numbers and label are right, and it has the most honest label note
("the factor of 16 is arithmetic"). "At no smaller M" is unsupported in the same way as A1's
"only". "Approve ... under a $500 cap" goes beyond the report, as B flagged. The only $500 in
the report is the D=64 programme's cap, which has $100.58 spent ($399.42 left, less than the $417
unlucky end). Whether the solve gets a fresh cap is a decision for the owner. The conclusion can say
"budget to $417"; the cap belongs in the open decisions.

**B2 (law; no trial run).** Correct, one label, Established is earned (±5% at D=64 by design,
±0.5% at D=52 over 26 runs). "Tightening it changes no decision above" is true but asserted. The
price interval (−22% to +8%) is the evidence for it, so cite it.

**B3 (no defect).** Correct. The consequence is the best of the two: plan at 1.0 × the mean,
budget the law's spread (1.34 × at the 95th and 1.59 × at the 99th percentile), no 1.44 × on top,
and no spend on explaining the earlier runs. The double label is acceptable in content but should
be one.

**B4 (cheapest try on Salad; "paid nearly twice that because it bought speed on Vast").** The
same-card ratio and the consequence are right, and Likely is right. The verdict's causal clause is
wrong (see "common faults"): $0.066 against $0.125 compares D5 (with RTX 3090s, 2^22 keys, long
machine lives) with block 5 (RTX 5080 only, 2^26 keys, 61% Salad yield). Use the same-card ratio
as the verdict.

**B5 (Salad's bill).** Right, with the basis error above. "It ... fixes ... the card choice of
statement 9" is half true (see A10).

**B6 (scaling; run the 135-card solve as is).** The best version of this verdict: the
near-term answer (no loop change at 135, tick 84 s) comes first, and the projection is called a
projection ("nothing above 115 was measured"). Keep it.

**B7 (chain mode; design rule).** Correct. The general rule ("do not design a live task in which
each result invalidates work in flight unless results arrive much less often than once per round
trip") is supported: it is the crossover condition of `live-chain-model`. The label is earned.
Keep it.

**B8 (live tasks ready).** Correct. "Plan on about 2 s each way up to 32 machines and a 5.0 s
up-path median at 115" is evidence, not consequence; it moves to the Summary.

**B9 (RTX 5080 for the solve).** The right verdict, the right label, the right deciding numbers,
with one false claim. "$0.053, $0.057 and $0.062 ... inside the 1.13 × noise between two single
runs": 0.0622 / 0.0534 = 1.17, outside 1.13. The report says "close to the noise bound", and its
own opening says "spread within noise", which is also wrong and is corrected (Appendix D). The
churn evidence (0.28 against 0.06 per machine-hour) is right. "Take 3090s as extra supply, not as a
saving" follows from the evidence. Keep it, worded as "count on no saving from them".

**B10 (solved-group excess, Open).** True; the reasoning that a lean toward more solved groups
makes a solve cheaper, not dearer, is sound. But it is not a decision-carrying conclusion, so it
does not earn a slot. It becomes a clause of the law statement.

**B, open decisions.** The better table: it adds the two real trade-offs (every group or 99%;
Salad-only or mixed) and puts the free action first. "Do not buy" a RunPod paid tier goes beyond
the report's conditional ("only if RunPod is wanted at scale"), as B flagged. It is upheld for this
workload on the report's own prices: an RTX 5080 at $0.38–0.39/h on RunPod against $0.15 on Salad
and $0.223 on Vast, and a cheapest-first fleet never chose RunPod. "$417 at the 97.5% end" is
right. The run ids for the Salad billing check are a useful addition.

**B, part conclusions.** Phase 1 and D=64 are 5 sentences (the limit is 4). Phase 2 calls phase 2's
D=64 options "superseded" because phase 4 "priced the same solve at $192 to $295". It is not the
same solve: M = 2^16 is a different instance with 16 times the keys per group. Phase 4's own
M = 2^12 Salad-only projection on the in-task basis ($1,937) agrees with phase 2's in-task $1,645
to $2,077. The phase-2 options stand as measurements; what changed is the choice of M. Endings is
good and has the strongest single sentence (P1-D56 already reaches 1.43 × on verified tries alone).
The campaign paragraph has the same "true figure lies between" overreach as A.

**B, sharpenings.** Upheld: Summary findings 3, 5, 6, 8 (as evidence in the Summary), 9, 10, 11,
the Summary closing paragraph, the `d64-nm` finding and split sentence, the `d64-hardware` finding,
the `en-verdict` finding (keeping the pre-registered rule's own name in quotation marks, since the
finding reports a sealed rule), and the `cmp-open` finding. Partly upheld: the `p2-d64` pointer to
phase 4, without "superseded". Rejected: the Summary sentence "the recommendation is to buy it" (the
report recommends no purchase: the law is already measured and the solve's value is the owner's
call), and the `p1-time` rule added to a finding line (a finding reports a result; the D=64
projection already quotes its spread).

## What both drafts miss that the report supports

1. **Why no further law run is worth buying.** The ±5% at D=64 is smaller than the price
   uncertainty of the projection it feeds (−22% to +8%). That is the deciding argument, not "±5%
   was paid for".
2. **The cost-per-try rise from D5 to the D=64 main run is not a Vast effect alone** (block 5's
   Salad machines: $0.095 against D5's $0.066). The `cmp-cost` sentence that both drafts inherit is
   corrected in the report and recorded in Appendix D.
3. **Short Salad runs are priced by the tail.** It was 71% of D1's accounted cost; the scale run's
   accounted cost per try was 4.1 times its machine cost. So no setup is priced from a short run
   until the bill is read.
4. **A Salad-only solve is quota-bound.** It saves money ($121 against $192 in-task) only by
   running on 45–50 replicas against the projection's 135 cards. That is the actual trade the
   owner faces.
5. **The 3090's cheapest-try result is tied to K = 2^22.** The solve's K = 2^26 erodes it; neither
   draft states both halves together without error.

## What the final version does

Nine statements, one label each, one deciding number each (with its interval and basis), and a
consequence that names an action. Their order: solve at M = 2^16; the law holds; no defect; Salad
first; Salad's bill; RTX 5080 for the solve; fleet size; live tasks; chain mode. Not adopted as
statements: A8 (no decision rides on it; its numbers stay in the Summary), A10 (wrong, replaced by
the RTX 5080 statement), B10 (folded into the law statement). Open decisions: B's table, corrected:
no "fresh $500 cap" (the programme's cap and what it has spent are stated, and the budget is the
owner's), RunPod scoped to this workload, A's stale follow-up-runs row dropped, engineering items
named separately.
