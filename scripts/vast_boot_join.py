"""Join past fleet runs' Vast boot times against the hosts' offer quality fields (read-only).

Reads every ``fleet_state.json`` under the given run directories (Vast machines only: host
``machine_id``, rented-to-first-ready seconds, or "never ready"), then asks Vast once -- one
``search_offers`` call, read-only, nothing rented -- for the current offers of those hosts and
takes each host's ``inet_down``/``inet_up`` (Mb/s), ``disk_bw`` (MB/s), ``dlperf``, ``pcie_bw``,
``reliability`` and ``geolocation``. A host that is rented right now has no offer and stays
unjoined. Offer fields are today's, boot times are from the past: hosts' measured speeds drift.

Usage::

    uv run --all-extras python scripts/vast_boot_join.py RUNS_DIR [RUNS_DIR ...] [--json out]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
import sys
from datetime import datetime
from typing import Any

FIELDS = ("inet_down", "inet_up", "disk_bw", "dlperf", "pcie_bw", "reliability", "geolocation",
          "gpu_name")
SLOW_S = 500.0


def _boots(dirs: list[str]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for d in dirs:
        for p in sorted(glob.glob(os.path.join(d, "*", "fleet_state.json"))):
            run = os.path.basename(os.path.dirname(p))
            if run in seen:
                continue
            seen.add(run)
            try:
                with open(p) as f:
                    st = json.load(f)
            except (OSError, ValueError):
                continue
            for key, m in st.get("machines", {}).items():
                if m.get("provider", "vast") != "vast":
                    continue
                host = m.get("host_id", m.get("vast_machine_id"))
                if host is None:
                    continue
                rented = datetime.fromisoformat(m["rented_at"])
                ready = m.get("ready_at")
                boot = ((datetime.fromisoformat(ready) - rented).total_seconds()
                        if ready else None)
                if boot is None and not str(m.get("end_reason") or "").startswith("dead launch"):
                    continue  # ended before it could have booted: no evidence either way
                out.append({"run": run, "machine": key, "host": int(host),
                            "gpu": m.get("gpu_name"), "boot_s": boot,
                            "censored": m.get("boot_at_least_s") is not None})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dirs", nargs="+", help="runs/ directories to read")
    ap.add_argument("--json", help="write the joined rows here")
    args = ap.parse_args(argv)
    boots = _boots(args.dirs)
    hosts = sorted({b["host"] for b in boots})
    # the loop's client: one attempt per request (an SDK retry would not be spaced) and a bound
    from lab.fleet.loop import _loop_vast_client

    client = _loop_vast_client()
    query = ("machine_id in [" + ",".join(map(str, hosts)) + "] verified=any external=any "
             "rentable=any")
    try:
        rows = client.search_offers(query=query, order="dph_total", limit=3000, storage=30)
    except Exception as e:  # noqa: BLE001 — its text can carry the URL, api_key included
        print(f"offer search failed ({type(e).__name__}); nothing joined", file=sys.stderr)
        return 1
    by_host: dict[int, dict[str, Any]] = {}
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("machine_id") is not None:
            by_host.setdefault(int(r["machine_id"]), {k: r.get(k) for k in FIELDS})
    for b in boots:
        b.update(by_host.get(b["host"], {}))
        b["joined"] = b["host"] in by_host
    joined = [b for b in boots if b["joined"]]
    print(f"{len(boots)} Vast boots on {len(hosts)} hosts; {len(joined)} boots on "
          f"{len({b['host'] for b in joined})} hosts have an offer today")
    print()
    print("| boot | n | inet_down Mb/s median (min-max) | disk_bw MB/s median (min-max) | "
          "dlperf median | pcie_bw median |")
    print("|---|---|---|---|---|---|")

    def _stat(xs: list[Any]) -> str:
        v = [float(x) for x in xs if isinstance(x, (int, float))]
        if not v:
            return "-"
        return f"{statistics.median(v):.0f} ({min(v):.0f}-{max(v):.0f})"

    groups = [
        ("never ready (dead launch)", [b for b in joined if b["boot_s"] is None]),
        (f">= {SLOW_S:.0f} s", [b for b in joined if b["boot_s"] is not None
                                 and b["boot_s"] >= SLOW_S]),
        (f"< {SLOW_S:.0f} s", [b for b in joined if b["boot_s"] is not None
                                and b["boot_s"] < SLOW_S]),
    ]
    for name, g in groups:
        print(f"| {name} | {len(g)} | {_stat([b.get('inet_down') for b in g])} | "
              f"{_stat([b.get('disk_bw') for b in g])} | {_stat([b.get('dlperf') for b in g])} "
              f"| {_stat([b.get('pcie_bw') for b in g])} |")
    print()
    print("| host | gpu | boots (s; - = never ready) | inet_down | inet_up | disk_bw | dlperf |"
          " geo |")
    print("|---|---|---|---|---|---|---|---|")
    per_host: dict[int, list[dict[str, Any]]] = {}
    for b in joined:
        per_host.setdefault(b["host"], []).append(b)

    def _worst(bs: list[dict[str, Any]]) -> float:
        return max(1e9 if b["boot_s"] is None else b["boot_s"] for b in bs)

    for host, bs in sorted(per_host.items(), key=lambda kv: -_worst(kv[1])):
        h = bs[0]
        times = ", ".join("-" if b["boot_s"] is None else f"{b['boot_s']:.0f}" for b in bs)

        def _f(x: Any) -> str:
            return f"{x:.0f}" if isinstance(x, (int, float)) else "-"

        print(f"| {host} | {h.get('gpu')} | {times} | {_f(h.get('inet_down'))} | "
              f"{_f(h.get('inet_up'))} | {_f(h.get('disk_bw'))} | {_f(h.get('dlperf'))} | "
              f"{h.get('geolocation') or '-'} |")
    if args.json:
        with open(args.json, "w") as f:
            json.dump(boots, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
