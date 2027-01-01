# Contributing

## Ground rules

- **PRs only.** `dev` is the base branch and is ruleset-protected; `main` is the release branch.
  Both are PR-only, and neither ruleset has a bypass. A PR into `dev` needs four passing checks:
  `lint-and-test`, `setup-smoke`, `composite-action-self-check` and `review` (this repo's own gate,
  `.github/workflows/review-gate.yml`, which runs the released `@v1`).
- **This repo reviews its own PRs with the same panel it ships, then a human decides.** CI's
  `composite-action-self-check` job runs a live self-test of `action.yml` against this repo's own
  PRs (Artemis + Apollo) — **when it runs.** The step only fires on a `pull_request` event with the token secret present, and
  is a no-op skip notice otherwise. When it does run, a red or unverified result fails the job. So the
  honest claim is two-layered: any verdict the twins DO post is fail-closed (a missing or unparseable
  one reads `UNVERIFIED`, never green — DESIGN.md rule 2), but CI passing does not by itself guarantee
  a twin review ran. A human reads and decides either way; the gate informs that decision, never
  replaces it.
- **Gate your branch before you open the PR.** `pantheon gate --branch` runs the same twins against
  your local diff, so the PR opens hardened instead of becoming the debugger. Commit first (the gate
  reads commits, not the dirty tree), then:

  ```bash
  pantheon gate --branch          # base: the remote's default branch; or: --branch main
  ```

  Bound yourself to 2–3 runs. If a finding survives and you judge it invalid, refute it in the PR
  body under a "Pre-gate: unresolved findings" heading — never drop it silently. CI's twins remain
  the enforcement floor; this makes their pass cheap.
- **Findings get fixed or tracked — never silently dropped.** Address a finding in the same PR, or
  open an issue for it and resolve the review thread pointing at that issue number. A review thread
  left unresolved with nothing linked is the one state this repo doesn't allow.

## Dev setup

```bash
git clone https://github.com/G-Schumacher44/review-pantheon.git
cd review-pantheon
```

Prerequisites (bash, git, python3, Claude Code for real reviews): see
[docs/SETUP.md](docs/SETUP.md#prerequisites) for the full table and what each one gates.

**The test map is [tests/README.md](tests/README.md)** — the canonical per-file list of both the
bash fixture suites and the pytest unit layer, with what each covers. Run one suite, or the ones
relevant to your change:

```bash
bash tests/test-verdict-decision-python.sh   # any one bash suite
pytest -q                                     # the whole pytest layer
```

**Shellcheck.** CI runs `shellcheck` repo-wide against every `*.sh` file — run it locally before
pushing, same invocation `.github/workflows/ci.yml` uses:

```bash
find . -type f -name '*.sh' -not -path './.git/*' -print0 | xargs -0 -n1 shellcheck
```

**Container-verify for shell-heavy changes.** `Dockerfile.smoke` exists because this repo's
day-to-day development is macOS and the setup story targets Linux CI too — GNU coreutils behavior
doesn't always round-trip. "Passes on my Mac" is not a pass for anything touching `install.sh`,
`bootstrap.sh`, or how Claude Code is started. Build and run it before pushing:

```bash
docker build -f Dockerfile.smoke -t review-pantheon-smoke .
docker run --rm review-pantheon-smoke
```

## Using Claude Code

If you use Claude Code here, `.claude/` adds a check. It stops a commit, push or post that would
put a private detail in this public repository: a path on your computer, a key, a link to a Claude
session, or the name of one of your private repositories. It runs on your computer. To know those
names, it asks GitHub through your own `gh` sign-in and keeps them in `~/.cache` for a day.
Without `gh`, it looks up the repositories cloned beside this one and says that it may miss some.
There are two checks, and either one can stop a command.

It also stops text that it can't read before the command runs, like a PR body that another command
builds. Write the text to a file first, or run the two steps as separate commands.
When a command has loops, brackets, variables or a script in it, the whole command has to be free
of private details. Run the step that posts as a command of its own. The name and email on a commit
count too.
A reply to a review thread is a command of its own too, with its text in quotes or in a file. The hook shows the form.
For text that a script builds, it only warns.

To let through text that is fine here, add that exact text on its own line in `.public-text-allow`
at the root of the repo. The files in `.claude/` are copies. The maintainer keeps and tests the
originals, so please open an issue instead of editing them.

## Design constraints

`DESIGN.md` is the contract, not a suggestion — read it before changing anything under `agents/` or
`pantheon/`. A few rules bite contributors most often:

- **Fail-closed everywhere.** A missing, empty, or unparseable verdict (or any gate-behavior signal)
  must degrade toward the safer failure, never toward a silent pass.
- **One canonical persona per agent.** `agents/<name>.md` is the only hand-maintained copy; both
  runners load that file. A persona is never inlined or forked per-runtime.
- **Docs match code — rule 5.** If `DESIGN.md` and an implementation disagree, that's a bug in one
  of them. Fix the divergence in the same PR that introduced it; don't leave the doc stale.
- **Current-state only, no fix-round narrative.** `DESIGN.md`, `SECURITY.md`, and this file describe
  what's true now — not how it got that way. No round-numbered retries, no earlier-attempt or
  old-fix recaps, no past-tense "we used to…" asides. A PR's own diff and commit history are the
  changelog; a doc that accumulates its own fix history becomes unreadable. CI's doc-lint step
  (`.github/workflows/ci.yml`) fails the build if those markers appear in any of the three — see that
  step's comment for the exact pattern.
- **Base-pinned provenance for anything the gate reads that shapes its own behavior** (personas,
  the verdict rules, settings, house rules, specs) — read from the base commit or from this package. See the
  table in DESIGN.md's ["Security posture"](DESIGN.md#security-posture).
- **A reviewer never gets another tool.** Anything a reviewer needs goes through `pantheon/reviewtools.py`,
  and answers from the pinned commits only. A new tool there is a change to the contract, so it starts in
  `DESIGN.md`.
- **Every new fixture must be shown failing against the pre-fix code.** A test that was never red
  proves nothing about the fix it covers, and reviewers will ask for it.

## Scope

See the [issues list](https://github.com/G-Schumacher44/review-pantheon/issues) for open work and
known gaps. `pantheon` (the Python package, stdlib-only) is the CLI, full stop — there is no other
runtime and no deprecation window. New work targets `pantheon/`.

## License

MIT. Contributions are accepted under the same license as the rest of the repo — see
[LICENSE](LICENSE).
