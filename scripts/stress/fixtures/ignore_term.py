"""Adversarial fixture: ignores SIGTERM and the stop file, never checkpoints."""
import signal
import time

from lab.metrics import log_metric

signal.signal(signal.SIGTERM, signal.SIG_IGN)
step = 0
while True:
    log_metric("alive", float(step), step)
    print(f"still here {step}", flush=True)
    step += 1
    time.sleep(5)
