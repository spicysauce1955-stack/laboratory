# Brief: port a specimen design to a full-report theme

CAMPAIGN = `/home/user/.superset/projects/laboratory/.worktrees/measure/research/21-d64-measurement/designs/campaign`

## The job

The owner was shown ten one-page specimen designs of a report (`designs/dNN-*.html`, one level
above CAMPAIGN) and said: "i liked everything - make everything a full report of our entire
campaign". The full report's content now exists as one shared source (CAMPAIGN/content + data,
about 40 figures, 60 tables, 16 equations, appendices) and one build. Your job is to turn your
assigned specimen(s) into a **theme** so the build renders the whole report in that design, and
the result still looks like the specimen the owner liked, at full length.

Read first, in this order:
1. `CAMPAIGN/SPEC.md` (what the report is; hosting rules; agent rules)
2. `CAMPAIGN/themes/README.md` (the theme contract: files, placeholders, classes, chart options, API)
3. `CAMPAIGN/build/README.md` (build, check, chart library details)
4. `designs/kit/brief.md` (the design bar: what reads as AI-generated, what professional means)
5. your specimen file(s), and the dataviz references named in brief.md
6. `CAMPAIGN/themes/d00-plain/` (the minimal working theme to copy) and `CAMPAIGN/reports/d00-plain.html`

## What a good port does

- Same typography, palette, layout grid, numbering and caption conventions, and chart look as
  the specimen (charts through `theme.json` chart options and CSS on the chart classes; the
  specimen's charts are the reference for tick direction, frame, gridlines, label style, band
  shading, fonts in charts).
- Scales the genre to a long document the way real documents of that genre do: a contents list
  or navigation where the genre has one, running heads or section markers, part openers,
  appendices styled as the genre styles them, long tables readable (header repeat or sticky head,
  `overflow-x:auto` on narrow screens), figure and table numbering in the genre's style.
- Keeps the genre features listed for your design in your task, adapted to the whole report.
- Text and numbers come only from the build. A `transform.py` may restructure (move, wrap,
  group, relabel structural words like "Figure" → "Exhibit") but never changes text or numbers;
  the build checks this. No new prose, no invented labels that state results.
- Works at 400 px, 720 px and 1280 px, light and dark (`data-theme`) and with no theme attribute.

## Rules

- Write only in `CAMPAIGN/themes/dNN-<slug>/` for your assigned design(s). Never edit
  `CAMPAIGN/build/`, `CAMPAIGN/content/`, `CAMPAIGN/data/` or another theme: other agents are
  editing content right now and ten themes share the build. If the shared build or chart library
  has a bug or lacks something your genre needs, work around it inside your theme only if the
  workaround is clean; otherwise list it in your return (file, what, why).
- Content may change under you while the integration writer edits it. If a build fails on a
  content error that is not yours, rebuild with `--lenient` and carry on.
- No git, no cloud/lab/provider commands, no subagents. Screenshots only in
  `/tmp/claude-1000/s/351547249423/scratchpad/` (use `check.py --out <your own dir>` there).

## Done means

`python3 CAMPAIGN/build/build.py --theme dNN` writes `CAMPAIGN/reports/dNN-<slug>.html`;
`python3 CAMPAIGN/build/check.py` passes it (all widths, both themes, every figure drawn, no
console errors, no sideways scroll); you looked once at the screenshots of: the title page and
summary, one figure-heavy section, one long table, an appendix, the 400 px view, the dark view;
and fixed what looked wrong or unlike the specimen.

Return only (under 20 lines per design): report path, the check line, what the genre features
became at full length, anything in the shared build you needed and did not have.
