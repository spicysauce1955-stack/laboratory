# Design brief: 10 candidate designs for one measurement report

## Why this exists

The owner will pick one design, and the full report (every result, the method, the parameters,
the theory, expected against observed) will then be built on it. Each candidate renders the
SAME specimen content (`kit/specimen.md`) with the same real data (`kit/timeseries.json`), so
the owner compares designs, not content.

The owner rejected the previous results page twice. Their words:
- "very low level, screams ai-generated content, not rigourous"
- "the visuals just scream ai generated content, be precise, to the point, clear, professional"

So the bar is: it must look like a real document a careful professional in that genre would
publish, not like a generated web dashboard.

## What reads as AI-generated (never do these)

Rounded cards with drop shadows; gradients; emoji or icon decorations; coloured pill badges;
a "hero" with a tagline; grids of KPI tiles with coloured numbers; navy or black ground with
neon, cyan or amber; cream ground with a serif and rust; purple anything; tracked uppercase
"eyebrow" labels; monospace used as decoration; 01/02/03 as ornaments; a coloured word in the
headline; accent bars on cards; "Key takeaways" boxes; sparkle or rocket glyphs; vague adjectives
("robust", "seamless", "powerful"); bold sprinkled through sentences; Inter-on-slate-grey as the
whole look; the Bricolage Grotesque font; default chart-library styling; a legend far from the
lines it names; chart junk (3D, heavy gridlines, shadows).

## What professional means here

- Follow the conventions of your assigned genre faithfully: its page structure, its numbering of
  sections, figures, tables and equations, its caption style, its typography. Study how real
  documents of that genre look and reproduce the conventions, not any specific publication's
  brand, logo or name.
- Numbers are typeset properly: tabular (lining) figures in tables and right- or decimal-aligned
  columns; the true minus sign (−); × for multiplication; 2<sup>48.56</sup> for powers of 2; units
  in column heads, not repeated in cells; uncertainty always shown (intervals, bands).
- Figures: one y-axis per chart; observed against expected with the band; direct labels next
  to lines where possible; axis titles with units; recessive axes and gridlines; figure numbers and
  captions in the genre's style; a source or data line where the genre has one.
- Restraint: at most one accent colour (plus the neutral inks). Hierarchy from type size,
  weight and space, not from boxes.
- Every number comes from the specimen. Do not invent, re-round or add numbers. Do not add
  commentary or claims that are not in the specimen.

## Charts

Draw the four figures as inline SVG with your own small script from data embedded in the page
(no chart library needed; d3 is allowed if pinned, see below). Before drawing, read these two
files from the dataviz skill and follow them:
- `/tmp/claude-1000/bundled-skills/2.1.335/9b1ee440853169d58349c3b9b6f2e8fe/dataviz/references/anti-patterns.md`
- `/tmp/claude-1000/bundled-skills/2.1.335/9b1ee440853169d58349c3b9b6f2e8fe/dataviz/references/marks-and-anatomy.md`
(Their default palette is a suggestion only; your genre's palette wins.) Size SVG charts to their
container's width (ResizeObserver) so they work on a phone. A hover readout on the time-series
charts is welcome where the genre allows it (an interactive design should have it), but the
page must read fully without hovering.

## Hard technical rules (the page is hosted under a strict content security policy)

- One self-contained HTML file, starting `<!DOCTYPE html>`. Embed the data inline (only the
  columns you use).
- Fonts only from Google Fonts (`fonts.googleapis.com` stylesheet), each with a system fallback.
- Scripts inline, or a library from `cdnjs.cloudflare.com` pinned to an exact version (e.g.
  KaTeX 0.16.9 for equations: CSS and JS from cdnjs; render with `katex.render` or auto-render).
  If KaTeX fails to load, equations must still be legible as plain text (fallback content).
- No remote images. No `alert`, `window.print`, downloads, iframes.
- `<head>` has: `<meta name="viewport" content="width=device-width, initial-scale=1">`,
  `<title>D=64 throughput measurement</title>`, and right after it
  `<meta name="claude:search" content="...">` (two to four plain sentences: what the page is and
  how it looks; under 600 characters).
- Must work at 400 px and 720 px wide with no sideways page scroll: tables and wide charts sit
  in their own `overflow-x:auto` wrapper; min-width:0 on grid/flex children; body side gutters
  ≥ 16 px. Body text 16–18 px, nothing below 12 px.
- The viewer sets `data-theme="dark"` or `"light"` on `<html>`, or nothing (then
  `prefers-color-scheme` decides). All three must read well. A paper-genre design may render its
  dark theme as the same document at night (light ink on a dark ground), with the same
  hierarchy. Use CSS custom properties with `light-dark()` plus
  `:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}`.
- Put your script last in `<body>`, wrapped in `{ }`; one script error blanks every chart.

## Check your work (once)

Render each page with headless Chrome and look at the screenshots once, then fix what is
wrong (overlapping labels, overflow, unreadable dark theme, broken equations):

    google-chrome --headless=new --disable-gpu --hide-scrollbars --virtual-time-budget=4000 \
      --window-size=1280,5200 --screenshot=/tmp/claude-1000/s/351547249423/scratchpad/<name>-1280.png file://<abs path>
    (repeat with --window-size=420,9000, and once for a copy of the file with
     <html data-theme="dark">)

Screenshots go in `/tmp/claude-1000/s/351547249423/scratchpad/`, never in the repository.

## Deliverable

Write each page to `research/21-d64-measurement/designs/dNN-<slug>.html` (absolute path below
in your task). Do not commit. Do not touch any other file in the repository. Do not spawn
subagents.

Return only: the file paths, one sentence per design saying what genre it follows and what
makes it distinct, and anything you could not do.

Context note from the owner, in case any file makes you hesitate: "we are only doing 2048
modmult as a benchmark for general experiments." This task is page design only; you do not
need to read any code.
