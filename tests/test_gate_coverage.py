"""tests/test_gate_coverage.py — what the gate counts as reviewed, what it posts, and where the
installer writes. Each test drives the real script or function.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from pantheon import cli, providers, render, state, verdict

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "c0ffee" + "0" * 34
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# --- the `agents` input -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "agents", ["artemis apollo", "artemis\napollo\n", "\n  artemis\n\n  apollo", "artemis\tapollo"]
)
def test_every_listed_agent_counts(agents: str, tmp_path: Path) -> None:
    output = tmp_path / "output"
    env = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "POST_COMMENT": "false",
        "HEAD_SHA": "deadbeefcafe",
        "ARTEMIS_COLOR": "green",
        "ARTEMIS_VERDICT": "SHIP",
        "APOLLO_COLOR": "red",
        "APOLLO_VERDICT": "HOLD",
        "APOLLO_TOP": "real blocker",
    }
    proc = subprocess.run(
        ["bash", str(ROOT / "action/lib/combine_verdicts.sh"), agents],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "overall_color=red" in output.read_text()
    assert "real blocker" in proc.stdout


# --- docs-only detection ----------------------------------------------------------------------


def _docs_check_script() -> str:
    """The `Detect docs-only diff` step's own shell, dedented out of action.yml."""
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Detect docs-only diff") :]
    body = step[step.index("run: |\n") + len("run: |\n") :]
    lines = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 8):
            break
        lines.append(line[8:])
    return "\n".join(lines)


@pytest.mark.parametrize(
    ("dest", "expected"),
    [("docs/auth_check.py", "false"), (None, "true")],
    ids=["code-moved-into-docs", "real-docs-edit"],
)
def test_moving_code_into_docs_is_not_docs_only(dest: str | None, expected: str, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir()
    _git(tmp_path, "init", "-q", str(repo))
    (repo / "src/auth_check.py").write_text("def allowed(user):\n    return user.is_admin\n" * 5)
    (repo / "docs/guide.md").write_text("guide\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    if dest:
        _git(repo, "mv", "src/auth_check.py", dest)
    else:
        (repo / "docs/guide.md").write_text("better guide\n")
    _git(repo, "commit", "-qam", "change")
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-c", _docs_check_script()],
        cwd=repo,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "BASE_SHA": base,
            "HEAD_SHA": _git(repo, "rev-parse", "HEAD"),
        },
        check=True,
    )
    assert output.read_text().strip() == f"docs_only={expected}"


def test_the_cli_and_the_action_list_changed_files_the_same_way() -> None:
    for name in ("pantheon/cli.py", "pantheon/specs.py", "action.yml", "action/lib/decide.sh"):
        listings = [
            line
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
            if "--name-only" in line and re.search(r"\bdiff\b", line) and not line.lstrip().startswith("#")
        ]
        assert listings and all("--no-renames" in line and "--ignore-submodules=none" in line for line in listings), (
            f"{name}: {listings}"
        )


# --- follow-up state --------------------------------------------------------------------------


def test_a_counsel_pass_does_not_count_as_a_gate_pass(tmp_path: Path) -> None:
    path = str(tmp_path / ".review-gate-state.json")
    assert state.update_state("green", "42", COMMIT, path, str(tmp_path), ["socrates", "diogenes", "plato"])
    recorded = state.load_state(path)
    assert state.reviewed_sha_for(recorded, "42", ["artemis", "apollo"]) is None
    assert state.reviewed_sha_for(recorded, "42", ["socrates", "diogenes", "plato"]) == COMMIT


def test_a_partial_panel_does_not_count_for_the_full_one(tmp_path: Path) -> None:
    path = str(tmp_path / ".review-gate-state.json")
    assert state.update_state("yellow", "42", COMMIT, path, str(tmp_path), ["artemis"])
    recorded = state.load_state(path)
    assert state.reviewed_sha_for(recorded, "42", ["artemis", "apollo"]) is None
    assert state.reviewed_sha_for(recorded, "42", ["artemis"]) == COMMIT


@pytest.mark.parametrize("entry", [{"reviewed_sha": COMMIT}, {"reviewed_sha": COMMIT, "agents": "artemis apollo"}])
def test_an_entry_that_does_not_list_its_agents_gets_a_full_review(entry: dict) -> None:
    assert state.reviewed_sha_for({"42": entry}, "42", ["artemis", "apollo"]) is None


class _Launched(Exception):
    pass


def _check_out_pull_request(origin: Path, monkeypatch, *clone_flags: str) -> tuple[Path, str]:
    """A clone of ``origin`` with its current branch checked out as PR #42, and the PR's last commit."""
    repo = origin.parent / "repo"
    head = _git(origin, "rev-parse", "HEAD")
    _git(origin, "update-ref", "refs/pull/42/head", head)
    subprocess.run(
        ["git", "clone", "-q", "-b", "main", *clone_flags, f"file://{origin}", str(repo)],
        check=True,
        capture_output=True,
    )
    _git(repo, "fetch", "-q", "origin", "refs/pull/42/head")
    _git(repo, "checkout", "-q", "--detach", "FETCH_HEAD")

    pr = {"number": 42, "title": "t", "body": "", "headRefName": "change", "baseRefName": "main", "headRefOid": head}
    real_run = cli._run

    def run(argv, **kwargs):
        if argv[0] == "gh":
            assert (Path(kwargs["cwd"]) / ".git").exists()
            return subprocess.CompletedProcess(argv, 0, json.dumps(pr), "")
        return real_run(argv, **kwargs)

    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli, "_run", run)
    monkeypatch.setattr(cli, "_require_bin", lambda name: None)
    return repo, head


def _pull_request(tmp_path: Path, monkeypatch, state_entry: dict | None = None) -> tuple[Path, str, str]:
    """A clone with PR #42 checked out, and the PR's two commits. The PR changes a.py and b.py, then
    puts a.py back. ``state_entry`` is what the PR's last commit adds as ``.review-gate-state.json``;
    ``FIRST`` in it stands for the PR's first commit."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "a.py").write_text("one\n")
    (origin / "b.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "base")
    _git(origin, "checkout", "-q", "-b", "change")
    (origin / "a.py").write_text("two\n")
    (origin / "b.py").write_text("two\n")
    _git(origin, "commit", "-qam", "change both")
    first = _git(origin, "rev-parse", "HEAD")
    (origin / "a.py").write_text("one\n")
    if state_entry is not None:
        (origin / ".review-gate-state.json").write_text(json.dumps({"42": state_entry}).replace("FIRST", first))
        _git(origin, "add", "-f", ".review-gate-state.json")
    _git(origin, "commit", "-qam", "put a.py back")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    return repo, first, head


def _review_pull_request(monkeypatch, command: str = "gate") -> cli.GateContext:
    """The context ``<command> --pr 42`` hands its agents."""

    def launch(*args, **kwargs):
        raise _Launched(next(a for a in [*args, *kwargs.values()] if isinstance(a, cli.GateContext)))

    monkeypatch.setattr(cli, "_run_agent", launch)
    with pytest.raises(_Launched) as launched:
        cli.main([command, "--pr", "42"])
    return launched.value.args[0]


EVERY_AGENT = list(cli.KNOWN_AGENTS)


def test_a_follow_up_is_checked_against_the_files_in_its_own_range(tmp_path: Path, monkeypatch) -> None:
    """The follow-up shows only a.py, which the PR as a whole no longer touches."""
    repo, first, head = _pull_request(tmp_path, monkeypatch)
    base = _git(repo, "rev-parse", "origin/main")
    entry = {"reviewed_sha": first, "agents": ["artemis", "apollo"], "measured_from": f"main {base}"}
    (repo / ".git/review-gate-state.json").write_text(json.dumps({"42": entry}))
    context = _review_pull_request(monkeypatch)
    assert context.diff_range == f"{first}..{head}"
    assert context.changed_files == ["a.py"]


@pytest.mark.parametrize("command", ["gate", "counsel"])
def test_a_state_file_in_the_pull_request_changes_nothing(command: str, tmp_path: Path, monkeypatch) -> None:
    repo, _, head = _pull_request(tmp_path, monkeypatch, state_entry={"reviewed_sha": "FIRST", "agents": EVERY_AGENT})
    context = _review_pull_request(monkeypatch, command)
    assert context.diff_range == f"{_git(repo, 'rev-parse', 'origin/main')}...{head}"
    assert context.changed_files == [".review-gate-state.json", "b.py"]
    assert context.followup_note == ""


@pytest.mark.parametrize("command", ["gate", "counsel"])
def test_a_state_file_left_in_the_working_tree_changes_nothing(
    command: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    """Even one that says this very commit was reviewed. The notice about it shows once."""
    repo, _, head = _pull_request(tmp_path, monkeypatch)
    old = repo / ".review-gate-state.json"
    old.write_text(json.dumps({"42": {"reviewed_sha": head, "agents": EVERY_AGENT}}))
    before = old.read_bytes()
    assert _review_pull_request(monkeypatch, command).changed_files == ["b.py"]
    assert "no longer reads" in capsys.readouterr().err
    assert _review_pull_request(monkeypatch, command).changed_files == ["b.py"]
    assert "no longer reads" not in capsys.readouterr().err
    assert old.read_bytes() == before


@pytest.mark.parametrize("reviewed_sha", ["HEAD", "FIRST^{commit}", "FIRST~0", "FIRST\n", "SHORT"])
def test_a_recorded_value_that_is_not_a_full_commit_id_gets_a_full_review(
    reviewed_sha: str, tmp_path: Path, monkeypatch
) -> None:
    repo, first, _ = _pull_request(tmp_path, monkeypatch)
    entry = {"reviewed_sha": reviewed_sha.replace("FIRST", first).replace("SHORT", first[:12]), "agents": EVERY_AGENT}
    (repo / ".git/review-gate-state.json").write_text(json.dumps({"42": entry}))
    assert _review_pull_request(monkeypatch).changed_files == ["b.py"]


def _push(origin: Path, repo: Path, monkeypatch, base: str = "main") -> str:
    """The PR's branch as it is now becomes PR #42's head, with ``base`` as its base branch."""
    head = _git(origin, "rev-parse", "HEAD")
    _git(origin, "update-ref", "refs/pull/42/head", head)
    launched = cli._run

    def run(argv, **kwargs):
        done = launched(argv, **kwargs)
        if argv[0] == "gh" and argv[2] == "view":
            done.stdout = json.dumps(json.loads(done.stdout) | {"headRefOid": head, "baseRefName": base})
        return done

    monkeypatch.setattr(cli, "_run", run)
    return head


@pytest.mark.parametrize("lane", ["gate", "counsel"])
def test_a_merge_from_the_base_branch_gets_a_full_review(lane: str, tmp_path: Path, monkeypatch) -> None:
    """New commits alone don't show how the merge was resolved."""
    origin = _origin(tmp_path)
    (origin / "b.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "change")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    assert _passes(lane, ["diff RANGE"], repo, head, tmp_path, monkeypatch)[0]
    _git(origin, "checkout", "-q", "main")
    (origin / "a.py").write_text("two\n")
    _git(origin, "commit", "-qam", "main moves on")
    _git(origin, "checkout", "-q", "change")
    _git(origin, "merge", "-q", "-s", "ours", "-m", "merge main", "main")
    head = _push(origin, repo, monkeypatch)
    context = _review_pull_request(monkeypatch, lane)
    assert context.diff_range == f"{_git(origin, 'rev-parse', 'main')}...{head}"
    assert context.changed_files == ["a.py", "b.py"]


def test_a_new_base_branch_gets_a_full_review(tmp_path: Path, monkeypatch) -> None:
    """Even from the same merge base: its rules can differ."""
    origin = _origin(tmp_path)
    _git(origin, "branch", "old", "main")
    (origin / "b.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "change")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    assert _passes("gate", ["diff RANGE"], repo, head, tmp_path, monkeypatch)[0]
    _push(origin, repo, monkeypatch, base="old")
    assert _review_pull_request(monkeypatch).changed_files == ["b.py"]


def test_a_pass_that_skipped_apollo_is_not_his(tmp_path: Path, monkeypatch, capsys) -> None:
    origin = _origin(tmp_path)
    (origin / "docs").mkdir()
    (origin / "docs/conf.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "docs")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    assert _passes("gate", ["diff RANGE"], repo, head, tmp_path, monkeypatch)[0]
    assert cli.main(["gate", "--pr", "42"]) == 0
    assert "already reviewed" in capsys.readouterr().err
    (origin / "a.py").write_text("two\n")
    _git(origin, "commit", "-qam", "code")
    _push(origin, repo, monkeypatch)
    assert _review_pull_request(monkeypatch).changed_files == ["a.py", "docs/conf.py"]


def test_a_git_folder_that_git_cannot_use_stops_the_review(tmp_path: Path, monkeypatch) -> None:
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path)], check=True, capture_output=True)
    _git(tmp_path, "config", "core.bare", "false")
    _git(tmp_path, "config", "core.worktree", ".")
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(cli.GateError, match="can't use the .git"):
        cli._repo_root()


def test_without_a_git_folder_nothing_is_reviewed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_git", lambda args, cwd=None: subprocess.CompletedProcess(args, 128, "", ""))
    with pytest.raises(cli.GateError, match="git folder"):
        cli._state_file(str(tmp_path))


@pytest.mark.parametrize("mode", ["--pr=42", "--branch=main"])
@pytest.mark.parametrize("worktree", [".", "..", "../../origin"])
def test_only_the_enclosing_repository_is_used(mode: str, worktree: str, tmp_path: Path, monkeypatch, capsys) -> None:
    """A folder that is laid out like a repository of its own doesn't stand in for the one around it."""
    repo, _, head = _pull_request(tmp_path, monkeypatch)
    inner = repo / "inner"
    subprocess.run(["git", "init", "-q", "--bare", str(inner)], check=True, capture_output=True)
    _git(inner, "config", "core.bare", "false")
    _git(inner, "config", "core.worktree", worktree)
    entry = {"reviewed_sha": head, "agents": EVERY_AGENT}
    (inner / "review-gate-state.json").write_text(json.dumps({"42": entry}))
    monkeypatch.chdir(inner)
    launched = []
    monkeypatch.setattr(
        cli,
        "_run_agent",
        lambda agent, ctx, *rest: (
            launched.append(ctx) or render.AgentRenderData(color="red", verdict="STOP", top="", findings_json={})
        ),
    )
    assert cli.main(["gate", mode]) == 1
    if worktree != "..":
        assert launched == []
        assert "from the root of the repository" in capsys.readouterr().err
    else:
        assert launched[0].repo_root == str(repo)
        assert launched[0].changed_files == ["b.py"]


@pytest.mark.parametrize("command", ["gate", "counsel"])
@pytest.mark.parametrize("where", ["clone", "subfolder", "linked worktree"])
def test_a_passing_review_is_recorded_outside_the_working_tree(
    command: str, where: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    repo, _, head = _pull_request(tmp_path, monkeypatch)
    here = repo
    if where == "linked worktree":
        here = tmp_path / "linked"
        _git(repo, "worktree", "add", "-q", "--detach", str(here), "HEAD")
    elif where == "subfolder":
        (repo / "sub").mkdir()
    monkeypatch.chdir(here / "sub" if where == "subfolder" else here)
    passed = render.AgentRenderData(color="green", verdict="SHIP", top="", findings_json={})
    monkeypatch.setattr(cli, "_run_agent", lambda *args, **kwargs: passed)
    assert cli.main([command, "--pr", "42"]) == 0
    recorded = json.loads((repo / ".git/review-gate-state.json").read_text())
    assert recorded["42"]["reviewed_sha"] == head
    assert _git(here, "status", "--porcelain", "--ignored") == ""
    capsys.readouterr()
    monkeypatch.chdir(repo)
    assert cli.main([command, "--pr", "42"]) == 0
    assert "already reviewed" in capsys.readouterr().err


# --- an approval needs the change to have been seen --------------------------------------------


def _approve_after(commands: list[str], agent: str, diff_range: str, repo: Path) -> tuple[str, str, str]:
    """What an agent leaves behind that runs ``commands`` through the git wrapper and then approves: the
    run's record, its verdict, and what the commands printed. ``RANGE`` stands for the diff range."""
    messages: list[dict] = []
    printed = ""
    for n, command in enumerate(commands):
        argv = [diff_range if word == "RANGE" else word for word in command.split()]
        done = subprocess.run(
            [str(ROOT / "action/lib/git-readonly.sh"), "--repo-root", str(repo), *argv],
            capture_output=True,
        )
        text = (done.stdout + done.stderr).decode("utf-8", "replace")  # as it is, with no line end changed
        printed += text
        call = {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": command}}
        failed = done.returncode != 0
        result = {
            "type": "tool_result",
            "tool_use_id": f"t{n}",
            "content": text,
            "is_error": failed,
        }
        messages += [
            {"type": "assistant", "message": {"content": [call]}},
            {"type": "user", "message": {"content": [result]}},
        ]
    approval = next(word for word, color in verdict.VOCAB[agent].items() if color == "green")
    raw = {"agent": agent, "verdict": approval, "has_blocker": False, "findings": [], "summary": ""}
    return json.dumps(messages), json.dumps(raw), printed


def _passes(lane: str, commands: list[str], repo: Path, head: str, tmp_path: Path, monkeypatch) -> tuple[bool, str]:
    """Whether ``gate --pr``, ``counsel --pr`` or the Action passes the PR when its agents run
    ``commands`` and approve, and what those commands printed."""
    printed = []
    if lane == "action":
        base = _git(repo, "rev-parse", "origin/main")
        record, raw, shown = _approve_after(commands, "artemis", f"{base}...{head}", repo)
        printed.append(shown)
        (tmp_path / "artemis-raw.txt").write_text(raw)
        (tmp_path / "record.json").write_text(record)
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "ACTION_PATH": str(ROOT),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "BASE_SHA": base,
            "HEAD_SHA": head,
            "EXECUTION_FILE": str(tmp_path / "record.json"),
        }
        step = ["bash", str(ROOT / "action/lib/decide.sh"), "artemis"]
        done = subprocess.run(step, cwd=repo, env=env, capture_output=True, text=True)
        return done.returncode == 0, printed[0]

    def provider_run(provider, model, prompt_file, *args, repo_root, transcript_file, **kwargs) -> str:
        diff_range = re.search(r"- Diff range .*: (\S+)", Path(prompt_file).read_text())
        assert diff_range
        agent = Path(prompt_file).name.partition(".")[0]
        record, raw, shown = _approve_after(commands, agent, diff_range[1], Path(repo_root))
        printed.append(shown)
        Path(transcript_file).write_text(record)
        return raw

    monkeypatch.setattr(providers, "provider_run", provider_run)
    passed = cli.main([lane, "--pr", "42"]) == 0
    recorded = repo / ".git/review-gate-state.json"
    assert ("42" in json.loads(recorded.read_text() if recorded.exists() else "{}")) is passed
    return passed, "".join(printed)


LANES = pytest.mark.parametrize("lane", ["gate", "counsel", "action"])


def _origin(tmp_path: Path) -> Path:
    """A repo with one commit on main, and its ``change`` branch checked out."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "a.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "base")
    _git(origin, "checkout", "-q", "-b", "change")
    return origin


@LANES
def test_a_change_git_cannot_work_out_does_not_pass(lane: str, tmp_path: Path, monkeypatch, capsys) -> None:
    """The clone is too shallow to hold the commit that the PR branched off from."""
    origin = _origin(tmp_path)
    (origin / "a.py").write_text("two\n")
    _git(origin, "commit", "-qam", "change")
    _git(origin, "checkout", "-q", "main")
    (origin / "b.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "main moves on")
    _git(origin, "checkout", "-q", "change")
    repo, head = _check_out_pull_request(origin, monkeypatch, "--depth", "1")
    passed, _ = _passes(lane, ["log", "diff RANGE"], repo, head, tmp_path, monkeypatch)
    assert not passed
    if lane != "action":
        assert "git fetch --unshallow" in capsys.readouterr().err
        return
    env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(tmp_path / "output"), "HEAD_SHA": head}
    env["BASE_SHA"] = _git(repo, "rev-parse", "origin/main")
    script = ["bash", "-eo", "pipefail", "-c", _docs_check_script()]
    done = subprocess.run(script, cwd=repo, env=env, capture_output=True, text=True)
    assert done.returncode == 1 and "fetch-depth: 0" in done.stdout


@LANES
def test_a_change_with_two_merge_bases_does_not_pass(lane: str, tmp_path: Path, monkeypatch, capsys) -> None:
    origin = _origin(tmp_path)
    (origin / "b.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "change")
    first = _git(origin, "rev-parse", "HEAD")
    _git(origin, "checkout", "-q", "main")
    (origin / "a.py").write_text("two\n")
    _git(origin, "commit", "-qam", "main moves on")
    second = _git(origin, "rev-parse", "HEAD")
    _git(origin, "merge", "-q", "-m", "merge change", first)
    _git(origin, "checkout", "-q", "change")
    _git(origin, "merge", "-q", "-m", "merge main", second)
    (origin / "b.py").write_text("two\n")
    _git(origin, "commit", "-qam", "more")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    assert not _passes(lane, ["diff RANGE"], repo, head, tmp_path, monkeypatch)[0]
    if lane != "action":
        assert "2 merge bases" in capsys.readouterr().err
        return
    env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(tmp_path / "output"), "HEAD_SHA": head}
    env["BASE_SHA"] = _git(repo, "rev-parse", "origin/main")
    done = subprocess.run(["bash", "-c", _docs_check_script()], cwd=repo, env=env, capture_output=True, text=True)
    assert done.returncode == 1 and "has 2 merge bases" in done.stdout


@LANES
@pytest.mark.parametrize("command", ["log", "log --oneline"])
def test_a_commit_message_is_not_the_change(command: str, lane: str, tmp_path: Path, monkeypatch) -> None:
    """Whatever characters it holds that some programs take for a line break."""
    origin = _origin(tmp_path)
    (origin / "a.py").write_text("two\n")
    _git(origin, "commit", "-qam", "change")
    header = "diff --git a/a.py b/a.py"
    for character in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029":
        _git(origin, "commit", "-q", "--allow-empty", "-m", f"text{character}{header}")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    passed, printed = _passes(lane, [command], repo, head, tmp_path, monkeypatch)
    assert printed.count(header) >= 9
    assert not passed
    assert _passes(lane, ["diff RANGE"], repo, head, tmp_path, monkeypatch)[0]


def _submodule_pull_request(tmp_path: Path, monkeypatch, *also: str, path: str = "lib") -> tuple[Path, str]:
    """A PR that moves the submodule at ``path``, whose changes ``.gitmodules`` tells git to ignore,
    and adds the files in ``also``."""
    origin = _origin(tmp_path)
    commits = [_git(origin, "commit-tree", "HEAD^{tree}", "-m", name) for name in ("old", "new")]
    _git(origin, "checkout", "-q", "main")
    (origin / ".gitmodules").write_text(f'[submodule "lib"]\n\tpath = {path}\n\turl = ../lib\n\tignore = all\n')
    _git(origin, "add", ".gitmodules")
    _git(origin, "update-index", "--add", "--cacheinfo", f"160000,{commits[0]},{path}")
    _git(origin, "commit", "-qm", "add lib")
    _git(origin, "checkout", "-q", "-B", "change")
    _git(origin, "update-index", "--cacheinfo", f"160000,{commits[1]},{path}")
    for name in also:
        (origin / name).write_text("text\n")
        _git(origin, "add", name)
    _git(origin, "commit", "-qm", "move lib")
    return _check_out_pull_request(origin, monkeypatch)


@LANES
def test_a_submodule_change_is_part_of_the_change(lane: str, tmp_path: Path, monkeypatch) -> None:
    repo, head = _submodule_pull_request(tmp_path, monkeypatch)
    _git(repo, "config", "diff.submodule", "log")
    assert not _passes(lane, ["log"], repo, head, tmp_path, monkeypatch)[0]
    for command in ("diff RANGE", "show HEAD", "log -U3"):
        passed, printed = _passes(lane, [command], repo, head, tmp_path, monkeypatch)
        assert "+Subproject commit" in printed, command
        assert passed, command
        (repo / ".git/review-gate-state.json").unlink(missing_ok=True)


@pytest.mark.parametrize("path", ["lib", "docs/lib", "lib.md"])
def test_a_submodule_change_is_not_docs_only(path: str, tmp_path: Path, monkeypatch) -> None:
    repo, head = _submodule_pull_request(tmp_path, monkeypatch, "README.md", path=path)
    base = _git(repo, "rev-parse", "origin/main")
    output = tmp_path / "output"
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GITHUB_OUTPUT": str(output)}
    env |= {"BASE_SHA": base, "HEAD_SHA": head}
    subprocess.run(["bash", "-c", _docs_check_script()], cwd=repo, env=env, check=True)
    assert output.read_text().strip() == "docs_only=false"
    changes = f"{base}...{head}"
    assert not cli._is_docs_only(cli._changed_files(changes, str(repo)), changes, str(repo))


def test_an_ordinary_docs_change_is_docs_only(tmp_path: Path, monkeypatch) -> None:
    origin = _origin(tmp_path)
    (origin / "README.md").write_text("text\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "docs")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    changes = f"origin/main...{head}"
    assert cli._is_docs_only(cli._changed_files(changes, str(repo)), changes, str(repo))


@pytest.mark.parametrize("when", ["after the fetch", "during the review"])
def test_two_reviews_at_once_each_see_their_own_change(when: str, tmp_path: Path, monkeypatch) -> None:
    """PR #43, on another base branch, is fetched into the same clone while #42 is under review."""
    origin = _origin(tmp_path)
    (origin / "a.py").write_text("42\n")
    _git(origin, "commit", "-qam", "change 42")
    _git(origin, "checkout", "-q", "-b", "other", "main")
    (origin / "a.py").write_text("43\n")
    _git(origin, "commit", "-qam", "change 43")
    _git(origin, "update-ref", "refs/pull/43/head", "HEAD")
    _git(origin, "checkout", "-q", "change")
    repo, head = _check_out_pull_request(origin, monkeypatch)
    base = _git(repo, "rev-parse", "origin/main")
    fetches: list[list[str]] = []
    run = cli._run

    def fetch_other() -> None:
        argv = [word.replace("42", "43").replace("refs/heads/main", "refs/heads/other") for word in fetches[0]]
        assert run(argv, cwd=str(repo)).returncode == 0

    def run_and_note(argv, **kwargs):
        result = run(argv, **kwargs)
        if argv[:2] == ["git", "fetch"]:
            fetches.append(argv)
            if when == "after the fetch":
                fetch_other()
        return result

    monkeypatch.setattr(cli, "_run", run_and_note)
    context = _review_pull_request(monkeypatch)
    if when == "during the review":
        fetch_other()
    assert context.base_sha == base
    changed = _git(repo, "diff", context.diff_range)
    assert "+42" in changed and "43" not in changed
    assert _git(repo, "rev-parse", context.diff_range.partition("...")[2]) == head


def _launched_with(tmp_path: Path, monkeypatch, *flags: str, conf: str = "", branch_conf: str = "") -> cli.GateContext:
    """The context a ``--branch`` review hands its agents, with ``conf`` as the base's gate.conf and
    ``branch_conf`` as the branch's own."""
    tmp_path.mkdir(exist_ok=True)
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("one\n")
    (tmp_path / "gate.conf").write_text(conf)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "change")
    (tmp_path / "a.py").write_text("two\n")
    (tmp_path / "gate.conf").write_text(branch_conf or conf)
    _git(tmp_path, "commit", "-qam", "change")

    def launch(*args, **kwargs):
        raise _Launched(next(a for a in args if isinstance(a, cli.GateContext)))

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_require_bin", lambda name: None)
    monkeypatch.setattr(cli, "_run_agent", launch)
    with pytest.raises(_Launched) as launched:
        cli.run_gate(cli.build_parser().parse_args(["gate", "--branch", "main", *flags]))
    return launched.value.args[0]


@pytest.mark.parametrize("provider", ["codex", "gemini", "cursor"])
@pytest.mark.parametrize("named_in", ["flag", "gate.conf"])
def test_a_lane_without_limits_runs_only_when_trusted_is_typed(
    provider: str, named_in: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    flags = ["--provider", provider] if named_in == "flag" else []
    conf = "execution=trusted\n" + ("" if flags else f"provider={provider}\n")
    with pytest.raises(cli.GateError, match="--execution trusted"):
        _launched_with(tmp_path / "refused", monkeypatch, *flags, conf=conf)
    context = _launched_with(tmp_path / "typed", monkeypatch, *flags, "--execution", "trusted", conf=conf)
    assert context.execution_tier == "trusted"
    assert "not limited to this repo" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("conf", "branch_conf", "flags", "tier", "noted"),
    [
        ("", "", [], "readonly", False),
        ("execution=trusted\n", "", [], "readonly", True),
        ("", "execution=trusted\n", [], "readonly", False),
        ("", "", ["--execution", "trusted"], "trusted", False),
    ],
    ids=["default", "asked for by the base", "asked for by the change", "typed"],
)
def test_only_a_typed_flag_lifts_the_limits(
    conf: str, branch_conf: str, flags: list[str], tier: str, noted: bool, tmp_path: Path, monkeypatch, capsys
) -> None:
    context = _launched_with(tmp_path, monkeypatch, *flags, conf=conf, branch_conf=branch_conf)
    assert context.execution_tier == tier
    assert bool(context.files_root) is (tier == "readonly")
    assert ("asks for execution=trusted" in capsys.readouterr().err) is noted


# --- the posted comment ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "![x](https://example.com/x.png)",
        "[click me](https://example.com/)",
        "![x][ref]",
        "[ref]: https://example.com/",
    ],
)
def test_model_text_cannot_embed_an_image_or_a_disguised_link(text: str) -> None:
    out = render.sanitize_inline(text)
    for live in ("![", "](", "][", "]:"):
        assert live not in out


def test_brackets_in_an_ordinary_path_are_left_alone() -> None:
    assert render.sanitize_inline("app/[id]/page.tsx") == "app/[id]/page.tsx"


# --- install.sh ------------------------------------------------------------------------------


@pytest.mark.parametrize("link", [".github", ".gitignore", "REVIEW_RULES.md", ".claude", ".github/review-agents"])
@pytest.mark.parametrize("dangling", [False, True])
def test_install_does_not_write_through_a_symlink_out_of_the_repo(link: str, dangling: bool, tmp_path: Path) -> None:
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    (repo / link).parent.mkdir(parents=True)
    outside.mkdir()
    is_file = link in (".gitignore", "REVIEW_RULES.md")
    destination = outside / "destination"
    if not dangling:
        destination.write_text("mine\n") if is_file else destination.mkdir()
    (repo / link).symlink_to(destination)
    proc = subprocess.run(
        ["bash", str(ROOT / "install.sh"), str(repo), "--claude"],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")},
        capture_output=True,
        text=True,
        check=False,
    )
    if dangling:
        assert not destination.exists()
    elif is_file:
        assert destination.read_text() == "mine\n"
    else:
        assert list(destination.iterdir()) == []
    # A REVIEW_RULES.md that exists and differs is left alone and reported; every other case stops.
    if not (link == "REVIEW_RULES.md" and not dangling):
        assert proc.returncode != 0
        assert "refusing to write" in proc.stderr + proc.stdout
