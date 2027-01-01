"""The consumer-facing workflow shape is a security control, not a style preference.

Both documented install paths (``examples/review-gate.yml`` = Way C, and the workflow
``install.sh`` generates = Way A) carry three properties that keep a consumer's run safe: the plain
``pull_request`` trigger, least-privilege permissions, and a checkout that does not persist credentials.

``tests/test_action.py`` covers action.yml itself.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _way_c() -> str:
    return (ROOT / "examples" / "review-gate.yml").read_text(encoding="utf-8")


def _way_a() -> str:
    """The workflow install.sh writes into a consumer repo, extracted from its heredoc."""
    text = (ROOT / "install.sh").read_text(encoding="utf-8")
    # The generated workflow is the heredoc body written to $workflow_tmp. Anchored on the
    # workflow's own `name:` key so a change to surrounding shell can't silently make this
    # test read the wrong span (an empty/short span would make every assertion below vacuous).
    start = text.index("\nname: review-pantheon\n")
    end = text.index("\nEOF", start)
    body = text[start:end]
    assert "actions/checkout" in body and "on:" in body, (
        "extracted install.sh workflow span looks wrong — assertions would be vacuous"
    )
    return body


def _both() -> list[tuple[str, str]]:
    return [("Way C (examples/review-gate.yml)", _way_c()), ("Way A (install.sh)", _way_a())]


def test_trigger_is_plain_pull_request() -> None:
    """`pull_request` must be the ONLY trigger, not merely one of them.

    Same shape the permissions check had: asserting the wanted key is *present* lets any
    additional key through. A stub that keeps `pull_request:` and adds `push:` or
    `workflow_dispatch:` would pass a presence check, but those events carry no
    `github.event.pull_request`, which every step of action.yml reads its PR number and
    base/head SHAs from — so the action fails partway through rather than not running.
    """
    for name, body in _both():
        block = re.search(r"^on:\s*$(.*?)(?=^\S|\Z)", body, re.M | re.S)
        assert block, f"{name}: no top-level 'on:' block found"

        # Top-level event keys are the ones indented exactly one level; anything deeper
        # (a `types:` list, for instance) belongs to the event above it.
        events = re.findall(r"^  ([A-Za-z_]+):", block.group(1), re.M)
        assert events == ["pull_request"], (
            f"{name}: 'on:' must declare exactly ['pull_request'], found {events} — other "
            "events invoke action.yml without github.event.pull_request, which every step "
            "reads the PR number and base/head SHAs from"
        )


def test_unsafe_triggers_appear_nowhere() -> None:
    """pull_request_target / workflow_run give untrusted fork content base-repo secrets."""
    for name, body in _both():
        for unsafe in ("pull_request_target", "workflow_run"):
            assert unsafe not in body, f"{name}: unsafe trigger '{unsafe}' present"


def test_permissions_are_least_privilege() -> None:
    """Exact mapping, not a denylist.

    An earlier form asserted the two expected grants were present and blacklisted four
    specific over-broad ones — so a NEW grant (`issues: write`, `checks: write`, anything
    unanticipated) sailed through the very test introduced to prevent token-scope drift.
    A least-privilege check has to be an allowlist: parse the block and require it to
    contain exactly the two grants the gate needs, and nothing else.
    """
    expected = {"contents": "read", "pull-requests": "write"}

    for name, body in _both():
        block = re.search(r"^permissions:\s*$(.*?)(?=^\S|\Z)", body, re.M | re.S)
        assert block, f"{name}: no top-level 'permissions:' block found"

        granted: dict[str, str] = {}
        for line in block.group(1).splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            m = re.match(r"^\s+([A-Za-z-]+):\s*([A-Za-z-]+)\s*$", line)
            assert m, f"{name}: unparsed line in permissions block: {line!r}"
            granted[m.group(1)] = m.group(2)

        assert granted == expected, (
            f"{name}: permissions must be exactly {expected}, found {granted} — the gate needs "
            "contents:read to diff and pull-requests:write to post its verdict, and nothing "
            "more; any additional grant widens what a compromised run could reach"
        )


def test_checkout_does_not_persist_credentials() -> None:
    """EVERY checkout step, not "the file mentions it somewhere".

    A presence check passes as soon as one occurrence is right. A second `actions/checkout` added
    without the option would write the workflow token into `.git/config`. Parse the steps and require
    it on each one.
    """
    for name, body in _both():
        # Split on step boundaries ("- uses:" / "- name:" at list-item indentation).
        steps = re.split(r"^\s+-\s+(?=uses:|name:)", body, flags=re.M)
        checkouts = [st for st in steps if re.search(r"uses:\s*actions/checkout", st)]
        assert checkouts, f"{name}: no actions/checkout step found"

        for idx, step in enumerate(checkouts):
            assert re.search(r"^\s*persist-credentials:\s*false\s*$", step, re.M), (
                f"{name}: actions/checkout step #{idx + 1} does not set "
                "persist-credentials: false — that checkout writes the workflow token into "
                ".git/config, where any later step can read it"
            )


def test_consumer_stubs_reference_this_action() -> None:
    """Sanity anchor: if a stub stopped invoking review-pantheon, every assertion above
    would still pass while testing a workflow that no longer runs the gate."""
    for name, body in _both():
        assert "review-pantheon@" in body, f"{name}: does not invoke review-pantheon"


def test_the_release_keeps_its_order_and_its_checks() -> None:
    text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    jobs = dict(re.findall(r"^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)", text[text.index("\njobs:\n") :], re.M | re.S))
    assert list(jobs) == ["test", "build-and-publish", "publish-pypi"]
    assert "needs: test\n" in jobs["build-and-publish"] and "needs: build-and-publish\n" in jobs["publish-pypi"]
    assert re.search(r"^    environment: pypi$|^      name: pypi$", jobs["publish-pypi"], re.M)
    for check in ("strict vX.Y.Z", "merge-base --is-ancestor", 'PYPROJECT_VERSION"'):
        assert check in jobs["test"], check
    for action in re.findall(r"^ +(?:- )?uses: (\S+)", text, re.M):
        assert re.search(r"@[0-9a-f]{40}$", action), action
