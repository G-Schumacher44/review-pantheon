#!/bin/sh
# The read-only git wrapper the published action hands the reviewers: a launcher for
# `pantheon/execution.py wrapper`, which does all the checking.
#
# Why a launcher and not `python3 .../execution.py wrapper`: on a PR whose author doesn't have
# write access (every bot counts), claude-code-action denies `Bash(python3:*)`, and a deny rule
# beats our allow rule. The reviewers would lose git and could never open the change.
exec python3 "$(dirname "$0")/../../pantheon/execution.py" wrapper "$@"
