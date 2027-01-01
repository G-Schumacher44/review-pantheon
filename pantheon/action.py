"""pantheon.action — the review half of the GitHub Action (action.yml).

Reads the pull request from the event file GitHub wrote, reviews it, and leaves two things behind: a
comment in a file, and a color in the step's outputs. It never gets a GitHub token. The step after it, which
has one, posts the file and calls no model.

action.yml runs this file by its absolute path as ``python3 -I``, so nothing in the repo under review can
take the place of a module.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import tempfile

if __name__ == "__main__":  # `python3 -I` leaves this file's own folder off the path
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pantheon import git, render, review, reviewer
from pantheon.review import Change, ReviewError, Settings

_FULL_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

MAX_COMMENT_CHARS = 60_000  # GitHub takes 65,536, and the counsel banner is added to this

COUNSEL_BANNER = """\
> **🔭 review-pantheon counsel — advisory, not a gate.**
> The three verdicts below are for the author to weigh, not a required check. This run can't fail your CI and
> doesn't change any gate's result, whatever color they show.

"""


def _setting(name: str, default: str = "") -> str:
    return os.environ.get(f"PANTHEON_{name}", default).strip()


def _dig(value: object, *keys: str) -> object:
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _sha(event: object, *keys: str) -> str:
    value = _dig(event, *keys)
    if not isinstance(value, str) or not _FULL_SHA.match(value):
        raise ReviewError(f"the event has no usable commit id at {'.'.join(keys)}")
    return value


def _tip(repo: str, branch: object) -> str:
    """The newest commit of a branch of the repo. It comes from the checkout, as in the CLI."""
    if not isinstance(branch, str) or not branch:
        raise ReviewError("the event doesn't say which branch to compare with")
    try:
        return review.commit_id(repo, f"refs/remotes/origin/{branch}")
    except ReviewError as e:
        raise ReviewError(
            f"origin/{branch} isn't in this checkout. Set fetch-depth: 0 on the actions/checkout step"
        ) from e


def _fork(repo: str, base: str, head: str, branch: object) -> str:
    fork = review.fork_point(repo, base, head)
    if fork == head:
        raise ReviewError(f"there is nothing to review: every commit here is already on {branch}")
    return fork


def pull_request_change(event: object, repo: str, name: str) -> Change:
    branch = _dig(event, "pull_request", "base", "ref")
    base = _tip(repo, branch)
    head = review.commit_id(repo, _sha(event, "pull_request", "head", "sha"))
    return Change(
        repo=repo,
        name=name,
        head=head,
        fork=_fork(repo, base, head, branch),
        base=base,
        base_branch=str(branch),
        number=str(_dig(event, "pull_request", "number") or ""),
        title=str(_dig(event, "pull_request", "title") or ""),
        body=str(_dig(event, "pull_request", "body") or ""),
    )


def dispatched_change(event: object, repo: str, name: str) -> Change:
    """Counsel started by hand, on a branch. The base is the default branch: its tip for the rules, and the
    fork point for the diff."""
    branch = _dig(event, "repository", "default_branch")
    base = _tip(repo, branch)
    head = review.commit_id(repo, "HEAD")
    return Change(
        repo=repo,
        name=name,
        head=head,
        fork=_fork(repo, base, head, branch),
        base=base,
        base_branch=str(branch),
        branch=os.environ.get("GITHUB_REF_NAME", "") or "(unnamed)",
    )


def from_a_fork(event: object, name: str) -> bool:
    """Also true when the fork has since been deleted."""
    return _dig(event, "pull_request") is not None and _dig(event, "pull_request", "head", "repo", "full_name") != name


def review_event(agents: list[str], git_home: str) -> tuple[str, str, str]:
    """The result in full, as a comment that GitHub accepts, and the overall color."""
    name = os.environ.get("GITHUB_REPOSITORY", "")
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            event = json.load(fh)
        workspace = os.environ.get("GITHUB_WORKSPACE") or os.getcwd()
        git.trust(workspace, git_home)
        repo = git.repo_root(workspace)
    except (KeyError, OSError, ValueError, git.GitError) as e:
        raise ReviewError(f"could not read the event or find a checkout. Does actions/checkout run first? ({e})") from e
    settings = Settings(
        rules_file=_setting("RULES_FILE", review.DEFAULT_RULES_FILE),
        spec_file=_setting("SPEC_FILE", review.DEFAULT_SPEC_FILE),
        model=_setting("MODEL"),
        personas_path=_setting("PERSONAS_PATH"),
        timeout=review.timeout_from_env(),
        claude=_setting("CLAUDE"),
    )
    if not settings.claude:
        raise ReviewError("Claude Code wasn't installed")
    pull_request = _dig(event, "pull_request") is not None
    change = (pull_request_change if pull_request else dispatched_change)(event, repo, name)
    if from_a_fork(event, name):
        why = "pull requests from forks aren't reviewed: see 'Fork pull requests' in SECURITY.md"
        result = review.Result(agents, {agent: review.unverified(why) for agent in agents})
    else:
        result = review.run(change, settings, agents)
    return review.comment(change, result), review.comment(change, result, limit=MAX_COMMENT_CHARS), result.color


def _print_quietly(text: str) -> None:
    """To the job's log, with GitHub's ``::command::`` lines switched off: the text quotes a pull request."""
    word = secrets.token_hex(16)
    print(f"::stop-commands::{word}\n{text}\n::{word}::", flush=True)


def main() -> int:
    reviewer.stop_cleanly_on_signals()
    counsel = _setting("MODE", "gate") == "counsel"
    try:
        agents = list(review.COUNSEL_AGENTS) if counsel else review.parse_agents(_setting("AGENTS"))
        if _setting("EXECUTION", "readonly") not in ("", "readonly"):
            print(
                "::warning::review-pantheon: the 'execution' input has no effect since 0.6.0. Every review is "
                "read-only. You can remove the line."
            )
        with tempfile.TemporaryDirectory(prefix="pantheon-git-", dir=os.environ.get("RUNNER_TEMP") or None) as folder:
            try:
                full, text, color = review_event(agents, folder)
            finally:
                git.use_home(None)
    except ReviewError as e:
        message = " ".join(str(e).split())
        print(f"::error::review-pantheon: {message}")
        if not counsel:
            return 1
        # Counsel is advice, so it says that it couldn't give any and fails nothing.
        data = {agent: review.unverified(message) for agent in review.COUNSEL_AGENTS}
        full = text = render.render_comment("", list(review.COUNSEL_AGENTS), data)
        color = "unverified"
    if counsel:
        text = COUNSEL_BANNER + text
    path = os.path.join(os.environ.get("RUNNER_TEMP") or review.TEMP_DIRS[0], "pantheon-comment.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    _print_quietly(full)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"color={color}\ncomment_file={path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
