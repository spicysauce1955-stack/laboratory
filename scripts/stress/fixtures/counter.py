"""Counts to N, one step per second, saving progress; pauses cleanly when asked."""
import json
import os
import sys
import time

from lab.experiment import checkpoint_dir, exit_paused, is_resume, stop_requested

n = int(os.environ.get("COUNT_TO", "120"))
ckpt = checkpoint_dir() / "state.json"
i = json.loads(ckpt.read_text())["i"] if is_resume() and ckpt.exists() else 0
print(f"start at i={i} resume={is_resume()}", flush=True)
run_dir = os.environ.get("LAB_RUN_DIR", ".")
while i < n:
    if stop_requested():
        ckpt.write_text(json.dumps({"i": i}))
        print(f"stop requested at i={i}; saved", flush=True)
        exit_paused()
    time.sleep(1)
    i += 1
    with open(os.path.join(run_dir, "metrics.jsonl"), "a") as f:
        f.write(json.dumps({"name": "i", "value": i, "step": i}) + "\n")
    if i % 10 == 0:
        ckpt.write_text(json.dumps({"i": i}))
with open(os.path.join(run_dir, "result.json"), "w") as f:
    json.dump({"final": i}, f)
print(f"done i={i}", flush=True)
sys.exit(0)
