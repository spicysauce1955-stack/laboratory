# Fix round (2c): the controller's rulings

Three critics reviewed the rebuilt report:
- `review/critic-fable-figures.md` (figures),
- `review/critic-fable-conclusions.md` (argument),
- `review/critic-opus-rigor.md` (numbers, bases, vocabulary),
plus `review/controller-notes.md`. **Every Blocker and Major in those files is accepted** unless a
ruling below says otherwise; Minors are accepted where the fix is in your files and cheap. Where
two critics propose different wording for one place, the rulings below decide; otherwise use the
critic's text, checked against the facts. Same rules as `review/EDITOR-BRIEF.md` (generators not
JSON, every printed number a fact, file ownership, no build/ or themes/ edits, checks before
reporting). Chart-library items (dark-mode muted marks, the "Highlighted / Others (muted)" legend,
minimum ticks and explicit tick lists, callout fallback at 400 px, long group headers, the contents
list on the first screen) are being fixed in `build/` by the theme fixer now — do not work around
them in specs unless the critic's fix is a better view anyway. Explicit tick lists will be
available as `ticks: [..]` on linear and log axes (check `build/README.md` before using it).

## Rulings (binding on all three editors, so the parts agree)

**R1. Campaign spend.** Plan §2 stands: the campaign's spend is `cmp.cost.runs` $274.44 (the 117
runs). The watcher droplets are named once where totals are given ("$274.56 with the first
watcher droplet") and nowhere else. Phase 1: $42.46 (its runs), $42.58 only with the droplet named.

**R2. Statement 3 (the law and the hedge) is split by strength.** *Established:* the current code
loses no matches (detection 1.016, mask 0 of 24,442, delivery 0 of 4,147). *Likely:* the law's
mean work plans a run (four fresh runs 0.77–1.06 ×). *Open:* the law's spread — 3 of the 8 D=56
runs ended above its 95th percentile, and on the current code the E1–E4 endings ran faster than
the law (P = 8.1 × 10^−4, found after the fact, not examined). So: plan at the law's mean, drop
phase 2's 1.44 × hedge (name its basis: tries searched, the mean of the four earlier runs), and do
not use the law's upper percentiles as a ceiling — give a purchase a hard budget stop instead.
Remove 1.34 × / 1.59 × as budget guidance from the first page.

**R3. The D=64 budget (statement 1, D64-F16, d64-projection, CON-T1, key figures).** Lead with
**$295** (the law's mean work, machine time + one assumed tail); **$417** at the unlucky 97.5% end
of completion time; $192 is search time only and must be labelled as a floor no run reaches, never
printed as the low end of a range with $295. Say what $417 leaves out: the price's own interval and
a longer Salad tail (new facts below). Time: 6.3 h (4.7–8.9) with 135 cards searching; longer at
the ~115 the main run held. The $399.42 left of the programme's cap is below $417: a solve needs a
fresh cap with a hard stop at it.

**R4. Recommendation on the go-ahead.** The report recommends: no finding in this report needs
the solve; buy it only if the solved instance is itself wanted; if bought, N = 2^10, M = 2^16,
RTX 5080, Salad first, a fresh $500 cap with a hard stop. State it as the report's
recommendation; the decision stays the owner's.

**R5. M = 2^12 against 2^16.** "16 times" is the ratio of **tries**. Dollar comparisons must say
on which prices: phase 4 prices both at the main run's measured unit prices; phase 2's long-run
model priced the 2^12 table at $1,965–2,223 with one assumed tail. Editor C writes one
reconciliation paragraph in `d64-projection` (what each model assumes: machine lives ~90 min with
dead launches vs. long-lived machines) and Editor B points to it from `p2-d64`; Editor A's
statement 1 uses "16 times the tries" and gives both prices with their bases only if it can do so
in one clause, otherwise just the tries ratio and $295/$417.

**R6. Salad against Vast (statement 4, D64-F14, P2-F4).** *Established* while searching: Vast
1.89 × Salad (1.76–2.02). *Open* once tails are paid: 1.30 × at one assumed tail, level at twice
the Salad tail ($0.170 vs $0.172 per 2^40 tries). Rule: fill Salad first, rent Vast to shorten a
run; revisit when the bills are read. P2-F4's lead annotations must match the dots drawn; the
renewal-model projections (20.5% / 12% / 3%) belong to P2-T13 and its text, labelled as a
multi-day-run model.

**R7. Statement 6 (card choice).** Fill Salad's slots with RTX 5080s: the quota is counted in
machines and at the solve's table an RTX 5080 does more per slot. The RTX 3090's drop at 2^26 is
0.81 (0.75–1.07) on three machines and its interval includes no change: never write "10–20%" as if
it were an interval.

**R8. Statement 7 (fleet size).** Linear to 115 machines (slope 0.979, 0.948–1.010); the loop
limited nothing measured; drop "about 150" (no criterion behind it). Before a fleet larger than
the solve's 135, run one short rung at the target size. D64-F10's callout must use the same
per-machine basis as the text (0.91 against the one-machine run, or relabel what 0.95 is).

**R9. Decisions table (CON-T1) gains two rows:** which table size counts as the D=64 solve (a
three-machine probe of K = 2^28 is the cheapest open purchase), and reading Vast's and RunPod's
bills with Salad's. Every row has a recommendation and the cost or time that decides it.

**R10. First screen.** Under "Conclusions and recommendations", the first paragraph is "What to do
next" (critic-fable-conclusions M1, adjusted to R1/R3/R4), before any definition.

**R11. Vocabulary everywhere, not only in figures:** tables, headers and prose use the plan §1
glossary — "while searching" (not in-task), "machine time", "machine time + one assumed tail" (not
"accounted"/"all rented + tail" except where the lab's accounting is literally meant: "the lab's
accounting"), "the law's mean work" (E[W] only in equations and symbol tables), "the D=64 main
run" (block 5 only as its key, on first use and in run tables). Fix the appendix sentence that
claims the rename was made everywhere so that it is true.

## New facts (ids fixed here so parts agree)

Editor C adds these to `build_d64.py` **first**, before anything else, and tells nobody — the
others just cite them (if a cited id is missing when you build, wait a few minutes and rebuild):
- `d64.proj.M2p16.usd_rented_tail_2x` — the all-groups cost at M = 2^16 with twice the assumed
  Salad tail (unit `d64.b5.all.usd_per_2p40_all_rented_tail_k2` × the same tries), with `ci_lo`/
  `ci_hi` from the same completion-time spread as `d64.proj.M2p16.usd_rented_tail`.
- `d64.proj.M2p16.usd_99pct`, `d64.proj.M2p16.usd_90pct` — cost to solve 99% / 90% of groups,
  machine time + one assumed tail.
- `d64.proj.M2p16.wall_hours_115` — wall time with 115 machines searching.
- `d64.proj.M2p16.wall_hours_salad_lo`, `..._hi` — Salad-only wall time on 50 / 45 replicas
  (`d64.proj.M2p16.card_hours` ÷ replicas, quota from `p2.d64.quota_left_lo/hi`).
- `d64.scale.per_machine_vs_one.n115` (and n62, n94 if useful) — speed per machine at 115 against
  the one-machine run, the basis R8 asks for.
Editor A may add `cmp.d56.w_over_ew_sd` and a dispersion test in `build_cmp.py` if R2's wording
needs a number for the spread; otherwise state the count (3 of 8 above the 95th percentile).
