"""pantheon.reviewer — how Claude Code is started, what it is handed, and when a run is refused."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pantheon import reviewer, reviewtools, verdict
from pantheon.reviewer import TOOLS, ReviewerError, Watch

ROOT = Path(__file__).resolve().parent.parent
EVERY_CREDENTIAL = {
    "ANTHROPIC_API_KEY": "key",
    "CLAUDE_CODE_OAUTH_TOKEN": "token",
    "AWS_ACCESS_KEY_ID": "aws",
    "AWS_SECRET_ACCESS_KEY": "aws",
    "GOOGLE_APPLICATION_CREDENTIALS": "/keys/google.json",
    "GH_TOKEN": "gh",
    "GITHUB_TOKEN": "gh",
    "OPENAI_API_KEY": "openai",
    "GEMINI_API_KEY": "gemini",
    "NPM_TOKEN": "npm",
    "SSH_AUTH_SOCK": "/tmp/agent",
    "ANTHROPIC_BASE_URL": "https://example.com",
    "CLAUDE_CODE_EXTRA": "x",
    # Not credentials, but each can make a program load code or settings.
    "NODE_OPTIONS": "--require x",
    "LD_PRELOAD": "x.so",
    "PYTHONPATH": "/x",
    "GIT_CONFIG_GLOBAL": "/x",
}


@pytest.mark.parametrize(
    ("switches", "kept"),
    [
        ({}, {"ANTHROPIC_API_KEY"}),
        ({"ANTHROPIC_API_KEY": ""}, {"CLAUDE_CODE_OAUTH_TOKEN"}),
        ({"ANTHROPIC_API_KEY": "", "CLAUDE_CODE_OAUTH_TOKEN": ""}, set()),
        (
            {"CLAUDE_CODE_USE_BEDROCK": "1"},
            {"CLAUDE_CODE_USE_BEDROCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"},
        ),
        ({"CLAUDE_CODE_USE_VERTEX": "true"}, {"CLAUDE_CODE_USE_VERTEX", "GOOGLE_APPLICATION_CREDENTIALS"}),
    ],
    ids=["key", "token", "saved login", "bedrock", "vertex"],
)
def test_the_reviewer_gets_one_way_to_sign_in(switches, kept, monkeypatch, tmp_path) -> None:
    for name, value in (EVERY_CREDENTIAL | switches).items():
        monkeypatch.setenv(name, value)
    env = reviewer.reviewer_env(str(tmp_path / "repo"), str(tmp_path))
    assert {name for name in env if name in EVERY_CREDENTIAL | switches} == kept
    own_home = kept in ({"ANTHROPIC_API_KEY"}, {"CLAUDE_CODE_OAUTH_TOKEN"})
    assert (env["HOME"] == str(tmp_path / "home")) is own_home
    if own_home:
        assert os.listdir(env["HOME"]) == [] and env["CLAUDE_CONFIG_DIR"].startswith(env["HOME"])


def test_nothing_from_the_repo_gets_onto_the_path_or_into_the_settings(monkeypatch, tmp_path, capsys) -> None:
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    (repo / "bin/claude").write_text("#!/bin/sh\n")
    (repo / "bin/claude").chmod(0o755)
    (tmp_path / "sneaky").symlink_to(repo / "bin")
    monkeypatch.setenv("PATH", f"{repo}/bin:bin:.::{tmp_path}/sneaky:/usr/bin")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(repo / ".claude"))
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    env = reviewer.reviewer_env(str(repo), str(tmp_path))
    assert env["PATH"] == "/usr/bin" and "CLAUDE_CONFIG_DIR" not in env
    assert "CLAUDE_CONFIG_DIR points inside the repo" in capsys.readouterr().err
    assert reviewer.find_claude(str(repo)) != str(repo / "bin/claude")


@pytest.mark.parametrize(
    "name",
    [
        "CLAUDE_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "TMPDIR",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ],
)
def test_a_setting_that_points_into_the_repo_is_dropped(name, monkeypatch, tmp_path) -> None:
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    if name.startswith("AWS"):
        monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    if name.startswith(("GOOGLE", "CLOUDSDK")):
        monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "1")
    for folder, kept in ((tmp_path / "repo" / "x", False), (tmp_path / "elsewhere", True)):
        folder.mkdir(parents=True)
        monkeypatch.setenv(name, str(folder))
        assert (reviewer.reviewer_env(str(tmp_path / "repo"), str(tmp_path)).get(name) == str(folder)) is kept


@pytest.mark.parametrize("key", ["key", ""], ids=["key", "saved login"])
def test_what_every_reviewer_is_told(key, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:1")
    env = reviewer.reviewer_env(str(tmp_path / "repo"), str(tmp_path))
    assert env["CLAUDE_CODE_DISABLE_ATTACHMENTS"] == "1", "or `@some/file` in a pull request loads that file"
    assert int(env["MAX_MCP_OUTPUT_TOKENS"]) >= 4 * reviewtools.PAGE_CHARS, "or Claude Code may cut a page"
    assert env["DISABLE_AUTOUPDATER"] == "1" and env["HTTPS_PROXY"] == "http://proxy:1"


def test_the_schema_is_no_stricter_than_the_decision() -> None:
    command = reviewer.command("/bin/claude", "", "/tmp/spec.json")
    schema = json.loads(command[command.index("--json-schema") + 1])
    finding = schema["properties"]["findings"]["items"]
    assert set(schema["required"]) == verdict.REQUIRED_KEYS and finding["required"] == ["severity"]
    anything = {"string", "number", "boolean", "object", "array", "null"}
    for shown in (
        schema["properties"]["summary"],
        *(finding["properties"][k] for k in ("file", "line", "issue", "scenario")),
    ):
        assert set(shown["type"]) == anything

    def rules(node: dict) -> set[str]:
        parts = [*node.get("properties", {}).values(), *([node["items"]] if "items" in node else [])]
        return set(node).union(*(rules(part) for part in parts))

    assert rules(schema) == {"type", "properties", "required", "items"}, "a limit on what a field holds"


def test_home_is_the_accounts_own_and_not_what_the_environment_says(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert reviewer.reviewer_env(str(tmp_path / "repo"), str(tmp_path)).get("HOME") != str(tmp_path)


def test_the_command_line_asks_for_no_tools_but_these() -> None:
    command = reviewer.command("/bin/claude", "", "/tmp/spec.json")

    def after(flag: str) -> str:
        return command[command.index(flag) + 1]

    assert after("--tools") == "" and after("--setting-sources") == ""
    assert after("--permission-mode") == "dontAsk" and after("--model") == "opus"
    assert set(after("--allowedTools").split(",")) == TOOLS and len(TOOLS) == 4
    assert {"--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"} <= set(command)
    server = json.loads(after("--mcp-config"))["mcpServers"]
    assert list(server) == ["pantheon"]
    assert server["pantheon"]["args"][0] == "-i" and "-I" in server["pantheon"]["args"]


# --- The watch on what Claude Code says -------------------------------------------------------------------


def _init(tools) -> dict:
    return {"type": "system", "subtype": "init", "tools": tools}


GOOD = [*TOOLS, "StructuredOutput"]


@pytest.mark.parametrize("tools", [[*GOOD, "Bash"], [*GOOD, "mcp__other__x"], [*GOOD, "Read"], [*GOOD, "Task"]])
def test_one_tool_too_many_stops_the_run(tools) -> None:
    with pytest.raises(ReviewerError, match="tools it must not have"):
        Watch().see(_init(tools))


@pytest.mark.parametrize("tools", [None, [], ["StructuredOutput"], sorted(TOOLS)[1:], "mcp__pantheon__diff"])
def test_a_missing_tool_stops_the_run(tools) -> None:
    with pytest.raises(ReviewerError, match="didn't start this package's tools"):
        Watch().see(_init(tools))


def test_a_later_list_is_checked_too() -> None:
    watch = Watch()
    watch.see(_init(GOOD))
    with pytest.raises(ReviewerError):
        watch.see(_init([*GOOD, "Bash"]))


def test_work_before_the_list_stops_the_run() -> None:
    with pytest.raises(ReviewerError, match="didn't say which tools"):
        Watch().see({"type": "assistant", "message": {"content": []}})


def test_an_answer_from_another_tool_stops_the_run_and_a_refusal_does_not() -> None:
    watch = Watch()
    watch.see(_init(GOOD))
    watch.see({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Bash"}]}})
    result = {"type": "tool_result", "tool_use_id": "1"}
    watch.see({"type": "user", "message": {"content": [result | {"is_error": True}]}})
    with pytest.raises(ReviewerError, match="got an answer from 'Bash'"):
        watch.see({"type": "user", "message": {"content": [result]}})


def _use(name: str, number: int, message: str | None = None) -> dict:
    content = [{"type": "tool_use", "id": str(number), "name": name}]
    return {"type": "assistant", "message": {"id": message or f"m{number}", "content": content}}


def _got(number: int) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": str(number)}]}}


DIFF, ANSWER = "mcp__pantheon__diff", "StructuredOutput"


@pytest.mark.parametrize(
    ("messages", "early"),
    [
        ([_use(DIFF, 1), _got(1), _use(ANSWER, 2), _got(2)], False),
        ([_use(DIFF, 1), _use(ANSWER, 2), _got(1), _got(2)], True),
        ([_use(ANSWER, 1), _use(DIFF, 2), _got(1), _got(2)], True),
        ([_use(DIFF, 1), _use(DIFF, 2), _got(1), _use(ANSWER, 3), _got(2)], True),
        ([_use(DIFF, 1), _use(ANSWER, 2), _got(1), _got(2), _use(ANSWER, 3), _got(3)], False),
        ([_use(DIFF, 1), _got(1)], False),
        ([_use(DIFF, 1, "m"), _got(1), _use(ANSWER, 2, "m"), _got(2)], True),
        ([_use(DIFF, 1, "m"), _got(1), _use(ANSWER, 2, "m"), _got(2), _use(ANSWER, 3), _got(3)], False),
    ],
    ids=[
        "in order",
        "same turn",
        "before",
        "one still open",
        "second verdict",
        "no verdict call",
        "same message",
        "then again",
    ],
)
def test_the_order_of_a_runs_messages(messages, early) -> None:
    watch = Watch()
    for message in (_init(GOOD), *messages):
        watch.see(message)
    assert watch.early is early


def test_messages_without_ids_cannot_be_told_apart() -> None:
    watch = Watch()
    messages = (_init(GOOD), _use(DIFF, 1), _got(1), _use(ANSWER, 2))
    for message in messages:
        message.get("message", {}).pop("id", None)
        watch.see(message)
    assert watch.early


# --- A whole run, with a stand-in for Claude Code -----------------------------------------------------------


def _run(repo, claude, tmp_path, timeout: float = 30) -> str:
    change = repo.as_change()
    spec = tmp_path / "spec.json"
    commits = {"head": change.head, "fork": change.fork, "base": change.base}
    spec.write_text(json.dumps({"repo": change.repo, "commits": commits, "record": str(tmp_path / "record")}))
    return reviewer.run(
        "# Artemis\n",
        model="",
        repo=change.repo,
        spec_file=str(spec),
        scratch=str(tmp_path),
        timeout=timeout,
        claude=claude.path,
    )


def test_a_good_run(repo, claude, tmp_path) -> None:
    repo.change({"calc.py": "x = 1\n"})
    assert json.loads(_run(repo, claude, tmp_path))["verdict"] == "SHIP"
    seen = claude.seen()
    assert seen["files"] == [] and not seen["cwd"].startswith(str(repo.path))
    assert "x = 1" in claude.answers()[0]["content"][0]["text"]


def test_a_run_with_a_tool_too_many_is_killed_before_it_does_anything(repo, claude, tmp_path) -> None:
    repo.change({"calc.py": "x = 1\n"})
    effect, child = tmp_path / "effect", tmp_path / "child"
    claude.plan(offered=[*GOOD, "Bash"], pause=1, effect=str(effect), child=f"sleep 1; touch {child}")
    with pytest.raises(ReviewerError, match="Bash"):
        _run(repo, claude, tmp_path)
    time.sleep(1.5)
    assert not effect.exists() and not child.exists()


def test_a_run_that_takes_too_long_is_killed_with_its_children(repo, claude, tmp_path) -> None:
    repo.change({"calc.py": "x = 1\n"})
    child = tmp_path / "child"
    claude.plan(pause=30, child=f"sleep 2; touch {child}")
    started = time.monotonic()
    with pytest.raises(ReviewerError, match="longer than 1 seconds"):
        _run(repo, claude, tmp_path, timeout=1)
    assert time.monotonic() - started < 6
    time.sleep(1.5)
    assert not child.exists()


@pytest.mark.parametrize(
    ("plan", "said"),
    [
        ({"offered": None, "calls": []}, "gave no verdict"),
        ({"offered": None}, "didn't say which tools"),
        ({"result": {"structured_output": None, "result": "Credit balance is too low"}}, "Credit balance is too low"),
        ({"first": ["not json", "[]", "3"], "result": {"structured_output": None}}, "gave no verdict"),
    ],
)
def test_a_run_without_a_verdict_is_an_error(repo, claude, tmp_path, plan, said) -> None:
    repo.change({"calc.py": "x = 1\n"})
    claude.plan(**plan)
    with pytest.raises(ReviewerError, match=said):
        _run(repo, claude, tmp_path)


def test_claude_missing_or_broken(repo, claude, tmp_path, monkeypatch) -> None:
    repo.change({"calc.py": "x = 1\n"})
    (claude.folder / "claude").write_text("#!/nowhere/python\n")
    with pytest.raises(ReviewerError, match="could not be started"):
        _run(repo, claude, tmp_path)
    monkeypatch.setattr(reviewer, "filtered_path", lambda repo: "/nowhere")
    claude.path = ""
    with pytest.raises(ReviewerError, match="isn't on PATH"):
        _run(repo, claude, tmp_path)


def test_a_claude_planted_in_an_outer_repo_is_not_run(repo, tmp_path, monkeypatch) -> None:
    """From inside a submodule, the repo around it is as untrusted as the submodule."""
    library = type(repo)(tmp_path / "library")
    library.base({"a.py": "x = 1\n"})
    repo.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library.path), "lib")
    planted = repo.path / "tools" / "claude"
    planted.parent.mkdir()
    planted.write_text("#!/bin/sh\n")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", f"{planted.parent}:/usr/bin")
    monkeypatch.chdir(repo.path / "lib")
    assert not (reviewer.find_claude(str(repo.path / "lib")) or "").startswith(str(tmp_path))
    link = tmp_path / "elsewhere"
    link.symlink_to(planted.parent)
    monkeypatch.setenv("PATH", str(link))
    assert reviewer.find_claude(str(repo.path / "lib")) is None


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_being_told_to_stop_stops_the_reviewer_too(repo, claude, tmp_path, name) -> None:
    repo.change({"calc.py": "x = 1\n"})
    mark = tmp_path / "still-running"
    path = os.path.dirname(claude.plan(pause=30, child=f"sleep 3; touch {mark}"))
    env = {"PATH": path + ":/usr/bin:/bin", "ANTHROPIC_API_KEY": "k", "PYTHONPATH": str(ROOT)}
    process = subprocess.Popen(
        [sys.executable, "-m", "pantheon.cli", "gate", "--branch", "main"],
        cwd=repo.path,
        env=env,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 15
    while not list(tmp_path.glob("**/*.seen.json")) and time.monotonic() < deadline:
        time.sleep(0.05)
    process.send_signal(getattr(signal, name))
    process.communicate(timeout=10)
    assert process.returncode == 128 + getattr(signal, name)
    time.sleep(3.5)
    assert not mark.exists()
    assert not os.path.exists(claude.seen()["cwd"])


def test_a_run_that_ended_in_an_error_gives_no_verdict(repo, claude, tmp_path) -> None:
    claude.plan(result={"is_error": True})
    with pytest.raises(ReviewerError, match="gave no verdict"):
        _run(repo, claude, tmp_path)


def test_the_verdict_is_a_message_of_its_own(repo, claude, tmp_path) -> None:
    repo.change({"calc.py": "x = 1\n"})
    early = [json.dumps(m) for m in (_init(GOOD), _use(DIFF, 90), _use(ANSWER, 91), _got(90), _got(91))]
    claude.plan(first=early, calls=[])
    with pytest.raises(ReviewerError, match="wasn't a message of its own"):
        _run(repo, claude, tmp_path)
