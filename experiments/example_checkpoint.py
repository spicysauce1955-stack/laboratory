"""Contract fixture for the OpenShift checkpoint helper: count to N, saving every second.

Honours the window: on `stop_requested()` it saves and `exit_paused()`s (exit 75, "saved, pause
me"); on a resumed segment (`is_resume()`) it continues from the saved `i`. Every save is atomic
(a temp file in the same directory, then `os.replace`): a kill mid-write leaves the previous
checkpoint whole, never a torn one.

Overrides (all optional):  n=20  how far to count;  sleep=1  seconds per step;
resume_extra=0  when > 0 a resumed segment stops that many steps past its saved i (a live test
uses it to finish quickly after a pause).

Outputs: metrics.jsonl (`count`), results.csv (`seed,final,resumed_from`) on completion.
Run standalone:  LAB_RUN_DIR=runs/local-dev LAB_SEED=0 uv run python experiments/example_checkpoint.py n=5 sleep=0
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from lab.experiment import checkpoint_dir, exit_paused, get_overrides, is_resume, stop_requested
from lab.metrics import log_metric


def save(path: Path, state: dict[str, int]) -> None:
    """Write ``state`` to ``path`` atomically: the temp file is renamed over it only once whole."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(state))
    os.replace(tmp, path)


def main(argv: list[str]) -> None:
    cfg = get_overrides({"n", "sleep", "resume_extra"}, argv=argv)
    n, pause = int(cfg.get("n", 20)), float(cfg.get("sleep", 1.0))
    state = checkpoint_dir() / "state.json"
    i = json.loads(state.read_text())["i"] if is_resume() and state.exists() else 0
    start = i
    if is_resume() and int(cfg.get("resume_extra", 0)) > 0:
        n = i + int(cfg["resume_extra"])
    while i < n:
        if stop_requested():
            exit_paused()  # the last save is at most one step old
        i += 1
        log_metric("count", i, i)
        save(state, {"i": i})
        time.sleep(pause)
    run_dir = os.environ.get("LAB_RUN_DIR", ".")
    with open(os.path.join(run_dir, "results.csv"), "w") as f:
        f.write(f"seed,final,resumed_from\n{os.environ.get('LAB_SEED', 0)},{i},{start}\n")


if __name__ == "__main__":
    main(sys.argv[1:])
