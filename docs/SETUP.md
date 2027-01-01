# Setup — install, first run, troubleshooting

This doc's job is narrow: get `pantheon` installed and prove it works once, through the
zero-token `--dry-run` demo. For everything past that — every flag, every `gate.conf` key,
exit codes — [CLI.md](CLI.md) is the reference you come back to; this doc
points into it rather than re-explaining flags. For the zero-footprint, Action-only surface (no
CLI, no files in your repo), see
[Way C](#way-c--published-action-zero-repo-footprint-action-only) below. Binding contract:
`DESIGN.md`. Doc index: [docs/README.md](README.md).

`pantheon` is the CLI — `pantheon gate` / `pantheon counsel`, stdlib-only with no runtime
dependency. Shortest installs, straight from a package manager:

```bash
pipx install review-pantheon                        # PyPI (or: pip install review-pantheon)
brew install g-schumacher44/tap/review-pantheon      # Homebrew tap
```

Either gives you the `pantheon` command; the ways below cover the
repo-gate install (Way A/C) and the from-checkout/user-prefix alternatives (Way B).

## Prerequisites

| Tool | Needed for | Notes |
|---|---|---|
| `bash` | `install.sh` and `bootstrap.sh` | 3.2+ (stock macOS) through 5.x (Linux). No bashisms newer than that. **Windows:** the CLI needs a POSIX system — use WSL. Git Bash is not enough. The Action surface runs on GitHub's Linux runners and works from any OS with no local shell at all. |
| `git` | Everything | It must be in `/usr/bin`, `/bin`, `/usr/local/bin` or `/opt/homebrew/bin`. `PATH` is ignored on purpose, so if yours is elsewhere (Nix, MacPorts, conda, Homebrew on Linux), symlink it there. |
| `python3` (>=3.9) | Everything | The interpreter is all it needs. There are no packages to install. |
| `claude` (Claude Code), signed in | A real review from the CLI | Check with `claude auth status`. `--dry-run` doesn't need it. The GitHub Action installs its own. |
| `curl` | `bootstrap.sh` remote-fetch (`curl \| bash`) only | Only needed for the no-local-checkout install path — fetches the repo tarball from GitHub's codeload endpoint. Not needed for a local-checkout install, `install.sh`, or normal CLI/Action use. |
| `tar` | `bootstrap.sh` remote-fetch (`curl \| bash`) only | Extracts the tarball `curl` fetches. Same scope as `curl` above — not needed otherwise. |

## Ways to install

<details>
<a name="way-a--vendored-install-installsh-files-land-in-your-repo"></a>
<summary><strong>Way A — vendored install (<code>install.sh</code>): files land in your repo</strong></summary>

```bash
git clone <this repo> review-pantheon
./review-pantheon/install.sh /path/to/your-repo
```

Copies the five personas and a `REVIEW_RULES.md` house-rules template into your target repo
(`.github/review-agents/`, `REVIEW_RULES.md`), and GENERATES a thin-caller
`.github/workflows/review.yml` that calls this repo's own published composite
action, pinned to a full commit SHA rather than a moving tag — see that generated file's own
header comment for the pin and how to re-pin it. The runner needs to reach github.com for the action and
registry.npmjs.org for Claude Code. What Way A still gets you over Way C: the
personas and house-rules template land in your repo's own history, so a target repo can fork a
persona. The generated workflow already uses those copies (its `personas_path` input is on), read
from the PR's base branch. Add
`--claude --cursor --codex --gemini` to also generate in-editor/in-CLI entries that run `pantheon` — for Claude
Code that's all five personas, the four canonical skills (`gate`, `counsel`, `spec-driven`,
`design-contract` — `.claude/skills/<name>/SKILL.md`), and `/counsel` + `/gate` commands; other
tools get their own best-effort per-tool entries (see DESIGN.md). They need the `pantheon` CLI, 0.6.0
or newer. Idempotent — see
`install.sh`'s own header comment and the README's [Quick start](../README.md#quick-start).
A re-run refreshes the generated workflow, and the agent, skill and command files that an earlier release
installed for `--claude`, `--cursor`, `--codex` or `--gemini`, unless you edited them. It never overwrites
any other file that differs from the shipped one. It lists those. To get the new version of one, delete it and
re-run, but keep a file that holds your own rules or changes. Just after a release, the workflow can still pin
the release before it. Its header says which one it is.

Way A's `install.sh` doesn't touch the CLI at all — only the Action. You still install the CLI
surface (`pantheon gate`) separately: `pipx install review-pantheon` or
`brew install g-schumacher44/tap/review-pantheon` (both above) cover it in one line; a
`pip install -e .` checkout is for developing against this repo, not the default path.

**Post-install checklist:**

1. Set the repo secret `CLAUDE_CODE_OAUTH_TOKEN`. Mint one with `claude setup-token`
   (interactive, requires a Claude Code subscription), then store it with
   `gh secret set CLAUDE_CODE_OAUTH_TOKEN`.
2. Merge the PR that adds these files, then set the repo variable `REVIEW_GATE_ENABLED=true` (the
   workflow no-ops without it). In that order: the workflow reads the personas from the base branch,
   so with the variable already set, the install PR itself fails its check.
3. `.github/workflows/review.yml` ships pinned to a real, verified `review-pantheon` release
   commit (see that file's header comment for the release and how to re-pin) — confirm that pin
   still matches a release you trust before relying on this gate.
4. Open a test PR with a deliberately planted blocker and confirm the gate goes **red** first.
5. Only after step 4 passes, consider making the check required.
   On a repository that accepts outside contributions, read
   [SECURITY.md's "Fork pull requests"](../SECURITY.md#fork-pull-requests) first: fork PRs
   cannot be gated (GitHub withholds secrets from fork runs), so the check passes on them
   **because it skipped** — a required green there does not mean the PR was reviewed.

</details>

<details>
<summary><strong>User-level install (<code>install.sh --user</code>): personas follow you across every repo</strong></summary>

```bash
./review-pantheon/install.sh --user --claude --cursor --codex --gemini
```

Same generators as Way A's `--claude`/`--cursor`/`--codex`/`--gemini`, run at **user level**
(`$HOME`) instead of into a target repo, so all five personas are available in every project
on the machine without re-installing per-repo. No target-repo argument — `--user` errors if one
is given — and at least one tool flag is required. The gate files (the generated workflow,
personas, `REVIEW_RULES.md`) are **not** installed under `--user`: a PR gate belongs to one
repo's CI, so run plain `install.sh /path/to/repo` (Way A) per repo for those.

Verified per tool against each tool's current official docs (see `install.sh`'s own
`install_claude`/`install_cursor`/`install_codex`/`install_gemini` comment blocks for the exact
sources) — all four have a documented user-level location, the same relative layout as the
repo-level one:

| Tool | User-level destination |
|---|---|
| **Claude Code** | `$HOME/.claude/agents/*.md` (entries that run `pantheon`) + `$HOME/.claude/skills/{gate,counsel,spec-driven,design-contract}/SKILL.md` (skills verbatim) + `$HOME/.claude/commands/{counsel,gate}.md` |
| **Cursor** | `$HOME/.cursor/agents/*.md` |
| **Codex CLI** | `$HOME/.agents/skills/<name>/SKILL.md` |
| **Gemini CLI** | `$HOME/.gemini/commands/*.toml` |

Gemini CLI note: a project-level `.gemini/commands/<name>.toml` always wins over the user-level
copy when a name collides — so if you also run Way A's `--gemini` in a given repo, that repo's
own personas take priority over the ones installed by `--user`, per Gemini CLI's own documented
precedence rule.

Same idempotency contract as Way A — `install.sh` reuses the identical generator functions,
parameterized by destination root, not a duplicated code path.

</details>

<details>
<a name="way-b--user-level-install-bootstrapsh-zero-repo-footprint"></a>
<summary><strong>Way B — user-level install (<code>bootstrap.sh</code>): zero repo footprint</strong></summary>

```bash
git clone <this repo> review-pantheon
./review-pantheon/bootstrap.sh --prefix ~/.review-pantheon
export PATH="$HOME/.review-pantheon/venv/bin:$PATH"
```

Installs the `pantheon` package into a venv under the prefix — `pantheon`
lands in `$PREFIX/venv/bin`, and the five personas install as that package's own package data
(resolved via `importlib.resources`, not a separate on-disk copy). Nothing is written into any
target repo either way. Add the printed `export PATH=...` line to your shell rc
yourself (`bootstrap.sh` won't edit it for you). From then on, `pantheon gate --branch` works
from inside any repo. This is the CLI surface only — it doesn't install the GitHub Action; pair it with Way A
or Way C in a given repo if you want both surfaces.

Also works via `curl | bash`:

```bash
curl -fsSL https://raw.githubusercontent.com/G-Schumacher44/review-pantheon/dev/bootstrap.sh | bash -s -- --prefix ~/.review-pantheon
```

`bootstrap.sh` detects it isn't running from a local checkout and fetches a tarball of the repo
via GitHub's codeload endpoint instead. If that fetch fails, it prints the HTTP status and a
`git clone` fallback command.

Idempotent: the prefix holds only the `pantheon` package venv (the agent personas ship inside
it as package data — nothing is vendored as loose files anymore), and `python3 -m venv`/`pip
install` are themselves safe to re-run — a re-run picks up a changed source tree automatically,
with no stale-file caveat. Upgrading an existing prefix is just re-running the script.

Want to pin to a specific tagged release instead of tracking `dev`'s current HEAD? Add
`--version vX.Y.Z` to the remote-fetch (`curl | bash`) form above — it fetches that release's
checksummed tarball and verifies it (`sha256sum`/`shasum`) before extracting, dying loud on a
mismatch rather than installing an unverified archive. See RELEASING.md for how tags get cut.

</details>

<details open>
<a name="way-c--published-action-zero-repo-footprint-action-only"></a>
<summary><strong>Way C — published action: zero repo footprint, Action-only</strong></summary>

Skip `install.sh` and `bootstrap.sh` entirely. Copy [`examples/review-gate.yml`](../examples/review-gate.yml)
to `.github/workflows/review-gate.yml` in your repo and wire one secret — that file is the
whole install. `action.yml` at this repo's root is a composite GitHub Action; the `uses:
G-Schumacher44/review-pantheon@v1` reference reads everything it needs from its own checkout, so nothing
lands in your repo at all. **`@v1` tracks the latest release — it moves when a new one is cut
(see [RELEASING.md](../RELEASING.md)); pin a full commit SHA instead if you want updates on
your own schedule**, which is exactly the trade Way A's generated workflow makes for you.
See `DESIGN.md`'s ["Published
action"](../DESIGN.md#published-action) section for what's bundled, what's overridable
(`personas_path`, `agents`, `rules_file`, `spec_file`, `model`).

### Model and spec

Two inputs in the workflow's `with:` block decide most of what a review is worth. On the command line
the same two are keys in `gate.conf` ([CLI.md](CLI.md)).

| Input | Default | What it does |
|---|---|---|
| `model` | `opus` | The Claude model for every agent: an alias (`opus`, `sonnet`) or a full model id. |
| `spec_file` | `DESIGN.md` | The doc Apollo holds every PR to, read from the PR's base branch. |

**Model.** `opus` costs more per review than `sonnet` and finds more. An alias follows the Claude Code
version the action installs, so `opus` means the newest Opus that version supports. `default` lets
Claude Code pick by sign-in: Sonnet for a `claude setup-token` token, Opus for an API key. On a
subscription, reviews draw on your plan's limits, and Opus uses them faster.

**Spec.** Put the path to whatever doc your team treats as binding. A PR can't change the copy it's
judged by, because the file is read from the base branch. If it isn't there, Apollo says so at the top
of his summary and judges the PR against its own description and any other specs in the repo
(DESIGN.md, ["Apollo's specs"](../DESIGN.md#apollos-specs)).

`action.yml`'s auth surface is deliberately narrow — exactly two inputs, and it fails loud
unless exactly one is set:

| Route | Input | Notes |
|---|---|---|
| Claude Code OAuth token | `claude_code_oauth_token` | The stub's default; a token from `claude setup-token` or your Claude Code subscription. |
| Anthropic API key | `anthropic_api_key` | Pay-as-you-go via the Anthropic API. |

**Bedrock, Vertex and Foundry aren't supported on the action.** It takes one of the two inputs above and nothing
else. On the CLI, Bedrock and Vertex work through their environment variables ([CLI.md](CLI.md#signing-in)).

**Post-install checklist:**

1. Set the repo secret `CLAUDE_CODE_OAUTH_TOKEN` (or `ANTHROPIC_API_KEY` — wire whichever one
   into the stub's `with:` block; see the auth-surface table above). Mint the OAuth token with
   `claude setup-token` (interactive, requires a Claude Code subscription), then store it with
   `gh secret set CLAUDE_CODE_OAUTH_TOKEN`.
2. Set the repo variable `REVIEW_GATE_ENABLED=true` (the workflow no-ops without it).
3. Open a test PR with a deliberately planted blocker and confirm the gate goes **red** first.
4. Only after step 3 passes, consider making the check required.
   On a repository that accepts outside contributions, read
   [SECURITY.md's "Fork pull requests"](../SECURITY.md#fork-pull-requests) first: fork PRs
   cannot be gated (GitHub withholds secrets from fork runs), so the check passes on them
   **because it skipped** — a required green there does not mean the PR was reviewed.

Want the personas and house rules in your own repo's history, and a pin that only moves when you say so? That's
Way A.

</details>

## First run — the demo

In any repo, on a branch with at least one commit that isn't on its base:

```bash
pantheon gate --branch --dry-run
```

It does the real work up to the point of calling a model: finds the base, reads the change, the house rules and
the specs, and builds each agent's prompt. Then it prints the verdict it would print, with `DRY_RUN` for each
agent. It costs nothing and changes nothing.

## First live run

```bash
pantheon gate --branch
```

Each agent reviews in turn, and the verdict is printed:

```markdown
### 🟢 **Clean pass**
No blocker or review-note findings from any agent — this reads as safe to merge on the gate's own signal.
Reviewed as a change to 'main'.

| Agent | Verdict | Top finding |
|---|---|---|
| artemis | 🟢 SHIP | — |
| apollo | 🟢 ACCEPT | — |

<details>
<summary>Full findings (0)</summary>
...
</details>

_review-pantheon — fails closed: a missing or unparseable verdict reads as NOT GATED, never as a pass._
```

When there is something to say, each agent gets a section with its verdict, a one-line summary, and its
findings: how serious, where, what is wrong, and how it fails. The agent's raw JSON is folded in below. On a
pull request, the action posts the same text as a comment. The colors are explained in
[DESIGN.md](../DESIGN.md#verdict-contract), and the exit codes in [CLI.md](CLI.md#exit-codes-and-the-verdict).

## Upgrading to 0.6.0

This release removes CLI options and `gate.conf` keys that the README had promised to keep within `v1`, and there
was no deprecation period. The promise now covers the action's inputs only.

**A workflow with `@v1`** needs one edit: add `edited` to the `types` under `pull_request`, as in the
[example](../examples/review-gate.yml). A pull request is then reviewed again when its base branch changes. A new
title or description starts a review too, with a comment of its own. The checkout step needs `fetch-depth: 0`,
as in the example. These things are different:

- The runner has to reach `registry.npmjs.org`, and it needs Linux or macOS on x64 or arm64.
- A result is yellow, and names the files, when the reviewer wasn't given the whole change. A change that adds
  or edits a program, an archive or a file over 10 MB is at best yellow. Yellow doesn't fail the check.
- `execution` and `github_token` do nothing, so you can remove them. `mode` has to be `gate` or `counsel`, in
  lower case.
- Pull requests that a bot opens are reviewed too, and use your plan or your API credit like any other. Dependabot's
  still can't be. To leave one out, add its name to the job's `if:`, as under
  ["Troubleshooting"](#troubleshooting).
- Apollo now also reviews a change to Markdown files alone if it touches a spec, the house rules, a persona or a
  file that instructs an agent, such as `CLAUDE.md`. That takes time and usage that such a change didn't before.
- Each agent gets 30 minutes.

**A workflow with a full commit SHA** stays on the release you pinned until you move it. For Way A, that is a
separate step after the release: a release can't hold its own commit SHA, so the `install.sh` inside 0.6.0 still
pins 0.5.3. Re-run `install.sh` from the `dev` branch once `WAY_A_PIN_RELEASE` near its top says `v0.6.0`, or put
0.6.0's commit SHA in your workflow's `uses:` line yourself and delete the first line of that file, so that
`install.sh` doesn't set it back. Add `edited` to the `types` there too. Delete the personas in
`.github/review-agents/` that you never edited before you re-run `install.sh`: it keeps the ones that are there,
and the old ones describe tools that reviewers no longer have.

**The CLI** reviews the checked-out branch, or the commit you name with `--commit`: `pantheon gate --branch` or
`pantheon counsel --branch`.

- It posts no comments. `gh` isn't needed.
- It keeps no record of earlier reviews, so every run reviews the whole change.
- Without a name, `--branch` means the remote's default branch. If the clone doesn't know which that is, name one.
- Every `gate.conf` key is read from the base branch, `model` too.
- [CLI.md](CLI.md#options-that-are-gone-since-060) lists the options that are gone and what to use instead.
- The entries that `install.sh --claude`, `--cursor`, `--codex` or `--gemini` made need the new CLI. Upgrade it,
  then run `git pull` in your clone of this repo and re-run its `install.sh` with the same flags.

## Troubleshooting

<details>
<summary>Draft pull requests aren't reviewed</summary>

The example workflows skip them. Mark the PR ready for review and the check runs.

</details>

<details>
<summary>UNVERIFIED verdicts — the causes</summary>

🟠 `UNVERIFIED` means there is no review to trust. It isn't a crash. The reason is in the output, on stderr for
the CLI and in the log of the Review step for the action. The usual ones:

1. **Claude Code didn't finish.** It isn't installed or signed in, it hit a usage limit, or it ran out of time.
2. **It didn't start this package's tools.** An organization that limits MCP servers has to allow one named
   `pantheon`.
3. **The verdict is malformed.** A required key is missing, a value has the wrong type (`"true"` in quotes isn't
   a boolean), or the word isn't one of that agent's own, such as `LGTM` from Artemis.
4. **It approved without looking.** The agent never opened the change.
5. **Its verdict wasn't a message of its own.** It has to come after every answer that the agent asked for. Run it
   again.

On the action, a clone that is too shallow stops the review too. Use `fetch-depth: 0`, as the examples do.

Note what does **not** cause UNVERIFIED: a verdict/findings mismatch (e.g. `verdict: SHIP` next
to a `severity: blocker` finding). That's the blocker invariant instead — it forces the color to
red, not unverified, because a well-formed object that contradicts itself is a known blocker, a
stronger signal than "not gated."

</details>

<details>
<summary>Not signed in</summary>

There is no login prompt during a review. Each agent reads `UNVERIFIED` instead. Run `claude auth status` first,
and `claude auth login` if it says you aren't.

</details>

<details>
<summary>It takes too long</summary>

Each agent gets 30 minutes. `REVIEW_GATE_TIMEOUT` sets another limit, in seconds. On the action, set it as an
`env:` of the job. An agent that runs out of time is `UNVERIFIED`, and the others still run.

</details>

<details>
<summary>The runner can't download Claude Code</summary>

The action gets it from `registry.npmjs.org`. A self-hosted runner with limited network access has to allow that
host. It needs Linux or macOS, on x64 or arm64.

</details>

<details>
<summary>Dependabot pull requests: the check always fails</summary>

GitHub gives Dependabot runs no Actions secrets, so the action's credential check stops the job. To keep
those PRs from failing, leave them out in the job's `if:` and review them yourself:

```yaml
if: ${{ vars.REVIEW_GATE_ENABLED == 'true' && github.event.pull_request.draft == false && github.actor != 'dependabot[bot]' }}
```

A skipped job counts as passing for a required check, so a green check there doesn't mean the PR was
reviewed.

</details>

<details>
<summary>"no persona for ..." or an import error</summary>

The install is incomplete. Reinstall it: `pipx reinstall review-pantheon`, `brew reinstall review-pantheon`, or
run `bootstrap.sh` again.

</details>
