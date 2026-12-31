"""pantheon.evidence — did a review actually happen?

A clean pass (``SHIP`` with no findings, even with a blank summary) is a valid verdict, and it
looks exactly like an approval from an agent that never opened the change. The verdict object
can't tell them apart, and anything an agent says about its own work is only another claim. The
run's own record can: Claude Code lists every tool call it made and what came back.

This module reads that record and answers one question: was any part of the change under review
opened? Either of these counts, and only when the call succeeded:

  - a Bash result holding a patch (a ``diff --git`` line) for a changed file, or a
    ``show <ref>:<changed file>``;
  - a ``Read`` of a changed file.

``git diff --stat``, ``git log``, a denied command and a file outside the change don't count. It
is a floor, not a measure of depth: opening one file of ten passes. It catches an agent that didn't
look, not one set on faking a look.

The record is the JSON array of Claude Code messages that ``claude -p --output-format json
--verbose`` prints and that claude-code-action saves as its ``execution_file``. The other
provider lanes have no such record, so nothing here applies to them (docs/CLI.md).

Uses the stdlib ``json`` module, not ``pantheon.jqjson``, on purpose: that boundary exists to
match jq on verdict text, and rejects a lone surrogate. Claude Code cuts long tool output at a
character count, which can split an emoji into exactly that, and a real review must not be thrown
out for it. Nothing parsed here is displayed or written anywhere.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field

NOT_OPENED_REASON = (
    "approved without opening the change: the run's own record shows no diff and no changed file "
    "being read, so no review happened"
)
NO_RECORD_REASON = (
    "approved, but the run left no readable record of what the agent opened, so the review can't be confirmed"
)


@dataclass(frozen=True)
class RunRecord:
    """What a lane knows about one agent run. ``transcript`` is the raw text of the record, or
    ``""`` if the lane should have one and doesn't. ``changed_files`` is ``git diff --name-only``'s
    own lines, or ``None`` if git couldn't say."""

    transcript: str
    changed_files: list[str] | None
    repo_root: str = field(default_factory=os.getcwd)


def load_messages(text: str) -> list[dict] | None:
    """The message array, or ``None`` if ``text`` isn't one."""
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(parsed, list):
        return None
    return [m for m in parsed if isinstance(m, dict)]


def _unquote(path: str) -> str:
    """Undoes git's C-style quoting (``"caf\\303\\251.md"``), used for names with unusual bytes."""
    if not (len(path) >= 2 and path[0] == path[-1] == '"'):
        return path
    try:
        raw = path[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
        return raw.encode("latin-1").decode("utf-8", "replace")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return path[1:-1]


def _content_blocks(message: dict) -> list[dict]:
    inner = message.get("message")
    content = inner.get("content") if isinstance(inner, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def _shown_files(command: str) -> list[str]:
    """The paths in a command's ``show <ref>:<path>`` arguments."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    if "show" not in words:
        return []
    return [word.partition(":")[2] for word in words[words.index("show") + 1 :] if ":" in word]


_QUOTED_PAIR = re.compile(r'("(?:[^"\\]|\\.)*") ("(?:[^"\\]|\\.)*")')


def _patched_file(header: str) -> str | None:
    """The path in a ``diff --git a/<path> b/<path>`` line, or ``None`` if its two sides differ, as
    in a rename. The line has no delimiter, but two equal sides split it exactly in half."""
    pair = header.removeprefix("diff --git ")
    quoted = _QUOTED_PAIR.fullmatch(pair)
    middle = len(pair) // 2
    old, new = (_unquote(side) for side in (quoted.groups() if quoted else (pair[:middle], pair[middle + 1 :])))
    if old == new:  # diff.noprefix
        return new
    return new[2:] if old[1:2] == new[1:2] == "/" and old[2:] == new[2:] else None


def _shows_patch(text: str, changed: list[str]) -> bool:
    # Git ends its lines with \n only. splitlines() breaks at other characters too.
    for line in text.split("\n"):
        if line.startswith("diff --git ") and _patched_file(line) in changed:
            return True
        if line.startswith(("rename from ", "rename to ")) and _unquote(line.split(" ", 2)[2]) in changed:
            return True
    return False


def opened_the_change(messages: list[dict], changed_files: list[str], repo_root: str) -> bool:
    """True if a successful tool call returned any part of the change."""
    changed = [_unquote(name) for name in changed_files]
    # The names as they are, compared with where a read ends up: a changed symlink can lead to a file
    # outside the change.
    changed_paths = {os.path.join(os.path.realpath(repo_root), name) for name in changed}
    calls = {
        b.get("id"): b
        for m in messages
        if m.get("type") == "assistant"
        for b in _content_blocks(m)
        if b.get("type") == "tool_use"
    }
    for message in messages:
        if message.get("type") != "user":
            continue
        for block in _content_blocks(message):
            if block.get("type") != "tool_result" or block.get("is_error"):
                continue
            call = calls.get(block.get("tool_use_id"), {})
            args = call.get("input")
            if not isinstance(args, dict):
                continue
            if call.get("name") == "Read":
                path = args.get("file_path")
                if isinstance(path, str) and os.path.realpath(os.path.join(repo_root, path)) in changed_paths:
                    return True
            elif call.get("name") == "Bash":
                text = _result_text(block)
                command = str(args.get("command", ""))
                if "--name-only" in command and not re.search(r"[;&|\n]", command.replace("2>&1", "")):
                    continue  # names, whatever they look like
                shown = _shown_files(command)
                # `show <ref>:<path>` prints a file, whose text could itself hold a patch, so only its
                # path counts.
                if text.strip() and any(name in changed for name in shown):
                    return True
                if not shown and not text.startswith("tree ") and _shows_patch(text, changed):
                    return True
    return False


def missing_evidence(record: RunRecord) -> str:
    """Why this run's approval can't stand, or ``""`` if it can. A change with no files in it has
    nothing to open, so it passes."""
    if record.changed_files == []:
        return ""
    messages = load_messages(record.transcript)
    if messages is None or record.changed_files is None:
        return NO_RECORD_REASON
    return "" if opened_the_change(messages, record.changed_files, record.repo_root) else NOT_OPENED_REASON
