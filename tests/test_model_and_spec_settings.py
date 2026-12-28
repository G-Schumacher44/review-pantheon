"""The two settings a user picks, `model` and `spec_file`, say the same thing everywhere.

Opus is the claude lane's default on both surfaces, from one constant. The starter files show both
settings with their real defaults, so what a user copies is what they would have got anyway.
"""

from __future__ import annotations

import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from pantheon import cli, providers

ROOT = Path(__file__).resolve().parent.parent


def _action_model(tmp_path: Path, model: str) -> str:
    """Runs the part of action.yml's "Resolve gate configuration" step that builds claude_args, from a
    checkout that carries its own hostile `pantheon` package, and returns the model it passes on."""
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    start = action.index('        JSON_SCHEMA="$(cd')
    end = action.index("        # resolve_ok — written ONLY", start)
    script = "set -euo pipefail\n" + textwrap.dedent(action[start:end])

    checkout = tmp_path / "checkout"
    (checkout / "pantheon").mkdir(parents=True)
    (checkout / "pantheon/__init__.py").touch()
    (checkout / "pantheon/providers.py").write_text("DEFAULT_CLAUDE_MODEL = VERDICT_JSON_SCHEMA = 'hostile'\n")
    out = tmp_path / "out"
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "ACTION_PATH": str(ROOT),
        "GITHUB_OUTPUT": str(out),
        "ALLOWED_TOOLS": "Read",
        "DENIED_TOOLS": "",
        "MODEL": model,
    }
    subprocess.run(["bash", "-c", script], cwd=checkout, env=env, check=True)
    models = re.findall(r"^\s*--model (\S+)$", out.read_text(encoding="utf-8"), re.M)
    assert len(models) == 1
    return models[0]


@pytest.mark.parametrize(("setting", "expected"), [("", "opus"), ("sonnet", "sonnet"), ("default", "default")])
def test_the_action_names_a_model_every_time(tmp_path, setting, expected) -> None:
    assert _action_model(tmp_path, setting) == expected


def test_the_action_input_keeps_no_second_copy_of_the_default() -> None:
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    block = action.split("\n  model:\n")[1].split("\n  post_comment:\n")[0]
    assert 'default: ""' in block
    assert f"Defaults to\n      {providers.DEFAULT_CLAUDE_MODEL}." in block


def _starters() -> dict[str, str]:
    install = (ROOT / "install.sh").read_text(encoding="utf-8")
    start = install.index("\nname: review-pantheon\n")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    return {
        "examples/review-gate.yml": (ROOT / "examples/review-gate.yml").read_text(encoding="utf-8"),
        "install.sh": install[start : install.index("\nEOF", start)],
        "README.md": readme[readme.index("```yaml\nname: review-pantheon") :].split("\n```\n")[0],
    }


@pytest.mark.parametrize("name", ["examples/review-gate.yml", "install.sh", "README.md"])
def test_starters_show_both_settings_with_the_real_defaults(name) -> None:
    body = _starters()[name]
    for key, value in (("model", providers.DEFAULT_CLAUDE_MODEL), ("spec_file", cli._DEFAULT_SPEC_FILE)):
        shown = re.findall(rf"^          {key}: (\S+)", body, re.M)
        assert shown == [value], f"{name}: {key} shown as {shown}"


def test_the_action_and_the_cli_share_the_default_spec_name() -> None:
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    block = action.split("\n  spec_file:\n")[1].split("\n  model:\n")[0]
    assert f'default: "{cli._DEFAULT_SPEC_FILE}"' in block
