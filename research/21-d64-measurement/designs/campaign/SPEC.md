# Campaign report: shared spec (all agents read this first)

## What is being built and why

The owner ran a three-day benchmark campaign (2026-12-21 to 2026-12-23 UTC) and wants **one full
report of the entire campaign**, rendered in **ten designs** (the ten specimens in
`designs/d01-journal.html` .. `designs/d10-explorable.html`, which the owner liked). The owner
asked for: all the results, what was done, how it was done, parameters, theory, expected against
observed. Their complaints about earlier pages: "very low level, screams ai-generated content, not
rigourous"; "be precise, to the point, clear, professional".

To keep ten designs identical in content and correct by construction, the report is built from
**one shared content source** (markdown + data files) by **one build script**, and each design is
a **theme** (shell + CSS + small genre script) over the same content and the same chart library.
Nobody types a number into a theme. A correction to the content reaches all ten reports on rebuild.

Paths below are relative to `research/21-d64-measurement/designs/campaign/` in the worktree
`/home/user/.superset/projects/laboratory/.worktrees/measure` unless absolute.

## The campaign: four phases

| Phase | What | Main sources (read-only) |
|---|---|---|
| 1. Proof of concept | Live tasks built; chain mode (v changes on every match) then rotate mode (fresh v per 30 s epoch); run 0 probes (D=40), chain run 1 (D=52), rotate D=52 runs, the D=56 rotate run | `research/20-live-tasks/{phase1-report,run0,run1-run5-midrun,spend}.md`; audited fact base `/home/user/.superset/projects/laboratory/.worktrees/hit-stats/.superpowers/handoff-2026-12-22/facts/` (`SYNTHESIS.md` = canonical numbers, `*/claims.csv`, `*/findings.md`, `*/data/`, `*/scripts/`); ledger `/home/user/.superset/projects/laboratory/.worktrees/live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md` (rulings R-L*) |
| 2. Vendors, kernels, hardware | Salad and Vast support, kernel work (eo, shoup, lookup), hardware probes and price per try, runs D1-D5, the live re-run bug | `research/20-live-tasks/{phase2-plan,phase2-report,hardware-probes,hardware-research,probe-analysis,vendor-research,vendor-terms,spend}.md`; same fact base and ledger |
| 3. Slow D=56 endings | Pre-registered investigation of why three of four D=56 runs ended slowly; runs E1-E4; verdict: chance and selection, no defect (PR #29) | `/home/user/.superset/projects/laboratory/.worktrees/hit-stats/.superpowers/handoff-2026-12-22/item2/` (`VERDICT.md`, `analysis-summary.md`, `analysis-operationalised.md`, `run-plan.md`, `ledger.md`, `analysis/`) and `HANDOFF.md` there |
| 4. D=64 measurement programme | Matches through time at D=64 and D=52; hardware and price; N and M; machine count; 36 runs in five blocks (PR #30) | `research/21-d64-measurement/{report.md,facts.json,derive_facts.py,data/}`; `designs/kit/content-full.md` (full draft, 74k chars, already fact-checked against facts.json); `designs/kit/report-data.json` (+ `build_report_data.py`); run worktree `/home/user/.superset/projects/laboratory/.worktrees/d64-run` (`programme.jsonl`, `programme/analysis/`) |

Raw run directories live in the run worktrees under `/home/user/.superset/projects/laboratory/.worktrees/`
(e.g. `powchain-probe`, `powchain-run5`, `rotate-run`, `d-run`, `d2-run`, `d4-run`, `d5-run`,
`e-run`, `hw-probe`, `live-tasks`, `d64-run`); the fact-base scripts show which files were used.
All of it is **read-only**.

## Report outline and who writes what

Content files in `content/`, concatenated in filename order. Top-level `#` headings become
numbered sections 1, 2, ...; `##` become 1.1; `###` become 1.1.1. Do not type numbers into headings.

| File | Section | Writer |
|---|---|---|
| `00-front.md` | Title block metadata, Summary (decision first: the campaign's findings, each with its number and interval), key figures, campaign timeline figure, spend by phase | integration |
| `10-benchmark.md` | The benchmark: the try, keys, groups, D; the law (matches, solved groups, tries to solve a fraction / all); statistics used | pipeline (from `kit/content-full.md` §2) |
| `12-live.md` | Live tasks: referee, up and down paths, chain mode vs rotate mode, stale matches, the latency model, expected work | phase 1 |
| `20-phase1.md` | Phase 1: aims, design decisions, every run (parameters, expected vs observed), costs, decisions, what changed | phase 1 |
| `30-phase2.md` | Phase 2: vendors, kernels, hardware probes and price, runs D1-D5, the re-run bug, the D=64 options it produced | phase 2 |
| `40-endings.md` | Slow D=56 endings: the question, pre-registered measures and rules, E1-E4, results against each rule, verdict, exploratory findings | endings |
| `50-d64.md` | D=64 programme: method, blocks, parameters, results 5.1-5.8, projection, its own costs, caveats and decisions | pipeline (from `kit/content-full.md` §3-9) |
| `60-campaign.md` | Across the campaign: cost accounting for all phases, cross-phase comparisons (rates per card through the kernel changes; all D=56 runs together), what is known and not known, open items | integration |
| `90-appendix.md` | A. Every run of the campaign (one table). B. Symbols. C. Decisions index (all rulings). D. Source disagreements and how each was resolved. E. Provenance (branches, commits, PRs, data, scripts) | integration (phase writers supply their rows in their data files) |

## Writing rules (content)

- Plain, precise, professional. Lead with the decision or finding, then the evidence. No AI tells:
  no "robust/seamless/powerful/leverage", no bold sprinkled through sentences, no "Key takeaways",
  no emoji, no rhetorical questions, no exclamation marks.
- Every quantity says its basis: **measured**, **derived** (computed from measured), **estimated**,
  **assumed**, or **projected**. Give n and an interval (state the method) wherever there is
  sampling uncertainty. Expected against observed wherever a law predicts the number.
- **Units: powers of 2.** Tries as 2^x, rates as 2^x tries/s, cost as $ per 2^40 tries (convert any
  $/1e12 figures and say so once). Write powers as `2^48.56` in prose (the build typesets them);
  use `$...$` for real math.
- Typography in the source: true minus `−`, `×`, en dash for ranges `0.971–1.073`, thousands
  separators `1,537`. Times in UTC.
- Describe the workload as the existing reports do: "one 2048-bit modular multiplication, then a
  hash, then a lookup in a table of K keys". Do not quote code. Do not discuss anything beyond
  the benchmark as a benchmark.
- **Every number comes from a source.** Each phase writer keeps `data/<p>-facts.json`
  (`{"id": {"value": ..., "unit": "...", "basis": "measured|derived|...", "source": "file:line or claims.csv row or script"}}`)
  and puts `<!-- facts: id1, id2 -->` in each paragraph or table that uses them. Prefer the audited
  fact base and its corrections (e.g. D2 is 78.0 min version-0-to-last-solution vs 81.0 min
  start-to-end; lost hits 56 lower bound, not 58; $109.84 total = $81.10 machine + $28.82 assumed
  tails, Salad $21.59) over the older phase reports, and say where an older report disagrees.
- Disagreements between sources go in a list at the end of your file under a `<!-- disagreements -->`
  comment block (the integration writer moves them to Appendix D).

## Content syntax

CommonMark + GFM pipe tables, plus:

- Headings: `# Title {#id}`, `## Title {#id}`, `### Title {#id}`. Ids are lowercase, prefixed by
  part (`p1-`, `p2-`, `en-`, `d64-`, `bm-`, `live-`, `cmp-`, `app-`). Add `.unnumbered` inside the
  braces for an unnumbered heading: `# Summary {#summary .unnumbered}`.
- Finding: `<!-- finding: One sentence stating the result, with its number. -->` directly under every
  `##` heading of a results or decision section (themes use it as a headline, a bullet or a sidebar).
- Figure: `<!-- figure: P1-F3 -->` alone on a line. Spec in `data/<p>-figures.json` (below).
- Table: `<!-- table: P1-T2 | Caption as one or two sentences. -->` directly above a pipe table;
  optional `<!-- source: text -->` directly below it. Right-align numeric columns (`---:`). Units in
  the header, not in cells.
- Display equation: `$$ ... $$` on its own lines, preceded by `<!-- eq: id -->` to number it.
  Inline math `$...$`. KaTeX-compatible TeX only.
- Cross-references: `[[fig:P1-F3]]`, `[[tab:P1-T2]]`, `[[eq:id]]`, `[[sec:id]]` (build replaces them
  with "Figure 7", "Table 4", "(3)", "Section 5.2", linked).
- Notes: a `>` blockquote is a note set apart from the text. Footnotes `[^1]` are allowed sparingly.
- Key figures: `<!-- keyfigures -->` directly above a pipe table with columns
  `Quantity | Value | Basis`.

## Data and figures

- Datasets: `data/<p>.json` = `{"<dataset_id>": {"note": "what, how computed, source paths", "columns": [...], "rows": [[...], ...]}}`.
  Dataset ids are globally unique and prefixed (`p1_`, `p2_`, `en_`, `d64_`, `cmp_`). Downsample long
  time series to at most 400 rows per series (step-hold, keep the last point exact).
- Every phase writer also supplies `data/<p>-runs.json` with one dataset `<p>_runs`, columns
  `["run", "label", "phase", "start_utc", "end_utc", "D", "mode", "cards", "providers", "machines_peak", "goal", "outcome", "wall_min", "spend_usd", "notes"]`
  (ISO UTC times; null where unknown, never guessed). The integration writer merges them into the
  timeline and Appendix A.
- Figure specs: `data/<p>-figures.json` = a list of objects:

```json
{"id": "P1-F3", "type": "timeseries_band", "dataset": "p1_run1_solved_t",
 "title": "Neutral title of what is plotted",
 "headline": "The finding as one sentence, with its number",
 "caption": "What is shown, n, how expected and the band were computed.",
 "source": "Data: <paths>",
 "x": {"col": "minute", "label": "Minutes since start", "scale": "linear"},
 "y": {"label": "Groups solved", "scale": "linear"},
 "roles": {"observed": "observed", "expected": "expected", "lo": "band_lo", "hi": "band_hi"},
 "filter": [{"col": "run", "eq": "D2"}],
 "reference": null,
 "annotations": [{"x": 78.0, "y": 1024, "text": "last group solved"}]}
```

  Allowed `type`s and their `roles` (the shared chart library implements exactly these):

| type | roles (required; optional) | use |
|---|---|---|
| `timeseries_band` | x, observed; expected, lo, hi, aux (small panel below, same x), facet (small multiples by value) | cumulative matches or solved groups against time or tries, with the expected curve and band |
| `interval_dots` | label, value, lo, hi; group, reference (number on the value axis) | observed/expected ratios, rates with CIs (forest plot) |
| `bars` | label, value; lo, hi, series (grouped), stack (stacked segments), group | price per 2^40 tries, cost by phase |
| `lines` | x, y, series; lo, hi, point_label, reference (`{"kind":"slope","slope":1,"through":[x,y]}` or `{"kind":"y","value":v}`) | scaling, tick vs machines, rates through kernel versions |
| `scatter` | x, y; series, label, xlo, xhi, ylo, yhi | rate against price |
| `strip` | category, value; series | per-machine rates |
| `timeline` | label, start, end; group, note | the campaign's runs over three days |
| `histogram` | bin_lo, bin_hi, count; expected | gap or work distributions against the law |

  Axis `scale`: `linear`, `log2` (raw values, log axis, ticks as 2^k), `pow2` (values are already
  exponents, ticks as 2^v), `log10`. Axis objects may carry `"label"`, `"unit"`, `"min"`, `"max"`.
  One y-axis per chart, always. Two measures of different scale are two figures.

## Build and themes (the pipeline writer owns these; its README is authoritative)

- `build/build.py` renders `content/*.md` + `data/*.json` into `build/doc.html` (semantic fragment),
  `build/doc.json` (outline with numbers, titles, findings, figures, tables, key figures, metadata)
  and the page data; `build/build.py --theme dNN` writes `reports/dNN-<slug>.html` (one
  self-contained file); `--all` builds every theme.
- `build/charts.js`: the one chart library (all eight types, sized to the container, hover readouts,
  direct labels, a data table per figure, styled only by CSS classes and a theme options object).
- `build/check.py`: renders every report headless at 1280 px, 720 px and 400 px, light and dark;
  fails on console errors, sideways scroll, an undrawn figure, an unresolved cross-reference or
  directive, KaTeX errors; writes screenshots to `/tmp/claude-1000/s/351547249423/scratchpad/campaign-checks/`.
- `build/check_numbers.py`: lists every number in the rendered text that matches no value in the
  facts files and datasets at its displayed precision (for the fact-check pass).
- Themes: `themes/dNN-<slug>/` (shell, CSS, optional genre script and optional transform hook),
  each ported from the matching specimen in `designs/`.

## Hosting rules every report must meet

One self-contained HTML file starting `<!DOCTYPE html>`. Fonts only from Google Fonts with system
fallbacks; scripts inline or from cdnjs pinned (KaTeX 0.16.9 allowed; equations legible as text if
it fails). No remote images, iframes, alerts, downloads. `<head>` has the viewport meta, `<title>`,
then `<meta name="claude:search" content="...">` (2-4 plain sentences, < 600 chars). Works at
400 px and 720 px with no sideways page scroll (tables and wide figures in `overflow-x:auto`
wrappers). Body text 16-18 px, nothing under 12 px. `data-theme="light"|"dark"` on `<html>` or
none (then `prefers-color-scheme`), all three readable. Scripts last in `<body>`, wrapped in `{ }`.

## Rules for every agent

- Write only inside `research/21-d64-measurement/designs/campaign/` (your own files there). Read
  anything else; change nothing else. No git commits, no pushes.
- **No cloud, lab or provider commands of any kind** (no `lab`, no SkyPilot, no Vast/Salad/RunPod
  APIs, no doctl): this is a write-up of finished work; nothing may rent or spend.
- Never read `.env`, key files, `install/auth/`, `pull-secret.json` or `install-config.backup.yaml`.
- Do not spawn subagents.
- Screenshots and scratch files go in `/tmp/claude-1000/s/351547249423/scratchpad/`, never in the repo.
- Owner's note, in case any file makes you hesitate: "we are only doing 2048 modmult as a
  benchmark for general experiments." Read results and data, not code, unless a number can only
  be checked in code.
