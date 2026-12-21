"""The code bundle a fleet run ships to every machine.

``build_bundle`` reproduces the tree a :class:`~lab.models.CodeRef` names — ``git archive`` of the
commit, then :func:`lab.manifest.apply_diff` of the captured dirty state when there is one — never
the live working tree, which may have moved on since the run was snapshotted (FR-B1). The root
``runs/`` (the lab's own git-ignored outputs) is left out.

The archive is deterministic: members in sorted order, owner ``0:0``, modes normalised to
``0644``/``0755`` (git's own model), every mtime set to the commit's timestamp and a zero gzip
mtime, so the same ``CodeRef`` always yields the same bytes. The commit timestamp rather than 0
because a ``uv sync`` on the machine may build the project into a wheel, and zip cannot hold a
timestamp before 1980.
"""

from __future__ import annotations

import gzip
import io
import subprocess
import tarfile
import tempfile
from pathlib import Path

from lab.manifest import apply_diff, commit_exists
from lab.models import CodeRef

#: Top-level directories never shipped: the lab's own outputs.
EXCLUDED_TOP = frozenset({"runs"})


def build_bundle(repo: Path, code: CodeRef, dest_dir: Path) -> Path:
    """Write ``dest_dir/bundle-<commit12>[-dirty].tar.gz`` holding the tree ``code`` reproduces.

    Fails closed (``ValueError``) when the commit is not in ``repo`` or a dirty ``code`` has no
    readable diff: shipping anything else would run code no manifest can name.
    """
    repo = Path(repo)
    if not code.git_commit or not commit_exists(repo, code.git_commit):
        raise ValueError(f"commit {code.git_commit!r} is not in {repo}; cannot build the bundle")
    if code.git_dirty and not code.diff_ref:
        raise ValueError("a dirty CodeRef has no diff_ref: its tree cannot be reproduced (FR-B1)")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"bundle-{code.git_commit[:12]}{'-dirty' if code.git_dirty else ''}.tar.gz"
    mtime = int(
        subprocess.check_output(
            ["git", "-C", str(repo), "show", "-s", "--format=%ct", code.git_commit], text=True
        ).strip()
    )
    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "tree"
        stage.mkdir()
        archive = subprocess.check_output(
            ["git", "-C", str(repo), "archive", "--format=tar", code.git_commit]
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as t:
            t.extractall(stage, filter="data")
        if code.git_dirty:
            assert code.diff_ref is not None  # checked above; narrows for mypy
            apply_diff(_local_diff(code.diff_ref, Path(td)), stage)
        _write_tar(stage, out, mtime)
    return out


def _local_diff(diff_ref: str, scratch: Path) -> Path:
    """The captured diff as a local file: ``diff_ref`` is either a local path (what
    :func:`lab.manifest.capture_diff` returns) or the ``r2://<bucket>/<key>`` it was mirrored to."""
    if diff_ref.startswith("r2://"):
        bucket, _, key = diff_ref[len("r2://"):].partition("/")
        from lab.storage import R2Store

        store = R2Store.from_env()
        if store is None:
            raise ValueError(f"diff_ref {diff_ref} is in R2, but R2 is not configured")
        if store.bucket != bucket:
            raise ValueError(f"diff_ref {diff_ref} names bucket {bucket!r}, not {store.bucket!r}")
        data = store.get_bytes(key)
        if data is None:
            raise ValueError(f"diff_ref {diff_ref} does not exist")
        local = scratch / "code_diff.tar.gz"
        local.write_bytes(data)
        return local
    path = Path(diff_ref)
    if not path.is_file():
        raise ValueError(f"diff_ref {diff_ref} is not a readable file")
    return path


def _write_tar(stage: Path, out: Path, mtime: int) -> None:
    paths = sorted(
        (p for p in stage.rglob("*") if p.relative_to(stage).parts[0] not in EXCLUDED_TOP),
        key=lambda p: p.relative_to(stage).as_posix(),
    )
    with out.open("wb") as raw, gzip.GzipFile(
        filename="", mode="wb", fileobj=raw, mtime=0
    ) as gz, tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for p in paths:
            info = tar.gettarinfo(str(p), arcname=p.relative_to(stage).as_posix())
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = mtime
            if info.isdir():
                info.mode = 0o755
            elif info.isfile():
                info.mode = 0o755 if info.mode & 0o111 else 0o644
            if info.isfile():
                with p.open("rb") as f:
                    tar.addfile(info, f)
            else:
                tar.addfile(info)
