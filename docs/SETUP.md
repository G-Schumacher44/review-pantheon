# Setup — install, first run, troubleshooting

This doc's job is narrow: get `pantheon` installed and prove it works once, through the
zero-token `--dry-run` demo. For everything past that — every flag, every `gate.conf` key, the
execution tiers, exit codes — [CLI.md](CLI.md) is the reference you come back to; this doc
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

Either gives you the `pantheon` and `pantheon-git-readonly` binaries; the ways below cover the
repo-gate install (Way A/C) and the from-checkout/user-prefix alternatives (Way B).

## Prerequisites

| Tool | Needed for | Notes |
|---|---|---|
| `bash` | `install.sh` and `bootstrap.sh` | 3.2+ (stock macOS) through 5.x (Linux). No bashisms newer than that. **Windows:** the CLI needs a POSIX system — use WSL. Git Bash is not enough. The Action surface runs on GitHub's Linux runners and works from any OS with no local shell at all. |
| `git` | Everything | The CLI locates the target repo via `git rev-parse --show-toplevel` and fetches PR refs directly (`refs/pull/<n>/head`) — no local branch checkout needed. `git` and `gh` must be in `/usr/bin`, `/bin`, `/usr/local/bin` or `/opt/homebrew/bin`. `PATH` is ignored on purpose, so if yours are elsewhere (Nix, MacPorts, conda, Homebrew on Linux), symlink them there. The fetch also ignores your global and system git config. |
| `gh`, authenticated | PR mode (`--pr`) | `--pr` (on `gate` and `counsel` alike) shells out to `gh pr view` / `gh pr comment`. Run `gh auth status` first if unsure. Not needed in branch mode (`--branch`), which resolves everything from local git. |
| `python3` (>=3.9) | Everything (CLI and Action) | `pantheon` (the CLI) and `pantheon.verdict` (the Action's verdict decider) are both stdlib-only Python — no runtime dependency to install beyond the interpreter itself. |
| `curl` | `bootstrap.sh` remote-fetch (`curl \| bash`) only | Only needed for the no-local-checkout install path — fetches the repo tarball from GitHub's codeload endpoint. Not needed for a local-checkout install, `install.sh`, or normal CLI/Action use. |
| `tar` | `bootstrap.sh` remote-fetch (`curl \| bash`) only | Extracts the tarball `curl` fetches. Same scope as `curl` above — not needed otherwise. |
| One provider CLI | Actually calling a model | `claude` (Claude Code CLI) is the default lane and the only one integration-tested. `codex`, `gemini`, `cursor-agent` are best-effort — see DESIGN.md's ["Provider lanes"](../DESIGN.md#provider-lanes) section. `--dry-run` (below) needs none of these installed. |
| Authenticated `claude` CLI | A live (non-`--dry-run`) run on the default provider lane | Check with `claude auth status` before your first live run — an unauthenticated CLI fails the provider call, which surfaces as `UNVERIFIED` per agent (see [Troubleshooting](#troubleshooting) below), not a clear "log in" message. `--dry-run` needs no authentication at all — it never calls a provider. |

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
header comment for the pin and how to re-pin it. **Honest tradeoff (issue #36):** unlike the
pre-v0.1.0 version of Way A, this now depends on review-pantheon existing as a public GitHub
repo at gate-run time — a `uses:` reference resolves at RUN time, not install time, so a
`review-pantheon@<sha>` step still needs github.com reachable from the runner. If that's a
blocker (an air-gapped runner with no path to github.com), vendor `action.yml` +
`action/lib/*.sh` + `agents/` + `pantheon/` into your own tree yourself and pin a SHA there — see
that generated workflow's own comment for the pointer. What Way A still gets you over Way C: the
personas and house-rules template land in your repo's own history, so a target repo can fork a
persona. The generated workflow already uses those copies (its `personas_path` input is on), read
from the PR's base branch. Add
`--claude --cursor --codex --gemini` to also generate in-editor/in-CLI entries that run `pantheon` — for Claude
Code that's all five personas, the four canonical skills (`gate`, `counsel`, `spec-driven`,
`design-contract` — `.claude/skills/<name>/SKILL.md`), and `/counsel` + `/gate` commands; other
tools get their own best-effort per-tool entries (see DESIGN.md). They need the `pantheon` CLI, 0.5.3
or newer. Idempotent — see
`install.sh`'s own header comment and the README's [Quick start](../README.md#quick-start).
A re-run refreshes the generated workflow, and the agent, skill and command files that an earlier release
installed for `--claude`, `--cursor`, `--codex` or `--gemini`, unless you edited them. It never overwrites
any other file that differs from the shipped one. It lists those, so delete them and re-run to get the
new versions.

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
   still matches a release you trust before relying on this gate. The
   `anthropics/claude-code-action` pin that release itself uses lives inside its own
   `action.yml`, not in the generated stub.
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

Installs the `pantheon` package into a venv under the prefix — `pantheon`/`pantheon-git-readonly`
land in `$PREFIX/venv/bin`, and the five personas install as that package's own package data
(resolved via `importlib.resources`, not a separate on-disk copy). Nothing is written into any
target repo either way. Add the printed `export PATH=...` line to your shell rc
yourself (`bootstrap.sh` won't edit it for you). From then on, `pantheon gate --pr <n>` works
from inside any repo with a `gh`-authenticated remote, same as running it from an in-repo
checkout. This is the CLI surface only — it doesn't install the GitHub Action; pair it with Way A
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
G-Schumacher44/review-pantheon@v1` reference reads personas and the `pantheon` package's
verdict-decision module (`pantheon.verdict`) from its own checkout, so nothing
lands in your repo at all. **`@v1` tracks the latest release — it moves when a new one is cut
(see [RELEASING.md](../RELEASING.md)); pin a full commit SHA instead if you want updates on
your own schedule**, which is exactly the trade Way A's generated workflow makes for you.
See `DESIGN.md`'s ["Published
action"](../DESIGN.md#published-action) section for what's bundled, what's overridable
(`personas_path`, `agents`, `rules_file`, `spec_file`, `model`, `execution`), and the sequential-vs-matrix
tradeoff this surface makes.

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

**Bedrock/Vertex/Foundry or OIDC workload-identity federation are NOT wired through this
composite action** — `anthropics/claude-code-action` itself supports them (`use_bedrock`,
`use_vertex`, `use_foundry`, `anthropic_federation_rule_id`, and friends — see
[its cloud-providers docs](https://github.com/anthropics/claude-code-action/blob/main/docs/cloud-providers.md)),
but `action.yml`'s own auth-assert step requires one of the two inputs above and doesn't expose
a passthrough for the cloud-provider ones. **This is a hard gap on every install method now**
(issue #36): Way A's generated stub calls this same `action.yml` via `uses:`, so editing its
`with:` block can't add inputs `action.yml` itself doesn't declare — GitHub Actions passes
unknown `with:` inputs through untouched, it doesn't wire them anywhere. If you need pure
cloud-provider auth (no Anthropic token at all), the only path today is the air-gapped
alternative from Way A's own paragraph above: vendor `action.yml` + `action/lib/*.sh` +
`agents/` + `pantheon/` into your own tree and write a workflow that calls
`anthropics/claude-code-action` directly with the cloud-provider inputs — action.yml's own
`claude_code_oauth_token`/`anthropic_api_key`/`claude_args` steps are the reference for how to
wire that action correctly.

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

Still want the Action surface but prefer the personas/house-rules reviewable in your own repo's
history, and a pin you control explicitly rather than a floating major tag? That's Way A, not Way
C — both now reference this repo's `action.yml` via `uses:` (issue #36 collapsed Way A's old
vendored reimplementation into the same thin-caller shape), but Way A pins a full commit SHA you
re-pin deliberately (re-run `install.sh`, or hand-edit) where Way C tracks the moving `v1` tag.
Neither Way avoids depending on this repo being public at gate-run time — see Way A's own
paragraph above for the air-gapped alternative if that's a hard requirement.

</details>

## First run — the demo

Run this against **any repo you have locally that has a `gh`-authenticated remote and at least
one open PR** — it doesn't have to be review-pantheon itself, and it doesn't require `install.sh`
or `bootstrap.sh` to have been run against that repo at all:

```bash
cd /path/to/any/repo/with/an/open/pr
/path/to/review-pantheon/venv/bin/pantheon gate --pr <number> --dry-run
```

(Or, with Way B installed and on `PATH`: `pantheon gate --pr <number> --dry-run` from inside that
repo.)

`--dry-run` does real work, right up to the point of spending a token or writing anything:

1. Validates the PR number, branch names, and head SHA against the same strict character-class
   regexes the live path uses (unsafe metadata still fails closed here, not just live).
2. Runs `gh pr view` for real — real title, real head/base refs, real draft status.
3. Fetches the real base and head refs (`refs/pull/<n>/head`) and computes the real diff range.
4. Detects docs-only diffs and follow-up-mode state (`review-gate-state.json` in the git folder) exactly as a
   live run would.
5. Builds the real prompt file per agent — persona body + the generated context block (diff
   range, base branch, house-rules file, output-contract reminder) — and writes it to a temp dir.
   The file is deleted when the command exits.
6. Prints, per agent, the provider call it *would* make: `[dry-run] would run: provider=<lane> model='<model>' prompt_file=<prompt_file>` (to stderr).
7. Prints the exact comment it *would* post to the PR — headline, verdict table (each row reads
   `DRY_RUN`), and the full-findings block — to stdout, never to GitHub.

Zero tokens spent (no provider is invoked), zero risk to the PR (nothing is posted, no PR is ever
recorded as reviewed — the state file's `reviewed_sha` entry is only written after a
successful `gh pr comment` **and** only when the overall result is green or yellow; an unverified
or red result leaves it untouched, so the next run retries from the last SUCCESSFULLY reviewed SHA
— the full PR only if there was never one — instead of quietly treating a failed run as reviewed).
One caveat: `pantheon gate` bootstraps `review-gate-state.json` to `{}` on first run if the file
doesn't exist yet, unconditionally, before the `--dry-run` check — so a dry run against a repo
that's never run `pantheon gate` before does leave a fresh, empty state file in its git folder. The
working tree is untouched.
Full detail: [CLI.md](CLI.md#the-state--follow-up-model).

## First live run

Drop `--dry-run` and it runs for real:

```bash
pantheon gate --pr <number>
```

Each agent's provider lane actually runs, its output goes through the same extraction and
validation `--dry-run` only simulated, and one combined comment gets posted to the PR:

```markdown
### 🟢 **Clean pass**
No blocker or review-note findings from any agent — this reads as safe to merge on the gate's own signal.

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

— or, when there's something to say, the same shape but with a per-agent identity line
(`**artemis** @ \`<sha>\` — 🟡 FIX_FIRST`), that agent's own one-line summary, and itemized
findings (severity badge, `file:line`, the issue, the concrete failure scenario) inside the
findings fold — forced open on red/orange, collapsed otherwise. The raw per-agent verdict JSON
still ships too, nested inside that fold as its own collapsed block. Headline emoji/color
follows worst-wins precedence (🟢 green, 🟡 yellow/loud-skip, 🟠 unverified/not-gated, 🔴
red/blocked) — full rule in [DESIGN.md](../DESIGN.md#verdict-contract), comment shape in
[DESIGN.md](../DESIGN.md#combined-pr-comment).

Exit codes: `0` on green or yellow, nonzero on red or unverified — `pantheon gate`'s exit status
is meant to be usable as a CI/script gate on its own, independent of reading the posted comment.
A draft PR is a special case: exit `0`, nothing posted, nothing reviewed (see
[Troubleshooting](#troubleshooting) below).

## Troubleshooting

<details>
<summary>Draft PR — the run exits 0 but nothing was posted</summary>

```
pantheon: PR #42 is a draft — skipping loudly. No review run, no comment posted.
DRAFT — not reviewed, nothing posted
```

This is the intended behavior, not a failure — see `DESIGN.md`'s
[Deliberately absent](../DESIGN.md#deliberately-absent) list. Mark the PR ready for review and
re-run.

</details>

<details>
<summary>UNVERIFIED verdicts — the fail-closed causes</summary>

An 🟠 `UNVERIFIED` result means the gate refused to trust what the provider printed. It is not a
crash; it's the fail-closed rule in `DESIGN.md` rule 2 doing its job. The causes, in the
order they are checked:

1. **Provider lane failure.** The CLI itself exited nonzero or timed out (see below), so there is
   no output to read a verdict from.
2. **No parseable JSON at the end of the output.** Text before the JSON is fine, and the last of
   two JSON objects wins. Any text after the JSON makes the result unverified.
3. **Missing required keys.** The parsed object is missing one of `agent`, `verdict`,
   `has_blocker`, `findings`, `summary`.
4. **Wrong types.** `verdict` isn't a string, `has_blocker` isn't a real boolean (`"true"` in quotes
   fails), `findings` isn't an array, or a finding's `severity` isn't `blocker`, `should_fix` or
   `note`.
5. **Bad vocabulary / wrong agent field.** The `verdict` string isn't in that agent's allowed
   vocabulary (e.g. artemis reporting `"LGTM"` instead of `SHIP`/`FIX_FIRST`/`STOP`), or the
   `agent` field doesn't match the agent that was actually invoked.

Check `pantheon gate`'s stderr for which of these fired. The CLI doesn't keep the provider's raw
output, so to see it, run the provider CLI by hand.

Note what does **not** cause UNVERIFIED: a verdict/findings mismatch (e.g. `verdict: SHIP` next
to a `severity: blocker` finding). That's the blocker invariant instead — it forces the color to
red, not unverified, because a well-formed object that contradicts itself is a known blocker, a
stronger signal than "not gated."

</details>

<details>
<summary>Provider CLI not authenticated — reads as UNVERIFIED, not a login prompt</summary>

An unauthenticated `claude` CLI is a provider lane failure (cause 1 above) — `claude -p ...`
exits nonzero instead of printing a verdict, so every agent on that run reads `UNVERIFIED` rather
than a distinct "please log in" message; `--dry-run` never hits this because it never calls the
CLI. Run `claude auth status` before your first live run to catch this ahead of time; `claude
auth login` if it isn't. The same applies per provider CLI on a non-default `--provider` lane
(`codex`, `gemini`, `cursor-agent`) — check that CLI's own auth command instead.

</details>

<details>
<summary>Timeout behavior</summary>

Each agent's provider call has a timeout (`REVIEW_GATE_TIMEOUT`, in seconds, default 600). On
timeout the CLI sends TERM to the provider's whole process group, then KILL about 5 seconds later.
A value that isn't a positive number stops the run with exit 1. A timed-out agent is
reported the same way as any other provider-lane failure: `UNVERIFIED`, not a crash of the whole
run — the other agents in `--agents` still run and get reported.

</details>

<details>
<summary>Bot pull requests (Dependabot, Renovate): the check always fails</summary>

GitHub gives Dependabot runs no Actions secrets, so the action's auth step exits 1.
`claude-code-action` refuses other bot actors, and this action has no input to allow them, so the
result is `UNVERIFIED`. To keep those PRs from failing, exclude the bot in the job's `if:` and review
its PRs yourself:

```yaml
if: ${{ vars.REVIEW_GATE_ENABLED == 'true' && github.event.pull_request.draft == false && github.actor != 'dependabot[bot]' }}
```

A skipped job counts as passing for a required check, so a green check there doesn't mean the PR was
reviewed.

</details>

<details>
<summary>Force-push fallback to full-range review</summary>

Follow-up mode normally reviews only `last_reviewed_sha..head` and asks the agent to read its
own prior comment first (under `readonly` it has no way to fetch it, see
[CLI.md](CLI.md#the-state--follow-up-model)). If the PR's head was force-pushed, rebased, or had
its history
rewritten since the last review, the previously reviewed SHA may no longer be an ancestor of the
new head — an existence check alone isn't enough to catch this (the old commit object can still
be fetchable, just not connected to the new history). `pantheon gate` checks ancestry explicitly
(`git merge-base --is-ancestor`) and falls back to reviewing the **full PR diff** again when it
fails, with a note in the prompt explaining why:

```
Follow-up review: a prior pass at <sha> exists but it is not an ancestor of the current head
(force-push, rebase, or history rewrite). Reviewing the full PR diff again.
```

This is expected after any force-push — not a bug, and not something you need to clear the
state file for.

</details>

<details>
<summary>Path resolution — running pantheon gate from a Way B (bootstrap) install</summary>

`pantheon gate` locates `agents/` relative to the installed `pantheon` package's own location
(a package-layout caveat disclosed in `pantheon/cli.py`'s own module docstring — installed
package data first, a dev-checkout sibling directory as the fallback), not relative to the
target repo it's reviewing. This works whether it's invoked from a `pip install -e .` dev
checkout, a `bootstrap.sh` prefix venv (`~/.review-pantheon/venv/bin/pantheon`), or a `pipx`
install. A `ModuleNotFoundError`/missing-persona error there means the install itself is
incomplete — re-run `bootstrap.sh` (or `pip install -e .`) rather than assuming a path bug.

</details>
