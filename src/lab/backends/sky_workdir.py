"""The workdir a SkyPilot job uploads, frozen at submit (FR-B1).

SkyPilot rsyncs a task's ``workdir`` only once provisioning has finished — minutes after submit
(13 in the measured case), and again on every launch attempt. The supervisor used to hand it the
*live* working tree, so a job ran whatever the tree held by then while its manifest recorded the
commit and ``code_diff.tar.gz`` captured at submit: F3's job ``20261217-…-fc2557`` ran four tests
written during its own provisioning, and nothing recorded them.

So :meth:`SkyPilotBackend.submit` now copies what SkyPilot would upload into
``<run dir>/workdir/`` before the supervisor starts, checks the copy against the recorded code, and
every launch attempt uploads that copy. Four properties, each with its reason:

* **Same filter as SkyPilot.** The copy is made by rsync with the filter SkyPilot's own
  ``CommandRunner._rsync`` applies to a workdir upload (:func:`upload_filter_args`, pinned to
  SkyPilot's constants by a test): a ``.skyignore`` *instead of* ``.gitignore`` when one exists,
  otherwise ``.gitignore`` plus ``.git/info/exclude``. A git-ignored file a ``.skyignore`` does
  not list was uploaded before and still is; ``.env`` stays home exactly when it did. SkyPilot
  then filters the copy again with the same ignore files, which changes nothing.
* **A real copy.** Not hardlinks: an editor that writes in place would change the snapshot.
* **Checked, fail closed.** The provenance is captured a moment *before* the copy (``Lab.submit``
  records the code before the backend sees the job), so an edit landing in between would make the
  job run code its manifest does not hold. :func:`verify_snapshot` compares the copy with the
  recorded commit + diff and the submit is refused if they differ — nothing has been launched yet.
* **Short-lived.** Once provisioning returns SkyPilot has synced, so the supervisor deletes the
  copy then, and again on every way out; a status read that finds the job terminal deletes it
  too (a supervisor that was SIGKILLed never got to).

Only a live git work tree is snapshotted. The scheduler and ``lab confirm`` launch from a bundle
extracted from the registration's own tarball (a plain directory, written once, never edited by
anyone), which already is the recorded code; those launch exactly as before.
"""

from __future__ import annotations

import filecmp
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from lab.manifest import apply_diff, git_work_tree
from lab.models import JobManifest
from lab.store import JobStore

SNAPSHOT_DIRNAME = "workdir"
"""``<run dir>/workdir/`` — beside ``code_diff.tar.gz``, outside ``output/`` (which is what gets
collected, mirrored and exported)."""

RUNTIME_KEY = "workdir_snapshot"
"""The ``_runtime.json`` field naming the snapshot. Its presence is what tells the supervisor that
a snapshot was taken, so a missing directory fails the launch instead of quietly uploading the
live tree in its place."""

SNAPSHOT_WARN_BYTES = 500 * 1024 * 1024
"""Above this the submit warns on stderr. A warning, not a refusal: a workdir this large was
already being uploaded; the snapshot only makes its size visible (and costs a local copy)."""

# SkyPilot's names for these (`sky.skylet.constants.SKY_IGNORE_FILE` / `GIT_IGNORE_FILE`,
# `sky.utils.command_runner.GIT_EXCLUDE`). Spelled out so this module imports without the
# skypilot extra; `test_the_snapshot_filter_is_skypilots` pins them to SkyPilot's own.
_SKY_IGNORE_FILE = ".skyignore"
_GIT_IGNORE_FILE = ".gitignore"
_GIT_EXCLUDE = ".git/info/exclude"

# rsync exit 24: "some files vanished before they could be transferred". A scratch or swap file
# deleted mid-copy is not a failure; a recorded file that vanished is caught by the check.
_RSYNC_OK = (0, 24)


class SnapshotError(RuntimeError):
    """The workdir could not be frozen, or the frozen copy is not the code the manifest records."""


def snapshot_dir(store: JobStore, job_id: str) -> Path:
    return store.job_dir(job_id) / SNAPSHOT_DIRNAME


def upload_filter_args(src: Path) -> list[str]:
    """The rsync filter SkyPilot applies when it uploads ``src`` as a workdir.

    Mirrors ``sky.utils.command_runner.CommandRunner._rsync`` with ``up=True``: SkyPilot reads a
    ``.skyignore`` *instead of* the ``.gitignore`` files when ``src`` has one, and adds
    ``.git/info/exclude`` only on the ``.gitignore`` branch. Both are per-directory merges, with
    rsync's semantics rather than git's (a ``!`` re-include does not re-include anything).
    """
    resolved = Path(src).expanduser().resolve()
    if (resolved / _SKY_IGNORE_FILE).exists():
        return [f"--filter=dir-merge,- {_SKY_IGNORE_FILE}"]
    args = [f"--filter=dir-merge,- {_GIT_IGNORE_FILE}"]
    if (resolved / _GIT_EXCLUDE).exists():
        args.append(f"--exclude-from={resolved / _GIT_EXCLUDE}")
    return args


def _rsync_literal(text: str) -> str:
    """``text`` as an rsync pattern that matches only itself. rsync reads backslash escapes only
    in a pattern holding a wildcard character, so escape exactly when one is present."""
    return re.sub(r"([\\*?\[])", r"\\\1", text) if re.search(r"[*?\[]", text) else text


def _repo_relative(path: Path, repo: Path) -> str | None:
    """``path`` relative to the work-tree root ``repo``, or ``None`` when it lies outside."""
    try:
        rel = Path(path).resolve().relative_to(repo)
    except ValueError:
        return None
    return None if rel == Path(".") else rel.as_posix()


def _snapshot_excludes(home: Path, repo: Path, dest: Path) -> list[str]:
    """Keep the snapshots out of each other when the job store lives inside the repo and the
    ignore files do not already leave it out (``lab init``'s do) — else each snapshot would copy
    every in-flight one, and the one being written. They did not exist before snapshots did, so
    leaving them out changes nothing SkyPilot used to upload."""
    dirs = {p.resolve() for p in Path(home).glob(f"*/{SNAPSHOT_DIRNAME}")} | {dest.resolve()}
    rels = sorted(r for d in dirs if (r := _repo_relative(d, repo)) is not None)
    return [f"--exclude=/{_rsync_literal(rel)}/" for rel in rels]


def take_snapshot(src: Path, dest: Path, *, extra_args: Sequence[str] = ()) -> None:
    """Copy what SkyPilot would upload from ``src`` into ``dest`` (a real copy, links kept as
    links, exactly as SkyPilot's ``rsync -a`` would carry them)."""
    rsync = shutil.which("rsync")
    if rsync is None:
        raise SnapshotError(
            "rsync is not installed — SkyPilot uploads a workdir with rsync, so a SkyPilot job "
            "cannot launch without it"
        )
    src = Path(src).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        rsync, "-a", "--no-owner", "--no-group", *upload_filter_args(src), *extra_args,
        f"{src}/", f"{dest}/",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in _RSYNC_OK:
        reason = (proc.stderr or "").strip().splitlines()
        raise SnapshotError(
            f"rsync exited {proc.returncode}" + (f": {reason[-1]}" if reason else "")
        )


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env
    )
    if proc.returncode != 0:
        command = next((a for a in args if not a.startswith("-")), "")
        reason = (proc.stderr or "").strip().splitlines()
        raise SnapshotError(
            f"git {command} failed" + (f": {reason[0]}" if reason else f" (exit {proc.returncode})")
        )
    return proc.stdout


def _entries(root: Path) -> dict[str, Path]:
    """Files and symlinks under ``root`` by relative path; directories are only containers."""
    out: dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        links = [d for d in dirnames if (base / d).is_symlink()]  # listed, never descended
        for name in [*filenames, *links]:
            out[(base / name).relative_to(root).as_posix()] = base / name
    return out


def _same(recorded: Path, snapped: Path) -> bool:
    if recorded.is_symlink() or snapped.is_symlink():
        return (
            recorded.is_symlink()
            and snapped.is_symlink()
            and os.readlink(recorded) == os.readlink(snapped)
        )
    return snapped.is_file() and filecmp.cmp(recorded, snapped, shallow=False)


def verify_snapshot(
    repo: Path,
    snapshot: Path,
    *,
    commit: str,
    diff_tarball: Path | None,
    skip: Sequence[str] = (),
) -> list[str]:
    """Where ``snapshot`` departs from the code the manifest records; empty when it matches.

    The record is rebuilt as a checkout of ``commit`` (``read-tree`` + ``checkout-index`` into a
    temporary index, so the user's own index is never touched, and so ``export-ignore`` /
    ``export-subst`` attributes cannot make it differ from a working tree the way ``git archive``
    would) with ``apply_diff`` on top. Three ways to depart, each named in the result:

    * ``changed`` — a recorded file whose snapshot copy differs (content, or link target);
    * ``deleted`` — a recorded file missing from the snapshot *and* from the tree. Missing from
      the snapshot alone is not a departure: SkyPilot's filter leaves out tracked files that the
      ignore files list, and it would not have uploaded them either;
    * ``restored`` / ``appeared`` — a file the snapshot carries that the record says is absent:
      deleted by the recorded diff, or untracked and not ignored. Ignored files, ``.git`` and
      submodule contents are not part of the record and are not judged (git classifies the
      snapshot with its own ignore rules, read from the snapshot's ignore files).

    Paths under ``skip`` (the job store, when it lives inside the repo) are the lab's own
    bookkeeping and change during every submit; they are never judged.

    A check, not a proof: a file deleted after the capture and recreated after the copy would
    pass. It exists for the window between the two, which is the length of one submit.
    """

    def judged(rel: str) -> bool:
        return not any(rel == p or rel.startswith(p + "/") for p in skip)

    repo = Path(repo).resolve()
    git_dir = _git(repo, "rev-parse", "--absolute-git-dir").strip()
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix="lab-workdir-check-") as td:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(td) / "index")}
        expected = Path(td) / "expected"
        expected.mkdir()
        _git(repo, "read-tree", commit, env=env)
        _git(repo, "checkout-index", "--all", "--force", f"--prefix={expected}/", env=env)
        if diff_tarball is not None:
            apply_diff(diff_tarball, expected)
        recorded = {rel: p for rel, p in _entries(expected).items() if judged(rel)}

        for rel in sorted(recorded):
            snapped = snapshot / rel
            if os.path.lexists(snapped):
                if not _same(recorded[rel], snapped):
                    problems.append(f"{rel} (changed)")
            elif not os.path.lexists(repo / rel):
                problems.append(f"{rel} (deleted)")

        for line in _git(repo, "ls-files", "-z", "--stage", env=env).split("\0"):
            if not line:
                continue
            meta, _, rel = line.partition("\t")
            if meta.split(" ")[0] == "160000":  # a submodule: its contents are not recorded
                continue
            if judged(rel) and rel not in recorded and os.path.lexists(snapshot / rel):
                problems.append(f"{rel} (restored)")

        others = _git(
            snapshot, f"--git-dir={git_dir}", f"--work-tree={snapshot}",
            "ls-files", "-z", "--others", "--exclude-standard", env=env,
        )
        problems += [
            f"{rel} (appeared)"
            for rel in others.split("\0")
            if rel and judged(rel) and rel not in recorded
        ]
    return problems


def _tree_bytes(root: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def freeze_workdir(store: JobStore, manifest: JobManifest, repo: Path) -> Path | None:
    """Snapshot what SkyPilot would upload from ``repo`` for this job, checked against the
    manifest's code. Returns the snapshot, or ``None`` when ``repo`` is not the root of a live
    git work tree (an extracted bundle), which launches as it always has.

    Raises :class:`SnapshotError` when the copy cannot be made or does not match the record.
    """
    repo = Path(repo).resolve()
    root = git_work_tree(repo)
    if root is None or root.resolve() != repo:
        return None
    dest = snapshot_dir(store, manifest.job_id)
    take_snapshot(repo, dest, extra_args=_snapshot_excludes(store.home, repo, dest))
    diff: Path | None = None
    if manifest.code.git_dirty:
        # `Lab.submit` captures into the run dir and keeps that copy even when `diff_ref` names
        # the R2 mirror, so the check never needs the network.
        diff = store.job_dir(manifest.job_id) / "code_diff.tar.gz"
        if not diff.is_file():
            raise SnapshotError(
                "the manifest records a dirty tree but its code_diff.tar.gz is not in the run "
                "dir, so the snapshot cannot be checked against it"
            )
    home = _repo_relative(store.home, repo)
    problems = verify_snapshot(
        repo, dest, commit=manifest.code.git_commit, diff_tarball=diff,
        skip=(home,) if home is not None else (),
    )
    if problems:
        shown = ", ".join(problems[:10])
        if len(problems) > 10:
            shown += f" and {len(problems) - 10} more"
        raise SnapshotError(
            "the code SkyPilot would upload is not the code the manifest records (FR-B1): "
            f"{shown} — most likely edited while the job was being submitted. Nothing was "
            "launched; resubmit once the tree is settled"
        )
    size = _tree_bytes(dest)
    if size > SNAPSHOT_WARN_BYTES:
        print(
            f"[lab] the workdir snapshot for {manifest.job_id} is {size / 1024**2:.0f} MB, and "
            "SkyPilot uploads all of it to the box; list large files in .skyignore to keep "
            "them home",
            file=sys.stderr,
        )
    return dest


def _make_writable(func: object, path: str, exc: BaseException) -> None:
    """rmtree's retry for a read-only directory copied in with ``rsync -a``'s permissions."""
    try:
        for p in (os.path.dirname(path), path):
            if os.path.isdir(p) and not os.path.islink(p):
                os.chmod(p, os.stat(p).st_mode | stat.S_IRWXU)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)
    except OSError:
        pass


def discard_snapshot(store: JobStore, job_id: str) -> None:
    """Delete the job's snapshot. Idempotent and never raises: cleaning up must not turn a
    finished job into a failed one, and a leftover copy costs disk, not correctness."""
    path = snapshot_dir(store, job_id)
    if not os.path.lexists(path):
        return
    try:
        shutil.rmtree(path, onexc=_make_writable)
    except OSError as e:
        print(f"[lab] could not remove the workdir snapshot {path}: {e}", file=sys.stderr)


def launch_workdir(store: JobStore, job_id: str) -> Path:
    """The workdir every launch attempt of this job uploads: its snapshot when one was taken,
    else the supervisor's cwd (a bundle tree, or a job submitted before snapshots existed).

    A snapshot that was taken and is now gone raises rather than falling back — falling back
    would upload the live tree, which is the bug this module exists to fix.
    """
    recorded = store.read_runtime(job_id).get(RUNTIME_KEY)
    if not recorded:
        return Path.cwd()
    path = Path(recorded)
    if not path.is_dir():
        raise SnapshotError(
            f"the workdir snapshot taken at submit is gone ({path}); refusing to upload the live "
            "working tree in its place (FR-B1) — resubmit"
        )
    return path
