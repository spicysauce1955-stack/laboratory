"""Stress fixture: writes N metric points quickly, then exits 0."""
import os
import sys

from lab.metrics import log_metric

n = int(sys.argv[1]) if len(sys.argv) > 1 else 30000
for i in range(n):
    log_metric("loss", 1.0 / (i + 1), i)
open(os.path.join(os.environ["LAB_RUN_DIR"], "done.txt"), "w").write(str(n))
print(f"wrote {n} points", flush=True)
