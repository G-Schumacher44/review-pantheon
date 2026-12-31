"""pantheon.evidence — an approval stands only if the run shows the change was opened.

The two cases that matter look identical in the verdict object: a real clean review with nothing
to report, and an approval from an agent that never looked. Message shapes below are the ones
`claude -p --output-format json --verbose` prints.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pantheon import evidence, providers, verdict

ROOT = Path(__file__).resolve().parent.parent
REPO = "/repo"
CHANGED = ["src/gate.py", "README.md"]
BLANK_SHIP = '{"agent":"artemis","verdict":"SHIP","has_blocker":false,"findings":[],"summary":""}'
PATCH = "diff --git a/src/gate.py b/src/gate.py\n--- a/src/gate.py\n+++ b/src/gate.py\n@@ -1 +1 @@\n-a\n+b\n"
WRAPPER = "/x/pantheon-git-readonly wrapper --repo-root /repo"


def _run(*calls: tuple[str, dict, object, bool]) -> str:
    """A run record: each call is (tool, input, result content, is_error)."""
    messages: list[dict] = [{"type": "system", "subtype": "init"}]
    for n, (tool, args, result, is_error) in enumerate(calls):
        use = {"type": "tool_use", "id": f"t{n}", "name": tool, "input": args}
        back = {"type": "tool_result", "tool_use_id": f"t{n}", "content": result, "is_error": is_error}
        messages.append({"type": "assistant", "message": {"content": [use]}})
        messages.append({"type": "user", "message": {"role": "user", "content": [back]}})
    messages.append({"type": "result", "subtype": "success", "structured_output": json.loads(BLANK_SHIP)})
    return json.dumps(messages)


def _decide(transcript: str, raw: str = BLANK_SHIP, changed: list[str] | None = CHANGED) -> dict:
    return verdict.decide("artemis", raw, evidence.RunRecord(transcript, changed, REPO))


OPENED = {
    "the diff": ("Bash", {"command": f"{WRAPPER} diff a...b"}, PATCH, False),
    "the diff, as text blocks": (
        "Bash",
        {"command": f"{WRAPPER} diff a...b"},
        [{"type": "text", "text": PATCH}],
        False,
    ),
    "a changed file at a commit, quoted": ("Bash", {"command": f"{WRAPPER} show 'abc:src/gate.py'"}, "b\n", False),
    "a moved file, by its old path": (
        "Bash",
        {"command": f"{WRAPPER} diff a...b"},
        "diff --git a/README.md b/docs/intro.md\nrename from README.md\n",
        False,
    ),
    "a changed file": ("Read", {"file_path": "/repo/src/gate.py"}, "1\tb", False),
    "a changed file at a commit": ("Bash", {"command": f"{WRAPPER} show abc:src/gate.py"}, "b\n", False),
}
NOT_OPENED = {
    "nothing at all": None,
    "only a file list": ("Bash", {"command": f"{WRAPPER} diff --stat a...b"}, " src/gate.py | 2 +-\n", False),
    "only names that read like a patch": (
        "Bash",
        {"command": f"{WRAPPER} diff --name-only a...b"},
        "diff --git a/README.md b/README.md\n",
        False,
    ),
    "the same, with its errors": (
        "Bash",
        {"command": f"{WRAPPER} diff --name-only a...b 2>&1"},
        "diff --git a/README.md b/README.md\n",
        False,
    ),
    "a folder listing": (
        "Bash",
        {"command": f"{WRAPPER} show abc^{{tree}}"},
        "tree abc\n\nrename to README.md\n",
        False,
    ),
    "only the log": ("Bash", {"command": f"{WRAPPER} log --oneline"}, "abc src/gate.py tidy\n", False),
    "a denied diff": ("Bash", {"command": "git diff a...b"}, "Permission to use Bash has been denied.", True),
    "a failed read": ("Read", {"file_path": "/repo/src/gate.py"}, "File does not exist.", True),
    "a file outside the change": ("Read", {"file_path": "/repo/docs/README.md"}, "1\tx", False),
    "a patch for a file with the same name elsewhere": (
        "Bash",
        {"command": f"{WRAPPER} log -p"},
        "diff --git a/docs/README.md b/docs/README.md\n+x\n",
        False,
    ),
    "a file whose name starts like a changed one": (
        "Bash",
        {"command": f"{WRAPPER} show abc:src/gate.py.bak"},
        "b\n",
        False,
    ),
    "a patch for a longer name with a space": (
        "Bash",
        {"command": f"{WRAPPER} show abc"},
        "diff --git a/README.md old b/README.md old\n+x\n",
        False,
    ),
    "another file that holds a patch": ("Bash", {"command": f"{WRAPPER} show abc:docs/example.md"}, PATCH, False),
    "someone else's patch": ("Bash", {"command": f"{WRAPPER} log -p"}, PATCH.replace("gate", "other"), False),
}


@pytest.mark.parametrize("call", OPENED.values(), ids=OPENED.keys())
def test_a_blank_ship_stands_when_the_change_was_opened(call) -> None:
    assert _decide(_run(call))["color"] == "green"


@pytest.mark.parametrize("call", NOT_OPENED.values(), ids=NOT_OPENED.keys())
def test_an_approval_that_never_opened_the_change_is_unverified(call) -> None:
    decision = _decide(_run(*([call] if call else [])))
    assert decision["color"] == "unverified"
    assert decision["reason"] == decision["top_finding"] == evidence.NOT_OPENED_REASON


def test_a_confident_summary_or_a_finding_is_not_evidence() -> None:
    fluent = json.loads(BLANK_SHIP) | {
        "verdict": "FIX_FIRST",
        "summary": "I read every changed file and traced all callers.",
        "findings": [{"severity": "note", "file": "src/gate.py", "line": 1, "issue": "x", "scenario": "y"}],
    }
    assert _decide(_run(), json.dumps(fluent))["color"] == "unverified"


@pytest.mark.parametrize("transcript", ["", "not json", '{"type":"result"}'])
def test_a_missing_or_unreadable_record_fails_closed(transcript) -> None:
    assert _decide(transcript)["reason"] == evidence.NO_RECORD_REASON


def test_an_unknown_file_list_fails_closed_and_an_empty_change_does_not() -> None:
    assert _decide(_run(OPENED["the diff"]), changed=None)["color"] == "unverified"
    assert _decide(_run(), changed=[])["color"] == "green"


def test_a_changed_link_does_not_vouch_for_the_file_it_leads_to(tmp_path) -> None:
    (tmp_path / "README.md").write_text("text\n")
    (tmp_path / "notes").symlink_to("README.md")
    read = _run(("Read", {"file_path": str(tmp_path / "README.md")}, "1\ttext", False))
    for changed, color in (["notes"], "unverified"), (["README.md"], "green"):
        record = evidence.RunRecord(read, changed, str(tmp_path))
        assert verdict.decide("artemis", BLANK_SHIP, record)["color"] == color
    (tmp_path / "other").mkdir()
    (tmp_path / "other/a.py").write_text("one\n")
    (tmp_path / "folder").symlink_to("other")
    read = _run(("Read", {"file_path": str(tmp_path / "other/a.py")}, "1\tone", False))
    record = evidence.RunRecord(read, ["folder", "folder/a.py"], str(tmp_path))
    assert verdict.decide("artemis", BLANK_SHIP, record)["color"] == "unverified"


def test_a_blocker_still_forces_red_without_evidence() -> None:
    raw = json.dumps(json.loads(BLANK_SHIP) | {"has_blocker": True})
    assert _decide(_run(), raw)["color"] == "red"


def test_a_lane_with_no_record_is_not_checked() -> None:
    assert verdict.decide("artemis", BLANK_SHIP)["color"] == "green"


def test_tool_output_cut_through_an_emoji_is_still_readable() -> None:
    # JSON.stringify writes half an emoji as a lone surrogate, which pantheon.jqjson rejects.
    call = ("Bash", {"command": f"{WRAPPER} diff a...b"}, PATCH + "CUT", False)
    assert _decide(_run(call).replace("CUT", "\\ud83d"))["color"] == "green"


def test_names_git_quotes_are_matched() -> None:
    quoted = '"docs/caf\\303\\251 menu.md"'
    patch = 'diff --git "a/docs/caf\\303\\251 menu.md" "b/docs/caf\\303\\251 menu.md"\n+x\n'
    assert _decide(_run(("Bash", {"command": "d"}, patch, False)), changed=[quoted])["color"] == "green"
    read = ("Read", {"file_path": "/repo/docs/café menu.md"}, "1\tx", False)
    assert _decide(_run(read), changed=[quoted])["color"] == "green"


def test_the_claude_lane_unwraps_its_verdict_from_the_full_record() -> None:
    out = providers._extract_structured_output(_run(OPENED["the diff"]))
    assert verdict.decide("artemis", out)["color"] == "green"
    no_verdict = json.dumps([{"type": "system"}, {"type": "result", "is_error": True, "result": "failed"}])
    assert verdict.decide("artemis", providers._extract_structured_output(no_verdict))["color"] == "unverified"


@pytest.mark.parametrize(("opened", "color", "code"), [(True, "green", 0), (False, "unverified", 1)])
def test_the_action_step_reads_the_execution_file(tmp_path, opened, color, code) -> None:
    """action/lib/decide.sh against a real repo, as action.yml's "Decide verdict" steps run it."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        ident = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", *ident, *args], cwd=repo, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    (repo / "a.py").write_text("a\n")
    git("add", ".")
    git("commit", "-qm", "one")
    (repo / "a.py").write_text("b\n")
    git("commit", "-qam", "two")
    patch = git("diff", "HEAD~1...HEAD")

    (tmp_path / "artemis-raw.txt").write_text(BLANK_SHIP)
    record = tmp_path / "claude-execution-output.json"
    record.write_text(_run(*([("Bash", {"command": "d"}, patch, False)] if opened else [])))
    env = os.environ | {
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "ACTION_PATH": str(ROOT),
        "RUNNER_TEMP": str(tmp_path),
        "BASE_SHA": git("rev-parse", "HEAD~1").strip(),
        "HEAD_SHA": git("rev-parse", "HEAD").strip(),
        "EXECUTION_FILE": str(record),
        "GITHUB_OUTPUT": str(tmp_path / "out"),
    }
    step = ["bash", str(ROOT / "action/lib/decide.sh"), "artemis"]
    done = subprocess.run(step, cwd=repo, env=env, capture_output=True, text=True)
    assert done.returncode == code, done.stderr
    assert json.loads(done.stdout)["color"] == color


def test_every_decide_step_goes_through_decide_sh_with_its_own_record() -> None:
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    for agent in verdict.VOCAB:
        step = action.split(f"- name: Decide verdict ({agent})")[1].split("- name:")[0]
        assert f"EXECUTION_FILE: ${{{{ steps.run-agent-{agent}.outputs.execution_file }}}}" in step
        assert f'action/lib/decide.sh" {agent}\n' in step
