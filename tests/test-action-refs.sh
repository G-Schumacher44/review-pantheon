#!/usr/bin/env bash
# tests/test-action-refs.sh — asserts every file action.yml (the published composite action)
# references under `${{ github.action_path }}/...` actually exists in this repo, and that the
# `spec_file` and `github_token` inputs are declared. All of that is things that would otherwise
# only surface at real-workflow-run time. This is the mechanical half of that verification; CI's
# live self-test is the other half (see DESIGN.md's "Published action" section), and it needs the
# token secret.
#
# It also checks that the workflow install.sh generates pins this repo to a full 40-char commit SHA,
# never a moving tag.
#
# No test framework — plain bash, `bash tests/test-action-refs.sh` is the whole invocation
# (also wired into .github/workflows/ci.yml).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ACTION_YML="$ROOT/action.yml"
INSTALL_SH="$ROOT/install.sh"

PASS=0
FAIL=0

pass() { echo "PASS $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL $1"; FAIL=$((FAIL + 1)); }

[[ -f "$ACTION_YML" ]] || { fail "action.yml exists"; echo "FAIL: $FAIL, PASS: $PASS"; exit 1; }
pass "action.yml exists"

# Every action-relative path reference in action.yml must resolve to a real file in this repo
# (the composite action never checks out its own repo — it IS the checkout, at
# github.action_path — so a typo'd path here is a silent runtime failure, not a YAML error).
#
# Matches BOTH spellings: the `env:` binding `ACTION_PATH: ${{ github.action_path }}` consumed as
# `"$ACTION_PATH/..."` inside run: blocks (the required form — a security review established that
# `${{ }}` must never appear inside a run: script, since the expression engine substitutes before
# bash parses; see tests/check_action_expressions.py), and any surviving direct
# `${{ github.action_path }}/...` interpolation outside a run: block, which is still legal.
# shellcheck disable=SC2016  # the single quotes are the point: these are grep/sed REGEXES that
# must match the literal text `$ACTION_PATH` in action.yml, not expand a shell variable here.
refs="$( { grep -oE '\$\{\{ *github\.action_path *\}\}/[A-Za-z0-9_./-]+' "$ACTION_YML" | sed -E 's#^\$\{\{ *github\.action_path *\}\}/##'
           grep -oE '\$ACTION_PATH/[A-Za-z0-9_./-]+' "$ACTION_YML" | sed -E 's#^.ACTION_PATH/##'
           grep -oE '\$\{ACTION_PATH\}/[A-Za-z0-9_./-]+' "$ACTION_YML" | sed -E 's#^.\{ACTION_PATH\}/##'
         } | sort -u )"

if [[ -z "$refs" ]]; then
  fail "action.yml contains at least one action-path file reference"
else
  pass "action.yml contains action-path file references ($(printf '%s\n' "$refs" | wc -l | tr -d ' ') found)"
fi

# The env: binding itself must exist — otherwise every "$ACTION_PATH/..." above expands to
# "/..." at run time and every referenced file silently resolves to the filesystem root.
if grep -qE '^\s+ACTION_PATH: \$\{\{ *github\.action_path *\}\}\s*$' "$ACTION_YML"; then
  pass "action.yml binds ACTION_PATH from github.action_path in env:"
else
  fail "action.yml uses \$ACTION_PATH but never binds it to github.action_path in an env: block"
fi

while IFS= read -r rel; do
  [[ -z "$rel" ]] && continue
  assert_path="$ROOT/$rel"
  # -e, not -f: `$ACTION_PATH/agents` is the bundled persona DIRECTORY, a legitimate reference.
  # The property under test is "this path exists in the repo the action ships as", not "it is a
  # regular file" — a missing path is a silent runtime failure either way.
  if [[ -f "$assert_path" ]]; then
    pass "referenced file exists: $rel"
  elif [[ -d "$assert_path" ]]; then
    pass "referenced directory exists: $rel/"
  else
    fail "referenced path MISSING: $rel (action.yml points at the action checkout's $rel)"
  fi
done <<< "$refs"

# Every referenced action/lib/*.sh file must be executable-by-bash
# (bash -n) — belt and suspenders on top of ci.yml's repo-wide bash -n/shellcheck job, scoped
# to exactly the files this action depends on at runtime.
while IFS= read -r rel; do
  [[ "$rel" == *.sh ]] || continue
  if bash -n "$ROOT/$rel" 2>/dev/null; then
    pass "bash -n: $rel"
  else
    fail "bash -n FAILED: $rel"
  fi
done <<< "$refs"

# Any anthropics/claude-code-action reference must be a full 40-char commit SHA, never a moving tag
# (v1, v1.0, latest, etc.) — that's the whole point of pinning; a tag reference here would
# quietly start running whatever that tag points to next, no error, no warning.
if grep -oE 'anthropics/claude-code-action@[A-Za-z0-9._-]+' "$ACTION_YML" | grep -vqE '@[0-9a-f]{40}(\s|#|$)'; then
  fail "anthropics/claude-code-action@ reference found in action.yml that is NOT a full 40-char commit SHA"
else
  pass "every anthropics/claude-code-action@ reference in action.yml is a full commit SHA"
fi

# install.sh's Way A generates a thin caller that pins THIS repo (G-Schumacher44/review-pantheon)
# to a full commit SHA, so that a moved tag can't change what an installed workflow runs.
way_a_pin="$(grep -oE '^WAY_A_PIN_SHA="[0-9a-f]+"' "$INSTALL_SH" | grep -oE '[0-9a-f]+"$' | tr -d '"')"

if [[ -z "$way_a_pin" ]]; then
  fail "install.sh declares a WAY_A_PIN_SHA constant"
elif [[ "${#way_a_pin}" -eq 40 ]]; then
  pass "install.sh's WAY_A_PIN_SHA is a full 40-char commit SHA ($way_a_pin)"
else
  fail "install.sh's WAY_A_PIN_SHA is not a full 40-char commit SHA (got: $way_a_pin, ${#way_a_pin} chars)"
fi

# The generated workflow itself must reference review-pantheon by that same SHA — proving the
# constant is actually wired into the heredoc, not just declared and unused.
if [[ -n "$way_a_pin" ]] && grep -qF "G-Schumacher44/review-pantheon@\${WAY_A_PIN_SHA}" "$INSTALL_SH"; then
  pass "install.sh's generated workflow interpolates WAY_A_PIN_SHA into the review-pantheon uses: line"
else
  fail "install.sh's generated workflow does not reference \${WAY_A_PIN_SHA} in a G-Schumacher44/review-pantheon uses: line"
fi

# spec-aware Apollo (review-gate: "verify delivery against the governing spec") — action.yml
# must declare the `spec_file` input. That it reaches the review, and only Apollo's prompt, is
# checked in tests/test_action.py and tests/test_review.py.
if grep -qE '^  spec_file:' "$ACTION_YML"; then
  pass "action.yml declares a spec_file input"
else
  fail "action.yml is missing a spec_file input"
fi

# action.yml must keep declaring the github_token input, so that workflows that set it still run.
# Nothing reads it: tests/test_action.py checks that the step with the model gets no GitHub token.
if grep -qE '^  github_token:' "$ACTION_YML"; then
  pass "action.yml declares a github_token input"
else
  fail "action.yml MISSING a github_token input declaration"
fi

# How the action treats the repo it runs in. The reviewer starts in an empty folder with the user and
# project settings off (pantheon/reviewer.py), so nothing has to be deleted from the checkout first.
# Steps that run after this action in the same job must find their files untouched.

# --bare is not used: the settings above do that job, and this keeps it out of action.yml.
if grep -qE '^\s*--bare\s*$' "$ACTION_YML"; then
  fail "action.yml passes --bare; the reviewer's options belong in pantheon/reviewer.py"
else
  pass "action.yml does NOT pass --bare (the reviewer's options are in pantheon/reviewer.py)"
fi

# No step may clear Claude Code files out of the checkout.
if grep -qF 'name: Scrub Claude auto-discovery surface from the workspace' "$ACTION_YML"; then
  fail "action.yml has a 'Scrub Claude auto-discovery surface' step — it deletes a consuming repo's own tracked .claude//.mcp.json/CLAUDE.md, which later steps in the job may need; the reviewer starts in an empty folder and never loads them"
else
  pass "action.yml does NOT scrub/mutate the workspace (the reviewer starts in an empty folder and never loads it)"
fi

# The same, for any step: no line that isn't a comment may use `rm`, in any form and with any flags, on
# .mcp.json, .claude or CLAUDE.md. The match is broad on purpose, so a harmless line that names one of
# them after `rm` fails too.
destructive_hits="$(grep -nE '(^|[^a-zA-Z0-9_-])rm[[:space:]]+.*(\.mcp\.json|\.claude([^-]|$)|CLAUDE\.md)' "$ACTION_YML" | grep -vE ':[[:space:]]*#' || true)"
if [[ -n "$destructive_hits" ]]; then
  fail "action.yml contains a LIVE rm (any form) targeting .mcp.json/.claude/CLAUDE.md — this would destroy a consuming repo's own tracked content:"
  while IFS= read -r line; do echo "    $line"; done <<<"$destructive_hits"
else
  pass "action.yml: no LIVE (non-comment) rm of any form targeting .mcp.json/.claude/CLAUDE.md anywhere in the file"
fi

echo
echo "PASS: $PASS, FAIL: $FAIL"
[[ "$FAIL" -eq 0 ]]
