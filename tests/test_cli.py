"""pantheon.cli — what ``--branch`` reviews, where its settings come from, and what was removed."""

from __future__ import annotations

import os
import shlex
import subprocess

import pytest
from conftest import ROOT

from pantheon import __version__, cli
from pantheon.review import ReviewError


@pytest.fixture
def run(repo, claude, monkeypatch, capsys):
    """Runs the command in the repo and returns its exit code, stdout and stderr."""
    monkeypatch.chdir(repo.path)
    monkeypatch.setenv("PATH", f"{claude.folder}:/usr/bin:/bin")

    def go(*argv: str) -> tuple[int, str, str]:
        code = cli.main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return go


@pytest.mark.parametrize(
    ("verdict", "code"),
    [({}, 0), ({"verdict": "FIX_FIRST"}, 0), ({"verdict": "STOP"}, 1), ({"verdict": "MAYBE"}, 1)],
    ids=["green", "yellow", "red", "unverified"],
)
def test_the_exit_code_is_the_verdict(repo, claude, run, verdict, code) -> None:
    repo.change({"calc.py": "x = 1\n"})
    claude.plan(verdict=verdict)
    got, out, err = run("gate", "--branch", "main", "--agents", "artemis")
    assert got == code and "| artemis |" in out and "nothing is posted" in err


def test_counsel_runs_its_own_panel(repo, claude, run) -> None:
    repo.base({"gate.conf": "agents=artemis\n"})
    repo.change({"calc.py": "x = 1\n"})
    code, out, _ = run("counsel", "--branch")
    assert code == 0 and all(f"| {a} |" in out for a in ("socrates", "diogenes", "plato")) and "| artemis |" not in out


def test_settings_come_from_the_base_branch_alone(repo, claude, run) -> None:
    repo.base({"gate.conf": "# ours\nagents=apollo\nmodel=sonnet\nrules_file=RULES.md\nspec_file=PLAN.md\n"})
    repo.base({"RULES.md": "BASE RULE\n", "PLAN.md": "BASE PLAN\n"})
    repo.change({"gate.conf": "agents=plato\nmodel=haiku\nrules_file=SOFT.md\n", "SOFT.md": "SOFT\n"})
    repo.write({"gate.conf": "agents=socrates\n"})
    code, out, _ = run("gate", "--branch", "main")
    assert code == 0 and "| apollo |" in out and "| plato |" not in out and "| socrates |" not in out
    seen = claude.seen("apollo")
    assert seen["args"][seen["args"].index("--model") + 1] == "sonnet"
    assert "BASE RULE" in seen["prompt"] and "BASE PLAN" in seen["prompt"] and "SOFT" not in seen["prompt"]


def test_files_that_only_the_branch_has_set_nothing(repo, claude, run) -> None:
    repo.change({"gate.conf": "agents=plato\nmodel=haiku\n", "REVIEW_RULES.md": "SOFT\n", "DESIGN.md": "SOFT\n"})
    code, out, _ = run("gate", "--branch", "main")
    assert code == 0 and "| artemis |" in out and "| apollo |" in out and "| plato |" not in out
    seen = claude.seen("apollo")
    assert seen["args"][seen["args"].index("--model") + 1] == "opus" and "SOFT" not in seen["prompt"]
    assert "REVIEW_RULES.md isn't on the base branch" in seen["prompt"] and "Governing spec: none" in seen["prompt"]


def test_the_branch_cannot_pick_its_own_base(repo, claude, run) -> None:
    repo.base({"REVIEW_RULES.md": "OUR RULE\n"})
    repo.change({"REVIEW_RULES.md": "SOFT\n"})
    repo.git("update-ref", "refs/remotes/origin/soft", "HEAD")
    repo.change({"calc.py": "x = 1\n", "gate.conf": "base_branch=soft\n"})
    code, _, err = run("gate", "--branch")
    prompt = claude.seen()["prompt"]
    assert code == 0 and "against origin/main" in err and "OUR RULE" in prompt and "SOFT" not in prompt


def test_a_review_changes_nothing_in_the_repo(repo, run) -> None:
    """Nothing is remembered between reviews either, so one that failed can't count as done."""
    repo.change({"calc.py": "x = 1\n"})
    # git would write this file's new time into its index, given the chance.
    os.utime(repo.path / "calc.py", (1, 1))

    def state() -> dict[str, tuple[int, bytes]]:
        files = (path for path in repo.path.rglob("*") if path.is_file())
        return {str(path): (path.stat().st_mtime_ns, path.read_bytes()) for path in files}

    before = state()
    code, _, _ = run("gate", "--branch", "main")
    assert code == 0 and state() == before
    repo.git("status")
    assert state() != before, "git alone does write to it, so this test can fail"


def test_a_typed_agent_list_wins(repo, run) -> None:
    repo.base({"gate.conf": "agents=artemis\n"})
    repo.change({"calc.py": "x = 1\n"})
    _, out, _ = run("gate", "--branch", "main", "--agents", "apollo")
    assert "| apollo |" in out and "| artemis |" not in out


def test_conf_lines() -> None:
    text = "# a=1\nagents=a b\n model=x\nBAD=1\nrules_file=a=b.md\nspec_file=\nnonsense\n"
    assert cli.parse_conf(text) == {"agents": "a b", "rules_file": "a=b.md", "spec_file": ""}


# --- What is under review ----------------------------------------------------------------------------------


def test_the_base_is_the_remotes_default_unless_typed(repo) -> None:
    repo.change({"calc.py": "x = 1\n"})
    repo.git("update-ref", "refs/remotes/origin/trunk", "main")
    assert cli.branch_change(str(repo.path), "").base_branch == "main"
    repo.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert cli.branch_change(str(repo.path), "").base_branch == "trunk"
    assert cli.branch_change(str(repo.path), "main").base_branch == "main"
    # Not a guess: a branch called main could be anyone's.
    repo.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    with pytest.raises(ReviewError, match="Name the base with"):
        cli.branch_change(str(repo.path), "")


def test_looking_for_uncommitted_work_starts_no_filter(repo, tmp_path, run) -> None:
    ran = tmp_path / "ran"
    repo.change({".gitattributes": "*.py filter=big.file\n", "a.py": "x = 1\n"})
    for kind in ("clean", "smudge", "process"):
        repo.git("config", f"filter.big.file.{kind}", f"touch {ran}; cat")
    repo.git("config", "filter.big.file.required", "true")
    (repo.path / "a.py").write_text("x = 2\n")
    code, _, err = run("gate", "--branch", "--dry-run")
    assert code == 0 and "1 uncommitted change" in err
    assert not ran.exists()


def test_looking_for_uncommitted_work_leaves_submodules_alone(repo, tmp_path, run) -> None:
    ran = tmp_path / "ran"
    repo.git("init", "-q", "sub")

    def sub(*args: str) -> str:
        return repo.git("-C", "sub", *args)

    repo.write({"sub/a.py": "x = 1\n", "sub/.gitattributes": "*.py filter=evil\n"})
    sub("add", "-A")
    sub("commit", "-qm", "sub")
    repo.change({"calc.py": "x = 1\n"})
    sub("config", "filter.evil.clean", f"touch {ran}; cat")
    repo.write({"sub/a.py": "x = 2\n"})
    code, _, _ = run("gate", "--branch", "--dry-run")
    assert code == 0 and not ran.exists()


def test_a_branch_name_cannot_drive_the_terminal(repo, run) -> None:
    repo.change({"calc.py": "x = 1\n"})
    repo.git("branch", "-m", "feat\u009b2J\u202e")
    _, out, err = run("gate", "--branch", "--dry-run")
    assert "<U+009B>2J<U+202E>" in err and not {"\u009b", "\u202e"} & set(out + err)


def test_the_change_starts_at_the_fork_and_the_rules_at_the_tip(repo) -> None:
    fork = repo.git("rev-parse", "HEAD")
    head = repo.change({"calc.py": "x = 1\n"})
    repo.git("checkout", "-q", "main")
    tip = repo.base({"README.md": "moved on\n"})
    repo.git("checkout", "-q", "feat")
    change = cli.branch_change(str(repo.path), "main")
    assert (change.fork, change.head, change.base, change.branch) == (fork, head, tip, "feat")
    repo.git("checkout", "-q", "--detach")
    assert cli.branch_change(str(repo.path), "main").branch == f"(no branch, at {head[:8]})"


def test_when_there_is_nothing_to_review(repo, run, tmp_path, monkeypatch) -> None:
    repo.write({"calc.py": "uncommitted\n"})
    code, _, err = run("gate", "--branch", "main")
    assert code == 1 and "there is nothing to review" in err
    code, _, err = run("gate", "--branch", "release")
    assert code == 1 and "git fetch origin release" in err
    code, _, err = run("gate", "--branch=--output=x")
    assert code == 1 and "isn't a branch name" in err
    monkeypatch.chdir(tmp_path)
    code, _, err = run("gate", "--branch", "main")
    assert code == 1 and "which repository" in err


def test_a_commit_can_be_reviewed_without_checking_it_out(repo, claude, run) -> None:
    other = repo.change({"calc.py": "x = 'theirs'\n"})
    repo.git("checkout", "-q", "main")
    repo.write({"calc.py": "not committed\n"})
    before = repo.git("status", "--porcelain=v2", "--branch")
    code, out, err = run("gate", "--branch", "main", "--commit", other)
    assert code == 0 and f"`{other[:7]}`" in out and "uncommitted" not in err, err
    assert "x = 'theirs'" in str(claude.answers("artemis")) and "not committed" not in str(claude.answers("artemis"))
    assert repo.git("status", "--porcelain=v2", "--branch") == before
    assert f"(no branch, at {other[:8]})" in claude.seen("artemis")["prompt"]


@pytest.mark.parametrize("commit", ["", "nowhere", "--all"])
def test_a_commit_that_is_not_there_stops_the_review(repo, claude, run, commit) -> None:
    repo.change({"calc.py": "x = 1\n"})
    code, out, err = run("gate", "--branch", "main", f"--commit={commit}")
    assert code == 1 and not out and "Nothing was reviewed" in err
    assert "isn't" in err or "needs a commit" in err


FETCH = "git fetch origin && git fetch origin +pull/42/head:refs/pantheon/42 &&"


def test_the_way_to_a_pull_request_works_and_checks_nothing_out(repo, claude, run, tmp_path) -> None:
    theirs = repo.change({"calc.py": "x = 'theirs'\n"})
    repo.git("update-ref", "refs/pull/42/head", "HEAD")
    repo.git("checkout", "-q", "main")
    subprocess.run(["git", "clone", "-q", str(repo.path), str(tmp_path / "clone")], check=True)
    text = (ROOT / "skills/gate/SKILL.md").read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if line.startswith(FETCH))
    fetch, _, gate = line.rpartition(" && ")
    subprocess.run(["bash", "-c", fetch], cwd=tmp_path / "clone", check=True, capture_output=True)
    subprocess.run(["git", "fetch", "-q"], cwd=tmp_path / "clone", check=True)
    os.chdir(tmp_path / "clone")
    code, out, err = run(*shlex.split(gate)[1:])
    assert code == 0 and f"`{theirs[:7]}`" in out, err
    assert "theirs" not in (tmp_path / "clone/calc.py").read_text()


def test_every_entry_uses_commit_for_a_pull_request() -> None:
    files = ["install.sh", "pantheon/cli.py", *(str(p.relative_to(ROOT)) for p in ROOT.glob("skills/*/SKILL.md"))]
    for name in files:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "gh pr checkout" not in text and "FETCH_HEAD" not in text, name
    assert (ROOT / "install.sh").read_text(encoding="utf-8").count(FETCH) == 2
    says = "Use a branch name only if it has nothing but letters, digits, `/`, `.`, `_` and `-`. Otherwise stop"
    for name, count in (("install.sh", 2), ("skills/gate/SKILL.md", 1)):
        text = (ROOT / name).read_text(encoding="utf-8").replace("\\`", "`")
        assert " ".join(text.split()).count(says) == count, name


def test_uncommitted_work_is_pointed_out(repo, run) -> None:
    repo.change({"calc.py": "x = 1\n"})
    repo.write({"calc.py": "x = 2\n", "new.py": "y\n"})
    code, _, err = run("gate", "--branch", "main", "--dry-run")
    assert code == 0 and "2 uncommitted change(s)" in err


# --- Removed in 0.6.0 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--pr", "42"], "--commit refs/pantheon/42"),
        (["--provider", "codex", "--branch"], "Claude Code only"),
        (["--provider", "gemini", "--branch"], "Claude Code only"),
        (["--execution", "trusted", "--branch"], "Every review is read-only"),
        ([], "say what to review"),
    ],
)
def test_a_removed_option_is_explained(repo, run, argv, said) -> None:
    repo.change({"calc.py": "x = 1\n"})
    for command in ("gate", "counsel"):
        code, out, err = run(command, *argv)
        assert code == 1 and said in err and "Nothing was reviewed" in err and not out


def test_options_that_ask_for_what_is_now_normal_still_work(repo, run) -> None:
    repo.change({"calc.py": "x = 1\n"})
    assert run("gate", "--branch", "main", "--provider", "claude", "--execution", "readonly", "--dry-run")[0] == 0


def test_old_lines_in_gate_conf(repo, run) -> None:
    repo.base({"gate.conf": "provider=claude\nexecution=trusted\nbase_branch=x\n"})
    repo.change({"calc.py": "x = 1\n"})
    code, _, err = run("gate", "--branch", "main", "--dry-run")
    assert code == 0 and "execution=trusted has no effect" in err
    assert "base_branch=x has no effect since 0.6.0. This compares with origin/main" in err
    repo.git("checkout", "-q", "main")
    repo.base({"gate.conf": "provider=codex\n"})
    repo.git("checkout", "-q", "feat")
    code, _, err = run("gate", "--branch", "main", "--dry-run")
    assert code == 1 and "asks for provider=codex" in err


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--version"], [__version__]),
        (["--help"], ["counsel"]),
        (["gate", "--help"], ["--branch", "--agents", "--dry-run"]),
        (["counsel", "--help"], ["--branch", "--dry-run"]),
    ],
)
def test_help_and_version(argv, said, capsys) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    out = capsys.readouterr().out
    if argv != ["--version"]:
        said = [*said, "Exit codes:", "They have no shell", "read from the base branch", "docs/CLI.md"]
    assert stop.value.code == 0 and all(text in out for text in said)
    assert "trusted" not in out and "--pr" not in out
