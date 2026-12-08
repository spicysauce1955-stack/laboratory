"""Contract fixture for ``lab.workload``: the application code a workload worker runs.

Each item is ``<group>/<param_id>`` with params ``{"k": K}`` (optionally ``"fault"``). The first
job of a group writes ``data.json`` (1,000 records, by a documented formula) into the group's
folder; every item then *reads* it back and computes ``value = sum(x * k for x in records)`` --
reading the folder is the point, it is how a real application uses it.

Faults are applied on ``item.attempt == 1`` only:
    {"k": K, "fault": "die_mid"}           exit the process mid-computation (``os._exit(9)``)
    {"k": K, "fault": "die_after_commit"}  ``item.commit()``, then ``os._exit(9)`` before ``ack``
    {"k": K, "hold_s": S}                  sleep ``S`` seconds mid-item, holding the lease (the
                                           SDK heartbeats meanwhile): a live pod kill's target,
                                           so the kill always lands while an item is running
The expected value is ``sum(x * K)`` either way.

Env: ``LAB_FIXTURE_ITEM_SLEEP_S`` (float, default 0) is slept per item to keep work in flight.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

RECORDS_PER_GROUP = 1000


def records(group: str) -> list[int]:
    return [int.from_bytes(hashlib.sha256(f"{group}:{i}".encode()).digest()[:4], "big") % 1000
            for i in range(RECORDS_PER_GROUP)]


def value(group: str, k: int) -> int:
    return sum(x * k for x in records(group))


def value_from(recs: list[int], k: int) -> int:
    return sum(x * k for x in recs)


def ensure_group_data(group: str, group_dir: Path) -> Path:
    """Write ``data.json`` once per group (temp file + ``os.replace``) if it is absent."""
    path = group_dir / "data.json"
    if not path.exists():
        group_dir.mkdir(parents=True, exist_ok=True)
        tmp = group_dir / f"data.json.tmp.{os.getpid()}"
        tmp.write_text(json.dumps(records(group)))
        os.replace(tmp, path)
    return path


def process(item: Any) -> None:
    params: dict[str, Any] = item.params
    k = int(params["k"])
    fault = params.get("fault") if item.attempt == 1 else None
    hold_s = float(params.get("hold_s") or 0) if item.attempt == 1 else 0.0
    sleep_s = float(os.environ.get("LAB_FIXTURE_ITEM_SLEEP_S", "0") or 0)

    data_path = ensure_group_data(item.group, item.group_dir)
    recs: list[int] = json.loads(data_path.read_text())
    if sleep_s > 0:
        time.sleep(sleep_s)
    if hold_s > 0:
        time.sleep(hold_s)
    if fault == "die_mid":
        os._exit(9)
    result = value_from(recs, k)
    (item.output_dir / "value.json").write_text(json.dumps(
        {"group": item.group, "param_id": item.param_id, "k": k, "value": result}))
    if fault == "die_after_commit":
        item.commit()
        os._exit(9)
    item.complete()


def main() -> None:
    from lab.workload import items  # imported here so the pure parts load without the SDK

    for item in items():
        with item:
            process(item)


if __name__ == "__main__":
    main()
