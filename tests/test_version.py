"""pantheon.__version__ when the package runs from a checkout and isn't installed."""

from __future__ import annotations

import pytest

import pantheon

PROJECT = '[project]\nname = "x"\nversion = "1.2.3"\n'
OTHER = '[tool.x]\nversion = "6.6.6"\n'


def test_the_real_pyproject() -> None:
    version = pantheon._fallback_version()
    assert version.endswith("+local") and not version.startswith("0+unknown")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (PROJECT, "1.2.3+local"),
        (OTHER + "\n" + PROJECT, "1.2.3+local"),
        (PROJECT + "\n" + OTHER, "1.2.3+local"),
        (OTHER, "0+unknown"),
        ('[project]\nname = "x"\n', "0+unknown"),
        ('[tool.thing]\n  version = "1.2.3"\n', "0+unknown"),
        (None, "0+unknown"),
    ],
)
def test_only_the_project_table_counts(text: str | None, expected: str, tmp_path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    if text is not None:
        pyproject.write_text(text)
    assert pantheon._fallback_version(str(pyproject)) == expected
