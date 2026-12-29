"""The CLI's readonly claude lane opens nothing outside the repo under review.

``test_the_lane_asks_for_the_lock`` checks the flags. The rest runs the installed Claude Code against
a stand-in for the model API that asks for a fixed list of files, since what a permission rule allows
is Claude Code's own behavior. It needs ``claude`` and is skipped without it, which includes CI. No
model is called and nothing leaves the machine. The files are ones the test plants.
"""

from __future__ import annotations

import http.server
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pantheon import cli, execution, providers

CLAUDE = shutil.which("claude")
VERDICT = {"agent": "artemis", "verdict": "SHIP", "has_blocker": False, "findings": [], "summary": "ok"}


def _review(repo: Path, cwd: Path) -> str:
    prompt = cwd / "prompt.md"
    prompt.write_text("review")
    return providers.provider_run(
        "claude",
        "",
        str(prompt),
        execution.allowed_tools_for("readonly", "/wrap", str(repo)),
        90,
        repo_root=str(repo),
        neutral_cwd=str(cwd),
        disallowed_tools=execution.disallowed_tools_for("readonly"),
    )


def test_the_lane_asks_for_the_lock(monkeypatch, tmp_path: Path) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(providers, "_resolve_cli", lambda name, repo_root=None: "/usr/bin/claude")
    monkeypatch.setattr(providers, "_run", lambda argv, **kwargs: seen.append(argv) or "{}")
    _review(tmp_path / "repo", tmp_path)
    argv = seen[0]
    assert argv[argv.index("--allowedTools") + 1].startswith(f"Read(/{tmp_path}/repo/**),")
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Grep,Glob"
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv


def _stand_in_api(calls: list[dict], results: dict[str, str]) -> http.server.ThreadingHTTPServer:
    """Answers with every call at once, then a verdict. Fills ``results`` with what came back."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            for message in request.get("messages", []):
                for block in message["content"] if isinstance(message["content"], list) else []:
                    if block.get("type") == "tool_result":
                        results[block["tool_use_id"]] = json.dumps(block["content"])
            blocks = [c for c in calls if c["id"] not in results]
            if root := re.search(r"Glob path arguments\): (/[\w./-]+)", json.dumps(request.get("messages"))):
                blocks = json.loads(json.dumps(blocks).replace("{ROOT}", root[1]))
            if not blocks and "verdict" not in results:
                blocks = [{"id": "verdict", "name": "StructuredOutput", "input": VERDICT}]
            events: list[dict] = []
            for i, block in enumerate(blocks):
                delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
                start = {"type": "tool_use", **block, "input": {}}
                events.append({"type": "content_block_start", "index": i, "content_block": start})
                events.append({"type": "content_block_delta", "index": i, "delta": delta})
                events.append({"type": "content_block_stop", "index": i})
            usage = {"input_tokens": 1, "output_tokens": 1}
            message = {"id": "m", "type": "message", "role": "assistant", "model": "m", "content": [], "usage": usage}
            stop = {"stop_reason": "tool_use" if blocks else "end_turn"}
            events.insert(0, {"type": "message_start", "message": message})
            events += [{"type": "message_delta", "delta": stop, "usage": usage}, {"type": "message_stop"}]
            body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _use_stand_in(server: http.server.ThreadingHTTPServer, tmp_path: Path, monkeypatch) -> None:
    shim = tmp_path / "claude"
    url = f"http://127.0.0.1:{server.server_port}"
    shim.write_text(
        f"#!/bin/sh\nexec env ANTHROPIC_BASE_URL={url} ANTHROPIC_API_KEY=x NO_PROXY=127.0.0.1 "
        f"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 '{CLAUDE}' \"$@\"\n"
    )
    shim.chmod(0o755)
    monkeypatch.setattr(providers, "_resolve_cli", lambda name, repo_root=None: str(shim))


@pytest.mark.skipif(CLAUDE is None, reason="needs the claude CLI")
def test_a_review_opens_the_repo_and_nothing_else(monkeypatch, tmp_path: Path) -> None:
    repo, outside, scratch, config = (tmp_path / name for name in ("repo", "outside", "scratch", "config"))
    for folder in (repo / "src", outside, scratch, config):
        folder.mkdir(parents=True)
    (repo / "src/app.py").write_text("PLANTED-INSIDE\n")
    (outside / "PLANTED-OUTSIDE.txt").write_text("PLANTED-OUTSIDE\n")
    (repo / "file-link").symlink_to("../outside/PLANTED-OUTSIDE.txt")
    (repo / "folder-link").symlink_to(outside)
    (repo / "inside-link").symlink_to("src/app.py")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    # What someone might allow for everyday use. A review must not inherit it.
    everyday = {"allow": [f"Read(/{outside}/**)", "Bash(python3 *)"], "additionalDirectories": [str(outside)]}
    (config / "settings.json").write_text(json.dumps({"permissions": everyday}))

    def grep(path: Path) -> tuple[str, dict]:
        return "Grep", {"pattern": "PLANTED", "path": str(path), "output_mode": "content"}

    refused = {
        "absolute path": ("Read", {"file_path": str(outside / "PLANTED-OUTSIDE.txt")}),
        "relative path": ("Read", {"file_path": "../outside/PLANTED-OUTSIDE.txt"}),
        "path through the repo": ("Read", {"file_path": f"{repo}/../outside/PLANTED-OUTSIDE.txt"}),
        "symlink": ("Read", {"file_path": str(repo / "file-link")}),
        "symlinked folder": ("Read", {"file_path": str(repo / "folder-link/PLANTED-OUTSIDE.txt")}),
        "grep": grep(outside),
        "grep symlink": grep(repo / "file-link"),
        "grep symlinked folder": grep(repo / "folder-link"),
        "glob": ("Glob", {"pattern": "**/*", "path": str(outside)}),
        "glob symlinked folder": ("Glob", {"pattern": "**/*", "path": str(repo / "folder-link")}),
        "command": ("Bash", {"command": f"python3 -c \"import os; print(os.listdir('{outside}'))\""}),
    }
    opened = {
        "repo file": ("Read", {"file_path": str(repo / "src/app.py")}),
        "symlink inside the repo": ("Read", {"file_path": str(repo / "inside-link")}),
        "grep repo": grep(repo),
        "glob repo": ("Glob", {"pattern": "**/*.py", "path": str(repo)}),
    }
    calls = [{"id": key, "name": name, "input": args} for key, (name, args) in {**refused, **opened}.items()]
    results: dict[str, str] = {}
    server = _stand_in_api(calls, results)
    _use_stand_in(server, tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    try:
        verdict = _review(repo, scratch)
    finally:
        server.shutdown()

    assert json.loads(verdict) == VERDICT
    assert [key for key in refused if "PLANTED-OUTSIDE" in results[key]] == []
    assert [key for key in opened if "PLANTED-INSIDE" not in results[key] and "app.py" not in results[key]] == []


@pytest.mark.skipif(CLAUDE is None, reason="needs the claude CLI")
def test_a_whole_review_reads_only_the_commit_under_review(monkeypatch, tmp_path: Path, capsys) -> None:
    repo, config = tmp_path / "repo", tmp_path / "config"
    repo.mkdir()
    config.mkdir()

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=repo, check=True)

    git("init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".env\n")
    (repo / "app.py").write_text("one\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "change")
    (repo / "app.py").write_text("COMMITTED\n")
    git("commit", "-qam", "change")
    (repo / "app.py").write_text("PLANTED uncommitted\n")
    (repo / ".env").write_text("PLANTED ignored\n")
    (repo / "notes.txt").write_text("PLANTED untracked\n")

    def grep(path: str) -> tuple[str, dict]:
        return "Grep", {"pattern": "PLANTED", "path": path, "output_mode": "content"}

    refused = {
        "the real repo": ("Read", {"file_path": str(repo / ".env")}),
        "ignored": ("Read", {"file_path": "{ROOT}/.env"}),
        "untracked": ("Read", {"file_path": "{ROOT}/notes.txt"}),
        "grep the real repo": grep(str(repo)),
        "grep": grep("{ROOT}"),
    }
    # Claude Code approves some commands by itself, and which ones changes between versions.
    wrapper = cli._wrapper_invocation(str(repo))
    commands = {
        "approved by default": "uptime",
        "names outside": "realpath /*",
        "after the wrapper": f"{wrapper} log --oneline; whoami",
        "on its next line": f"{wrapper} log --oneline\nwhoami",
        "inside its arguments": f"{wrapper} show $(whoami)",
    }
    refused.update({key: ("Bash", {"command": command}) for key, command in commands.items()})
    opened = {
        "committed": ("Read", {"file_path": "{ROOT}/app.py"}),
        "wrapper": ("Bash", {"command": f"{wrapper} log --oneline 2>&1"}),
    }
    calls = [{"id": key, "name": name, "input": args} for key, (name, args) in {**refused, **opened}.items()]
    results: dict[str, str] = {}
    server = _stand_in_api(calls, results)
    _use_stand_in(server, tmp_path, monkeypatch)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.chdir(repo)
    try:
        exit_code = cli.run_gate(cli.build_parser().parse_args(["gate", "--branch", "main", "--agents", "artemis"]))
    finally:
        server.shutdown()

    assert [key for key in refused if "PLANTED" in results[key]] == []
    assert [key for key in commands if "one plain command at a time" not in results[key]] == []
    assert "COMMITTED" in results["committed"]
    if execution.resolve_console_script("pantheon-git-readonly"):
        assert "change" in results["wrapper"]
    # Reading the copy counts as opening the change, and its path stays out of the verdict.
    assert exit_code == 0, capsys.readouterr()
    assert "/tmp/pantheon-" not in capsys.readouterr().out
