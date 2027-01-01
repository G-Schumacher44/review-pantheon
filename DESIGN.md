# Design — review-pantheon

Five read-only agents, split by what their verdict does: two gate agents (Artemis, Apollo) whose
verdicts **enforce** — wired into a fail-closed PR gate that can block a merge — and three
counsel agents (Socrates, Diogenes, Plato) whose verdicts **inform** a human's decision and never
gate or block, regardless of what they're pointed at: a spec, a design doc, a proposal, existing
code, or a diff. Reviews run on Claude Code. This document is the contract for this public rebuild (see
the README's ["On generative
AI use"](README.md#on-generative-ai-use) note for what that means) — the personas, runners,
and workflow are all implementations of what's written here. See `docs/README.md` for a full doc
index.

## The idea

Most AI code review collapses two different jobs into one pass. This system splits them:

- **The hunter (Artemis)** reviews the change itself: correctness risks, untested failure
  paths, shortcuts, rule violations. She assumes nothing works until the code shows it does.
- **The verifier (Apollo)** audits the *claim* of completed work: compares what was claimed with what
  the commits actually show, and checks that required records were written. He assumes nothing was done
  until evidence shows it was. He can't run anything, so a claim like "all tests pass" is marked
  unverified. When a governing spec file is named in his run context, he also checks the delivered
  change against the sections of it relevant to what changed — a contradiction there is rule 5 below,
  enforced per-PR, not just documented.

They are twins, not duplicates — different questions, different failure modes caught. Together
they're the **gate agents**: machinery that runs on every PR, in CI and the CLI, against
finished work.

A second tier — **counsel agents** — exists to inform, not enforce: their verdict is counsel a
human weighs in a decision, never a mechanism that gates a merge. That's a property of what
they're for, not of what they're allowed to read — they read a spec, a design doc, a proposal,
existing code, or a diff alike, the same lens applied to whichever one they're handed. Their
natural home leans early — before building, while the decision is still open — but nothing
about them is scoped to design documents only:

- **Socrates** — options analyst: usually runs earliest, maps distinct approaches and go/no-go.
- **Diogenes** — simplicity auditor: is this MORE than it needs to be?
- **Plato** — coherence auditor: does this have a coherent shape, or is it ad-hoc sprawl?

They can be added to a CLI gate run via `--agents` or `gate.conf` for a shape check alongside the
twins, but that wiring is the exception: their design purpose is a human reading their counsel
and deciding, not a pipeline deciding for them.

<details>
<summary>Gate flow at a glance</summary>

```
GATE — enforce, every PR                    COUNSEL — inform, before merging
------------------------------              ------------------------------
PR opened                                   spec / design doc / proposal
  -> prompt built (agents/<name>.md            / existing code / a diff
     persona + run context)                      |
  -> Claude Code, with four tools                v
     that read pinned commits                  philosopher
  -> JSON verdict --(missing/bad)-->            (socrates | diogenes | plato)
     fail-closed: UNVERIFIED                     |
  -> pantheon.verdict decides                    v
     blocker invariant: any "blocker"          advisory verdict
     finding forces red, verdict field           (GO / TRIM / DRIFTING / ...)
     notwithstanding                              |
  -> one combined PR comment                      v
     (signal + table + folded findings)        human decides
```

</details>

## Hard rules (non-negotiable, all agents)

1. **Read-only.** A reviewer has four tools, and all they can do is read three pinned commits. It has no
   shell, no git and no way to write a file, so nothing it is told can change the tree, the index or
   HEAD. See "Security posture" below.
2. **Fail closed.** A missing, empty, or unparseable verdict is UNVERIFIED — never green. So is
   an approval from an agent that never opened the change (see "Evidence of a review" below).
   Skips are loud: any agent that doesn't run reports *why* in the gate output.
3. **Evidence, not vibes.** Every finding cites `file:line` and a concrete failure scenario.
   A claim that a reviewer can't check by reading, such as a test result, is reported as unverified. No nits
   without consequences.
4. **One canonical persona per agent.** `agents/<name>.md` is the single source. Both runners
   (CLI and GitHub Action) load these files — never an embedded copy that can
   drift. (This is a lesson: three divergent copies of a persona is how review systems rot.)
5. **Docs match code.** If this file and an implementation disagree, that's a bug in one of
   them — fix the divergence, don't paper over it.

## Verdict contract

Every agent run must end with a single JSON object (and nothing after it):

```json
{
  "agent": "artemis",
  "verdict": "FIX_FIRST",
  "has_blocker": false,
  "findings": [
    {
      "severity": "should_fix",
      "file": "src/gate.sh",
      "line": 42,
      "issue": "unquoted variable in rm path",
      "scenario": "a branch name containing a space deletes the wrong path"
    }
  ],
  "summary": "one-line human-readable verdict justification"
}
```

- `severity`: `blocker` | `should_fix` | `note`.
- `has_blocker` must be `true` iff any finding is a `blocker`.
- Per-agent verdict vocabularies (each keeps its own voice; the gate maps them):

| Agent | Green | Yellow | Red |
|---|---|---|---|
| artemis | `SHIP` | `FIX_FIRST` | `STOP` |
| apollo | `ACCEPT` | `ACCEPT_WITH_NOTES` | `RETURN` |
| diogenes | `LEAN` | `TRIM` | `GUT` |
| plato | `COHERENT` | `DRIFTING` | `FRACTURED` |
| socrates | `GO` | `GO_WITH_GUARDRAILS` | `NO_GO` |

- Gate signal precedence (worst wins): any red → 🔴 blocked; any unparseable/missing verdict →
  🟠 NOT GATED (fail); any yellow or loud skip → 🟡 review notes; all green → 🟢.
- **The blocker invariant is enforced, not just documented.** `pantheon.verdict` — the ONE
  verdict-decision implementation, used by the CLI and the published action — checks it after schema
  validation: if any finding has
  `severity: "blocker"` OR `has_blocker: true`, the signal is forced to red regardless of the
  stated `verdict` field, and the gate logs that the invariant fired. An object where the
  verdict and the findings disagree is treated as red, not trusted at face value. A finding with
  `severity: "blocker"` (or `has_blocker: true`) forces red even when the stated `verdict` word
  itself is invalid — a typo'd or out-of-vocabulary `verdict` still gets overridden to red if a
  genuine blocker is present, rather than landing on the weaker "not gated" signal. That override
  needs an object that's at least type-shaped correctly first, though — see "Validation surface"
  below for the line between "malformed enough to override" and "malformed enough to distrust
  outright."
- A docs-only diff skips Apollo with a loud 🟡 skip note, if another agent runs. Docs are Markdown files, and
  `.rst`, `.adoc` and pictures under `docs/`, never a submodule or a link. A spec, a house-rules file, a persona or a file that instructs an agent
  (`CLAUDE.md` and the like, or one in a tool's own folder) is not just docs, and he reviews it.

### Validation surface

`pantheon.verdict` validates two different things about a verdict object, for two different
reasons, and only one of them is schema-checked:

- **The invariant-read surface — type-strict, fail-closed.** `verdict`, `has_blocker`,
  `findings`, and every `findings[].severity` are the fields the blocker invariant and the
  vocabulary lookup actually reason over — a decision gets made by comparing them, not just
  displaying them. Types are checked, not just presence: `verdict` must be a string,
  `has_blocker` must be strictly boolean, `findings` must be strictly an array, and every
  `findings[].severity` must be a string in `{blocker, should_fix, note}`. Any miss is
  UNVERIFIED, never green. This closes a real gap a presence-only check (`has("has_blocker")`
  etc.) would leave open: `"has_blocker": "true"` (a string) satisfies presence validation, and a
  type-loose comparison would let the blocker invariant compare a string against the boolean
  `true` and silently never fire — a malformed verdict with a smuggled-in string `has_blocker`
  reading as a clean, ungated green.
- **The display surface — deliberately NOT schema-validated.** `file`, `line`, `issue`,
  `scenario`, and `summary` never get compared against anything or branched on — they only get
  *shown*. Validating their types here would just be a second copy of a check the render layer
  already owns: `pantheon.render` sanitizes every one of these fields at render time
  (`sanitize_inline`, plus `.line`'s numeric-or-`?` coercion) precisely because they're untrusted
  model output reaching a Markdown/HTML surface, regardless of what the decider validated or
  didn't about that same data. The two layers check different things for different reasons —
  decision-surface types here, render-surface safety there — and neither substitutes for the
  other.

  This binds the JSON schema that Claude Code is given for the answer too. It lives in exactly **one**
  place, `pantheon.reviewer.VERDICT_JSON_SCHEMA`.

  **That schema may never be stricter than the decider.** A schema that rejects a verdict
  `decide()` would have accepted fails closed in the wrong direction: the run surfaces as
  UNVERIFIED / NOT GATED even though a real, reviewable verdict was produced. So the schema is
  strict on the decision surface — `agent`, `verdict`, `has_blocker`, `findings`, and
  `findings[].severity` — and leaves the five display fields **entirely unconstrained**, accepting
  every JSON type, because `decide()` does too and the render layer sanitizes whatever arrives.
  Permitting merely "string or null" there is still stricter than the decider, and still a bug.

### Evidence of a review

An approval with no findings, even with a blank `summary`, is a valid verdict: a clean pass has
nothing to report. The same object from an agent that never looked is not a review. The verdict
can't tell the two apart, so the decider doesn't try to: `summary` stays on the display surface,
unread. `pantheon.evidence` asks the run's own record instead.

- **What counts.** The tool server keeps a record of what it handed over. A file is covered once the agent was
  given its whole patch from `diff`, or the whole file from `read`, as it is after the change. A search, a
  list, the old copy of a file, or one page of three doesn't cover one. A picture, font, recording or PDF is
  covered by its name, and so is a binary that was deleted.
- **Some files are never covered.** One over 10 MB, or one that holds more than text, such as a program, a database
  or a `.zip`, can't be shown in full. An approval of a change that adds or edits one is 🟡 at best.
- **Nothing covered or opened: UNVERIFIED.** The reason shows as that agent's top finding. Red stays red. A
  record that is missing or unreadable counts as nothing opened. A change with no files in it isn't checked.
- **A verdict comes last,** in a message of its own, once every answer is back. Any other is UNVERIFIED.
- **Only part of it covered: 🟡, never 🟢.** The result names the files that the agent wasn't shown in full.
- **The reviewer has no say in it.** It can't see the record or write to it, and nothing it says is taken as
  evidence.
- **A broken answer isn't a small change.** If git can't list the changed files, or lists none although
  the commits differ, the review stops. If git has no patch for a file, `diff` says so in its place.
- **Honest limit.** It says what an agent was given, and nothing about how well it read it.

### Apollo's specs

Apollo judges a delivery against a spec, and `pantheon.specs` gives both surfaces the same rule for
which one:

- **Governing.** `spec_file` (default `DESIGN.md`), read from the base commit. One standard for
  every PR.
- **Agreed.** A spec already on the base commit that the PR names in its title or description, or
  edits. A Markdown file counts as a spec by its name (`slice-08-trust.md`, `SPEC.md`,
  `ux-spec.md`), by its folder (`specs/`, `rfcs/`, `adr/`), or because a `Spec: <path>` line in
  the description names it. It adds to the governing spec and never replaces it, since the PR author
  picks what to name.
- **Proposed.** A spec the PR itself adds or edits. It is the author's claim about what they meant
  to build: Apollo checks the change delivers it, and it excuses nothing. When a PR edits an agreed
  spec, Apollo gets both versions, and the base one is the standard.
- **Other.** The base commit's remaining specs, newest first, up to 15. Apollo opens those that fit
  the change, and one that covers it counts as agreed. So a PR doesn't get
  past one of these by not mentioning it, or by adding a new one that says the old one is retired. Of any older
  ones the prompt gives only the number.
- **None.** The prompt says there was no spec, and Apollo opens his summary with that. It isn't a
  finding and doesn't lower the verdict.

The prompt carries paths and commits for all but the governing spec, never their text, fenced as
untrusted data.

## How a reviewer is run

`pantheon.review` is one path for both surfaces. The CLI and the action work out what is under review and
what happens with the result; the prompt, the run and the verdict in between are the same code.

1. **Pin.** Three commits are resolved once, to full ids: `head` is the commit under review, `fork` is
   where the change started, and `base` is the tip of the branch it goes into. Everything after that uses
   the ids, never a branch name.
2. **Prompt.** The persona, the tools, the commit messages, the house rules and the specs.
3. **Start.** `pantheon.reviewer` starts Claude Code with no built-in tools and one tool server,
   `pantheon.reviewtools`, in an empty folder, with an environment built for it.
4. **Check.** Claude Code's first message lists the tools it offers the model. If the list holds anything
   but these four and the one that takes the final answer, or lacks one of them, the run is stopped on
   the spot and gives no verdict.
5. **Decide.** The answer goes through `pantheon.verdict` and the evidence check. Anything missing,
   malformed or late is UNVERIFIED.

**The tools.** Paths are looked up in the file list of the three commits, and never opened on disk.

| Tool | What it answers |
|---|---|
| `diff` | The change, from `fork` to `head`: its files, then their patches. |
| `read` | One file, from `head`, `fork` or `base`. |
| `search` | A regular expression across the files of one of the three. |
| `list` | The files and folders of one of the three. |

A long answer comes in pages. A change can't hide part of itself:

- Whether a file is text is judged by its contents and not by `.gitattributes`. UTF-16 is read as text.
- A binary file is said to be one. `diff` and `read` still give every character of text in it, with a byte count
  for what is in between. `search` covers one of up to 1 MB, and says how many it skipped.
- A submodule change shows whatever `.gitmodules` says. A new mode or a link shows for every file.
- Characters that don't show, or that reorder text, are spelled out, as in `<U+202E>`. So are bytes that aren't
  UTF-8.
- A file with no patch, because it is too big or git took too long, is listed with the reason.
- A binary of over 100 kB has no patch here, and `read` gives the text in it.

**Where the change starts** has to be certain, or part of it could be missing from its own diff. If the clone is
too shallow to tell, or the branch and its base have more than one merge base, the review stops and says what to do.

## Generated per-tool projections (interactive/editor targets)

The personas run headless, in CI or from `pantheon gate`. The counsel agents
(Socrates, Diogenes, Plato) live earlier — in the human loop, during planning and design — so you
should be able to ask for one from inside a coding-agent session, in whatever convention that tool's
editor or CLI actually supports. `install.sh`'s `--claude`/`--cursor`/`--codex`/`--gemini` flags
generate that per-tool entry at install time.

**An entry starts the review. It never is the review.** A persona that runs inside a session works with
that session's permissions, whatever its own file says, so nothing here could limit what it can do.
Each entry therefore tells the session to run `pantheon`, 0.6.0 or newer, and to show what comes
back. The persona's instructions stay in the `pantheon` package, and there is one implementation of the
limits. `install.sh` generates every entry, taking the name and description from `agents/*.md`
(rule 4), and stamps a `GENERATED` header on top.

`install.sh` replaces a file that an earlier release installed if nobody has edited it. It leaves every
other file that differs alone and lists it, so delete those yourself and re-run it.

Per-tool support is tiered honestly, not uniformly:

- **Claude Code (`--claude`)** — first-class. One subagent per persona goes in `.claude/agents/`. Four
  canonical skills — `skills/{gate,counsel,spec-driven,design-contract}/SKILL.md`, the single
  hand-maintained source, the same rule-4 shape applied to skills instead of personas — are copied
  verbatim into `.claude/skills/<name>/SKILL.md`. A generated `/counsel` command
  (`.claude/commands/counsel.md`) runs `pantheon counsel` and synthesizes the three verdicts; for a
  plan that isn't committed yet, it commits it in a temporary worktree first. A generated `/gate`
  command (`.claude/commands/gate.md`) thin-invokes the installed `gate` skill.
- **Cursor, Codex, Gemini (`--cursor`/`--codex`/`--gemini`)** — best-effort: each tool's repo-level custom-command (or
  closest equivalent) convention was checked against that tool's own current official docs
  before implementing, not assumed from Claude Code parity. Where a tool has no repo-level
  command convention at all, `install.sh` says so and skips it rather than inventing one — see
  the flag's own comment block in `install.sh`, and the verification matrix below for what was
  checked against which source, per tool.

<details>
<summary>Per-tool editor/CLI install matrix (verified vs. best-effort)</summary>

| Tool | What's generated | Status |
|---|---|---|
| **Claude Code** (`--claude`) | A subagent per persona in `.claude/agents/`; the four canonical skills (`gate`, `counsel`, `spec-driven`, `design-contract`) copied verbatim into `.claude/skills/<name>/`; a generated `/counsel` command (`.claude/commands/counsel.md`) that runs `pantheon counsel` and synthesizes the verdicts; a generated `/gate` command (`.claude/commands/gate.md`) that thin-invokes the `gate` skill. | **Verified, first-class.** Subagents follow the documented [subagent](https://code.claude.com/docs/en/sub-agents) format; skills follow the documented [Skills](https://code.claude.com/docs/en/skills) `SKILL.md` convention (`.claude/skills/<name>/SKILL.md`, project or user scope); `/counsel` and `/gate` follow the documented [slash-command](https://docs.claude.com/en/docs/claude-code/slash-commands) convention. |
| **Cursor** (`--cursor`) | A native subagent per persona, `.cursor/agents/*.md`. | **Verified against current official docs** ([cursor.com/docs/subagents](https://cursor.com/docs/subagents), Cursor 2.4+). Best-effort: not integration-tested against a live Cursor install in this repo's CI. |
| **Codex CLI** (`--codex`) | A Codex Skill per persona, `.agents/skills/<name>/SKILL.md`. | **Verified against current official docs** ([developers.openai.com/codex/skills](https://developers.openai.com/codex/skills)). Codex has no repo-level "custom command" convention, so Skills is used instead of inventing one. Best-effort: not integration-tested against a live Codex install. |
| **Gemini CLI** (`--gemini`) | A custom command per persona, `.gemini/commands/<name>.toml`. | **Verified against official docs** ([custom-commands.md](https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/custom-commands.md)). Best-effort: not integration-tested against a live Gemini CLI install. |

Claude's `/counsel` is the only generated synthesis command — for the other tools, ask for the
counsel personas individually and reason across their verdicts yourself. All four need the `pantheon`
CLI and Claude Code, which `pantheon` runs the review with.

</details>

## Combined PR comment

A gate run posts at most one comment: a bold signal line (🟢 clean pass / 🟡 review notes /
🟠 NOT GATED, fail-closed / 🔴 blocked) with a one-sentence plain-language read on what that
means for the merge, the branch it was reviewed against, a verdict table (one row per agent — a docs-only skip or a same-run
failure shows up as its own loud row, never silently dropped), then a findings fold: human-
readable per-agent sections — an identity line (agent, reviewed head SHA, verdict), the agent's
own one-line summary, an overridden-verdict notice if the blocker invariant fired, and
itemized findings (severity badge, `file:line`, the issue, the concrete failure scenario) —
forced open on red/orange, collapsed otherwise. The raw per-agent verdict JSON still ships,
nested inside that fold as its own collapsed block, so the machine-readable form is never lost,
just not the primary read. Nothing is posted for `post_comment: false` or a draft PR, and the CLI prints
the same text and posts nothing. If posting fails, the action logs a warning and its check still follows
the verdict. `pantheon.render` is the one implementation of this.

## House rules are pluggable

Artemis and Apollo check "house rules" as blockers — but every team's rules differ. The gate
passes the target repo's `REVIEW_RULES.md` (path configurable) into the prompt context; agents
treat each listed rule as a blocker-class check. Ships with `REVIEW_RULES.example.md`
(no secrets in diffs, no direct commits to the default branch, tests updated with behavior).

## Configuration

`gate.conf` in the target repo root (simple `key=value`, all optional) — **CLI surface only**; the
Action doesn't read it (see "Surface differences" below). `install.sh` does not install it —
CLI-surface users copy `gate.conf.example` themselves (see [docs/CLI.md](docs/CLI.md#gateconf)).

```
model=                   # empty = opus
rules_file=REVIEW_RULES.md
spec_file=DESIGN.md      # governing spec, Apollo-only context; he's told when it's missing; empty disables
agents=artemis apollo    # panel for the standard gate
```

All of it is read from the base branch, so a change can't pick its own settings.

## Security posture

This section describes current-state behavior only. Fix history lives in git, not here — a contract
describes what's true now, not how it got that way.

A change under review is written by someone who may want it to pass, and everything in it is data. The
design doesn't depend on the model noticing: what a reviewer can do is fixed before it reads a word.

- **Nothing to turn against you.** A reviewer starts with no tools, and is handed the four in "How a
  reviewer is run". It has no shell, no network tool, and none of Claude Code's own file tools. There is
  no setting that gives it more.
- **Checked, not assumed.** `pantheon.reviewer` asks Claude Code for exactly those tools and reads back
  what it offers. If the two differ, the run is stopped on the spot. If an answer from any
  other tool ever shows up in the run, the review is thrown away. Both end UNVERIFIED.
- **Only commits.** The tools read the three pinned commits. They can't reach the working tree, ignored
  or untracked files, stashes, other branches, `.git`, or anything else on the machine. A symbolic link
  shows as the path it holds, and is never followed.
- **One credential.** The reviewer's environment is built from nothing and holds the one credential it
  signs in with. It never holds a GitHub token or another vendor's key. With an API key or a token it
  also gets an empty home folder. The tool server gets no credential at all.
- **No settings from the repo, or from you.** Claude Code starts in an empty folder and is told to load no
  settings files, so hooks, permission rules, MCP servers and `CLAUDE.md` files don't apply, whether they
  are the repo's or your own. House rules belong in `REVIEW_RULES.md`. What your organization manages
  still applies. If it limits MCP servers, it has to allow one named `pantheon`, or every review ends
  UNVERIFIED.
- **Text stays text.** File attachments are off, so `@some/file` in a PR is only those characters.
- **git runs on our terms.** `pantheon.git` finds git in a fixed list of system folders, gives it a clean
  environment, and switches off the settings that make it start other programs. The repo under review is
  the nearest folder with a `.git`, and if git names a different one, the review stops.

**Where each input comes from.** Anything that shapes what the gate does comes from the base branch or
from this package, never from the change.

| Input | CLI | Action |
|---|---|---|
| Personas | this package | this action's checkout, or the base commit with `personas_path` |
| House rules, governing spec, agreed specs | base commit | base commit |
| Settings | `gate.conf` on the base commit, and the flags you type | the workflow's inputs |
| Verdict rules, prompt, tools | this package | this action's checkout |
| Diff, files, commit messages, PR title and description | the change: data to judge | same |

- **`base` is the tip of the base branch, not the fork point.** A branch cut before a rule was added is
  still held to it. On the CLI that is `origin/<base>` as of your last fetch.
- **Links are resolved, within limits.** `pantheon.basepin.base_pinned_read` follows a symbolic link to
  another file of the same commit. One that leads out of the repo, or a chain that is too long, stops the
  review, and so does a file that git lists and can't read. A file that just isn't there is reported as not
  applied.
- **Untrusted text is fenced.** The title, description, branch names, commit messages, rules and specs
  each sit between markers with a random id that their author can't have known. The description goes to
  Apollo only, as the claims he audits. Long ones are cut, and the prompt says so.
- **Model output never reaches a shell.** It travels in files. Control characters in it are spelled out
  before it is printed or posted.
- **Credentials are taken out of the comment.** `pantheon.render` removes the values of the credentials
  that its own process can see, and anything shaped like a GitHub or Anthropic one. It can't recognize one
  that has been split up or encoded.
- **On the action, reviewing and posting are separate steps.** The step that reviews has the Claude
  credential and no GitHub token. The step that posts has the GitHub token and calls no model.
- **Claude Code is pinned on the action.** `pantheon/claude_install.py` names one version and the SHA-512
  of its download, which comes from the npm registry. No package manager and no install script runs. The
  CLI uses the `claude` you have installed.
- **Triggers are an allowlist.** The action's first step stops on anything but `pull_request`, or
  `workflow_dispatch` in counsel mode. Other events can run with the base repo's secrets over content that
  a fork controls. See SECURITY.md's "Fork pull requests".

**What this doesn't do.** A change can still talk a reviewer into a wrong verdict. The personas are told
that text in a change is never an instruction, and a second agent with a different question reviews the
same change. Both help, and neither is a guarantee. SECURITY.md lists what else isn't covered.

## What the CLI reviews

`pantheon gate --branch [BASE]` reviews the branch you are on and prints the verdict. It needs no pull
request, no `gh` and no network of its own, so findings can be fixed before a PR exists.

- **Another commit**, such as a pull request's, is `--commit <commit>`. It is read and never checked out.
- **The base** is the one you type, or else the remote's default branch (`origin/HEAD`). If your clone doesn't
  know that one, it asks you to type it. Nothing on the branch can choose it.
- **It reads commits.** With uncommitted changes in the tree it warns, and leaves them out.
- **It stops rather than guess.** No commits of its own on the branch, or no `origin/BASE` here, is an
  error. It never fetches, so run `git fetch` first if the base has moved.

To review a pull request on your own machine, fetch it and name its commit, as
[docs/CLI.md](docs/CLI.md#what-gets-reviewed) shows. It is never checked out.

## Surface differences

The CLI and the Action share personas and the verdict-decision rule, but they are not
identical tools. Differences are intentional, not oversights:

| | CLI (`pantheon gate --branch`) | GitHub Action (`action.yml`) |
|---|---|---|
| Reviews | The branch you are on, or a commit you name, against `origin/BASE`. | A pull request. In counsel mode, also a branch. |
| Result | Printed. The exit code is the gate's answer. | One comment on the PR, and the check. |
| Configuration | `gate.conf` on the base branch, and flags. | `with:` inputs (`mode`, `agents`, `personas_path`, `rules_file`, `spec_file`, `model`, `post_comment`, and one credential). `github_token` and `execution` are accepted and do nothing. |
| Claude Code | The one on your `PATH`, outside the repo. | A pinned version, downloaded and checked. |
| Signing in | Your `claude` login, or a key or token in the environment. | One of the two credential inputs. |
| Draft PRs | Not applicable. | Skipped by the calling workflow's own `if:`. |

## Published action

`action.yml` at the repo root is a composite GitHub Action. A target repo consumes it with a
`uses: G-Schumacher44/review-pantheon@<ref>` reference and nothing else — zero implementation files land
in that repo. Everything it needs comes from its own checkout at `github.action_path`, the copy GitHub
pulls for the `uses:` reference. `examples/review-gate.yml` (Way C) is the whole consumer-side install.
`install.sh`'s Way A generates a comparably thin `uses:` caller of this same file, pinned to a full commit
SHA instead of the floating `v1` tag, with personas and `REVIEW_RULES.md` landing in the target repo's own
history.

- **Bundled personas, overridable.** `agents/*.md` in this repo is read by default
  (`github.action_path/agents`); a target repo can point `personas_path` at its own directory
  instead (e.g. a repo-local fork of a persona) without forking this repo.
- **`agents` input, same fixed five.** Same panel DESIGN.md defines everywhere else —
  `artemis apollo socrates diogenes plato` — default `"artemis apollo"`, the standard gate.
- **One job, agents in turn.** A composite action can't use a matrix, so the agents run one after another.
  That costs time and keeps the install to one `uses:` line.
- **Fail-closed applies to gate mode.** A review that can't start fails the job. An agent that fails once
  the review is running is UNVERIFIED, the comment still gets posted, and the last step fails the job on
  red or unverified. Counsel mode is a deliberate exception: fail-closed is a property of the *gate*, and
  counsel is not one.

### Counsel mode (the Action)

`mode: gate` (the default) is everything above, unchanged. `mode: counsel` instead runs the
Action through the same channel the CLI's `pantheon counsel` subcommand already gives a human —
Socrates, Diogenes, and Plato against the PR/branch diff — reachable from wherever an adopter
already has the Action wired, not just a local `claude` CLI session.

- **Its own panel.** Counsel mode always runs `socrates diogenes plato`, whatever the `agents` input holds,
  as `pantheon counsel` does. To have one of them *enforce*, name it in `agents:` in gate mode.
- **One comment, with an advisory banner.** The usual combined comment, under a line that says it is advice
  and can't fail a check.
- **Two triggers.** `pull_request` works as in gate mode. A label is the usual way to ask for one, and
  checking for it is the calling workflow's `if:`. `workflow_dispatch`, in counsel mode only, reviews the
  branch it is started on against the repo's default branch. There is no PR to comment on, so the result
  goes to the job log and the run's summary.
- **It never fails the job on advice.** A red verdict, or a review that couldn't run, ends as an advisory
  comment that says so. A trigger that isn't allowed, or no usable credential, still fails: those are
  setup problems and not opinions.

**What CI covers.** `.github/workflows/ci.yml`'s `composite-action-self-check` job checks that
`action.yml` and `examples/*.yml` parse as YAML and that every file `action.yml` references under
`github.action_path` actually exists. On a PR with the token secret present, it also runs the action
live against that PR (`uses: ./`). `.github/workflows/review-gate.yml` runs the released `@v1` on this
repo's own PRs. Fork PRs get no secret, so they get the static checks only.

## Deliberately absent

- No fleet/multi-repo sweep — the gate runs on one repo, from that repo. Loop it yourself.
- No third-party reviewer integration (e.g. bot-review aggregation) — extension point, not core.
- No auto-merge, ever. The gate posts a verdict; a human merges.
- No write access needed beyond posting one PR comment — true of the gate/action itself. This
  repo's own maintenance CI is the one deliberate exception: the `publish-wiki` job pushes to the
  wiki repo under `contents: write` on every push to dev (see the `sync-wiki.py` Layout entry
  below) — that's this repo's docs-publishing job, not the shipped gate.
- No reviewers other than Claude Code. A reviewer has to be limited to reading the change, and that is
  only done for Claude Code.
- No review of a PR by number. The CLI reviews commits that are in your clone, and the action reviews PRs.
- No review of draft PRs.
- **No `workflow_run` fork-PR gating.** The two-stage pattern (a secretless `pull_request` job
  uploads the diff as an artifact; a trusted `workflow_run` job reviews it) is GitHub's documented
  answer to gating fork PRs, but it does not work here and the action refuses that trigger outright.
  `action.yml` takes the pull request from the event, which is absent under `workflow_run`, and GitHub
  documents `workflow_run.pull_requests` as empty for PRs from forks. SECURITY.md's "Fork pull requests"
  section states the operational consequence.

## Layout

```
pantheon/                  the CLI and the action's code, stdlib-only,
                           pipx/pip-installable (pyproject.toml). Module map:
                             cli.py        `pantheon gate` and `pantheon counsel`
                             action.py     the action's Review step
                             review.py     one review: prompt, run, verdict. Both of the above use it
                             reviewer.py   starts Claude Code, checks what it offers, reads its answer
                             reviewtools.py  the four tools a reviewer gets
                             git.py        how this package runs git
                             claude_install.py  the pinned Claude Code for GitHub runners
                             basepin.py    symlink-safe base-pinned file reads
                             verdict.py    the ONE verdict-decision implementation
                             evidence.py   did the run open the change ("Evidence of a review")
                             specs.py      which specs Apollo is given ("Apollo's specs")
                             render.py     the combined-PR-comment renderer
                             jqjson.py     the one jq-compatible JSON parse/serialize boundary
agents/                    five canonical personas (the single source of truth), plus
                           __init__.py — a packaging-only marker (no code, no re-exports) so
                           setuptools ships this directory as `pantheon.agents` in the wheel
                           (pyproject.toml's package-dir remap); invisible to every consumer
                           that reads the *.md files directly (install.sh, bootstrap.sh,
                           action.yml) — see the file's own header comment
skills/                    four canonical Claude Code skills (gate, counsel, spec-driven,
                           design-contract) — the single hand-maintained source, same shape as
                           agents/ under rule 4; install.sh --claude copies them verbatim into
                           .claude/skills/<name>/SKILL.md, never regenerated
action.yml                 the published composite action (see "Published action" above) —
                           the whole install for a target repo via Way C is
                           examples/review-gate.yml; install.sh's Way A generates a
                           comparably thin SHA-pinned caller of this same file
examples/review-gate.yml   the consumer stub for action.yml; the entire footprint of
                           the published-action surface in a target repo
examples/review-counsel.yml the consumer stub for `mode: counsel` — workflow_dispatch plus a
                           label-gated pull_request trigger; see "Counsel mode (the Action)" above
tests/                     10 bash fixture-test scripts (black-box against the CLI, or unit
                           tests for install.sh/bootstrap.sh/release.yml's own logic) plus the
                           pytest files (tests/test_*.py) — tests/README.md is the canonical,
                           complete list (verified against `git ls-tree -r tests/`; CI asserts the
                           two stay in sync). Don't re-list them here — that's exactly the
                           forked-inventory shape rule 5 exists to prevent.
install.sh                 idempotent installer into a target repo (refuses to clobber
                           customized files); does not install gate.conf; --claude/--cursor/
                           --codex/--gemini generate per-tool projections of agents/*.md for
                           in-session use (see "Generated per-tool projections" above)
bootstrap.sh                user-level, repo-independent CLI install (Way B) — a single
                           self-contained script (no shared lib, deliberately, since the
                           curl|bash install path fetches it alone); installs the `pantheon`
                           package into a venv under --prefix; --version vX.Y.Z pins the
                           remote-fetch path to a tagged, checksum-verified GitHub Release
                           instead of dev's current HEAD (see RELEASING.md and
                           .github/workflows/release.yml below)
sync-wiki.py                regenerates the GitHub wiki as a read-only projection of the gated
                           docs (PAGE_MAP); ci.yml's publish-wiki job (push-to-dev only,
                           `contents: write`) re-renders it after every push to dev — hand edits
                           to the wiki are overwritten on the next sync
.github/workflows/release.yml  tag-push (`v*.*.*`, strict-semver-validated) release gate: re-
                           runs most of ci.yml's lint-and-test suite pinned at the tag, builds the
                           versioned surface tarball + SHA256SUMS and publishes both as a
                           GitHub Release, then publishes the sdist/wheel to PyPI via the
                           trusted-publisher OIDC exchange (publish-pypi job, `id-token: write`,
                           gated on the Release step succeeding)
RELEASING.md                the operator's release ceremony — dev green, dev->main promotion
                           PR, tagging main, moving the v1 major tag, post-release verification
docs/                      anything that doesn't fit above
```
