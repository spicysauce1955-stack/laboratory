"""`lab.fleet.bundle.build_bundle`: the tree a fleet run ships to every machine is exactly what its
`CodeRef` reproduces (git archive of the commit + the captured diff), never the live working tree."""

import hashlib
import subprocess
import tarfile
from pathlib import Path

import pytest
from fakes.fake_s3 import FakeS3

from lab.fleet.bundle import build_bundle
from lab.manifest import capture_diff, current_commit
from lab.models import CodeRef
from lab.storage import R2Store


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a committed\n")
    (repo / "gone.txt").write_text("deleted later\n")
    (repo / "pkg").mkdir()
    (repo / "pkg" / "run.py").write_text("print('hi')\n")
    (repo / "pkg" / "run.py").chmod(0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _contents(tar_path: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(tar_path) as t:
        for m in t.getmembers():
            if m.isfile():
                f = t.extractfile(m)
                assert f is not None
                out[m.name.removeprefix("./")] = f.read()
    return out


def test_bundle_reproduces_dirty_tree(tmp_path: Path):
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("a modified\n")
    (repo / "gone.txt").unlink()
    (repo / "new.txt").write_text("untracked\n")
    (repo / "runs").mkdir()
    (repo / "runs" / "junk.txt").write_text("a previous run's output\n")
    diff = capture_diff(repo, tmp_path / "job")
    assert diff is not None
    code = CodeRef(git_commit=current_commit(repo), git_dirty=True, diff_ref=diff)

    # The live tree moves on after the snapshot: the bundle must not see it.
    (repo / "a.txt").write_text("edited after the snapshot\n")
    (repo / "later.txt").write_text("not in the snapshot\n")

    out = build_bundle(repo, code, tmp_path / "out")
    assert out.parent == tmp_path / "out" and out.name.endswith(".tar.gz")
    files = _contents(out)
    assert files == {
        "a.txt": b"a modified\n",
        "new.txt": b"untracked\n",
        "pkg/run.py": b"print('hi')\n",
    }
    with tarfile.open(out) as t:
        run_py = t.getmember("pkg/run.py")
        assert run_py.mode & 0o111, "the executable bit survives"


def test_bundle_of_a_clean_historical_commit(tmp_path: Path):
    repo = _repo(tmp_path)
    first = current_commit(repo)
    (repo / "a.txt").write_text("second commit\n")
    _git(repo, "commit", "-qam", "two")
    out = build_bundle(repo, CodeRef(git_commit=first), tmp_path / "out")
    files = _contents(out)
    assert files["a.txt"] == b"a committed\n"
    assert set(files) == {"a.txt", "gone.txt", "pkg/run.py"}


def test_bundle_excludes_committed_runs_dir(tmp_path: Path):
    repo = _repo(tmp_path)
    (repo / "runs").mkdir()
    (repo / "runs" / "tracked.txt").write_text("someone committed runs/\n")
    (repo / "pkg" / "runs").mkdir()
    (repo / "pkg" / "runs" / "keep.txt").write_text("a nested runs/ is code\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "runs")
    files = _contents(build_bundle(repo, CodeRef(git_commit=current_commit(repo)), tmp_path / "o"))
    assert "runs/tracked.txt" not in files
    assert "pkg/runs/keep.txt" in files


def test_bundle_is_deterministic_and_sorted(tmp_path: Path):
    repo = _repo(tmp_path)
    (repo / "b.txt").write_text("untracked\n")
    diff = capture_diff(repo, tmp_path / "job")
    code = CodeRef(git_commit=current_commit(repo), git_dirty=True, diff_ref=diff)
    one = build_bundle(repo, code, tmp_path / "one")
    two = build_bundle(repo, code, tmp_path / "two")
    assert hashlib.sha256(one.read_bytes()).digest() == hashlib.sha256(two.read_bytes()).digest()
    with tarfile.open(one) as t:
        names = [m.name for m in t.getmembers()]
        assert all(m.uid == 0 and m.gid == 0 for m in t.getmembers())
    assert names == sorted(names)


def test_bundle_refuses_a_dirty_coderef_without_its_diff(tmp_path: Path):
    repo = _repo(tmp_path)
    commit = current_commit(repo)
    with pytest.raises(ValueError, match="diff"):
        build_bundle(repo, CodeRef(git_commit=commit, git_dirty=True), tmp_path / "o")
    with pytest.raises(ValueError, match="diff"):
        build_bundle(
            repo,
            CodeRef(git_commit=commit, git_dirty=True, diff_ref=str(tmp_path / "missing.tar.gz")),
            tmp_path / "o",
        )
    with pytest.raises(ValueError, match="commit"):
        build_bundle(repo, CodeRef(git_commit="0" * 40), tmp_path / "o")


def test_bundle_reads_an_r2_diff_ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("dirty via r2\n")
    diff = capture_diff(repo, tmp_path / "job")
    assert diff is not None
    fake = FakeS3()
    fake.blobs["20261217-120000-abcdef/code_diff.tar.gz"] = Path(diff).read_bytes()
    store = R2Store("https://r2.fake.test", "lab-artifacts", client=fake)
    monkeypatch.setattr(R2Store, "from_env", classmethod(lambda cls: store))
    code = CodeRef(
        git_commit=current_commit(repo), git_dirty=True,
        diff_ref="r2://lab-artifacts/20261217-120000-abcdef/code_diff.tar.gz",
    )
    Path(diff).unlink()
    files = _contents(build_bundle(repo, code, tmp_path / "out"))
    assert files["a.txt"] == b"dirty via r2\n"
