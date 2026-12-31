"""install.sh — it writes inside the target repo only."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("link", [".github", "REVIEW_RULES.md", ".claude", ".github/review-agents"])
@pytest.mark.parametrize("dangling", [False, True])
def test_install_does_not_write_through_a_symlink_out_of_the_repo(link: str, dangling: bool, tmp_path: Path) -> None:
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    (repo / link).parent.mkdir(parents=True)
    outside.mkdir()
    is_file = link == "REVIEW_RULES.md"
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
