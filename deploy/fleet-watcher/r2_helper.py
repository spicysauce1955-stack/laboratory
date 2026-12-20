"""R2 steps of deploy.sh, kept out of shell so no secret is ever on a command line.

  r2_helper.py upload-presign WHEEL   upload to fleet/_watcher/wheels/<name>; print a 1 h GET URL
  r2_helper.py heartbeat-ok SINCE_EPOCH VERSION WATCHER_ID   exit 0 iff newer and both match

Settings come from the environment (LAB_R2_ENDPOINT, LAB_R2_BUCKET, AWS_*), set by deploy.sh.
The URL is the only thing upload-presign prints, and deploy.sh never echoes it.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HEARTBEAT_KEY = "fleet/_watcher/heartbeat.json"
WHEEL_PREFIX = "fleet/_watcher/wheels/"


def _store() -> Any:
    from lab.storage import R2Store

    store = R2Store.from_env()
    if store is None:
        raise SystemExit("LAB_R2_ENDPOINT not set")
    return store


def upload_presign(wheel: str) -> int:
    path = Path(wheel)
    store = _store()
    key = WHEEL_PREFIX + path.name
    store.upload_file(path, key)
    sys.stdout.write(store.presigned_url(key, "get_object", 3600))
    return 0


def heartbeat_ok(since_epoch: float, version: str, watcher_id: str) -> int:
    return check_heartbeat(_store().get_text(HEARTBEAT_KEY), since_epoch, version, watcher_id)


def check_heartbeat(text: str | None, since_epoch: float, version: str, watcher_id: str) -> int:
    """0 iff the heartbeat is fresh, from this version AND from this very droplet (an old
    watcher of the same version keeps rewriting the key, so freshness + version prove nothing)
    AND it watches at least one provider (a watcher whose keys all failed to land still writes
    a fresh heartbeat with the right id and version, but ``providers: []``: it watches nothing)."""
    if not text:
        return 1
    try:
        hb = json.loads(text)
        at = datetime.fromisoformat(str(hb["at"]).replace("Z", "+00:00"))
    except (ValueError, KeyError, TypeError):
        return 1
    providers = hb.get("providers")
    ok = (
        at.timestamp() > since_epoch
        and hb.get("lab_version") == version
        and hb.get("watcher_id") == watcher_id
        and isinstance(providers, list)
        and bool(providers)
        and all(isinstance(p, str) and p for p in providers)
    )
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "upload-presign":
        return upload_presign(argv[2])
    if len(argv) == 5 and argv[1] == "heartbeat-ok":
        return heartbeat_ok(float(argv[2]), argv[3], argv[4])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
