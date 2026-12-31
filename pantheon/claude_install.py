"""pantheon.claude_install — puts one known Claude Code on a GitHub runner.

Downloads the program itself from the npm registry and checks it against the hash kept here. No package
manager and no install script runs, and nothing on the runner is changed outside the folder given.

To move to another version, change ``VERSION`` and the hashes together. Each hash is ``dist.integrity`` in
``https://registry.npmjs.org/@anthropic-ai/claude-code-<platform>/<version>``.

Usage: ``python -I claude_install.py <folder>``. Prints the path of the installed program.
"""

from __future__ import annotations

import base64
import glob
import hashlib
import io
import os
import platform
import sys
import tarfile
import urllib.request

VERSION = "2.1.352"
SHA512 = {
    "linux-x64": "vQxyky4iTGbBPk9U8I4LGM7TR7M2pqfxhuMtGp5naZCjBB6nPeCOs61EgMmPrcGwq89/Q9EjNnOV9U1rCVWzBQ==",
    "linux-arm64": "O81z5EDWzCrJ6dHF53qDSODrD3Y2wnX2LkNanvryS9e3kkXXYQHiX4kdUQEgDz5ajDT/+sL1XZSpiw7nBIt7EQ==",
    "linux-x64-musl": "pfs5bK2C8NZd6+/ellOv2kgVi2opx/E+TzRounlrNrpIU8FETJk2ILpU/NAKN5m2hwI7Hd6hHIr7iOh7KWHvUw==",
    "linux-arm64-musl": "/JaUxi0WRPOk8XikqPzm+pQmWOCDxFvFlilh96K5SUuRvQVg799iWGr0ecqtgqE5zVsCBDEDYuyIhjdEYYYGeg==",
    "darwin-x64": "ZN5ys1kvL3ysgHumEdwsZTvChLmmwQb2ENRE9o0I0hFPp/lom4IJ/AAfG/yVjIR3MHjTW2p4ScWSVKZ/vT/Ukw==",
    "darwin-arm64": "nFQT/8DKTi9isnACGbYzaaeokR9BlgUmVHGpw+f7XINBPtgTz4SBthcPH2wiHWDoTVOSIoC+NsBmTarVZvi2bA==",
}
MAX_BYTES = 400 * 1024 * 1024


class InstallError(Exception):
    pass


def target() -> str:
    system = {"Linux": "linux", "Darwin": "darwin"}.get(platform.system())
    machine = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if not system or not machine:
        raise InstallError(f"no Claude Code for this runner ({platform.system()} {platform.machine()})")
    musl = system == "linux" and not platform.libc_ver()[0] and glob.glob("/lib/ld-musl-*")
    return f"{system}-{machine}" + ("-musl" if musl else "")


def url(name: str) -> str:
    package = f"claude-code-{name}"
    return f"https://registry.npmjs.org/@anthropic-ai/{package}/-/{package}-{VERSION}.tgz"


def unpack(archive: bytes, expected: str) -> bytes:
    """The program inside ``archive``, once its hash is right."""
    found = base64.b64encode(hashlib.sha512(archive).digest()).decode()
    if found != expected:
        raise InstallError("the Claude Code download doesn't match its known hash, so it isn't used")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        try:
            program = tar.extractfile("package/claude")
        except KeyError:
            program = None
        if program is None:
            raise InstallError("the Claude Code download has no program in it")
        return program.read()


def install(folder: str) -> str:
    name = target()
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(url(name), timeout=120) as response:
                archive = response.read(MAX_BYTES)
            break
        except OSError as e:
            if attempt == 3:
                raise InstallError(f"could not download Claude Code from registry.npmjs.org: {e}") from e
    program = unpack(archive, SHA512[name])
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = os.path.join(folder, "claude")
    with open(path, "wb") as fh:
        fh.write(program)
    os.chmod(path, 0o755)
    return path


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: claude_install.py <folder>", file=sys.stderr)
        return 2
    try:
        print(install(argv[0]))
    except InstallError as e:
        print(f"::error::review-pantheon: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
