#!/usr/bin/env bash
# tests/test-setup-smoke.sh — clean-machine smoke test for the setup story: required
# binaries, the existing fixture suites, install.sh into a fresh scratch repo, bootstrap.sh
# into a fresh scratch prefix, and a `pantheon gate --branch --dry-run` with what that installed.
#
# No test framework — plain bash, `bash tests/test-setup-smoke.sh` is the whole invocation.
# Wired into .github/workflows/ci.yml (built and run inside Dockerfile.smoke, ubuntu:24.04, so
# it exercises real GNU coreutils and a real `timeout` — the non-fallback path this repo's
# macOS-based development can't exercise directly).
#
# A stage that can't run here is SKIPPED loudly, with the reason, never silently left out.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PASS=0
FAIL=0
SKIP=0

pass() { echo "PASS $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL $1"; FAIL=$((FAIL + 1)); }
skip() { echo "SKIPPED $1 -- $2"; SKIP=$((SKIP + 1)); }

section() { echo; echo "== $1 =="; }

# ---------------------------------------------------------------------------
# Stage 1 — required binaries. See docs/SETUP.md's Prerequisites table: git and python3 for the CLI,
# curl/tar only for bootstrap.sh's remote-fetch path. jq isn't a runtime dependency, but
# tests/test-verdict-decision-python.sh parses JSON with it. shellcheck isn't one either, but this repo's
# own CI lints every shell file with it.
# ---------------------------------------------------------------------------
section "Stage 1: required binaries"
for bin in bash git python3 curl tar shellcheck; do
  if command -v "$bin" >/dev/null 2>&1; then
    pass "binary present: $bin"
  else
    fail "binary present: $bin"
  fi
done

# ---------------------------------------------------------------------------
# Stage 2 — the existing fixture suites, unmodified.
# ---------------------------------------------------------------------------
section "Stage 2: existing fixture suites"
if bash "$ROOT/tests/test-verdict-decision-python.sh"; then
  pass "tests/test-verdict-decision-python.sh"
else
  fail "tests/test-verdict-decision-python.sh"
fi

if bash "$ROOT/tests/test-install.sh"; then
  pass "tests/test-install.sh"
else
  fail "tests/test-install.sh"
fi

# ---------------------------------------------------------------------------
# Stage 2b — the `pantheon` Python package's own quality gates (ruff lint+format, mypy, pytest),
# run against a real, clean-machine `pip install` of the package (not just the dev-checkout
# `PYTHONPATH=` trick the other Python-port suites use) — proves the package actually installs
# and its `pantheon` console script resolves on PATH, on real Linux/GNU coreutils, not just this
# repo's macOS dev loop. ruff/mypy/pytest are build-time-only tooling (never a runtime
# [project.dependencies] entry — the stdlib-only runtime constraint is unaffected), installed
# into an isolated venv here so this stage never needs `--break-system-packages` against the
# container's system Python (Ubuntu 24.04 marks it externally-managed, PEP 668).
# ---------------------------------------------------------------------------
section "Stage 2b: pantheon Python package — pip install + ruff/mypy/pytest quality gates"

if ! command -v python3 >/dev/null 2>&1; then
  skip "pantheon package quality gates" "python3 not on PATH"
else
  VENV_DIR_BASE="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
  [ -n "$VENV_DIR_BASE" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
  VENV_DIR="$VENV_DIR_BASE/venv"
  if python3 -m venv "$VENV_DIR" >/dev/null 2>&1; then
    pass "created an isolated venv for the pantheon package install"

    if "$VENV_DIR/bin/pip" install --quiet -e "$ROOT" ruff mypy pytest 2>/tmp/pip-install-err.$$; then
      pass "pip install -e . (plus ruff/mypy/pytest as build-time-only tooling) succeeded"

      if "$VENV_DIR/bin/pantheon" --help >/dev/null 2>&1; then
        pass "the installed 'pantheon' console script runs (--help exits 0)"
      else
        fail "the installed 'pantheon' console script failed to run"
      fi

      if ( cd "$ROOT" && "$VENV_DIR/bin/ruff" check pantheon/ tests/test_*.py ); then
        pass "ruff check pantheon/ tests/test_*.py is clean"
      else
        fail "ruff check pantheon/ tests/test_*.py reported findings"
      fi

      if ( cd "$ROOT" && "$VENV_DIR/bin/ruff" format --check pantheon/ tests/test_*.py ); then
        pass "ruff format --check pantheon/ tests/test_*.py is clean"
      else
        fail "ruff format --check pantheon/ tests/test_*.py reported unformatted files"
      fi

      if ( cd "$ROOT" && "$VENV_DIR/bin/mypy" ); then
        pass "mypy (pyproject.toml's [tool.mypy] config) is clean"
      else
        fail "mypy reported findings"
      fi

      if ( cd "$ROOT" && "$VENV_DIR/bin/pytest" -q ); then
        pass "pytest (the jqjson-matrix + pure-function-seam unit layer) passes"
      else
        fail "pytest reported failures"
      fi
    else
      fail "pip install -e . (plus ruff/mypy/pytest) failed (see /tmp/pip-install-err.$$)"
    fi
  else
    fail "could not create a venv for the pantheon package install"
  fi
  rm -rf "$(dirname "$VENV_DIR")"
fi

# ---------------------------------------------------------------------------
# Stage 3 — install.sh, all four flags, against a freshly git-init'ed scratch repo (not this
# repo's own checkout — a clean-machine install has no relationship to review-pantheon's tree).
# ---------------------------------------------------------------------------
section "Stage 3: install.sh --claude --cursor --codex --gemini against a fresh scratch repo"
SCRATCH_REPO="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
[ -n "$SCRATCH_REPO" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
git init --quiet "$SCRATCH_REPO"

if "$ROOT/install.sh" "$SCRATCH_REPO" --claude --cursor --codex --gemini >/dev/null; then
  pass "install.sh exits 0 against a fresh git-init scratch repo"
else
  fail "install.sh exited nonzero against a fresh git-init scratch repo"
fi

for f in \
  ".github/review-agents/artemis.md" \
  ".github/workflows/review.yml" \
  "REVIEW_RULES.md" \
  ".claude/agents/artemis.md" \
  ".claude/commands/counsel.md" \
  ".cursor/agents/artemis.md" \
  ".agents/skills/artemis/SKILL.md" \
  ".gemini/commands/artemis.toml"
do
  if [[ -f "$SCRATCH_REPO/$f" ]]; then
    pass "install.sh: $f landed"
  else
    fail "install.sh: $f missing"
  fi
done

# No vendored pantheon/ package any more (issue #36) — the generated thin caller delegates all
# gate logic to review-pantheon's own action.yml checkout at github.action_path.
if [[ ! -e "$SCRATCH_REPO/.github/review-agents/pantheon" ]]; then
  pass "install.sh: no vendored pantheon/ package (nothing left to base-pin against)"
else
  fail "install.sh: a pantheon/ package was vendored — should be dead weight since action/review.yml was deleted"
fi

rm -rf "$SCRATCH_REPO"

# ---------------------------------------------------------------------------
# Stage 4 — bootstrap.sh into a fresh scratch prefix, and prove the installed `pantheon` package's
# console scripts resolve from THAT prefix (not from $ROOT) by invoking it with $ROOT nowhere on
# PATH or in the working directory. tests/test-bootstrap-release-e2e.sh covers the
# `--version`/release-fetch path's own prefix layout in more depth, including persona resolution
# from a real, non-editable site-packages install (package data, not a separate on-disk copy —
# bootstrap.sh doesn't vendor agents/*.md into $PREFIX at all) — this stage is the plain,
# local-checkout install path.
# ---------------------------------------------------------------------------
section "Stage 4: bootstrap.sh into a fresh scratch prefix"
SCRATCH_PREFIX_BASE="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
[ -n "$SCRATCH_PREFIX_BASE" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
SCRATCH_PREFIX="$SCRATCH_PREFIX_BASE/.review-pantheon"

if "$ROOT/bootstrap.sh" --prefix "$SCRATCH_PREFIX" >/dev/null; then
  pass "bootstrap.sh exits 0 against a fresh scratch prefix"
else
  fail "bootstrap.sh exited nonzero against a fresh scratch prefix"
fi

if [[ -e "$SCRATCH_PREFIX/venv/bin/pantheon" ]]; then
  pass "bootstrap.sh: venv/bin/pantheon landed in prefix"
else
  fail "bootstrap.sh: venv/bin/pantheon missing from prefix"
fi

# Run it from an unrelated directory, via its absolute prefix path — proves the installed venv
# resolves correctly from a prefix install, not just from an in-repo checkout.
NEUTRAL_DIR="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
[ -n "$NEUTRAL_DIR" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
# NO_COLOR: Python 3.14's argparse colorizes --help, and it honors FORCE_COLOR even when
# stdout is a pipe. A contributor with FORCE_COLOR set in their shell would otherwise get
# ANSI escapes wrapped around "usage:" and this anchored grep would fail on a perfectly
# healthy install. CI does not set it, so the breakage only ever shows up locally — the
# environment-dependent-test shape this repo keeps finding.
PREFIX_HELP_OUT="$(cd "$NEUTRAL_DIR" && NO_COLOR=1 "$SCRATCH_PREFIX/venv/bin/pantheon" --help 2>&1)"
PREFIX_HELP_STATUS=$?
rm -rf "$NEUTRAL_DIR"

if [[ $PREFIX_HELP_STATUS -eq 0 ]] && grep -q "^usage: pantheon " <<<"$PREFIX_HELP_OUT"; then
  pass "bootstrap.sh: pantheon --help resolves from the prefix venv and runs"
else
  fail "bootstrap.sh: pantheon --help failed from the prefix (status=$PREFIX_HELP_STATUS): $PREFIX_HELP_OUT"
fi

# A dry run on a real branch: everything up to calling a model, with the installed command.
REPO_DIR="$(mktemp -d)" || { echo "FATAL: mktemp -d failed" >&2; exit 1; }
[ -n "$REPO_DIR" ] || { echo "FATAL: empty scratch dir" >&2; exit 1; }
g() { git -C "$REPO_DIR" -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false "$@"; }
g init -q -b main
echo "one" > "$REPO_DIR/a.txt"
g add a.txt && g commit -qm base && g update-ref refs/remotes/origin/main HEAD
echo "two" > "$REPO_DIR/a.txt"
g checkout -q -b change && g commit -qam change
DRYRUN_OUT="$(cd "$REPO_DIR" && "$SCRATCH_PREFIX/venv/bin/pantheon" gate --branch main --dry-run 2>&1)"
DRYRUN_STATUS=$?
if [[ $DRYRUN_STATUS -eq 0 ]] && grep -q 'apollo: a prompt of' <<<"$DRYRUN_OUT" \
  && grep -q '| Agent | Verdict | Top finding |' <<<"$DRYRUN_OUT"; then
  pass "pantheon gate --branch main --dry-run builds both prompts and the verdict table"
else
  fail "pantheon gate --branch main --dry-run failed (status=$DRYRUN_STATUS): $DRYRUN_OUT"
fi
rm -rf "$REPO_DIR"

rm -rf "$(dirname "$SCRATCH_PREFIX")"

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo
echo "setup-smoke: $PASS passed, $FAIL failed, $SKIP skipped"
[[ "$FAIL" -eq 0 ]]
