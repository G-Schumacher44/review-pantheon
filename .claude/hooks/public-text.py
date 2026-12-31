#!/usr/bin/env python3
"""PreToolUse hook: run both public-text checks on the call, and stop it if either one says so.

  public-text-guard.py    follows the steps of a command, and checks the text that each one sends
  public-text-strict.py   follows more kinds of steps, and checks the whole text of a command that isn't a few plain ones

Both get the same input and answer on their own, so neither can let through what the other stops. When a check breaks or
takes too long, the call is stopped, whatever it is. `public-text.py --scan FILE…` runs both on files: exit 1 on a match.
Python 3.9+, standard library only.
"""

import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CHECKS = ("public-text-guard.py", "public-text-strict.py")
LONGEST = 540       # seconds. Claude Code gives the whole hook 600, and then lets the call go ahead
STOPPED = "[public-text] Stopped: anyone could read this once it is out."
BROKEN = "- one of the two checks broke or took too long, so this wasn't fully checked. Tell the user"


def both(given, *args):
    """What each check answers, as (exit code, text), with both running at the same time."""
    until, running = time.monotonic() + LONGEST, []
    for check in CHECKS:
        asked, said = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        asked.write(given)
        asked.seek(0)
        running.append((subprocess.Popen([sys.executable, os.path.join(HERE, check), *args], stdin=asked, stdout=said), said))
    answers = []
    for process, said in running:
        try:
            code = process.wait(max(until - time.monotonic(), 0))
        except subprocess.TimeoutExpired:
            process.kill()
            code = None
        said.seek(0)
        answers.append((code, said.read().decode(errors="replace")))
    return answers


def joined(texts):
    """Both checks open and close their answer with the same words: say those once, with every point in between."""
    lines = list(dict.fromkeys(line for text in texts for line in text.split("\n")))
    points = [line for line in lines[1:] if line.startswith("- ")]
    return "\n".join(lines[:1] + points + [line for line in lines[1:] if line not in points])


def decide(given):
    stops, notes = [], []
    for code, text in both(given):
        try:
            said = dict(json.loads(text)["hookSpecificOutput"]) if text.strip() else {}
        except (ValueError, KeyError, TypeError):
            said, code = {}, None
        if said.get("permissionDecision") == "deny":
            stops.append(said.get("permissionDecisionReason") or STOPPED)
        elif code != 0:
            stops.append(STOPPED + "\n" + BROKEN)
        elif said.get("additionalContext"):
            notes.append(said["additionalContext"])
    if stops:
        return {"permissionDecision": "deny", "permissionDecisionReason": joined(stops)}
    return {"additionalContext": joined(notes)} if notes else {}


def main():
    try:
        answer = decide(sys.stdin.buffer.read())
    except Exception:  # noqa: BLE001 - a crash here would let the call go ahead
        answer = {"permissionDecision": "deny", "permissionDecisionReason": STOPPED + "\n" + BROKEN}
    if answer:
        print(json.dumps({"hookSpecificOutput": dict({"hookEventName": "PreToolUse"}, **answer)}))


def scan(paths):
    found = both(sys.stdin.buffer.read() if "-" in paths else b"", "--scan", *paths)
    lines = list(dict.fromkeys(line for code, text in found if code != 0 for line in text.splitlines() or [BROKEN]))
    print("\n".join(lines) or "nothing private found")
    sys.exit(1 if lines else 0)


if __name__ == "__main__":
    scan(sys.argv[2:]) if sys.argv[1:2] == ["--scan"] else main()
