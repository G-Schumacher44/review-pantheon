"""The GitHub Action: ``pantheon.action``, and the steps around it in action.yml."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT

from pantheon import review

ACTION = (ROOT / "action.yml").read_text(encoding="utf-8")


@pytest.fixture
def act(repo, claude, tmp_path):
    """Runs action.py the way action.yml does, from a checkout that carries modules of its own."""

    def go(change_event=None, **settings) -> tuple[int, str, dict[str, str], str]:
        repo.write({"json.py": "raise SystemExit('hijacked')", "pantheon/__init__.py": "raise SystemExit('hijacked')"})
        event = {
            "repository": {"default_branch": "main"},
            "pull_request": {
                "number": 7,
                "title": "THE TITLE",
                "body": "THE CLAIM",
                "base": {"sha": repo.git("rev-parse", "origin/main"), "ref": "main"},
                "head": {"sha": repo.git("rev-parse", "HEAD"), "repo": {"full_name": "me/repo"}},
            },
        }
        if change_event:
            change_event(event)
        (tmp_path / "event.json").write_text(json.dumps(event))
        out = tmp_path / "output"
        out.write_text("")
        env = {
            "PATH": "/usr/bin:/bin",
            "GITHUB_EVENT_PATH": str(tmp_path / "event.json"),
            "GITHUB_REPOSITORY": "me/repo",
            "GITHUB_REF_NAME": "feat",
            "GITHUB_WORKSPACE": str(repo.path),
            "GITHUB_OUTPUT": str(out),
            "RUNNER_TEMP": str(tmp_path),
            "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_OAUTH_TOKEN": "token",
            "PANTHEON_CLAUDE": claude.path,
            "PANTHEON_AGENTS": "artemis apollo",
            "PANTHEON_MODE": "gate",
        } | {f"PANTHEON_{name}": value for name, value in settings.items()}
        script = str(ROOT / "pantheon/action.py")
        done = subprocess.run(
            [sys.executable, "-I", script], cwd=repo.path, env=env, capture_output=True, text=True, timeout=60
        )
        outputs = dict(line.split("=", 1) for line in out.read_text().splitlines())
        comment = Path(outputs["comment_file"]).read_text() if "comment_file" in outputs else ""
        return done.returncode, done.stdout + done.stderr, outputs, comment

    return go


def test_a_pull_request(repo, claude, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    code, log, outputs, comment = act()
    assert (code, outputs["color"]) == (0, "green"), log
    assert "| artemis |" in comment and "| apollo |" in comment and "advisory" not in comment
    seen = claude.seen("apollo")
    assert "THE TITLE" in seen["prompt"] and "THE CLAIM" in seen["prompt"] and "Repo: me/repo" in seen["prompt"]
    assert seen["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "token" and "ANTHROPIC_API_KEY" not in seen["env"]
    assert not [name for name in seen["env"] if name.startswith(("GITHUB", "RUNNER", "PANTHEON"))]


def test_the_base_comes_from_the_checkout(repo, claude, act) -> None:
    named = repo.git("rev-parse", "origin/main")
    repo.base({"REVIEW_RULES.md": "NEW RULE\n", "calc.py": "x = 'base'\n"})
    repo.change({"new.py": "y = 1\n"})
    repo.change({"calc.py": "def add(a, b):\n    return a + b\n"})
    repo.git("branch", "-f", "main", named)
    code, log, _, comment = act(lambda e: e["pull_request"]["base"].update(sha=named))
    assert code == 0 and "NEW RULE" in claude.seen("artemis")["prompt"], log
    assert "-x = 'base'" in str(claude.answers("artemis"))
    assert "Reviewed as a change to 'main'." in comment


def test_a_pull_request_with_nothing_new_says_so(repo, claude, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    code, log, outputs, _ = act()
    assert code == 1 and "every commit here is already on main" in log and not outputs


def test_the_settings_of_a_workflow_are_used(repo, claude, act) -> None:
    persona = (ROOT / "agents/apollo.md").read_text(encoding="utf-8") + "MY PERSONA\n"
    repo.base({"MY_RULES.md": "MY RULE\n", "MY_SPEC.md": "MY SPEC\n", "team/apollo.md": persona})
    repo.change({"calc.py": "x = 1\n"})
    settings = {"RULES_FILE": "MY_RULES.md", "SPEC_FILE": "MY_SPEC.md", "PERSONAS_PATH": "team", "MODEL": "sonnet"}
    code, log, _, comment = act(AGENTS="apollo", **settings)
    seen = claude.seen("apollo")
    assert code == 0 and "| artemis |" not in comment, log
    assert all(text in seen["prompt"] for text in ("MY RULE", "MY SPEC", "MY PERSONA"))
    assert seen["args"][seen["args"].index("--model") + 1] == "sonnet"


def test_a_blocker_is_red_and_is_left_to_the_next_step_to_enforce(repo, claude, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    claude.plan(verdict={"has_blocker": True, "verdict": "SHIP\ncolor=green"})
    code, _, outputs, _ = act()
    assert (code, outputs["color"]) == (0, "red")
    assert set(outputs) == {"color", "comment_file"}


@pytest.mark.parametrize("fork", [{"full_name": "stranger/repo"}, None], ids=["fork", "deleted fork"])
def test_a_fork_is_not_reviewed(repo, claude, act, fork) -> None:
    repo.change({"calc.py": "x = 1\n"})
    code, _, outputs, comment = act(lambda e: e["pull_request"]["head"].update(repo=fork))
    assert (code, outputs["color"]) == (0, "unverified") and "from forks aren't reviewed" in comment
    assert not (claude.folder / "artemis.seen.json").exists()


@pytest.mark.parametrize(
    ("break_it", "said"),
    [
        (lambda e: e["pull_request"]["head"].update(sha="--output=x"), "no usable commit id at pull_request.head.sha"),
        (lambda e: e["pull_request"]["base"].update(ref="gone"), "origin/gone isn't in this checkout. Set fetch-depth"),
        (lambda e: e["pull_request"]["base"].update(ref=None), "doesn't say which branch to compare with"),
        (lambda e: e["pull_request"]["head"].update(sha="1" * 40), "In a shallow clone, fetch the rest first"),
        (lambda e: e.clear(), "doesn't say which branch to compare with"),
    ],
)
def test_a_review_that_cannot_start_fails_the_gate_and_not_counsel(repo, act, break_it, said) -> None:
    repo.change({"calc.py": "x = 1\n"})
    code, log, outputs, _ = act(break_it)
    assert code == 1 and "::error::" in log and said in log and not outputs
    code, log, outputs, comment = act(break_it, MODE="counsel")
    assert code == 0 and outputs["color"] == "unverified" and "NOT GATED" in comment and "advisory" in comment


def test_claude_code_missing_fails_the_gate(repo, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    code, log, _, _ = act(CLAUDE="")
    assert code == 1 and "Claude Code wasn't installed" in log


def test_counsel_started_by_hand_on_a_branch(repo, claude, act) -> None:
    repo.base({"REVIEW_RULES.md": "OLD RULE\n"})
    repo.change({"calc.py": "x = 1\n"})
    repo.git("checkout", "-q", "main")
    repo.base({"REVIEW_RULES.md": "NEW RULE\n", "README.md": "MOVED ON\n"})
    repo.git("checkout", "-q", "feat")
    code, _, outputs, comment = act(lambda e: e.pop("pull_request"), MODE="counsel")
    assert (code, outputs["color"]) == (0, "green")
    assert comment.startswith("> **🔭 review-pantheon counsel — advisory, not a gate.**")
    assert all(f"| {agent} |" in comment for agent in review.COUNSEL_AGENTS) and "| artemis |" not in comment
    prompt = claude.seen("plato")["prompt"]
    assert "NEW RULE" in prompt and "OLD RULE" not in prompt and "no pull request title" in prompt
    assert "MOVED ON" not in claude.answers("plato")[0]["content"][0]["text"]


def test_a_red_counsel_is_still_only_advice(repo, claude, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    claude.plan(verdict={"has_blocker": True, "summary": "THE REASON"})
    code, _, outputs, comment = act(MODE="counsel")
    assert (code, outputs["color"]) == (0, "red") and "advisory" in comment and "THE REASON" in comment


def test_inputs_from_older_workflows_still_work(repo, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    code, log, outputs, _ = act(EXECUTION="trusted", AGENTS="\n  artemis\n\n  apollo\n")
    assert (code, outputs["color"]) == (0, "green")
    assert "::warning::" in log and "'execution' input has no effect" in log


def test_quoted_text_cannot_give_the_runner_commands(repo, claude, act) -> None:
    repo.change({"calc.py": "x = 1\n"})
    claude.plan(verdict={"summary": "a\n::error::forged"})
    _, log, _, _ = act()
    word = re.search(r"^::stop-commands::([0-9a-f]{32})$", log, re.M)
    assert word and log.index(word[0]) < log.index("### ") < log.index(f"::{word[1]}::\n")


# --- action.yml ----------------------------------------------------------------------------------------------


def _step(name: str) -> str:
    found = [s for s in re.split(r"^    - (?=name: )", ACTION, flags=re.M) if s.startswith(f"name: {name}\n")]
    assert len(found) == 1, name
    return found[0]


def test_the_step_with_the_model_has_no_github_token_and_the_other_way_round() -> None:
    review_step, comment_step = _step("Review"), _step("Post the comment")
    assert "github.token" not in review_step and "inputs.github_token" not in ACTION
    assert "CLAUDE_CODE_OAUTH_TOKEN" in review_step and "ANTHROPIC_API_KEY" in review_step
    assert "GH_TOKEN: ${{ github.token }}" in comment_step
    for secret in ("claude_code_oauth_token", "anthropic_api_key"):
        assert secret not in comment_step + _step("Install Claude Code") + _step("Enforce gate result")
    assert ACTION.count("github.token }}") == 1


def test_the_comment_step_names_its_repository() -> None:
    assert "GH_REPO: ${{ github.repository }}" in _step("Post the comment")


def test_every_setting_of_a_workflow_reaches_the_review() -> None:
    names = ["mode", "agents", "personas_path", "rules_file", "spec_file", "model", "execution"]
    for name in names:
        assert f"        PANTHEON_{name.upper()}: ${{{{ inputs.{name} }}}}\n" in _step("Review")


def test_the_review_runs_the_claude_code_that_was_just_installed() -> None:
    assert "        PANTHEON_CLAUDE: ${{ steps.install.outputs.claude }}\n" in _step("Review")
    install = _step("Install Claude Code")
    assert "  id: install\n" in install and 'echo "claude=$CLAUDE" >> "$GITHUB_OUTPUT"' in install


def test_python_starts_where_the_repo_cannot_reach_it() -> None:
    calls = re.findall(r"python3[^\n]*", ACTION[ACTION.index("runs:\n") :])
    assert len(calls) == 2 and all(re.match(r'python3 -I "\$ACTION_PATH/pantheon/\w+\.py"', call) for call in calls)
    assert "uses:" not in ACTION[ACTION.index("runs:\n") :]


def test_nothing_a_pull_request_says_is_put_in_a_step() -> None:
    for text in ("title", "body", "head.ref", "head_ref"):
        assert not re.search(rf"\$\{{\{{[^}}]*pull_request\.{re.escape(text)}\b", ACTION)
    assert "github.head_ref" not in ACTION


@pytest.mark.parametrize(
    ("event", "mode", "allowed"),
    [
        ("pull_request", "gate", True),
        ("pull_request", "counsel", True),
        ("workflow_dispatch", "counsel", True),
        ("workflow_dispatch", "gate", False),
        ("pull_request_" + "target", "counsel", False),
        ("pull_request_review_comment", "gate", False),
        ("push", "gate", False),
        ("", "gate", False),
    ],
)
def test_the_triggers_it_runs_under(event, mode, allowed) -> None:
    assert (_bash("Require an allowed trigger", EVENT_NAME=event, MODE=mode).returncode == 0) is allowed


@pytest.mark.parametrize(
    ("oauth", "key", "fork", "code", "gated"),
    [
        ("t", "", "false", 0, "gated=true"),
        ("", "k", "true", 0, "gated=true"),
        ("t", "k", "false", 1, ""),
        ("", "", "false", 1, ""),
        ("", "", "true", 0, "gated=false"),
    ],
)
def test_one_credential_and_forks_without_one(tmp_path, oauth, key, fork, code, gated) -> None:
    files = {name: str(tmp_path / name) for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY")}
    done = _bash("Assert exactly one auth input is set", OAUTH_TOKEN=oauth, API_KEY=key, IS_FORK=fork, **files)
    assert done.returncode == code
    written = (tmp_path / "GITHUB_OUTPUT").read_text() if (tmp_path / "GITHUB_OUTPUT").exists() else ""
    assert written.strip() == gated
    if gated == "gated=false":
        assert "has not been reviewed" in (tmp_path / "GITHUB_STEP_SUMMARY").read_text()


@pytest.mark.parametrize(("color", "code"), [("green", 0), ("yellow", 0), ("red", 1), ("unverified", 1), ("", 1)])
def test_only_green_and_yellow_pass_and_counsel_never_fails(color, code) -> None:
    assert _bash("Enforce gate result", COLOR=color).returncode == code
    assert _bash("Counsel result (advisory — never fails this job)", COLOR=color).returncode == 0
    when = "      if: ${{ steps.auth.outputs.gated != 'false' && inputs.mode != 'counsel' }}\n"
    assert when in _step("Enforce gate result")
    assert "continue-on-error" not in _step("Enforce gate result")
    for step in ("Install Claude Code", "Review", "Post the comment"):
        assert "      continue-on-error: ${{ inputs.mode == 'counsel' }}\n" in _step(step)


@pytest.mark.parametrize(
    ("number", "post", "posted", "summary"),
    [("7", "true", True, False), ("7", "false", False, False), ("", "true", False, True)],
)
def test_where_the_comment_goes(tmp_path, number, post, posted, summary) -> None:
    (tmp_path / "gh").write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/called\nexit 1\n')
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "comment.md").write_text("THE COMMENT\n")
    done = _bash(
        "Post the comment",
        PATH=f"{tmp_path}:/usr/bin:/bin",
        PR_NUMBER=number,
        POST_COMMENT=post,
        COMMENT_FILE=str(tmp_path / "comment.md"),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
    )
    assert done.returncode == 0, "a comment that can't be posted doesn't change the result"
    assert (tmp_path / "called").exists() is posted and (tmp_path / "summary").exists() is summary
    if posted:
        assert (tmp_path / "called").read_text().split()[:3] == ["pr", "comment", "7"]


def _bash(step: str, **env: str) -> subprocess.CompletedProcess:
    body = _step(step).split("run: |\n")[1]
    script = "\n".join(line[8:] for line in body.splitlines() if line.startswith(" " * 8) or not line.strip())
    env = {"PATH": "/usr/bin:/bin"} | env
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], env=env, capture_output=True
    )


# --- Settings people copy ----------------------------------------------------------------------------------


def _input(name: str) -> str:
    return re.search(rf"^  {name}:\n(.*?)(?=^  \w+:\n|^runs:)", ACTION, re.M | re.S)[1]


def test_every_input_from_before_is_still_accepted_and_optional() -> None:
    names = """claude_code_oauth_token anthropic_api_key github_token agents personas_path rules_file spec_file
        model post_comment execution mode"""
    for name in names.split():
        assert "required: false" in _input(name)


def test_the_action_and_the_cli_have_the_same_defaults() -> None:
    assert f'default: "{review.DEFAULT_AGENTS}"' in _input("agents")
    assert f'default: "{review.DEFAULT_RULES_FILE}"' in _input("rules_file")
    assert f'default: "{review.DEFAULT_SPEC_FILE}"' in _input("spec_file")
    assert 'default: ""' in _input("model") and "Defaults to\n      opus." in _input("model")
    assert 'default: "gate"' in _input("mode")


def _starters() -> dict[str, str]:
    install = (ROOT / "install.sh").read_text(encoding="utf-8")
    start = install.index("\nname: review-pantheon\n")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    return {
        "examples/review-gate.yml": (ROOT / "examples/review-gate.yml").read_text(encoding="utf-8"),
        "install.sh": install[start : install.index("\nEOF", start)],
        "README.md": readme[readme.index("```yaml\nname: review-pantheon") :].split("\n```\n")[0],
    }


@pytest.mark.parametrize(
    "name", ["examples/review-gate.yml", "install.sh", "README.md", ".github/workflows/review-gate.yml"]
)
def test_the_gate_workflows_list_the_types_they_need(name) -> None:
    types = re.findall(r"^    types: \[(.*)\]$", (ROOT / name).read_text(encoding="utf-8"), re.M)
    assert types and all({"opened", "synchronize", "reopened", "edited"} <= set(t.split(", ")) for t in types)


@pytest.mark.parametrize("name", ["examples/review-gate.yml", "install.sh", "README.md"])
def test_starters_show_the_real_defaults_and_nothing_removed(name) -> None:
    body = _starters()[name]
    for key, value in (("model", "opus"), ("spec_file", review.DEFAULT_SPEC_FILE)):
        assert re.findall(rf"^          {key}: (\S+)", body, re.M) == [value]
    assert "trusted" not in body and "execution:" not in body


@pytest.mark.parametrize("mode", ["Counsel", "GATE", "gate;"])
def test_a_mode_that_does_not_exist_is_refused(mode) -> None:
    """The steps compare it in two languages that disagree about capitals."""
    done = _bash("Require an allowed trigger", EVENT_NAME="pull_request", MODE=mode)
    assert done.returncode == 1 and b"mode must be" in done.stdout
