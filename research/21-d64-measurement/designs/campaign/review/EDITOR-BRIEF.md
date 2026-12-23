# Editor brief (round 2): implement the figures plan

You are one of three editors (A, B, C) rebuilding the figures of the powchain campaign report so that
every figure is clear and every part ends in a sharp conclusion. The owner's complaint, verbatim:
"most of the graphs are not clear enough (axis, what is shows, why it matters, ...) and i dont see
cutting conclusions."

All paths are relative to
`/home/user/.superset/projects/laboratory/.worktrees/measure/research/21-d64-measurement/designs/campaign/`.
Use absolute paths in every command.

## Read first, in this order
1. `review/figures-plan.md` — **the binding decisions.** Sections 0–3 (field mapping, glossary,
   one basis per quantity, colour roles) apply to you whatever your part; then your own figures in
   section 5, your tables in section 6, your references in section 7, your files in section 8.
   Do not re-decide anything the plan decides. If the plan is impossible on a point (a fact it
   cites does not exist, a field the library lacks), make the smallest faithful change and list it
   in your report under "Deviations".
2. `review/STANDARD.md` — the pass bar every figure is judged against afterwards.
3. `build/README.md` — the spec fields (`headline`, `title`, `reads`, `why`, `caption`, `x`/`y`
   with `label`/`unit`/`scale`/`ticks`/`note`, `reference` objects, `zones`, `callouts`,
   `highlight`, `colors`, `roles.group`, `collapse`) and the content directive syntax.
4. `SPEC.md` — the content syntax and writing rules (plain language, powers of 2, label
   measured / derived / estimated / assumed, n and intervals).
5. Your builder(s) in `data/` and your content file(s) in `content/`.

## Rules
- **Generators, never JSON.** Change figure specs, datasets and facts by editing
  `data/build_<p>.py` and re-running it. Never hand-edit `data/*.json`.
  `build_en.py` needs numpy/scipy: run it with
  `/home/user/.superset/projects/laboratory/.worktrees/measure/.venv/bin/python -I data/build_en.py`
  (from the campaign directory, or with absolute paths). The others run with `python3`.
- **Every number drawn as text must be a fact** (headline, reads, why, axis titles and notes,
  reference/zone labels, callouts). If a label needs a value with no fact, add the fact in your
  builder, computed from the same source data — never type a number by hand. Prose numbers must
  also pass `check_numbers.py`.
- **Do not remove or rename existing fact ids** — other parts and the conclusions cite them. Add
  new ones freely. If an existing value is wrong, correct it and record the change (see below).
- **Units:** powers of 2 — tries as 2^x, rates as 2^x tries/s, money as $ per 2^40 tries. Never
  name the hash function; say "a hash".
- **Words:** plain, short, precise. No hype, no "notably", no "crucially", no rhetorical
  questions, no em-dash chains. A figure's `headline` is the finding with its number (≤ 15 words);
  `reads` says what is drawn in one sentence; `why` names the conclusion (C1–C9) it serves in
  plain words, in one sentence.
- **Conclusions:** each part already ends with a "Conclusion" paragraph. Keep it consistent with
  your rebuilt figures; sharpen it if a figure's new message changes it; add no number that is not
  a fact.
- **Changed numbers:** only editor A edits `content/90-appendix.md`. Editors B and C write every
  changed or corrected number (old → new, why, where) to `review/appendixD-<B|C>.md`; the
  controller merges them into Appendix D afterwards.
- **Files you own are listed in figures-plan.md section 8. Touch nothing else.** In particular,
  never edit `build/` or `themes/` — another agent is finishing the chart library and theme
  work there right now. If a build error comes from the library (not from your spec), wait a
  minute and retry; if it persists, record it in your report and work around it in your spec
  only if the workaround is faithful to the plan.
- **No cloud, lab, provider or network commands.** Read only inside this repository. Do not read
  `research/17-performance-review/` or `docs/superpowers/specs/2026-12-17-performance-research-design.md`.
  You do not need any experiment source code; the builders already read the results files.
- Do not commit. Do not run `ruff format`. Never `pkill`.

## Checks (all must be clean before you report)
- Re-run your builder(s); then `python3 build/build.py --theme d00` (strict: 0 errors,
  0 warnings). Other editors build at the same time and write the same output file, so if a
  result looks garbled, re-run it.
- `python3 build/check_numbers.py` — report the unmatched count; 0 in your part.
- Render your figures and look at them: `python3 build/check.py --help` shows how to check one
  theme into a scratch directory. Use `--out /tmp/claude-1000/s/351547249423/scratchpad/editor-<A|B|C>/`.
  Look at every one of your figures at 1280 px and at 400 px, light and dark. A figure whose
  marks carrying the finding do not stand out, or whose labels collide, is not done.

## Report
Write a full report to `review/editor-<A|B|C>-report.md`: per figure, what changed (headline,
reads, why, axes, references/zones/callouts/highlight, data view); new tables; facts added;
references removed; deviations from the plan and why; check results with counts. Return to the
controller only: status (DONE / DONE_WITH_CONCERNS / BLOCKED), the check counts, and the
deviations in one line each.
