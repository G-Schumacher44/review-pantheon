"""pantheon.git — how this package runs git.

One place, so every call gets the same treatment: git comes from a fixed list of system folders, never
from ``PATH``; the environment is built from nothing; and settings that make git start another program
are switched off. A repo under review can influence ``PATH``, the environment and its own config, so
none of the three is trusted.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence

try:
    import pwd
except ImportError:  # Windows, which this package doesn't support
    pwd = None  # type: ignore[assignment]

TRUSTED_BIN_DIRS: tuple[str, ...] = ("/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin")

# `diff.external` has no off switch here: an empty value makes git run a program with no name. Every
# diff in this package passes --no-ext-diff and --no-textconv instead.
_OVERRIDES: tuple[str, ...] = (
    "core.fsmonitor=false",
    "core.hooksPath=/dev/null",
    "core.pager=cat",
    "core.editor=true",
    "log.showSignature=false",
    "gc.auto=0",
    "maintenance.auto=false",
    # A bare repository is only ever a folder of files here, never the repo that a review runs in.
    "safe.bareRepository=explicit",
    # Nothing here needs another machine. An object that a partial clone left out is an error.
    "protocol.allow=never",
    "diff.orderFile=/dev/null",
    # Read the commits themselves.
    "core.commitGraph=false",
)


class GitError(Exception):
    """git is missing, failed or took too long."""


def trusted_executable(name: str) -> str | None:
    for directory in TRUSTED_BIN_DIRS:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def real_home_dir() -> str | None:
    """The account's home folder from the system's user database. ``HOME`` can be set by anything that
    runs before this package, a repo's own ``.envrc`` included."""
    if pwd is None:
        return None
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError):
        return None


def clean_env() -> dict[str, str]:
    env = {
        "PATH": os.pathsep.join(TRUSTED_BIN_DIRS),
        "GIT_PAGER": "cat",
        "PAGER": "cat",
        "GIT_EDITOR": "true",
        "GIT_SEQUENCE_EDITOR": "true",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": "/dev/null/none",  # no grafts
        "GIT_TERMINAL_PROMPT": "0",
    }
    folder = _home or real_home_dir()
    if folder:
        env["HOME"] = folder
    return env


_home: str | None = None


def home() -> str | None:
    return _home


def use_home(folder: str | None) -> None:
    global _home
    _home = folder


def trust(repo: str, folder: str) -> None:
    """Lets git work in a repository that another account owns, as a checkout in a job container is. Older
    versions of git take this from the settings in the home folder and nowhere else, so ``folder`` becomes
    that. Only the action does this, for its own workspace."""
    paths = {os.path.abspath(repo), os.path.realpath(repo)}
    quoted = (path.replace("\\", "\\\\").replace('"', '\\"') for path in sorted(paths))
    with open(os.path.join(folder, ".gitconfig"), "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write("[safe]\n" + "".join(f'\tdirectory = "{path}"\n' for path in quoted))
    use_home(folder)


def command(args: Sequence[str]) -> list[str]:
    git = trusted_executable("git")
    if git is None:
        raise GitError(f"git not found in {', '.join(TRUSTED_BIN_DIRS)} (PATH is not consulted)")
    return [
        git,
        *(word for pair in _OVERRIDES for word in ("-c", pair)),
        *args,
    ]


def run_git(
    args: Sequence[str], cwd: str | None = None, timeout: float | None = None, stdin: bytes = b""
) -> subprocess.CompletedProcess:
    """Runs git and returns the finished process, whatever its exit code. Output is bytes."""
    return subprocess.run(command(args), cwd=cwd, env=clean_env(), input=stdin, capture_output=True, timeout=timeout)


def output(args: Sequence[str], cwd: str | None = None, timeout: float | None = None, stdin: bytes = b"") -> bytes:
    """git's output, or :class:`GitError`."""
    try:
        result = run_git(args, cwd=cwd, timeout=timeout, stdin=stdin)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} took longer than {timeout:.0f} seconds") from None
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise GitError(f"git {args[0]} failed" + (f": {detail[-1]}" if detail else ""))
    return result.stdout


def repo_root(start: str | None = None) -> str:
    """The repository that ``start`` (default: the current folder) is in: the nearest folder up from there
    with a ``.git``. If git names another one, this stops, since a review's settings come from the repo."""
    here = os.path.abspath(start or os.getcwd())
    root = output(["rev-parse", "--show-toplevel"], cwd=here).decode("utf-8", "surrogateescape").removesuffix("\n")
    nearest = here
    while not os.path.lexists(os.path.join(nearest, ".git")):
        above = os.path.dirname(nearest)
        if above == nearest:
            raise GitError(f"git takes {root} for the repository, but no folder above {here} has a .git")
        nearest = above
    if not os.path.isdir(root) or not os.path.samefile(nearest, root):
        raise GitError(
            f"git takes {root} for the repository, but the nearest .git is in {nearest}. Start from its root"
        )
    return root


def outer_repos(repo: str) -> list[str]:
    """The repositories that hold ``repo`` as a submodule, nearest first."""
    found: list[str] = []
    while len(found) < 20:
        try:
            above = output(["rev-parse", "--show-superproject-working-tree"], cwd=found[-1] if found else repo)
        except (GitError, OSError):
            break
        folder = above.decode("utf-8", "surrogateescape").removesuffix("\n")
        if not folder:
            break
        found.append(folder)
    return found


def filters_off(repo: str) -> list[str]:
    """Options that keep ``git status`` from starting the filter programs in this user's settings. Which files
    one runs on is up to ``.gitattributes``, so up to the repo."""
    result = run_git(["config", "--name-only", "-z", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$"], cwd=repo)
    keys = {key.decode("utf-8", "surrogateescape") for key in result.stdout.split(b"\0") if key}
    off = [f"{key}=" for key in sorted(keys)] + [
        f"{name}.required=false" for name in {k.rpartition(".")[0] for k in keys}
    ]
    return [word for pair in off for word in ("-c", pair)]
