"""Shared by the pytest files: a throwaway repo, and a stand-in for Claude Code."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pantheon import review

ROOT = Path(__file__).resolve().parent.parent
_ID = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
# git's own clean-up can go on after a command ends, and change files while a test looks at them.
_ID += ["-c", "maintenance.auto=false", "-c", "gc.auto=0"]
GOOD_WORDS = {"artemis": "SHIP", "apollo": "ACCEPT", "socrates": "GO", "diogenes": "LEAN", "plato": "COHERENT"}


class Repo:
    """``main`` is also ``origin/main``. ``base()`` commits there, ``change()`` on the branch ``feat``."""

    def __init__(self, path: Path):
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, **kwargs) -> str:
        done = subprocess.run(["git", *_ID, *args], cwd=self.path, check=True, capture_output=True, **kwargs)
        return done.stdout.decode("utf-8", "surrogateescape").strip()

    def write(self, files: dict[str, str | bytes | None]) -> None:
        for name, content in files.items():
            path = self.path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                path.unlink()
            else:
                path.write_bytes(content.encode() if isinstance(content, str) else content)

    def _commit(self, files: dict[str, str | bytes | None], message: str) -> str:
        self.write(files)
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def base(self, files: dict[str, str | bytes | None], message: str = "base") -> str:
        sha = self._commit(files, message)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        return sha

    def change(self, files: dict[str, str | bytes | None], message: str = "change") -> str:
        if self.git("rev-parse", "--abbrev-ref", "HEAD") == "main":
            self.git("checkout", "-q", "-b", "feat")
        return self._commit(files, message)

    def as_change(self, **more) -> review.Change:
        fork = self.git("merge-base", "origin/main", "HEAD")
        return review.Change(
            repo=str(self.path),
            name="me/repo",
            head=self.git("rev-parse", "HEAD"),
            fork=fork,
            base=self.git("rev-parse", "origin/main"),
            base_branch="main",
            **({"number": "7", "title": "A title"} | more),
        )


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    made = Repo(tmp_path / "repo")
    made.base({"calc.py": "def add(a, b):\n    return a + b\n", "README.md": "# Calc\n"})
    made.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return made


# Speaks as much of Claude Code's output format as pantheon.reviewer reads, and really starts the tool
# server it is given. The plan says what the "model" does.
_FAKE = """#!{python}
import json, os, subprocess, sys, time
plan = json.load(open({plan!r}))
args, prompt = sys.argv[1:], sys.stdin.read()
agent = prompt[prompt.index("# ") + 2:].split()[0].lower()
def say(**message):
    print(json.dumps(message), flush=True)
json.dump(dict(args=args, env=dict(os.environ), cwd=os.getcwd(), files=os.listdir("."), prompt=prompt),
          open(os.path.join({folder!r}, agent + ".seen.json"), "w"))
for line in plan.get("first", []):
    print(line, flush=True)
if plan.get("child"):
    subprocess.Popen(["/bin/sh", "-c", plan["child"]])
server = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["pantheon"]
tools = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
def ask(n, method, **params):
    tools.stdin.write(json.dumps(dict(jsonrpc="2.0", id=n, method=method, params=params)).encode() + b"\\n")
    tools.stdin.flush()
    return json.loads(tools.stdout.readline())["result"]
ask(1, "initialize", protocolVersion="2025-06-18")
names = ["mcp__pantheon__" + t["name"] for t in ask(2, "tools/list")["tools"]]
offered = plan.get("offered", names + ["StructuredOutput"])
if offered is not None:
    say(type="system", subtype="init", tools=offered)
time.sleep(plan.get("pause", 0))
if plan.get("effect"):
    open(plan["effect"], "w").close()
answers = []
for n, (tool, given) in enumerate(plan.get("calls", [["diff", {{}}]])):
    ours = tool in ("diff", "read", "search", "list")
    full = "mcp__pantheon__" + tool if ours else tool
    say(type="assistant", message=dict(content=[dict(type="tool_use", id=str(n), name=full, input=given)]))
    got = ask(10 + n, "tools/call", name=tool, arguments=given) if ours else dict(content="done")
    answers.append(got)
    result = dict(type="tool_result", tool_use_id=str(n), content=got["content"], is_error=got.get("isError", False))
    say(type="user", message=dict(content=[result]))
json.dump(answers, open(os.path.join({folder!r}, agent + ".answers.json"), "w"))
verdict = dict(agent=agent, verdict={words!r}[agent], has_blocker=False, findings=[], summary="fine")
verdict.update(plan.get("verdict", {{}}))
result = dict(type="result", structured_output=verdict)
result.update(plan.get("result", {{}}))
say(**result)
"""


class FakeClaude:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = str(folder / "claude")

    def plan(self, **plan) -> str:
        self.folder.mkdir(exist_ok=True)
        (self.folder / "plan.json").write_text(json.dumps(plan))
        text = _FAKE.format(
            python=sys.executable, plan=str(self.folder / "plan.json"), folder=str(self.folder), words=GOOD_WORDS
        )
        (self.folder / "claude").write_text(text)
        os.chmod(self.path, 0o755)
        return self.path

    def seen(self, agent: str = "artemis") -> dict:
        return json.loads((self.folder / f"{agent}.seen.json").read_text())

    def answers(self, agent: str = "artemis") -> list[dict]:
        return json.loads((self.folder / f"{agent}.answers.json").read_text())


@pytest.fixture
def claude(tmp_path: Path) -> FakeClaude:
    fake = FakeClaude(tmp_path / "bin")
    fake.plan()
    return fake


@pytest.fixture(autouse=True)
def _no_real_credentials(monkeypatch) -> None:
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")
