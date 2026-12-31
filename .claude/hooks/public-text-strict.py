#!/usr/bin/env python3
"""PreToolUse hook: stop private details before they reach a public GitHub repository.

Runs when Claude commits, pushes, tags, or writes a pull request, issue, comment, release or gist.
  public repository  -> the call is blocked, and Claude is told what to change
  private repository -> the call goes ahead, and Claude gets a warning (links, paths and keys in the text only:
                        private names are normal there, and warning on them would fire on almost every PR)
  can't tell which   -> treated as public. That includes a command that changes where it posts before it posts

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
`public-text-strict.py --scan FILE…` runs the same check on files. public-text.py runs it together with public-text-guard.py.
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
import shlex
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
        alts = [flex(w) + r"(?![^\W_])" for w in sorted(set(whole), key=len, reverse=True)]
        for p in sorted(set(prefixes), key=len, reverse=True):
            alts.append(re.escape(p[:-1]) + r"#\d+" if p.endswith("#") else re.escape(p) + r"(?![\w-]|\.\w)")
        return re.compile(r"(?<![^\W_])(?:" + "|".join(alts) + ")", re.I) if alts else None

    def allows(self, match):
        """An allowed path also covers what is inside that folder, never a longer name beside it."""
        m = match.lower().rstrip("/.")
        return any(m == a.rstrip("/") or ("/" in a and m.startswith(a.rstrip("/") + "/")) for a in self.allowed)


def scan(text, terms, where):
    out, seen, taken = [], set(), bytearray(len(text))
    for kind, rx in PATTERNS + terms.rules:
        for m in rx.finditer(text) if rx else ():
            hit = m.group(0).rstrip(".,;:)")
            if any(taken[m.start():m.start() + 1]) or terms.allows(hit):
                continue
            taken[m.start():m.end()] = b"\1" * len(m.group(0))       # a name inside a flagged path is one finding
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


STARTED, MAX_ASKING = time.monotonic(), 240     # seconds; then what isn't known yet stays unknown
NO_ANSWER = {}      # asked in this run already, and GitHub didn't say


def visibility(slug):
    """'public', 'private' or 'unknown'. Remembered briefly, because a private one can be made public."""
    if slug in ("gist", NEW_REPO):
        return "public"
    key = "repo:" + slug.lower()
    old, at = cache_read().get(key, (None, 0))
    if old and time.time() - at < TTL.get(old, 0):
        return old
    if key not in NO_ANSWER and time.monotonic() - STARTED > MAX_ASKING:
        NO_ANSWER[key] = "public" if old == "public" else "unknown"
    if key in NO_ANSWER:
        return NO_ANSWER[key]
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
    NO_ANSWER[key] = "public" if old == "public" else "unknown"     # "private" has to be fresh
    return NO_ANSWER[key]


def most_public(slugs):
    """Of all the places something may go to, the one that most people can read. "?" or None: it can't be told."""
    order = ["public", "unknown", "private"]
    return min(dict.fromkeys(slugs) or ["?"], key=lambda slug: order.index("unknown" if slug in (None, "?") else visibility(slug)))


def seen_most(slugs):
    slug = most_public(list(slugs))
    return "unknown" if slug in (None, "?") else visibility(slug)


SLUG = re.compile(r"(?:github\.com[:/]|^(?:ssh://)?git@github[\w-]*[:/]|^)([\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def slug_of(url):
    m = SLUG.search(url or "")
    return m.group(1) if m else None


def git(cwd, *args, **kw):
    return run(["git", "-C", cwd, *args], **kw)


@functools.lru_cache(maxsize=None)
def top_of(cwd):
    return os.path.realpath((git(cwd, "rev-parse", "--show-toplevel") or "").strip() or cwd) if cwd else None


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


@functools.lru_cache(maxsize=None)
def addresses(cwd, name=None):
    """Every address that the remotes of a folder fetch from or push to, or those of one remote. Not folders on this computer."""
    lines = [line.split() for line in (git(cwd, "remote", "-v") or "").splitlines()] if cwd else []
    return list(dict.fromkeys(slug_of(p[1]) for p in lines if len(p) > 1 and name in (None, p[0]) and not local_folder(p[1])))


def local_folder(url):
    return "github.com" not in url and url.startswith(("/", ".", "~", "file:"))


def home(state, cwd=None):
    """The repository that gh uses in this folder. When this command changed the remotes, any of them can be it."""
    cwd = cwd or state.cwd
    usual, moves = default_slug(cwd), state.run["moves"]
    return most_public([usual, *addresses(cwd), *(slug for _, slug in moves if slug)]) if moves else usual


@functools.lru_cache(maxsize=None)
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
        self.maybe = False                              # after `||`: it may not run


class State:
    """What the command has done so far: variables, files written, folder, files staged."""

    def __init__(self, cwd, variables=None, level=0):
        self.cwd, self.vars, self.files = cwd, dict(variables or {}), {}
        self.home = cwd         # where the command starts
        self.likely = []        # the other folders that the last cd can have led to
        self.root = None        # in a script that git tracks: the folder it was started in
        self.moved = []         # and the addresses that it changed there
        self.level, self.stack, self.staged, self.found = level, [], [], []
        self.pushed, self.before = [], None             # for popd and `cd -`
        self.exported, self.trees = set(), {}           # variables that programs see; worktrees made in this command
        self.open = 0                                   # how many `if`, loops and { it is in: what is there may not run
        self.branch = None      # a branch made or picked in this command
        self.branch_in = None   # and the folder that was in
        self.refs = {}          # branches and tags made in this command, and what each one starts from
        self.kinds = {}         # and whether each is a branch or a tag
        self.head = "HEAD"      # what this command has checked out by now
        # Shared with scripts it runs. changed: a command that may have changed files in ways that can't be read.
        # unseen: a commit was made after that, so a push in the same command would send something unchecked.
        # moves: remotes whose address was changed, as (remote or "*" for any, new repository or None for no new one).
        # picked: a setting that chooses between the remotes was changed. named: every repository the command mentions.
        # said: the command, and the scripts in it that were read.
        self.run = {"named": [], "said": [], "changed": False, "unseen": False, "moves": [], "picked": False}


UNKNOWN = object()
OPERATORS = ";&|()\n"
SHELLS = {"bash", "sh", "zsh", "dash", "source", "."}
SILENT = re.compile(r"cd [^-\s]\S*|export [A-Za-z_]\w*(?:=.*)?|set [-+][A-Za-z]*[a-np-zA-Z](?: pipefail)?|set -\w*o pipefail|true|:", re.S)
SAFE_OUTPUT = {"date", "wc", "seq"}
READS_ONLY = {"ls", "cat", "head", "tail", "grep", "rg", "wc", "stat", "diff", "test", "[", "[["}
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


# Repositories that a text names in a way a program would use. A link in ordinary text isn't one.
NAMED = re.compile(r"\bgh\b(?:[^\n;|&\\]|\\.){0,300}?(?<![\w-])(?:-R|--repo)\W{0,6}([\w.-]{1,100}/[\w.-]+)"
                   r"|(?:api\.github\.com/|(?<![\w.~/-])/?)repos/([\w.-]{1,100}/[\w.-]+)|github\.com[/:]([\w.-]{1,100}/[\w.-]+)\.git\b", re.S)


def named(text):
    found = ["".join(m.groups("")) for m in NAMED.finditer(text)]
    return list(dict.fromkeys(re.sub(r"\.git$", "", slug) for slug in found))


class Reader:
    def __init__(self, text, state, nested=False):
        self.s, self.i, self.state, self.nested = text, 0, state, nested
        self.depth, self.queue, self.pending, self.last, self.has = 0, [], [], None, None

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
                cmd = Command(self.depth)
                cmd.maybe = two == "||"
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

    def functions(self):
        if self.has is None:
            self.has = bool(FUNCTION.search(self.s))
        return self.has

    def lookup(self, name):
        got = self.state.vars.get(name, os.environ.get(name))
        if got is None and name.isdigit() and not self.state.level and not self.functions():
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
            self.add(w, self.inside(inner))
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
        out = self.inside(inner)
        self.i += inner.i + 2
        return out

    def inside(self, inner):
        """A $( … ) is a shell of its own: a cd in it, or its depth, changes nothing out here."""
        state = self.state
        kept = state.cwd, state.likely, state.stack, state.vars, state.before, state.pushed, state.open
        state.stack, state.vars, state.pushed = [], dict(state.vars), list(state.pushed)
        try:
            return output_of(inner.read(), state)
        finally:
            state.cwd, state.likely, state.stack, state.vars, state.before, state.pushed, state.open = kept


def output_of(cmds, state):
    """What a command prints, when that is plain from its text; else None."""
    while len(cmds) > 1 and cmds[0].words and SILENT.fullmatch(said_by(cmds[0])) and cmds[1].source is None:
        cmds = cmds[1:]
    if any(b.source is not a for a, b in zip(cmds, cmds[1:])):         # several commands: not one pipeline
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
    parts = several(w.text, state.cwd if cwd == "" else cwd)
    if len(parts) > 1 and path not in state.files:                  # the files of a loop, one after the other
        texts = []
        for part in parts:
            one = Word()
            one.text = part
            texts.append(file_text(one, state, script, cwd))
        return None if None in texts else "\n".join(texts)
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
        self.tangled = ""       # why the whole command is stopped, when it isn't plain
        self.opens = False      # makes a private repository public
        self.settings = {}      # what an API request sets
        self.unseen = False     # would send a commit whose files can't be read before the command runs
        self.notes = []         # what wasn't checked, when that is only worth a warning
        self.nested = False     # found inside a script
        self.tool = False       # found inside a script that git tracks
        self.loose = False      # a script in another language, read as plain text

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
        self.diffs.append(["log", "--no-color", "--no-ext-diff", "-U0", "-p", "--cc", "--format=%x00commit %h%n%an <%ae>%n%cn <%ce>%n%B%x00",
                           *heads, *(["--not"] if known else []), *known])


KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "time"}
RUNNERS = {"env": "uSC", "command": "", "exec": "a", "nohup": "", "sudo": "ugC", "nice": "n", "timeout": "ks",
           "stdbuf": "ioe", "builtin": "", "caffeinate": "t", "xargs": "IJnPLdsE"}
INSTALLERS = {"brew", "apt", "apt-get", "man", "which", "pip", "npm"}
CARRIERS = {"ssh", "tmux", "screen", "watch", "su", "docker", "podman", "orb", "parallel"}      # they run a command given as text
INTERPRETERS = re.compile(r"(python[\d.]*|node|ruby|perl|deno|bun|osascript)$")
ASSIGN = re.compile(r"([A-Za-z_]\w*)(\+?)=(.*)", re.S)
FUNCTION = re.compile(r"\bfunction\s+\w|\w\s*\(\s*\)\s*\{")
PUBLISHES = re.compile(r"api\.github\.com|gh\b\W{1,6}(?:pr|issue|release|gist|api|label|repo)\b"
                       r"|\bgit\b[^\n]{0,80}\b(?:commit|push|tag)\b")


def assigned(m, w, state):
    old = state.vars.get(m.group(1), "") if m.group(2) else ""      # NAME+=more
    return UNKNOWN if w.unknown or old is UNKNOWN else old + m.group(3)


def filled(w, mark):
    new = Word()
    new.text, new.quoted, new.unknown = w.text, w.quoted, w.unknown or mark == w.text
    return new


def handle(cmd, state):
    while len(state.stack) < cmd.depth:
        state.stack.append((state.cwd, state.likely, state.before, list(state.pushed)))
    while len(state.stack) > cmd.depth:
        state.cwd, state.likely, state.before, state.pushed = state.stack.pop()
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
                state.exported |= {w.text.partition("=")[0]} if name == "export" or words[1].text == "-x" else set()
            return
        elif name == "read":
            said = [w for w in words[1:] if not w.text.startswith("-")]
            whole = len(said) == 2 and not said[0].text and not cmd.stdin_unknown       # `read -d '' BODY <<EOF`
            for w in said:
                state.vars[w.text] = cmd.stdin if whole and cmd.stdin is not None else UNKNOWN
            return
        elif name == "unset":
            for w in words[1:]:
                state.vars.pop(w.text, None)
            return
        elif t == "function" and len(words) > 1:
            words.pop(0)
        elif t == "for":                                            # all of its values stand for each round
            state.open += 1
            if len(words) > 3:
                values = [w.text for w in words[3:]]
                state.vars[words[1].text] = UNKNOWN if any(w.unknown for w in words[3:]) else (
                    "{" + ",".join(values) + "}" if len(values) > 1 else values[0])
            return
        elif t == "case":
            state.open += 1
            return
        elif name in RUNNERS and len(words) > 1:
            takes, words, mark = RUNNERS[name], words[1:], None
            while words and words[0].text.startswith("-"):
                flag = words.pop(0).text
                value = words.pop(0).text if len(flag) == 2 and flag[1] in takes and words else flag[2:]
                mark = value if flag[:2] in ("-I", "-J") else mark
            if name == "xargs":                                     # it puts in text that isn't known here
                words = [filled(w, mark) for w in words] if mark else words + [filled(Word(), "")]
            if name == "timeout" and words:
                words.pop(0)
            continue
        elif name == "find" and any(w.text in ("-exec", "-execdir") for w in words):
            words = words[next(i for i, w in enumerate(words) if w.text in ("-exec", "-execdir")) + 1:]
            continue
        elif t in ("if", "while", "until", "{"):
            state.open += 1
        elif t in ("fi", "done", "esac", "}"):
            state.open = max(0, state.open - 1)
        elif t not in KEYWORDS:
            break
        words.pop(0)
    if not words:
        state.vars.update(local)
    else:
        moved = [("*", "?")] * any(MOVING_ENV.fullmatch(k) for k in local)      # for this one command
        state.run["moves"] += moved
        act(cmd, words, local, state)
        for move in moved:
            state.run["moves"].remove(move)
    record_files(cmd, words, state)


def several(text, cwd):
    """The names in one word: a variable of a loop holds all of its values, as {a,b}. A file's name can have a space in it."""
    return [text] if os.path.lexists(os.path.join(cwd or "/", os.path.expanduser(text))) else spelled(text) or [text]


def spelled(text):
    """a{b,c} is ab and ac, and words with a space between them are each their own. Too many of them: "*", for any."""
    todo, out = text.split(), []
    while todo and len(todo) + len(out) < 300:
        part = todo.pop(0)
        m = re.search(r"\{([^{},]*(?:,[^{},]*)+)\}", part)
        if m:
            todo[:0] = [part[:m.start()] + middle + part[m.end():] for middle in m.group(1).split(",")]
        else:
            out.append(part)
    return ["*"] if todo else out


def one_of(folders):
    """The folder to go by when it can be any of these: the last one, unless that could hide a public one."""
    folders = list(dict.fromkeys(folders))
    # Nothing can be sent from a folder outside a repository.
    folders = [f for f in folders if f is None or git(f, "rev-parse", "--git-dir")] or folders
    if len(folders) < 2:
        return folders[0] if folders else None
    if None in folders:
        return None
    same = len({top_of(f) for f in folders}) == 1
    return folders[-1] if same or seen_most(default_slug(f) for f in folders) == "private" else None


def in_place(words):
    return any(re.match(r"-[a-zA-Z]*i|--in-place", w.text) for w in words[1:])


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
    if any(re.search(r"\.git/config$|\.gitconfig$", w.text) for w in [w for w, _ in targets] + words[1:]) and name not in READS_ONLY and (
            name != "sed" or targets or in_place(words)):
        state.run["moves"].append(("*", "?"))
    if (name == "sed" and in_place(words)) or INTERPRETERS.match(name):
        said = " ".join([w.text for w in words] + [cmd.stdin or ""])
        for m in re.finditer(r"[\w./~-]+\.(?:md|txt|json|ya?ml)\b", said):   # it may rewrite a file it names
            state.files[os.path.normpath(os.path.join(state.cwd or "/", os.path.expanduser(m.group(0))))] = UNKNOWN
    reads = name in CHANGES_NOTHING or (name == "sed" and not in_place(words))
    said = " ".join([name] + [w.text for w in words[1:]])
    if words and (words[0].unknown or not reads and not CHECKS_ONLY.match(said) or WRITES_FILES.match(said)):
        state.run["changed"] = True


# Text of a script, or a file name, that shows a change of where git or gh posts.
MOVES = re.compile(r"\bgit\b[^\n]{0,80}\bremote\b[^\n]{0,20}\b(?:add|set-url|rename|remove|rm)\b|\bgit\b[^\n]{0,80}\bconfig\b"
                   r"|\.git/config\b|\.gitconfig\b|\bgh\b\W{1,6}repo\W{1,6}(?:set-default|fork|create|rename)\b")
MOVING_ENV = re.compile(r"GIT_(?:CONFIG\w*|DIR|COMMON_DIR|WORK_TREE|NAMESPACE)|GH_HOST")


def act(cmd, words, local, state):
    name, args = os.path.basename(words[0].text), words[1:]
    if any(MOVING_ENV.fullmatch(k) for k in state.vars):
        state.run["moves"].append(("*", "?"))
    if state.likely and name not in ("cd", "pushd", "popd"):        # it runs in one of several folders: read it for each
        here, others, state.likely = state.cwd, state.likely, []
        for state.cwd in [*others, here]:
            act(cmd, words, local, state)
        state.cwd, state.likely = here, others
        return
    if name == "popd":
        state.cwd, state.likely = state.pushed.pop() if state.pushed else state.cwd, []
    elif name in ("cd", "pushd"):
        change_folder(name, args, cmd.maybe, state)
    elif name == "git":
        git_command(cmd, args, state)
    elif re.fullmatch(r"(?:\w+_)?gh", name):                         # gh, or a script's own wrapper around it
        gh_command(cmd, args, local, state)
    elif name == "curl":
        curl_command(cmd, args, state)
    elif name == "eval":
        nested(" ".join(a.text for a in args), state)
    else:
        at = next((i for i, w in enumerate(words) if i and re.fullmatch(r"(?:.*/)?(?:gh|git)", w.text)), None)
        if words[0].unknown and args and args[0].text in {*GH_WRITES, "api"}:
            gh_command(cmd, args, local, state)
        elif at and name not in {*SHELLS, *CHANGES_NOTHING, *INSTALLERS}:                 # `retry 3 gh …`
            act(cmd, words[at:], local, state)
        for w in args if name in CARRIERS else ():                  # `ssh host 'gh …'`
            if re.search(r"\s", w.text) and PUBLISHES.search(w.text):
                here, state.cwd = state.cwd, None if name in CARRIERS - {"tmux", "screen", "watch"} else state.cwd
                nested(w.text, state)
                state.cwd = here
        script_command(cmd, name, words, state)


def change_folder(name, args, maybe, state):
    old, target, new = state.cwd, args[-1] if args else None, []
    if name == "pushd":
        state.pushed.append(old)
    if not target:
        return
    if target.text == "-":
        state.cwd = state.before
    elif target.unknown:
        state.cwd = None
    else:
        start = old or next(iter(state.likely), None)
        paths = [os.path.normpath(os.path.join(start or "/", os.path.expanduser(t))) for t in several(target.text, start)]
        folders = [p if os.path.isdir(p) else state.trees.get(p) for p in paths]
        new = [f for f in reversed(folders) if f]
        state.cwd = one_of(folders) if old or os.path.isabs(os.path.expanduser(target.text)) or not state.likely else None
    if maybe or state.open:
        state.cwd = one_of([old, state.cwd])
        new += [old] if old and state.cwd and git(old, "rev-parse", "--git-dir") else []
    state.likely = [f for k, f in enumerate(new) if f != state.cwd and top_of(f) not in {top_of(g) for g in [state.cwd, *new[:k]] if g}]
    state.before = old


# What makes a command more than a few plain steps in a row.
SHAPES = [(what, re.compile(rx)) for what, rx in (
    ("a loop", r"(?<![\w./=-])(?:for|while|until|select|xargs|parallel|find)(?![\w./=-])"),
    ("a condition", r"(?<![\w./=-])(?:if|case)(?![\w./=-])|\|\|"),
    ("a script or another program in it", r"(?<![\w./=-])(?:eval|exec|source|env|alias|ssh|tmux|screen|docker|podman|orb|su|(?:ba|z|da)?sh"
     r"|python[\d.]*|node|ruby|perl|deno|bun|osascript)(?![\w/=-])|(?<!\S)\./"),
    ("brackets", r"[()`]|\{(?=\s)|\{[^{}\s]*,"),
    ("a variable", r"\$(?!\{?(?:HOME|PWD|TMPDIR)\b|\?)"))]
HEREDOC = re.compile(r"(?<!<)<<-?\s*(['\"\\]?)(\w+)['\"]?([^\n]*)\n(.*?)(?:\n[ \t]*\2(?=\s|\)|$)|$)", re.S)
STRINGS = re.compile(r"(\\.|(?<!\S)#[^\n]*)|'[^']*'|\"(?:[^\"\\]|\\.)*\"", re.S)
EXPANDS = re.compile(r"(?<!\\)(?:\$[\w({]|`)")
POSTS = re.compile(r"\bgh\b[^\n]{0,300}?\b(?:create|edit|comment|review|merge|close|reopen|new|upload|api|rename)\b|api\.github\.com"
                   r"|\bgit\b[^\n]{0,300}?\b(?:commit|push|tag|subtree|send-pack|notes|merge)\b")
LEAVES = re.compile(r"\bgh\b|api\.github\.com|\bgit\b[^\n]{0,300}?\b(?:push|subtree|send-pack)\b")
SLUGS = re.compile(r"(?<![\w./~:@-])([\w.-]{1,100}/[\w.-]+)(?![\w/-])")
START = r"(?:(?<=[;&|(\n`])|^)(\s*(?:(?:if|elif|while|until|then|else|do|!|time|\{)\s+)*)"
REST = r"(?:\\\n|[^;&|\n()`\x03])*"
# Steps that only look at something.
LOOKS = re.compile(START + r"((?:e?grep|rg|ls|cp|chmod|chown|rsync|diff|git(?:\s+-C\s+\S+|\s+--no-pager)*\s+(?:log|diff|grep|show|status|fetch|pull|ls-files"
                   r"|rev-parse\s+(?:--short|--abbrev-ref|--verify|HEAD))|gh\s+(?:(?:pr|issue|release|run|repo|workflow|label)\s+(?:list|view|diff|status|checks)"
                   r"|api|search))(?![\w-])" + REST + ")")
ADDRESS = re.compile(r"url|nameWithOwner|full_name|repository|link|graphql|(?<!\S)(?:-[fFX]|--(?:raw-)?field|--input|--method)")
LOOKS_THERE = re.compile(r"\(\s*cd\s+[^\s;&|()]+(?:\s*(?:&&|;|\|)\s*"
                         r"(?:git (?:log|status|diff|show|fetch|pull)|ls|grep|rg|wc|head|tail)\b[^;&|()\n]*)+\)")
GROUP = re.compile(r"(?<!\$)\(\s*cd\s+([^\s;&|()$`\x01-\x03]+)\s*(?:&&|;)([^()`$]*)\)")
CHANGES = re.compile(r"\bgh\b|\bgit\b(?!\s+(?:log|status|diff|show|fetch|pull|rev-parse)\b)|(?<![\w-])(?:(?:ba|z|da)?sh|python[\d.]*|node|eval|source)\b|(?<!\S)\./")
SENDS = re.compile(START + r"((?:\w*gh|git\s+-C\s+([^\s$]+))\s(?:\\\n|[^;&|\n()`])*)")
REDIRECTED = re.compile(r"GH_REPO|GH_HOST|\bGIT_|\balias\b|\bremote\b|\bconfig\b|set-default|insteadOf")


def read_command(text, state):
    """Read a command, and stop it when it posts, isn't plain, holds something private and could reach a public place.
    What a loop, brackets or a variable end up doing isn't guessed at: then the whole text has to be clean, unless every
    repository and folder that it mentions is private."""
    state.run["named"] += named(HEREDOC.sub(lambda m: m.group(3), text))
    state.run["said"].append(text)
    Reader(text, state).read()
    said = list(dict.fromkeys(state.run["said"]))
    shape = "a script or another program in it" if len(said) > 1 else shape_of(text)
    if not shape or not any(POSTS.search(t) for t in said):
        return
    home = starts_in(text, state.home)
    for t in said[1:]:                                              # a script counts once, not as text as well
        said[0] = said[0].replace(t, " ") if t.strip() else said[0]
    if len(said) == 1:
        said = [without_private_steps(text, home)]
        if not any(POSTS.search(t) for t in said):
            return
    slug = most_public([p.slug for p in state.found if (p.leaves or p.slug) and (not p.tool or seen_most([p.slug]) == "public")] + [default_slug(home)] + [s for t in said for s in mentioned(t, home)])
    seen = seen_most([slug])
    if seen == "private" or seen == "unknown" and not any(LEAVES.search(t) for t in said):
        return
    terms = load_terms(home if default_slug(home) == slug else None)
    for n, t in enumerate(said):
        for f in scan(without_places(t, home, n == 0), terms, "the command"):
            if f.kind != PATH and not is_thread(f.match):
                post = Post("a command that posts to GitHub", slug, home)
                post.tangled = (f"it holds {f.kind}: {f.match[:60]}, and it has {shape}, so where that ends up can't be checked. "
                                "Give the public place a command of its own, with clean text. When all of it is for a private "
                                "repository, start the command with a cd to that repository's folder")
                state.found.append(post)
                return


def starts_in(text, cwd):
    """The folder a command works in when its first step is a cd, unless it goes back later."""
    m = re.match(r"\s*cd\s+([\"']?)([^\s;&|()<>$`*?{}\"']+)\1\s*(?:&&|;|\n)", text)
    path = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(m.group(2)))) if m else ""
    return path if m and os.path.isdir(path) and not re.search(r"\bcd\s+-|\bpopd\b|OLDPWD|\bdirs\b", text) else cwd


def shape_of(text):
    text = re.sub(r"\"\$\(cat <<-?\s*(['\"]?)(\w+)\1\n.*?\n[ \t]*\2\s*\)\"", "X", text, flags=re.S)      # the usual way to give a long text
    text = HEREDOC.sub(lambda m: m.group(3) + "\n" + ("" if m.group(1) else " ".join(EXPANDS.findall(m.group(4)))), text)
    text = STRINGS.sub(lambda m: m.group(0) if m.group(0)[0] == '"' and re.search(r"(?<!\\)[$`]", m.group(0)) else "" if m.group(1) else "X", text)
    return next((what for what, rx in SHAPES if rx.search(text)), None)


class Masked:
    """A command with each heredoc, comment and longer string swapped for a mark, so that a pattern sees the steps only.
    A string with a command in it gets a mark of its own."""

    def __init__(self, text):
        self.kept, text = [], re.sub("[\x01-\x03]", " ", text)
        text = HEREDOC.sub(lambda m: m.group(0)[:m.start(4) - m.start()] + self.mark(m.group(4), "body" if is_text(m) else "code")
                           + m.group(0)[m.end(4) - m.start():], text)
        self.text = STRINGS.sub(self.string, text)

    def mark(self, text, kind):
        self.kept.append((kind, text))
        return ("\x03" if kind == "runs" else "\x01") + str(len(self.kept) - 1) + "\x02"

    def string(self, m):
        said = m.group(0)
        if said[0] == "\\" or not re.search(r"[\s;&|()<>]", said):
            return said
        runs = said[0] == '"' and re.search(r"(?<!\\)(?:\$\(|`)", said)
        return self.mark(said, "note" if said[0] == "#" else "runs" if runs else "text")

    def whole(self, text, show=lambda kind, said: said):
        def put(m):
            kind, said = self.kept[int(m.group(1))]
            return show(kind, self.whole(said))
        return re.sub("[\x01\x03](\\d+)\x02", put, text)


def is_text(heredoc):
    """True for a heredoc that is a text to write or to send. Any other can be a program."""
    line = heredoc.string[heredoc.string.rfind("\n", 0, heredoc.start()) + 1:heredoc.start()]
    return bool(re.search(r"(?<![\w./-])(?:cat|tee|gh|git)\b", line))


def is_command(said):
    return re.match(r"['\"]\s*(?:cd|gh|git)\s", said)               # a program can hold a whole command in one string


def without_looks(text):
    """The text without the steps that only look at something. One that can print a place to post to stays."""
    masked = Masked(text)
    look = lambda m: m.group(0) if m.group(2).startswith("gh") and ADDRESS.search(masked.whole(m.group(2))) else m.group(1) + " "  # noqa: E731
    text = GROUP.sub(lambda m: m.group(0) if CHANGES.search(masked.whole(m.group(2))) else " ", LOOKS_THERE.sub(" ", masked.text))
    text = re.sub(r"\[ (?:! )?-[a-z] [^\s;&|()$]+ \]", " ", text)                       # [ -d ../other ]
    return masked.whole(LOOKS.sub(look, text), lambda kind, said: '"' + without_looks(said[1:-1]) + '"' if kind == "runs" else said)


def without_private_steps(text, home):
    """The text without the steps that name a private repository as the place they go to."""
    masked, open_ended = Masked(text), []
    if REDIRECTED.search(text):
        return text
    def private(step, cwd, places):
        step = masked.whole(step)
        return seen_most([*places, *mentioned(step, cwd)]) == "private" and not re.search(r">|\btee\b", bare(step))
    def group(m):
        path = os.path.normpath(os.path.join(home or "/", os.path.expanduser(m.group(1).strip("'\""))))
        good = os.path.isdir(path) and "\x03" not in m.group(2) and not re.search(r"\bcd\b", m.group(2)) and private(m.group(2), path, addresses(path) or ["?"])
        return " " if good else m.group(0)
    def step(m):
        said, folder = masked.whole(m.group(2)), m.group(3)
        if folder:
            path = os.path.normpath(os.path.join(home or "/", os.path.expanduser(folder.strip("'\""))))
            places = addresses(path) if os.path.isdir(path) else ["?"]
        else:
            places = re.findall(r"(?:^|\s)(?:-R|--repo)[ =][\"']?([\w.-]+/[\w.-]+)[\"']?(?=\s|$)|\srepos/([\w.-]+/[\w.-]+)/", m.group(2))
            places = [a or b for a, b in places]
        inside = masked.whole("".join(re.findall("\x03\\d+\x02", m.group(2))))
        if not places or re.search(r"\bg(?:h|it)\b", without_looks(inside)) or not private(m.group(2), None if not folder else path, places):
            return m.group(0)
        open_ended.append("$" in said)
        return m.group(1) + " "
    rest = masked.whole(SENDS.sub(step, GROUP.sub(group, masked.text)))
    # With a variable in such a step, everything else the command mentions has to be private too.
    return text if any(open_ended) and seen_most([*mentioned(rest, home), "?"][:-1] or ["?"]) not in ("private", "unknown") else rest


def bare(text):
    """The text without its sentences and heredocs. A link in a sentence isn't a place to post to."""
    def show(kind, said):
        if kind == "body":
            return "\n".join(line for line in said.split("\n") if len(line.split()) == 1)
        if kind == "code":
            return bare(said)
        if kind == "runs":
            return " " + " ".join(re.findall(r"\$\(([^()]*)\)", said)) + " "
        return " " + bare(said[1:-1]) + " " if kind == "text" and is_command(said) else said if not re.search(r"\s", said.strip("'\" \n")) else " X "
    masked = Masked(text)
    return masked.whole(masked.text, show)


def mentioned(text, cwd):
    """Every repository that a command could post to, as far as its text shows: by name, by link, or by a folder."""
    text = without_looks(text)
    steps = HEREDOC.sub(lambda m: m.group(3) + "\n" if is_text(m) else m.group(0), text)
    out = re.findall(r"(?<![\w-])(?:-R|--repo)\W{0,6}([\w.-]{1,100}/[\w.-]+)", steps)
    text = bare(text)
    out += [*named(text), *re.findall(r"github\.com[/:]([\w.-]{1,100}/[\w.-]+?)(?:\.git)?(?![\w.-])", text)]
    owners = {s.split("/")[0].lower() for s in [*addresses(cwd), *sum(account_repos(cwd)[:2], [])] if s}
    open_ended = re.search(r"(?:-R|--repo)[ =]?[\"']?\$|repos/[\"']?\$", text)
    out += [s for s in SLUGS.findall(text) if s.split("/")[0].lower() in owners or open_ended and not os.path.exists(os.path.join(cwd or "/", s))]
    words = set(re.findall(r"[^\s;&|()<>\"'=,`{}\[\]]+", text)) if cwd else ()
    starts = ["", *["../"] * bool(re.search(r"\bcd\s+[\"']?\.\.", text)), *re.findall(r"(?<![^\s;&|()<>\"'=])([^\s;&|()<>\"'=]*/)\$\{?\w", text)]
    folders = {os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(a + w))) for a in starts for w in words if w != "/"}
    folders = sorted(f for f in folders if os.path.isdir(f))
    out += ["?"] * (len(folders) > 200)
    out += [default_slug(f) for f in folders[:200] if top_of(f) != top_of(cwd) and default_slug(f)]
    return out + [slug_of(url) or "?" for name, url in (remotes(cwd) if cwd else {}).items() if name in words and "push" in words and not local_folder(url)]


def without_places(text, cwd, shell=True):
    """The text without the names of repositories, folders and programs that only say where something goes or what runs."""
    masked = Masked(without_looks(text))
    text = re.sub(r"(?<![\w-])(?:-R|--repo)[ =]?[\"']?[\w.-]+/[\w.-]+|repos/[\w.-]+/[\w.-]+|(?<![\w-])(?:cd|-C)\s+[^\s;&|)]+", " ", masked.text)
    text = re.sub(r"(?<!-[a-zA-Z] )(?<!=)(?<!--body )(?<!--title )(?<!--message )(?:https://github\.com/|git@github\.com:)[\w.-]+/[\w.-]+", " ", text)
    text = re.sub(r"\bin((?:\s+[\w.-]+/[\w.-]+)+)\s*(?=;|\n)", " ", text)                   # for r in owner/name owner/name
    text = re.sub(r"(?<![\w./~-])[\w./~-]+", lambda m: " " if m.group(0).startswith(("~/", "/")) or "/" in m.group(0) and os.path.exists(
        os.path.join(cwd or "/", os.path.expanduser(m.group(0)))) else m.group(0), text)
    if shell:
        text = re.sub(START + r"(?:(?:export\s+)?\w+(?==)|[a-z][\w.-]*(?=\s))", r"\1 ", text)
    return masked.whole(text, lambda kind, said: without_places(said, cwd, False) if kind == "code" else '"' + without_places(said[1:-1], cwd, shell) + '"' if kind == "runs" or kind == "text" and is_command(said) else said)


def own_tool(w, state):
    """True for a script that git tracks: one that was reviewed with its repository."""
    path = os.path.normpath(os.path.join(state.cwd or "/", os.path.expanduser(w.text)))
    return path not in state.files and bool(git(os.path.dirname(path), "ls-files", "--error-unmatch", "--", path))


def nested(text, state, arguments=(), tool=False):
    if state.level >= 3:
        return
    inner = State(state.cwd, state.vars, state.level + 1)
    inner.files, inner.run, inner.staged = state.files, state.run, state.staged
    inner.exported, inner.trees = set(state.exported), state.trees
    if tool:                                                        # it can add remotes to a test repository of its own
        inner.run, inner.root = dict(state.run, named=[], said=[], moves=list(state.run["moves"])), state.cwd
    else:
        state.run["named"] += named(text)
        state.run["said"].append(text)
    inner.vars.update({str(n + 1): UNKNOWN if a.unknown else a.text for n, a in enumerate(arguments)})
    try:
        Reader(text, inner).read()
    except Exception as e:  # noqa: BLE001 - say so: the command itself doesn't show that a script in it publishes
        post = Post("run a script that writes to GitHub", home(state), state.cwd)
        post.notes.append(f"the script can't be read ({type(e).__name__}: {e}), so it was not checked")
        inner.found.append(post)
    if tool:
        state.run.update({k: v for k, v in inner.run.items() if k in ("changed", "unseen")})
        state.run["moves"] += inner.moved
    for post in inner.found:
        post.nested, post.tool = True, tool
    state.found += inner.found


def script_command(cmd, name, words, state):
    """`bash post.sh`, `./post.sh`, `bash -c "…"`, `python post.py`, `python - <<EOF`: look inside."""
    args, code, interpreter, tool = words[1:], None, INTERPRETERS.match(name), False
    if name in SHELLS or interpreter:
        inline = next((i for i, a in enumerate(args) if re.fullmatch(r"-[a-z]*c" if name in SHELLS else r"-[a-z]*[ce]|--eval", a.text)), None)
        files = [i for i, a in enumerate(args) if not a.text.startswith("-") or a.text == "-"]
        if inline is not None and inline + 1 < len(args):
            code, args = args[inline + 1].text, args[inline + 2:]
        elif files and args[files[0]].text != "-":
            tool = own_tool(args[files[0]], state)
            code, args = file_text(args[files[0]], state, True), args[files[0] + 1:]
        else:
            code = stdin_of(cmd, state) if cmd.stdin is None else cmd.stdin
    elif "/" in words[0].text and not words[0].unknown:
        code, tool = file_text(words[0], state, True), own_tool(words[0], state)
        first = (code or "").split("\n", 1)[0]
        if not first.startswith("#!"):
            return
        interpreter = not re.search(r"\b(?:ba|z|da)?sh\b", first)
    if code and interpreter and not tool and MOVES.search(code):
        state.run["moves"].append(("*", "?"))
    if not code or not PUBLISHES.search(code):
        state.run["changed"] |= name in SHELLS - {"source", "."}
        if not code or interpreter or not MOVES.search(code):
            return
    if len(code) > 300_000:
        post = Post("run a very long script", home(state), state.cwd)
        post.notes.append("it writes to GitHub and is too long to check")
        state.found.append(post)
        return
    if not interpreter:
        nested(code, state, args, tool)
        return
    places = [slug for slug in named(code) if not tool or visibility(slug) == "public"]     # its tests name made-up ones
    post = Post("run a script that writes to GitHub", most_public([home(state), *places]), state.cwd)
    post.loose = True
    post.add("the script", code)
    state.run["said"] += [] if tool else [code]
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
    cwd, i, once = state.cwd, 0, State(state.cwd)                    # once: settings for this one command
    while i < len(args) and args[i].text.startswith("-"):
        t = args[i].text
        if t == "-C" and i + 1 < len(args):
            paths = [os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(t))) for t in several(args[i + 1].text, cwd)]
            cwd = None if args[i + 1].unknown else one_of([p if os.path.isdir(p) else state.trees.get(p) for p in paths])
            if len({top_of(p) for p in paths}) > 1:                 # a loop over folders: the same for each
                for path in paths:
                    each = Word()
                    each.text = path
                    git_command(cmd, args[:i + 1] + [each] + args[i + 2:], state)
                return
        elif t.split("=")[0] in ("--git-dir", "--work-tree"):       # another repository: which one isn't followed
            path = t.partition("=")[2] or (args[i + 1].text if i + 1 < len(args) else "")
            path = os.path.normpath(os.path.join(cwd or "/", os.path.expanduser(path)))
            path = os.path.dirname(path) if os.path.basename(path) == ".git" else path
            cwd = path if os.path.isdir(path) else None
        elif t == "-c" and i + 1 < len(args):                       # settings for this command only: where does it push?
            key, _, value = args[i + 1].text.partition("=")
            git_setting("?" if args[i + 1].unknown else key, [value], once)
        i += 2 if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    if i >= len(args):
        return
    sub, args = args[i].text, args[i + 1:]
    if sub == "subtree" and args and args[0].text == "push":
        flags, rest = options(args[1:], {"-P", "--prefix"})        # it sends one folder; all of the history is read
        head = Word()
        head.text = "HEAD"
        sub, args = "push", rest[:1] + [head]
    elif sub == "send-pack":
        sub = "push"
    if sub in ("add", "stage"):
        flags, paths = options(args, set())
        forced = bool({"-f", "--force"} & {f for f, _ in flags})    # then files that git ignores go in too
        # When it can't tell which files, it reads them all.
        every = not paths or any(p.unknown for p in paths)
        state.staged.append((cwd, [":/"] if every else [x for p in paths for x in several(p.text, cwd)], forced))
    elif sub in ("checkout", "switch"):
        flags, rest = options(args, {"-b", "-B", "-c", "-C", "--orphan", "--create"})
        made = next((w.text for _, w in flags if w), None)
        # A branch that starts from a remote's, or that only a remote has, goes with that remote from then on.
        state.run["picked"] |= not any(a.text == "--" for a in args) and any(w.unknown or cwd and not resolves(cwd, "refs/heads/" + w.text) for w in rest[:1]) or bool(
            {"-t", "--track"} & {f for f, _ in flags}) or any(w and w.unknown for _, w in flags)
        state.branch, state.branch_in = made or state.branch, cwd
        if cwd and rest and resolves(cwd, rest[0].text):
            state.branch, state.head = made or rest[0].text, rest[0].text
        if len(rest) > 1 or (rest and not made and cwd and not resolves(cwd, rest[0].text)):
            state.run["changed"] = True                             # files taken from another commit
    elif sub in ("stash", "apply", "restore", "reset"):
        state.run["changed"] = True
        state.run["unseen"] |= sub == "reset" and bool(cwd) and brings_local(args, cwd)
    elif sub in ("cherry-pick", "revert", "am") or sub == "merge" and not from_remote(args, cwd) \
            or sub in ("rebase", "pull") and cwd and brings_local(args, cwd, "origin" if sub == "pull" else "HEAD") \
            or sub == "branch" and {"-f", "--force"} & {a.text for a in args}:
        state.run["unseen"] = True
    if sub == "branch" and any(re.match(r"-[utmMcC]|--(?:set-up|unset-up|track|move|copy)", a.text) or a.unknown for a in args):
        state.run["picked"] = True
    if sub == "worktree" and cwd and args and args[0].text == "add":
        path = next(iter(options(args[1:], {"-b", "-B", "--reason"})[1]), None)
        if path and seen_most(addresses(cwd)) == "private":       # its files can't be read yet
            state.trees[os.path.normpath(os.path.join(cwd, os.path.expanduser(path.text)))] = cwd
    if sub in ("branch", "tag") and cwd:
        flags, rest = options(args, {"-m", "-F", "-u", "--message", "--file", "--local-user", "--set-upstream-to"})
        if rest and not {f for f, _ in flags} & {"-d", "-D", "--delete", "-l", "--list"}:
            state.refs[rest[0].text] = rest[1].text if len(rest) > 1 else state.head
            state.kinds[rest[0].text] = "refs/tags" if sub == "tag" else "refs/heads"
    if sub in ("commit", "tag", "merge", "notes"):
        git_message(cmd, sub, args, cwd, state)
    elif sub == "push":
        git_push(args, cwd, state, once)
    elif sub in ("remote", "config"):
        known = len(state.run["moves"])
        (git_remote if sub == "remote" else git_config)(args, state)
        if state.root and cwd and top_of(cwd) == top_of(state.root):
            state.moved += state.run["moves"][known:]


def new_address(w):
    """The repository that an address in a command leads to. None: a folder on this computer."""
    return "?" if w.unknown else None if local_folder(w.text) else slug_of(w.text) or "?"


def git_remote(args, state):
    flags, rest = options(args, {"-t", "-m"})
    verb, rest = (rest[0].text if not rest[0].unknown else "?") if rest else "", rest[1:]
    if verb in ("", "show", "get-url", "update", "prune", "set-head", "set-branches"):
        return
    if verb in ("add", "set-url", "remove", "rm") and rest and not rest[0].unknown:
        state.run["moves"] += [(rest[0].text, new_address(w)) for w in rest[1:]] or [(rest[0].text, None)]
    else:                                                           # rename, or something this check doesn't know
        state.run["moves"].append(("*", None if verb == "rename" else "?"))


def git_config(args, state):
    flags, rest = options(args, {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"})
    names, words = {f for f, _ in flags}, ["?" if w.unknown else w.text for w in rest]
    if names & {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"} or words[:1] in (["get"], ["list"]):
        return
    if words[:1] in (["set"], ["unset"], ["rename-section"], ["remove-section"], ["edit"]):
        words = words[1:] or ["?"]
    elif len(words) == 1 and not names & {"--unset", "--unset-all", "--remove-section", "--rename-section"}:
        return                                                      # `git config remote.origin.url` prints it
    git_setting(words[0] if words else "?", words[1:], state)


def git_setting(key, values, state):
    """A setting that decides where a push goes. Other settings change nothing here."""
    section, _, rest = key.partition(".")
    section, name = section.lower(), rest.rpartition(".")[0]
    given = [slug_of(v) or "?" for v in values if v == "?" or re.search(r"[/:]", v) and not local_folder(v)]
    if section == "remote" and re.search(r"\.(?:push)?url$", key, re.I) and given:
        state.run["moves"] += [(name, slug) for slug in given]
    elif section in ("?", "url", "include", "includeif"):
        state.run["moves"].append(("*", "?"))
    elif section == "remote" and "." in rest:
        state.run["moves"] += [("*", slug) for slug in given if key.endswith(".gh-resolved")] or [("*", None)]
    elif section in ("remote", "branch", "push"):                   # which remote, or what of it
        state.run["picked"] = True
        state.run["moves"] += [("*", slug) for slug in given if key.lower().endswith((".remote", "pushremote", "pushdefault"))]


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


def brings_local(args, cwd, usual="HEAD"):
    """`git rebase work`: commits of a branch that may never have been public. Not `origin/main`, HEAD or a file."""
    refs = [r.text for r in options(args, {"-X", "-s", "--onto", "-x", "--exec"})[1]]
    ref, every, opened = (refs or [usual])[0], remotes(cwd), open_remotes(cwd)
    if ref in every or ref == ".":
        return ref not in opened
    return not ref.startswith(("HEAD", "@", *(f"{r}/" for r in opened))) and resolves(cwd, ref)


def coming_files(cwd, paths, forced, state):
    """Files this same command writes and then commits: [(name, new text)]. git can't show them yet."""
    top = top_of(cwd)
    def under(real, names):
        full = [top if n in (":/", ":") else os.path.realpath(os.path.join(cwd, n)) for n in names]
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


def entry(folder, name):
    """Where a name is, with links followed on the way there but not when the name itself is one: git keeps the link."""
    path = os.path.normpath(os.path.join(os.path.realpath(folder), name))
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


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
        elif flag == "--author" and w:
            post.add_word("the author", w, needed=False)
        elif flag in ("-F", "--file") and w:
            post.add("the message", file_or_stdin(w, cmd, state, cwd))      # with `git -C dir`, a path starts from there
        elif flag in ("-C", "-c", "--reuse-message", "--reedit-message") and w and cwd and sub == "commit":
            post.add("the message taken from another commit", None if w.unknown else git(cwd, "log", "-1", "--format=%B", w.text))
    if sub == "commit" and cwd:
        base = ["diff", "--no-color", "--no-ext-diff", "-U0"]
        # A new repository has no HEAD before its first commit: compare with git's empty tree then.
        head = "HEAD" if resolves(cwd, "HEAD") else (git(cwd, "hash-object", "-t", "tree", os.devnull) or "HEAD").strip()
        added, forced = [], []
        for c, ps, force in state.staged:
            if c and top_of(c) == top_of(cwd):
                ps = [p if p.startswith(":") else os.path.relpath(entry(c, p), os.path.realpath(cwd)) for p in ps]
                added += ps
                forced += ps * force
        if any(p.unknown or len(several(p.text, cwd)) > 1 for p in paths):
            paths, names = [], names | {"-a"}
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


def git_push(args, cwd, state, once):
    flags, rest = options(args, {"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
    names = {f for f, _ in flags}
    if names & {"--delete", "-d", "--dry-run", "-n"}:
        return
    rem = remotes(cwd) if cwd else {}
    rest = [w for f, w in flags if f == "--repo" and w] + rest      # `git push --repo=origin work`
    if rest:
        remote = rest[0].text
    else:
        branch = state.branch if state.branch and top_of(state.branch_in) == top_of(cwd) else (
            git(cwd, "symbolic-ref", "--short", "HEAD") or "").strip() if cwd else ""
        remote = next((v.strip() for v in (git(cwd, "config", k) for k in (
            f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote")) if v), "origin") \
            if cwd else ""
    urls = [u for r in spelled(remote) or [""] for u in (
        (git(cwd, "remote", "get-url", "--push", "--all", r) or "").split() if r in rem else [r])]
    if rest and rest[0].unknown:                                    # any of this folder's remotes, or an address
        urls = [f"https://github.com/{a}" if a else "?" for a in addresses(cwd)] or ["?"]
    here = [u for u in urls if u and local_folder(u)]
    urls = [u for u in urls if u not in here]                       # leave out folders on this computer
    moves = state.run["moves"] + once.run["moves"]
    moves = [m for m in moves if not rest or m[0] in ("*", remote) or any(n == "*" for n, _ in moves)]
    picked = not rest and (state.run["picked"] or once.run["picked"])
    if here and not urls and not moves and not picked:
        return
    # A remote can have several addresses, and each one gets the push: go by one that isn't private.
    url = next((u for u in urls if not slug_of(u) or visibility(slug_of(u)) != "private"), urls[0]) if len(urls) > 1 else "".join(urls)
    slug = slug_of(url)
    if moves or picked:                                             # this command changed where a push goes: any of these
        every = addresses(cwd) if picked or any(m[0] == "*" for m in moves) or not rest else addresses(cwd, remote)
        slug = most_public([*every, *(to for _, to in moves if to)])
    post = Post("push", slug, cwd)
    refs, heads = [x.lstrip("+") for r in rest[1:] for x in spelled(r.text)], []
    if any(r.unknown for r in rest[1:]):       # which branches isn't known: read them all
        refs, names = ["HEAD"], names | {"--branches", "--tags"}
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
    if not cwd and (post.slug in (None, "?") or visibility(post.slug) != "private"):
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
        at = next((i for i, a in enumerate(args[:2]) if re.match(r"-R|--repo(?:=|$)", a.text)), None)
        if at is not None:
            size = 2 if args[at].text in ("-R", "--repo") else 1
            first, args = args[at:at + size], args[:at] + args[at + size:]
    args = args[:2] + first + args[2:]
    if len(args) < 2:
        return
    group, verb = args[0].text, args[1].text
    env_repo = local.get("GH_REPO", state.vars.get("GH_REPO", os.environ.get("GH_REPO")))
    env_repo = "?" if env_repo is UNKNOWN else slug_of(env_repo) or "?" if env_repo else None
    if env_repo and "GH_REPO" not in {*local, *state.exported, *os.environ}:
        env_repo = most_public([env_repo, home(state)])
    if group == "api":
        gh_api(cmd, args[1:], env_repo, state)
        return
    if (group, verb) in (("repo", "set-default"), ("repo", "fork")):
        state.run["moves"] += [("*", new_address(w)) for w in args[2:] if not w.text.startswith("-")] + [("*", None)]
        state.run["moves"] += [("*", "?")] * (verb == "fork")
    elif (group, verb) in (("pr", "checkout"), ("auth", "switch")):
        state.run["picked"] = True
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
            slug = "?" if w.unknown else most_public([slug_of(r) or "?" for r in spelled(w.text)])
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
        m = re.match(r"https?://(?:www\.)?github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues|discussions)/\d+", w.text)
        if m:
            slug = m.group(1)
        elif group == "gist":
            texts.append((w.text, file_or_stdin(w, cmd, state)))
        elif group == "release":
            texts += asset(w, state)
        elif group == "repo" and verb == "rename":
            texts.append(("the name", w))
        elif group == "repo":
            slug = "?" if w.unknown else slug_of(w.text) or "?"
        elif group == "label":
            texts.append(("the label", w))
    if group == "gist":
        slug = "gist"
    slug = slug or home(state)
    if any(w.unknown for w in rest):                                # a number, or an address or options from earlier on
        slug = most_public([slug, *state.run["named"], *(p.slug for p in state.found if p.leaves)])
    post = Post(f"gh {group} {verb}", slug, state.cwd)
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
    if source is not None or "--remote" in given:
        state.run["moves"].append(("*", NEW_REPO))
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
        if key in ("content", "contents") and len(value) > 20 and re.fullmatch(r"[\w+/=\s]+", value):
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
    path = re.sub(r"^https?://(?:api|uploads)\.github\.com", "", path).strip("/")
    if re.fullmatch(r"repos/[^/?]+/[^/?]+", path):
        post.opens = seen_by(post.settings) == "public"
    return post.slug != NEW_REPO or seen_by(post.settings) != "private"


def api_slug(endpoint, env_repo, state):
    path = re.sub(r"^https?://(?:api|uploads)\.github\.com", "", endpoint).lstrip("/")
    if re.fullmatch(r"(?:user|orgs/[^/?]+)/repos/?", path):
        return NEW_REPO
    m = re.match(r"repos/([^/?]+)/([^/?]+)", path)
    if m and "{" not in m.group(0) and ":" not in m.group(0):
        return f"{m.group(1)}/{m.group(2)}"
    if m:                                                           # {owner} and {repo} stand for the folder's repository
        usual = env_repo or home(state)
        if usual in (None, "?") or "/" not in usual:
            return usual
        parts = [u if re.fullmatch(r"\{\w+\}|:\w+", given) else given for given, u in zip(m.groups(), usual.split("/"))]
        return "?" if re.search(r"[{:$]", "".join(parts)) else "/".join(parts)
    if path.startswith("graphql"):
        return env_repo or home(state)
    return "gist" if path.startswith("gists") else "?"


NODE = "... on {} {{ repository {{ nameWithOwner }} }}"
NODE_QUERY = "query($id: ID!) { node(id: $id) { ... on Repository { nameWithOwner } " + " ".join(NODE.format(k) for k in (
    "PullRequest", "Issue", "IssueComment", "PullRequestReview", "PullRequestReviewComment", "PullRequestReviewThread",
    "Discussion", "Release", "Commit", "CommitComment", "Ref", "Label", "Milestone")) + (
    " ... on DiscussionComment { discussion { repository { nameWithOwner } } } } }")


NODE_ID = re.compile(r"\b(?:R|PR|I|IC|PRR|PRRC|PRRT|D|RE)_[\w-]{8,}")
MAX_IDS = 20


def node_slug(node):
    """The repository that a GraphQL id belongs to. It needn't be the one in this folder."""
    key = "id:" + node
    if not re.fullmatch(r"[\w=+/-]{4,200}", node):
        return None
    known = cache_read().get(key)
    if known:
        return known[0]
    got = (run(["gh", "api", "graphql", "-f", "query=" + NODE_QUERY, "-f", "id=" + node,
                "--jq", ".data.node | .nameWithOwner // .repository.nameWithOwner // .discussion.repository.nameWithOwner // empty"], timeout=8) or "").strip()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", got):
        return None
    cache_write({key: got})
    return got


THREAD = re.compile(r"PRRT_([A-Za-z0-9_-]{8,40})")
THREAD_FIELD = r"(?:pull_?request_?)?(?:review_?)?thread_?id"
TOKEN = re.compile(r'"""(?:\\"""|.)*?(?:"""|$)|"(?:\\.|[^"\\\r\n])*"?|#[^\r\n]*|[A-Za-z_]\w*|[:$]', re.S)
# Ids of people, labels and settings: they don't say where a request goes. Every other id does.
NOT_A_PLACE = re.compile(r"(?:actor|assignee|bot|label|milestone|team|user|category|field|issueType|clientMutation|commit)_?ids?|reviewers", re.I)
NOT_A_PLACE_VALUE = re.compile(r"(?:LA|U|BOT|T|MI|IT)_[\w-]+")
NEW_PLACE = re.compile(r"\b(?:createRepository|cloneTemplateRepository|importProject|createProject\w*|createUserList|createSponsor\w*)\b")
PACKED = rb"(?:[\x00-\x7f]|\xcc.|\xcd..|\xce.{4}|\xcf.{8})"


def is_thread(text):
    """True for GitHub's own ids of review threads, one or more. Each is a zero and two numbers, packed as base64."""
    for word in spelled(text):
        m = THREAD.fullmatch(word)
        try:
            raw = base64.urlsafe_b64decode(m.group(1) + "=" * (-len(m.group(1)) % 4)) if m else b""
        except binascii.Error:
            return False
        if not re.fullmatch(rb"\x93\x00" + PACKED * 2, raw, re.S):
            return False
    return bool(text.strip())


def quoted(query):
    """The quoted values in a GraphQL request, as [(the field it is for, value, start, end)], and the request without
    them, without comments and without commas, which GraphQL reads as spaces."""
    out, bare, at, name, field = [], [], 0, "", ""
    for m in TOKEN.finditer(query):
        t = m.group(0)
        if t[0] not in '"#':
            name, field = (t, field) if t not in ":$" else (name, name if t == ":" else field)
            continue
        bare += [query[at:m.start()], " "]
        at = m.end()
        if t[0] == '"':
            out.append((field, t.strip('"'), m.start(), m.end()))
    return out, re.sub(r"[,\ufeff]", " ", "".join(bare) + query[at:])


def key_of(where):
    return re.split(r"[\[\].]+", where.strip("'[]"))[-1]


class Request:
    """What a GraphQL request, or a connector call without a repository, says about where it goes."""

    def __init__(self, post):
        self.post = post
        self.queries = [text for where, text in post.texts if where == "'query'"]
        self.values, self.bare = quoted(self.queries[0]) if len(self.queries) == 1 else ([], "")
        self.kinds = {}     # GraphQL's type of each variable: GitHub takes an ID only where an id belongs, never as text
        for name, kind in re.findall(r"\$\s*(\w+)\s*:\s*([\w\[\]!]+)", self.bare):
            self.kinds.setdefault(name, set()).add(kind.strip("[]!"))

    def names_thread(self, key):
        if key in self.kinds:
            return self.kinds[key] == {"ID"}
        used = re.search(r"\$[^\w$]*" + re.escape(key) + r"\b", " ".join(self.queries))    # a variable whose type wasn't found
        return bool(re.fullmatch(THREAD_FIELD, key, re.I)) and not used

    def names_place(self, key, value):
        whole = bool(value.strip()) and all(NODE_ID.fullmatch(v) for v in spelled(value))
        if self.queries and (key not in self.kinds and whole or "ID" in self.kinds.get(key, ())):
            return True                                             # a variable can have any name, so its type decides
        return not TEXT_KEYS.search(key) and not NOT_A_PLACE.fullmatch(key) and (
            whole or bool(re.search(r"(?:^|_)ids?$|I[dD]s?$|^inReplyTo$", key)))

    def drop_targets(self):
        """Leave out review thread ids that only say which thread this is about: a reply can't be sent without one.
        In a body, a title or any other text they stay, and count as a finding."""
        if len(self.queries) > 1:
            return
        kept = []
        for where, text in self.post.texts:
            key = key_of(where)
            if where == "'query'":
                for field, value, start, end in reversed(self.values):
                    if re.fullmatch(THREAD_FIELD, field, re.I) and is_thread(value):
                        text = text[:start] + "0" + text[end:]
            elif is_thread(text) and not TEXT_KEYS.search(key) and self.names_thread(key):
                continue
            kept.append((where, text))
        self.post.texts = kept

    def places(self):
        """The repositories it names, by id or by name. "?" for each one that can't be told, and when it names none."""
        given = [(key_of(where), text) for where, text in self.post.texts if where != "'query'"]
        named = dict(given)
        given += [(field, value) for field, value, _, _ in self.values]
        ids, out = [], ["?"] if len(self.queries) > 1 or NEW_PLACE.search(self.bare) else []
        for name in re.findall(r"\brepositoryNameWithOwner\s*:\s*\$\s*(\w+)", self.bare):
            out.append(slug_of(named.get(name)) or "?")
        for key, value in given:
            if key == "repositoryNameWithOwner":
                out.append(slug_of(value) or "?")
            elif self.names_place(key, value):
                ids += [v for v in spelled(value) if not NOT_A_PLACE_VALUE.fullmatch(v)]
        ids = list(dict.fromkeys(ids))
        with ThreadPoolExecutor(5) as pool:
            out += [slug or "?" for slug in pool.map(node_slug, ids[:MAX_IDS])]
        return (out or ["?"]) + ["?"] * (len(ids) > MAX_IDS)


def graphql_post(post):
    """Leave out the thread ids, and settle where the request goes. It can write to several repositories, so it only
    counts as private when this folder's repository is, and every place it names can be looked up and is private."""
    request = Request(post)
    post.slug = most_public([*request.places(), post.slug])
    request.drop_targets()


def gh_api(cmd, args, env_repo, state):
    fields = {"-f", "--raw-field", "-F", "--field"}
    flags, rest = options(args, fields | {"-X", "--method", "--input", "-H", "--header", "-q", "--jq", "-t",
                                          "--template", "-p", "--preview", "--cache", "--hostname"})
    method = next((w.text.upper() for f, w in flags if f in ("-X", "--method") and w), None)
    sends = any(f in fields or f == "--input" for f, _ in flags)
    if not rest or (method or ("POST" if sends else "GET")) == "GET" or method == "DELETE" and not sends:
        return
    endpoint = rest[0]
    slug = api_slug(endpoint.text, env_repo, state)
    if endpoint.unknown and endpoint.text.count("/") < 3:
        slug = "?"
    slug, blind = slug or "?", False                                # blind: a GraphQL query that can't be read
    post = Post("gh api " + (method or "POST"), slug, state.cwd)
    for flag, w in flags:
        if flag == "--input" and w:
            text = file_or_stdin(w, cmd, state)
            add_payload(post, text) if text is not None else post.add("the request", None)
        elif flag in fields and w:
            key, _, value = w.text.partition("=")
            post.settings[key] = value
            needed = bool(TEXT_KEYS.search(key))
            blind |= key == "query" and (w.unknown or value.startswith("@") and flag in ("-F", "--field"))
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
        blind = blind and not any(where == "'query'" for where, _ in post.texts) or "the request" in post.unread
        if not blind and not any("mutation" in t for _, t in post.texts):
            return
        post.unread += ["'query'"] * (blind and not post.unread)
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
    url = next((u for u in urls if re.search(r"(?:api|uploads)\.github\.com", u)), None)
    slug = api_slug(url, None, state) if url else None
    if not url or not any(f in data | other for f, _ in flags):
        return
    slug = slug or "?"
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
        if not post.unread and not any("mutation" in t for _, t in post.texts):
            return
        graphql_post(post)
    if repo_settings(post, url):
        state.found.append(post)


# connector tools ---------------------------------------------------------------------------------

READ_ONLY = re.compile(r"(?:^|_)(?:get|list|search|read|view|fetch|find|download|query|browse|status|check)(?:_|$)")


WRITES = re.compile(r"(?:^|_)(?:create|update|add|edit|post|reply|submit|set|write|push|merge|upsert|delete|publish|send)(?:_|$)")
REPO_KEYS = ("repo", "repository", "repo_full_name", "repo_fullname", "repo_slug", "repoFullName")
FOLDERS = ("cwd", "repo_path", "workdir", "working_directory", "workingDirectory", "directory", "path")


def tool_posts(tool, given, cwd):
    """A connector call: one that carries a shell command, or one that writes to a GitHub repository."""
    given_folders = (os.path.join(cwd, given[k]) for k in FOLDERS if isinstance(given.get(k), str) and given[k])
    folder = next(filter(os.path.isdir, given_folders), cwd)
    carried = []
    for key in ("command", "cmd", "script", "commands", "argv", "input", "code"):
        text = given.get(key)
        if isinstance(text, list) and all(isinstance(t, str) for t in text):
            text = "\n".join(text) if key == "commands" else " ".join(map(shlex.quote, text))
        if isinstance(text, str) and (key in ("command", "cmd", "script") or PUBLISHES.search(text)):
            state = State(folder)
            read_command(text, state)
            if key in ("command", "cmd", "script"):
                return state.found
            carried += state.found                                  # its other fields are read too
    action = tool.rsplit("__", 1)[-1]
    if READ_ONLY.search(action) and not WRITES.search(action) and not any(
            re.match(r"\s*mutation\b[^{(]*[{(]", v) for _, v in json_strings(given)):
        return carried
    owner, repo = given.get("owner"), next((given[k] for k in REPO_KEYS if given.get(k)), None)
    if isinstance(repo, str) and (owner or "/" in repo):
        slug = repo if "/" in repo else f"{owner}/{repo}"
    elif re.search(r"git_?(?:commit|push|tag)|commit_|github", tool, re.I):
        if re.search(r"git_?push", tool, re.I) and not re.search("github", tool, re.I):
            state = State(folder)
            where = [str(given.get("remote") or "origin"), str(given["branch"])] if given.get("branch") else [str(given.get("remote") or "")]
            Reader(" ".join(["git push", *(shlex.quote(w) for w in where if w)]), state).read()
            return carried + state.found
        slug = "?" if re.search("github", tool, re.I) else default_slug(folder)
    else:
        return carried
    post = Post(action, slug, cwd)
    for key, value in json_strings(given):
        if key not in ("owner", "sha", *REPO_KEYS, *FOLDERS[:-1]):
            post.add(f"'{key}'", value)
    request = Request(post)
    if len(request.queries) == 1 and "{" in request.bare and "mutation" not in request.bare:
        return carried
    if slug == "?":                                                 # only an id can say where this goes
        post.slug = most_public(request.places())
    else:
        post.slug = most_public([slug, *(p for p in request.places() if p != "?")])
    request.drop_targets()
    if "repositor" in action.lower() and re.search("github", tool, re.I):
        if not isinstance(repo, str) and "create" in action.lower():
            post.slug = NEW_REPO
        post.settings = given
        return carried + [post] if repo_settings(post, "" if post.slug == NEW_REPO else f"repos/{slug}") else carried
    return carried + [post]


# ── deciding ────────────────────────────────────────────────────────────────────────────────────

def added_lines(cwd, args):
    """Run a git command from a Post: ([(where, text)], [(text of added lines, line positions)])."""
    out = git(cwd, *args, timeout=60, whole=True)
    if args[0] == "ls-files":
        files = [f for f in (out or "").split("\0") if f]
        links = [f for f in files if os.path.islink(os.path.join(cwd, f))]          # git keeps where a link leads
        texts = [(f, os.readlink(os.path.join(cwd, f))) for f in links]
        texts += [(f, read_file(os.path.join(cwd, f))) for f in files if f not in links and not is_binary(os.path.join(cwd, f))]
        big = next((f for f, text in texts if text is None), None)
        if big:
            raise Unread(f"{big} is over {MAX_FILE // 1_000_000} MB")
        return texts + [("a file's name", "\n".join(files))] * bool(files), []
    messages, lines, spots, size, name, number, plus = [], [], [], 0, "", 0, "+"
    renamed = None
    for k, chunk in enumerate((out or "").split("\0")):
        if k % 2:                                                   # between two NULs: a message
            head, _, body = chunk.partition("\n")
            people = re.match(r"[^\n]* <[^\n]*>\n[^\n]* <[^\n]*>\n", body)
            if people:
                messages.append((f"the author of {head} (`git commit --amend --reset-author` changes it)", people.group(0)))
                body = body[people.end():]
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
        place = {"public": f"{post.slug} is public", "private": f"{post.slug} is private",
                 "unknown": "couldn't tell " + ("where this goes" if post.slug in (None, "?") else f"whether {post.slug} is public")}[seen]
        if post.tangled:
            stop += [] if stop else [f"{post.action} ({place}): {post.tangled}"]
            continue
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
                if where.startswith("the folder"):
                    line = f"{post.action} ({place}): {where} can't be told. Run the cd on its own first, then the {post.action}"
                    (stop if public and not post.nested else warn).append(line)
                    continue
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
            state = State(cwd)
            read_command(command, state)
            posts = state.found
        stop, warn = judge(posts)
    except Exception as e:  # noqa: BLE001 - never wave text through to a public repository on a crash
        if not (PUBLISHES.search(command) or "github" in tool.lower()):
            return
        places = ["?"] if connector else [default_slug(cwd), *named(command)]
        line = f"the check itself failed ({type(e).__name__}: {e}), so this text was not checked"
        stop, warn = ([line], []) if seen_most(places) != "private" else ([], [line])
    if stop:
        answer(permissionDecision="deny", permissionDecisionReason=(
            "[public-text] Stopped: anyone could read this once it is out.\n" + show(stop) +
            "\nRewrite it without those details and try again. For something in an unpushed commit, amend that commit: "
            "a later commit doesn't remove it from the history. If a match is wrong, ask the user before adding it to "
            ".public-text-allow in that repository. Don't look for another way to send it."))
    elif warn:
        answer(additionalContext="[public-text] Not stopped, but check this before going on:\n" + show(warn))


def scan_files(paths):
    """public-text-strict.py --scan FILE…: the same check on files, by hand or from a script. Exit 1 on a match."""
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
