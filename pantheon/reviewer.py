"""pantheon.reviewer — starts Claude Code as a reviewer that can only ask this package's tools.

Claude Code is started with no built-in tools and one tool server, :mod:`pantheon.reviewtools`. That is a
request, so it is also checked: the first thing Claude Code prints is the list of tools it offers the
model. If that list holds anything else, or lacks one of ours, the run is killed before the model is
asked anything, and the review counts as not done.

The reviewer's process gets an environment built here, with one credential in it: the one it signs in
with. It never gets a GitHub token or another vendor's key.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
from typing import Any

from pantheon import git, jqjson, reviewtools

# Left to itself, Claude Code picks a model by sign-in, and the usual CI token gets a lighter one. An
# alias, so each Claude Code release maps it to the Opus it supports.
DEFAULT_MODEL = "opus"

# Structure only, and never stricter than pantheon.verdict.decide(): a schema that rejects a verdict
# decide() would accept turns a real review into an unverified one (DESIGN.md, "Verdict contract").
_ANY = {"type": ["string", "number", "boolean", "object", "array", "null"]}
VERDICT_JSON_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {
            "agent": {"type": "string"},
            "verdict": {"type": "string"},
            "has_blocker": {"type": "boolean"},
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "severity": {"type": "string"},
                        "file": _ANY,
                        "line": _ANY,
                        "issue": _ANY,
                        "scenario": _ANY,
                    },
                    "required": ["severity"],
                },
            },
            "summary": _ANY,
        },
        "required": ["agent", "verdict", "has_blocker", "findings", "summary"],
    },
    separators=(",", ":"),
)

TOOLS: frozenset[str] = frozenset(f"mcp__{reviewtools.SERVER_NAME}__{name}" for name in reviewtools.TOOL_NAMES)
# How Claude Code takes the final answer when it is given a schema. It has no effect outside the run.
ANSWER_TOOL = "StructuredOutput"


class ReviewerError(Exception):
    """The reviewer didn't run, or ran in a way this package won't vouch for."""


# --- Environment ---------------------------------------------------------------------------------------

_BASIC_KEYS = ("USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ")
_PROXY_KEYS = tuple(k for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY") for k in (name, name.lower()))
_BEDROCK_KEYS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_PROFILE",
)
_VERTEX_KEYS = (
    "CLAUDE_CODE_USE_VERTEX",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "CLOUD_ML_REGION",
)
# These name a folder or file that Claude Code reads settings or keys from.
_PATH_KEYS = frozenset(
    {
        "CLAUDE_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "TMPDIR",
        "GOOGLE_APPLICATION_CREDENTIALS",
    }
)
_LOGIN_KEYS = ("CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "TMPDIR")


def _on(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def inside(path: str, folder: str) -> bool:
    """Whether ``path`` is ``folder`` or under it. Folders are compared as the system knows them, since one can
    have two spellings."""
    at = os.path.realpath(path)
    while True:
        with contextlib.suppress(OSError):
            if os.path.samefile(at, folder):
                return True
        above = os.path.dirname(at)
        if above == at:
            return False
        at = above


def _outside_repo(path: str, repo: str) -> bool:
    return not any(inside(path, folder) for folder in (repo, os.getcwd(), *git.outer_repos(repo)))


def filtered_path(repo: str) -> str:
    """``PATH`` without relative entries and without folders inside the repo, which could hold a
    ``claude`` of its own. Claude Code is installed in too many places for a fixed list."""
    entries = os.environ.get("PATH", "").split(os.pathsep)
    return os.pathsep.join(e for e in entries if os.path.isabs(e) and _outside_repo(e, repo))


def find_claude(repo: str) -> str | None:
    for entry in filtered_path(repo).split(os.pathsep):
        candidate = os.path.join(entry, "claude")
        if entry and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def credential_keys() -> tuple[str, ...]:
    """The environment names for the one way this run signs in, in Claude Code's own order. Empty means
    the login that ``claude`` keeps on this machine."""
    if _on("CLAUDE_CODE_USE_BEDROCK"):
        return _BEDROCK_KEYS
    if _on("CLAUDE_CODE_USE_VERTEX"):
        return _VERTEX_KEYS
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        if os.environ.get(name):
            return (name,)
    return ()


def reviewer_env(repo: str, scratch: str) -> dict[str, str]:
    """Built from nothing. ``scratch`` is a folder of this run's own."""
    keys = credential_keys()
    env = {"PATH": filtered_path(repo)}
    # A key or token is all it takes to sign in, so the home folder it gets is an empty one. A saved
    # login, an AWS profile and Google's default credentials all live in the real one.
    own_home = keys in (("ANTHROPIC_API_KEY",), ("CLAUDE_CODE_OAUTH_TOKEN",))
    if own_home:
        home = os.path.join(scratch, "home")
        os.makedirs(home, exist_ok=True)
        env.update(HOME=home, CLAUDE_CONFIG_DIR=os.path.join(home, ".claude"), TMPDIR=home)
    else:
        keys += _LOGIN_KEYS
        real_home = git.real_home_dir()
        if real_home:
            env["HOME"] = real_home
    for name in _BASIC_KEYS + _PROXY_KEYS + keys:
        value = os.environ.get(name)
        if value is None:
            continue
        if name in _PATH_KEYS and not _outside_repo(value, repo):
            print(f"pantheon: {name} points inside the repo, so the reviewer doesn't get it", file=sys.stderr)
            continue
        env[name] = value
    env["CLAUDE_CODE_DISABLE_ATTACHMENTS"] = "1"  # "@some/file" in a pull request stays text
    env["DISABLE_AUTOUPDATER"] = "1"
    # Claude Code's own limit on a tool result is in tokens. The one in reviewtools is in characters, and lower.
    env["MAX_MCP_OUTPUT_TOKENS"] = "200000"
    return env


# --- The run -------------------------------------------------------------------------------------------


def command(claude: str, model: str, spec_file: str) -> list[str]:
    server = {
        "type": "stdio",
        "command": "/usr/bin/env",
        "args": ["-i", sys.executable, "-I", os.path.abspath(reviewtools.__file__), spec_file],
    }
    return [
        claude,
        "-p",
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        json.dumps({"mcpServers": {reviewtools.SERVER_NAME: server}}),
        "--allowedTools",
        ",".join(sorted(TOOLS)),
        "--permission-mode",
        "dontAsk",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--model",
        model or DEFAULT_MODEL,
        "--output-format",
        "stream-json",
        "--verbose",
        "--json-schema",
        VERDICT_JSON_SCHEMA,
    ]


class Watch:
    """Reads Claude Code's messages as they come and refuses a run that isn't the one asked for."""

    def __init__(self) -> None:
        self.started = False
        self.result: dict[str, Any] | None = None
        self.early = False  # whether the verdict came before the answers to the reviewer's own calls
        self._answered = False
        self._waiting: set[str] = set()
        self._asked_in: object = ""  # the message that holds the reviewer's latest call
        self._foreign: dict[str, str] = {}

    def see(self, message: Any) -> None:
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind == "system" and message.get("subtype") == "init":
            self._check_tools(message.get("tools"))
            self.started = True
        elif kind in ("assistant", "user", "result"):
            if not self.started and kind != "result":
                raise ReviewerError("Claude Code didn't say which tools it offers, so the review was stopped")
            inner = message.get("message")
            number = inner.get("id") if isinstance(inner, dict) else None
            for block in _blocks(message):
                self._check_block(block, number)
            if kind == "result":
                self.result = message

    @staticmethod
    def _check_tools(offered: Any) -> None:
        names = {t for t in offered if isinstance(t, str)} if isinstance(offered, list) else set()
        extra = sorted(names - TOOLS - {ANSWER_TOOL})
        if extra:
            raise ReviewerError(
                f"Claude Code offered the reviewer tools it must not have ({', '.join(extra[:5])}), so the "
                "review was stopped before it began"
            )
        if TOOLS - names:
            raise ReviewerError(
                "Claude Code didn't start this package's tools, so there was nothing to review with. If your "
                "organization limits MCP servers, it has to allow one named 'pantheon'"
            )

    def _check_block(self, block: dict, number: object) -> None:
        if block.get("type") == "tool_use":
            name = block.get("name")
            if name == ANSWER_TOOL:
                # The verdict has to be a message of its own, as the output contract says.
                together = number == self._asked_in
                self._answered, self.early = True, together or bool(self._waiting)
            elif name in TOOLS:
                self._waiting.add(str(block.get("id")))
                self._asked_in = number
                self.early = self._answered
            else:
                self._foreign[str(block.get("id"))] = str(name)
        elif block.get("type") == "tool_result":
            self._waiting.discard(str(block.get("tool_use_id")))
            foreign = self._foreign.get(str(block.get("tool_use_id")))
            if foreign is not None and not block.get("is_error"):
                raise ReviewerError(f"the reviewer got an answer from '{foreign}', a tool it must not have")


def _blocks(message: dict) -> list[dict]:
    inner = message.get("message")
    content = inner.get("content") if isinstance(inner, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _kill_group(process: subprocess.Popen) -> None:
    # The group's id is the first process's, and stays valid while any member lives.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)


def run(prompt: str, *, model: str, repo: str, spec_file: str, scratch: str, timeout: float, claude: str = "") -> str:
    """Runs one reviewer and returns its verdict as JSON text. Raises :class:`ReviewerError` if there is
    none to trust."""
    claude = claude or find_claude(repo) or ""
    if not claude:
        raise ReviewerError("Claude Code ('claude') isn't on PATH")
    # An empty folder: Claude Code looks for settings, tool servers and instructions where it starts.
    empty = os.path.join(scratch, "empty")
    os.makedirs(empty, exist_ok=True)
    watch, timed_out = Watch(), threading.Event()
    with tempfile.TemporaryFile(dir=scratch) as stdin, tempfile.TemporaryFile(dir=scratch) as errors:
        stdin.write(prompt.encode("utf-8", "replace"))
        stdin.seek(0)
        try:
            process = subprocess.Popen(
                command(claude, model, spec_file),
                cwd=empty,
                env=reviewer_env(repo, scratch),
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=errors,
                start_new_session=True,
            )
        except OSError as e:
            raise ReviewerError(f"Claude Code could not be started: {e}") from e

        def stop() -> None:
            timed_out.set()
            _kill_group(process)

        timer = threading.Timer(timeout, stop)
        timer.start()
        assert process.stdout is not None
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                watch.see(message)
            process.wait()
        finally:
            timer.cancel()
            _kill_group(process)
            process.stdout.close()
        errors.seek(0)
        said = errors.read().decode("utf-8", "replace").strip()
    if timed_out.is_set():
        raise ReviewerError(f"the reviewer took longer than {timeout:.0f} seconds")
    result = watch.result or {}
    verdict = result.get("structured_output")
    if not watch.started or verdict is None or result.get("is_error"):
        detail = result.get("result") if isinstance(result.get("result"), str) else ""
        detail = " ".join((detail or said).split())[:300]
        raise ReviewerError("Claude Code gave no verdict" + (f": {detail}" if detail else ""))
    if watch.early:
        raise ReviewerError("the reviewer's verdict wasn't a message of its own, after the answers it asked for")
    try:
        return jqjson.dumps(verdict, ensure_ascii=True)
    except RecursionError:
        raise ReviewerError("the verdict is nested too deeply to read") from None


def stop_cleanly_on_signals() -> None:
    """Turns a request to stop into an ordinary exit, so that the reviewer is stopped too and nothing is left
    in the temporary folder."""

    def leave(number: int, _frame: Any) -> None:
        raise SystemExit(128 + number)

    for name in ("SIGTERM", "SIGHUP"):
        signal.signal(getattr(signal, name), leave)
