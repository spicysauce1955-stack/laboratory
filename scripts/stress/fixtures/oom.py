"""Adversarial: allocates past the pod's memory limit."""
import time
chunks = []
for i in range(64):
    chunks.append(bytearray(128 << 20))  # 128 MiB, touched
    for j in range(0, len(chunks[-1]), 4096):
        chunks[-1][j] = 1
    print(f"allocated {(i + 1) * 128} MiB", flush=True)
    time.sleep(0.2)
