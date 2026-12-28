"""tests/test_gate_coverage.py — what the gate counts as reviewed, what it posts, and where the
installer writes. Each test drives the real script or function.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from pantheon import render, state

ROOT = Path(__file__).resolve().parent.parent
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# --- the `agents` input -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "agents", ["artemis apollo", "artemis\napollo\n", "\n  artemis\n\n  apollo", "artemis\tapollo"]
)
def test_every_listed_agent_counts(agents: str, tmp_path: Path) -> None:
    output = tmp_path / "output"
    env = {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "POST_COMMENT": "false",
        "HEAD_SHA": "deadbeefcafe",
        "ARTEMIS_COLOR": "green",
        "ARTEMIS_VERDICT": "SHIP",
        "APOLLO_COLOR": "red",
        "APOLLO_VERDICT": "HOLD",
        "APOLLO_TOP": "real blocker",
    }
    proc = subprocess.run(
        ["bash", str(ROOT / "action/lib/combine_verdicts.sh"), agents],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "overall_color=red" in output.read_text()
    assert "real blocker" in proc.stdout


# --- docs-only detection ----------------------------------------------------------------------


def _docs_check_script() -> str:
    """The `Detect docs-only diff` step's own shell, dedented out of action.yml."""
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    step = text[text.index("- name: Detect docs-only diff") :]
    body = step[step.index("run: |\n") + len("run: |\n") :]
    lines = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 8):
            break
        lines.append(line[8:])
    return "\n".join(lines)


@pytest.mark.parametrize(
    ("dest", "expected"),
    [("docs/auth_check.py", "false"), (None, "true")],
    ids=["code-moved-into-docs", "real-docs-edit"],
)
def test_moving_code_into_docs_is_not_docs_only(dest: str | None, expected: str, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir()
    _git(tmp_path, "init", "-q", str(repo))
    (repo / "src/auth_check.py").write_text("def allowed(user):\n    return user.is_admin\n" * 5)
    (repo / "docs/guide.md").write_text("guide\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    if dest:
        _git(repo, "mv", "src/auth_check.py", dest)
    else:
        (repo / "docs/guide.md").write_text("better guide\n")
    _git(repo, "commit", "-qam", "change")
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-c", _docs_check_script()],
        cwd=repo,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "BASE_SHA": base,
            "HEAD_SHA": _git(repo, "rev-parse", "HEAD"),
        },
        check=True,
    )
    assert output.read_text().strip() == f"docs_only={expected}"


def test_the_cli_and_the_action_list_changed_files_the_same_way() -> None:
    cli = (ROOT / "pantheon/cli.py").read_text(encoding="utf-8")
    assert '["diff", "--no-renames", "--name-only", diff_range]' in cli
    assert not re.search(r'\["diff", "--name-only"', cli)


# --- follow-up state --------------------------------------------------------------------------


def test_a_counsel_pass_does_not_count_as_a_gate_pass(tmp_path: Path) -> None:
    path = str(tmp_path / ".review-gate-state.json")
    assert state.update_state("green", "42", "abc", path, str(tmp_path), ["socrates", "diogenes", "plato"])
    recorded = state.load_state(path)
    assert state.reviewed_sha_for(recorded, "42", ["artemis", "apollo"]) is None
    assert state.reviewed_sha_for(recorded, "42", ["socrates", "diogenes", "plato"]) == "abc"


def test_a_partial_panel_does_not_count_for_the_full_one(tmp_path: Path) -> None:
    path = str(tmp_path / ".review-gate-state.json")
    assert state.update_state("yellow", "42", "abc", path, str(tmp_path), ["artemis"])
    recorded = state.load_state(path)
    assert state.reviewed_sha_for(recorded, "42", ["artemis", "apollo"]) is None
    assert state.reviewed_sha_for(recorded, "42", ["artemis"]) == "abc"


@pytest.mark.parametrize("entry", [{"reviewed_sha": "abc"}, {"reviewed_sha": "abc", "agents": "artemis apollo"}])
def test_an_entry_that_does_not_list_its_agents_gets_a_full_review(entry: dict) -> None:
    assert state.reviewed_sha_for({"42": entry}, "42", ["artemis", "apollo"]) is None


# --- the posted comment ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "![x](https://example.com/x.png)",
        "[click me](https://example.com/)",
        "![x][ref]",
        "[ref]: https://example.com/",
    ],
)
def test_model_text_cannot_embed_an_image_or_a_disguised_link(text: str) -> None:
    out = render.sanitize_inline(text)
    for live in ("![", "](", "][", "]:"):
        assert live not in out


def test_brackets_in_an_ordinary_path_are_left_alone() -> None:
    assert render.sanitize_inline("app/[id]/page.tsx") == "app/[id]/page.tsx"


# --- install.sh ------------------------------------------------------------------------------


@pytest.mark.parametrize("link", [".github", ".gitignore", "REVIEW_RULES.md", ".claude", ".github/review-agents"])
@pytest.mark.parametrize("dangling", [False, True])
def test_install_does_not_write_through_a_symlink_out_of_the_repo(link: str, dangling: bool, tmp_path: Path) -> None:
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    (repo / link).parent.mkdir(parents=True)
    outside.mkdir()
    is_file = link in (".gitignore", "REVIEW_RULES.md")
    destination = outside / "destination"
    if not dangling:
        destination.write_text("mine\n") if is_file else destination.mkdir()
    (repo / link).symlink_to(destination)
    proc = subprocess.run(
        ["bash", str(ROOT / "install.sh"), str(repo), "--claude"],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")},
        capture_output=True,
        text=True,
        check=False,
    )
    if dangling:
        assert not destination.exists()
    elif is_file:
        assert destination.read_text() == "mine\n"
    else:
        assert list(destination.iterdir()) == []
    # A REVIEW_RULES.md that exists and differs is left alone and reported; every other case stops.
    if not (link == "REVIEW_RULES.md" and not dangling):
        assert proc.returncode != 0
        assert "refusing to write" in proc.stderr + proc.stdout
