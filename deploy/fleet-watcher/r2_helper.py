"""R2 steps of deploy.sh, kept out of shell so no secret is ever on a command line.

  r2_helper.py upload-presign WHEEL   upload to fleet/_watcher/wheels/<name>; print a 1 h GET URL
  r2_helper.py heartbeat-ok SINCE_EPOCH VERSION WATCHER_ID PROVIDERS
      exit 0 iff the heartbeat is newer, both match, and it covers exactly PROVIDERS (a comma
      list: the providers deploy.sh wrote keys for)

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


def heartbeat_ok(since_epoch: float, version: str, watcher_id: str, providers: str) -> int:
    expected = [p for p in providers.split(",") if p]
    return check_heartbeat(_store().get_text(HEARTBEAT_KEY), since_epoch, version, watcher_id,
                           expected)


def check_heartbeat(text: str | None, since_epoch: float, version: str, watcher_id: str,
                    expected: list[str]) -> int:
    """0 iff the heartbeat is fresh, from this version AND from this very droplet (an old
    watcher of the same version keeps rewriting the key, so freshness + version prove nothing)
    AND it covers exactly the ``expected`` providers -- the ones deploy.sh wrote keys for. Its
    ``providers`` names only what its last pass listed whole, so a watcher whose key for one of
    them failed to land, or was refused, covers less than the one it replaces would be asked to
    cover: it is not accepted, and the old droplet is not retired for it. A watcher with no key
    at all (``providers: []``) watches nothing, and no deploy expects that."""
    if not text or not expected:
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
        and set(providers) == set(expected)
    )
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "upload-presign":
        return upload_presign(argv[2])
    if len(argv) == 6 and argv[1] == "heartbeat-ok":
        return heartbeat_ok(float(argv[2]), argv[3], argv[4], argv[5])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
