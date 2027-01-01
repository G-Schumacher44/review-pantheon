#!/usr/bin/env python3
"""PreToolUse hook: stop private details before they reach a public GitHub repository.

Runs when Claude commits, pushes, tags, or writes a pull request, issue, comment, release or gist.
  public repository  -> the call is blocked, and Claude is told what to change
  private repository -> the call goes ahead, and Claude gets a warning (links, paths and keys in the text only:
                        private names are normal there, and warning on them would fire on almost every PR)

What it looks for:
  - links to Claude sessions, chats and artifacts, and internal message or session ids
  - paths on a personal computer (/Users/<name>, /Volumes/<disk>, C:\\Users\\<name>)
  - keys and tokens
  - names of private repositories, asked from GitHub when needed, never listed here
  - words from the private lists below

Word lists (one per line, '#' starts a comment, '!word' means the word is fine):
  public-text-terms.txt beside this script, ~/.claude/public-text-terms.txt, $PUBLIC_TEXT_TERMS
  .public-text-allow at the root of a repository: exact text that is fine there

What can't be read before the command runs is stopped too, on a public repository: a body built by another command,
or a push of a commit that the same command makes from files a program has just written. Run those as separate commands.

This file is copied into public repositories, so it must never contain a private name itself.
It reads the command text and never runs it. It catches slips, not someone working around it.
`public-text-guard.py --scan FILE…` runs the same check on files.
Python 3.9+, standard library only.
"""

import base64
import binascii
import fnmatch
import functools
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.environ.get("PUBLIC_TEXT_CACHE") or os.path.join(
    os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "public-text-guard.json")
NEW_REPO = "the new repository"
TTL = {"public": 86400, "private": 600, "names": 86400}
# Past these sizes the text counts as not read, which stops the call: half a check would look like a clean one.
MAX_FILE, MAX_DIFF = (int(v) if v.isdigit() else usual for v, usual in (
    (os.environ.get("PUBLIC_TEXT_MAX_FILE", ""), 2_000_000), (os.environ.get("PUBLIC_TEXT_MAX_DIFF", ""), 50_000_000)))

# ── what counts as private ──────────────────────────────────────────────────────────────────────

PLACEHOLDER = (r"(?i:you|your[\w.-]*|me|user(?:name)?|name|someone|somebody|example|alice|bob|carol|jane|john|jdoe|"
               r"dev|developer|runner|node|app|vscode|ubuntu|root|admin|linuxbrew|shared|test\w*|foo|bar|x+)\d*")
PATTERNS = [
    ("a link to a Claude session or chat",
     r"(?:https?://)?claude\.ai/(?:code/session_|chat/|artifacts?/|project/|cowork/)[\w/-]+|\bClaude-Session:[^\n]*"),
    ("an internal session or message id",
     r"\b(?:session|cse|cmsg|chan|toolu)_0[\dA-Za-z]{18,}\b|\bPRRT_\w{8,}"),
    ("a path on a personal computer",
     r"(?<![\w.])/Users/(?!" + PLACEHOLDER + r"(?![\w.-]))[A-Za-z][\w.-]*(?:/[\w./-]*)?"
     r"|(?<![\w.])/home/(?!" + PLACEHOLDER + r"(?![\w.-]))[a-z][\w.-]*/[\w./-]*"
     r"|(?<![\w.])/Volumes/[A-Za-z0-9][\w.-]*(?:/[\w./-]*)?"
     r"|\b[A-Z]:\\{1,2}Users\\{1,2}(?!" + PLACEHOLDER + r"(?![\w.-]))[A-Za-z][\w.-]*"),
    ("a key or token",
     r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_\w{50,}|\bsk-ant-[\w-]{20,}|\bAKIA[0-9A-Z]{16}\b"
     r"|\bxox[abprs]-[\w-]{20,}|\bAIza[\w-]{35}\b|\bpypi-[\w-]{50,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
PATTERNS = [(kind, re.compile(rx)) for kind, rx in PATTERNS]
SECRET = "a key or token"
PATH = "a path on a personal computer"


class Finding:
    def __init__(self, kind, match, where):
        self.kind, self.match, self.where = kind, match, where

    def __str__(self):
        shown = self.match if self.kind != SECRET else self.match[:6] + "…"
        shown = re.sub(r"\s+", " ", shown).strip()
        return f"{self.where}: {self.kind}: {shown[:100]}"


class Terms:
    """Private words and private repository names, minus the allowed ones."""

    def __init__(self, words=(), allowed=(), private_repos=(), public_repos=(), listed=False):
        self.allowed = {a.lower() for a in allowed}
        self.knows_repos = listed
        self.rules = [("a private name", self._rx([w for w in words if w.lower() not in self.allowed]))]
        public_parts = {p for r in public_repos for p in re.split(r"[-_.]", r.split("/")[-1].lower())}
        public_names = {r.split("/")[-1].lower() for r in public_repos}
        whole, only_as_repo = [], []
        for slug in private_repos:
            name = slug.split("/")[-1]
            only_as_repo.append(slug)
            if name.lower() in public_names:
                continue
            only_as_repo.append(name + "#")
            # A word marked as fine, a very short one, or one that a public repository also uses is an
            # ordinary word: only owner/name and name#12 point at the private repository.
            ordinary = name.lower() in self.allowed or name.lower() in public_parts or len(name) < 5
            if not ordinary or ("-" in name or "_" in name) and name.lower() not in self.allowed:
                whole.append(name)
        self.rules.append(("a private repository", self._rx(whole, only_as_repo)))

    @staticmethod
    def _rx(whole, prefixes=()):
        def flex(w):
            return re.sub(r"(?:\\-|_|-)", "[-_]", re.escape(w)).replace(r"\ ", r"[\s_-]+")
        alts = [flex(w) + r"(?!\w)" for w in sorted(set(whole), key=len, reverse=True)]
        for p in sorted(set(prefixes), key=len, reverse=True):
            alts.append(re.escape(p[:-1]) + r"#\d+" if p.endswith("#") else re.escape(p) + r"(?![\w-]|\.\w)")
        return re.compile(r"(?<![\w])(?:" + "|".join(alts) + ")", re.I) if alts else None

    def allows(self, match):
        """An allowed path also covers what is inside that folder, never a longer name beside it."""
        m = match.lower().rstrip("/.")
        return any(m == a.rstrip("/") or ("/" in a and m.startswith(a.rstrip("/") + "/")) for a in self.allowed)


def scan(text, terms, where):
    out, seen, taken = [], set(), []
    for kind, rx in PATTERNS + terms.rules:
        for m in rx.finditer(text) if rx else ():
            hit = m.group(0).rstrip(".,;:)")
            if any(a <= m.start() < b for a, b in taken) or terms.allows(hit):
                continue
            taken.append(m.span())                                  # a name inside a flagged path is one finding
            if (kind, hit.lower()) in seen:
                continue
            seen.add((kind, hit.lower()))
            spot = where
            if isinstance(where, list):     # added lines of a diff: (start offset, "file:line")
                spot = next((w for off, w in reversed(where) if off <= m.start()), "the change")
            out.append(Finding(kind, hit, spot))
    return out


# ── asking git and GitHub ───────────────────────────────────────────────────────────────────────

class Unread(Exception):
    """Couldn't be checked in full: too big, too slow, or git gave an error."""


def run(args, cwd=None, timeout=10, env=None, whole=False):
    """Output of a command, or None if it failed. whole: raise Unread rather than pass on a partial answer."""
    try:
        p = subprocess.run(args, cwd=cwd, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=dict(os.environ, **(env or {})))
    except subprocess.TimeoutExpired:
        if whole:
            raise Unread(f"git took over {timeout} seconds") from None
        return None
    except (OSError, subprocess.SubprocessError):
        return None
    if whole and p.returncode:
        raise Unread("git gave an error")
    if whole and len(p.stdout) > MAX_DIFF:
        raise Unread(f"over {MAX_DIFF // 1_000_000} MB")
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None


def cache_read():
    try:
        with open(CACHE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cache_write(updates):
    data = cache_read()
    data.update({k: [v, time.time()] for k, v in updates.items()})
    try:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CACHE))
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, CACHE)
    except OSError:
        pass


def visibility(slug):
    """'public', 'private' or 'unknown'. Remembered briefly, because a private one can be made public."""
    if slug in ("gist", NEW_REPO):
        return "public"
    key = "repo:" + slug.lower()
    old, at = cache_read().get(key, (None, 0))
    if old and time.time() - at < TTL.get(old, 0):
        return old
    got = run(["gh", "api", f"repos/{slug}", "--jq", ".visibility"], timeout=8)
    got = (got or "").strip()
    if got not in ("public", "private", "internal"):
        # No gh, or gh can't see it. A repository that opens with no sign-in is public.
        anon = run(["git", "-c", "credential.helper=", "ls-remote", f"https://github.com/{slug}.git", "HEAD"],
                   timeout=8, env={"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"})
        got = "public" if anon else ""
    got = "private" if got == "internal" else got
    if got:
        cache_write({key: got})
        return got
    return old or "unknown"


SLUG = re.compile(r"(?:github\.com[:/]|^)([\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def slug_of(url):
    m = SLUG.search(url or "")
    return m.group(1) if m else None


def git(cwd, *args, **kw):
    return run(["git", "-C", cwd, *args], **kw)


def remotes(cwd):
    """{name: the address it fetches from}. Its branches here show what is there; it can push somewhere else."""
    out = {}
    for line in (git(cwd, "remote", "-v") or "").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            out.setdefault(parts[0], parts[1])                      # git lists the fetch address first
    return out


def default_slug(cwd):
    """The repository gh and a commit in this folder belong to."""
    if not cwd:
        return None
    rem = remotes(cwd)
    chosen = (git(cwd, "config", "--get-regexp", r"^remote\..*\.gh-resolved$") or "").split()
    if chosen:
        name = chosen[0][len("remote."):-len(".gh-resolved")]
        if chosen[-1] != "base":
            return slug_of(chosen[-1])
        if name in rem:
            return slug_of(rem[name])
    for name in ("upstream", "github", "origin", *rem):
        if name in rem and slug_of(rem[name]):
            return slug_of(rem[name])
    return None


def account_repos(cwd):
    """(private, public, whether GitHub gave the list) repositories, as owner/name. Nothing is kept by hand."""
    names, at = cache_read().get("names", (None, 0))
    if names and time.time() - at < TTL["names"]:
        return [*names, True]
    got = run(["gh", "api", "--paginate", "user/repos?per_page=100", "--jq", '.[] | .visibility + " " + .full_name'],
              timeout=25)
    if got:
        pairs = [line.split(" ", 1) for line in got.splitlines() if " " in line]
        names = [[s for v, s in pairs if v != "public"], [s for v, s in pairs if v == "public"]]
        cache_write({"names": names})
        return [*names, True]
    if names:
        return [*names, False]                                      # an old list: it may miss some
    # Cloud sessions can't list the account. The repositories cloned next to this one are a fair stand-in.
    top = (git(cwd, "rev-parse", "--show-toplevel") or "").strip() if cwd else ""
    root, slugs = os.path.dirname(top), set()
    for d in sorted(os.listdir(root))[:60] if top and os.path.isdir(root) else ():
        if os.path.exists(os.path.join(root, d, ".git")):
            slugs.add(slug_of((git(os.path.join(root, d), "remote", "get-url", "origin") or "").strip()))
    slugs = sorted(filter(None, slugs))
    with ThreadPoolExecutor(8) as pool:
        seen = list(zip(slugs, pool.map(visibility, slugs)))
    return [[s for s, v in seen if v == "private"], [s for s, v in seen if v == "public"], False]


def read_list(text):
    words, allowed = [], []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip() if not line.lstrip().startswith("!") else line.strip()
        if line:
            (allowed if line.startswith("!") else words).append(line.lstrip("!").strip())
    return words, allowed


@functools.lru_cache(maxsize=None)
def load_terms(cwd):
    words, allowed = [], []
    for text in (read_file(os.path.join(HERE, "public-text-terms.txt")),
                 read_file(os.path.expanduser("~/.claude/public-text-terms.txt")),
                 os.environ.get("PUBLIC_TEXT_TERMS", "").replace(",", "\n")):
        w, a = read_list(text or "")
        words += w
        allowed += a
    top = (git(cwd, "rev-parse", "--show-toplevel") or "").strip() if cwd else ""
    if top:
        listed = read_file(os.path.join(top, ".public-text-allow")) or ""
        allowed += [s.strip() for s in listed.splitlines() if s.strip() and not s.strip().startswith("#")]
    return Terms(words, allowed, *account_repos(cwd))


def read_file(path):
    """The text of a file, or None if it can't be read in full."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_FILE + 1)
    except (OSError, ValueError):
        return None
    return data.decode("utf-8", "replace") if len(data) <= MAX_FILE else None


def is_binary(path):
    try:
        with open(path, "rb") as f:
            return b"\0" in f.read(8000)
    except OSError:
        return True                                                 # gone, or a folder: nothing to read


# ── reading a shell command ─────────────────────────────────────────────────────────────────────
# A small shell reader: quotes, $VAR set in the same command, $(cat <<EOF …), heredocs, pipes, `cd`,
# and files the command writes before it uses them. Text it can't work out is marked `unknown`.

class Word:
    def __init__(self):
        self.text, self.unknown, self.quoted = "", False, False


class Command:
    def __init__(self, depth):
        self.words, self.depth = [], depth
        self.stdin, self.stdin_unknown = None, False    # text on standard input, when it can be read
        self.reads, self.writes, self.source = [], [], None
        self.heredocs = []


class State:
    """What the command has done so far: variables, files written, folder, files staged."""

    def __init__(self, cwd, variables=None, level=0):
        self.cwd, self.vars, self.files = cwd, dict(variables or {}), {}
        self.level, self.stack, self.staged, self.found = level, [], [], []
        self.branch = None      # a branch made in this command
        self.refs = {}          # branches and tags made in this command, and what each one starts from
        self.kinds = {}         # and whether each is a branch or a tag
        self.head = "HEAD"      # what this command has checked out by now
        # Shared with scripts it runs. changed: a command that may have changed files in ways that can't be read.
        # unseen: a commit was made after that, so a push in the same command would send something unchecked.
        self.run = {"changed": False, "unseen": False, "moved": False}      # moved: a remote's address was changed


UNKNOWN = object()
OPERATORS = ";&|()\n"
SHELLS = {"bash", "sh", "zsh", "dash", "source", "."}
SAFE_OUTPUT = {"date", "wc", "seq"}
CHANGES_NOTHING = {
    "cd", "pushd", "popd", "echo", "printf", "test", "[", "[[", "true", "false", ":", "ls", "cat", "head", "tail", "grep",
    "egrep", "rg", "wc", "date", "pwd", "export", "set", "unset", "shopt", "sleep", "which", "type", "sort", "uniq", "diff", "cmp",
    "jq", "cut", "tr", "read", "exit", "return", "break", "continue", "wait", "trap", "mkdir", "touch", "rm", "rmdir", "chmod",
    "seq", "basename", "dirname", "realpath", "readlink", "stat", "file", "shasum", "sha256sum", "md5", "gh", "curl", "git",
    "eval", "fi", "done", "}", "case", "esac", "for", "select", "awk", "tee", "cp", "mv", *SHELLS}
# Except these forms of them, which leave a new file behind.
WRITES_FILES = re.compile(r"curl .*?(?<!\S)(?:-[a-zA-Z]*[oO](?! ?/dev/null)|--output (?!/dev/null)|--remote-name)|sort .*-o"
                          r"|gh (?:(?:release|run) download|pr checkout|repo clone)|git (?:clone|submodule|worktree|archive)\b")
# Test and lint runs. They can write files too, but stopping every `test && commit && push` would cost more than it finds.
CHECKS_ONLY = re.compile(r"(?:(?:uv|poetry|pipenv) run |npx |python[\d.]* -m )?(?:pytest|mypy|pyright|tsc|shellcheck|unittest|py_compile|eslint"
                         r"|ruff (?:check|format --check)|(?:npm|pnpm|yarn|go|cargo|make|swift|bun|deno) (?:run )?(?:test|lint|vet|check))\b"
                         r"(?!.* --fix)")


class Reader:
    def __init__(self, text, state, nested=False):
        self.s, self.i, self.state, self.nested = text, 0, state, nested
        self.depth, self.queue, self.pending, self.last = 0, [], [], None
        self.cases = []         # open case statements: [depth, True while a pattern comes next]

    def peek(self, n=1):
        return self.s[self.i:self.i + n]

    def read(self):
        """Read every command, handling each once its heredocs are in. Returns the commands."""
        done, cmd, piped = [], Command(0), None
        while self.i < len(self.s):
            c = self.peek()
            if c in " \t\r":
                self.i += 1
            elif self.peek(2) == "\\\n":
                self.i += 2
            elif c == "#":
                while self.i < len(self.s) and self.peek() != "\n":
                    self.i += 1
            elif c in "(|)" and self.cases and self.cases[-1] == [self.depth, True]:    # `(a|b)`: a pattern
                self.i += 1
                if c == ")":
                    self.cases[-1][1] = False
                    cmd, piped = Command(self.depth), None
            elif c == ")" and self.nested and self.depth == 0:
                break
            elif c == ")" and self.depth == 0:                      # `a)` in a case statement: a pattern, no command
                self.i += 1
                cmd, piped = Command(0), None
            elif c in OPERATORS:
                two = self.peek(2)
                if two == "&>":
                    self.redirect(cmd)
                    continue
                self.i += 2 if two in ("&&", "||", ";;", "|&") else 1
                self.finish(cmd, piped, done)
                piped = cmd if c == "|" and two != "||" else None
                if c == "(":
                    self.depth += 1
                elif c == ")":
                    self.depth -= 1
                    self.cases = [k for k in self.cases if k[0] <= self.depth]
                elif two in (";;", ";&") and self.cases:
                    self.cases[-1][1] = True
                cmd = Command(self.depth)
                if c == "\n":
                    self.take_heredocs()
                    self.flush(done)
            elif c in "<>" and self.peek(2) not in ("<(", ">("):
                self.redirect(cmd)
            else:
                w = self.word()
                if w.text.isdigit() and not w.quoted and self.peek() in ("<", ">"):
                    continue                                        # the 2 in 2>file
                cmd.words.append(w)
                said = [] if w.quoted else [x.text for x in cmd.words]
                if said[-1:] == ["in"] and said[-3:-2] == ["case"] and set(said[:-3]) <= KEYWORDS:
                    self.cases.append([self.depth, True])
                    cmd = Command(self.depth)
                elif said == ["esac"] and self.cases:
                    self.cases.pop()
        self.finish(cmd, piped, done)
        self.take_heredocs()
        self.flush(done)
        return done

    def finish(self, cmd, piped, done):
        if not (cmd.words or cmd.writes or cmd.heredocs or cmd.reads):
            return
        cmd.source = piped
        self.queue.append(cmd)
        if not self.pending:
            self.flush(done)

    def flush(self, done):
        for cmd in self.queue:
            handle(cmd, self.state)
            done.append(cmd)
        self.queue = []

    def take_heredocs(self):
        for cmd, tag, dash, literal in self.pending:
            body = []
            while self.i < len(self.s):
                end = self.s.find("\n", self.i)
                end = len(self.s) if end < 0 else end
                line = self.s[self.i:end]
                stripped = line.lstrip("\t") if dash else line
                # `EOF)` closes a heredoc inside $( … ) in the wild, though strictly it shouldn't.
                if stripped.rstrip("\r") == tag or (self.nested and re.fullmatch(re.escape(tag) + r"\s*\)+.*", stripped)):
                    self.i += len(line) - len(stripped) + len(tag)
                    break
                body.append(stripped)
                self.i = min(end + 1, len(self.s))
            text = "\n".join(body)
            if not literal:
                w = Word()
                inner = Reader(text, self.state)
                inner.expand_until(w, None)
                text, cmd.stdin_unknown = w.text, w.unknown
            cmd.stdin = text
        self.pending = []

    def redirect(self, cmd):
        m = re.compile(r"&>>?|<<<|<<-?|<>|>>|>\||[<>]&?").match(self.s, self.i)
        op = m.group(0)
        self.i = m.end()
        while self.peek() and self.peek() in " \t":
            self.i += 1
        if op.startswith("<<") and op != "<<<":
            w = self.word()
            self.pending.append((cmd, w.text, op == "<<-", w.quoted))
            cmd.heredocs.append(w.text)
            return
        w = self.word()
        if op == "<<<":
            cmd.stdin, cmd.stdin_unknown = w.text, w.unknown
        elif op in ("<", "<>"):
            cmd.reads.append(w)
        elif not op.endswith("&") and w.text != "/dev/null":
            cmd.writes.append((w, op.endswith(">>")))

    def lookup(self, name):
        got = self.state.vars.get(name, os.environ.get(name))
        if got is None and name.isdigit() and not self.state.level and not FUNCTION.search(self.s):
            return ""                                               # "costs $5" typed in double quotes
        return None if got is UNKNOWN else got

    def word(self):
        w = Word()
        while self.i < len(self.s):
            c = self.peek()
            if c in " \t\r" + OPERATORS or (c in "<>" and self.peek(2) not in ("<(", ">(")):
                break
            if c == "\\":
                if self.peek(2) != "\\\n":
                    w.text += self.s[self.i + 1:self.i + 2]
                    w.quoted = True
                self.i += 2
            elif c == "'":
                end = self.s.find("'", self.i + 1)
                end = len(self.s) if end < 0 else end
                w.text += self.s[self.i + 1:end]
                w.quoted = True
                self.i = end + 1
            elif c == '"':
                self.i += 1
                w.quoted = True
                self.expand_until(w, '"')
                self.i += 1
            elif c in "$`":
                self.expand(w)
            elif c in "<>":                                         # <( … )
                self.i += 1
                w.unknown = True
                self.substitution()
            else:
                w.text += c
                self.i += 1
        return w

    def expand_until(self, w, end):
        """Text in double quotes, or the body of a heredoc (no end): $ and ` are worked out, the rest is as written."""
        while self.i < len(self.s) and self.peek() != end:
            if self.peek() == "\\":
                nxt = self.s[self.i + 1:self.i + 2]
                w.text += "" if nxt == "\n" else nxt if nxt and nxt in "\\$`" + (end or "") else "\\" + nxt
                self.i += 2
            elif self.peek() in "$`" and self.peek(2) != "$'":
                self.expand(w)
            else:
                w.text += self.peek()
                self.i += 1

    def expand(self, w):
        rest = self.s[self.i:]
        if rest.startswith("$'"):
            m = re.match(r"\$'((?:\\.|[^'\\])*)'?", rest, re.S)
            body = re.sub(r"\\([nrt'\"\\])", lambda e: {"n": "\n", "r": "\r", "t": "\t"}.get(e.group(1), e.group(1)),
                          m.group(1))
            w.text, w.quoted = w.text + body, True
            self.i += m.end()
        elif rest.startswith("$(("):
            end = self.s.find("))", self.i)
            self.i = len(self.s) if end < 0 else end + 2
            w.text += "0"
        elif rest.startswith("$("):
            self.i += 1
            self.add(w, self.substitution())
        elif rest.startswith("`"):
            m = re.match(r"`((?:\\.|[^`\\])*)`?", rest, re.S)
            self.i += m.end()
            inner = Reader(re.sub(r"\\([`$\\])", r"\1", m.group(1)), self.state)
            self.add(w, output_of(inner.read(), self.state))
        else:
            m = re.match(r"\$(?:\{(\w+)\}|(\w+)|\{[^}]*\}|[?#!$@*-])", rest)
            if not m:
                w.text += "$"
                self.i += 1
                return
            self.i += m.end()
            name = m.group(1) or m.group(2)
            if m.group(0) not in ("$?", "$#", "$!", "$$"):
                self.add(w, self.lookup(name) if name else None)

    @staticmethod
    def add(w, value):
        if value is None:
            w.unknown = True
        else:
            w.text += value

    def substitution(self):
        """At the `(` of $( … ): read the commands inside, and work out their output if it is simple."""
        inner = Reader(self.s[self.i + 1:], self.state, nested=True)
        cmds = inner.read()
        self.i += inner.i + 2
        return output_of(cmds, self.state)


def output_of(cmds, state):
    """What a command prints, when that is plain from its text; else None."""
    if len(cmds) > 1 and all(c.source is None for c in cmds):
        return None
    cmd = cmds[-1] if cmds else None
    if not cmd or not cmd.words:
        return read_paths([w for w in cmd.reads], state) if cmd and cmd.reads else ("" if not cmd else None)
    name, args = os.path.basename(cmd.words[0].text), cmd.words[1:]
    if name == "cat":
        paths = [a for a in args if not (a.text.startswith("-") and len(a.text) > 1)]
        return read_paths(paths, state) if paths and paths[0].text != "-" else stdin_of(cmd, state)
    if name in ("echo", "printf"):
        if any(a.unknown for a in args):
            return None
        said = [a.text for a in args]
        while name == "echo" and said and re.fullmatch(r"-[neE]+", said[0]):
            said.pop(0)
        return printf(said) if name == "printf" else " ".join(said).replace("\\n", "\n")
    if [w.text for w in cmd.words] == ["git", "rev-parse", "--show-toplevel"]:
        return (git(state.cwd, "rev-parse", "--show-toplevel") or "").strip() or None if state.cwd else None
    if name == "git" and args and args[0].text in ("rev-parse", "describe") or said_by(cmd) == "git branch --show-current":
        names = said_by(cmd) == "git branch --show-current" or args[0].text == "describe" or "--abbrev-ref" in said_by(cmd)
        if names and state.branch and args[0].text != "describe":
            return state.branch
        got = git(state.cwd, *[a.text for a in args]) if state.cwd and not any(a.unknown for a in args) else None
        return got.strip() if got is not None else None if names else "0"           # otherwise it is a commit's number
    if name == "wc" and any(a.unknown for a in args) or name not in SAFE_OUTPUT:
        return None
    return " ".join(["0"] + [a.text for a in args if a.text[:1] != "-"])            # `wc -l FILE` prints the name too


def said_by(cmd):
    return " ".join(w.text for w in cmd.words)


def printf(args):
    """What printf prints, for the formats people use (%s %b %q %d %i %%); else None."""
    args = args[1:] if args[:1] == ["--"] else args
    if not args or args[0].startswith("-"):
        return None
    form, values, out = args[0], args[1:], []
    parts = re.split(r"(%(?:-?\d*[sbqdi]|%))", form)
    if any("%" in p for p in parts[::2]):
        return None
    takes = [p for p in parts[1::2] if p != "%%"]
    for _ in range(max(1, -(-len(values) // len(takes))) if takes else 1):      # the format repeats until all are used
        for n, p in enumerate(parts):
            out.append(p if n % 2 == 0 else "%" if p == "%%" else values.pop(0) if values else "")
    return "".join(out).replace("\\n", "\n").replace("\\t", "\t")


def read_paths(words, state):
    parts = [file_text(w, state) for w in words]
    return None if None in parts else "\n".join(parts)


def file_text(w, state, script=False, cwd=""):
    """The text of a file as it will be. After a program ran in the same command, the file on disk may be an old one."""
    if w.unknown:
        return None
    path = os.path.normpath(os.path.join((state.cwd if cwd == "" else cwd) or "/", os.path.expanduser(w.text)))
    if path in state.files:
        got = state.files[path]
        return None if got is UNKNOWN else got
    return None if state.run["changed"] and not script else read_file(path)


def stdin_of(cmd, state):
    if cmd.stdin is not None:
        return None if cmd.stdin_unknown else cmd.stdin
    if cmd.reads:
        return file_text(cmd.reads[-1], state)
    return output_of([cmd.source], state) if cmd.source else None


# ── what each command would publish ─────────────────────────────────────────────────────────────

class Post:
    """One thing about to be written: the repository, its texts, and what couldn't be read."""

    def __init__(self, action, slug, cwd, leaves=True):
        self.action, self.slug, self.cwd, self.leaves = action, slug, cwd, leaves
        self.texts, self.unread, self.diffs = [], [], []
        self.files = []         # (name, new text) of files that the same command writes and commits
        self.opens = False      # makes a private repository public
        self.settings = {}      # what an API request sets
        self.unseen = False     # would send a commit whose files can't be read before the command runs
        self.notes = []         # what wasn't checked, when that is only worth a warning
        self.nested = False     # found inside a script: text it builds as it runs is only a warning
        self.loose = False      # a script in another language, read as plain text: a path in it is only a warning

    def add(self, where, text, needed=True):
        if text:
            self.texts.append((where, text))
        elif text is None and needed:
            self.unread.append(where)

    def add_word(self, where, w, needed=True):
        if w is not None:
            self.add(where, w.text)
            if w.unknown and needed:
                self.unread.append(where)

    def unpushed(self, heads, known, state):
        """Commits that would leave this computer: their messages and every line they add."""
        self.unseen = state.run["unseen"]
        # --cc: a merge shows only the lines that none of its parents had. Without it a merge shows nothing.
        self.diffs.append(["log", "--no-color", "--no-ext-diff", "-U0", "-p", "--cc", "--format=%x00commit %h%n%B%x00",
                           *heads, *(["--not"] if known else []), *known])


KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "time"}
RUNNERS = {"env": "uSC", "command": "", "exec": "a", "nohup": "", "sudo": "ugC", "nice": "n", "timeout": "ks",
           "stdbuf": "ioe", "builtin": "", "caffeinate": "t", "xargs": "InPLd"}
INTERPRETERS = re.compile(r"(python[\d.]*|node|ruby|perl|deno|bun|osascript)$")
ASSIGN = re.compile(r"([A-Za-z_]\w*)(\+?)=(.*)", re.S)
FUNCTION = re.compile(r"\bfunction\s+\w|\w\s*\(\s*\)\s*\{")
PUBLISHES = re.compile(r"api\.github\.com|gh\b\W{1,6}(?:pr|issue|release|gist|api|label|repo)\b"
                       r"|\bgit\b[^\n]{0,80}\b(?:commit|push|tag)\b")


def assigned(m, w, state):
    old = state.vars.get(m.group(1), "") if m.group(2) else ""      # NAME+=more
    return UNKNOWN if w.unknown or old is UNKNOWN else old + m.group(3)


def handle(cmd, state):
    while len(state.stack) < cmd.depth:
        state.stack.append(state.cwd)
    while len(state.stack) > cmd.depth:
        state.cwd = state.stack.pop()
    words, local = list(cmd.words), {}
    while words:
        t, m = words[0].text, ASSIGN.match(words[0].text)
        name = os.path.basename(t)
        if m:
            local[m.group(1)] = assigned(m, words[0], state)
        elif name in ("export", "local", "readonly", "declare", "typeset"):
            for w in words[1:]:
                m = ASSIGN.match(w.text)
                if m:
                    state.vars[m.group(1)] = assigned(m, w, state)
            return
        elif t == "function" and len(words) > 1:
            words.pop(0)
        elif t == "for" and len(words) > 3:                         # one value stands for each round of the loop
            known = not any(w.unknown for w in words[3:])
            state.vars[words[1].text] = " ".join(w.text for w in words[3:]) if known else UNKNOWN
            return
        elif name in RUNNERS and len(words) > 1:
            takes, words = RUNNERS[name], words[1:]
            while words and words[0].text.startswith("-"):
                flag = words.pop(0).text
                if len(flag) == 2 and flag[1] in takes and words:
                    words.pop(0)
            if name == "timeout" and words:
                words.pop(0)
            continue
        elif name == "find" and any(w.text in ("-exec", "-execdir") for w in words):
            words = words[next(i for i, w in enumerate(words) if w.text in ("-exec", "-execdir")) + 1:]
            continue
        elif t not in KEYWORDS:
            break
        words.pop(0)
    if not words:
        state.vars.update(local)
    else:
        act(cmd, words, local, state)
    record_files(cmd, words, state)


def record_files(cmd, words, state):
    """Remember what a file will hold once this command has run, so a later --body-file can be read."""
    def path_of(w):
        return os.path.normpath(os.path.join(state.cwd or "/", os.path.expanduser(w.text)))
    def keep(path, text):
        if path != os.devnull:
            state.files[path] = text
    name = os.path.basename(words[0].text) if words else ""
    targets = list(cmd.writes)
    if name == "tee":
        append = any(w.text in ("-a", "--append") for w in words[1:])
        targets += [(w, append) for w in words[1:] if not w.text.startswith("-")]
        text = stdin_of(cmd, state)
    else:
        text = output_of([cmd], state) if targets else None
    first = (cmd.source.words if name == "tee" and cmd.source else words) or [Word()]
    writer = os.path.basename(first[0].text)
    bare = writer == "printf" or writer == "echo" and len(first) > 1 and re.fullmatch(r"-[eE]*n[neE]*", first[1].text)
    for w, append in targets:
        old = file_text(w, state) if append else ""
        known = text is not None and not w.unknown and old is not None
        keep(path_of(w), old + text + ("" if bare else "\n") if known else UNKNOWN)
    if name in ("cp", "mv") and (len([w for w in words if not w.text.startswith("-")]) != 3 or any(
            os.path.isdir(path_of(w)) for w in words[1:-1])):
        state.run["changed"] = True                                 # several files, or a folder
    elif name in ("cp", "mv") and len(words) >= 3 and not words[-1].unknown:
        got = file_text(words[-2], state)
        target = path_of(words[-1])
        if os.path.isdir(target):
            target = os.path.join(target, os.path.basename(words[-2].text))
        keep(target, UNKNOWN if got is None else got)
    elif (name == "sed" and any(w.text.startswith("-i") for w in words)) or INTERPRETERS.match(name):
        said = " ".join([w.text for w in words] + [cmd.stdin or ""])
        for m in re.finditer(r"[\w./~-]+\.(?:md|txt|json|ya?ml)\b", said):   # it may rewrite a file it names
            state.files[os.path.normpath(os.path.join(state.cwd or "/", os.path.expanduser(m.group(0))))] = UNKNOWN
    reads = name in CHANGES_NOTHING or (name == "sed" and not any(w.text.startswith("-i") for w in words))
    said = " ".join([name] + [w.text for w in words[1:]])
    if words and (words[0].unknown or not reads and not CHECKS_ONLY.match(said) or WRITES_FILES.match(said)):
        state.run["changed"] = True


def act(cmd, words, local, state):
    name, args = os.path.basename(words[0].text), words[1:]
    if name in ("cd", "pushd"):
        target = args[-1] if args else None
        if target and not target.unknown and target.text != "-":
            path = os.path.normpath(os.path.join(state.cwd or "/", os.path.expanduser(target.text)))
            state.cwd = path if os.path.isdir(path) else None
        elif target:
            state.cwd = None
    elif name == "git":
        git_command(cmd, args, state)
    elif re.fullmatch(r"(?:\w+_)?gh", name):                         # gh, or a script's own wrapper around it
        gh_command(cmd, args, local, state)
    elif name == "curl":
        curl_command(cmd, args, state)
    elif name == "eval":
        nested(" ".join(a.text for a in args), state)
    else:
        script_command(cmd, name, words, state)


def nested(text, state, arguments=()):
    if state.level >= 3:
        return
    inner = State(state.cwd, state.vars, state.level + 1)
    inner.files, inner.run, inner.staged = state.files, state.run, state.staged
    inner.vars.update({str(n + 1): UNKNOWN if a.unknown else a.text for n, a in enumerate(arguments)})
    try:
        Reader(text, inner).read()
    except Exception as e:  # noqa: BLE001 - say so: the command itself doesn't show that a script in it publishes
        post = Post("run a script that writes to GitHub", default_slug(state.cwd), state.cwd)
        post.notes.append(f"the script can't be read ({type(e).__name__}: {e}), so it was not checked")
        inner.found.append(post)
    for post in inner.found:
        post.nested = True
    state.found += inner.found


def script_command(cmd, name, words, state):
    """`bash post.sh`, `./post.sh`, `bash -c "…"`, `python post.py`, `python - <<EOF`: look inside."""
    args, code, interpreter = words[1:], None, INTERPRETERS.match(name)
    if name in SHELLS or interpreter:
        inline = next((i for i, a in enumerate(args) if re.fullmatch(r"-[a-z]*[ce]|--eval", a.text)), None)
        files = [i for i, a in enumerate(args) if not a.text.startswith("-") or a.text == "-"]
        if inline is not None and inline + 1 < len(args):
            code, args = args[inline + 1].text, args[inline + 2:]
        elif files and args[files[0]].text != "-":
            code, args = file_text(args[files[0]], state, True), args[files[0] + 1:]
        else:
            code = stdin_of(cmd, state) if cmd.stdin is None else cmd.stdin
    elif "/" in words[0].text and not words[0].unknown:
        code = file_text(words[0], state, True)
        first = (code or "").split("\n", 1)[0]
        if not first.startswith("#!"):
            return
        interpreter = not re.search(r"\b(?:ba|z|da)?sh\b", first)
    if not code or not PUBLISHES.search(code):
        state.run["changed"] |= name in SHELLS - {"source", "."}
        return
    if len(code) > 300_000:
        post = Post("run a very long script", default_slug(state.cwd), state.cwd)
        post.notes.append("it writes to GitHub and is too long to check")
        state.found.append(post)
        return
    if not interpreter:
        nested(code, state, args)
        return
    post = Post("run a script that writes to GitHub", default_slug(state.cwd), state.cwd)
    post.loose = True
    post.add("the script", code)
    state.found.append(post)


def options(args, takes):
    """Split arguments into ([(flag, Word or None)], [positional Words]). `takes`: flags with a value."""
    flags, rest, i = [], [], 0
    while i < len(args):
        a, i = args[i], i + 1
        t = a.text
        if t == "--":
            rest += args[i:]
            break
        if t.startswith("--"):
            flag, eq, value = t.partition("=")
            w = None
            if eq:
                w = Word()
                w.text, w.unknown = value, a.unknown
            elif flag in takes and i < len(args):
                w, i = args[i], i + 1
            flags.append((flag, w))
        elif t.startswith("-") and len(t) > 1:
            for k, ch in enumerate(t[1:], 1):
                if "-" + ch in takes:
                    w = Word()
                    w.text, w.unknown = t[k + 1:].lstrip("=") if len(t) > k + 1 else "", a.unknown
                    if not w.text and i < len(args):
                        w, i = args[i], i + 1
                    flags.append(("-" + ch, w))
                    break
                flags.append(("-" + ch, None))
        else:
            rest.append(a)
    return flags, rest


def file_or_stdin(w, cmd, state, cwd=""):
    return stdin_of(cmd, state) if w.text in ("-", "/dev/stdin") else file_text(w, state, cwd=cwd)


# git ---------------------------------------------------------------------------------------------

def git_command(cmd, args, state):
    cwd, i, moved = state.cwd, 0, False
    while i < len(args) and args[i].text.startswith("-"):
        t = args[i].text
        if t == "-C" and i + 1 < len(args):
            path = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(args[i + 1].text)))
            cwd = path if os.path.isdir(path) and not args[i + 1].unknown else None
        elif t.split("=")[0] in ("--git-dir", "--work-tree"):       # another repository: which one isn't followed
            path = t.partition("=")[2] or (args[i + 1].text if i + 1 < len(args) else "")
            path = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(path)))
            path = os.path.dirname(path) if os.path.basename(path) == ".git" else path
            cwd = path if os.path.isdir(path) else None
        elif t == "-c" and i + 1 < len(args):                       # settings for this command only: where does it push?
            moved |= bool(re.match(r"(?:remote|url|push|branch)\.", args[i + 1].text, re.I)) or args[i + 1].unknown
        i += 2 if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    if i >= len(args):
        return
    sub, args = args[i].text, args[i + 1:]
    if sub in ("add", "stage"):
        flags, paths = options(args, set())
        forced = bool({"-f", "--force"} & {f for f, _ in flags})    # then files that git ignores go in too
        state.staged.append((cwd, [p.text for p in paths] or ["."], forced))
    elif sub in ("checkout", "switch"):
        flags, rest = options(args, {"-b", "-B", "-c", "-C", "--orphan", "--create"})
        made = next((w.text for _, w in flags if w), None)
        state.branch = made or state.branch
        if cwd and rest and resolves(cwd, rest[0].text):
            state.branch, state.head = made or rest[0].text, rest[0].text
        if len(rest) > 1 or (rest and not made and cwd and not resolves(cwd, rest[0].text)):
            state.run["changed"] = True                             # files taken from another commit
    elif sub in ("stash", "apply", "restore", "reset"):
        state.run["changed"] = True
        state.run["unseen"] |= sub == "reset" and bool(cwd) and brings_local(args, cwd)
    elif sub in ("cherry-pick", "revert", "am") or sub == "merge" and not from_remote(args, cwd) \
            or sub in ("rebase", "pull") and cwd and brings_local(args, cwd, tracked(cwd, state) or ("origin" if sub == "pull" else "HEAD")) \
            or sub == "branch" and {"-f", "--force"} & {a.text for a in args}:
        state.run["unseen"] = True
    if sub in ("branch", "tag") and cwd:
        flags, rest = options(args, {"-m", "-F", "-u", "--message", "--file", "--local-user", "--set-upstream-to"})
        if rest and not {f for f, _ in flags} & {"-d", "-D", "--delete", "-l", "--list"}:
            state.refs[rest[0].text] = rest[1].text if len(rest) > 1 else state.head
            state.kinds[rest[0].text] = "refs/tags" if sub == "tag" else "refs/heads"
    if sub in ("commit", "tag", "merge", "notes"):
        git_message(cmd, sub, args, cwd, state)
    elif sub == "push":
        git_push(args, cwd, state, moved or state.run["moved"])
    elif sub == "remote" and args and args[0].text == "set-url" or sub == "config" and any(
            re.match(r"(?:remote|url)\.", a.text) for a in args[:-1]):
        state.run["moved"] = True


def resolves(cwd, ref):
    return bool(git(cwd, "rev-parse", "--verify", "-q", ref + "^{commit}"))


def open_remotes(cwd):
    """Remotes that anyone can read. What comes from a private one isn't out yet."""
    return {r for r, url in remotes(cwd).items() if slug_of(url) and visibility(slug_of(url)) == "public"} if cwd else set()


def from_remote(args, cwd):
    """`git merge origin/main`: what it brings in is public already."""
    refs = options(args, {"-m", "-F", "-s", "-X", "--strategy", "--strategy-option", "--into-name"})[1]
    opened = open_remotes(cwd)
    known = tuple(f"{r}/" for r in opened)
    return bool(refs) and bool(known) and all(
        r.text.startswith(known) or r.text == "FETCH_HEAD" and len(opened) == len(remotes(cwd)) for r in refs)


def tracked(cwd, state):
    """The remote that a plain `git pull` or `git rebase` takes commits from: a name, an address or `.`."""
    branch = state.branch or (git(cwd, "symbolic-ref", "--short", "HEAD") or "").strip()
    return (git(cwd, "config", f"branch.{branch}.remote") or "").strip() if branch else ""


def brings_local(args, cwd, usual="HEAD"):
    """`git rebase work`: commits of a branch that may never have been public. Not `origin/main`, HEAD or a file."""
    refs = [r.text for r in options(args, {"-X", "-s", "--onto", "-x", "--exec"})[1]]
    ref, every, opened = (refs or [usual])[0], remotes(cwd), open_remotes(cwd)
    if ref in every or ref == ".":
        return ref not in opened
    if "://" in ref or ref.startswith("git@"):                      # an address in place of a name
        return not slug_of(ref) or visibility(slug_of(ref)) != "public"
    return not ref.startswith(("HEAD", "@", *(f"{r}/" for r in opened))) and resolves(cwd, ref)


def coming_files(cwd, paths, forced, state):
    """Files this same command writes and then commits: [(name, new text)]. git can't show them yet."""
    top = os.path.realpath((git(cwd, "rev-parse", "--show-toplevel") or "").strip() or cwd)
    def under(real, names):
        full = [os.path.realpath(os.path.join(cwd, n)) for n in names]
        return any(real == w or real.startswith(w.rstrip("/") + "/") or fnmatch.fnmatch(real, w) for w in full)

    out = []
    for path, text in state.files.items():
        real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        name = os.path.relpath(real, top)
        if name.startswith("..") or not under(real, paths):
            continue
        if not under(real, forced) and git(cwd, "check-ignore", "-q", "--", real) is not None:
            continue
        if text is UNKNOWN:
            state.run["changed"] = True
        else:
            old = set((git(top, "show", f"HEAD:{name}") or "").splitlines())
            out.append((name, "\n".join(line for line in text.splitlines() if line not in old)))
    return out


def git_message(cmd, sub, args, cwd, state):
    takes = {"-m", "--message", "-F", "--file", "-C", "-c", "--author", "--date", "--trailer", "-u", "--local-user",
             "--fixup", "--squash", "--cleanup"}
    if sub == "commit":
        takes |= {"-t", "--template", "--reuse-message", "--reedit-message"}
    flags, paths = options(args, takes)
    post = Post({"commit": "commit", "tag": "tag"}.get(sub, f"git {sub}"), default_slug(cwd), cwd, leaves=False)
    names = {f for f, _ in flags}
    for flag, w in flags:
        if flag in ("-m", "--message", "--trailer") and w:
            post.add_word("the message", w)
        elif flag in ("-F", "--file") and w:
            post.add("the message", file_or_stdin(w, cmd, state, cwd))      # with `git -C dir`, a path starts from there
        elif flag in ("-C", "-c", "--reuse-message", "--reedit-message") and w and cwd and sub == "commit":
            post.add("the message taken from another commit", None if w.unknown else git(cwd, "log", "-1", "--format=%B", w.text))
    if sub == "commit" and cwd:
        base = ["diff", "--no-color", "--no-ext-diff", "-U0"]
        # A new repository has no HEAD before its first commit: compare with git's empty tree then.
        head = "HEAD" if resolves(cwd, "HEAD") else (git(cwd, "hash-object", "-t", "tree", os.devnull) or "HEAD").strip()
        added = [p for c, ps, _ in state.staged if c == cwd for p in ps]
        forced = [p for c, ps, force in state.staged if c == cwd and force for p in ps]
        if "-a" in names or "--all" in names:
            post.diffs.append(base + [head])
        elif paths:
            post.diffs.append(base + [head, "--"] + [p.text for p in paths])
        else:
            post.diffs.append(base + ["--cached"])
        if added:                                                   # `git add x && git commit` in one command
            post.diffs.append(base + [head, "--"] + added)
            post.diffs.append(["ls-files", "-z", "--others", "--exclude-standard", "--"] + added)
        if forced:                                                  # `git add -f` takes the ignored ones as well
            post.diffs.append(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--"] + forced)
        everything = [(git(cwd, "rev-parse", "--show-toplevel") or "").strip() or "."] if names & {"-a", "--all"} else []
        post.files = coming_files(cwd, added + [p.text for p in paths] + everything, forced, state)
        state.run["unseen"] |= state.run["changed"]
    if post.texts or post.unread or post.diffs or post.files:
        state.found.append(post)


def already_out(rem, slug):
    """What a commit is compared with: remotes that are the target or public. One on a private remote isn't out yet."""
    out = []
    for name, url in rem.items():
        s = slug_of(url)
        if s and (slug and s.lower() == slug.lower() or visibility(s) == "public"):
            out.append(f"--remotes={name}")
    return out


def commits_leave(post, state):
    """A commit made earlier in this command goes where this push or pull request goes."""
    for p in state.found:
        if p.cwd == post.cwd and not p.leaves and (post.slug in (None, "?") or visibility(post.slug) != "private"):
            p.slug, p.leaves = post.slug, True


def git_push(args, cwd, state, moved=False):
    flags, rest = options(args, {"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
    names = {f for f, _ in flags}
    if names & {"--delete", "-d", "--dry-run", "-n"}:
        return
    rem = remotes(cwd) if cwd else {}
    rest = [w for f, w in flags if f == "--repo" and w] + rest      # `git push --repo=origin work`
    if rest:
        remote = rest[0].text
    else:
        branch = (git(cwd, "symbolic-ref", "--short", "HEAD") or "").strip() if cwd else ""
        remote = next((v.strip() for v in (git(cwd, "config", k) for k in (
            f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote")) if v), "origin") \
            if cwd else ""
    urls = (git(cwd, "remote", "get-url", "--push", "--all", remote) or "").split() if remote in rem else [remote]
    here = [u for u in urls if u and "github.com" not in u and (os.path.isdir(u) or u.startswith(("/", ".", "file:")))]
    urls = [u for u in urls if u not in here]                       # leave out folders on this computer
    if here and not urls:
        return
    # A remote can have several addresses, and each one gets the push: go by one that isn't private.
    url = next((u for u in urls if not slug_of(u) or visibility(slug_of(u)) != "private"), urls[0]) if len(urls) > 1 else "".join(urls)
    post = Post("push", "?" if moved else slug_of(url), cwd)        # "?": it can go anywhere, so it is treated as public
    refs, heads = [r.text.lstrip("+") for r in rest[1:]], []
    if not refs and cwd:                                            # what git's settings push when no branch is named
        refs = [r.lstrip("+") for r in (git(cwd, "config", "--get-all", f"remote.{remote}.push") or "").split()]
        if (git(cwd, "config", "push.default") or "").strip() == "matching" and not refs:
            refs = ["refs/heads/*"]
        if (git(cwd, "config", "--bool", f"remote.{remote}.mirror") or "").strip() == "true":
            names.add("--mirror")
    if cwd and "--no-follow-tags" not in names and (git(cwd, "config", "--bool", "push.followTags") or "").strip() == "true":
        names.add("--follow-tags")
    if any("*" in r for r in refs):
        names |= {"--tags" if r.startswith("refs/tags") else "--branches" for r in refs if "*" in r}
        refs = [r for r in refs if "*" not in r] or ["HEAD"]
    if not refs or "HEAD" in refs:
        here = state.branch or (git(cwd, "symbolic-ref", "--short", "HEAD") if cwd else "")
        post.add("the branch name", (here or "").strip())
    for r in refs:
        src, _, dst = r.partition(":")
        if r == "tag":                                              # `git push origin tag v1`
            continue
        if src:
            # A branch or tag made earlier in this same command doesn't exist yet: read what it starts from.
            made = state.refs.get(re.sub("^refs/(?:heads|tags)/", "", src))
            heads.append(state.head if src == "HEAD" else made or (state.head if cwd and not resolves(cwd, src) else src))
            post.add("the branch or tag name", (dst or src).replace("refs/heads/", "").replace("refs/tags/", ""))
    if names & {"--all", "--branches", "--mirror"}:
        heads.append("--branches")
    if names & {"--tags", "--mirror"}:
        heads.append("--tags")
        heads += ["--all"] if "--mirror" in names else []           # notes and everything else
    elif "--follow-tags" in names and cwd:                          # only annotated tags on the commits being pushed
        post.diffs += [["for-each-ref", f"--merged={h}", "--format=%(if:equals=tag)%(objecttype)%(then)%00tag %(refname:short)"
                        "%0a%(refname:short) %(contents)%00%(end)", "refs/tags"] for h in heads or [state.head] if h[:2] != "--"]
    kinds = [f"refs/{k}" for h, k in (("--branches", "heads"), ("--tags", "tags")) if h in heads]
    for name in (git(cwd, "for-each-ref", "--format=%(refname:lstrip=2)", *kinds) or "").split() if cwd and kinds else ():
        if not resolves(cwd, f"refs/remotes/{remote}/{name}"):      # one that is there already is public already
            post.add("the branch or tag name", name)
    for name, start in state.refs.items():                          # made in this same command
        if state.kinds[name] in kinds:
            post.add("the branch or tag name", name)
            heads.append(start)
    commits_leave(post, state)
    if not cwd and post.slug not in (None, "?") and visibility(post.slug) == "public":
        post.unread.append("the folder it runs in, and so its commits,")
    elif not cwd:
        post.notes.append("couldn't tell which folder this runs in, so its commits were not checked")
    else:
        post.unpushed(heads or [state.head], already_out(rem, post.slug), state)
        for h in heads:                                             # an annotated tag has a message of its own
            if h not in ("--branches", "--all"):
                post.diffs.append(["for-each-ref", "--format=%00tag %(refname:short)%0a%(contents)%00",
                                   "refs/tags" if h == "--tags" else f"refs/tags/{h.replace('refs/tags/', '')}"])
    state.found.append(post)


# gh and curl -------------------------------------------------------------------------------------

GH_WRITES = {
    "pr": {"create", "edit", "comment", "review", "merge", "close", "reopen", "new"},
    "issue": {"create", "edit", "comment", "close", "reopen", "new"},
    "release": {"create", "edit", "new", "upload"},
    "gist": {"create", "edit", "new"},
    "repo": {"create", "edit", "new", "rename"},
    "label": {"create", "edit"},
    "discussion": {"create", "comment", "edit"},
}
GH_TEXT = {"-t", "--title", "-b", "--body", "-n", "--notes", "-c", "--comment", "-d", "--description", "--desc",
           "--subject", "--homepage", "--add-topic"}
GH_FILE = {"-F", "--body-file", "--notes-file"}
GH_OTHER = {"-R", "--repo", "-H", "--head", "-B", "--base", "-l", "--label", "-a", "--assignee", "-r", "--reviewer",
            "-m", "--milestone", "-p", "--project", "-T", "--template", "--target", "--match-head-commit",
            "--add-label", "--remove-label", "--reason", "-A", "--author-email", "-f", "--filename", "--tag",
            "--add-reviewer", "--discussion-category", "--notes-start-tag"}
TEXT_KEYS = re.compile(r"(?:^|[.\[_])(body|title|message|description|name|content|subject|summary|text)\]?$")


def gh_command(cmd, args, local, state):
    first = []                                                      # `gh pr -R owner/name comment …`
    for _ in range(2):
        at = next((i for i, a in enumerate(args[:3]) if a.text in ("-R", "--repo")), None)
        if at is not None and at < 2:
            first, args = args[at:at + 2], args[:at] + args[at + 2:]
    args = args[:2] + first + args[2:]
    if len(args) < 2:
        return
    group, verb = args[0].text, args[1].text
    env_repo = local.get("GH_REPO", state.vars.get("GH_REPO", os.environ.get("GH_REPO")))
    env_repo = env_repo if isinstance(env_repo, str) else None
    if group == "api":
        gh_api(cmd, args[1:], env_repo, state)
        return
    if verb not in GH_WRITES.get(group, ()):
        return
    takes = GH_TEXT | GH_FILE | GH_OTHER
    if group == "pr" and verb in ("review", "merge"):               # here -c, -d, -r and -m take no value
        takes = takes - {"-c", "-d", "-r", "-m", "-a", "--comment"}
    elif group == "pr" and verb in ("create", "new"):
        takes = takes - {"-d", "-f"}
    elif group in ("release", "gist") and verb != "edit":
        takes = takes - {"-p", "-d"} if group == "release" else takes - {"-p"}
    elif group == "repo":
        takes = takes | {"-s", "--source", "--remote", "-h", "-g", "--gitignore", "--license", "--team", "--visibility"}
    flags, rest = options(args[2:], takes)
    slug, texts = env_repo, []
    for flag, w in flags:
        if flag in ("-R", "--repo") and w:
            slug = "?" if w.unknown else slug_of(w.text) or slug
        elif (flag in GH_FILE or group == "gist" and flag in ("-a", "--add")) and w:
            texts.append(("the text", file_or_stdin(w, cmd, state)))
        elif group == "pr" and flag in ("-T", "--template") and w:
            texts.append(("the template", template(w, state)))
        elif w:
            needed = flag in GH_TEXT
            texts.append(("the title" if flag in ("-t", "--title", "--subject") else "the text" if needed else flag, w))
    if group == "gist" and verb != "edit" and not rest:
        texts.append(("the text", stdin_of(cmd, state)))
    if group in ("release", "gist") and (group == "release" or verb == "edit") and rest:
        texts.append(("the release" if group == "release" else "the gist", rest.pop(0)))    # the tag, or which gist
    if group == "repo" and verb in ("create", "new"):
        new_repo({f: w for f, w in flags}, rest, state)
        return
    for w in rest:
        m = re.match(r"https://github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues|discussions)/\d+", w.text)
        if m:
            slug = m.group(1)
        elif group == "gist":
            texts.append((w.text, file_or_stdin(w, cmd, state)))
        elif group == "release":
            texts += asset(w, state)
        elif group == "repo" and verb == "rename":
            texts.append(("the name", w))
        elif group == "repo":
            slug = slug_of(w.text) or slug
        elif group == "label":
            texts.append(("the label", w))
    if group == "gist":
        slug = "gist"
    post = Post(f"gh {group} {verb}", slug or default_slug(state.cwd), state.cwd)
    for where, got in texts:
        if isinstance(got, Word):
            post.add_word(where, got, needed=where in ("the title", "the text"))
        else:
            post.add(where, got)
    if group == "pr" and verb in ("create", "new"):
        pr_commits(post, flags, state)
    if group == "repo" and any(f == "--visibility" and w and w.text.lower() != "private" and w.text.lower() != "internal"
                               for f, w in flags):
        post.opens = True
    state.found.append(post)


ARCHIVES = re.compile(r"\.(?:zip|t?gz|tgz|bz2|xz|zst|7z|whl|jar|deb|rpm|dmg|pkg|msi|exe|ipa|apk|aab|vsix|png|jpe?g|gif|pdf|sig|asc|mp4)$", re.I)


def asset(w, state):
    """The name of each release file, and what is in it when it is text."""
    path = w.text.split("#", 1)[0]
    if w.unknown:
        return [("the release file", None)]
    full = os.path.normpath(os.path.join(state.cwd or "/", os.path.expanduser(path)))
    out = []
    for f in (sorted(glob.glob(full)) if re.search(r"[*?\[]", full) else [full]) or [full]:
        name = os.path.basename(f) if f != full else path
        out.append(("the release file's name", name + (" " + w.text.split("#", 1)[1] if "#" in w.text else "")))
        if f in state.files or not os.path.exists(f):
            if not ARCHIVES.search(name):
                got = state.files.get(f)
                out.append((name, got if isinstance(got, str) else None))
        elif not is_binary(f):
            out.append((name, None if state.run["changed"] else read_file(f)))
    return out


def new_repo(given, rest, state):
    """`gh repo create x --public --source . --push` publishes everything the folder holds."""
    if "--public" not in given:
        return
    source = given.get("-s", given.get("--source"))
    cwd = state.cwd
    if source is not None:
        cwd = None if source.unknown or not cwd else os.path.normpath(os.path.join(cwd, os.path.expanduser(source.text)))
    post = Post("gh repo create", NEW_REPO, cwd)
    for w in rest:
        post.add_word("the name", w)
    if not rest and cwd:                                            # then it is named after the folder
        post.add("the name", os.path.basename(cwd))
    for f in ("-d", "--description", "-h", "--homepage"):
        post.add_word("the description", given.get(f))
    if "--push" in given and cwd:                                   # a bare repository goes with all its refs, notes included
        bare = (git(cwd, "rev-parse", "--is-bare-repository") or "").strip() == "true"
        commits_leave(post, state)
        post.unpushed(["--all"] if bare else [state.head], already_out(remotes(cwd), None), state)
    elif "--push" in given:
        post.notes.append("couldn't tell which folder this runs in, so its commits were not checked")
    state.found.append(post)


def template(w, state):
    """`gh pr create --template` takes a path, or the name of a file in one of GitHub's folders for templates."""
    top = (git(state.cwd, "rev-parse", "--show-toplevel") or "").strip() if state.cwd else ""
    folders = [""] + [os.path.join(top, d, "PULL_REQUEST_TEMPLATE") for d in (".github", "", "docs")] * bool(top)
    return next((t for t in (file_text(w, state, cwd=f or state.cwd) for f in folders) if t is not None), None)


def pr_commits(post, flags, state):
    """`gh pr create` can push the branch itself, and --fill takes the title and text from its commits."""
    given = {f: w.text for f, w in flags if w}
    filled = {f for f, _ in flags} & {"-f", "--fill", "--fill-first", "--fill-verbose"}
    cwd, rem = state.cwd, remotes(state.cwd) if state.cwd else {}
    elsewhere = ("-R" in given or "--repo" in given) and post.slug not in {slug_of(url) for url in rem.values()}
    if not cwd:
        if filled:
            post.unread.append("the text taken from the commits")
        return
    head = given.get("-H", given.get("--head", "")).split(":")[-1]
    if not head and not elsewhere:
        post.add("the branch name", (state.branch or git(cwd, "symbolic-ref", "--short", "HEAD") or "").strip())
        commits_leave(post, state)
        post.unpushed([state.head], already_out(rem, post.slug), state)
    if filled:
        base = given.get("-B", given.get("--base"))
        base = next((f"{r}/{b}" for r in rem for b in ([base] if base else ["HEAD", "main", "master"])
                     if resolves(cwd, f"{r}/{b}")), None)
        if base and (not head or resolves(cwd, head)):
            post.diffs.append(["log", "--format=%x00commit %h%n%B%x00", head or state.head, "--not", base])
        else:
            post.unread.append("the text taken from the commits")


def json_strings(value, key=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from json_strings(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from json_strings(v, key)
    elif isinstance(value, str):
        if key == "content" and len(value) > 20 and re.fullmatch(r"[\w+/=\s]+", value):
            try:                                                    # file contents go to the API as base64
                value = base64.b64decode(value, validate=False).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, ValueError):
                pass
        yield key, value


def add_payload(post, text):
    """Request body: read JSON properly, so an escaped newline doesn't glue two words together."""
    try:
        given = json.loads(text)
        for key, value in json_strings(given):
            post.add(f"'{key}'" if key else "the request", value)
        post.settings.update(given if isinstance(given, dict) else {})
    except (TypeError, ValueError):
        post.add("the request", text)


def seen_by(settings):
    """Who a repository's settings let in: 'public', 'private', or '' when they don't say."""
    who, closed = str(settings.get("visibility") or "").lower(), str(settings.get("private", "")).lower()
    return "public" if who == "public" or closed == "false" else "private" if who or closed else ""


def repo_settings(post, path):
    """A request that changes a repository itself, or makes a new one. False: a new one that stays private."""
    path = re.sub(r"^https?://api\.github\.com", "", path).strip("/")
    if re.fullmatch(r"repos/[^/?]+/[^/?]+", path):
        post.opens = seen_by(post.settings) == "public"
    return post.slug != NEW_REPO or seen_by(post.settings) != "private"


def api_slug(endpoint, env_repo, state):
    path = re.sub(r"^https?://api\.github\.com", "", endpoint).lstrip("/")
    if re.fullmatch(r"(?:user|orgs/[^/?]+)/repos/?", path):
        return NEW_REPO
    m = re.match(r"repos/([^/?]+)/([^/?]+)", path)
    if m and "{" not in m.group(0) and ":" not in m.group(0):
        return f"{m.group(1)}/{m.group(2)}"
    if m or path.startswith("graphql"):
        return env_repo or default_slug(state.cwd)
    return "gist" if path.startswith("gists") else None


NODE = "... on {} {{ repository {{ nameWithOwner }} }}"
NODE_QUERY = "query($id: ID!) { node(id: $id) { ... on Repository { nameWithOwner } " + " ".join(NODE.format(k) for k in (
    "PullRequest", "Issue", "IssueComment", "PullRequestReview", "PullRequestReviewComment", "PullRequestReviewThread",
    "Discussion", "Release")) + " } }"


NODE_ID = re.compile(r"\b(?:R|PR|I|IC|PRR|PRRC|PRRT|D|RE)_[\w-]{8,}")
MAX_IDS = 20


def node_slug(node):
    """The repository that a GraphQL id belongs to. It needn't be the one in this folder."""
    key = "id:" + node
    known = cache_read().get(key)
    if known:
        return known[0]
    got = (run(["gh", "api", "graphql", "-f", "query=" + NODE_QUERY, "-f", "id=" + node,
                "--jq", ".data.node | .nameWithOwner // .repository.nameWithOwner // empty"], timeout=8) or "").strip()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", got):
        return None
    cache_write({key: got})
    return got


THREAD = re.compile(r"PRRT_([A-Za-z0-9_-]{8,40})")
THREAD_FIELD = r"(?:pull_?request_?)?(?:review_?)?thread_?id"
# In a GraphQL request: quoted text and comments, which are skipped whole, and an id written after a thread field.
GRAPHQL = re.compile(r'("""(?:\\"""|.)*?(?:"""|$)|"(?:\\.|[^"\\\r\n])*"?|#[^\r\n]*)|\b(' + THREAD_FIELD +
                     r')\s*:\s*"([^"\\\n]*)"', re.I | re.S)
PACKED = rb"(?:[\x00-\x7f]|\xcc.|\xcd..|\xce.{4}|\xcf.{8})"


def is_thread(text):
    """True for GitHub's own ids of review threads, one or more. Each is a zero and two numbers, packed as base64."""
    for word in text.split():
        m = THREAD.fullmatch(word)
        try:
            raw = base64.urlsafe_b64decode(m.group(1) + "=" * (-len(m.group(1)) % 4)) if m else b""
        except binascii.Error:
            return False
        if not re.fullmatch(rb"\x93\x00" + PACKED * 2, raw, re.S):
            return False
    return bool(text.strip())


def readings(text):
    """A text with its escapes, such as \\n, worked out: every reading of it. None when there are too many."""
    def once(m):
        code = m.group(1) or m.group(2)
        return chr(min(int(code, 16), 0x10FFFF)) if code else {c: " " for c in "nrtbf"}.get(m.group(3), m.group(3))
    out = []
    while "\\" in text.rstrip("\\"):
        if len(out) == 6:
            return None
        text = re.sub(r"\\(?:u\{([0-9a-fA-F]{1,8})\}|u([0-9a-fA-F]{4})|(.))", once, text, flags=re.S)
        out.append(text)
    return out


def drop_targets(post):
    """Leave out review thread ids that only say which thread a request is about: a reply can't be sent without one.
    In a body, a title or any other text they stay, and count as a finding. Returns the ids it left out."""
    queries = [text for where, text in post.texts if where == "'query'"]
    if len(queries) > 1 or any(readings(text) is None for _, text in post.texts):
        return ""
    kinds = {}      # GraphQL's type of each variable: GitHub takes an ID only where an id belongs, never as text
    for name, kind in re.findall(r"\$(\w+)\s*:\s*([\w\[\]!]+)", GRAPHQL.sub(" ", "".join(queries))):
        kinds.setdefault(name, set()).add(kind.rstrip("!"))
    kept, targets = [], []

    def names_thread(key):
        if key in kinds:
            return kinds[key] == {"ID"}
        used = re.search(r"\$\W*" + re.escape(key) + r"\b", " ".join(queries))   # a variable whose type wasn't found
        return bool(re.fullmatch(THREAD_FIELD, key, re.I)) and not used

    def inline(m):
        if not m.group(2) or not is_thread(m.group(3)):
            return m.group(0)
        targets.append(m.group(3))
        return m.group(2) + ": 0"

    for where, text in post.texts:
        key = re.split(r"[\[\].]+", where.strip("'[]"))[-1]
        if where == "'query'":
            text = GRAPHQL.sub(inline, text) if re.match(r"\s*mutation\b", text) else text
        elif is_thread(text) and not TEXT_KEYS.search(key) and names_thread(key):
            targets.append(text)
            continue
        kept.append((where, text))
    post.texts = kept
    return " ".join(targets)


def graphql_post(post, exact=False):
    """Settle where a GraphQL request goes. One request can write to several repositories, so it only counts as private
    when this folder's repository and every one it names are. exact: its texts are all known, so thread ids can be left out."""
    said = " ".join(text for _, text in post.texts)
    names = [text for where, text in post.texts if where.strip("'[]").endswith("repositoryNameWithOwner")]
    names += re.findall(r'\brepositoryNameWithOwner\s*:\s*"([\w.-]+/[\w.-]+)"', said)
    ids = list(dict.fromkeys(NODE_ID.findall((drop_targets(post) if exact else "") + " " + said)))
    post.texts += [(where, reading) for where, text in post.texts for reading in readings(text) or ()]
    with ThreadPoolExecutor(5) as pool:
        found = [slug for slug in pool.map(node_slug, ids[:MAX_IDS]) if slug]
    slugs = [*found, *(n for n in names if re.fullmatch(r"[\w.-]+/[\w.-]+", n)), post.slug]
    if len(ids) > MAX_IDS:
        slugs.append("?")
    if re.search(r"\bG(?:C|IC)?_[\w-]{8,}", said):                  # a gist: anyone with its link can read it
        slugs.append("gist")
    order = ["public", "unknown", "private"]
    post.slug = min(slugs, key=lambda slug: order.index("unknown" if slug in (None, "?") else visibility(slug)))


def gh_api(cmd, args, env_repo, state):
    fields = {"-f", "--raw-field", "-F", "--field"}
    flags, rest = options(args, fields | {"-X", "--method", "--input", "-H", "--header", "-q", "--jq", "-t",
                                          "--template", "-p", "--preview", "--cache", "--hostname"})
    method = next((w.text.upper() for f, w in flags if f in ("-X", "--method") and w), None)
    sends = any(f in fields or f == "--input" for f, _ in flags)
    if not rest or (method or ("POST" if sends else "GET")) in ("GET", "DELETE"):
        return
    endpoint = rest[0]
    slug = api_slug(endpoint.text, env_repo, state)
    if endpoint.unknown and endpoint.text.count("/") < 3:
        slug = "?"
    if not slug:
        return
    post = Post("gh api " + (method or "POST"), slug, state.cwd)
    for flag, w in flags:
        if flag == "--input" and w:
            text = file_or_stdin(w, cmd, state)
            add_payload(post, text) if text is not None else post.add("the request", None)
        elif flag in fields and w:
            key, _, value = w.text.partition("=")
            post.settings[key] = value
            needed = bool(TEXT_KEYS.search(key))
            if flag in ("-F", "--field") and value.startswith("@"):
                source = Word()
                source.text, source.unknown = value[1:], w.unknown
                post.add(f"'{key}'", file_or_stdin(source, cmd, state), needed)
                continue
            for _, text in json_strings({key.split("[")[0]: value}):
                post.add(f"'{key}'", text)
            if w.unknown and needed:
                post.unread.append(f"'{key}'")
    if endpoint.text.lstrip("/").startswith("graphql"):
        if not any("mutation" in t for _, t in post.texts):
            return
        graphql_post(post)
    if repo_settings(post, endpoint.text):
        state.found.append(post)


def curl_command(cmd, args, state):
    data = {"-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--json"}
    # Forms and uploads have many spellings and GitHub's API takes JSON, so they count as not read.
    other = {"-F", "--form", "--form-string", "--data-urlencode", "-T", "--upload-file", "-K", "--config"}
    flags, rest = options(args, data | other | {"-X", "--request", "-H", "--header", "-o", "--output", "-u", "--user", "--url",
                                        "-w", "--write-out", "-A", "-e", "-m", "--max-time"})
    urls = [w.text for w in rest] + [w.text for f, w in flags if f == "--url" and w]
    url = next((u for u in urls if "api.github.com" in u), None)
    slug = api_slug(url, None, state) if url else None
    if not slug or not any(f in data | other for f, _ in flags):
        return
    post = Post("curl", slug, state.cwd)
    for flag, w in flags:
        if flag in data and w:
            if w.text.startswith("@") and flag != "--data-raw":
                source = Word()
                source.text, source.unknown = w.text[1:], w.unknown
                text = file_or_stdin(source, cmd, state)
                add_payload(post, text) if text is not None else post.add("the request", None)
            else:
                add_payload(post, w.text)
                if w.unknown:
                    post.unread.append("the request")
        elif flag in other:
            post.unread.append(f"the request ({flag})")
    if re.search(r"api\.github\.com/graphql\b", url):
        graphql_post(post)
    if repo_settings(post, url):
        state.found.append(post)


# connector tools ---------------------------------------------------------------------------------

READ_ONLY = re.compile(r"(?:^|_)(?:get|list|search|read|view|fetch|find|download|query|browse|status|check)(?:_|$)")


def tool_posts(tool, given, cwd):
    """A connector call: one that carries a shell command, or one that writes to a GitHub repository."""
    for key in ("command", "cmd", "script"):
        if isinstance(given.get(key), str):
            state = State(given.get("cwd") if os.path.isdir(str(given.get("cwd"))) else cwd)
            Reader(given[key], state).read()
            return state.found
    action = tool.rsplit("__", 1)[-1]
    if READ_ONLY.search(action):
        return []
    owner, repo = given.get("owner"), given.get("repo") or given.get("repository") or given.get("repo_full_name")
    if isinstance(repo, str) and (owner or "/" in repo):
        slug = repo if "/" in repo else f"{owner}/{repo}"
    elif re.search(r"git_?(?:commit|push|tag)|commit_|github", tool, re.I):
        slug = default_slug(cwd)
    else:
        return []
    post = Post(action, slug, cwd)
    for key, value in json_strings(given):
        if key not in ("owner", "repo", "repository", "repo_full_name", "sha", "cwd", "repo_path", "directory"):
            post.add(f"'{key}'", value)
    exact = not any(re.search("file|path", key, re.I) for key, _ in json_strings(given))       # else a text isn't in the call
    if isinstance(repo, str):
        if exact:
            drop_targets(post)
        post.texts += [(where, reading) for where, text in post.texts for reading in readings(text) or ()]
    else:                                                           # only the id says where this goes
        graphql_post(post, exact)
    if "repositor" in action.lower() and re.search("github", tool, re.I):
        if not isinstance(repo, str) and "create" in action.lower():
            post.slug = NEW_REPO
        post.settings = given
        return [post] if repo_settings(post, "" if post.slug == NEW_REPO else f"repos/{slug}") else []
    return [post]


# exact commands ----------------------------------------------------------------------------------

# What reads the same in every shell: words of plain characters and quotes with nothing in them to work out, and, for a loop,
# a variable of one letter. Anything else, and the command isn't exact.
PART = r"""(?P<one>'[^']*')|"(?P<name>\w+=|)\$(?P<v>[a-z])"|(?P<two>"[^"$`\\!]*")|\$(?P<w>[a-z])\b|(?P<bare>[\w./@:=-])"""
WORD = "(?!=)(?:" + re.sub(r"\?P<\w+>", "", PART) + ")+"
EXACT = re.compile(r"(?P<gap>[ \t]+(?:\\\n[ \t]*)*|\\\n[ \t]+)|(?P<end>&&|[;\n|])[ \t\n]*|(?P<word>(?:[12]?>[ ]?/dev/null|2>&1|" + WORD
                   + r"))(?=[ \t\n;&|]|\\\n[ \t]|$)")
VARIABLE = "\0"      # stands before the letter of a variable, where quotes are taken off
HOW = ("a reply to a review thread has to be the whole command, in this form: gh api graphql -f query='mutation…' -f t=PRRT_… -F b=@reply.md. "
       "Write the reply to that file in a command before it, in this folder or by its full path and with a plain name, or give it in quotes: -f b='…'")


def exact_steps(command):
    """[(what came before it, [words])] for each step, or None when the command holds anything else."""
    steps, at, text = [("", [])], 0, command.strip(" \t\n")
    while at < len(text):
        m = EXACT.match(text, at)
        if not m:
            return None
        at = m.end()
        if m.group("end"):
            steps.append((m.group("end").strip(), []))
        elif m.group("word"):
            word = m.group("word")
            if re.match(r"[12]?>", word):
                continue
            steps[-1][1].append("".join(
                VARIABLE + q["w"] if q["w"] else q["name"] + VARIABLE + q["v"] if q["v"] else q["bare"] or (q["one"] or q["two"])[1:-1]
                for q in re.finditer(PART, word)))
    return [step for step in steps if step[1]]


def exact_posts(command, cwd):
    """The posts of a command that only replies to review threads or resolves them, or None when it isn't one of these:
         gh api graphql, with -f name=text, -F name=@file, --jq or --silent
         for t in PRRT_… PRRT_…; do …; done around it, with -f name=$t
    several in a row, with echo or sleep beside them, or `| head`, `| tail` or `| jq` after them."""
    steps, posts, loop, ids = exact_steps(command), [], "", ""
    if steps and steps[0][1][0] == "for":
        words = steps[0][1]
        if len(steps) < 3 or len(words) < 4 or not re.fullmatch("[a-z]", words[1]) or words[2] != "in" or not is_thread(" ".join(words[3:])):
            return None
        if steps[1][1][0] != "do" or steps[-1][1] != ["done"]:
            return None
        loop, ids, steps = VARIABLE + words[1], " ".join(words[3:]), [("", steps[1][1][1:] or ["echo"]), *steps[2:-1]]
    for before, words in steps or [("", [""])]:
        if before == "|":
            if not re.fullmatch(r"(?:head|tail)(?: -n)?(?: -?\d+)?|jq(?: -[rc]+)* [^-].*", " ".join(words), re.S):
                return None
        elif words[0] == "echo" or words[0] == "sleep" and len(words) == 2:
            continue
        elif words[:3] == ["gh", "api", "graphql"]:
            post = Post("gh api POST", api_slug("graphql", None, State(cwd)) or "?", cwd)
            rest = words[3:]
            while rest:
                flag, value = rest.pop(0), ""
                if flag == "--silent":
                    continue
                if flag not in ("-f", "--raw-field", "-F", "--field", "-q", "--jq") or not rest:
                    return None
                name, _, value = rest.pop(0).partition("=")
                if flag in ("-q", "--jq"):
                    continue
                if loop and value == loop:
                    value = ids
                elif flag in ("-F", "--field"):
                    value = exact_file(value[1:], cwd) if value[:1] == "@" else value if is_thread(value) else None
                if value is None or VARIABLE in value or not re.fullmatch(r"[A-Za-z_]\w*", name):
                    return None
                post.add(f"'{name}'", value)
            if any("mutation" in text for _, text in post.texts):   # else it only reads
                graphql_post(post, exact=True)
                posts.append(post)
        else:
            return None
    return posts


def exact_file(path, cwd):
    """The text of a file that gh will find where this check does, or None."""
    full = os.path.join(cwd, path)
    folder = os.path.realpath(os.path.dirname(full)).lower() + "/"
    if not re.fullmatch(r"[\w/][\w./-]*", path) or ".." in path or folder.startswith(("/dev/", "/proc/")) or os.path.islink(full):
        return None
    try:
        with open(full, encoding="utf-8") as f:
            text = f.read(MAX_FILE + 1)
    except (OSError, ValueError):
        return None
    return None if "\0" in text or len(text) > MAX_FILE else text


# ── deciding ────────────────────────────────────────────────────────────────────────────────────

def added_lines(cwd, args):
    """Run a git command from a Post: ([(where, text)], [(text of added lines, line positions)])."""
    out = git(cwd, *args, timeout=60, whole=True)
    if args[0] == "ls-files":
        files = [f for f in (out or "").split("\0") if f]
        texts = [(f, read_file(os.path.join(cwd, f))) for f in files if not is_binary(os.path.join(cwd, f))]
        big = next((f for f, text in texts if text is None), None)
        if big:
            raise Unread(f"{big} is over {MAX_FILE // 1_000_000} MB")
        return texts + [("a file's name", "\n".join(files))] * bool(files), []
    messages, lines, spots, size, name, number, plus = [], [], [], 0, "", 0, "+"
    renamed = None
    for k, chunk in enumerate((out or "").split("\0")):
        if k % 2:                                                   # between two NULs: a message
            head, _, body = chunk.partition("\n")
            messages.append((f"the message of {head}", body))
            continue
        for line in chunk.split("\n"):
            if line.startswith("diff "):
                plus, renamed = "+", re.search(r" b/(.*)$", line)
            elif line.startswith(("rename to ", "copy to ", "new file mode ")):
                name = renamed.group(1) if renamed else line        # a file that only moved, or an empty or binary one
                spots.append((size, "a file's name"))
                lines.append(name)
                size += len(name) + 1
            elif line.startswith("+++ "):
                name = line[6:] if line.startswith("+++ b/") else line[4:]
                spots.append((size, name))
                lines.append(name)
                size += len(name) + 1
            elif line.startswith("@@"):
                m = re.search(r"\+(\d+)", line)
                number = int(m.group(1)) if m else 0
                plus = "+" * max(1, len(line) - len(line.lstrip("@")) - 1)          # a merge has one mark per parent
            elif line.startswith(plus):
                spots.append((size, f"{name}:{number}"))
                lines.append(line[len(plus):])
                size += len(lines[-1]) + 1
                number += 1
            elif len(plus) > 1 and "-" not in line[:len(plus)]:
                number += 1                                         # in a merge: a line that one parent already had
    return messages, [("\n".join(lines), spots)] if lines else []


def judge(posts):
    """(blocking lines, warning lines)"""
    stop, warn = [], []
    for post in posts:
        seen = "unknown" if post.slug in (None, "?") else visibility(post.slug)
        if post.slug is None and not post.leaves:
            if post.cwd:
                continue                                            # a commit in a folder with no GitHub remote
            post.notes.append("couldn't tell which folder this runs in, so only the message was checked")
        public = seen == "public" or (seen == "unknown" and post.leaves)
        if post.opens:
            stop.append(f"{post.action}: it makes {post.slug or 'the repository'} public, with its whole history, and this check "
                        "only reads new text. Ask the user first, and leave this step to them")
        terms = load_terms(post.cwd) if seen != "private" else Terms()
        found = [f for where, text in post.texts for f in scan(text, terms, where)]
        if seen != "private" and post.cwd:
            for name, text in post.files:
                found += scan(text, terms, name)
            for args in post.diffs:
                try:
                    messages, diffs = added_lines(post.cwd, args)
                except Unread as e:
                    line = (f"{post.action} ({post.slug or 'unknown repository'}): the change can't be checked ({e}). "
                            "If it is too big, split it into smaller commits or pushes. Otherwise ask the user to look")
                    (stop if public else warn).append(line)
                    continue
                for where, text in messages:
                    found += scan(text, terms, where)
                for text, spots in diffs:
                    found += scan(text, terms, spots)
        place = {"public": f"{post.slug} is public", "private": f"{post.slug} is private",
                 "unknown": f"couldn't tell whether {post.slug or 'the repository'} is public"}[seen]
        for f in found:
            hard = public and not (post.loose and f.kind == PATH)
            (stop if hard else warn).append(f"{post.action} ({place}): {f}")
        if public and not terms.knows_repos:
            post.notes.append("GitHub can't list your private repositories here, so check for their names yourself")
        if post.unseen and seen != "private":
            (stop if public and not post.nested else warn).append(
                f"{post.action} ({place}): it would send a commit that this same command makes from files that can't be read "
                f"yet. Run the {post.action} on its own, after the commit")
        warn += [f"{post.action} ({place}): {note}" for note in post.notes if seen != "private"]
        if seen != "private":
            for where in dict.fromkeys(post.unread):
                line = (f"{post.action} ({place}): {where} can't be read before it runs. Write the finished text to a "
                        f"file in one command, then pass that file in the next one. Files over {MAX_FILE // 1_000_000} MB "
                        "can't be checked")
                (stop if public and not post.nested else warn).append(line)
    return list(dict.fromkeys(stop)), list(dict.fromkeys(warn))


def answer(**fields):
    print(json.dumps({"hookSpecificOutput": dict({"hookEventName": "PreToolUse"}, **fields)}))


def show(lines, most=12):
    more = [f"- and {len(lines) - most} more"] if len(lines) > most else []
    return "\n".join([f"- {line}" for line in lines[:most]] + more)


def main():
    data = json.load(sys.stdin)
    tool, given, cwd = data.get("tool_name") or "", data.get("tool_input") or {}, data.get("cwd") or os.getcwd()
    command = given.get("command") if isinstance(given.get("command"), str) else ""
    connector = tool.startswith("mcp__")
    if not (command or connector):
        return
    try:
        if connector:
            posts = tool_posts(tool, given, cwd)
        else:
            posts = exact_posts(command, cwd) if "PRRT_" in command else None
            if posts is None:
                state = State(cwd)
                Reader(command, state).read()
                posts = state.found
        stop, warn = judge(posts)
        if "graphql" in command and any("PRRT_" in line for line in stop + warn):
            (stop or warn).append(HOW)
    except Exception as e:  # noqa: BLE001 - never wave text through to a public repository on a crash
        if not (PUBLISHES.search(command) or "github" in tool.lower()):
            return
        slug = default_slug(cwd)
        line = f"the check itself failed ({type(e).__name__}: {e}), so this text was not checked"
        stop, warn = ([line], []) if slug and visibility(slug) == "public" else ([], [line])
    if stop:
        answer(permissionDecision="deny", permissionDecisionReason=(
            "[public-text] Stopped: anyone could read this once it is out.\n" + show(stop) +
            "\nRewrite it without those details and try again. For something in an unpushed commit, amend that commit: "
            "a later commit doesn't remove it from the history. If a match is wrong, ask the user before adding it to "
            ".public-text-allow in that repository. Don't look for another way to send it."))
    elif warn:
        answer(additionalContext="[public-text] Not stopped, but check this before going on:\n" + show(warn))


def scan_files(paths):
    """public-text-guard.py --scan FILE…: the same check on files, by hand or from a script. Exit 1 on a match."""
    hits = []
    for path in paths:
        text = sys.stdin.read() if path == "-" else read_file(path)
        if text is None:
            sys.exit(f"can't read {path}")
        hits += scan(text, load_terms(os.getcwd()), path)
    print("\n".join(map(str, hits)) or "nothing private found")
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    scan_files(sys.argv[2:]) if sys.argv[1:2] == ["--scan"] else main()
