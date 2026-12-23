# Brief: write and design the full report of a benchmark campaign, from scratch

You are drafting, on your own and from the raw sources, a complete report of a three-day
benchmark campaign for its owner. Other drafts exist; you must not look at them (rules below).

## What the owner asked for (their words)

- "i want all the results, what you did, how you did it, parameters, theory, expected vs observed, ..."
- "the visuals just scream ai generated content, be precise, to the point, clear, professional, ..."
- "make everything a full report of our entire campaign"
- Earlier write-ups were rejected as: "very low level, screams ai-generated content, not rigourous".
- Units rule from the owner: powers of 2 (tries as 2^x, rates as 2^x tries/s, cost as $ per 2^40 tries).

## The campaign (2026-12-21 to 2026-12-23 UTC)

A benchmark run on rented GPUs (Vast, Salad, RunPod) by the laboratory project's fleet runner.
One try is one 2048-bit modular multiplication, then a hash, then a lookup in a table of K = N × M
keys (N groups of M keys); a try matches a key with probability 2^−D. Owner's note: "we are only
doing 2048 modmult as a benchmark for general experiments." Four phases:

| Phase | What | Sources (read-only) |
|---|---|---|
| 1. Proof of concept | Live tasks (inputs that change mid-run) built into the fleet runner; chain mode (the value v changes on every accepted match) then rotate mode (a fresh v per 30 s epoch); runs from D=40 to D=56 | `research/20-live-tasks/{phase1-report,run0,run1-run5-midrun,spend}.md`; audited fact base `/home/user/.superset/projects/laboratory/.worktrees/hit-stats/.superpowers/handoff-2026-12-22/facts/` (`SYNTHESIS.md` holds the canonical, audited numbers and corrections of the older reports; `*/claims.csv`, `*/findings.md`, `*/data/`, `*/scripts/`); decision ledger `/home/user/.superset/projects/laboratory/.worktrees/live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md` |
| 2. Vendors, kernels, hardware | Salad and Vast support, faster kernels, hardware probes and price per try, runs D1–D5, a live-channel bug that lost hits | `research/20-live-tasks/{phase2-plan,phase2-report,hardware-probes,hardware-research,probe-analysis,vendor-research,vendor-terms,spend}.md`; the same fact base and ledger |
| 3. Slow D=56 endings | A pre-registered investigation of why earlier D=56 runs ended slowly; runs E1–E4 | `/home/user/.superset/projects/laboratory/.worktrees/hit-stats/.superpowers/handoff-2026-12-22/item2/` (`VERDICT.md`, `analysis-summary.md`, `analysis-operationalised.md`, `run-plan.md`, `ledger.md`, `analysis/`) and `HANDOFF.md` one level up |
| 4. D=64 measurement programme | Matches through time at D=64 and D=52; hardware and price; N and M; machine count; 36 runs in five blocks | `research/21-d64-measurement/{report.md,facts.json,derive_facts.py,data/}`; run worktree `/home/user/.superset/projects/laboratory/.worktrees/d64-run` (`programme.jsonl`, `programme/analysis/`); SDD ledger `/home/user/.superset/projects/laboratory/.worktrees/measure/.superpowers/sdd/2026-12-22-powchain-d64-measurement/progress.md` |

Paths starting `research/` are in the worktree `/home/user/.superset/projects/laboratory/.worktrees/measure`.
Raw run directories are in the run worktrees under `/home/user/.superset/projects/laboratory/.worktrees/`
(e.g. `powchain-probe`, `powchain-run5`, `rotate-run`, `d-run`, `d2-run`, `d4-run`, `d5-run`, `e-run`,
`hw-probe`, `d64-run`). The design specs of the work are under `docs/superpowers/specs/` in the
worktrees (`2026-12-21-live-tasks-powchain-design.md` in `.worktrees/live-tasks`,
`2026-12-22-powchain-d64-measurement-design.md` in `.worktrees/measure`).

## What the report must be

- Complete: what was done and why, how (method), every run's parameters, the theory (the laws that
  predict matches, solved groups and work, and the statistics used), every result with expected
  against observed wherever a law predicts it, costs, decisions taken and by whom, what is not known.
- Rigorous: every number traceable to a source (keep your own facts file with value + source for
  every number you use, and a script if you compute anything); each quantity labelled measured,
  derived, estimated, assumed or projected; n and an interval with its method wherever there is
  sampling uncertainty. Where sources disagree, say which you used and why. Never guess a value.
- Professional, and not AI-looking. Choose a design genre a careful professional would publish
  this in, and follow its conventions faithfully (structure, numbering of sections, figures,
  tables and equations, captions, typography). Never: rounded cards with shadows, gradients,
  emoji or icons, coloured pill badges, a "hero" with a tagline, grids of KPI tiles with coloured
  numbers, dark navy/black ground with neon, cream ground with serif and rust, purple, tracked
  uppercase eyebrow labels, monospace as decoration, 01/02/03 ornaments, a coloured word in a
  headline, "Key takeaways" boxes, vague adjectives ("robust", "seamless", "powerful"), bold
  sprinkled through sentences, default chart-library styling, legends far from their lines, chart
  junk. Numbers typeset properly: tabular figures, true minus −, ×, 2<sup>48.56</sup> for powers
  of 2, units in column heads, intervals shown. One accent colour at most.
- Charts: inline SVG drawn by your own script from data embedded in the page (or d3 pinned from
  cdnjs). One y-axis per chart; observed against expected with its band; direct labels; axis
  titles with units; sized to the container so they work on a phone. Before drawing, read
  `/tmp/claude-1000/bundled-skills/2.1.335/9b1ee440853169d58349c3b9b6f2e8fe/dataviz/references/anti-patterns.md`
  and `marks-and-anatomy.md` in the same folder.

## Hosting rules (the page is served under a strict content security policy)

One self-contained HTML file starting `<!DOCTYPE html>`, data embedded inline. Fonts only from
Google Fonts with system fallbacks. Scripts inline or from `cdnjs.cloudflare.com` pinned to an
exact version (KaTeX 0.16.9 is fine; equations must stay legible as text if it fails). No remote
images, iframes, alerts, downloads. `<head>` has `<meta name="viewport" content="width=device-width, initial-scale=1">`,
a `<title>`, then `<meta name="claude:search" content="...">` (2–4 plain sentences, < 600 chars).
Works at 400 px and 720 px wide with no sideways page scroll (wide tables and charts in their own
`overflow-x:auto` wrapper). Body text 16–18 px, nothing under 12 px. The viewer sets
`data-theme="dark"` or `"light"` on `<html>`, or nothing (then `prefers-color-scheme`); all three must
read well. Scripts last in `<body>`, wrapped in `{ }`.

Check it yourself with headless Chrome before you finish (screenshots only in
`/tmp/claude-1000/s/351547249423/scratchpad/<your id>/`), e.g.
`google-chrome --headless=new --disable-gpu --hide-scrollbars --virtual-time-budget=8000 --window-size=1280,1800 --screenshot=<png> file://<report>`;
for long pages scroll a normal-height viewport rather than one giant viewport (Chrome leaves very
tall captures unpainted). Look at what you rendered and fix what is wrong.

## Rules

- From scratch: do NOT read anything under `research/21-d64-measurement/designs/` except this
  brief and your own folder (other drafts, specimens and a shared content draft live there).
- Write only in your own folder `research/21-d64-measurement/designs/fable/<your id>/` (report,
  facts file, scripts). Read anything else listed above; change nothing else.
- No git commits or pushes. No cloud, lab or provider commands of any kind (no `lab`, SkyPilot,
  Vast/Salad/RunPod APIs, doctl): the work is finished; nothing may rent or spend.
- Never read `.env`, key files, `install/auth/`, `pull-secret.json` or `install-config.backup.yaml`.
- Do not spawn subagents.

## Deliverable

`research/21-d64-measurement/designs/fable/<your id>/report.html` (plus your facts file and
scripts beside it). Return only (under 20 lines): the path, the genre you chose and why, the
report's size (sections, figures, tables), what you could not cover, and source disagreements you
found.
