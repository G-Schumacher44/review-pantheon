"""pantheon.claude_install — only the one known download is ever unpacked."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import tarfile

import pytest

from pantheon import claude_install
from pantheon.claude_install import InstallError


def _archive(files: dict[str, bytes]) -> tuple[bytes, str]:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    data = buffer.getvalue()
    return data, base64.b64encode(hashlib.sha512(data).digest()).decode()


def test_a_download_that_does_not_match_is_refused() -> None:
    data, right = _archive({"package/claude": b"program"})
    assert claude_install.unpack(data, right) == b"program"
    with pytest.raises(InstallError, match="doesn't match its known hash"):
        claude_install.unpack(data + b" ", right)
    with pytest.raises(InstallError, match="no program"):
        claude_install.unpack(*_archive({"package/other": b"x"}))


def test_only_the_program_is_written(monkeypatch, tmp_path) -> None:
    data, right = _archive({"../escaped": b"x", "package/claude": b"#!/bin/sh\necho hi\n", "package/postinstall": b"x"})
    asked = []
    monkeypatch.setattr(claude_install, "target", lambda: "linux-x64")
    monkeypatch.setitem(claude_install.SHA512, "linux-x64", right)
    monkeypatch.setattr(
        claude_install.urllib.request, "urlopen", lambda url, timeout: asked.append(url) or io.BytesIO(data)
    )
    path = claude_install.install(str(tmp_path / "in"))
    assert os.listdir(tmp_path) == ["in"] and os.listdir(tmp_path / "in") == ["claude"] and os.access(path, os.X_OK)
    version = re.escape(claude_install.VERSION)
    pattern = (
        rf"https://registry\.npmjs\.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-{version}\.tgz"
    )
    assert len(asked) == 1 and re.fullmatch(pattern, asked[0])


def test_a_changed_download_is_not_installed(monkeypatch, tmp_path) -> None:
    data, _ = _archive({"package/claude": b"other program"})
    monkeypatch.setattr(claude_install, "target", lambda: "linux-x64")
    monkeypatch.setattr(claude_install.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(data))
    with pytest.raises(InstallError, match="doesn't match its known hash"):
        claude_install.install(str(tmp_path / "in"))
    assert not list(tmp_path.rglob("claude"))


def test_a_failed_download_says_where_from(monkeypatch, tmp_path, capsys) -> None:
    def fail(url, timeout):
        raise OSError("no route")

    monkeypatch.setattr(claude_install.urllib.request, "urlopen", fail)
    monkeypatch.setattr(claude_install, "target", lambda: "linux-x64")
    assert claude_install.main([str(tmp_path / "in")]) == 1
    assert "registry.npmjs.org: no route" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("system", "machine", "libc", "musl", "expected"),
    [
        ("Linux", "x86_64", "glibc", [], "linux-x64"),
        ("Linux", "aarch64", "", ["/lib/ld-musl-aarch64.so.1"], "linux-arm64-musl"),
        ("Darwin", "arm64", "", [], "darwin-arm64"),
    ],
)
def test_the_platform(monkeypatch, system, machine, libc, musl, expected) -> None:
    monkeypatch.setattr(claude_install.platform, "system", lambda: system)
    monkeypatch.setattr(claude_install.platform, "machine", lambda: machine)
    monkeypatch.setattr(claude_install.platform, "libc_ver", lambda: (libc, ""))
    monkeypatch.setattr(claude_install.glob, "glob", lambda pattern: musl)
    assert claude_install.target() == expected
    assert len(base64.b64decode(claude_install.SHA512[expected])) == 64


def test_an_unknown_platform(monkeypatch) -> None:
    monkeypatch.setattr(claude_install.platform, "system", lambda: "Windows")
    with pytest.raises(InstallError, match="no Claude Code for this runner"):
        claude_install.target()


def test_the_version_and_every_hash_are_exact() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", claude_install.VERSION)
    assert claude_install.SHA512 and all(
        len(base64.b64decode(h, validate=True)) == 64 for h in claude_install.SHA512.values()
    )
