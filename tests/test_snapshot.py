"""The copy of the repo a readonly review reads: the reviewed commit's tracked files, nothing else."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pantheon import cli, snapshot


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    proc = subprocess.run(["git", *identity, *args], cwd=repo, input=stdin, capture_output=True, check=True)
    return proc.stdout.decode().strip()


def _copy(repo: Path, commit: str, dest: Path) -> list[str]:
    return snapshot.write_tracked_files(cli._trusted_executable("git"), cli._cli_env(), str(repo), commit, str(dest))


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if not p.is_dir()}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    return path


def test_it_holds_the_commit_as_git_stores_it(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    ran = tmp_path / "ran"
    (repo / "src").mkdir()
    (repo / "src/été [1].py").write_bytes(b"one\ntwo")
    (repo / "empty").write_bytes(b"")
    (repo / "link").symlink_to(outside)
    (repo / "folder").symlink_to(tmp_path)
    # None of these may change what a reviewer sees, or run anything.
    (repo / ".gitattributes").write_text("src/* export-ignore filter=planted eol=crlf\n")
    (repo / ".gitignore").write_text(".env\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    _git(repo, "config", "filter.planted.smudge", f"touch {ran}; cat")
    commit = _git(repo, "rev-parse", "HEAD")
    (repo / ".env").write_text("ignored\n")
    (repo / "empty").write_text("not committed\n")
    (repo / "new.txt").write_text("untracked\n")

    dest = tmp_path / "copy"
    assert _copy(repo, commit, dest) == []
    assert _files(dest) == {
        "src/été [1].py": b"one\ntwo",
        "empty": b"",
        "link": os.fsencode(outside),
        "folder": os.fsencode(tmp_path),
        ".gitattributes": b"src/* export-ignore filter=planted eol=crlf\n",
        ".gitignore": b".env\n",
    }
    assert not any(p.is_symlink() for p in dest.rglob("*"))
    assert not ran.exists()


def _tree(repo: Path, *entries: tuple[str, str, str]) -> str:
    """A tree object with any names at all, which ``git add`` would refuse."""
    raw = b"".join(f"{mode} {name}".encode() + b"\0" + bytes.fromhex(oid) for mode, name, oid in entries)
    return _git(repo, "hash-object", "-t", "tree", "-w", "--literally", "--stdin", stdin=raw)


def test_a_path_that_climbs_out_stops_the_review(repo: Path, tmp_path: Path) -> None:
    blob = _git(repo, "hash-object", "-w", "--stdin", stdin=b"planted\n")
    commit = _git(repo, "commit-tree", "-m", "x", _tree(repo, ("40000", "..", _tree(repo, ("100644", "a", blob)))))
    with pytest.raises(snapshot.SnapshotError, match="unsafe path"):
        _copy(repo, commit, tmp_path / "copy")
    assert not (tmp_path / "a").exists()


def test_a_link_and_a_folder_with_one_name_stay_inside(repo: Path, tmp_path: Path) -> None:
    """On a disk that ignores case, ``A`` and ``a/`` meet the same way."""
    target = _git(repo, "hash-object", "-w", "--stdin", stdin=os.fsencode(tmp_path / "elsewhere"))
    blob = _git(repo, "hash-object", "-w", "--stdin", stdin=b"planted\n")
    folder = _tree(repo, ("100644", "b", blob))
    commit = _git(repo, "commit-tree", "-m", "x", _tree(repo, ("120000", "a", target), ("40000", "a", folder)))
    (tmp_path / "elsewhere").mkdir()
    assert _copy(repo, commit, tmp_path / "copy") == ["a/b"]
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_a_very_large_file_is_left_out_and_named(repo: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(snapshot, "MAX_FILE_BYTES", 4)
    (repo / "big").write_text("12345")
    (repo / "small").write_text("1234")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    assert _copy(repo, "HEAD", tmp_path / "copy") == ["big"]
    assert _files(tmp_path / "copy") == {"small": b"1234"}


def test_a_change_too_large_to_copy_stops_the_review(repo: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(snapshot, "MAX_TOTAL_BYTES", 10)
    for name in ("a", "b", "c"):
        (repo / name).write_text("same")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    with pytest.raises(snapshot.SnapshotError, match="add up to more"):
        _copy(repo, "HEAD", tmp_path / "copy")


def test_submodules_and_names_the_disk_refuses_are_left_out_and_named(repo: Path, tmp_path: Path) -> None:
    blob = _git(repo, "hash-object", "-w", "--stdin", stdin=b"x")
    tree = _tree(repo, ("100644", "a", blob), ("100644", "n" * 300, blob), ("160000", "sub", "1" * 40))
    commit = _git(repo, "commit-tree", "-m", "x", tree)
    assert _copy(repo, commit, tmp_path / "copy") == ["n" * 300, "sub"]
    assert _files(tmp_path / "copy") == {"a": b"x"}


def test_an_unknown_commit_stops_the_review(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(snapshot.SnapshotError):
        _copy(repo, "0" * 40, tmp_path / "copy")
