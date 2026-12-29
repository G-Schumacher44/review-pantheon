"""tests/test_gate_coverage.py — what the gate counts as reviewed, what it posts, and where the
installer writes. Each test drives the real script or function.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from pantheon import cli, render, state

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
    for name in ("pantheon/cli.py", "pantheon/specs.py", "action.yml", "action/lib/decide.sh"):
        listings = [
            line
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
            if "--name-only" in line and re.search(r"\bdiff\b", line) and not line.lstrip().startswith("#")
        ]
        assert listings and all("--no-renames" in line for line in listings), f"{name}: {listings}"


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


class _Launched(Exception):
    pass


def test_a_follow_up_is_checked_against_the_files_in_its_own_range(tmp_path: Path, monkeypatch) -> None:
    """The PR changes a.py and b.py, then puts a.py back. The follow-up shows only a.py, which the PR
    as a whole no longer touches."""
    origin, repo = tmp_path / "origin", tmp_path / "repo"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "a.py").write_text("one\n")
    (origin / "b.py").write_text("one\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "base")
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    _git(origin, "checkout", "-q", "-b", "change")
    (origin / "a.py").write_text("two\n")
    (origin / "b.py").write_text("two\n")
    _git(origin, "commit", "-qam", "change both")
    seen = _git(origin, "rev-parse", "HEAD")
    (origin / "a.py").write_text("one\n")
    _git(origin, "commit", "-qam", "put a.py back")
    head = _git(origin, "rev-parse", "HEAD")
    _git(origin, "update-ref", "refs/pull/42/head", head)
    entry = {"reviewed_sha": seen, "agents": ["artemis", "apollo"]}
    (repo / ".review-gate-state.json").write_text(json.dumps({"42": entry}))

    pr = {"number": 42, "title": "t", "body": "", "headRefName": "change", "baseRefName": "main", "headRefOid": head}
    real_run = cli._run

    def run(argv, **kwargs):
        if argv[0] == "gh":
            return subprocess.CompletedProcess(argv, 0, json.dumps(pr), "")
        return real_run(argv, **kwargs)

    def launch(*args, **kwargs):
        raise _Launched(next(a for a in [*args, *kwargs.values()] if isinstance(a, cli.GateContext)))

    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli, "_run", run)
    monkeypatch.setattr(cli, "_require_bin", lambda name: None)
    monkeypatch.setattr(cli, "_run_agent", launch)
    with pytest.raises(_Launched) as launched:
        cli.run_gate(cli.build_parser().parse_args(["gate", "--pr", "42"]))
    context = launched.value.args[0]
    assert context.diff_range.startswith(seen)
    assert context.changed_files == ["a.py"]


def _launched_with(tmp_path: Path, monkeypatch, *flags: str, conf: str = "", branch_conf: str = "") -> cli.GateContext:
    """The context a ``--branch`` review hands its agents, with ``conf`` as the base's gate.conf and
    ``branch_conf`` as the branch's own."""
    tmp_path.mkdir(exist_ok=True)
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("one\n")
    (tmp_path / "gate.conf").write_text(conf)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "change")
    (tmp_path / "a.py").write_text("two\n")
    (tmp_path / "gate.conf").write_text(branch_conf or conf)
    _git(tmp_path, "commit", "-qam", "change")

    def launch(*args, **kwargs):
        raise _Launched(next(a for a in args if isinstance(a, cli.GateContext)))

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_require_bin", lambda name: None)
    monkeypatch.setattr(cli, "_run_agent", launch)
    with pytest.raises(_Launched) as launched:
        cli.run_gate(cli.build_parser().parse_args(["gate", "--branch", "main", *flags]))
    return launched.value.args[0]


@pytest.mark.parametrize("provider", ["codex", "gemini", "cursor"])
@pytest.mark.parametrize("named_in", ["flag", "gate.conf"])
def test_a_lane_without_limits_runs_only_when_trusted_is_typed(
    provider: str, named_in: str, tmp_path: Path, monkeypatch, capsys
) -> None:
    flags = ["--provider", provider] if named_in == "flag" else []
    conf = "execution=trusted\n" + ("" if flags else f"provider={provider}\n")
    with pytest.raises(cli.GateError, match="--execution trusted"):
        _launched_with(tmp_path / "refused", monkeypatch, *flags, conf=conf)
    context = _launched_with(tmp_path / "typed", monkeypatch, *flags, "--execution", "trusted", conf=conf)
    assert context.execution_tier == "trusted"
    assert "not limited to this repo" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("conf", "branch_conf", "flags", "tier", "noted"),
    [
        ("", "", [], "readonly", False),
        ("execution=trusted\n", "", [], "readonly", True),
        ("", "execution=trusted\n", [], "readonly", False),
        ("", "", ["--execution", "trusted"], "trusted", False),
    ],
    ids=["default", "asked for by the base", "asked for by the change", "typed"],
)
def test_only_a_typed_flag_lifts_the_limits(
    conf: str, branch_conf: str, flags: list[str], tier: str, noted: bool, tmp_path: Path, monkeypatch, capsys
) -> None:
    context = _launched_with(tmp_path, monkeypatch, *flags, conf=conf, branch_conf=branch_conf)
    assert context.execution_tier == tier
    assert bool(context.files_root) is (tier == "readonly")
    assert ("asks for execution=trusted" in capsys.readouterr().err) is noted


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
