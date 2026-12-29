# Security policy

review-pantheon runs read-only reviewer agents against untrusted content — a PR diff, including
fork PRs — by design. The gate's whole job is to survive being handed attacker-controlled input.
This page is the triage map: what's in scope, what a compromised reviewer could reach, how the
read-only tier is bounded, why fork PRs are not gated, and how to report a vulnerability. Canonical
mechanism lives in DESIGN.md's ["Security posture"](DESIGN.md#security-posture) section (the full
read-provenance and exec-surface matrices); this page states the facts that matter when triaging a
report and points there once for the how.

## Supported surface

Supported: the CLI — `pantheon gate` / `pantheon counsel` (the `pantheon` Python package,
`pantheon/*.py`) — and the published action (`action.yml`) as shipped from `dev` / `main` on this
repo. Every install method that lands a workflow file in a target repo (`install.sh`'s Way A,
`examples/review-gate.yml`'s Way C) is a thin caller of that same `action.yml`, not a separate
implementation. A fork with local modifications, or an older pinned SHA of the published action,
is outside this policy's scope — report against the current `dev` first.

## Blast radius

If a reviewer agent were fully compromised by injected content, this is what it could reach on the
surfaces this repo directly controls, independent of every layer above.

- **GitHub permissions are the outer bound — as shipped, not as enforced by `action.yml` itself.**
  Both documented consumer stubs — `examples/review-gate.yml` (Way C) and `install.sh`'s generated
  `.github/workflows/review.yml` (Way A) — set `contents: read` and `pull-requests: write`: no
  write access to code, branches, releases, or repo settings. The action itself posts one PR comment
  per run, but the token allows more: a compromised run could edit or close pull requests, edit or
  delete comments, change labels, and submit or dismiss reviews. Keep the repository setting "Allow
  GitHub Actions to create and approve pull requests" off. This is not a hard ceiling the published
  action enforces, though — a composite action can't declare its
  own `permissions:` block (`action.yml`'s header comment states this); it inherits whatever the
  calling workflow grants. A consumer who wires this action into a job with broader permissions
  (e.g. `contents: write`) hands a compromised run that broader reach. Use the documented
  `contents: read` / `pull-requests: write` block — widening it defeats this layer.
- **The reviewer is pinned, not a moving target.** The published action pins
  `anthropics/claude-code-action` to a full commit SHA
  (`bbf0250c9672175517039bce8e01e0ec1dfc7b23`, v1.0.298), not a floating tag — every consumer
  inherits that pin. Way A adds a second pin on top: its generated stub references
  `G-Schumacher44/review-pantheon` by a full commit SHA, not the floating `v1` tag Way C uses.
  Re-pinning is an explicit commit in this repo. If you call `@v1`, you pick it up when the tag
  moves, with no change on your side. Pin a full SHA to avoid that.
- **The job's GitHub token is on the runner while a review runs.** `claude-code-action` needs it, so
  `persist-credentials: false` on the checkout step doesn't keep it away. What limits it is the
  `permissions:` block above, the `readonly` tier and the redaction below.
- **A credential the model echoes back is redacted before it can reach the posted comment — but
  only literal or shape-matched forms.** `pantheon.render`'s redaction chokepoint strips any
  literal credential value the render process's env holds (including the reviewer's forwarded
  token) plus any known GitHub / Anthropic credential-shaped token, from every field before the
  comment is posted. This is not complete coverage: a model that splits, encodes, or paraphrases a
  credential before emitting it defeats both the literal-value and shape-based passes, and the
  shape pass only covers formats this module has been taught. It narrows the exposure window; it
  does not close it. See DESIGN.md's "Security posture" section, "Credential redaction at render
  time," for the mechanism.

## Execution tiers

The default `execution=readonly` tier restricts Bash on exactly the two surfaces that invoke
Claude — the CLI (`pantheon.providers`' claude lane) and the published action (`action.yml`) — via
a `Bash(<wrapper path> *)` allowlist plus `--permission-mode dontAsk`. The codex / gemini / cursor
lanes invoke their own CLIs, and review-pantheon sets **no limits on them**: what their agents can
read or run depends on that tool and your settings for it. From 0.5.2 the CLI runs one only when you type
`--execution trusted`, and `gate.conf` can't turn `trusted` on for you. Don't use them on a change from
someone you don't trust. See DESIGN.md's "Security posture" for the exec-surface matrix — what the wrapper validates and what it rejects.

### Built-in read commands denied under `readonly`

Under `readonly` a review runs one command: the git wrapper. From 0.5.2 two things enforce that.

- **A hook checks every command first.** It refuses all but a single plain call of the wrapper, and it
  refuses that too if the hook itself can't run.
- **A deny list backs it up.** Claude Code approves some read commands by itself, before `--allowedTools` is
  consulted, in every permission mode. These are denied by name: `ls`, `cat`, `echo`, `pwd`, `head`, `tail`,
  `grep`, `rg`, `egrep`, `fgrep`, `find`, `wc`, `which`, `diff`, `stat`, `du`, `cd`, `git`, `ps`, `pgrep`,
  `docker`, `realpath`, `readlink`, `basename`, `dirname`, `test`, `[`, `[[`, `id`, `groups`, `hostname`,
  `tree`. `git` is on it so that every git read goes through the wrapper, which is invoked by its own
  absolute path, never a bareword.

If your organization's managed settings switch hooks off, only the deny list applies, and it covers the
commands named here and no others. `trusted` has neither — full Bash is that tier's explicit opt-in, for
reviewing your own repo's PRs from your own checkout (this repo's own CI uses it exactly that way) and
never for a fork PR you don't control.

### What the reviewers can read under `readonly`

- **Published action:** `Read`, `Grep` and `Glob` work inside the checkout only, except any `.git`
  folder. `Read` can also open the base-branch copies of the house rules and the governing spec, which the
  action keeps in the runner's temp folder.
- **CLI, from 0.5.2:** `Read`, `Grep` and `Glob` work on a copy of the tracked files as of the reviewed
  commit. Files that git ignores or doesn't track, such as a local `.env`, aren't in it. Earlier versions gave
  them wider access.
- **Both:** file attachments in prompts are switched off, so text in a PR is only ever text.

**Under `trusted`** the path limits don't apply: full Bash can read whatever the job can, including
the GitHub token and the model credential it runs with.

The git wrapper reads the repo's history: a secret that was ever committed can be read, on any branch you
have fetched. It refuses the index and stashes by name. It can list the names of untracked files, never their
contents.

Two sets of Claude Code settings stay out of a `readonly` review. Settings managed by your organization
still apply.

- **The repo's:** on the CLI, the provider starts in a neutral scratch directory, so a repo-supplied
  `.claude/settings.json` hook, `.mcp.json` server, or `env` block is not discovered. The action, from
  0.5.2, loads only a `.claude/settings.local.json` that the base branch has committed, and stops if a
  branch reviewed without a pull request has one.
- **Yours, or the runner's user's:** permission rules, extra folders, hooks and MCP servers don't apply to
  the review. On the CLI from 0.5.1, on the action from 0.5.2.

None of this eliminates a schema-valid, deceptive verdict from an agent that injected content has fully
compromised — an accepted, documented limit, not an open gap. Cross-review by a second agent is the backstop there, not a guarantee.

### Reviewers inside your editor

From 0.5.2, `install.sh --claude`, `--cursor`, `--codex` and `--gemini` install entries that run
`pantheon`, so these limits apply there too. Reviewers installed by earlier releases don't have them.
**Re-run `install.sh` with the same flags to replace them**, `--user` included, and delete any file it lists
as left unchanged.

## Pull requests from the same repository

A pull request from a branch of the same repository can change its own workflow file, including the
one that runs this gate. GitHub also counts a skipped job as passing for a required check. So protect
`.github/workflows/` with CODEOWNERS and required review.

## Fork pull requests

**Fork PRs are not gated. That is a structural property of GitHub Actions, not a bug here.** GitHub
withholds `secrets.*` from a `pull_request` run originating in a fork — the PR's own code executes
in that job, so any credential available there would be an outside contributor's for the taking. The
model credential therefore arrives empty, no provider call is possible, and the action detects the
fork at its auth step and skips every subsequent step, emitting a **NOT GATED** notice rather than
pinning a permanently-red check. **A green check on a fork PR means the gate skipped, not that the
change passed — review it manually.** Think twice before making this a *required* check on a repo
that accepts outside contributions: a required check that reports success with every step skipped
reads as "reviewed" when nothing was.

A private repo can be set to send secrets to workflows from forks. The credential then arrives, but
`claude-code-action` skips PRs from forks, so the check ends UNVERIFIED and blocks.

### Never use `pull_request_target`

This is the trap, and it is the first thing a search engine will suggest.

`pull_request_target` runs with the base repository's context and **does** expose secrets — while
the content under review is still an outside contributor's. Since this gate exists to fetch and
process that diff, adopting that trigger is the textbook configuration for handing a stranger's
content a live credential and a write-scoped token. **Every other control in this project sits below
the trigger** — base-pinned personas and decider, the read-only git wrapper, the argv allowlist, the
neutral provider cwd — and none of them can compensate for that choice. It is a one-word change that
silently voids the entire threat model, and it is enforced mechanically here:
`tests/check_action_expressions.py` fails the build if `pull_request_target` appears in `action.yml`
or any `.github/workflows/*.yml`. Note that `install.sh` does not vendor that guard — an
adopter inherits the workflow, not this repo's CI enforcement, so the prohibition is yours to keep.

- **Neither maintainer approval nor a `workflow_run` two-stage pattern restores gating.** Approving
  a first-time contributor's workflow controls only whether the secretless run executes at all — it
  does not grant that run secrets, so an approved fork PR still reaches NOT GATED. The `workflow_run`
  artifact pattern (GitHub's documented general answer) does not work here either; the action refuses
  that trigger outright, and it would have nothing to review regardless. DESIGN.md's ["Deliberately
  absent"](DESIGN.md#deliberately-absent) section covers why.

What you *can* do with a fork contribution: review it yourself (the gate is one input to a
maintainer's judgment, not a replacement); bring the commits into the base repository as an ordinary
same-repo PR, which is gated normally (a deliberate act of vouching, not a bypass); or, with 0.5.2 or
later, run the CLI against it with the `claude` lane, under `readonly`. Read the diff yourself first.
**Don't run an earlier version, `--execution trusted`, or the `codex`, `gemini` or `cursor` lanes on a
stranger's PR.** A local review also runs with your own GitHub
sign-in and posts its result on the PR, where the author can read it.

**Pull requests opened by bots aren't reviewed either, and their check fails.** GitHub gives
Dependabot runs no Actions secrets, so the auth step exits 1. `claude-code-action` refuses other bot
actors, and this action has no input to allow them, so the result is `UNVERIFIED`. See
[docs/SETUP.md](docs/SETUP.md#troubleshooting) for how to exclude them.

> A repo whose `.github/workflows/review.yml` predates issue #36's install rework reports fork PRs
> as *skipped* rather than *success*, and may have stale required-check contexts. Migration steps
> live in [RELEASING.md](RELEASING.md#migrating-a-pre-36-installed-workflow).

## Reporting a vulnerability

**Report privately — do not open a public issue.** Use GitHub's private security advisory flow on
this repo: **Security tab → Report a vulnerability**
([direct link](https://github.com/G-Schumacher44/review-pantheon/security/advisories/new)). This
keeps the report and any discussion out of public view until a fix is ready.

What to include: the surface affected (CLI / published action), the smallest reproduction you have,
and — if it's an injection-class finding — what the injected content achieved (e.g. "read a file
outside base-pinned provenance," "escaped the read-only wrapper's argv validation"), not just that a
prompt was echoed back.

**What to expect:** an acknowledgment within a few days. From there, a fix-or-track disposition —
either a fix lands and the advisory is credited on release, or, if the report turns out to be
expected behavior under a documented trade-off (`trusted` granting full Bash is the common one — the
thing worth reporting is a path where `readonly` silently behaves like `trusted`), that gets
explained back to you instead of silently closed.
