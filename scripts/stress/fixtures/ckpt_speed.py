"""Measures how long an atomic checkpoint write takes on the job volume."""
import os
import time

from lab.experiment import checkpoint_dir

size_mb = int(os.environ.get("CKPT_MB", "1024"))
block = os.urandom(1 << 20)
d = checkpoint_dir()
tmp, final = d / ".big.tmp", d / "big.bin"
t = time.monotonic()
with open(tmp, "wb") as f:
    for _ in range(size_mb):
        f.write(block)
    f.flush()
    os.fsync(f.fileno())
os.replace(tmp, final)
dt = time.monotonic() - t
print(f"wrote {size_mb} MiB checkpoint in {dt:.1f} s = {size_mb / dt:.0f} MiB/s", flush=True)
t = time.monotonic()
with open(final, "rb") as f:
    while f.read(1 << 24):
        pass
dt = time.monotonic() - t
print(f"read back in {dt:.1f} s = {size_mb / dt:.0f} MiB/s", flush=True)
