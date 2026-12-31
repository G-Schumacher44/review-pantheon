"""pantheon.basepin and the other git calls that name a commit: what a failure means, and that git is
told where the revisions end."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pantheon import basepin, execution, specs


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
def test_what_git_cannot_read_is_not_an_absent_file(lost: str, repo, capsys) -> None:
    """The object that holds the file, the link or the folder listing is gone."""
    path, base = repo
    assert basepin.base_pinned_read(base, "REVIEW_RULES.md", str(path)).content == b"RULE\n"
    assert basepin.base_pinned_read(base, "nope.md", str(path)).status == basepin.ABSENT
    found = _git(path, "rev-parse", f"{base}:{lost}")
    (path / ".git/objects" / found[:2] / found[2:]).unlink()
    assert basepin.base_pinned_read(base, "REVIEW_RULES.md", str(path)).status == basepin.REFUSED
    assert "::error::" in capsys.readouterr().err


def test_git_is_told_where_the_revisions_end(repo, monkeypatch) -> None:
    path, base = repo
    calls = []
    real = execution.run_git

    def run_git(args, cwd=None, timeout=None):
        calls.append(list(args))
        return real(args, cwd=cwd, timeout=timeout)

    monkeypatch.setattr(execution, "run_git", run_git)
    basepin.base_pinned_read(base, "REVIEW_RULES.md", str(path))
    specs.collect(base, base, "", str(path))
    assert execution.run_readonly_wrapper(["show", f"{base}:rules.md"], cwd=str(path)).stdout == b"RULE\n"
    assert execution.run_readonly_wrapper(["log", "--oneline", base], cwd=str(path)).returncode == 0
    execution.run_readonly_wrapper(["show", f"{base}:nope"], cwd=str(path))
    named = [call for call in calls if call[0] in ("show", "log")]
    assert len(named) == 6
    assert all(call[-1] == "--" for call in named)


def test_the_wrapper_still_takes_a_plain_path(repo) -> None:
    path, base = repo
    assert b"base" in execution.run_readonly_wrapper(["log", "rules.md"], cwd=str(path)).stdout
    assert b"RULE" in execution.run_readonly_wrapper(["show", base, "rules.md"], cwd=str(path)).stdout
    assert execution.run_readonly_wrapper(["log", "nope"], cwd=str(path)).returncode != 0
