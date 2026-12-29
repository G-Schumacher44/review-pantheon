"""pantheon.snapshot — the copy of the repo a ``readonly`` review reads.

A working tree holds more than the change under review: files git ignores, files not committed yet,
installed dependencies. So the CLI writes the tracked files of the reviewed commit to a new folder and
points the reviewers' ``Read``, ``Grep`` and ``Glob`` there.

Contents come straight from git's object store. No checkout runs, so no filter, hook or
``.gitattributes`` rule gets a say in what the reviewers see. A symlink becomes a small file holding
its target, which is what git stores for it, so the copy holds no links. Submodules are left out.
"""

from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path

# The reviewers still see such a file in the diff. Their Read tool wouldn't open it anyway.
MAX_FILE_BYTES = 10 * 1024 * 1024
# The copy lands in the temp folder, which some systems keep in memory.
MAX_TOTAL_BYTES = 1024 * 1024 * 1024


class SnapshotError(Exception):
    """The copy could not be made, so there is nothing safe to review."""


def write_tracked_files(git: str, env: dict[str, str], repo_root: str, commit: str, dest: str) -> list[str]:
    """Writes every tracked file of ``commit`` under ``dest``, which must not exist yet. Returns the
    paths it left out: submodules, files over :data:`MAX_FILE_BYTES`, and names this disk can't tell
    apart or can't hold."""
    os.mkdir(dest)
    listing = subprocess.run(
        [git, "ls-tree", "-r", "-z", "-l", "--full-tree", commit],
        cwd=repo_root,
        env=env,
        capture_output=True,
        check=False,
    )
    if listing.returncode != 0:
        raise SnapshotError(f"git could not list the files of {commit}")
    left_out: list[str] = []
    total = 0
    with subprocess.Popen(
        [git, "cat-file", "--batch"], cwd=repo_root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as reader:
        assert reader.stdin is not None and reader.stdout is not None
        for entry in listing.stdout.split(b"\0"):
            if not entry:
                continue
            meta, _, raw_path = entry.partition(b"\t")
            _mode, kind, object_id, size = meta.split()
            path = os.fsdecode(raw_path)
            if any(part in ("", ".", "..") for part in path.split("/")):
                raise SnapshotError(f"unsafe path in {commit}: {path!r}")
            if kind != b"blob" or int(size) > MAX_FILE_BYTES:
                left_out.append(path)
                continue
            total += int(size)
            if total > MAX_TOTAL_BYTES:
                raise SnapshotError(f"the tracked files add up to more than {MAX_TOTAL_BYTES // 1024**2} MB")
            reader.stdin.write(object_id + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise SnapshotError(f"git could not read {path!r} at {commit}")
            length = int(header[2])
            content = reader.stdout.read(length + 1)
            if len(content) != length + 1:
                raise SnapshotError(f"git could not read {path!r} at {commit}")
            target = Path(dest, path)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "xb") as fh:
                    fh.write(content[:-1])
            except OSError as e:
                if e.errno in (errno.EEXIST, errno.ENOTDIR, errno.ENAMETOOLONG, errno.EILSEQ):
                    left_out.append(path)
                    continue
                raise SnapshotError(f"could not write {path!r}: {e.strerror}") from e
    return left_out
