"""pantheon.git — git is found, started and configured without asking the repo under review."""

from __future__ import annotations

import contextlib
import subprocess
from pathlib import Path

import pytest

from pantheon import git


def test_a_git_on_the_path_is_not_used(tmp_path, monkeypatch) -> None:
    (tmp_path / "git").write_text("#!/bin/sh\necho hijacked\n")
    (tmp_path / "git").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert git.output(["--version"]).startswith(b"git version")


def test_the_environment_is_not_passed_on(monkeypatch, repo, tmp_path) -> None:
    head = repo.git("rev-parse", "HEAD")
    for name, value in (("GIT_DIR", "/nowhere"), ("GIT_EXTERNAL_DIFF", "/bin/false"), ("GH_TOKEN", "x")):
        monkeypatch.setenv(name, value)
    for name in ("GIT_TRACE", "GIT_TRACE2_EVENT", "GIT_REDIRECT_STDOUT", "GIT_REDIRECT_STDERR"):
        monkeypatch.setenv(name, str(tmp_path / "written"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    allowed = {"GIT_PAGER", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_OPTIONAL_LOCKS", "GIT_NO_LAZY_FETCH"}
    allowed |= {"GIT_NO_REPLACE_OBJECTS", "GIT_GRAFT_FILE", "GIT_TERMINAL_PROMPT", "PATH", "PAGER", "HOME"}
    assert set(git.clean_env()) <= allowed
    assert git.output(["config", "core.commitGraph"], cwd=str(repo.path)) == b"false\n"
    assert git.output(["rev-parse", "HEAD"], cwd=str(repo.path)).decode().strip() == head
    assert not (tmp_path / "written").exists()


def test_the_repos_own_settings_start_no_program(repo, tmp_path) -> None:
    ran = tmp_path / "ran"
    script = tmp_path / "script"
    script.write_text(f"#!/bin/sh\ntouch {ran}\n")
    script.chmod(0o755)
    for key in ("core.fsmonitor", "core.pager", "core.editor", "gpg.program"):
        repo.git("config", key, str(script))
    repo.git("config", "log.showSignature", "true")
    signed = repo.git("cat-file", "commit", "HEAD").replace("\n\n", "\ngpgsig -----BEGIN PGP SIGNATURE-----\n x\n\n", 1)
    commit = repo.git("hash-object", "-t", "commit", "-w", "--stdin", input=(signed + "\n").encode())
    git.output(["log", "-1", commit], cwd=str(repo.path))
    git.output(["status", "--porcelain"], cwd=str(repo.path))
    git.output(["log", "-1"], cwd=str(repo.path))
    assert not ran.exists()


def test_the_home_folder_is_not_taken_from_the_environment(monkeypatch, repo, tmp_path) -> None:
    written = tmp_path / "written"
    (repo.path / ".gitconfig").write_text(f"[trace2]\n\teventTarget = {written}\n")
    monkeypatch.setenv("HOME", str(repo.path))
    assert git.clean_env().get("HOME") != str(repo.path)
    git.output(["log", "-1"], cwd=str(repo.path))
    assert not written.exists()


def test_reading_a_partial_clone_downloads_nothing(repo, tmp_path) -> None:
    repo.git("config", "uploadpack.allowFilter", "true")
    clone = tmp_path / "clone"
    repo.git("clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{repo.path}", str(clone))

    def objects() -> list[Path]:
        return sorted((clone / ".git" / "objects").rglob("*"))

    before = objects()
    with pytest.raises(git.GitError):
        git.output(["show", "HEAD:calc.py"], cwd=str(clone))
    assert objects() == before
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "show", "HEAD:calc.py"], cwd=clone, check=True, capture_output=True
    )
    assert objects() != before, "git alone does fetch it, so this test can fail"


def test_git_starts_no_clean_up_of_its_own() -> None:
    assert {"gc.auto=0", "maintenance.auto=false"} <= set(git.command(["log"]))


def test_a_failure_says_what_git_said(repo) -> None:
    with pytest.raises(git.GitError, match="git rev-parse failed: fatal"):
        git.output(["rev-parse", "--verify", "nowhere"], cwd=str(repo.path))


def test_no_git_at_all(monkeypatch) -> None:
    monkeypatch.setattr(git, "TRUSTED_BIN_DIRS", ("/nowhere",))
    with pytest.raises(git.GitError, match="git not found in /nowhere"):
        git.output(["--version"])


def test_the_repo_is_the_nearest_folder_with_a_git_folder(repo, tmp_path) -> None:
    (repo.path / "src" / "deep").mkdir(parents=True)
    assert git.repo_root(str(repo.path / "src" / "deep")) == str(repo.path)
    linked = tmp_path / "linked"
    repo.git("worktree", "add", "-q", str(linked), "HEAD")
    assert git.repo_root(str(linked)) == str(linked)


def test_files_that_look_like_a_repository_are_not_one(repo, tmp_path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    fake = repo.path / "vendor"
    repo.git("init", "-q", "--bare", str(fake))
    with open(fake / "config", "a", encoding="utf-8") as fh:
        fh.write(f"[core]\n\tbare = false\n\tworktree = {other}\n")
    # git before 2.38 takes the folder for a repository, and then this has to stop.
    with contextlib.suppress(git.GitError):
        assert git.repo_root(str(fake)) == str(repo.path)


def test_a_git_folder_that_does_not_work_is_not_skipped(repo) -> None:
    inner = repo.path / "inner"
    (inner / ".git").mkdir(parents=True)
    with pytest.raises(git.GitError, match="nearest .git is in .*inner"):
        git.repo_root(str(inner))


def test_a_folder_outside_any_repository(tmp_path) -> None:
    with pytest.raises(git.GitError):
        git.repo_root(str(tmp_path))


def test_a_checkout_that_another_account_owns_can_be_trusted(repo, tmp_path, monkeypatch) -> None:
    real, odd, home = git.clean_env, tmp_path / 'a "b" \\c', tmp_path / "home"
    # The computer's own settings stay out of it: a CI runner's may trust every folder already.
    env = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1", "GIT_CONFIG_NOSYSTEM": "1"}
    monkeypatch.setattr(git, "clean_env", lambda: real() | env)
    monkeypatch.setattr(git, "_home", str(home))
    home.mkdir()
    repo.path.rename(odd)
    with pytest.raises(git.GitError, match="safe.directory|dubious"):
        git.repo_root(str(odd))
    git.trust(str(odd), str(home))
    assert git.repo_root(str(odd)) == str(odd)
