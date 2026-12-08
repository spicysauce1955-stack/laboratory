"""The committed-result layout and its verification (pure file I/O)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from lab.openshift.workload.results import (
    COMMITTED,
    RESULT_FILES_MAX,
    RESULT_JSON,
    STAGING,
    OverBytes,
    Verdict,
    attempt_dir,
    commit_staging,
    group_dir_name,
    item_dir_name,
    render_result_json,
    result_digest,
    verify_committed,
)


def staged(adir: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        p = adir / STAGING / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return adir


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_of(adir: Path) -> str:
    return sha((adir / COMMITTED / RESULT_JSON).read_bytes())


def test_commit_then_verify_round_trip(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {"r.txt": b"42\n", "sub/m.json": b"{}"})
    listing = commit_staging(adir)
    assert listing == {"r.txt": {"sha256": sha(b"42\n"), "bytes": 3},
                       "sub/m.json": {"sha256": sha(b"{}"), "bytes": 2}}
    assert not (adir / STAGING).exists() and (adir / COMMITTED / "r.txt").is_file()
    raw = (adir / COMMITTED / RESULT_JSON).read_bytes()
    assert json.loads(raw)["files"] == listing
    # P2-R20: the digest is the sha256 of result.json's exact bytes, rendered by one function
    assert render_result_json(listing) == raw
    assert result_digest(listing) == sha(raw)
    assert verify_committed(adir, sha(raw)) == Verdict(True, True, None, sha(raw), 2)
    assert verify_committed(adir, None) == Verdict(True, True, None, sha(raw), 2)  # its own


def test_an_empty_result_commits_and_verifies(tmp_path: Path) -> None:
    adir = tmp_path / "a"
    (adir / STAGING).mkdir(parents=True)
    assert commit_staging(adir) == {}
    v = verify_committed(adir, result_digest({}))
    assert v.ok and v.files == 0 and v.result_sha256 == result_digest({})


def test_truncated_file_is_not_ok_and_named(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {"r.txt": b"0123456789", "other.txt": b"x"})
    commit_staging(adir)
    (adir / COMMITTED / "r.txt").write_bytes(b"01234")
    v = verify_committed(adir, digest_of(adir))
    assert not v.ok and v.visible
    assert v.reason is not None and "r.txt" in v.reason and "other.txt" not in v.reason


def test_missing_committed_is_not_visible(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {"r.txt": b"1"})
    assert verify_committed(adir, sha(b"x")) == Verdict(False, False, "not visible yet")
    assert verify_committed(adir, None).visible is False
    assert verify_committed(tmp_path / "nowhere", None).visible is False


def test_a_digest_that_is_not_result_jsons_is_final(tmp_path: Path) -> None:
    """complete named another result: result.json on the volume pins every name, size and
    sha256, so a different digest is a different result -- final, never re-checked."""
    adir = staged(tmp_path / "a", {"r.txt": b"1"})
    commit_staging(adir)
    other = result_digest({"r.txt": {"sha256": sha(b"2"), "bytes": 1}})
    v = verify_committed(adir, other)
    assert not v.ok and v.visible and v.reason is not None and RESULT_JSON in v.reason
    assert other[:12] in v.reason


def test_a_file_beside_result_json_is_not_ok(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {"r.txt": b"1"})
    commit_staging(adir)
    (adir / COMMITTED / "planted.txt").write_bytes(b"later")
    v = verify_committed(adir, digest_of(adir))
    assert not v.ok and v.visible and v.reason is not None and "planted.txt" in v.reason


def test_a_size_that_differs_from_result_json_is_not_ok(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {"r.txt": b"1"})
    commit_staging(adir)
    listed = json.loads((adir / COMMITTED / RESULT_JSON).read_text())
    listed["files"]["r.txt"]["bytes"] = 7
    (adir / COMMITTED / RESULT_JSON).write_bytes(render_result_json(listed["files"]))
    v = verify_committed(adir, None)
    assert not v.ok and v.visible and v.reason is not None and "r.txt" in v.reason


def test_unreadable_result_json_is_not_ok(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {"r.txt": b"1"})
    commit_staging(adir)
    (adir / COMMITTED / RESULT_JSON).write_text("{not json")
    v = verify_committed(adir, None)
    assert not v.ok and v.visible and v.reason is not None and RESULT_JSON in v.reason


def test_a_result_over_the_file_limit_is_refused_before_any_file_is_read(
        tmp_path: Path) -> None:
    """RESULT_FILES_MAX holds on every accept path (P2-R20): a result.json listing more files
    is final, with the plain reason -- whatever the files hash to."""
    adir = staged(tmp_path / "a", {f"f{i}": b"x" for i in range(4)})
    commit_staging(adir)
    v = verify_committed(adir, None, max_files=3)
    assert not v.ok and v.visible
    assert v.reason == "a result holds at most 3 files; this one lists 4"
    assert verify_committed(adir, digest_of(adir), max_files=3).reason == v.reason
    assert verify_committed(adir, None, max_files=4).ok
    assert RESULT_FILES_MAX == 10_000


def test_a_result_over_the_byte_limit_is_sized_not_hashed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``max_bytes`` (P2-R26): the files found summing to more raise OverBytes from the stat
    walk, before any is read -- the caller's own size check can be stale by the time this one
    runs. At or under it, the result verifies as usual."""
    from lab.openshift.workload import results

    adir = staged(tmp_path / "a", {"a": b"x" * 600, "b": b"y" * 500})
    commit_staging(adir)
    hashed: list[Path] = []
    real = results._hash

    def spy(path: Path, *, sync: bool = False) -> tuple[str, int]:
        hashed.append(path)
        return real(path, sync=sync)

    monkeypatch.setattr(results, "_hash", spy)
    with pytest.raises(OverBytes) as e:
        verify_committed(adir, None, max_bytes=1099)
    assert e.value.total == 1100 and hashed == []
    assert verify_committed(adir, None, max_bytes=1100).ok
    assert len(hashed) == 2


def test_a_symlink_is_never_committed_or_hashed(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("admin-token")
    adir = staged(tmp_path / "a", {"r.txt": b"1"})
    os.symlink(secret, adir / STAGING / "link")
    with pytest.raises(ValueError, match="link"):
        commit_staging(adir)
    assert (adir / STAGING).is_dir() and not (adir / COMMITTED).exists()
    os.unlink(adir / STAGING / "link")
    commit_staging(adir)
    os.symlink(secret, adir / COMMITTED / "link")
    listed = json.loads((adir / COMMITTED / RESULT_JSON).read_text())
    listed["files"]["link"] = {"sha256": sha(b"admin-token"), "bytes": 11}
    (adir / COMMITTED / RESULT_JSON).write_bytes(render_result_json(listed["files"]))
    v = verify_committed(adir, digest_of(adir))
    assert not v.ok and v.visible and v.reason is not None and "link" in v.reason


def test_a_linked_committed_or_staging_dir_is_refused(tmp_path: Path) -> None:
    """A ``committed`` that is a link would have the controller walk and hash (and accept)
    files outside the attempt."""
    real = staged(tmp_path / "real", {"r.txt": b"1"})
    commit_staging(real)
    adir = tmp_path / "a"
    adir.mkdir()
    os.symlink(real / COMMITTED, adir / COMMITTED)
    v = verify_committed(adir, digest_of(real))
    assert not v.ok and v.visible and v.reason is not None and COMMITTED in v.reason
    other = tmp_path / "b"
    other.mkdir()
    os.symlink(real / COMMITTED, other / STAGING)
    with pytest.raises(ValueError, match=STAGING):
        commit_staging(other)


def test_result_json_names_are_never_opened_as_paths(tmp_path: Path) -> None:
    (tmp_path / "outside.txt").write_bytes(b"o")
    adir = staged(tmp_path / "w" / "a", {"r.txt": b"1"})
    commit_staging(adir)
    listed = json.loads((adir / COMMITTED / RESULT_JSON).read_text())
    escape = "../../../outside.txt"
    listed["files"][escape] = {"sha256": sha(b"o"), "bytes": 1}
    (adir / COMMITTED / RESULT_JSON).write_bytes(render_result_json(listed["files"]))
    v = verify_committed(adir, digest_of(adir))
    assert not v.ok and not v.visible and v.reason is not None and escape in v.reason


def test_a_listed_file_missing_from_committed_is_not_visible_yet(tmp_path: Path) -> None:
    """On an NFS-like volume a fresh directory's listing can lag its rename: a missing file is
    re-checked within the grace, not a final mismatch. An extra file still is final."""
    adir = staged(tmp_path / "a", {"r.txt": b"1", "s.txt": b"2"})
    commit_staging(adir)
    digest = digest_of(adir)
    os.rename(adir / COMMITTED / "s.txt", tmp_path / "s.txt")
    v = verify_committed(adir, digest)
    assert not v.ok and not v.visible and v.reason is not None and "s.txt" in v.reason
    os.rename(tmp_path / "s.txt", adir / COMMITTED / "s.txt")
    assert verify_committed(adir, digest).ok


def test_commit_refuses_a_reserved_name_and_never_overwrites(tmp_path: Path) -> None:
    adir = staged(tmp_path / "a", {RESULT_JSON: b"{}"})
    with pytest.raises(ValueError, match=RESULT_JSON):
        commit_staging(adir)
    adir2 = staged(tmp_path / "b", {"r.txt": b"1"})
    commit_staging(adir2)
    staged(adir2, {"r.txt": b"2"})
    with pytest.raises(OSError):
        commit_staging(adir2)
    assert (adir2 / COMMITTED / "r.txt").read_bytes() == b"1"


def test_item_dir_name_is_stable_unique_and_path_safe(tmp_path: Path) -> None:
    assert item_dir_name("g1/p1") == item_dir_name("g1/p1")
    assert item_dir_name("a/b") != item_dir_name("a_b")
    h = hashlib.sha256(b"a/b").hexdigest()[:16]
    assert item_dir_name("a/b") == f"{h}-a_b"
    for key in ["../x", "..", ".", "/etc/passwd", "a\x00b", "x" * 500]:
        name = item_dir_name(key)
        assert "/" not in name and "\x00" not in name and name not in (".", "..")
        assert len(name) <= 16 + 1 + 80
        wdir = tmp_path / "w"
        assert attempt_dir(wdir, key, 3).resolve().is_relative_to(wdir.resolve())
    assert group_dir_name("g:1@x") == f"{hashlib.sha256(b'g:1@x').hexdigest()[:16]}-g_1_x"
    assert attempt_dir(tmp_path, "g/p", 2) == (
        tmp_path / "items" / item_dir_name("g/p") / "attempts" / "2")
