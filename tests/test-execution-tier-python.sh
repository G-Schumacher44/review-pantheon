#!/usr/bin/env bash
# tests/test-execution-tier-python.sh — Python-native black-box equivalent of
# tests/test-execution-tier.sh's Slice-3-scoped portion, per that suite's port disposition:
# "Mixed... The black-box behavioral assertions (readonly default,
# trusted opt-in, fail-closed on an unrecognized tier before any gh call) translate directly...
# Slice 3 (execution module) / Slice 4 (full CLI wiring) exit bar."
#
# This file covers exactly the Slice-3 (module-level) slice of that disposition:
#   - Part A equivalent: pantheon.execution's allowed_tools_for/validate_execution/
#     execution_context_note, tested directly (the Python equivalent of sourcing the retired bash
#     CLI's execution.sh (removed in #29) three functions — pantheon.execution IS the module
#     under test, so this imports it rather than shelling out, the same "test the unit directly"
#     shape Part A of the bash original uses).
#   - Part F equivalent: structural regression guards on pantheon/execution.py's own source,
#     mirroring the retired bash CLI's grep-based checks against its own
#     pantheon-git-readonly.sh (removed in #29) (adapted to Python's shape — a dict-literal env
#     key, not a bash `export`/`unset` statement).
#
# Slice 4 ADDS (below Part F): Part C equivalent (a real `pantheon gate --execution bogus-tier
# --pr 1` invocation, now that pantheon.cli exists), Part E equivalent (--permission-mode dontAsk
# in pantheon/providers.py's claude lane), and Part G equivalent (pantheon.cli's execution=
# base-pinning, via real git fixture repos rather than an extracted bash block). Still explicitly
# OUT OF SCOPE (bash/Action-lane surfaces this port doesn't touch): Part B (cross-surface
# consistency between the claude lane now in pantheon/providers.py and the still-bash
# action.yml Action lane) and Part D (the Action lane's own base-pinned wrapper resolution,
# unrelated to this module). tests/test-execution-tier.sh
# itself is UNCHANGED and still runs its own Parts A-G, green, against bash — this file does not
# replace it.
#
# No test framework — plain bash, `bash tests/test-execution-tier-python.sh` is the whole
# invocation.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
SRC_FILE="$ROOT/pantheon/execution.py"

PASS=0
FAIL=0
pass() { echo "PASS $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL $1"; FAIL=$((FAIL + 1)); }
section() { echo; echo "== $1 =="; }

if python3 -c "import pantheon.execution" >/dev/null 2>&1; then
  pass "pantheon.execution is importable"
else
  fail "pantheon.execution is NOT importable — cannot run any further checks"
  echo; echo "execution-tier-python fixtures: $PASS passed, $FAIL failed"; exit 1
fi

# pycall <python-expression> — evaluates a pantheon.execution expression and prints its result
# (str(...) of it) on stdout. Used to pull function return values into bash variables the same
# way the bash original captures a sourced function's stdout via command substitution.
pycall() {
  python3 -c "
import sys
sys.path.insert(0, '$ROOT')
from pantheon import execution
print($1, end='')
"
}

WRAPPER_PATH="/opt/review-pantheon/venv/bin/pantheon-git-readonly"

# ---------------------------------------------------------------------------
# Part A — pantheon.execution.allowed_tools_for / validate_execution / execution_context_note
# ---------------------------------------------------------------------------
section "Part A: pantheon.execution.allowed_tools_for / validate_execution / execution_context_note"

readonly_tools="$(pycall "execution.allowed_tools_for('readonly', '$WRAPPER_PATH', '/srv/repo')")"
if [[ "$readonly_tools" == "Read(//srv/repo/**),Bash($WRAPPER_PATH *)" ]]; then
  pass "allowed_tools_for readonly: routes Bash through the wrapper path, reads stay inside the repo"
else
  fail "allowed_tools_for readonly: unexpected value '$readonly_tools'"
fi

if [[ "$readonly_tools" != *"Bash(git diff"* && "$readonly_tools" != *"Bash(git show"* \
   && "$readonly_tools" != *"Bash(git log"* && "$readonly_tools" != *"Bash(git status"* ]]; then
  pass "allowed_tools_for readonly: does NOT contain the old bypassable 'Bash(git <subcommand> *)' prefix form"
else
  fail "allowed_tools_for readonly: regressed back to a bare 'Bash(git ...)' prefix pattern"
fi

trusted_tools="$(pycall "execution.allowed_tools_for('trusted', '$WRAPPER_PATH')")"
if [[ "$trusted_tools" == "Read,Grep,Glob,Bash" ]]; then
  pass "allowed_tools_for trusted: full Bash, ignores the wrapper path argument"
else
  fail "allowed_tools_for trusted: unexpected value '$trusted_tools'"
fi

# --- deny list: the built-in read commands that bypass the wrapper entirely ---
deny_readonly="$(pycall "execution.disallowed_tools_for('readonly')")"

# Every documented built-in must be denied. The trailing-wildcard form is sufficient on its
# own: a live probe (with a no-deny-rule control proving bare `pwd` otherwise runs) confirmed
# `Bash(pwd *)` refuses the bare zero-argument invocation, so the exact-match form an earlier
# draft also emitted was dead weight. See disallowed_tools_for()'s comment for the probe.
# The command list itself is pulled from the live DENIED_BUILTIN_BASH_COMMANDS constant, not
# hand-copied here — a hand-copy is exactly the drift class issue #78 closed (the same list was
# independently hand-restated a third time in SECURITY.md; see test_security_md_denied_commands.py).
denied_commands="$(pycall "'\n'.join(execution.DENIED_BUILTIN_BASH_COMMANDS)")"
# A pycall failure (e.g. the constant renamed/removed) leaves $denied_commands empty via plain
# command-substitution capture — set -o pipefail alone does not abort a bare assignment, so an
# unguarded empty-string read loop below would silently iterate zero commands and report a false
# PASS. Fail loud instead of trusting emptiness means "nothing to check."
if [[ -z "$denied_commands" ]]; then
  fail "disallowed_tools_for readonly: could not read DENIED_BUILTIN_BASH_COMMANDS from pantheon.execution (pycall produced no output — see stderr above for the real error)"
else
  missing=""
  while IFS= read -r cmd; do
    [[ -z "$cmd" ]] && continue
    [[ "$deny_readonly" == *"Bash($cmd *)"* ]] || missing="$missing $cmd"
  done <<<"$denied_commands"
  if [[ -z "$missing" ]]; then
    pass "disallowed_tools_for readonly: every built-in bypass command denied"
  else
    fail "disallowed_tools_for readonly: missing deny entries:$missing"
  fi
fi

if [[ "$deny_readonly" != *"Bash(ls),"* ]]; then
  pass "disallowed_tools_for readonly: no redundant exact-match entries (prefix form covers bare)"
else
  fail "disallowed_tools_for readonly: exact-match entries returned — the probe showed they are redundant"
fi

# THE critical property: deny beats allow in Claude Code's precedence, so a deny entry that
# shadowed the wrapper's own allow entry would silently disable the gate's only sanctioned
# path to the diff — the exact way this hardening could break the thing it protects.
wrapper_shadowed=""
while IFS= read -r entry; do
  [[ -z "$entry" ]] && continue
  prefix="${entry#Bash(}"; prefix="${prefix%)}"; prefix="${prefix% \*}"
  case "$WRAPPER_PATH" in
    "$prefix"|"$prefix "*) wrapper_shadowed="$entry" ;;
  esac
done <<<"$(tr ',' '\n' <<<"$deny_readonly")"
if [[ -z "$wrapper_shadowed" ]]; then
  pass "disallowed_tools_for readonly: no deny entry shadows the wrapper's own allow entry"
else
  fail "disallowed_tools_for readonly: '$wrapper_shadowed' shadows the wrapper path — deny beats allow, the gate would lose its only sanctioned git path"
fi

deny_trusted="$(pycall "execution.disallowed_tools_for('trusted')")"
if [[ -z "$deny_trusted" ]]; then
  pass "disallowed_tools_for trusted: empty — full Bash is that tier's documented, explicit opt-in"
else
  fail "disallowed_tools_for trusted: expected empty, got '$deny_trusted'"
fi

deny_fallback="$(pycall "execution.disallowed_tools_for('bogus-tier')")"
if [[ "$deny_fallback" == "$deny_readonly" ]]; then
  pass "disallowed_tools_for <unrecognized>: fails safe to the readonly deny list, not open"
else
  fail "disallowed_tools_for <unrecognized>: did not fail safe to readonly"
fi

fallback_tools="$(pycall "execution.allowed_tools_for('bogus-tier', '$WRAPPER_PATH', '/srv/repo')")"
if [[ "$fallback_tools" == "$readonly_tools" ]]; then
  pass "allowed_tools_for <unrecognized>: fails safe to the readonly value, not open"
else
  fail "allowed_tools_for <unrecognized>: did not fail safe to readonly (got '$fallback_tools')"
fi

for good in readonly trusted; do
  result="$(pycall "execution.validate_execution('$good')")"
  if [[ "$result" == "True" ]]; then
    pass "validate_execution accepts '$good'"
  else
    fail "validate_execution rejected '$good' (should accept)"
  fi
done

for bad in "" "bogus" "READONLY" "Trusted" "readonly " "read-only"; do
  result="$(pycall "execution.validate_execution('$bad')")"
  if [[ "$result" == "False" ]]; then
    pass "validate_execution rejects '$bad'"
  else
    fail "validate_execution accepted '$bad' (should reject)"
  fi
done

readonly_note="$(pycall "execution.execution_context_note('readonly', '$WRAPPER_PATH')")"
if [[ -n "$readonly_note" ]] && grep -qF "$WRAPPER_PATH" <<<"$readonly_note"; then
  pass "execution_context_note readonly: non-empty, names the wrapper path"
else
  fail "execution_context_note readonly: empty or missing the wrapper path"
fi

trusted_note="$(pycall "execution.execution_context_note('trusted', '$WRAPPER_PATH')")"
if [[ -z "$trusted_note" ]]; then
  pass "execution_context_note trusted: empty (no note needed — raw git is available)"
else
  fail "execution_context_note trusted: expected empty, got '$trusted_note'"
fi

# ---------------------------------------------------------------------------
# Part F equivalent — pantheon/execution.py structural regression guards (mirrors the bash
# original's Part F, adapted to Python's shape).
# ---------------------------------------------------------------------------
section "Part F: pantheon/execution.py hardening (structural)"

if grep -qF '"--no-ext-diff", "--no-textconv"' "$SRC_FILE"; then
  pass "pantheon/execution.py forces --no-ext-diff --no-textconv on diff/show"
else
  fail "pantheon/execution.py no longer forces --no-ext-diff --no-textconv — the configured-diff-driver bypass could regress"
fi

if grep -qF 'env["GIT_OPTIONAL_LOCKS"] = "0"' "$SRC_FILE"; then
  pass "pantheon/execution.py sets GIT_OPTIONAL_LOCKS=0"
else
  fail "pantheon/execution.py no longer sets GIT_OPTIONAL_LOCKS=0 — the status index-write regression could recur"
fi

if grep -qF '"core.fsmonitor=false"' "$SRC_FILE"; then
  pass "pantheon/execution.py forces -c core.fsmonitor=false"
else
  fail "pantheon/execution.py no longer forces -c core.fsmonitor=false — the configured-fsmonitor-hook bypass could regress"
fi

# Checks for a live CODE occurrence (a quoted string literal, e.g. `"diff.external="`), not the
# module docstring's own prose explaining why it was rejected (which uses backticks, not quotes).
if grep -qF '"diff.external=' "$SRC_FILE"; then
  fail "pantheon/execution.py sets a 'diff.external=' override — this was tested and found to break diff entirely in the bash original; --no-ext-diff alone covers this config key"
else
  pass "pantheon/execution.py does not carry a broken empty 'diff.external=' override"
fi

if grep -qF 'env["GIT_NO_LAZY_FETCH"] = "1"' "$SRC_FILE"; then
  pass "pantheon/execution.py forces GIT_NO_LAZY_FETCH=1"
else
  fail "pantheon/execution.py no longer forces GIT_NO_LAZY_FETCH=1 — the partial-clone lazy-fetch write regression could recur"
fi

# GIT_TRACE and siblings must never appear as an explicitly-set env key — _forced_env() builds a
# fresh dict, so absence (not a bash `unset`) IS the closure; this checks the negative.
if grep -qE 'env\["GIT_TRACE' "$SRC_FILE"; then
  fail "pantheon/execution.py explicitly sets a GIT_TRACE* env key — trace-output-sink write regression"
else
  pass "pantheon/execution.py never sets any GIT_TRACE* env key (neutralized by omission)"
fi

# Round 7 / issue #7 item 3: real revspec validation, not a substring-only check.
if grep -qF '"..." in first' "$SRC_FILE" && grep -qF '".." in first' "$SRC_FILE"; then
  pass "pantheon/execution.py's diff-range detection still requires a '..' or '...' substring before considering something a range"
else
  fail "pantheon/execution.py no longer detects a '..'/'...'-shaped range on diff"
fi

if grep -qF 'rev-parse", "--verify", "--quiet"' "$SRC_FILE"; then
  pass "pantheon/execution.py verifies both sides of a diff range with 'git rev-parse --verify --quiet' (real revspec validation)"
else
  fail "pantheon/execution.py no longer verifies diff-range sides via 'git rev-parse --verify --quiet'"
fi

# Round 8 / issue #7 Codex round 2: the caller can never supply '--' at all — every '-'-prefixed
# argument (including a bare '--') is refused by the SAME top-level check, with no special case
# carving '--' out as allowed.
if grep -qF 'arg.startswith("-")' "$SRC_FILE"; then
  pass "pantheon/execution.py's argv-validation loop refuses every '-'-prefixed argument (including a bare '--') for every subcommand, with no special case"
else
  fail "pantheon/execution.py's argv-validation loop no longer refuses '-'-prefixed arguments uniformly"
fi

if grep -qF 'len(args) != 1' "$SRC_FILE"; then
  pass "pantheon/execution.py caps diff at exactly one positional argument"
else
  fail "pantheon/execution.py no longer caps diff at exactly one argument"
fi

if grep -qF 'validated_range, "--"' "$SRC_FILE"; then
  pass "pantheon/execution.py's diff exec appends its OWN trailing '--' after the validated range"
else
  fail "pantheon/execution.py's diff exec no longer appends its own trailing '--' after the validated range"
fi

for gc_override in '"gc.auto=0"' '"maintenance.auto=false"'; do
  if grep -qF "$gc_override" "$SRC_FILE"; then
    pass "pantheon/execution.py forces -c $gc_override"
  else
    fail "pantheon/execution.py no longer forces -c $gc_override"
  fi
done

# ---------------------------------------------------------------------------
# Part C equivalent (Slice 4) — pantheon.cli wiring: a real, fail-closed invocation from a
# scratch (non-review-pantheon) git repo, before any gh/network call — mirrors the bash
# original's Part C real-invocation fixture exactly.
# ---------------------------------------------------------------------------
section "Part C equivalent: pantheon gate --execution bogus-tier --pr 1 (real invocation)"

if python3 -c "import pantheon.cli" >/dev/null 2>&1; then
  SCRATCH="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
  [ -n "$SCRATCH" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
  git init -q "$SCRATCH"

  bogus_out="$(cd "$SCRATCH" && python3 -m pantheon.cli gate --execution bogus-tier --pr 1 2>&1)"
  bogus_status=$?
  if [[ $bogus_status -ne 0 ]] && grep -qF "unknown execution tier 'bogus-tier'" <<<"$bogus_out"; then
    pass "pantheon gate --execution bogus-tier --pr 1: fails closed with the execution-tier error, before any gh call"
  else
    fail "pantheon gate --execution bogus-tier --pr 1: did not fail closed as expected (status=$bogus_status, output: $bogus_out)"
  fi

  rm -rf "$SCRATCH"
else
  fail "pantheon.cli is NOT importable — cannot run the Part C equivalent"
fi

# ---------------------------------------------------------------------------
# Part E equivalent (Slice 4) — --permission-mode dontAsk on the claude provider lane.
# ---------------------------------------------------------------------------
section "Part E equivalent: --permission-mode dontAsk in pantheon/providers.py"

PROVIDERS_SRC="$ROOT/pantheon/providers.py"
if grep -qF '"--permission-mode", "dontAsk"' "$PROVIDERS_SRC"; then
  pass "pantheon/providers.py's claude lane passes --permission-mode dontAsk"
else
  fail "pantheon/providers.py's claude lane does NOT pass --permission-mode dontAsk"
fi

if grep -qE '"--permission-mode",\s*"default"' "$PROVIDERS_SRC"; then
  fail "pantheon/providers.py regressed back to --permission-mode default"
else
  pass "pantheon/providers.py does not pass --permission-mode default anywhere"
fi

# ---------------------------------------------------------------------------
# Part G equivalent (Slice 4, extended by a CRITICAL fix from a later adversarial review) —
# pantheon.cli's gate.conf keys that shape gate BEHAVIOR (execution=/provider=/rules_file=/
# spec_file=/agents=) are ALL base-pinned, not working-tree-pinned (the same Codex P1 finding
# the retired bash CLI's review-gate script (removed in #29) closed for execution= in its own
# Part G — the adversarial review generalized it to the other four keys, closing docs/CLI.md's
# own disclosed issue #13 for provider= along the way). Exercised via real git fixture repos and
# pantheon.cli's own
# _load_base_pinned_gate_conf() (the single function that now resolves all five keys — see that
# function's own docstring), the same shape tests/test-prompt-assembly-python.sh's Part P3 uses
# for the sibling rules/spec-file CONTENT reads (this section covers the file-PATH selection,
# not the content).
# ---------------------------------------------------------------------------
section "Part G equivalent: pantheon.cli's execution=/provider=/rules_file=/spec_file=/agents= are ALL base-pinned"

if python3 -c "import pantheon.cli" >/dev/null 2>&1; then
  git_fixture_repo_exec() {
    local dir="$1"
    git -C "$dir" init -q
    git -C "$dir" config user.email "test@example.com"
    git -C "$dir" config user.name "test"
    git -C "$dir" add -A
    git -C "$dir" commit -q -m "fixture commit"
    git -C "$dir" rev-parse HEAD
  }

  # py_base_conf_field <repo> <base-sha> <field> — reads one BasePinnedGateConfig field.
  py_base_conf_field() {
    python3 -c "
import sys
sys.path.insert(0, '$ROOT')
from pantheon.cli import _load_base_pinned_gate_conf
cfg = _load_base_pinned_gate_conf('$1', '$2')
print(getattr(cfg, '$3'), end='')
"
  }

  # G1 — base has execution=readonly/provider=claude/agents="artemis apollo" committed; a fork
  # PR's head EDITS gate.conf to weaken ALL FOUR base-pinned keys at once. The base-pinned read
  # must see the BASE commit's values for every one of them, never the working tree's edits.
  FIXTURE_G1="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
  [ -n "$FIXTURE_G1" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
  {
    echo "execution=readonly"
    echo "provider=claude"
    echo "rules_file=REVIEW_RULES.md"
    echo "spec_file=DESIGN.md"
    echo "agents=artemis apollo"
  } > "$FIXTURE_G1/gate.conf"
  FIXTURE_G1_BASE_SHA="$(git_fixture_repo_exec "$FIXTURE_G1")"
  {
    echo "execution=trusted"
    echo "provider=attacker-planted-lane"
    echo "rules_file=nonexistent-file-so-rules-get-silently-skipped.md"
    echo "spec_file=nonexistent-file-so-spec-gets-silently-skipped.md"
    echo "agents=socrates"
  } > "$FIXTURE_G1/gate.conf"
  git -C "$FIXTURE_G1" commit -q -am "fork PR edits gate.conf to weaken every base-pinned key"

  for field_expected in "execution:readonly" "provider:claude" "rules_file:REVIEW_RULES.md" "spec_file:DESIGN.md" "agents:artemis apollo"; do
    field="${field_expected%%:*}"
    expected="${field_expected#*:}"
    result="$(py_base_conf_field "$FIXTURE_G1" "$FIXTURE_G1_BASE_SHA" "$field")"
    if [[ "$result" == "$expected" ]]; then
      pass "base-pinned $field=: base has '$expected', fork PR's working-tree edit is ignored -> base-pinned value wins"
    else
      fail "base-pinning regression on $field=: expected '$expected' (the base commit's value), got '$result' — the working-tree-edited value leaked through"
    fi
  done
  rm -rf "$FIXTURE_G1"

  # G2 — a fork PR INTRODUCES gate.conf for the first time (absent at base entirely) with
  # every key set to a hostile value. Must fall back to each field's own DEFAULT, never read the
  # PR-introduced file.
  FIXTURE_G2="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
  [ -n "$FIXTURE_G2" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
  echo "unrelated" > "$FIXTURE_G2/README.md"
  FIXTURE_G2_BASE_SHA="$(git_fixture_repo_exec "$FIXTURE_G2")"
  {
    echo "execution=trusted"
    echo "provider=attacker-planted-lane"
    echo "agents=socrates"
  } > "$FIXTURE_G2/gate.conf"
  git -C "$FIXTURE_G2" add gate.conf
  git -C "$FIXTURE_G2" commit -q -m "fork PR introduces gate.conf with hostile values"

  for field_expected in "execution:readonly" "provider:claude" "agents:artemis apollo"; do
    field="${field_expected%%:*}"
    expected="${field_expected#*:}"
    result="$(py_base_conf_field "$FIXTURE_G2" "$FIXTURE_G2_BASE_SHA" "$field")"
    if [[ "$result" == "$expected" ]]; then
      pass "base-pinned $field=: gate.conf absent at base, PR introduces a hostile value -> falls back to '$expected', PR-introduced file never read"
    else
      fail "base-pinning regression on $field= (gate.conf absent at base): expected '$expected', got '$result'"
    fi
  done
  rm -rf "$FIXTURE_G2"

  # G3 — a LEGITIMATE, already-merged gate.conf at base with non-default values must still be
  # honored — base-pinning isn't "always the default," it's "trust the base commit, not the PR's
  # own edits."
  FIXTURE_G3="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
  [ -n "$FIXTURE_G3" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
  {
    echo "execution=trusted"
    echo "provider=gemini"
    echo "agents=socrates diogenes plato"
  } > "$FIXTURE_G3/gate.conf"
  FIXTURE_G3_BASE_SHA="$(git_fixture_repo_exec "$FIXTURE_G3")"

  for field_expected in "execution:trusted" "provider:gemini" "agents:socrates diogenes plato"; do
    field="${field_expected%%:*}"
    expected="${field_expected#*:}"
    result="$(py_base_conf_field "$FIXTURE_G3" "$FIXTURE_G3_BASE_SHA" "$field")"
    if [[ "$result" == "$expected" ]]; then
      pass "base-pinned $field=: '$expected' legitimately committed AT BASE (not PR-introduced) -> honored"
    else
      fail "expected '$expected' (a legitimately base-committed value) for $field=, got '$result'"
    fi
  done
  rm -rf "$FIXTURE_G3"
else
  fail "pantheon.cli is NOT importable — cannot run the Part G equivalent"
fi

# ---------------------------------------------------------------------------
# Part H (issue #26) — --help epilogs cover exit-code meanings, the execution-tier safety
# note, and the gate.conf cross-reference. Real `python3 -m pantheon.cli ... --help`
# invocations, not a source grep, so a formatter/argparse regression that silently drops the
# epilog (e.g. reverting RawDescriptionHelpFormatter) is caught the same way a real user's
# `pantheon --help` would show it.
# ---------------------------------------------------------------------------
section "Part H: pantheon/gate/counsel --help epilogs (issue #26)"

if python3 -c "import pantheon.cli" >/dev/null 2>&1; then
  # NO_COLOR=1 like test-bootstrap-release-e2e.sh's help assertions: modern argparse colorizes
  # help on a TTY-ish stdout, and ANSI escapes inside the text would break the grep -qF pins
  # below nondeterministically across environments.
  top_help="$(NO_COLOR=1 python3 -m pantheon.cli --help 2>&1)"
  gate_help="$(NO_COLOR=1 python3 -m pantheon.cli gate --help 2>&1)"
  counsel_help="$(NO_COLOR=1 python3 -m pantheon.cli counsel --help 2>&1)"

  for pair in "top:$top_help" "gate:$gate_help" "counsel:$counsel_help"; do
    name="${pair%%:*}"
    text="${pair#*:}"
    if grep -qF "Exit codes" <<<"$text"; then
      pass "pantheon $name --help: has an exit-codes section"
    else
      fail "pantheon $name --help: missing an exit-codes section"
    fi
  done

  if grep -qF "docs/CLI.md#exit-codes--reading-a-verdict-comment" <<<"$gate_help"; then
    pass "pantheon gate --help: exit-code detail points to docs/CLI.md"
  else
    fail "pantheon gate --help: does not cross-reference docs/CLI.md's exit-code section"
  fi

  if grep -qF "readonly" <<<"$gate_help" && grep -qF "trusted" <<<"$gate_help"; then
    pass "pantheon gate --help: states the readonly/trusted execution-tier safety note"
  else
    fail "pantheon gate --help: missing the execution-tier safety note"
  fi

  # The tier note must stay HONESTLY SCOPED (Codex P1 on this epilog's own PR): readonly
  # tool-scopes the claude lane only — codex/gemini/cursor have no equivalent mechanism
  # (SECURITY.md's scope notes). An unscoped "safe against untrusted PR content" claim here
  # would tell a --provider codex user they have a protection they do not have.
  # Pin DISTINCTIVE fragments of the tier paragraph itself, not the bare word "claude" — that
  # word already appears in the --provider flag help, so a check on it alone stays green even
  # with the whole tier paragraph deleted (Codex finding: green-by-construction). Both fragments
  # are single-line in the rendered epilog, so the greps survive argparse's wrapping.
  if grep -qF "Only the claude lane can do that" <<<"$gate_help" \
     && grep -qF -- "--execution trusted. trusted restores full Bash" <<<"$gate_help" \
     && ! grep -qF "safe against untrusted" <<<"$gate_help"; then
    pass "pantheon gate --help: tier safety note is scoped to the claude lane (no blanket safety claim)"
  else
    fail "pantheon gate --help: tier note overclaims, or its claude-lane scoping paragraph is missing/degraded"
  fi

  if grep -qF "gate.conf" <<<"$gate_help" && grep -qF "base-pinned" <<<"$gate_help"; then
    pass "pantheon gate --help: cross-references gate.conf and its base-pinned keys"
  else
    fail "pantheon gate --help: missing the gate.conf cross-reference"
  fi

  if grep -qF "pantheon gate --pr 42 --dry-run" <<<"$gate_help"; then
    pass "pantheon gate --help: has the --dry-run worked example"
  else
    fail "pantheon gate --help: missing the --dry-run worked example"
  fi

  if grep -qF "pantheon counsel --pr 42" <<<"$counsel_help"; then
    pass "pantheon counsel --help: has a worked example"
  else
    fail "pantheon counsel --help: missing a worked example"
  fi
else
  fail "pantheon.cli is NOT importable — cannot run the Part H equivalent"
fi

echo
echo "execution-tier-python fixtures: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
