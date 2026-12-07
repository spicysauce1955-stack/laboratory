"""A workload item's results on the shared volume: where they live, how a worker commits them,
and how the controller verifies them before accepting. Pure file I/O: no kubernetes, no model.

An attempt's directory holds ``staging/`` (the worker writes there) and, once committed,
``committed/``: the files plus ``result.json`` (each file's name, size and SHA-256). Commit is a
single atomic rename of ``staging/`` to ``committed/``, so nothing outside ``committed/`` is ever
a result and a partial write never is one.

Names in ``result.json`` (and in a worker's ``complete``) are caller text: they are compared as
strings only, never opened as paths. The files hashed are the ones found by walking
``committed/`` without following links, and a link or special file there is a failure, never
something the controller reads through. ``lab.workload`` (the worker SDK) cannot import this
module, so it carries its own copy of :func:`commit_staging`; a test pins the two layouts equal.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, NamedTuple

STAGING = "staging"
COMMITTED = "committed"
RESULT_JSON = "result.json"
RESULT_FORMAT = 1
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_SHOWN = 5


def item_dir_name(key: str) -> str:
    """A filesystem-safe, collision-free directory name for caller text: a hash prefix (the
    identity) plus the key sanitised for a human reading the volume (never ``/``, ``.``, ``..``)."""
    return f"{hashlib.sha256(key.encode()).hexdigest()[:16]}-{_UNSAFE.sub('_', key)[:80]}"


group_dir_name = item_dir_name


def attempt_dir(wdir: Path, key: str, n: int) -> Path:
    return wdir / "items" / item_dir_name(key) / "attempts" / str(n)


class Verdict(NamedTuple):
    ok: bool
    #: ``committed/`` (and its ``result.json``) could be read: a not-ok verdict is final. When
    #: false, the volume may not show the commit yet, and it is checked again within the grace.
    visible: bool
    reason: str | None


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):  # some filesystems refuse a directory fsync
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _open_regular(path: Path) -> int:
    """An fd on ``path`` only if it is a regular file: never through a link, never blocking on a
    FIFO. ``ValueError`` otherwise."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("not a regular file")
    return fd


def _hash(path: Path, *, sync: bool = False) -> tuple[str, int]:
    fd = _open_regular(path)
    try:
        h, size = hashlib.sha256(), 0
        while chunk := os.read(fd, 1 << 20):
            h.update(chunk)
            size += len(chunk)
        if sync:
            os.fsync(fd)
        return h.hexdigest(), size
    finally:
        os.close(fd)


def _walk(top: Path) -> tuple[list[tuple[str, Path]], list[Path]]:
    """Every regular file under ``top`` (relative POSIX name, path) and every directory. A link
    or special file raises ``ValueError`` naming it; nothing is followed."""
    files: list[tuple[str, Path]] = []
    dirs = [top]

    def fail(e: OSError) -> None:
        raise e

    for root, dirnames, filenames in os.walk(top, onerror=fail):
        for name in sorted(dirnames) + sorted(filenames):
            p = Path(root, name)
            rel = p.relative_to(top).as_posix()
            mode = p.lstat().st_mode
            if stat.S_ISDIR(mode):
                dirs.append(p)
            elif stat.S_ISREG(mode):
                files.append((rel, p))
            else:
                raise ValueError(f"{rel!r} is a link or special file; a result holds regular "
                                 "files only")
    return files, dirs


def commit_staging(adir: Path) -> dict[str, str]:
    """Commit ``adir/staging``: fsync its files, write ``result.json``, rename it to
    ``committed`` (atomic), and return ``{name: sha256}``. Never replaces a committed result."""
    staging, committed = adir / STAGING, adir / COMMITTED
    if committed.exists():
        raise FileExistsError(f"{committed} exists: an attempt is committed once")
    if staging.is_symlink():
        raise ValueError(f"{STAGING} is a link; commit a real directory")
    found, dirs = _walk(staging)
    listing: dict[str, dict[str, Any]] = {}
    for rel, p in found:
        if rel == RESULT_JSON:
            raise ValueError(f"{RESULT_JSON} is written by the commit; name the file otherwise")
        digest, size = _hash(p, sync=True)
        listing[rel] = {"sha256": digest, "bytes": size}
    data = json.dumps({"format": RESULT_FORMAT, "files": listing}, sort_keys=True, indent=1)
    with open(staging / RESULT_JSON, "x", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for d in reversed(dirs):
        _fsync_dir(d)
    os.rename(staging, committed)
    _fsync_dir(adir)
    return {rel: entry["sha256"] for rel, entry in listing.items()}


def _listing(committed: Path) -> dict[str, str]:
    """``result.json``'s ``{name: sha256}``. ``FileNotFoundError``/``OSError``: not readable (yet);
    ``ValueError``: readable and wrong."""
    fd = _open_regular(committed / RESULT_JSON)
    with os.fdopen(fd, "rb") as f:
        raw = f.read()
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"not JSON ({e})") from None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        raise ValueError("it has no files mapping")
    out: dict[str, str] = {}
    for name, entry in files.items():
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(digest, str):
            raise ValueError(f"it has no sha256 for {name!r}")
        out[str(name)] = digest
    return out


def committed_checksums(adir: Path) -> dict[str, str] | None:
    """What the committed ``result.json`` lists (``None``: not visible or unreadable)."""
    try:
        return _listing(adir / COMMITTED)
    except (OSError, ValueError):
        return None


def _names(names: set[str]) -> str:
    shown = sorted(names)[:_SHOWN]
    more = f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else ""
    return ", ".join(repr(n) for n in shown) + more


def verify_committed(adir: Path, checksums: dict[str, str]) -> Verdict:
    """Is ``adir``'s committed result exactly ``checksums``? ``result.json`` must list the same
    names with the same SHA-256s, and ``committed/`` must hold exactly those files, each hashing
    to it. Not visible (no ``committed/`` or ``result.json`` yet, or an I/O error) is
    ``visible=False``, which the grace re-checks, as is a listed file not (yet) in
    ``committed/``; anything else that differs is final."""
    committed = adir / COMMITTED
    try:
        mode = os.lstat(committed).st_mode
    except FileNotFoundError:
        return Verdict(False, False, "not visible yet")
    except OSError as e:
        return Verdict(False, False, f"{COMMITTED}/ cannot be read: {e.strerror or e}")
    if not stat.S_ISDIR(mode):  # a link to elsewhere is never walked, hashed or accepted
        return Verdict(False, True, f"{COMMITTED} is not a directory (a link?)")
    try:
        listed = _listing(committed)
    except FileNotFoundError:
        return Verdict(False, False, f"{COMMITTED}/ has no {RESULT_JSON} yet")
    except OSError as e:
        return Verdict(False, False, f"{RESULT_JSON} cannot be read: {e.strerror or e}")
    except ValueError as e:
        return Verdict(False, True, f"{RESULT_JSON} is invalid: {e}")
    if set(listed) != set(checksums):
        parts = []
        if extra := set(listed) - set(checksums):
            parts.append(f"{RESULT_JSON} lists {_names(extra)}, which complete did not name")
        if missing := set(checksums) - set(listed):
            parts.append(f"complete names {_names(missing)}, which {RESULT_JSON} does not list")
        return Verdict(False, True, "; ".join(parts))
    differ = {n for n in listed if listed[n] != checksums[n]}
    if differ:
        return Verdict(False, True, f"the sha256 of {_names(differ)} in {RESULT_JSON} is not "
                                    "the one complete sent")
    try:
        found, _ = _walk(committed)
    except ValueError as e:
        return Verdict(False, True, f"{COMMITTED}/ holds {e}")
    except OSError as e:
        return Verdict(False, False, f"{COMMITTED}/ cannot be listed: {e.strerror or e}")
    on_disk = {rel for rel, _ in found if rel != RESULT_JSON}
    if extra := on_disk - set(listed):
        return Verdict(False, True,
                       f"{COMMITTED}/ holds {_names(extra)}, which {RESULT_JSON} does not list")
    if missing := set(listed) - on_disk:
        # An NFS-like volume may list a fresh directory before all of it: re-checked within
        # the grace, and failed only after it.
        return Verdict(False, False, f"{_names(missing)} listed in {RESULT_JSON} is not in "
                                     f"{COMMITTED}/ (yet)")
    for rel, p in found:
        if rel == RESULT_JSON:
            continue
        try:
            digest, _size = _hash(p)
        except ValueError:
            return Verdict(False, True, f"{rel!r} is a link or special file")
        except OSError as e:
            return Verdict(False, False, f"{rel!r} cannot be read: {e.strerror or e}")
        if digest != listed[rel]:
            return Verdict(False, True, f"{rel!r} does not hash to its sha256 in {RESULT_JSON} "
                                        "(truncated or changed after the commit)")
    return Verdict(True, True, None)


__all__ = ["COMMITTED", "RESULT_JSON", "STAGING", "Verdict", "attempt_dir", "commit_staging",
           "committed_checksums", "group_dir_name", "item_dir_name", "verify_committed"]
