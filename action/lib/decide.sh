#!/usr/bin/env bash
# action/lib/decide.sh — one agent's "Decide verdict" step, shared by all five in action.yml.
#
#   decide.sh <agent>
#
# Lists the files under review, then hands pantheon/verdict.py the agent's verdict together with
# the run's own record (claude-code-action's `execution_file`), so an approval from an agent that
# never opened the change is UNVERIFIED (pantheon/evidence.py).
#
# Env: ACTION_PATH, RUNNER_TEMP, BASE_SHA, HEAD_SHA, EXECUTION_FILE (empty if the run left none).
# verdict.py is run by its own absolute path, never `-m` — see action.yml's header.
set -euo pipefail

AGENT="$1"
CHANGED="$RUNNER_TEMP/$AGENT-changed.txt"

# A failure here must not stop the step: verdict.py reads the missing list as "can't confirm the
# review" and says so in the comment. More than one merge base counts as one (pantheon/cli.py's _merge_base).
if [ -z "${BASE_SHA:-}" ] || [ -z "${HEAD_SHA:-}" ] ||
  [ "$(git merge-base --all "$BASE_SHA" "$HEAD_SHA" | wc -l)" -ne 1 ] ||
  ! git diff --no-renames --ignore-submodules=none --name-only "$BASE_SHA...$HEAD_SHA" > "$CHANGED"; then
  rm -f "$CHANGED"
fi

PYTHONPATH="$ACTION_PATH" python3 "$ACTION_PATH/pantheon/verdict.py" \
  "$AGENT" "$RUNNER_TEMP/$AGENT-raw.txt" "${EXECUTION_FILE:-}" "$CHANGED"
