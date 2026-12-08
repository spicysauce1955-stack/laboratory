"""A workload item's results on the shared volume: where they live, how a worker commits them,
and how the controller verifies them before accepting. Pure file I/O: no kubernetes, no model.

An attempt's directory holds ``staging/`` (the worker writes there) and, once committed,
``committed/``: the files plus ``result.json`` (each file's name, size and SHA-256). Commit is a
single atomic rename of ``staging/`` to ``committed/``, so nothing outside ``committed/`` is ever
a result and a partial write never is one.

**One digest per result (P2-R20).** What the controller keeps of a result is the SHA-256 of
``result.json``'s exact bytes and its file count -- never the file list, which at thousands of
files per result and thousands of items was most of the controller's memory. The bytes are
rendered by one function, :func:`render_result_json`, so a worker's ``complete`` (which sends the
listing) and the file on the volume give the same digest. Verification checks that
``result.json`` hashes to the digest, then every file against ``result.json``: ledger digest ->
``result.json`` -> files, the chain the laptop checks again when it downloads.

Names in ``result.json`` (and in a worker's ``complete``) are caller text: they are compared as
strings only, never opened as paths. The files hashed are the ones found by walking
``committed/`` without following links, and a link or special file there is a failure, never
something the controller reads through. ``lab.workload`` (the worker SDK) cannot import this
module, so it carries its own copy of :func:`commit_staging` and :func:`render_result_json`; a
test pins the two equal.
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
#: A result holds at most this many files, on every path that accepts one (``complete``, a lease
#: expiry, a late result): more is an attempt failure with the plain reason.
RESULT_FILES_MAX = 10_000
#: ``result.json``'s ``files``: ``{name: {"sha256": hex, "bytes": size}}``.
Listing = dict[str, dict[str, Any]]
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_SHOWN = 5


def item_dir_name(key: str) -> str:
    """A filesystem-safe, collision-free directory name for caller text: a hash prefix (the
    identity) plus the key sanitised for a human reading the volume (never ``/``, ``.``, ``..``)."""
    return f"{hashlib.sha256(key.encode()).hexdigest()[:16]}-{_UNSAFE.sub('_', key)[:80]}"


group_dir_name = item_dir_name


def attempt_dir(wdir: Path, key: str, n: int) -> Path:
    return wdir / "items" / item_dir_name(key) / "attempts" / str(n)


class OverBytes(Exception):
    """:func:`verify_committed`'s ``max_bytes`` is exceeded: nothing of the result was hashed
    (a stat walk sized it). The caller verifies it where a long hash may run (P2-R26)."""

    def __init__(self, total: int) -> None:
        super().__init__(f"the result holds {total} bytes")
        self.total = total


class Verdict(NamedTuple):
    ok: bool
    #: ``committed/`` (and its ``result.json``) could be read: a not-ok verdict is final. When
    #: false, the volume may not show the commit yet, and it is checked again within the grace.
    visible: bool
    reason: str | None
    #: Set when ``ok``: the sha256 of ``result.json``'s bytes, and how many files it lists.
    result_sha256: str | None = None
    files: int | None = None


def render_result_json(listing: Listing) -> bytes:
    """``result.json``'s exact bytes for ``listing``: what :func:`commit_staging` writes and
    what a worker's ``complete`` is hashed as. Never change it without the SDK's copy."""
    return json.dumps({"format": RESULT_FORMAT, "files": listing}, sort_keys=True,
                      indent=1).encode("utf-8")


def result_digest(listing: Listing) -> str:
    """The digest the ledger keeps of a result: the sha256 of its ``result.json`` bytes."""
    return hashlib.sha256(render_result_json(listing)).hexdigest()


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


def _walk(top: Path, sizes: dict[str, int] | None = None
          ) -> tuple[list[tuple[str, Path]], list[Path]]:
    """Every regular file under ``top`` (relative POSIX name, path) and every directory. A link
    or special file raises ``ValueError`` naming it; nothing is followed. ``sizes``: filled
    with each file's size, from the same ``lstat``."""
    files: list[tuple[str, Path]] = []
    dirs = [top]

    def fail(e: OSError) -> None:
        raise e

    for root, dirnames, filenames in os.walk(top, onerror=fail):
        for name in sorted(dirnames) + sorted(filenames):
            p = Path(root, name)
            rel = p.relative_to(top).as_posix()
            st = p.lstat()
            mode = st.st_mode
            if stat.S_ISDIR(mode):
                dirs.append(p)
            elif stat.S_ISREG(mode):
                files.append((rel, p))
                if sizes is not None:
                    sizes[rel] = st.st_size
            else:
                raise ValueError(f"{rel!r} is a link or special file; a result holds regular "
                                 "files only")
    return files, dirs


def commit_staging(adir: Path) -> Listing:
    """Commit ``adir/staging``: fsync its files, write ``result.json``, rename it to
    ``committed`` (atomic), and return its listing (``{name: {"sha256", "bytes"}}``). Never
    replaces a committed result."""
    staging, committed = adir / STAGING, adir / COMMITTED
    if committed.exists():
        raise FileExistsError(f"{committed} exists: an attempt is committed once")
    if staging.is_symlink():
        raise ValueError(f"{STAGING} is a link; commit a real directory")
    found, dirs = _walk(staging)
    listing: Listing = {}
    for rel, p in found:
        if rel == RESULT_JSON:
            raise ValueError(f"{RESULT_JSON} is written by the commit; name the file otherwise")
        digest, size = _hash(p, sync=True)
        listing[rel] = {"sha256": digest, "bytes": size}
    with open(staging / RESULT_JSON, "xb") as f:
        f.write(render_result_json(listing))
        f.flush()
        os.fsync(f.fileno())
    for d in reversed(dirs):
        _fsync_dir(d)
    os.rename(staging, committed)
    _fsync_dir(adir)
    return listing


def parse_listing(raw: bytes) -> Listing:
    """``result.json``'s bytes as its listing; ``ValueError`` naming what is wrong. Each entry
    must carry a ``sha256`` string; ``bytes``, when present, must be a size."""
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"not JSON ({e})") from None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        raise ValueError("it has no files mapping")
    out: Listing = {}
    for name, entry in files.items():
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(digest, str):
            raise ValueError(f"it has no sha256 for {name!r}")
        size = entry.get("bytes")
        if size is not None and (isinstance(size, bool) or not isinstance(size, int)
                                 or size < 0):
            raise ValueError(f"its size of {name!r} is not a number of bytes")
        out[str(name)] = dict(entry)
    return out


def _read_result_json(committed: Path) -> bytes:
    """``committed/result.json``'s bytes: a regular file only, never through a link.
    ``OSError``: not readable (yet); ``ValueError``: not a regular file."""
    fd = _open_regular(committed / RESULT_JSON)
    with os.fdopen(fd, "rb") as f:
        return f.read()


def _names(names: set[str]) -> str:
    shown = sorted(names)[:_SHOWN]
    more = f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else ""
    return ", ".join(repr(n) for n in shown) + more


def committed_digest(adir: Path) -> str | None:
    """The sha256 of ``adir``'s committed ``result.json``: what names the result before it is
    verified (a verification is kept by it). ``None``: none readable (yet)."""
    try:
        return hashlib.sha256(_read_result_json(adir / COMMITTED)).hexdigest()
    except (OSError, ValueError):
        return None


def committed_bytes(adir: Path) -> int | None:
    """The total size of ``adir``'s committed files, from a stat walk -- nothing is read, links
    and special files count nothing (verifying refuses them). ``None``: no ``committed/`` that
    can be walked (yet)."""
    committed = adir / COMMITTED
    total = 0
    try:
        if not stat.S_ISDIR(os.lstat(committed).st_mode):
            return None
        for root, _, filenames in os.walk(committed):
            for name in filenames:
                st = os.lstat(os.path.join(root, name))
                if stat.S_ISREG(st.st_mode):
                    total += st.st_size
    except OSError:
        return None
    return total


def verify_committed(adir: Path, result_sha256: str | None, *,
                     max_files: int = RESULT_FILES_MAX, max_bytes: int | None = None) -> Verdict:
    """Is ``adir``'s committed result whole, and the one named? ``result.json`` must hash to
    ``result_sha256`` (``None``: whatever it hashes to -- the attempt's own result, as a lease
    expiry or a late result checks it), list at most ``max_files`` files, and ``committed/``
    must hold exactly those files, each of its size and hashing to its sha256. Not visible (no
    ``committed/`` or ``result.json`` yet, or an I/O error) is ``visible=False``, which the grace
    re-checks, as is a listed file not (yet) in ``committed/``; anything else that differs is
    final. An ``ok`` verdict carries the digest and the file count -- all the ledger keeps.

    ``max_bytes``: when the files found sum to more (a stat walk, before any of them is read),
    raise :class:`OverBytes` instead of hashing them -- a caller that must not hash at length
    learns it from the same walk it would hash, so a result that becomes visible between a
    caller's own size check and this one is never hashed whole by mistake."""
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
        raw = _read_result_json(committed)
    except FileNotFoundError:
        return Verdict(False, False, f"{COMMITTED}/ has no {RESULT_JSON} yet")
    except OSError as e:
        return Verdict(False, False, f"{RESULT_JSON} cannot be read: {e.strerror or e}")
    except ValueError as e:
        return Verdict(False, True, f"{RESULT_JSON} is invalid: {e}")
    digest = hashlib.sha256(raw).hexdigest()
    if result_sha256 is not None and digest != result_sha256:
        return Verdict(False, True, f"{RESULT_JSON} hashes to {digest[:12]}, not the "
                                    f"{result_sha256[:12]} complete named (another result, or "
                                    "changed after the commit)")
    try:
        listed = parse_listing(raw)
    except ValueError as e:
        return Verdict(False, True, f"{RESULT_JSON} is invalid: {e}")
    if len(listed) > max_files:
        return Verdict(False, True, f"a result holds at most {max_files} files; this one lists "
                                    f"{len(listed)}")
    sizes: dict[str, int] = {}
    try:
        found, _ = _walk(committed, sizes)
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
    if max_bytes is not None:
        total = sum(size for rel, size in sizes.items() if rel != RESULT_JSON)
        if total > max_bytes:
            raise OverBytes(total)
    for rel, p in found:
        if rel == RESULT_JSON:
            continue
        try:
            got, size = _hash(p)
        except ValueError:
            return Verdict(False, True, f"{rel!r} is a link or special file")
        except OSError as e:
            return Verdict(False, False, f"{rel!r} cannot be read: {e.strerror or e}")
        entry = listed[rel]
        want = entry.get("bytes")
        if got != entry["sha256"] or (want is not None and size != want):
            return Verdict(False, True, f"{rel!r} does not hash to its sha256 in {RESULT_JSON} "
                                        "(truncated or changed after the commit)")
    return Verdict(True, True, None, digest, len(listed))


__all__ = ["COMMITTED", "RESULT_FILES_MAX", "RESULT_JSON", "STAGING", "Listing", "OverBytes",
           "Verdict", "attempt_dir", "commit_staging", "committed_bytes", "committed_digest",
           "group_dir_name", "item_dir_name", "parse_listing", "render_result_json",
           "result_digest", "verify_committed"]
