"""pantheon.reviewtools — the four tools a reviewer gets, and the only ones.

A small MCP server that Claude Code starts and talks to over stdin and stdout. It answers questions about
three pinned commits and nothing else:

  - ``head``: the commit under review
  - ``fork``: where the change started, the left side of its diff
  - ``base``: the tip of the branch it goes into, where the rules and agreed specs come from

A path a reviewer asks for is looked up in a table made from ``git ls-tree`` of those commits. It is never
opened on disk and never reaches git as typed, so there is no working tree, other branch, stash, ``.git``
folder or file outside the repo to reach. git gets commit and object ids, and paths from that table.

Each call that shows part of the change is noted in a record file, which :mod:`pantheon.evidence` reads
afterwards. The reviewer can't see or write that file.

Started by :mod:`pantheon.reviewer` with an empty environment, as ``python -I reviewtools.py <spec.json>``.
"""

from __future__ import annotations

import codecs
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple

if __name__ == "__main__":  # `python -I` leaves this file's own folder off the path
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pantheon import git

SERVER_NAME = "pantheon"
TOOL_NAMES: tuple[str, ...] = ("diff", "read", "search", "list")
VERSIONS: tuple[str, ...] = ("head", "fork", "base")

# Claude Code cuts a tool result at about 50,000 characters and saves the rest to a file, which these
# reviewers couldn't open. Longer answers come in pages. It counts as JavaScript does: an emoji is two.
PAGE_CHARS = 40_000
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_DIFF_CHARS = 20_000_000
MAX_BINARY_PATCH = 100_000  # bytes, before and after together
MAX_BINARY_SEARCH = 1_000_000
GIT_TIMEOUT = 60.0
PATCH_TIMEOUT = 20.0  # for one git call that makes patches
DIFF_SECONDS = 120.0  # for one call of `diff`
SEARCH_TIMEOUT = 20.0


class ToolError(Exception):
    """Goes back to the reviewer as the tool's answer."""


class Entry(NamedTuple):
    raw_path: str  # as git has it, undecodable bytes kept
    mode: str
    kind: str
    oid: str
    size: int


class Change(NamedTuple):
    path: str
    old_path: str
    status: str
    raw_paths: tuple[str, ...]
    old_oid: str
    new_oid: str
    old_mode: str
    new_mode: str


class Shown(NamedTuple):
    """One changed file as ``diff`` shows it. ``what`` is one of:

    - ``patch``
    - ``named``: a picture, font or recording, or a binary that was deleted. There is no more to see.
    - ``closed``: the tools can't show all of it, whatever the reviewer asks.
    - ``unseen``: no patch this time, with the reason and where to look.
    """

    change: Change
    text: str
    what: str


# --- Text ----------------------------------------------------------------------------------------------


# Letters, marks and symbols that show as nothing. str.isprintable() finds the other kinds.
_BLANK = "\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
_BLANK += "\U00013440\U00016fe4\U0001d159\U000e0100-\U000e01ef"
_BLANKS = re.compile(f"[{_BLANK}]")
_WIDE_SPACE = "\u3000"  # the ordinary space of Chinese and Japanese text


def visible(text: str) -> str:
    """Characters that don't show, spelled out. Control, direction, tag and filler characters can hide text
    from a person or reorder it, and a reviewer should see that they're there. So are bytes that aren't
    UTF-8, which ``surrogateescape`` has kept apart."""
    return "\n".join(
        line if line.replace("\t", "").isprintable() and not _BLANKS.search(line) else _spelled_out(line)
        for line in text.split("\n")
    )


def _spelled_out(line: str) -> str:
    out = []
    for i, c in enumerate(line):
        if c in ("\t", _WIDE_SPACE) or (c.isprintable() and not _BLANKS.match(c)):
            out.append(c)
        elif c == "\ufe0f" and i and unicodedata.category(line[i - 1]) == "So":
            out.append(c)  # asks for the colored form of the symbol before it
        elif 0xDC80 <= ord(c) <= 0xDCFF:
            out.append(f"<0x{ord(c) - 0xDC00:02X}>")
        else:
            out.append(f"<U+{ord(c):04X}>")
    return "".join(out)


_PLAIN_RUN = re.compile(rb"[\n\t\x20-\x7e]{4,}")
_BYTE_ORDER_MARKS = (
    (b"\xff\xfe\0\0", "utf-32"),
    (b"\0\0\xfe\xff", "utf-32"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
)


_ODD = bytes(byte for byte in range(32) if byte < 9 or byte > 13)


def wide_text(data: bytes) -> str | None:
    """The text of a file that says it is UTF-16 or UTF-32. git takes one for binary."""
    for mark, encoding in _BYTE_ORDER_MARKS:
        if data.startswith(mark) and b"\0" in data:
            try:
                text = data.decode(encoding)
            except UnicodeDecodeError:
                return None
            # The mark is only a claim. A shell, for one, would run these bytes as they are, and skip each NUL.
            plain = data.replace(b"\0", b"")
            if any(run.decode() not in text for run in _PLAIN_RUN.findall(plain)):
                text += f"\n[The same file, read as plain bytes:]\n{binary_text(plain)}\n"
            return text
    return None


def kind_of(data: bytes, name: str) -> str:
    """``text``, ``wide`` (UTF-16 or UTF-32), ``media`` or ``binary``, from the contents and
    never from ``.gitattributes``."""
    head = data[:8000]
    if name.lower().endswith(_MEDIA) and (b"\0" in head or not _is_utf8(head)):
        return "media"
    if b"\0" not in data:
        return "text"
    if wide_text(data) is not None:
        return "wide"
    return "binary" if len(data) - len(data.translate(None, _ODD)) > len(data) // 50 else "text"


def _is_utf8(head: bytes) -> bool:
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)  # may end in the middle of a character
    except UnicodeDecodeError:
        return False
    return True


def text_in(data: bytes, kind: str) -> str:
    """What there is to read in a file of that kind."""
    if kind == "text":
        text = data.decode("utf-8", "surrogateescape")
    else:
        text = (wide_text(data) if kind == "wide" else None) or binary_text(data)
    return visible(text.replace("\r\n", "\n"))


_WIDE_RUN = re.compile(rb"(?:[\t\x20-\x7e]\0){4,}")
_NOT_PLAIN = re.compile(rb"[^\n\t\x20-\x7e]+")


def binary_text(data: bytes) -> str:
    """Every character of text in a binary file, with a count in place of the bytes between. Code can sit in
    a file that looks binary, a few characters at a time."""
    data = _WIDE_RUN.sub(lambda run: run[0].replace(b"\0", b""), data.replace(b"\r\n", b"\n"))
    return _NOT_PLAIN.sub(_between, data).decode("utf-8")


def _between(run: re.Match[bytes]) -> bytes:
    found = run[0]
    if len(found) > 1 and found[0] >= 0xC2:  # letters of another alphabet, perhaps
        text = found.decode("utf-8", "replace")
        if "\ufffd" not in text and visible(text) == text:
            return found
    return b"<%d byte%s>" % (len(found), b"s" if len(found) > 1 else b"")


def _length(text: str) -> int:
    return len(text) + sum(c > "\uffff" for c in text)


def _page_end(text: str, start: int) -> int:
    limit = min(len(text), start + PAGE_CHARS)
    while (over := _length(text[start:limit]) - PAGE_CHARS) > 0:
        limit -= (over + 1) // 2
    if limit == len(text):
        return limit
    cut = text.rfind("\n", start, limit) + 1
    return cut if cut > start else limit


def paged(text: str, page: int, again: str) -> tuple[str, int, int]:
    """One page of ``text``, and where it starts and ends. Pages break at line ends when they can."""
    starts = [0]
    while (end := _page_end(text, starts[-1])) < len(text):
        starts.append(end)
    if not 1 <= page <= len(starts):
        raise ToolError(f"there is no page {page}: this answer has {len(starts)}")
    start = starts[page - 1]
    end = starts[page] if page < len(starts) else len(text)
    shown = text[start:end]
    if len(starts) > 1:
        shown += "" if shown.endswith("\n") else "\n"
        more = f" Ask for more with {again}, page={page + 1}." if page < len(starts) else ""
        shown += f"[page {page} of {len(starts)}.{more}]"
    return shown, start, end


def glob_matches(pattern: str, path: str) -> bool:
    """``*`` stays inside one folder name, ``**`` spans any number of them, and a pattern without a slash
    looks at the file name alone."""
    if "/" not in pattern:
        return fnmatch.fnmatchcase(path.rpartition("/")[2], pattern)
    want, have = pattern.strip("/").split("/"), path.split("/")
    reach = {0}
    for part in want:
        if part == "**":
            reach = set(range(min(reach), len(have) + 1)) if reach else reach
        else:
            reach = {i + 1 for i in reach if i < len(have) and fnmatch.fnmatchcase(have[i], part)}
    return len(have) in reach


def expand_braces(pattern: str) -> list[str]:
    """``*.{ts,tsx}`` as two patterns. One level is enough for file globs."""
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    return [pattern[: match.start()] + option + pattern[match.end() :] for option in match[1].split(",")]


# --- The commits ---------------------------------------------------------------------------------------


def display_name(raw: bytes) -> str:
    """A path as it is shown and asked for. No two paths get the same one."""
    text = raw.decode("utf-8", "surrogateescape").replace("<U+", "<U+003C>U+").replace("<0x", "<U+003C>0x")
    return visible(text.replace("\n", "<U+000A>").replace("\t", "<U+0009>"))


# A .gitmodules file in the change could otherwise ask git to leave a submodule's change out.
_WHOLE = ("--ignore-submodules=none", "--submodule=short")


class Commits:
    """The three commits, read on demand and kept."""

    def __init__(self, repo: str, commits: dict[str, str], scratch: str | None = None):
        self.repo = repo
        self.scratch = scratch  # for files that a patch is made from
        self.ids = commits
        self._trees: dict[str, dict[str, Entry]] = {}
        self._changes: list[Change] | None = None
        self._shown: dict[tuple[int, int], Shown] = {}  # by context and place in the list of changes

    def _git(self, *args: str, timeout: float = GIT_TIMEOUT, stdin: bytes = b"") -> bytes:
        return git.output(args, cwd=self.repo, timeout=timeout, stdin=stdin)

    def tree(self, version: str) -> dict[str, Entry]:
        commit = self.ids[version]
        if commit not in self._trees:
            table: dict[str, Entry] = {}
            for line in self._git("ls-tree", "-r", "-z", "-l", "--full-tree", commit).split(b"\0"):
                if not line:
                    continue
                meta, _, raw = line.partition(b"\t")
                mode, kind, oid, size = meta.decode("ascii").split()
                name = display_name(raw)
                if name in table:
                    raise ToolError(f"a folder in {version} lists '{name}' twice, so this change can't be reviewed")
                table[name] = Entry(os.fsdecode(raw), mode, kind, oid, int(size) if size.isdigit() else 0)
            self._trees[commit] = table
        return self._trees[commit]

    def _root(self, version: str) -> bytes:
        return self._git("rev-parse", "--verify", self.ids[version] + "^{tree}")

    def blob(self, oid: str) -> bytes:
        return self._git("cat-file", "blob", oid)

    def _blobs(self, oids: set[str]) -> dict[str, bytes]:
        """Many blobs with one git process."""
        found: dict[str, bytes] = {}
        order = sorted(oids)
        said = self._git("cat-file", "--batch", stdin="".join(oid + "\n" for oid in order).encode()) if order else b""
        at = 0
        for oid in order:
            end = said.index(b"\n", at)
            header = said[at:end].split()
            if len(header) != 3 or header[0].decode() != oid:
                raise ToolError("git couldn't give the contents of a changed file, so this change can't be reviewed")
            start = end + 1
            at = start + int(header[2]) + 1
            found[oid] = said[start : at - 1]
        return found

    def changes(self) -> list[Change]:
        """Every file the change touches, from fork to head."""
        if self._changes is None:
            fields = self._git(
                "diff", "--raw", "-z", "-M", "--no-abbrev", *_WHOLE, self.ids["fork"], self.ids["head"], "--"
            )
            parts = fields.split(b"\0")
            found: list[Change] = []
            i = 0
            while i < len(parts) and parts[i].startswith(b":"):
                old_mode, new_mode, old_oid, new_oid, status = parts[i][1:].decode("ascii").split()
                moved = status[0] in "RC"
                raws = parts[i + 1 : i + (3 if moved else 2)]
                i += 1 + len(raws)
                found.append(
                    Change(
                        path=display_name(raws[-1]),
                        old_path=display_name(raws[0]),
                        status=status[0],
                        raw_paths=tuple(os.fsdecode(raw) for raw in raws),
                        old_oid=old_oid,
                        new_oid=new_oid,
                        old_mode=old_mode,
                        new_mode=new_mode,
                    )
                )
            # An answer that is only part of the change, or none of it, must never pass for a small change.
            if any(parts[i:]):
                raise ToolError("git's list of changed files doesn't add up, so this change can't be reviewed")
            if not found and self._root("fork") != self._root("head"):
                raise ToolError("git lists no changed files, but the commits differ, so this change can't be reviewed")
            for version in VERSIONS:
                self.tree(version)
            self._changes = found
        return self._changes

    def shown(self, context: int, wanted: list[int]) -> list[Shown]:
        """The wanted changes, small ones first in case time runs out. What time or size left out isn't kept,
        so asking for less gets it."""
        changes, deadline = self.changes(), time.monotonic() + DIFF_SECONDS
        sizes = {e.oid: e.size for v in ("fork", "head") for e in self.tree(v).values() if e.kind == "blob"}
        weight = {i: sizes.get(changes[i].old_oid, 0) + sizes.get(changes[i].new_oid, 0) for i in wanted}
        found = {i: self._shown[context, i] for i in wanted if (context, i) in self._shown}
        group: list[int] = []
        total, held = sum(len(s.text) for s in found.values()), 0
        for i in sorted((i for i in wanted if i not in found), key=weight.__getitem__) + [-1]:
            # Patches are made for many files at once, if each file has just one and it names both contents.
            if group and (i < 0 or len(group) == 100 or held + weight[i] > 4_000_000):
                if total <= MAX_DIFF_CHARS and time.monotonic() < deadline:
                    for n, shown in zip(group, self._show(context, [changes[n] for n in group], sizes, deadline)):
                        found[n] = shown
                        total += len(shown.text)
                        if shown.what != "unseen":
                            self._shown[context, n] = shown
                group, held = [], 0
            if i >= 0:
                group.append(i)
                held += weight[i]
        late = "Not shown: there is too much to show at once. Ask for this file by its path."
        return [found.get(i) or _unseen(changes[i], late) for i in wanted]

    def _show(self, context: int, changes: list[Change], sizes: dict[str, int], deadline: float) -> list[Shown]:
        oids = {oid for c in changes if not _as_it_was(c) for oid in (c.old_oid, c.new_oid)}
        blobs = self._blobs({oid for oid in oids if oid in sizes and sizes[oid] <= MAX_FILE_BYTES})
        special = [self._special(context, change, sizes, blobs) for change in changes]
        plain = [change for change, shown in zip(changes, special) if shown is None]
        patches = iter(self._patches(context, plain, deadline))
        return [shown or next(patches) for shown in special]

    def _special(self, context: int, change: Change, sizes: dict[str, int], blobs: dict[str, bytes]) -> Shown | None:
        """A change that isn't left to git to show: no new contents, too big, or a kind git calls binary."""
        unchanged = _heading(change) + "The contents are the same.\n"
        if _as_it_was(change):
            if change.new_mode == "120000":  # the same words can point somewhere else from a new place
                unchanged += f"It is a symbolic link to: {display_name(self.blob(change.new_oid))}\n"
            return Shown(change, unchanged, "patch")
        sides = []
        for oid, mode, name in (
            (change.old_oid, change.old_mode, change.old_path),
            (change.new_oid, change.new_mode, change.path),
        ):
            if mode == "160000":
                sides.append(("submodule", 0, b""))
            elif not oid.strip("0"):
                sides.append(("none", 0, b""))
            elif sizes[oid] > MAX_FILE_BYTES:
                sides.append(("big", sizes[oid], b""))
            else:
                data = blobs[oid]
                sides.append(("link" if mode == "120000" else kind_of(data, name), len(data), data))
        old, new = sides[0][0], sides[1][0]
        kinds = {old, new}
        if change.old_oid == change.new_oid and kinds <= {"text", "wide"}:
            return Shown(change, unchanged, "patch")
        if kinds <= {"none", "text", "link", "submodule"} or new == "submodule":
            return None
        before, after = (f"{_KINDS[kind]}{f', {size:,} bytes' if size else ''}" for kind, size, _ in sides)
        text = _heading(change) + f"Before: {before}. After: {after}.\n"
        if new == "none" and old != "wide":
            return Shown(change, text, "named")
        if new == "media" and old in ("none", "media") and change.new_mode == "100644":
            return Shown(change, text, "named")
        if "big" in kinds:
            return Shown(change, text + "Not shown: too big for these tools.\n", "closed")
        # In these cases the new side is shown whole.
        fresh = old == "media" or (old == "binary" and new in ("text", "wide", "link"))
        look = "Not shown here. Look at it with read, which gives the text in it.\n"
        if new in ("binary", "media") and sides[1][1] + (0 if fresh else sides[0][1]) > MAX_BINARY_PATCH:
            same = "The contents are the same.\n" if change.old_oid == change.new_oid else ""
            return Shown(change, text + same + look, "closed")
        if fresh:  # the old text isn't used
            sides[0] = (old, 0, b"")
        texts = [
            display_name(data) if kind == "link" else text_in(data, kind) if data else "" for kind, _, data in sides
        ]
        patch = self._text_patch(context, *texts)
        if patch is None:
            return _unseen(change, "Not shown: git gave no patch in time. Look at it with read.")
        if change.old_oid == change.new_oid:
            text += "The contents are the same.\n"
        if fresh:
            text += "All the text in it is shown, as if it were new.\n"
        if patch and new in ("binary", "media"):  # what isn't text in it could be anything, a program included
            text += "Only the text in it is shown. What the other bytes hold can't be seen.\n"
        if patch:
            text += patch
        elif fresh:
            text += "There is none.\n"
        elif change.old_oid != change.new_oid:
            text += "The text in it is the same, and other bytes changed.\n"
        return Shown(change, text, "closed" if new in ("binary", "media") else "patch")

    def _text_patch(self, context: int, old: str, new: str) -> str | None:
        """A patch between two texts that git has no blobs for."""
        with tempfile.TemporaryDirectory(prefix="pantheon-patch-", dir=self.scratch) as folder:
            for name, text in (("old", old), ("new", new)):
                with open(os.path.join(folder, name), "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
            flags = ("--no-index", "--text", "--no-color", "--no-ext-diff", "--no-textconv", f"--unified={context}")
            try:
                done = git.run_git(["diff", *flags, "--", "old", "new"], cwd=folder, timeout=PATCH_TIMEOUT)
            except subprocess.TimeoutExpired:
                return None
        if done.returncode not in (0, 1):
            return None
        patch = done.stdout.decode("utf-8")
        body = patch.find("\n@@ ") + 1
        return patch[body:] if body else None if patch or old != new else ""

    def _patches(self, context: int, changes: list[Change], deadline: float) -> list[Shown]:
        alone = [c for c in changes if c.status not in "AMD" or len(changes) == 1]
        together = [c for c in changes if c.status in "AMD" and len(changes) > 1]
        together.sort(key=lambda c: os.fsencode(c.raw_paths[-1]))  # as git does
        found: dict[Change, str] = {}
        if together:
            parts = self._diff(context, together)
            if len(parts) == len(together) and all(_is_of(c, part) for c, part in zip(together, parts)):
                found.update(zip(together, parts))
            else:
                alone += together
        for change in alone:
            parts = self._diff(context, [change]) if time.monotonic() < deadline else []
            if change.status in "AMD":  # a path that was or becomes a folder brings its files along
                parts = [part for part in parts if _is_of(change, part)][:1]
            found[change] = "".join(parts)
        return [
            Shown(c, _tidy(found[c].replace(_index(c), _index(c, 8))), "patch")
            if found[c]
            else _unseen(
                c, "Not shown: git gave no patch in time. Ask for this file by its path, or look at it with read."
            )
            for c in changes
        ]

    def _diff(self, context: int, changes: list[Change]) -> list[str]:
        """git's patches, or none if it failed or took too long. --text: what is binary was decided from the
        contents, not by the change's own .gitattributes."""
        flags = ("--text", "--no-color", "--no-ext-diff", "--no-textconv", *_WHOLE, "--full-index")
        prefixes = ("--src-prefix=a/", "--dst-prefix=b/", f"--unified={context}")
        moved = [c for c in changes if c.status in "RC"]
        if moved:
            # Two blobs, so that git can't pair the old file with something else.
            what: tuple[str, ...] = (moved[0].old_oid, moved[0].new_oid, "--")
        else:
            paths = (raw for change in changes for raw in change.raw_paths[-1:])
            what = ("--no-renames", self.ids["fork"], self.ids["head"], "--", *paths)
        try:
            raw = self._git(
                *("-c", "core.quotePath=true", "--literal-pathspecs", "diff", *flags, *prefixes, *what),
                timeout=PATCH_TIMEOUT,
            )
        except git.GitError:
            return []
        # Every line of a patch's body starts with a space, "+", "-", "@" or a backslash.
        parts = re.split(r"^(?=diff --git )", raw.decode("utf-8", "surrogateescape"), flags=re.MULTILINE)[1:]
        if moved and parts:
            body = parts[0].find("\n@@ ") + 1
            return [_heading(moved[0]) + _index(moved[0]) + "\n" + parts[0][body:]] if body else []
        return parts


_KINDS = {
    **{"none": "no file", "text": "text", "wide": "UTF-16 or UTF-32 text", "link": "a symbolic link"},
    **{"media": "media", "binary": "binary", "big": "a very big file", "submodule": "a submodule"},
}
# Kinds that hold nothing for a reviewer of code to read.
_MEDIA = (
    *(".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico", ".icns", ".tif", ".tiff", ".psd"),
    *(".heic", ".jxl", ".m4a", ".aac", ".opus", ".m4v", ".avi", ".mkv"),
    *(".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".wav", ".ogg", ".flac", ".mp4", ".mov", ".webm", ".pdf"),
)


def _as_it_was(change: Change) -> bool:
    """Whether only the place of a file changed: the same contents, the same kind of name, and no new
    permission to run."""
    if change.old_oid != change.new_oid:
        return False
    if change.old_mode == change.new_mode and not change.new_mode.startswith("100"):
        return True  # a link or a submodule, whatever its name
    endings = [path.lower().endswith(_MEDIA) for path in (change.old_path, change.path)]
    modes = (change.old_mode, change.new_mode)
    return endings[0] == endings[1] and (modes[0] == modes[1] or modes == ("100755", "100644"))


def _index(change: Change, length: int = 64) -> str:
    return f"index {change.old_oid[:length]}..{change.new_oid[:length]}"


def _is_of(change: Change, part: str) -> bool:
    """Whether one of git's patches is this change's, from the line above its body."""
    head = part.partition("\n@@ ")[0]
    return "\n" + _index(change) in head and _names(change, part.partition("\n")[0])


def _names(change: Change, line: str) -> bool:
    raw = os.fsencode(change.raw_paths[-1])
    path = "".join(_QUOTED.get(b) or (chr(b) if 32 <= b < 127 else f"\\{b:03o}") for b in raw)
    return line in (f"diff --git a/{path} b/{path}", f'diff --git "a/{path}" "b/{path}"')


_QUOTED = {7: r"\a", 8: r"\b", 9: r"\t", 10: r"\n", 11: r"\v", 12: r"\f", 13: r"\r", 34: r"\"", 92: r"\\"}


def _unseen(change: Change, why: str) -> Shown:
    return Shown(change, _heading(change) + why + "\n", "unseen")


def _heading(change: Change) -> str:
    text = f"diff --git a/{change.old_path} b/{change.path}\n"
    if change.old_mode == "000000":
        text += f"new file mode {change.new_mode}\n"
    elif change.new_mode == "000000":
        text += f"deleted file mode {change.old_mode}\n"
    elif change.old_mode != change.new_mode:
        text += f"old mode {change.old_mode}\nnew mode {change.new_mode}\n"
    if change.old_path != change.path:
        text += f"{'copy' if change.status == 'C' else 'rename'} from {change.old_path}\nto {change.path}\n"
    return text


def _tidy(patch: str) -> str:
    note = ""
    patch = re.sub(r"\r(?=\n\\ No newline)", "<U+000D>", patch)
    if "\r\n" in patch:
        patch = patch.replace("\r\n", "\n")
        note = "(Some lines here end in CRLF.)\n"
    patch = visible(patch)
    return patch + ("" if patch.endswith("\n") else "\n") + note


# --- Arguments ----------------------------------------------------------------------------------------


def _text(args: dict, name: str, default: str = "", limit: int = 1000) -> str:
    value = args.get(name)
    if value is None:
        return default
    if not isinstance(value, str) or len(value) > limit:
        raise ToolError(f"'{name}' must be text of at most {limit} characters")
    return value


def _number(args: dict, name: str, default: int, low: int, high: int) -> int:
    value = args.get(name)
    if value is None:
        return default
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError(f"'{name}' must be a whole number from {low} to {high}")
    return value


def _flag(args: dict, name: str) -> bool:
    return args.get(name) in (True, "true")


def _version(args: dict) -> str:
    value = _text(args, "version", "head")
    if value not in VERSIONS:
        raise ToolError("'version' must be head (the commit under review), fork (before the change) or base")
    return value


def _folder(args: dict) -> str:
    """The ``path`` argument as a repo path: no leading ``./`` or trailing slash."""
    path = _text(args, "path", limit=5000)
    while path.startswith("./"):
        path = path[2:]
    return "" if path == "." else path.rstrip("/")


def _under(folder: str, path: str) -> bool:
    return not folder or path == folder or path.startswith(folder + "/")


def _globs(args: dict) -> list[str]:
    pattern = _text(args, "glob", limit=300)
    return expand_braces(pattern) if pattern else []


# --- The tools ----------------------------------------------------------------------------------------


@dataclass
class Answer:
    text: str
    # For the record: changed files this answer handed over, each as (path, how, start, end, full size), and
    # those that it only named, by whether that says all there is to say.
    seen: tuple[tuple[str, str, int, int, int], ...] = ()
    named: tuple[str, ...] = ()
    closed: tuple[str, ...] = ()


_STATUS = {"A": "added", "D": "deleted", "M": "modified", "R": "renamed", "C": "copied", "T": "type changed"}


class Tools:
    def __init__(self, commits: Commits):
        self.commits = commits

    def diff(self, args: dict) -> Answer:
        folder = _folder(args)
        context = _number(args, "context", 3, 0, 100)
        page = _number(args, "page", 1, 1, 100_000)
        changes = self.commits.changes()
        wanted = [i for i, c in enumerate(changes) if _under(folder, c.path) or _under(folder, c.old_path)]
        if not wanted:
            if not changes:
                return Answer("This change has no files in it.")
            raise ToolError(f"nothing in this change is at '{folder}'. Leave 'path' out to see every changed file")
        chosen = self.commits.shown(context, wanted)
        header = f"{len(chosen)} changed file{'s' if len(chosen) != 1 else ''}:\n"
        for change, text, what in chosen:
            lines = text.split("\n")
            body = lines[next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines)) :]
            added = sum(line.startswith("+") for line in body)
            removed = sum(line.startswith("-") for line in body)
            source = f" from {change.old_path}" if change.old_path != change.path else ""
            count = f"+{added} -{removed}" if what == "patch" or "\n@@ " in text else "(no patch)"
            header += f"  {_STATUS.get(change.status, change.status)}  {change.path}{source}  {count}\n"
        full, spans = header + "\n", []
        for change, text, what in chosen:
            spans.append((len(full), len(full) + len(text), change, what))
            full += text
        call = "diff with " + (f"path={json.dumps(folder)}" if folder else "the same arguments")
        shown, start, end = paged(full, page, call)
        seen = [
            (c.path, f"diff {context}", max(a, start) - a, min(b, end) - a, b - a)
            for a, b, c, what in spans
            if what == "patch" and a < end and b > start
        ]
        named, closed = (
            tuple(c.path for a, b, c, what in spans if what == kind and a < end and b > start)
            for kind in ("named", "closed")
        )
        return Answer(shown, tuple(seen), named, closed)

    def read(self, args: dict) -> Answer:
        path, version = _folder(args), _version(args)
        start = _number(args, "start", 1, 1, 10_000_000)
        count = _number(args, "lines", 2000, 1, 10_000_000)
        page = _number(args, "page", 1, 1, 100_000)
        tree = self.commits.tree(version)
        entry = tree.get(path)
        if entry is None:
            if any(_under(path, name) for name in tree):
                raise ToolError(f"'{path}' is a folder. Use list")
            other = [v for v in VERSIONS if v != version and path in self.commits.tree(v)]
            hint = f" It is in {' and '.join(other)}." if other else ""
            raise ToolError(f"no file '{path}' in {version}.{hint} Paths are relative to the repo root")
        if entry.kind != "blob":
            return Answer(f"'{path}' is a submodule at commit {entry.oid}. Its files aren't in this repo.")
        if entry.size > MAX_FILE_BYTES:
            raise ToolError(f"'{path}' is too big for these tools ({entry.size:,} bytes). Say so in your summary")
        data = self.commits.blob(entry.oid)
        kind, first = "link" if entry.mode == "120000" else kind_of(data, path), ""
        whole = f"A symbolic link to: {display_name(data)}" if kind == "link" else text_in(data, kind)
        if kind in ("binary", "media"):
            first = f"'{path}' is {_KINDS[kind]}, {entry.size:,} bytes. Only the text in it is shown:\n"
        lines = whole.split("\n")
        if lines[-1] == "":
            lines.pop()
        side = self._shows_change(path, version)
        if not lines:
            return Answer(f"'{path}' is empty in {version}.", ((path, "read", 0, 0, 0),) if side else ())
        if start > len(lines):
            raise ToolError(f"'{path}' has {len(lines)} lines in {version}")
        chosen = lines[start - 1 : start - 1 + count]
        text = first + "".join(f"{n}\t{line}\n" for n, line in enumerate(chosen, start))
        last = start + len(chosen) - 1
        if last < len(lines):
            text += f"[lines {start} to {last} of {len(lines)}]\n"
        shown, at, to = paged(text, page, "read with the same arguments")
        if not side:
            return Answer(shown)
        if kind in ("binary", "media"):  # whether its name says it all is for diff to decide
            at = next(i for i, c in enumerate(self.commits.changes()) if c.path == path)
            named = self.commits.shown(3, [at])[0].what == "named"
            return Answer(shown, named=(path,)) if named else Answer(shown, closed=(path,))
        # The record counts characters of the file, so the line numbers and notes are taken off again.
        sizes = [len(line) + 1 for line in lines]
        before = sum(sizes[: start - 1])

        def place(x: int) -> int:
            row = text.count("\n", 0, x) - bool(first)
            if row < 0:
                return before
            if row >= len(chosen):
                return before + sum(sizes[start - 1 : last])
            column = x - (text.rfind("\n", 0, x) + 1) - len(f"{start + row}\t")
            return before + sum(sizes[start - 1 : start - 1 + row]) + max(0, column)

        return Answer(shown, ((path, "read", place(at), place(to), sum(sizes)),))

    def list(self, args: dict) -> Answer:
        folder, version, globs = _folder(args), _version(args), _globs(args)
        page = _number(args, "page", 1, 1, 100_000)
        names = [name for name in self.commits.tree(version) if _under(folder, name)]
        if folder and not names:
            raise ToolError(f"no folder '{folder}' in {version}. Paths are relative to the repo root")
        if globs:
            names = [name for name in names if any(glob_matches(g, name) for g in globs)]
            if not names:
                return Answer("No file matches.")
        else:
            # One level: the files here, and each folder with how much is in it.
            skip = len(folder) + 1 if folder else 0
            inside: dict[str, int] = {}
            for name in names:
                first, slash, _ = name[skip:].partition("/") if name != folder else (name, "", "")
                inside[first + slash] = inside.get(first + slash, 0) + 1
            names = [f"{n}  ({c} file{'s' if c != 1 else ''})" if n.endswith("/") else n for n, c in inside.items()]
        shown, _, _ = paged("\n".join(sorted(names)) + "\n", page, "list with the same arguments")
        return Answer(shown)

    def search(self, args: dict) -> Answer:
        pattern = _text(args, "pattern")
        folder, version, globs = _folder(args), _version(args), _globs(args)
        context = _number(args, "context", 0, 0, 20)
        page = _number(args, "page", 1, 1, 100_000)
        if not pattern:
            raise ToolError("'pattern' is required")
        try:
            re.compile(pattern)
        except (re.error, RecursionError, OverflowError) as e:
            raise ToolError(f"that isn't a valid regular expression: {e}") from None
        inside = [
            (name, entry)
            for name, entry in self.commits.tree(version).items()
            if entry.kind == "blob"
            and _under(folder, name)
            and (not globs or any(glob_matches(g, name) for g in globs))
        ]
        files = [(name, entry.oid) for name, entry in inside if entry.size <= MAX_FILE_BYTES]
        big = [name for name, entry in inside if entry.size > MAX_FILE_BYTES]
        if not inside:
            raise ToolError("no files to search there. Paths are relative to the repo root")
        job = {
            "repo": self.commits.repo,
            "git_home": git.home(),
            "files": files,
            "pattern": pattern,
            "ignore_case": _flag(args, "ignore_case"),
            "context": context,
        }
        found, finished = _run_search(job)
        note = (
            "" if finished else f"[stopped after {SEARCH_TIMEOUT:.0f} seconds, so there may be more: narrow it down]\n"
        )
        if big:
            note += (
                f"[too big to search: {', '.join(big[:20])}{f' and {len(big) - 20} more' if len(big) > 20 else ''}]\n"
            )
        shown, _, _ = paged(note + found, page, "search with the same arguments")
        return Answer(shown)

    def _shows_change(self, path: str, version: str) -> bool:
        """Whether this copy of the file is one side of the change: as it is now, or what a deletion took."""
        return any(
            path == c.path and version == ("fork" if c.status == "D" else "head") for c in self.commits.changes()
        )


# --- Search, in a process of its own --------------------------------------------------------------------
# A regular expression can be made to run for ever, and Python can't interrupt one. A process can be killed.

MAX_SEARCH_CHARS = 400_000


def _run_search(job: dict) -> tuple[str, bool]:
    worker = subprocess.Popen(
        [sys.executable, "-I", os.path.abspath(__file__), "--search"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=git.clean_env(),
    )
    finished = True
    try:
        out, _ = worker.communicate(json.dumps(job).encode("utf-8"), timeout=SEARCH_TIMEOUT)
        if worker.returncode != 0:
            raise ToolError("the search failed")
    except subprocess.TimeoutExpired:
        finished = False
        worker.kill()
        out, _ = worker.communicate()
    return out.decode("utf-8", "replace"), finished


def _search_worker() -> int:
    # The server stops this process when its time is up. This is for when the server is gone.
    signal.alarm(int(SEARCH_TIMEOUT) + 5)
    job = json.load(sys.stdin.buffer)
    git.use_home(job.get("git_home"))
    regex = re.compile(job["pattern"], re.IGNORECASE if job["ignore_case"] else 0)
    context, written = job["context"], 0
    reader = subprocess.Popen(
        git.command(["cat-file", "--batch"]),
        cwd=job["repo"],
        env=git.clean_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert reader.stdin is not None and reader.stdout is not None
    skipped = 0
    for name, oid in job["files"]:
        reader.stdin.write(oid.encode("ascii") + b"\n")
        reader.stdin.flush()
        header = reader.stdout.readline().split()
        if len(header) != 3:
            return 1
        data = reader.stdout.read(int(header[2]) + 1)[:-1]
        kind = kind_of(data, name)
        if kind == "media" or (kind == "binary" and len(data) > MAX_BINARY_SEARCH):
            skipped += 1
            continue
        lines = text_in(data, kind).split("\n")
        name += " (binary)" if kind == "binary" else ""
        hits = [i for i, line in enumerate(lines) if regex.search(line)]
        if not hits:
            continue
        block, last = "", -1
        for hit in hits:
            for i in range(max(last + 1, hit - context), min(len(lines), hit + context + 1)):
                if context and last >= 0 and i > last + 1:
                    block += "--\n"
                line = (
                    lines[i] if len(lines[i]) <= 1000 else lines[i][:1000] + f" [line cut, {len(lines[i])} characters]"
                )
                block += f"{name}{':' if i in (hit,) or regex.search(lines[i]) else '-'}{i + 1}: {line}\n"
                last = i
            if written + len(block) > MAX_SEARCH_CHARS:
                break
        written += len(block)
        sys.stdout.write(block)
        sys.stdout.flush()
        if written > MAX_SEARCH_CHARS:
            sys.stdout.write("[too many matches, so the rest are left out: narrow it down]\n")
            break
    if not written:
        sys.stdout.write("No matches.\n")
    if skipped:
        sys.stdout.write(f"[not searched: {skipped} media files and big binaries. read gives the text in one]\n")
    sys.stdout.flush()
    reader.kill()
    return 0


# --- What the reviewer is told -------------------------------------------------------------------------

_VERSION = {
    "type": "string",
    "enum": list(VERSIONS),
    "description": "head: the commit under review (default). fork: before the change. base: the target branch today.",
}
_PAGE = {"type": "integer", "description": "Which page of a long answer. Default 1."}
_GLOB = {"type": "string", "description": "Only files matching this, such as *.py or src/**/*.ts."}


def _schema(properties: dict[str, dict], required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _path(description: str) -> dict:
    return {"type": "string", "description": description + " Relative to the repo root."}


DEFINITIONS: list[dict] = [
    {
        "name": "diff",
        "description": "The change under review: a list of changed files, then their patches. Start here.",
        "inputSchema": _schema(
            {
                "path": _path("One changed file, or a folder. Leave out for the whole change."),
                "context": {
                    "type": "integer",
                    "description": "Unchanged lines around each edit. Default 3, up to 100.",
                },
                "page": _PAGE,
            }
        ),
    },
    {
        "name": "read",
        "description": "A file's text with line numbers, as of one of the three commits.",
        "inputSchema": _schema(
            {
                "path": _path("The file."),
                "version": _VERSION,
                "start": {"type": "integer", "description": "First line. Default 1."},
                "lines": {"type": "integer", "description": "How many lines. Default 2000."},
                "page": _PAGE,
            },
            ("path",),
        ),
    },
    {
        "name": "search",
        "description": "Finds lines matching a Python regular expression in the repo's files.",
        "inputSchema": _schema(
            {
                "pattern": {"type": "string", "description": "A Python regular expression, matched line by line."},
                "path": _path("A file or folder to look in. Leave out for the whole repo."),
                "glob": _GLOB,
                "version": _VERSION,
                "ignore_case": {"type": "boolean"},
                "context": {"type": "integer", "description": "Lines to show around each match, up to 20."},
                "page": _PAGE,
            },
            ("pattern",),
        ),
    },
    {
        "name": "list",
        "description": "What is in a folder, or every file under it that matches a glob.",
        "inputSchema": _schema(
            {"path": _path("The folder. Leave out for the root."), "glob": _GLOB, "version": _VERSION, "page": _PAGE}
        ),
    },
]
for _definition in DEFINITIONS:
    _definition["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


# --- The server ----------------------------------------------------------------------------------------

_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


class Server:
    def __init__(self, tools: Tools, record: Callable[[dict], None]):
        self.tools = tools
        self.record = record

    def handle(self, message: Any) -> dict | None:
        """The reply to one message, or ``None`` if it wants none."""
        if not isinstance(message, dict) or message.get("id") is None or not isinstance(message.get("method"), str):
            return None
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        method = message["method"]
        if method == "initialize":
            asked = params.get("protocolVersion")
            reply["result"] = {
                "protocolVersion": asked if asked in _PROTOCOLS else _PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": "1"},
            }
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": DEFINITIONS}
        elif method == "tools/call":
            reply["result"] = self.call(params.get("name"), params.get("arguments"))
        else:
            reply["error"] = {"code": -32601, "message": "not supported"}
        return reply

    def call(self, name: Any, arguments: Any) -> dict:
        try:
            if name not in TOOL_NAMES:
                raise ToolError(f"no such tool. There are {', '.join(TOOL_NAMES)}")
            arguments = {} if arguments is None else arguments
            if not isinstance(arguments, dict):
                raise ToolError("the arguments must be an object")
            answer: Answer = getattr(self.tools, name)(arguments)
        except Exception as e:  # one bad call must not take the tools away for the rest of the review
            self.record({"tool": str(name)[:50], "ok": False})
            if not isinstance(e, (ToolError, git.GitError)):
                e = ToolError("this tool failed on that request. Try another way")
            return {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        self.record({"tool": name, "ok": True, "seen": answer.seen, "named": answer.named, "closed": answer.closed})
        return {"content": [{"type": "text", "text": answer.text}]}


def serve(spec: dict) -> int:
    git.use_home(spec.get("git_home"))
    tools = Tools(Commits(spec["repo"], {v: spec["commits"][v] for v in VERSIONS}, os.path.dirname(spec["record"])))
    with open(spec["record"], "a", encoding="utf-8") as log:

        def record(entry: dict) -> None:
            log.write(json.dumps(entry) + "\n")
            log.flush()

        server = Server(tools, record)
        for line in sys.stdin.buffer:
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                continue
            reply = server.handle(message)
            if reply is not None:
                sys.stdout.buffer.write(json.dumps(reply).encode("ascii") + b"\n")
                sys.stdout.buffer.flush()
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--search"]:
        return _search_worker()
    if len(argv) != 1:
        print("usage: reviewtools.py <spec.json>", file=sys.stderr)
        return 2
    with open(argv[0], encoding="utf-8") as fh:
        return serve(json.load(fh))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
