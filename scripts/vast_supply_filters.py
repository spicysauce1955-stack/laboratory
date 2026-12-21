"""Which of the fleet's Vast search filters cost the most supply? (read-only)

Runs the fleet's real offer query (``lab.fleet.vast.offer_query_parts``, as ``VastFleet.search``
sends it for ``nvidia/cuda:12.8.1-...`` images: CUDA >= 12.8, 30 GB disk) for a list of GPU
models, then the same query with one filter dropped at a time, and prints offer counts, distinct
machines and price ranges per model for each. Only ``search_offers`` is called -- nothing is
rented -- and calls are at least ``--spacing`` (default 2.5) seconds apart.

The SDK adds ``verified=true external=false rentable=true`` to every query unless a term names
them, so "verified" is dropped by sending ``verified=any``. Unlike ``VastFleet.search`` no filter
is re-applied locally: the point is to see what each one removes.

A last row asks for interruptible (``type="bid"``) offers with the baseline filters and reports
``min_bid`` (Vast's current minimum bid, $/h) beside ``dph_total``.

Usage::

    uv run --all-extras python scripts/vast_supply_filters.py [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable
from typing import Any

from lab.fleet.vast import MAX_INET_COST_PER_GB, offer_query_parts

MODELS = ["RTX 5080", "RTX 4090", "RTX 4080", "RTX 5090", "RTX 4070S Ti", "RTX 3090"]
DISK_GB = 30
MIN_CUDA = 12.8
LIMIT = 3000


def _drop(prefix: str) -> Callable[[list[str]], list[str]]:
    return lambda parts: [p for p in parts if not p.startswith(prefix)]


def _variants() -> list[tuple[str, Callable[[list[str]], list[str]], str]]:
    """(name, query transform, offer type) for each row of the table."""
    keep: Callable[[list[str]], list[str]] = lambda parts: list(parts)  # noqa: E731
    return [
        ("baseline (fleet query)", keep, "on-demand"),
        ("- verified (verified=any)", lambda p: [*p, "verified=any"], "on-demand"),
        ("- reliability>=0.95", _drop("reliability>="), "on-demand"),
        ("- cuda_vers>=12.8", _drop("cuda_vers>="), "on-demand"),
        ("- bandwidth <= $0.02/GB", lambda p: _drop("inet_down_cost")(_drop("inet_up_cost")(p)),
         "on-demand"),
        ("- disk_space>=30", _drop("disk_space>="), "on-demand"),
        ("- num_gpus=1 (per-GPU price)", _drop("num_gpus="), "on-demand"),
        ("- external=false (external=any)", lambda p: [*p, "external=any"], "on-demand"),
        ("all of the above dropped",
         lambda p: [*_drop("num_gpus=")(_drop("disk_space>=")(_drop("inet_down_cost")(
             _drop("inet_up_cost")(_drop("cuda_vers>=")(_drop("reliability>=")(p)))))),
             "verified=any", "external=any"], "on-demand"),
        ("baseline, interruptible (bid)", keep, "bid"),
    ]


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _summary(rows: list[dict[str, Any]], model: str, *, bid: bool) -> dict[str, Any]:
    mine = [r for r in rows if r.get("gpu_name") == model]
    per_gpu = []
    for r in mine:
        dph, n = _num(r.get("dph_total")), _num(r.get("num_gpus")) or 1.0
        if dph is not None and dph > 0:
            per_gpu.append(dph / n)
    out: dict[str, Any] = {
        "offers": len(mine),
        "machines": len({r.get("machine_id") for r in mine}),
        "multi_gpu": sum(1 for r in mine if (_num(r.get("num_gpus")) or 1) > 1),
        "price_min": min(per_gpu) if per_gpu else None,
        "price_median": statistics.median(per_gpu) if per_gpu else None,
        "price_max": max(per_gpu) if per_gpu else None,
    }
    if bid:
        bids = [b for r in mine if (b := _num(r.get("min_bid"))) is not None]
        out["min_bid_min"] = min(bids) if bids else None
        out["min_bid_median"] = statistics.median(bids) if bids else None
        ratio = [b / d for r in mine
                 if (b := _num(r.get("min_bid"))) is not None
                 and (d := _num(r.get("dph_total"))) and d > 0]
        out["min_bid_over_dph_median"] = statistics.median(ratio) if ratio else None
    return out


_PRICE_FIELDS = ("id", "machine_id", "gpu_name", "dph_total", "dph_base", "min_bid",
                 "storage_cost", "storage_total_cost", "is_bid", "rented", "inet_down",
                 "disk_bw", "dlperf")


def _fields(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The price fields of the first few rows (no host names, no addresses)."""
    return [{k: r.get(k) for k in _PRICE_FIELDS} for r in rows[:5]]


def _bid_join(od: list[dict[str, Any]], bid: list[dict[str, Any]]) -> dict[str, Any]:
    # joined by machine: a box's on-demand and interruptible asks need not share an offer id
    by_machine: dict[Any, dict[str, Any]] = {}
    for r in od:
        d = _num(r.get("dph_total"))
        k = r.get("machine_id")
        if d is not None and (k not in by_machine
                              or d < (_num(by_machine[k].get("dph_total")) or 0)):
            by_machine[k] = r
    out: dict[str, Any] = {}
    for m in MODELS:
        a, b, c = [], [], []
        for r in bid:
            o = by_machine.get(r.get("machine_id"))
            if r.get("gpu_name") != m or o is None:
                continue
            d_od, d_bid, mb = _num(o.get("dph_total")), _num(r.get("dph_total")), _num(
                r.get("min_bid"))
            if d_od and d_od > 0 and d_bid is not None:
                a.append(d_bid / d_od)
            if d_od and d_od > 0 and mb is not None:
                b.append(mb / d_od)
            if d_bid and d_bid > 0 and mb is not None:
                c.append(mb / d_bid)
        out[m] = {"n": len(a), "bid_dph_ratio": statistics.median(a) if a else None,
                  "min_bid_ratio": statistics.median(b) if b else None,
                  "min_bid_of_bid_dph": statistics.median(c) if c else None}
    return out


def _fmt(x: float | None) -> str:
    return "-" if x is None else f"{x:.3f}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", help="write every row's summary here")
    ap.add_argument("--spacing", type=float, default=2.5, help="seconds between API calls")
    args = ap.parse_args(argv)
    if args.spacing < 2.0:
        ap.error("--spacing must be at least 2 s (Vast politeness)")

    # the loop's client: one attempt per request, so an SDK retry cannot break the spacing
    from lab.fleet.loop import _loop_vast_client

    client = _loop_vast_client()
    base = offer_query_parts(
        gpu_names=MODELS, disk_gb=DISK_GB, min_cuda=MIN_CUDA,
        max_inet_up_cost_per_gb=MAX_INET_COST_PER_GB,
        max_inet_down_cost_per_gb=MAX_INET_COST_PER_GB,
    )
    results: list[dict[str, Any]] = []
    raw: dict[str, list[dict[str, Any]]] = {}
    last: float | None = None
    for name, transform, kind in _variants():
        query = " ".join(transform(base))
        if last is not None:
            wait = last + args.spacing - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        try:
            rows = client.search_offers(query=query, type=kind, order="dph_total", limit=LIMIT,
                                        storage=DISK_GB)
        except Exception as e:  # noqa: BLE001 — a read-only probe: report and go on
            print(f"{name}: search failed ({type(e).__name__})", file=sys.stderr)
            rows = None
        finally:
            last = time.monotonic()
        if not isinstance(rows, list):
            results.append({"variant": name, "type": kind, "query": query, "error": True})
            continue
        rows = [r for r in rows if isinstance(r, dict)]
        raw[name] = rows
        per_model = {m: _summary(rows, m, bid=kind == "bid") for m in MODELS}
        results.append({"variant": name, "type": kind, "query": query, "rows": len(rows),
                        "truncated": len(rows) >= LIMIT, "models": per_model})
        print(f"{name}: {len(rows)} rows", file=sys.stderr)

    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    print(f"Vast supply by filter, {when}. Offers / distinct machines, per-GPU $/h min-median-max.")
    print()
    print("| variant | " + " | ".join(MODELS) + " | total offers |")
    print("|---|" + "---|" * len(MODELS) + "---|")
    for r in results:
        if r.get("error"):
            print(f"| {r['variant']} | " + " | ".join("error" for _ in MODELS) + " | - |")
            continue
        cells = []
        for m in MODELS:
            s = r["models"][m]
            cell = f"{s['offers']}/{s['machines']}"
            if s["price_min"] is not None:
                cell += (f" ${_fmt(s['price_min'])}-{_fmt(s['price_median'])}-"
                         f"{_fmt(s['price_max'])}")
            if r["type"] == "bid" and s.get("min_bid_min") is not None:
                cell += (f" (min_bid {_fmt(s['min_bid_min'])}-{_fmt(s['min_bid_median'])}, "
                         f"x{_fmt(s['min_bid_over_dph_median'])} of dph)")
            cells.append(cell)
        total = r["rows"]
        flag = " (truncated)" if r["truncated"] else ""
        print(f"| {r['variant']} | " + " | ".join(cells) + f" | {total}{flag} |")
    join = _bid_join(raw.get("baseline (fleet query)", []),
                     raw.get("baseline, interruptible (bid)", []))
    print()
    print("Interruptible vs on-demand, the same machines in both searches (medians):")
    print()
    print("| model | offers in both | bid dph / on-demand dph | min_bid / on-demand dph |"
          " min_bid / bid dph |")
    print("|---|---|---|---|---|")
    for m in MODELS:
        j = join[m]
        print(f"| {m} | {j['n']} | {_fmt(j['bid_dph_ratio'])} | {_fmt(j['min_bid_ratio'])} | "
              f"{_fmt(j['min_bid_of_bid_dph'])} |")
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"when": when, "models": MODELS, "results": results, "bid_join": join,
                       "bid_fields": _fields(raw.get("baseline, interruptible (bid)", [])),
                       "rows": {k: [{f: r.get(f) for f in _PRICE_FIELDS} for r in v]
                                for k, v in raw.items()
                                if k in ("baseline (fleet query)",
                                         "baseline, interruptible (bid)")}},
                      f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
