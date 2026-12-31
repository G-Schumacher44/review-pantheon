"""pantheon.basepin: a file git lists but can't read is refused, never taken as absent."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pantheon import basepin


def _git(cwd: Path, *args: str) -> str:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *ident, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    """REVIEW_RULES.md leads to rules.md."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "rules.md").write_text("RULE\n")
    (tmp_path / "REVIEW_RULES.md").symlink_to("rules.md")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD")


@pytest.mark.parametrize("lost", ["rules.md", "REVIEW_RULES.md", ""])
def test_what_git_cannot_read_is_not_an_absent_file(lost: str, repo) -> None:
    """The object that holds the file, the link or the folder listing is gone."""
    path, base = repo
    assert basepin.base_pinned_read(base, "REVIEW_RULES.md", str(path)).content == b"RULE\n"
    assert basepin.base_pinned_read(base, "nope.md", str(path)).status == basepin.ABSENT
    found = _git(path, "rev-parse", f"{base}:{lost}")
    (path / ".git/objects" / found[:2] / found[2:]).unlink()
    assert basepin.base_pinned_read(base, "REVIEW_RULES.md", str(path)).status == basepin.REFUSED
