"""Build seconds and peak RSS of ``keytable.build_fast`` per K = 2^k keys: a cold build, then a
cache hit (each in its own process).

    uv run python scripts/powchain_keytable_bench.py --k 18,20,22,24,26

Each K runs in its own child process so its peak RSS (ru_maxrss) is its own; the table cache goes
to a throwaway directory that is removed afterwards. Local only: no cloud, no network.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

POWCHAIN = Path(__file__).resolve().parent.parent / "experiments" / "powchain"
GROUP_SIZE = 1024  # K = N x M with M fixed
DIFFICULTY = 64


def child(k: int) -> None:
    sys.path.insert(0, str(POWCHAIN))
    import keytable

    t0 = time.perf_counter()
    kt = keytable.build_fast(0, 0, (1 << k) // GROUP_SIZE, str(GROUP_SIZE), DIFFICULTY)
    secs = time.perf_counter() - t0
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # Linux: KiB
    print(json.dumps({"k": k, "keys": len(kt.lows), "build_s": round(secs, 2),
                      "peak_rss_mb": round(rss_mb)}))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", default="18,20,22,24,26", help="comma list of log2(keys)")
    ap.add_argument("--child", type=int, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.child is not None:
        child(a.child)
        return
    print("| K | cold build s | cold peak RSS MB | hit s | hit peak RSS MB |\n|---|---|---|---|---|")
    for k in (int(x) for x in a.k.split(",")):
        cache = tempfile.mkdtemp(prefix="powchain-bench-")
        env = {**os.environ, "POWCHAIN_TABLE_CACHE": cache}
        try:
            res = []
            for _ in ("cold", "hit"):
                out = subprocess.run([sys.executable, __file__, "--child", str(k)],
                                     capture_output=True, text=True, check=True, env=env)
                res.append(json.loads(out.stdout.strip().splitlines()[-1]))
            c, h = res
            print(f"| 2^{k} | {c['build_s']} | {c['peak_rss_mb']} | {h['build_s']} | "
                  f"{h['peak_rss_mb']} |", flush=True)
        finally:
            shutil.rmtree(cache, ignore_errors=True)


if __name__ == "__main__":
    main()
