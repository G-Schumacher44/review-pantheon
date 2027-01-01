# CLI guide — `pantheon`

Every flag, every `gate.conf` key, exit codes, and examples. To install it and try it once, see
[SETUP.md](SETUP.md). For the contract behind it, see [DESIGN.md](../DESIGN.md).

## Commands

```
pantheon gate --branch [BASE] [--commit COMMIT] [--agents "artemis apollo"] [--dry-run]
pantheon counsel --branch [BASE] [--commit COMMIT] [--dry-run]
pantheon --version
```

- **`pantheon gate`** runs the standard gate, Artemis and Apollo.
- **`pantheon counsel`** runs the three counsel agents, Socrates, Diogenes and Plato, and ignores
  `gate.conf`'s `agents=`.

Both review the branch you are on, or the commit you name with `--commit`. No pull request is needed. They print the verdict and post nothing.

| Flag | Default | What it does |
|---|---|---|
| `--branch [BASE]` | the remote's default branch | Required. Reviews what your branch adds to `origin/BASE`. |
| `--commit COMMIT` | the branch you are on | Reviews that commit and what led to it. Nothing is checked out. |
| `--agents "a b"` | `gate.conf`'s `agents=`, else `artemis apollo` | Which agents to run, out of `artemis apollo socrates diogenes plato`. `gate` only. |
| `--dry-run` | off | Does everything up to calling a model. Costs nothing and exits 0. |
| `-h`, `--help` | | Prints usage. |

`--version` prints the installed version. A source checkout that isn't installed says `X.Y.Z+local`.

## What gets reviewed

```bash
git commit -am "..."                  # it reads commits, not the working tree
pantheon gate --branch                # against the remote's default branch
pantheon gate --branch release/2.x    # against another base
```

- **The change** is every commit on your branch that isn't on `origin/BASE`. It compares with the point where
  your branch left the base, so work that has landed on the base since then doesn't show up as yours.
- **The rules** (`REVIEW_RULES.md`, the spec and `gate.conf`) come from the tip of `origin/BASE`. A branch
  can't change the rules it's judged by, and one cut before a rule was added is still held to it.
- **It never fetches.** `origin/BASE` is the copy from your last `git fetch`. It needs no `gh`.

It stops with an explanation if:

- your branch has nothing new, or `origin/BASE` isn't here
- it can't tell where your branch started, because the clone is too shallow or the branch and its base have met
  more than once. Merging the base into your branch settles the second
- you left out `BASE` and your clone doesn't know the remote's default branch. `git remote set-head origin --auto`
  looks it up once

If you have uncommitted changes, it warns and leaves them out.

**A pull request on your own machine.** Fetch it, and name the branch it goes into and the commit. For pull
request 42 into `main`:

```bash
git fetch origin && git fetch origin +pull/42/head:refs/pantheon/42 &&
  pantheon gate --branch main --commit refs/pantheon/42
```

Don't check out a pull request that you haven't read in a folder where an editor or an AI session is open.
Those pick up settings from the files they find, and some settings run commands.

The result stays in your terminal. To have pull requests reviewed and commented on, use the
[GitHub Action](SETUP.md#way-c--published-action-zero-repo-footprint-action-only).

## What the reviewers can do

They can read the change and the repo's files as of three commits: the one under review, the one it started
from, and the tip of the base. They can't run anything, and they can't see your working tree, ignored files
or anything else on your machine. No flag or setting changes that.
[SECURITY.md](../SECURITY.md) has the details and the limits.

Your own Claude Code settings, hooks and MCP servers don't apply to a review, and neither does a `CLAUDE.md`.
Put what reviewers should know in `REVIEW_RULES.md`.

## Signing in

`pantheon` runs the `claude` on your `PATH`. It uses the first of these that it finds:

1. Amazon Bedrock or Google Vertex, if `CLAUDE_CODE_USE_BEDROCK` or `CLAUDE_CODE_USE_VERTEX` is set
2. `ANTHROPIC_API_KEY`
3. `CLAUDE_CODE_OAUTH_TOKEN`
4. The login you made with `claude`

Settings files don't count, so if you sign in through something like `apiKeyHelper`, or choose your cloud
provider in `settings.json`, set the matching environment variable instead.

## `gate.conf`

Goes in the root of the repo you review. One `key=value` per line, all optional. Copy
[`gate.conf.example`](../gate.conf.example) to start. It is read from the base branch, so a change to it counts
once it is merged there. The GitHub Action doesn't read it. Its settings are the workflow's `with:` inputs.

| Key | Default | Notes |
|---|---|---|
| `model` | `opus` | A Claude model, as an alias or a full id. `sonnet` costs less and misses more. `default` leaves the choice to Claude Code. |
| `rules_file` | `REVIEW_RULES.md` | The house rules, each checked as a blocker. See [REVIEW_RULES.example.md](../REVIEW_RULES.example.md). |
| `spec_file` | `DESIGN.md` | The spec Apollo holds every change to. He says so when it's missing. `spec_file=` turns it off. He also gets the repo's other specs (DESIGN.md, ["Apollo's specs"](../DESIGN.md#apollos-specs)). |
| `agents` | `artemis apollo` | Who runs in `pantheon gate`. |

## Time limit

Each agent gets 30 minutes. Set `REVIEW_GATE_TIMEOUT`, in seconds, to change that. An agent that runs out of
time is `UNVERIFIED`, and the others still run.

## Exit codes and the verdict

| Code | Meaning |
|---|---|
| `0` | Green or yellow, or a dry run. |
| `1` | Red or unverified, or the review couldn't start. The reason is on stderr. |
| `2` | A flag that doesn't exist, or one that needs a value and has none. |

The verdict has one line for the overall result (🟢 clean pass, 🟡 review notes, 🟠 not gated, 🔴 blocked), a
table with a row per agent, and the findings. The worst agent decides. The verdict goes to stdout and
everything else to stderr, so `pantheon gate --branch > review.md` saves just the verdict. Its full shape is
in DESIGN.md under ["Verdict contract"](../DESIGN.md#verdict-contract) and
["Combined PR comment"](../DESIGN.md#combined-pr-comment).

**"Not seen in full"** under an agent means that it approved without being shown those files completely, so its
green became yellow. Usual reasons are a very large change, a lock file nobody paged through, a file over 10 MB, or a file that holds
more than text, such as a program or a `.zip`.

**Counsel's exit code follows the same rule.** `pantheon counsel` exits 1 on a `NO_GO`, `GUT` or `FRACTURED`.
Counsel is meant for a person to weigh, so don't wire it into a check that blocks. The Action's
`mode: counsel` never fails a check.

## Options that are gone since 0.6.0

| You used | Now |
|---|---|
| `--pr <n>` | Fetch it and use `--commit`, as [above](#what-gets-reviewed). Or the GitHub Action, which also comments. |
| `--execution trusted`, `execution=trusted` | Every review is read-only. The flag stops with a message, and the `gate.conf` line only prints a note. |
| `--provider codex`, `gemini` or `cursor`, and `provider=` | Claude Code only, because the others can't be limited to reading the repo. Any other name stops the run, in `gate.conf` too. |
| `base_branch=` | `--branch <BASE>`. |
| `pantheon-git-readonly` | Nothing needs it. |
