"""SkyPilot jobs upload the code frozen at submit, not the live tree at launch (FR-B1).

The bug, as measured (F3, job ``20261217-…-fc2557``): the supervisor built every task with
``workdir=Path.cwd()``, the *live* working tree, and SkyPilot rsyncs a workdir only once
provisioning has finished — 13 minutes after submit in that case. The job ran four tests that
were written during its provisioning, while its manifest recorded the commit and
``code_diff.tar.gz`` captured at submit, which do not contain them. Nothing failed; the
provenance was simply wrong. Every launch attempt (rotation, transient retries) widened the
window.

Hermetic: ``sky`` is a fake module and the supervisor is never spawned; the only real tools
used are git and rsync, on throwaway repos under ``tmp_path``. The ignore-rule test uses
SkyPilot's own rsync code (``LocalProcessCommandRunner``) as the oracle, so what the snapshot
keeps is asserted against what SkyPilot would upload, not against our reading of it.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import types
from pathlib import Path
from typing import Any

import pytest
from core_fixtures import make_repo
from helpers import PYTHON

import lab.backends.skypilot as sky_backend
import lab.core as core_mod
import lab.sky_runner as runner_mod
from lab import placement as P
from lab._util import process_start_time
from lab.backends.skypilot import ProvisionTimeout, SkyPilotBackend
from lab.core import Lab, LabError
from lab.manifest import apply_diff
from lab.models import JobSpec, JobState, ResourceRequest
from lab.store import JobStore


# --------------------------------------------------------------------------------------------
# Fixtures: a SkyPilot lab over a throwaway repo, with the supervisor captured, not spawned
# --------------------------------------------------------------------------------------------


def _sky_lab(repo: Path) -> Lab:
    home = repo / "runs"
    return Lab(backend=SkyPilotBackend(home=home, repo=repo), repo=repo, home=home)


class _NotSpawned:
    """Stands in for the supervisor's ``Popen``: alive (``poll() is None``) under our own pid."""

    def __init__(self) -> None:
        self.pid = os.getpid()

    def poll(self) -> int | None:
        return None


def _capture_spawn(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record the supervisor's argv instead of starting it. Only ``skypilot``'s own name for the
    module is replaced, so git and rsync (and everything else) still run for real."""
    spawned: list[list[str]] = []

    def _popen(argv: list[str], **kw: Any) -> _NotSpawned:
        spawned.append(list(argv))
        return _NotSpawned()

    monkeypatch.setattr(
        sky_backend, "subprocess", types.SimpleNamespace(Popen=_popen, STDOUT=subprocess.STDOUT)
    )
    monkeypatch.setattr(sky_backend, "_register_supervisor", lambda *a, **k: None)
    return spawned


def _res(**kw: Any) -> ResourceRequest:
    return ResourceRequest(cloud="vast", accelerators="RTX4090:1", timeout="10m", **kw)


def _submit(lab: Lab, command: str = "python main.py", **res: Any) -> str:
    return lab.submit(JobSpec(command=command, resources=_res(**res)), preflight=False)


def _snapshot(lab: Lab, job_id: str) -> Path:
    """Where the submit put the job's snapshot, as recorded (it is never inside the repo)."""
    return Path(lab.store.read_runtime(job_id)["workdir_snapshot"])


def _workdirs() -> Path:
    return Path(os.environ["LAB_WORKDIRS_DIR"])  # tmp, per test (conftest)


def _tree(root: Path) -> dict[str, tuple[str, bytes | str]]:
    """Every file and symlink under ``root`` (``.git`` left out), by relative path."""
    out: dict[str, tuple[str, bytes | str]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            filenames = [f for f in filenames if f != ".git"]
        for name in [*filenames, *(d for d in dirnames if (Path(dirpath) / d).is_symlink())]:
            p = Path(dirpath) / name
            rel = (rel_dir / name).as_posix()
            out[rel] = ("link", os.readlink(p)) if p.is_symlink() else ("file", p.read_bytes())
    return out


# --------------------------------------------------------------------------------------------
# A fake ``sky`` for the supervisor (the slice the launch and run paths touch)
# --------------------------------------------------------------------------------------------


class _FakeSky(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("sky")
        self.launches: list[str] = []
        self.on_queue: list[Any] = []

    def launch(self, task: Any, cluster_name: str, **kw: Any) -> str:
        self.launches.append(cluster_name)
        return f"req-{len(self.launches)}"

    def api_cancel(self, request_id: Any) -> None:
        return None

    def stream_and_get(self, request_id: Any) -> tuple[int, Any]:
        return 1, types.SimpleNamespace(
            launched_resources=types.SimpleNamespace(
                use_spot=False, instance_type="1x-RTX_4090-32-65536", region="Maryland, US, NA",
                zone=None,
            )
        )

    def tail_logs(self, *a: Any, **k: Any) -> None:
        return None

    def get(self, x: Any) -> Any:
        return x

    def queue(self, cluster: str, skip_finished: bool = False) -> Any:
        for hook in self.on_queue:
            hook()
        return [{"job_id": 1, "status": types.SimpleNamespace(name="SUCCEEDED")}]

    def status(self, *a: Any, **k: Any) -> Any:
        return []


def _install(
    monkeypatch: pytest.MonkeyPatch,
    sky: _FakeSky,
    *,
    timeouts: int = 0,
    build_task: Any = None,
) -> None:
    """Wire the fake sky and the seams ``run_job`` would otherwise take to a real cloud."""
    attempts = {"n": 0}

    def _provision(sky_mod: Any, request_id: Any, *, timeout_s: float) -> tuple[Any, Any]:
        attempts["n"] += 1
        if attempts["n"] <= timeouts:
            raise ProvisionTimeout(f"provisioning did not complete within {timeout_s:.0f}s")
        return sky_mod.stream_and_get(request_id)

    def _teardown(sky_mod: Any, cluster: str, st: Any, jid: str, cloud: str = "vast", **kw: Any):
        st.update_manifest(jid, teardown_status="succeeded")
        return True

    monkeypatch.setitem(sys.modules, "sky", sky)
    monkeypatch.setattr(runner_mod, "build_task", build_task or (lambda *a, **k: "task"))
    monkeypatch.setattr(runner_mod, "provision_with_watchdog", _provision)
    monkeypatch.setattr(runner_mod, "tear_down_and_record", _teardown)
    monkeypatch.setattr(runner_mod, "resolve_cost", lambda *a, **k: runner_mod.CostInfo())
    monkeypatch.setattr(runner_mod, "_rsync_down", lambda *a, **k: None)
    monkeypatch.setattr(runner_mod, "r2_enabled", lambda: False)
    monkeypatch.setattr(runner_mod, "confirm_success", lambda final, out: final)
    monkeypatch.setattr(runner_mod, "vast_machine_id", lambda cluster, client=None: "41234")
    monkeypatch.setattr(runner_mod, "vast_balance", lambda *a, **k: None)
    monkeypatch.setattr(P, "affordable_under_cap", lambda res, a: True)


# --------------------------------------------------------------------------------------------
# The brief's four
# --------------------------------------------------------------------------------------------


def test_skypilot_workdir_is_snapshot_taken_at_submit(tmp_path, monkeypatch):
    """Edits made after submit returns never reach the box, on any launch attempt."""
    repo = make_repo(tmp_path, {"main.py": "print('committed')\n"})
    (repo / "main.py").write_text("print('dirty at submit')\n")
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)
    # A pool and one dead offer: two launch attempts, so "every attempt" is more than one.
    job_id = _submit(lab, accelerator_pool="RTX3090:1")

    # The window the bug lived in: the researcher keeps working while the job provisions.
    (repo / "main.py").write_text("print('edited during provisioning')\n")
    (repo / "test_written_later.py").write_text("def test_x():\n    pass\n")

    seen: list[tuple[Path, str, bool]] = []

    def _build_task(manifest: Any, workdir: Path, *, memo: Any = None) -> str:
        wd = Path(workdir)
        seen.append((wd, (wd / "main.py").read_text(), (wd / "test_written_later.py").exists()))
        return "task"

    sky = _FakeSky()
    _install(monkeypatch, sky, timeouts=1, build_task=_build_task)

    assert runner_mod.run_job(lab.store.job_dir(job_id)) == 0

    assert len(sky.launches) == 2 and len(seen) == 2
    for workdir, main_py, later_exists in seen:
        assert workdir == _snapshot(lab, job_id)
        assert main_py == "print('dirty at submit')\n"
        assert later_exists is False


def test_snapshot_matches_recorded_code(tmp_path, monkeypatch):
    """The snapshot is exactly ``git archive <sha>`` + ``apply_diff(code_diff)``: modified,
    deleted, untracked and symlinked files all as the manifest records them."""
    repo = make_repo(
        tmp_path,
        {"main.py": "x = 1\n", "lib/gone.py": "gone\n", "lib/kept.py": "kept\n", "t.txt": "t\n"},
    )
    (repo / "main.py").write_text("x = 2\n")  # modified, tracked
    (repo / "lib" / "gone.py").unlink()  # deleted, tracked
    (repo / "lib" / "new.py").write_text("new = 1\n")  # untracked, not ignored
    os.symlink("t.txt", repo / "link")  # untracked symlink
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    job_id = _submit(lab)

    m = lab.store.read_manifest(job_id)
    assert m.code.git_dirty is True
    expected = tmp_path / "expected"
    expected.mkdir()
    archive = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", m.code.git_commit],
        check=True, capture_output=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as t:
        t.extractall(expected, filter="data")
    apply_diff(lab.store.job_dir(job_id) / "code_diff.tar.gz", expected)

    assert _tree(_snapshot(lab, job_id)) == _tree(expected)
    assert _snapshot(lab, job_id).is_relative_to(_workdirs())
    assert not _snapshot(lab, job_id).is_relative_to(repo)


def _sky_oracle(repo: Path, dest: Path) -> None:
    """What SkyPilot itself uploads from ``repo``: its own rsync code, run locally."""
    from sky.utils.command_runner import LocalProcessCommandRunner

    LocalProcessCommandRunner().rsync(str(repo), str(dest), up=True, stream_logs=False)


@pytest.mark.parametrize("skyignore", [False, True], ids=["gitignore", "skyignore"])
def test_snapshot_respects_ignore_rules(tmp_path, monkeypatch, skyignore):
    """The snapshot keeps exactly what SkyPilot would have uploaded from the live tree.

    Without a ``.skyignore`` SkyPilot filters by ``.gitignore``: git-ignored data and ``.env``
    stay home. With one, SkyPilot reads ONLY ``.skyignore`` — so git-ignored files it does not
    list are uploaded today and must not silently disappear, and ``.env`` stays home only
    because the ``.skyignore`` lists it.
    """
    files = {"main.py": "print(1)\n", ".gitignore": "runs/\n.env\ndata/\n*.log\n"}
    if skyignore:
        files[".skyignore"] = "runs\n.env\n.git\n"
    repo = make_repo(tmp_path, files)
    (repo / ".env").write_text("LAB_SECRET=do-not-upload\n")
    (repo / "data").mkdir()
    (repo / "data" / "inputs.bin").write_bytes(b"\x00\x01")
    (repo / "debug.log").write_text("log\n")
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    job_id = _submit(lab)

    oracle = tmp_path / "oracle"
    _sky_oracle(repo, oracle)
    snap = _snapshot(lab, job_id)
    assert _tree(snap) == _tree(oracle)
    assert (snap / ".git").exists() == (oracle / ".git").exists()
    assert not (snap / ".env").exists()  # never newly uploaded
    if skyignore:
        assert (snap / "data" / "inputs.bin").exists()  # git-ignored, uploaded as before
        assert (snap / "debug.log").exists()
        assert not (snap / ".git").exists()
    else:
        assert not (snap / "data").exists()
        assert not (snap / "debug.log").exists()


class TestSnapshotRemovedAfterTerminal:
    def test_snapshot_removed_after_terminal(self, tmp_path, monkeypatch):
        """Freed once the box is up (SkyPilot has synced by then), and gone at the end."""
        repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
        _capture_spawn(monkeypatch)
        lab = _sky_lab(repo)
        job_id = _submit(lab)
        snap = _snapshot(lab, job_id)
        assert snap.is_dir()
        assert lab.store.list_job_ids() == [job_id]  # the job store does not see it as a job

        sky = _FakeSky()
        during_run: list[bool] = []
        sky.on_queue.append(lambda: during_run.append(snap.exists()))
        _install(monkeypatch, sky)

        assert runner_mod.run_job(lab.store.job_dir(job_id)) == 0

        assert lab.store.read_manifest(job_id).status is JobState.succeeded
        assert during_run and not any(during_run)  # already gone while the job ran
        assert not snap.exists()

    def test_a_failed_launch_removes_it_too(self, tmp_path, monkeypatch):
        repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
        _capture_spawn(monkeypatch)
        lab = _sky_lab(repo)
        job_id = _submit(lab)
        _install(monkeypatch, _FakeSky(), timeouts=99)

        assert runner_mod.run_job(lab.store.job_dir(job_id)) == 1

        assert lab.store.read_manifest(job_id).status is JobState.failed
        assert not _snapshot(lab, job_id).exists()

    def test_a_dead_supervisors_job_is_cleaned_up_by_status(self, tmp_path, monkeypatch):
        """The supervisor was SIGKILLed mid-launch: the status read that finalizes the job
        removes the snapshot, since nothing else ever will."""
        repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
        _capture_spawn(monkeypatch)
        lab = _sky_lab(repo)
        job_id = _submit(lab)
        p = subprocess.Popen([PYTHON, "-c", "pass"])
        start = process_start_time(p.pid)
        p.wait()
        lab.store.update_manifest(job_id, status=JobState.running)
        lab.store.write_runtime(job_id, runner_pid=p.pid, runner_start_time=start)
        monkeypatch.setitem(sys.modules, "sky", types.ModuleType("sky"))
        monkeypatch.setattr(sky_backend, "tear_down_and_record", lambda *a, **k: True)

        assert lab.backend.status(job_id) is JobState.failed

        assert not _snapshot(lab, job_id).exists()


# --------------------------------------------------------------------------------------------
# Fail closed, and the paths that must stay as they were
# --------------------------------------------------------------------------------------------


def test_a_tree_that_changes_mid_submit_fails_closed(tmp_path, monkeypatch):
    """An edit landing between ``capture_diff`` and the snapshot would make the job run code its
    manifest does not record: refuse, before anything is launched."""
    repo = make_repo(tmp_path, {"main.py": "x = 1\n"})
    (repo / "main.py").write_text("x = 2\n")
    real_capture = core_mod.capture_diff

    def _capture_then_edit(repo_: Path, dest: Path) -> str | None:
        blob = real_capture(repo_, dest)
        (repo / "main.py").write_text("x = 3\n")
        (repo / "sneaked_in.py").write_text("y = 1\n")
        return blob

    monkeypatch.setattr(core_mod, "capture_diff", _capture_then_edit)
    spawned = _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    with pytest.raises(LabError) as err:
        _submit(lab)

    assert "main.py" in str(err.value) and "sneaked_in.py" in str(err.value)
    # A real race, and named as one: the tree as git sees it now is what was copied.
    assert "changed while the job was being submitted" in str(err.value)
    assert "resubmit" in str(err.value)
    assert spawned == []  # no supervisor: nothing was launched
    [job_id] = lab.store.list_job_ids()
    m = lab.store.read_manifest(job_id)
    assert m.status is JobState.failed
    assert "snapshot" in (m.end_reason or "")
    assert not _snapshot(lab, job_id).exists()


def test_a_missing_snapshot_fails_the_launch_instead_of_uploading_the_live_tree(
    tmp_path, monkeypatch
):
    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)
    job_id = _submit(lab)
    import shutil

    shutil.rmtree(_snapshot(lab, job_id))
    sky = _FakeSky()
    _install(monkeypatch, sky)

    assert runner_mod.run_job(lab.store.job_dir(job_id)) == 1

    assert sky.launches == []
    m = lab.store.read_manifest(job_id)
    assert m.status is JobState.failed
    assert "snapshot" in (m.end_reason or "")


def test_a_large_snapshot_warns_but_still_launches(tmp_path, monkeypatch, capsys):
    import lab.backends.sky_workdir as sky_workdir

    repo = make_repo(tmp_path, {"main.py": "print(1)\n" * 100})
    monkeypatch.setattr(sky_workdir, "SNAPSHOT_WARN_BYTES", 10)
    spawned = _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    _submit(lab)

    assert len(spawned) == 1
    err = capsys.readouterr().err
    assert "workdir" in err and ".skyignore" in err


def test_a_bundle_tree_is_launched_as_before(tmp_path, monkeypatch):
    """The scheduler (and ``lab confirm``) launch from an extracted bundle — a plain directory
    written once from the registration's own tarball, not a live tree. It is not snapshotted,
    even where it sits inside a checkout (the scheduler host's ``runs/`` usually does)."""
    from helpers import make_manifest

    repo = make_repo(tmp_path)
    bundle = repo / "runs" / "_bundles" / "reg-1"
    bundle.mkdir(parents=True)
    (bundle / "main.py").write_text("print(1)\n")
    spawned = _capture_spawn(monkeypatch)
    backend = SkyPilotBackend(home=repo / "runs", repo=bundle)
    m = make_manifest("20261217-120000-abcdef", "python main.py")
    backend.store.create(m)

    backend.submit(m)

    assert len(spawned) == 1
    assert "workdir_snapshot" not in backend.store.read_runtime(m.job_id)
    assert not _workdirs().exists() or not any(_workdirs().iterdir())


def test_the_snapshot_filter_is_skypilots(tmp_path):
    """Pinned to SkyPilot's own constants: an upgrade that changes how it filters a workdir
    upload must fail here rather than silently diverge from the snapshot."""
    import shlex

    from sky.utils import command_runner

    from lab.backends.sky_workdir import upload_filter_args

    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("")
    assert upload_filter_args(tmp_path) == [
        *shlex.split(command_runner.RSYNC_FILTER_GITIGNORE),
        *shlex.split(
            command_runner.RSYNC_EXCLUDE_OPTION.format(
                shlex.quote(str(tmp_path.resolve() / command_runner.GIT_EXCLUDE))
            )
        ),
    ]
    (tmp_path / ".skyignore").write_text(".env\n")
    assert upload_filter_args(tmp_path) == shlex.split(command_runner.RSYNC_FILTER_SKYIGNORE)


# --------------------------------------------------------------------------------------------
# Fix round 1: the copy lives outside the work tree; every way out ends the job
# --------------------------------------------------------------------------------------------


def _untracked(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
        check=True, capture_output=True, text=True,
    ).stdout
    return out.splitlines()


def test_overlapping_dirty_submits_with_runs_not_ignored_both_succeed(tmp_path, monkeypatch):
    """A sweep's shard 2 is submitted while shard 1 is still provisioning, in a project whose
    ``runs/`` is not git-ignored. With the copy inside the tree, shard 2's ``capture_diff``
    tripped over shard 1's copied ``.git`` (IsADirectoryError); without ``.git`` in it, every
    later ``code_diff.tar.gz`` (and ``lab register`` bundle) carried a full copy of the tree."""
    repo = make_repo(tmp_path, {".gitignore": ".env\n", "main.py": "print(1)\n"})
    (repo / "main.py").write_text("print('dirty')\n")
    spawned = _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    first = _submit(lab)
    second = _submit(lab)  # shard 1's snapshot still exists: nothing has provisioned

    assert len(spawned) == 2
    for job_id in (first, second):
        assert lab.store.read_manifest(job_id).status is JobState.queued
        snap = _snapshot(lab, job_id)
        assert (snap / "main.py").read_text() == "print('dirty')\n"
        assert not snap.is_relative_to(repo)
    # Nothing appeared under the work tree but the job store's own bookkeeping: no code a bare
    # `pytest`, `mypy .` or `grep -r` would find, no second `.git`.
    stray = [p for p in _untracked(repo) if p.endswith(".py") or "/.git/" in p]
    assert stray == []
    with tarfile.open(lab.store.job_dir(second) / "code_diff.tar.gz") as t:
        names = t.getnames()
    assert not [n for n in names if n.startswith("untracked/runs/") and n.endswith(".py")]


def test_cleanup_reads_the_recorded_path(tmp_path, monkeypatch):
    """The location depends on the environment; a later shell's need not match the submit's."""
    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)
    job_id = _submit(lab)
    snap = _snapshot(lab, job_id)
    assert snap.is_dir()

    monkeypatch.setenv("LAB_WORKDIRS_DIR", str(tmp_path / "somewhere-else"))
    lab.store.update_manifest(job_id, status=JobState.failed)
    lab.backend.status(job_id)

    assert not snap.exists()


def test_a_relative_workdirs_dir_is_resolved_where_the_submit_runs(tmp_path, monkeypatch):
    """Final review minor 15: a relative ``LAB_WORKDIRS_DIR`` was recorded as given, and cleanup
    acts only on an absolute recorded path (it is an ``rmtree`` of a path read from a file), so
    every such copy was left on disk; a later shell in another directory would also read it
    against its own cwd. The root is resolved against the submit's cwd before it is recorded."""
    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("LAB_WORKDIRS_DIR", "rel-workdirs")
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    job_id = _submit(lab)
    snap = _snapshot(lab, job_id)
    assert snap.is_absolute() and snap.is_dir()
    assert snap.is_relative_to(elsewhere / "rel-workdirs")

    monkeypatch.chdir(tmp_path)  # a later `lab status` from another directory
    lab.store.update_manifest(job_id, status=JobState.failed)
    lab.backend.status(job_id)
    assert not snap.exists()


def test_ctrl_c_during_the_freeze_fails_the_job_and_removes_the_copy(tmp_path, monkeypatch):
    """Interrupted mid-copy: no supervisor exists, so nothing else would ever end the job."""
    import lab.backends.sky_workdir as sky_workdir

    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    real = sky_workdir.take_snapshot

    def _interrupted(src: Path, dest: Path) -> None:
        real(src, dest)
        raise KeyboardInterrupt

    monkeypatch.setattr(sky_workdir, "take_snapshot", _interrupted)
    spawned = _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    with pytest.raises(KeyboardInterrupt):
        _submit(lab)

    assert spawned == []
    [job_id] = lab.store.list_job_ids()
    m = lab.store.read_manifest(job_id)
    assert m.status is JobState.failed
    assert "interrupted" in (m.end_reason or "") and "nothing launched" in (m.end_reason or "")
    assert not _snapshot(lab, job_id).exists()


def test_a_supervisor_that_cannot_start_fails_the_job_and_removes_the_copy(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})

    def _no_fork(argv: list[str], **kw: Any) -> Any:
        raise OSError("fork failed")

    monkeypatch.setattr(
        sky_backend, "subprocess", types.SimpleNamespace(Popen=_no_fork, STDOUT=subprocess.STDOUT)
    )
    lab = _sky_lab(repo)

    with pytest.raises(LabError, match="could not start the supervisor"):
        _submit(lab)

    [job_id] = lab.store.list_job_ids()
    m = lab.store.read_manifest(job_id)
    assert m.status is JobState.failed
    assert "fork failed" in (m.end_reason or "")
    assert not _snapshot(lab, job_id).exists()
    # Final review minor 14: nothing was launched, so nothing can be billing. Without a teardown
    # verdict `lab wait` read this job as "teardown not confirmed" and exited 6 (verify on Vast)
    # for a job that never rented anything.
    assert m.teardown_status == "succeeded"
    assert "nothing launched" in str((m.teardown_detail or {}).get("via"))


def test_a_job_that_fails_before_launch_gets_its_teardown_verdict_in_the_same_update(
    tmp_path, monkeypatch
):
    """Final review minor 14: the terminal status and ``teardown_status`` land in one manifest
    update, so no reader ever sees a failed job whose teardown is still unsettled."""
    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})

    def _no_fork(argv: list[str], **kw: Any) -> Any:
        raise OSError("fork failed")

    monkeypatch.setattr(
        sky_backend, "subprocess", types.SimpleNamespace(Popen=_no_fork, STDOUT=subprocess.STDOUT)
    )
    lab = _sky_lab(repo)
    updates: list[dict[str, Any]] = []
    real = JobStore.update_manifest

    def _spy(self: JobStore, job_id: str, **kw: Any) -> Any:
        updates.append(kw)
        return real(self, job_id, **kw)

    monkeypatch.setattr(JobStore, "update_manifest", _spy)
    with pytest.raises(LabError):
        _submit(lab)

    [terminal] = [u for u in updates if u.get("status") is JobState.failed]
    assert terminal.get("teardown_status") == "succeeded"


def test_a_copy_caught_mid_write_is_taken_again(tmp_path, monkeypatch):
    """One mismatch is not yet a refusal: the copy is retaken once and judged again."""
    import lab.backends.sky_workdir as sky_workdir

    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    real = sky_workdir.take_snapshot
    copies = {"n": 0}

    def _first_copy_torn(src: Path, dest: Path) -> None:
        real(src, dest)
        copies["n"] += 1
        if copies["n"] == 1:
            (dest / "main.py").write_text("print(")  # a half-written save

    monkeypatch.setattr(sky_workdir, "take_snapshot", _first_copy_torn)
    spawned = _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    job_id = _submit(lab)

    assert copies["n"] == 2 and len(spawned) == 1
    assert (_snapshot(lab, job_id) / "main.py").read_text() == "print(1)\n"


def _skip_worktree(repo: Path) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "update-index", "--skip-worktree", "conf.yaml"], check=True
    )
    (repo / "conf.yaml").write_text("a: 2\n")  # git does not see it: not in the diff


def _sparse(repo: Path) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "sparse-checkout", "set", "--no-cone", "/*", "!/big/"],
        check=True, capture_output=True,
    )


@pytest.mark.parametrize("make_lasting", [_skip_worktree, _sparse], ids=["skip-worktree", "sparse"])
def test_a_lasting_mismatch_is_not_called_a_race(tmp_path, monkeypatch, make_lasting):
    """A tree git cannot rebuild from its own record is refused on every resubmit, so telling
    the user it was "edited while submitting — resubmit" sends them round a loop."""
    repo = make_repo(tmp_path, {"main.py": "x = 1\n", "conf.yaml": "a: 1\n", "big/d.txt": "d\n"})
    make_lasting(repo)
    spawned = _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)

    with pytest.raises(LabError) as err:
        _submit(lab)

    msg = str(err.value)
    assert "not an edit during submit" in msg and "fails the same way" in msg
    assert "sparse checkout" in msg and "skip-worktree" in msg and "LFS" in msg
    assert "autocrlf" in msg
    assert spawned == []
    [job_id] = lab.store.list_job_ids()
    m = lab.store.read_manifest(job_id)
    assert m.status is JobState.failed and "not an edit during submit" in (m.end_reason or "")
    assert not _snapshot(lab, job_id).exists()


def test_a_missing_snapshot_is_recorded_as_a_refusal(tmp_path, monkeypatch):
    """The ledger closes a deliberate refusal ``error`` — what a ``LabError`` refusal is on the
    CLI — never ``crash``, and nothing that diagnoses a cloud's failure is consulted."""
    import shutil

    from lab.events import store as events_store

    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    _capture_spawn(monkeypatch)
    lab = _sky_lab(repo)
    job_id = _submit(lab)
    shutil.rmtree(_snapshot(lab, job_id))
    sky = _FakeSky()
    _install(monkeypatch, sky)

    def _no_cloud_diagnosis(*a: Any, **k: Any) -> Any:
        raise AssertionError("a refusal is not a launch failure")

    monkeypatch.setattr(runner_mod, "vast_balance", _no_cloud_diagnosis)
    monkeypatch.setattr(runner_mod, "_remember_capacity", _no_cloud_diagnosis)

    assert runner_mod.run_job(lab.store.job_dir(job_id)) == 1

    assert sky.launches == []
    m = lab.store.read_manifest(job_id)
    assert m.status is JobState.failed
    assert (m.end_reason or "").startswith("refused before launch: ")
    assert m.teardown_status == "succeeded"  # settled, so `lab wait` has nothing to doubt
    closes = [
        r for r in events_store.iter_records(events_store.day_files())
        if r["phase"] == "close"
    ]
    assert closes[-1]["outcome"] == "error"
    assert "snapshot taken at submit is gone" in closes[-1]["error"]["message"]


def test_default_lab_over_a_live_checkout_takes_a_snapshot(tmp_path, monkeypatch):
    """The CLI and MCP build their Lab here. Pinned so that no future caller of the backend can
    quietly go back to uploading the live tree."""
    repo = make_repo(tmp_path, {"main.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    monkeypatch.delenv("LAB_REPO_DIR", raising=False)
    spawned = _capture_spawn(monkeypatch)
    lab = core_mod.default_lab(backend="skypilot")

    job_id = _submit(lab)

    assert len(spawned) == 1
    snap = _snapshot(lab, job_id)
    assert (snap / "main.py").read_text() == "print(1)\n"
    assert not snap.is_relative_to(repo)
    from lab.backends.sky_workdir import launch_workdir

    assert launch_workdir(lab.store, job_id) == snap  # what every launch attempt uploads
