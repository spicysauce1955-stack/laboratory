"""The workdir a SkyPilot job uploads, frozen at submit (FR-B1).

SkyPilot rsyncs a task's ``workdir`` only once provisioning has finished — minutes after submit
(13 in the measured case), and again on every launch attempt. The supervisor used to hand it the
*live* working tree, so a job ran whatever the tree held by then while its manifest recorded the
commit and ``code_diff.tar.gz`` captured at submit: F3's job ``20261217-…-fc2557`` ran four tests
written during its own provisioning, and nothing recorded them.

So :meth:`SkyPilotBackend.submit` now copies what SkyPilot would upload into
``~/.lab/workdirs/<runs-dir key>/<job_id>/`` before the supervisor starts, checks the copy against
the recorded code, and every launch attempt uploads that copy. Five properties, each with its
reason:

* **Outside the work tree.** Anything that scans the project would otherwise see a full copy of
  it per job in flight: ``capture_diff`` and ``lab register``'s bundle (untracked files, so every
  later ``code_diff.tar.gz`` grew by a copy, or crashed on its ``.git``), a bare ``pytest``
  (collecting each copy's tests), ``mypy .``, ``grep -r``. User-global like the event ledger and
  the job index, keyed by the job store so two checkouts never meet; ``LAB_WORKDIRS_DIR``
  overrides. The path is recorded in ``_runtime.json`` and every cleanup reads it from there.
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
  The copy is taken once more first (a file caught mid-write settles), and a refusal says whether
  it was a race or a tree git cannot rebuild from its own record, which no resubmit would fix.
* **Short-lived.** Once provisioning returns SkyPilot has synced, so the supervisor deletes the
  copy then, and again on every way out; a status read that finds the job terminal deletes it
  too (a supervisor that was SIGKILLed never got to).

Only a live git work tree is snapshotted. The scheduler and ``lab confirm`` launch from a bundle
extracted from the registration's own tarball (a plain directory, written once, never edited by
anyone), which already is the recorded code; those launch exactly as before.
"""

from __future__ import annotations

import filecmp
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from lab.manifest import apply_diff, capture_diff, git_work_tree
from lab.models import JobManifest
from lab.store import JobStore

DEFAULT_ROOT = "~/.lab/workdirs"
"""Where snapshots live, beside the other user-global ``~/.lab`` state (``LAB_WORKDIRS_DIR``
overrides, blank means unset). Never inside a work tree: see the module docstring."""

RUNTIME_KEY = "workdir_snapshot"
"""The ``_runtime.json`` field naming the snapshot, written *before* the copy starts. Its presence
is what tells the supervisor that a snapshot was taken, so a missing directory fails the launch
instead of quietly uploading the live tree in its place; and it is the only way any cleanup finds
the copy (the location depends on the environment, which a later process need not share)."""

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


def workdirs_root() -> Path:
    """Where snapshots go, always absolute: a relative ``LAB_WORKDIRS_DIR`` is resolved against
    this process's cwd. Recorded as given, it was read against whatever cwd came later (git's
    check of the copy, the supervisor, a ``lab status`` elsewhere), and :func:`discard_snapshot`
    never deletes a relative recorded path, so every such copy stayed on disk (final review)."""
    override = (os.environ.get("LAB_WORKDIRS_DIR") or "").strip()
    return (Path(override) if override else Path(DEFAULT_ROOT)).expanduser().resolve()


def snapshot_dir(store: JobStore, job_id: str) -> Path:
    """Where a new snapshot for this job goes. Keyed by the job store (the same key as
    ``lab.openshift.objects.runs_dir_hash``, which cannot be imported from here without a
    cycle), so job ids from two checkouts never share a directory. Only :func:`freeze_workdir`
    calls this; everything after reads the recorded path."""
    key = hashlib.sha256(str(store.home.resolve()).encode()).hexdigest()[:16]
    return workdirs_root() / key / job_id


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


def _repo_relative(path: Path, repo: Path) -> str | None:
    """``path`` relative to the work-tree root ``repo``, or ``None`` when it lies outside."""
    try:
        rel = Path(path).resolve().relative_to(repo)
    except ValueError:
        return None
    return None if rel == Path(".") else rel.as_posix()


def take_snapshot(src: Path, dest: Path) -> None:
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
        rsync, "-a", "--no-owner", "--no-group", *upload_filter_args(src), f"{src}/", f"{dest}/",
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
    bookkeeping, written between the capture and the copy of every submit (this job's manifest
    and diff): where the ignore files do not leave the store out, judging it would refuse every
    submit. They are never judged.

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


_LASTING_CAUSES = (
    "a sparse checkout, skip-worktree or assume-unchanged files, Git LFS files left as pointers, "
    "or line-ending/filter conversion (core.autocrlf, .gitattributes eol/filter)"
)


def _listed(problems: list[str]) -> str:
    shown = ", ".join(problems[:10])
    return shown + (f" and {len(problems) - 10} more" if len(problems) > 10 else "")


def _tree_as_recorded_now(repo: Path, snapshot: Path, skip: Sequence[str]) -> list[str] | None:
    """Check ``snapshot`` against what ``Lab.submit`` would record for ``repo`` *now* (HEAD plus
    a fresh ``capture_diff``): ``[]`` when they agree, the departures when they do not, ``None``
    when the tree cannot be captured at all. Only ever run on a copy that already failed against
    the manifest's record, to tell which of two causes it was."""
    try:
        head = _git(repo, "rev-parse", "HEAD").strip()
        with tempfile.TemporaryDirectory(prefix="lab-workdir-recapture-") as td:
            diff = capture_diff(repo, Path(td))
            return verify_snapshot(
                repo, snapshot, commit=head, diff_tarball=Path(diff) if diff else None, skip=skip
            )
    except Exception:  # noqa: BLE001 — a diagnosis that cannot run leaves the refusal standing
        return None


def _mismatch(problems: list[str], now: list[str] | None) -> SnapshotError:
    """The refusal, diagnosis first (the manifest keeps 300 characters of it).

    ``now`` is the copy checked against the tree as git records it *now*. Agreeing with that
    while disagreeing with the manifest means the tree changed under the submit: a race, and a
    resubmit records the new state. Disagreeing with both means git's record of this tree cannot
    rebuild it, so every resubmit would be refused the same way — saying "resubmit" there sends
    the user round a loop that never ends.
    """
    if now:
        return SnapshotError(
            "not an edit during submit: this tree cannot be rebuilt from its own git record, so "
            f"resubmitting fails the same way (FR-B1). Likely {_LASTING_CAUSES}. Differs from "
            f"the record: {_listed(problems)}"
        )
    return SnapshotError(
        "the tree changed while the job was being submitted, so the code SkyPilot would upload "
        "is not the code the manifest records (FR-B1); resubmit once it is settled. Differs "
        f"from the record: {_listed(problems)}"
    )


def freeze_workdir(store: JobStore, manifest: JobManifest, repo: Path) -> Path | None:
    """Snapshot what SkyPilot would upload from ``repo`` for this job, checked against the
    manifest's code. Returns the snapshot, or ``None`` when ``repo`` is not the root of a live
    git work tree (an extracted bundle), which launches as it always has.

    The snapshot's path is recorded (:data:`RUNTIME_KEY`) before the copy starts, so a submit
    cut short anywhere after this point leaves a record :func:`discard_snapshot` can act on.

    Raises :class:`SnapshotError` when the copy cannot be made or does not match the record.
    The caller deletes the copy (:func:`discard_snapshot`) on any way out but a return.
    """
    repo = Path(repo).resolve()
    root = git_work_tree(repo)
    if root is None or root.resolve() != repo:
        return None
    dest = snapshot_dir(store, manifest.job_id)
    if _repo_relative(dest, repo) is not None:
        raise SnapshotError(
            f"the workdir snapshot would land inside the work tree ({dest}), where every tool "
            "that scans the project would see it; point LAB_WORKDIRS_DIR outside it"
        )
    store.write_runtime(manifest.job_id, **{RUNTIME_KEY: str(dest)})
    # Owner-only: a copy carries whatever the upload does, `.env` included where a `.skyignore`
    # does not list it, and outside the repo it no longer sits behind the repo's own permissions.
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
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
    skip = (home,) if home is not None else ()
    problems: list[str] = []
    for _attempt in range(2):  # once more on a mismatch: a file caught mid-write settles
        _remove_tree(dest)
        take_snapshot(repo, dest)
        problems = verify_snapshot(
            repo, dest, commit=manifest.code.git_commit, diff_tarball=diff, skip=skip
        )
        if not problems:
            break
    if problems:
        raise _mismatch(problems, _tree_as_recorded_now(repo, dest, skip))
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


def _remove_tree(path: Path) -> None:
    if os.path.lexists(path):
        shutil.rmtree(path, onexc=_make_writable)


def discard_snapshot(store: JobStore, job_id: str) -> None:
    """Delete the job's snapshot, wherever its submit recorded it. Idempotent and never raises:
    cleaning up must not turn a finished job into a failed one, and a leftover copy costs disk,
    not correctness.

    The path is read, never recomputed: ``LAB_WORKDIRS_DIR`` in a later shell (a ``lab status``,
    the supervisor) need not be what it was at submit. It is deleted only when it is named for
    this job — a recorded path is still a path read from a file, and this is an ``rmtree``.
    """
    try:
        recorded = store.read_runtime(job_id).get(RUNTIME_KEY)
    except Exception:  # noqa: BLE001 — an unreadable runtime file must not fail a status read
        return
    if not recorded:
        return
    path = Path(recorded)
    if not path.is_absolute() or path.name != job_id or not os.path.lexists(path):
        return
    try:
        _remove_tree(path)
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
