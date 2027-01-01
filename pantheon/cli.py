"""pantheon.cli — ``pantheon gate --branch`` and ``pantheon counsel --branch``.

Works out what is being reviewed from local git, reads the settings from the base branch, and hands over
to :mod:`pantheon.review`. Prints the verdict and posts nothing. docs/CLI.md is the reference.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

from pantheon import __version__, git, review, reviewer
from pantheon.review import Change, ReviewError, Settings, note

__all__ = ["main"]

_BRANCH = re.compile(r"^[A-Za-z0-9._/-]+$")
_CONF_LINE = re.compile(r"^([a-z_]+)=(.*)$")


def _git(repo: str | None, *args: str) -> str | None:
    """git's answer as text, or ``None`` if it said no."""
    try:
        result = git.run_git(args, cwd=repo)
    except git.GitError as e:
        raise ReviewError(str(e)) from e
    return result.stdout.decode("utf-8", "replace").strip() if result.returncode == 0 else None


# --- What is under review ------------------------------------------------------------------------------


def branch_change(repo: str, base_branch: str, commit: str | None = None) -> Change:
    """The checked-out branch, or ``commit``, against ``origin/<base_branch>``.

    The base branch supplies the rules, so it is the one typed, or else the remote's own default, and never
    something a file on the branch under review says. The rules come from its tip and not from the fork
    point: a branch older than a rule is still held to it."""
    if not base_branch:
        remote = _git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD") or ""
        if not remote.startswith("origin/"):
            raise ReviewError(
                "this clone doesn't know the remote's default branch. Name the base with `--branch <BASE>`, or look "
                "it up once with `git remote set-head origin --auto`"
            )
        base_branch = remote[len("origin/") :]
    if not _BRANCH.match(base_branch):
        raise ReviewError(f"'{base_branch}' isn't a branch name this can use")
    remote_ref = f"refs/remotes/origin/{base_branch}"
    if _git(repo, "rev-parse", "--verify", "--quiet", remote_ref) is None:
        raise ReviewError(
            f"origin/{base_branch} isn't here. Fetch it first (`git fetch origin {base_branch}`), or name another "
            "base with `--branch <BASE>`"
        )
    if commit == "":  # an unset variable in a script, and no reason to review something else
        raise ReviewError("--commit needs a commit")
    head = review.commit_id(repo, commit or "HEAD")
    base = review.commit_id(repo, remote_ref)
    fork = review.fork_point(repo, base, head)
    if fork == head:
        raise ReviewError(
            f"there is nothing to review: {commit or 'HEAD'} has no commit that isn't on origin/{base_branch}"
            + ("" if commit else ". This reviews commits, so commit your work first")
        )
    uncommitted = not commit and _git(
        repo, *git.filters_off(repo), "status", "--porcelain", "--ignore-submodules=dirty"
    )
    if uncommitted:
        note(
            f"warning: {len(uncommitted.splitlines())} uncommitted change(s) here. This reviews commits up to "
            f"{head[:8]}, so they aren't covered"
        )
    branch = "" if commit else _git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "HEAD"
    return Change(
        repo=repo,
        name=os.path.basename(repo),
        head=head,
        fork=fork,
        base=base,
        base_branch=base_branch,
        branch=f"(no branch, at {head[:8]})" if branch in ("", "HEAD") else branch,
    )


# --- gate.conf ----------------------------------------------------------------------------------------


def parse_conf(text: str) -> dict[str, str]:
    """``key=value`` lines. Anything else is skipped, and nothing is evaluated."""
    return {m[1]: m[2] for line in text.splitlines() if (m := _CONF_LINE.match(line))}


def load_conf(change: Change) -> dict[str, str]:
    """gate.conf as the base branch has it. The copy on the branch under review is never read."""
    conf = parse_conf(review.pinned_text(change, "gate.conf") or "")
    provider = conf.get("provider", "")
    if provider not in ("", "claude"):
        raise ReviewError(
            f"gate.conf on {change.base_branch} asks for provider={provider}. Reviews run on Claude Code only since "
            "0.6.0, because the other tools can't be limited to reading this repo. Set provider=claude or remove "
            "the line"
        )
    if conf.get("execution", "") not in ("", "readonly"):
        note(f"gate.conf's execution={conf['execution']} has no effect: every review is read-only since 0.6.0")
    if conf.get("base_branch", ""):
        note(
            f"gate.conf's base_branch={conf['base_branch']} has no effect since 0.6.0. This compares with "
            f"origin/{change.base_branch}. To choose the base, use `--branch <BASE>`"
        )
    return conf


# --- Commands -----------------------------------------------------------------------------------------


def _refuse_removed(args: argparse.Namespace) -> None:
    if args.pr is not None:
        raise ReviewError(
            "--pr was removed in 0.6.0. To review a pull request here, fetch it and name its commit:\n"
            "  git fetch origin && git fetch origin +pull/42/head:refs/pantheon/42 &&\n"
            "    pantheon gate --branch main --commit refs/pantheon/42\n"
            "42 stands for its number, and main for the branch it goes into.\n"
            "To review every pull request, use the GitHub Action (docs/SETUP.md)"
        )
    if args.provider not in ("", "claude"):
        raise ReviewError(
            f"--provider {args.provider} isn't available. Reviews run on Claude Code only since 0.6.0, because the "
            "other tools can't be limited to reading this repo"
        )
    if args.execution not in ("", "readonly"):
        raise ReviewError(
            f"--execution {args.execution} isn't available. Every review is read-only since 0.6.0: reviewers can read "
            "the change and the repo's commits, and run nothing"
        )


def run_gate(args: argparse.Namespace, panel: tuple[str, ...] = ()) -> int:
    _refuse_removed(args)
    if args.branch is None:
        raise ReviewError(
            "say what to review: --branch [BASE] compares the current branch, or the --commit you name, with "
            "origin/BASE"
        )
    if args.agents and not panel:
        review.parse_agents(args.agents)
    timeout = review.timeout_from_env()
    try:
        repo = git.repo_root()
    except git.GitError as e:
        raise ReviewError(f"can't tell which repository to review: {e}") from e
    change = branch_change(repo, args.branch, args.commit)
    conf = load_conf(change)
    agents = list(panel) or review.parse_agents(args.agents or conf.get("agents", review.DEFAULT_AGENTS))
    settings = Settings(
        rules_file=conf.get("rules_file", review.DEFAULT_RULES_FILE),
        spec_file=conf.get("spec_file", review.DEFAULT_SPEC_FILE),
        model=conf.get("model", ""),
        timeout=timeout,
    )
    result = review.run(change, settings, agents, dry_run=args.dry_run)
    note(f"{change.branch} against origin/{change.base_branch}. The verdict is below, and nothing is posted:")
    sys.stdout.write(review.comment(change, result))
    return 0 if args.dry_run or result.color in ("green", "yellow") else 1


_EPILOG = """\
Reviewers can read the change and the repo's commits, and nothing else. They have no shell and can't change
a file. Uncommitted work isn't reviewed.

Exit codes:
  0  green or yellow, and --dry-run
  1  red or unverified, or the review couldn't start
  2  a mistake in the command line

gate.conf at the repo root can set agents, model, rules_file and spec_file. It is read from the base branch,
never from the branch under review.

Reference: docs/CLI.md
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pantheon",
        description="AI review of a branch before it becomes a pull request.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, about in (
        ("gate", "Review the current branch and say whether it is ready."),
        ("counsel", "Get advice on the current branch from Socrates, Diogenes and Plato."),
    ):
        command = commands.add_parser(
            name,
            help=about,
            description=about,
            epilog=_EPILOG,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        command.add_argument(
            "--branch",
            nargs="?",
            const="",
            metavar="BASE",
            help="Review the current branch against origin/BASE. BASE is the remote's default branch if left out.",
        )
        command.add_argument(
            "--commit",
            metavar="COMMIT",
            help="Review COMMIT and what led to it, not the current branch. Nothing is checked out.",
        )
        if name == "gate":
            command.add_argument(
                "--agents", default="", help='The agents to run, like "artemis" (default: gate.conf, then both twins).'
            )
        else:
            command.set_defaults(agents="")
        command.add_argument("--dry-run", action="store_true", help="Prepare everything and call no model.")
        # Removed in 0.6.0, and still known so that they get an explanation.
        for flag in ("--pr", "--provider", "--execution"):
            command.add_argument(flag, default=None if flag == "--pr" else "", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    reviewer.stop_cleanly_on_signals()
    try:
        return run_gate(args, review.COUNSEL_AGENTS if args.command == "counsel" else ())
    except ReviewError as e:
        note(f"{e}\nNothing was reviewed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
