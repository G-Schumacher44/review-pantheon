# Security policy

review-pantheon points AI reviewers at content that a stranger may have written. This page says what those
reviewers can reach, what still isn't covered, and how to report a problem. How it works is in DESIGN.md's
["Security posture"](DESIGN.md#security-posture).

## Supported surface

The latest release: the CLI (`pantheon gate`, `pantheon counsel`) and the published action (`action.yml`).
The workflow files that `install.sh` and `examples/` give you only call that action. Forks with changes and
older versions aren't covered, so check a report against the latest release first.

## What a reviewer can do

It can read three commits of the repo under review: the one being reviewed, the one the change started from,
and the tip of the branch it goes into. It does that through four tools that this project provides, and it
has no others. **It can't run a command, open a file on the machine, write anything, or reach the network.**
Each run is checked for that as it starts, and one that offers anything else is stopped.

It holds one credential, the one it signs in to Claude with. It holds no GitHub token.

There is no setting that loosens this.

## What isn't covered

- **A wrong verdict.** A change can contain text written to persuade a reviewer. Two reviewers with
  different questions, and a check that they opened the change, make that harder. They don't make it
  impossible. Treat a green result as a second opinion, and have a person look at a change from someone
  you don't trust.
- **What your commits hold.** Anything in those three commits can be read, and a finding can quote it in the
  comment. A secret that was committed and since removed can still be in one of them, and is in the history
  either way, so treat it as leaked.
- **Claude Code itself.** The limits hold because Claude Code runs the tools it says it runs. A fault there
  could get past them. On the action its version is pinned. On your machine, keep it up to date.
- **Your workflow file.** GitHub gives the job whatever permissions the workflow asks for, and a pull request
  from a branch of the same repo can change the workflow. See the two sections below.
- **Slow and expensive changes.** A change can be made costly to review. If a reviewer runs out of time the
  result is UNVERIFIED. If it was shown only part of the change, the result says which files are missing, and
  isn't green. That goes for files over 10 MB, and for programs,
  archives and other files that hold more than text.
- **Pictures, fonts, recordings and PDFs.** A file counts as one by the ending of its name, unless it is plain
  text or can be run. A reviewer is told that it was added or changed, and not what is in it. That counts as
  having seen it. If it later gets another kind of name, or can be run, it is reviewed like a new file.

## What the action's job can do

- **Permissions.** Use the block in the examples: `contents: read` and `pull-requests: write`. It can't push
  code, cut releases or change settings. It could edit or close pull requests, change labels and submit
  reviews, so keep the repository setting "Allow GitHub Actions to create and approve pull requests" off.
  An action can't narrow what the workflow grants, so a wider block means a wider reach.
- **Who holds the GitHub token.** The step that posts the comment, and not the step that reviews. Use
  `persist-credentials: false` on the checkout step, as the examples do, so that the token isn't left in the
  checkout either.
- **Your own runners.** Give each job a clean checkout, as GitHub's own runners do.
- **What it downloads.** Claude Code, from the npm registry, in one pinned version that is checked against a
  hash kept in this repo. A runner with limited network access has to reach `registry.npmjs.org` as well as
  Claude.
- **What is pinned for you.** Way A's workflow calls this action by a full commit SHA. Just after a release,
  that can still be the release before it, with that one's limits and not the ones on this page. The
  workflow's header names it. `@v1` moves with each release. Pin a SHA if you want to choose when you update.
- **Credentials in the comment.** Known values and known shapes are taken out before it is posted. One that
  has been split up or encoded would get through.

## If your organization manages Claude Code

Managed settings still apply to the reviews. If they limit which MCP servers may run, they have to allow one
named `pantheon`. Without it, a reviewer has no way to read the change, and every review ends UNVERIFIED.

## Reviewers inside your editor

`install.sh --claude`, `--cursor`, `--codex` and `--gemini` install entries that run `pantheon`, so the same
limits apply there. **After an upgrade, update your clone of this repo and re-run its `install.sh` with the
same flags**, `--user` included. If it lists an agent, skill or command file of this project's as left
unchanged, and it holds no changes that you want to keep, delete it and run `install.sh` again.

## Pull requests from the same repository

A pull request from a branch of the same repository can change its own workflow file, including the
one that runs this gate. GitHub also counts a skipped job as passing for a required check. So protect
`.github/workflows/` with CODEOWNERS and required review. That guards the merge. The changed workflow
already runs while the pull request is open, with the secrets that the repository gives it, so give push
access only to people you would trust with those.

**A review is for one commit and one base branch.** The comment names both. The gate workflows here list
`edited` among their `types`, so a new base branch starts a new review. If yours doesn't list it, add it, and
wait for that review before you merge.

**The gate is no barrier to someone who can push.** For changes by people you don't trust that far, require a
person's review.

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

A private repo can be set to send secrets to workflows from forks. The action still doesn't review those, so
the check ends UNVERIFIED and blocks.

### Never use `pull_request_target`

This is the trap, and it is the first thing a search engine will suggest.

`pull_request_target` runs with the base repository's context and **does** expose secrets — while
the content under review is still an outside contributor's. Since this gate exists to fetch and
process that diff, adopting that trigger is the textbook configuration for handing a stranger's
content a live credential and a write-scoped token. **Every other control in this project sits below
the trigger** and none of them can compensate for that choice. It is a one-word change that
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

What you *can* do with a fork contribution: review it yourself; bring the commits into the base repository as
an ordinary same-repo PR, which is gated normally (a deliberate act of vouching, not a bypass); or review it on your own machine without checking it out, as
[docs/CLI.md](docs/CLI.md#what-gets-reviewed) shows. Read the diff yourself before you do the first: workflows
that run on a push to your repository will run with its secrets. And before you check a stranger's code out or
build it, remember what that can do on your machine. The review doesn't run any of it.

**Pull requests opened by Dependabot aren't reviewed, and their check fails.** GitHub gives those runs no
Actions secrets, so the credential check stops the job. See
[docs/SETUP.md](docs/SETUP.md#troubleshooting) for how to leave them out.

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
that isn't in the reviewed commits," "got a tool that isn't on the list"), not just that a prompt was echoed
back.

**What to expect:** an acknowledgment within a few days. From there, a fix-or-track disposition —
either a fix lands and the advisory is credited on release, or, if it is one of the limits listed above, that
gets explained back to you instead of silently closed.
