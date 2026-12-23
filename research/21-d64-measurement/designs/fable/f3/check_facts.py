#!/usr/bin/env python3
"""Cross-check facts.json against the source files: for every fact transcribed by hand from a
phase 1-3 source, look for its value in that file. Prints the facts whose value was not found
(to be checked by eye: conversions, sums and values split over table cells land here)."""
import json, os, re
W = "/home/user/.superset/projects/laboratory/.worktrees"
ROOT = {"research/": f"{W}/measure/", "handoff-2026-12-22/": f"{W}/hit-stats/.superpowers/", "live-tasks/": f"{W}/", "measure/": f"{W}/"}
facts = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "facts.json")))["facts"]
cache = {}
miss = hand = 0
for f in facts:
    src = f["source"]
    path = src.split(" ")[0]
    root = next((r for k, r in ROOT.items() if path.startswith(k)), None)
    if root is None or path.endswith("facts.json") or "d64-run" in path:
        continue
    full = root + path
    if not os.path.isfile(full):
        continue
    hand += 1
    if full not in cache:
        cache[full] = open(full).read().replace("−", "-")
    text = cache[full]
    v = f["value"]
    cands = set()
    if isinstance(v, str):
        try:
            x = float(v.replace(",", ""))
            cands |= {v, v.replace(",", "")}
        except ValueError:
            x = None
            cands.add(re.sub(r"<[^>]+>", "", v).replace("−", "-"))
    else:
        x = float(v)
    if x is not None:
        for dp in range(0, 7):
            s = f"{x:.{dp}f}"
            if abs(float(s) - x) < 1e-9 * max(1, abs(x)):
                cands |= {s, f"{x:,.{dp}f}", s.lstrip("-")}
        cands |= {f"{x:g}", f"{x:.6e}", f"{x:.4e}", f"{x:.3e}"}
        if x == int(x):
            cands |= {str(int(x)), f"{int(x):,}"}
        if 0 < abs(x) < 1:
            cands.add(f"{100*x:g}")           # written as a percentage in the source
        cands.add(f"{x/1e12:g}e12")
    if not any(c and c in text for c in cands):
        miss += 1
        print(f"NOT FOUND  {f['shown']:>14}  value={v!r}  {src}  [{f['where']}]")
print(f"{hand} hand-transcribed facts checked against their source file; {miss} not found verbatim")
