<div align="center">

<img src="https://raw.githubusercontent.com/G-Schumacher44/review-pantheon/dev/docs/assets/banner.png" alt="review-pantheon — Spec Driven AI Coding toolkit" width="100%"/>

[![CI](https://github.com/G-Schumacher44/review-pantheon/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/G-Schumacher44/review-pantheon/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/G-Schumacher44/review-pantheon/blob/dev/LICENSE)
[![fail-closed by design](https://img.shields.io/badge/fail--closed-by%20design-brightgreen)](#how-the-gate-stays-honest)

</div>

# review-pantheon — Spec Driven AI Coding toolkit

- AI-assisted development produces work faster than a human can independently verify it — the
  bottleneck moves from writing the change to trusting the report of it.
- A pass with no fail-closed rule turns a missing or malformed verdict into a quiet green — the
  one failure mode worse than an honest red.

A portable review gate — a GitHub Action plus a CLI, run by Claude Code — that splits "does the
diff look right" from "did the PR actually do what it claims" into two independent agents
(Artemis, Apollo), backed by three advisory philosopher agents for the planning stage before
anything is built. Built for teams where a written spec is the contract, not a suggestion read
once and forgotten: `DESIGN.md` in this repo is itself that contract.

**Who it's for:** teams or solo builders shipping AI-assisted changes fast enough that human
review has become the bottleneck, who want a second opinion that
checks a PR description instead of taking its word.

**Why this instead of CodeRabbit/Copilot code review:** two independent agents (Artemis, Apollo)
split "does the diff look right" from "did the PR actually do what it claims," instead of one
reviewer doing both jobs. `DESIGN.md` is a spec-as-contract — Apollo gates against what YOU wrote
down, not a generic checklist. The verdict is [fail-closed](#how-the-gate-stays-honest), not a
review-quality promise. And it's bring-your-own Claude subscription (`claude_code_oauth_token`),
not a per-seat SaaS.

**Stability.** Within `v1`, the action's input names stay as they are. CLI flags and `gate.conf` keys can
still change between 0.x releases, and one that goes says what to use instead.
[Upgrading to 0.6.0](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/SETUP.md#upgrading-to-060)
lists what this release changes.

## Quick start

No GitHub App, no signup, no third-party access grant — this file plus your own token is the
entire footprint. Three steps, no app:

**1. Add the workflow file** — `.github/workflows/review-gate.yml`:

```yaml
name: review-pantheon
on:
  pull_request:
    types: [opened, edited, synchronize, reopened, ready_for_review]
permissions:
  contents: read
  pull-requests: write
jobs:
  review:
    if: ${{ vars.REVIEW_GATE_ENABLED == 'true' && github.event.pull_request.draft == false }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
          fetch-depth: 0
      - uses: G-Schumacher44/review-pantheon@v1
        with:
          claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
          model: opus
          spec_file: DESIGN.md
```

`model` and `spec_file` are the two settings worth a look, shown here with their defaults. `opus`
reviews best; `sonnet` costs less and misses more. `spec_file` is the doc Apollo holds every PR to:
point it at yours if it isn't called `DESIGN.md`. If the file isn't there, he says so.

**2. Add the token secret** — mint one with `claude setup-token`, then add it as the
`CLAUDE_CODE_OAUTH_TOKEN` repo Actions secret.

**3. Arm it** — set the `REVIEW_GATE_ENABLED` repo variable to `true`. Until then, the workflow
file sits inert; adding it never silently starts gating PRs.

Full recipe with comments explaining every line: [examples/review-gate.yml](https://github.com/G-Schumacher44/review-pantheon/blob/dev/examples/review-gate.yml).

*(`@v1` tracks the latest release — it moves when a new one is cut (see
[RELEASING.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/RELEASING.md)). Prefer updates on your own schedule? Pin a full commit SHA
instead — that's exactly what `install.sh`'s generated workflow does.)*

Nothing else lands in your repo. The CLI installs from PyPI or Homebrew:

```bash
pipx install review-pantheon            # or: pip install review-pantheon
brew install g-schumacher44/tap/review-pantheon
```

Want to try it first with zero tokens spent? On a branch with work of its own:

```bash
pantheon gate --branch --dry-run
```

does everything up to calling a model — real diff, real prompts — and prints the shape of the verdict. Drop
`--dry-run` for a real review before you open the PR. `pantheon` is the CLI (docs/CLI.md). Prefer a vendored install, or
the CLI only? Full walkthrough for every path: [docs/SETUP.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/SETUP.md).

### The other half — counsel before you build

The gate above enforces after the fact. The same install (`pip install review-pantheon` or
`brew install g-schumacher44/tap/review-pantheon`) also ships `pantheon counsel` — three advisory
agents (Socrates on options and go/no-go, Diogenes on excess, Plato on coherence) run against a
branch diff *before* it's a PR:

```bash
pantheon counsel --branch
```

Prints each agent's verdict to stdout and posts nothing — no PR required, no comment left
anywhere. One prerequisite the Action path below doesn't have: the CLI runs the
[Claude Code CLI](https://claude.com/claude-code), so `claude` must be installed and
authenticated on your machine (the same login you minted the Actions token from — that secret
lives in GitHub and doesn't reach a local shell). Setup detail:
[docs/SETUP.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/SETUP.md) ·
every flag: [docs/CLI.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/CLI.md).

**Via the Action.** Same three counsel agents, reachable through the same install as the gate
above — no local `claude` needed, since the Action installs its own. Add `mode: counsel` to the Action step and it posts one advisory
comment instead of enforcing. A counsel verdict never fails the check; a missing secret or a
trigger that isn't allowed still does. Counsel mode needs v0.4.0 or later, so a workflow pinned to
an older SHA has to be re-pinned first:

```yaml
- uses: G-Schumacher44/review-pantheon@v1
  with:
    mode: counsel
    claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
```

Whole install: [examples/review-counsel.yml](https://github.com/G-Schumacher44/review-pantheon/blob/dev/examples/review-counsel.yml)
— `workflow_dispatch` (run it on a branch on demand) and/or `pull_request` gated on a label
(e.g. `design`), your choice.

### Trust capsule — what you're wiring in

Before you hand it a token, here's what you're wiring in:

- **What a reviewer can do:** read. It gets four tools that answer from the commits of your PR and its base,
  and nothing else: no shell, no file access on the runner, no network, no GitHub token. Each run is checked
  for that as it starts, and no setting changes it.
- **What it reads:** the diff, the PR's title and commit messages, for Apollo its description, and any file in
  those commits. Your `REVIEW_RULES.md`, spec and custom personas come from the base branch, so a PR can't
  rewrite the rules it's judged by. All of it goes to Claude, through your own account.
- **What it posts:** one PR comment per run. That's a separate step, which has the GitHub token and calls no
  model.
- **The permissions ceiling** is the `permissions:` block in the Quick start YAML above:
  `contents: read` and `pull-requests: write`, nothing more. Keep it as shown
  ([SECURITY.md → What the action's job can do](https://github.com/G-Schumacher44/review-pantheon/blob/dev/SECURITY.md#what-the-actions-job-can-do)).
- **What it installs:** one pinned version of Claude Code, from the npm registry, checked against a hash in
  this repo. `@v1` in the Quick start moves with each release. To freeze everything, use a full commit SHA
  there and for `actions/checkout`.
- **What it can't promise:** that a reviewer is never talked into a wrong answer. A person still decides.
  [SECURITY.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/SECURITY.md#what-isnt-covered) lists
  the limits.

## The panel

**Gate agents** (Artemis, Apollo) enforce — they run on every PR and can block a merge.
**Counsel agents** (Socrates, Diogenes, Plato) inform — a human weighs their verdict; they never
gate, whatever they're pointed at (spec, design doc, proposal, code, or a diff). Via the Action,
that split is `mode: gate` (default, Artemis + Apollo) vs. `mode: counsel` (Socrates + Diogenes +
Plato, posts advisory, its verdict never fails a check) — see "The other half" above.

| Agent | Tier | Role |
|---|---|---|
| **Artemis** | Gate | Hunts bugs in the diff — assumes nothing works until shown. |
| **Apollo** | Gate | Verifies the claim against git reality, and against the spec when one's configured. |
| **Socrates** | Counsel | Maps distinct approaches, go/no-go — usually runs earliest. |
| **Diogenes** | Counsel | Simplicity — is this more than it needs to be? |
| **Plato** | Counsel | Coherence — one consistent shape, or drifting sprawl? |

Full persona definitions, verdict vocabulary, and the gate-flow diagram: [DESIGN.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/DESIGN.md).

## Where to go

| I want to... | Go to |
|---|---|
| Install it | [docs/SETUP.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/SETUP.md) — every install path, zero-token demo |
| Use the CLI | [docs/CLI.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/CLI.md) — every flag, `gate.conf`, worked examples |
| Review security | [SECURITY.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/SECURITY.md) — scope, reporting, honest limits |
| Contribute | [CONTRIBUTING.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/CONTRIBUTING.md) — ground rules, dev setup |

Also here: the binding spec ([DESIGN.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/DESIGN.md)),
the Claude Code skills ([skills/](https://github.com/G-Schumacher44/review-pantheon/tree/dev/skills),
`/gate` + `/counsel`), the release ceremony ([RELEASING.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/RELEASING.md)),
and the full doc index ([docs/README.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/docs/README.md)).

## How the gate stays honest

A missing, empty, or unparseable verdict can never render green — it degrades to `UNVERIFIED`,
mechanically, so the one failure mode worse than an honest red can't happen quietly. An approval
also has to be backed by the run's own record that the agent opened the change: a clean pass with
nothing to report stands, and one from an agent that never looked is `UNVERIFIED`. Cross-review by
a second agent is the real backstop against a compromised agent's deceptive-but-schema-valid
verdict, not a guarantee. Full model, honestly scoped:
[SECURITY.md](https://github.com/G-Schumacher44/review-pantheon/blob/dev/SECURITY.md) and DESIGN.md's
["Security posture"](https://github.com/G-Schumacher44/review-pantheon/blob/dev/DESIGN.md#security-posture).

## Works with Conductor

[aug-conductor-wrkflw](https://github.com/G-Schumacher44/aug-conductor-wrkflw) pairs with this
repo — it plans the work (slices, handoffs), review-pantheon verifies the delivery and
pressure-tests the plan before it's built.

---

<a name="on-generative-ai-use"></a>
**On generative AI use.** Claude agents built this repo — a from-scratch public rebuild of a private
review system the author runs, no code copied over, `DESIGN.md` as the binding contract, a human
coordinator directing. It has gated its own PRs since branch protection landed 2026-07-31 (one
disclosed pre-gate exception used the admin hatch and was re-landed through the gate after). The
git history shows what landed before the gate and
what after; that's the point of keeping it. See DESIGN.md for the design story.

## License

MIT — © 2026 Garrett Schumacher. See [LICENSE](https://github.com/G-Schumacher44/review-pantheon/blob/dev/LICENSE).
