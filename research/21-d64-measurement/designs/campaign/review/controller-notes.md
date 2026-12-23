# Controller's own visual pass (d00, editors' final screenshots)

1. **D64-F16 `why` contradicts the text** (Blocker): "the full solve fits the D=64 budget with room to
   spare" — $417 is more than the $399.42 the programme's cap had left (50-d64.md now says so).
   Fix: "Conclusion 1: with 2^16 keys per group the full solve fits a fresh $500 budget even at the
   unlucky end; with 2^12 it costs 16 times as much and fits no budget in view."
2. **"Highlighted / Others (muted)" legend** (Major, library): on single-series charts with `highlight`
   (D64-F5, D64-F16, and any other) the legend shows the words "Highlighted" and "Others (muted)",
   which mean nothing to the reader. Either drop the legend when the highlight is already named
   by a group header / row label, or let the spec name the two states (e.g.
   `highlight_label: "recommended: 2^16 keys per group"`, `muted_label: "2^12 keys per group"`).
3. **D64-F5 callout is cryptic** (Major): "±5% at 95%: inside the price's own −22% to +8%". Say what it
   means: "±5% (95%): smaller than the price uncertainty, −22% to +8%".
4. **Source lines expose internal ids** (Minor, report-wide): "Data: facts d64.all.D52.match_ratio, …",
   "Data: facts proj.*". Under a figure the source should name the measurement in words
   ("D=64 main run, 1,537 matches; D=52 runs pooled"), with ids left to Appendix E.
5. **D64-F16 ring marker** at $417 shows a ringed point with an odd glyph at 1280 px; check it is a
   plain ring.
