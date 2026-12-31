# Test map

Two layers, each a standalone fixture test — no runner orchestration needed. This file is the
canonical, complete list of both; CI's sync-check (`.github/workflows/ci.yml`) asserts every row and
both prose counts against `git ls-tree -r tests/` on every PR, so a drift between a table and the
actual tree fails closed instead of rotting silently. DESIGN.md's "Layout" section points here
rather than re-listing, per DESIGN.md rule 5.

## Bash fixture suites

Black-box tests against the CLI, or unit tests for `install.sh` / `bootstrap.sh` / `release.yml`'s
own logic. Each is a self-contained script (10 files; verified against `git ls-tree -r tests/*.sh`):

| Script | Covers |
|---|---|
| `tests/test-verdict-decision-python.sh` | `pantheon.verdict` — the verdict-decision rule (schema validation, the blocker invariant, per-agent vocabulary mapping), driven via `python3 -m pantheon.verdict` as a real subprocess. |
| `tests/test-base-pinned-read-python.sh` | `pantheon.basepin` — base-SHA-pinned reads, including the symlink-resolution and trailing-slash edge cases. Drives `python -m pantheon.basepin` as a real subprocess. |
| `tests/test-render-comment-python.sh` | `pantheon.render` — the combined-PR-comment renderer, driven via `python3 -m pantheon.render` as a real subprocess. |
| `tests/test-json-boundary.sh` | `pantheon/jqjson.py`, the single jq-compatible JSON parse/serialize boundary — a mechanical assertion that `pantheon/verdict.py` and `pantheon/render.py` route every JSON parse/serialize through it, never Python's `json` module directly. |
| `tests/test-install.sh` | `install.sh`'s editor/CLI projection targets and its gate-file install (personas, the generated thin-caller workflow — including the GENERATED-marker refresh/skip ownership contract), the upgrade from what 0.5.1 installed, and that every file installed today can be replaced by a later release. |
| `tests/test-action-refs.sh` | Every `github.action_path` reference in `action.yml` resolves, plus SHA-pin checks. |
| `tests/test-setup-smoke.sh` | Clean-machine setup story — runs inside `Dockerfile.smoke` in CI, see CONTRIBUTING.md's container-verify section. |
| `tests/test-bootstrap-release.sh` | `bootstrap.sh`'s `--version`/release-fetch, unit-level: URL builders, checksum verify (happy + mismatch), offline flag validation. |
| `tests/test-bootstrap-release-e2e.sh` | The same `--version` path, integration-level: a real stubbed-`curl` checksum-verified fetch through extraction and a working `install.sh` run, plus the `pantheon` package venv installing and running from the fetched prefix. |
| `tests/test-release-tag-gates.sh` | `.github/workflows/release.yml`'s two tag gates: strict-semver validation and the `origin/main`-ancestry check. |

Run one, or the ones relevant to your change:

```bash
bash tests/test-verdict-decision-python.sh
```

## Pytest unit layer

Collected via `pyproject.toml`'s `[tool.pytest.ini_options]` (`tests/test_*.py` only — never the
black-box `tests/test-*.sh` suites above). Scope policy, binding: pure-function seams and
`pantheon/jqjson.py`'s own edge-case matrix (non-standard constants, overflow/underflow numbers,
excess-precision decimals, trailing-zero-formatted decimals, lone surrogates, the `_RawBigNumber`
placeholder-collision-avoidance guarantee) plus pure-function seams no black-box suite drives
directly, and whole reviews against a stand-in for Claude Code (`tests/conftest.py`). **No 1:1 duplication of the black-box exams** — a pytest
file that would just re-run scenarios a `tests/test-*-python.sh` suite already covers as a black box
doesn't get written; each file's own docstring states what black-box coverage it complements, not
repeats (16 files, `tests/test_*.py`; verified against `git ls-tree -r tests/test_*.py`):

| Script | Covers |
|---|---|
| `tests/test_action.py` | `pantheon.action`, the action's Review step: what it takes from the event, forks, counsel mode, and that a file in the checkout can't stand in for a module. Also the shape of `action.yml`: which step holds which credential. |
| `tests/test_action_guard.py` | `tests/check_action_expressions.py` itself — one planted violation per YAML syntax form (block-scalar `run:`, single-line `run:`, `pull_request_target`, missing `env:` binding) plus the clean counterparts. The guard is CI's only enforcement of three SECURITY.md claims, so it needs a test that proves it can fail. |
| `tests/test_basepin.py` | `pantheon.basepin`: a file git lists but can't read is refused, never taken as absent. |
| `tests/test_claude_install.py` | `pantheon.claude_install`: a download with the wrong hash, or with anything but the one program in it, isn't installed. |
| `tests/test_cli.py` | `pantheon gate` and `pantheon counsel` from argument to exit code, `gate.conf` from the base branch, how the base is chosen, and what a removed option says. |
| `tests/test_git.py` | `pantheon.git`: git is found, started and configured without asking the repo under review, and the repo is the nearest folder with a `.git`. |
| `tests/test_install.py` | `install.sh` keeps its writes inside the target repo. |
| `tests/test_jqjson.py` | `pantheon.jqjson`'s four functions directly and in isolation, parametrized across the JSON-boundary edge-case matrix. |
| `tests/test_render.py` | `pantheon.render`'s `_redact_repo_root_in_value` (the DATA-level repo-root redactor) and `_machine_tail_text`'s redact-before-serialize ordering — direct pure-function coverage for the two helpers a black-box round-trip through the CLI shim (`tests/test-render-comment-python.sh`) would obscure. |
| `tests/test_review.py` | `pantheon.review`: what goes into a prompt and where it comes from, and what each way a run can end does to the verdict. |
| `tests/test_reviewer.py` | `pantheon.reviewer`: the command and environment a reviewer gets, and that a run offering another tool, or going wrong in any other way, gives no verdict. |
| `tests/test_reviewtools.py` | `pantheon.reviewtools`: nothing outside the three commits can be read, a change can't hide part of itself, and a broken answer from git never passes for a small change. |
| `tests/test_specs.py` | `pantheon.specs`: which files count as a change's own spec, which are agreed and which are only the author's claim, and that the prompt says so when there is none. |
| `tests/test_verdict.py` | `pantheon.verdict` on answers that are very long or deep, and what the comment says about them. |
| `tests/test_version.py` | The version a checkout reports when the package isn't installed. |
| `tests/test_workflow_shape.py` | The consumer-facing workflow shape as an enforced control: plain `pull_request` trigger, no `pull_request_target`/`workflow_run`, least-privilege permissions, `persist-credentials: false`. |

```bash
pytest -q
```
