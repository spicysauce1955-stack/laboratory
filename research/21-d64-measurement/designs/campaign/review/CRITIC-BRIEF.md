# Critic brief (round 2b): adversarial review of the rebuilt report

The report covers a four-phase GPU benchmark campaign run through the project's experiment runner
(the benchmark: a 2048-bit modular multiplication, then a hash, then a table lookup; a try matches
a key with probability 2^-D). It was just rebuilt because the owner said, verbatim:
"most of the graphs are not clear enough (axis, what is shows, why it matters, ...) and i dont see
cutting conclusions." Your job is to find what still fails that complaint, and anything wrong.
Assume the work has defects; your value is in the defects you find, not in praise.

Root (absolute paths everywhere):
`/home/user/.superset/projects/laboratory/.worktrees/measure/research/21-d64-measurement/designs/campaign/`

## What to read
- `review/STANDARD.md` — the pass bar for figures and conclusions.
- The rendered report: `reports/d00-plain.html` (the neutral design; the ten other designs share
  its content and chart code). Its source: `content/*.md` (00-front has the nine verdicts and the
  decisions open for the owner) and `data/*-figures.json`, `data/*-facts.json`, `data/*.json`.
- Screenshots: render your own with
  `python3 build/check.py --theme d00 --out /tmp/claude-1000/s/351547249423/scratchpad/critic-<you>/`
  (run `python3 build/check.py --help` first for the exact flags) and look at them with the Read
  tool. Look at every figure at 1280 px and at 400 px, light and dark.
- Context only, if you need it: `review/figures-plan.md` (the decisions the editors implemented),
  `review/editor-*-report.md` (what they changed and the library limits they hit), `SPEC.md`.

## Rules
- **Read-only.** Do not edit anything under the campaign directory except your own output file.
  No git, no network, no cloud/lab/provider commands. Never pkill. Do not read
  `research/17-performance-review/` or experiment source code; you need only the report and its data.
- Units are powers of 2 by the owner's rule (tries 2^x, rates 2^x tries/s, $ per 2^40 tries);
  the hash is never named. Do not flag those as defects.
- A finding must be concrete: where (figure id / section id / table id), what is wrong, why it
  matters to the owner, and the exact fix (new wording, new axis, new view, a number to correct
  with its source). "Could be clearer" without a fix is not a finding.
- Rank findings: **Blocker** (wrong number or claim, a figure that misleads or cannot be read, a
  conclusion the evidence does not support), **Major** (fails the standard: unclear axis, missing
  what/why, finding not visible, conclusion hedged or not decisive), **Minor** (polish).
- Check numbers against `data/*-facts.json` before calling one wrong.

## Output
Write your findings to `review/critic-<you>.md` (you are told your name): a one-paragraph verdict
(would the owner still say "not clear" / "no cutting conclusions", and where), then the findings
table ranked Blocker → Minor. Return only: the verdict paragraph and the count per rank.
