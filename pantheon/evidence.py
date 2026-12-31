"""pantheon.evidence — did a review actually happen, and how much of the change did it cover?

A clean pass (``SHIP`` with no findings) is a valid verdict, and it looks exactly like an approval from an
agent that never opened the change. Anything an agent says about its own work is only another claim, so
this reads the tool server's own record of what it handed over (:mod:`pantheon.reviewtools`).

A file is covered once all of its patch, or all of the file as it is now, has gone to the agent. That says
what the agent was given, not how well it read it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

NOT_OPENED_REASON = (
    "approved without opening the change: the run's own record shows no diff and no changed file "
    "being read, so no review happened"
)
NO_RECORD_REASON = (
    "approved, but the run left no readable record of what the agent opened, so the review can't be confirmed"
)


@dataclass(frozen=True)
class RunRecord:
    """``log`` is the tool server's record, or ``None`` if it couldn't be read."""

    log: str | None
    changed_files: list[str]


@dataclass(frozen=True)
class Coverage:
    missing: str = ""  # why an approval can't stand
    not_seen: tuple[str, ...] = ()  # changed files that didn't go to the agent in full


def coverage(record: RunRecord) -> Coverage:
    """A change with no files in it has nothing to open, so nothing is missing."""
    if not record.changed_files:
        return Coverage()
    if record.log is None:
        return Coverage(NO_RECORD_REASON)
    # Which parts of a file were handed over, by how they were asked for: the parts of a patch only add up
    # with other parts of the same patch.
    parts: dict[tuple[str, str], list[tuple[int, int]]] = {}
    sizes: dict[tuple[str, str], int] = {}
    covered: set[str] = set()
    closed: set[str] = set()  # the tools can't show these in full, so they are no reason to say nobody looked
    try:
        for line in filter(None, record.log.split("\n")):
            entry = json.loads(line)
            covered.update(entry.get("named", ()))
            closed.update(entry.get("closed", ()))
            for path, how, start, end, size in entry.get("seen", ()):
                parts.setdefault((path, how), []).append((start, end))
                sizes[path, how] = size
    except (ValueError, TypeError, AttributeError):
        return Coverage(NO_RECORD_REASON)
    opened = {path for path, _ in parts}
    covered.update(path for (path, how), spans in parts.items() if _joined(spans) >= sizes[path, how])
    changed = dict.fromkeys(record.changed_files)
    not_seen = tuple(path for path in changed if path not in covered)
    # Naming a picture covers it, and is no look at a change that has more in it.
    if set(not_seen) - closed and not opened & set(changed):
        return Coverage(NOT_OPENED_REASON)
    return Coverage(not_seen=not_seen)


def _joined(spans: list[tuple[int, int]]) -> int:
    """How far the parts reach from the start without a gap."""
    reach = 0
    for start, end in sorted(spans):
        if start > reach:
            break
        reach = max(reach, end)
    return reach


def not_seen_note(paths: tuple[str, ...]) -> str:
    more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
    return f"not all of the change was opened. Not seen in full: {', '.join(paths[:5])}{more}"
