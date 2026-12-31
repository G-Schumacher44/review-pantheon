"""pantheon.verdict — what tests/test-verdict-decision-python.sh doesn't cover: size and depth."""

from __future__ import annotations

import json
import time

import pytest

from pantheon import render
from pantheon.evidence import RunRecord
from pantheon.verdict import decide

GOOD = {"agent": "artemis", "verdict": "SHIP", "has_blocker": False, "findings": [], "summary": "ok"}


def test_a_long_answer_is_decided_quickly() -> None:
    start = time.monotonic()
    assert decide("artemis", json.dumps({**GOOD, "summary": "{}" * 9000 + "a" * 100_000}))["color"] == "green"
    assert decide("artemis", "{" * 200_000)["color"] == "unverified"
    assert time.monotonic() - start < 5


def test_a_deep_answer_is_unverified_and_no_crash() -> None:
    deep = json.dumps(GOOD).replace('"ok"', "[" * 5000 + "]" * 5000)
    assert decide("artemis", deep)["color"] == "unverified"


def test_a_pass_with_findings_does_not_claim_to_have_none() -> None:
    finding = {"severity": "should_fix", "file": "a", "line": 1, "issue": "i", "scenario": "s"}
    for findings, claim in (([], True), ([finding], False)):
        verdict = {**GOOD, "findings": findings}
        data = {"artemis": render.AgentRenderData(color="green", verdict="SHIP", top="", findings_json=verdict)}
        text = render.render_comment("a" * 40, ["artemis"], data)
        assert ("No blocker or review-note findings" in text) is claim


def test_text_for_the_comment_and_the_terminal() -> None:
    clean = render.sanitize_inline("ok\r\r### x\u2028y \x1b[2J\u009b1m\u202e &#64;you a && b")
    assert clean == "ok  ### x y &lt;U+001B&gt;[2J&lt;U+009B&gt;1m&lt;U+202E&gt; &amp;#64;you a && b"


@pytest.mark.parametrize("log", [None, "", "not json\n", "[1]\n", '{"seen": 1}\n'])
@pytest.mark.parametrize("word", ["SHIP", "FIX_FIRST"])
def test_no_pass_without_a_record_of_a_look(word, log) -> None:
    said = json.dumps({**GOOD, "verdict": word, "summary": "I read every file."})
    assert decide("artemis", said)["color"] == ("green" if word == "SHIP" else "yellow")
    assert decide("artemis", said, RunRecord(log, ["a"]))["color"] == "unverified"
    assert decide("artemis", said, RunRecord(log, []))["color"] != "unverified", "a change with no files"
