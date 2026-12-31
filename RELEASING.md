# Releasing — the operator's ceremony

This is a human checklist, not automation — `.github/workflows/release.yml` only reacts to a tag
push (build + test + publish); it never creates or moves a tag itself. `main` is protected and
the `v*` tag pattern has its own ruleset, so most of this can only be done by whoever has that
access. Doc index: [docs/README.md](docs/README.md). Binding contract: [DESIGN.md](DESIGN.md).

## Checklist

- [ ] **`dev` is green.** `origin/dev`'s latest commit has a passing `ci` run (all four jobs:
      `lint-and-test`, `setup-smoke`, `composite-action-self-check`, `publish-wiki`).
- [ ] **Bump `pyproject.toml`'s `version` to match the tag you're about to cut** — PEP 440 form,
      no `v` prefix (tag `vX.Y.Z` → `version = "X.Y.Z"`). Do this as part of the
      `dev` → `main` promotion PR below (or a follow-up commit on `main` before tagging) — it must
      land on the commit you're about to tag. `.github/workflows/release.yml`'s `test` job gates
      on this: a tag that doesn't match `pyproject.toml`'s version fails loud, before the build
      step ever runs, so a forgotten bump blocks the release rather than shipping a
      mismatched-version tarball/wheel.
- [ ] **Promote `dev` → `main` via PR.** `main` is protected — no direct push. Open a PR from
      `dev` into `main`, get it reviewed, merge it. The merge commit on `main` is what gets
      tagged, never a commit that only exists on `dev`.
- [ ] **Tag the `main` commit:**
      ```bash
      git fetch origin
      git tag -a vX.Y.Z origin/main -m "vX.Y.Z"
      git push origin vX.Y.Z
      ```
      The push fires `.github/workflows/release.yml`, which runs six steps in order:
      1. **Reject a non-strict tag.** The workflow's own `v*.*.*` trigger is a glob and would
         otherwise also fire on `v1.2.3-rc1` or similar, but `bootstrap.sh --version` only ever
         accepts strict `vX.Y.Z` (digits only, no `-rc1`/build-suffix) — a release built from
         anything looser would be unfetchable by that surface. This step refuses the tag before
         anything else runs.
      2. **Enforce the promotion order.** Refuses unless the tagged commit is reachable from
         `origin/main` — a well-formed `vX.Y.Z` tag cut straight from `dev` (skipping the
         promotion step above) fails here, not silently.
      3. **Verify the tag matches `pyproject.toml`'s version** (the bump step above) — fails
         loud on mismatch, before any build or test step runs.
      4. **Re-run most of the lint/fixture/quality-gate suite.** The fixture suites `ci.yml`'s
         `lint-and-test` job runs, plus the `pantheon` package's own `pip install -e .` +
         `ruff`/`mypy`/`pytest` gates — pinned at the tag (not a branch head). It leaves out
         actionlint, `tests/check_action_expressions.py`, `tests/test-action-refs.sh`, the unchecked
         `mktemp -d` guard, the two doc-text checks and the `sync-wiki.py` check. Only `ci` covers
         those, so confirm it is green on the `main` commit before tagging.
      5. **Build and publish.** Only if step 4 passes: builds `review-pantheon-vX.Y.Z.tar.gz`
         (`agents/`, `skills/`, `pantheon/`, `pyproject.toml`, `bootstrap.sh`, `install.sh`,
         `REVIEW_RULES.example.md`, `gate.conf.example`, `LICENSE`, `README.md`) — generates `SHA256SUMS`, and publishes both as a GitHub
         Release with auto-generated notes.
      6. **Publish to PyPI.** Only if step 5 succeeds: builds the sdist + wheel
         (`python -m build`) and publishes them via PyPI's trusted publisher — OIDC only, no API
         token or secret involved. The trusted publisher is configured on PyPI's side for owner
         `G-Schumacher44`, repo `review-pantheon`, workflow `release.yml`, environment `pypi`;
         this job runs under a GitHub Environment named `pypi`, which is also where any
         deployment protection rules (required reviewers, wait timers) can be added later — see
         Settings → Environments on the repo.
- [ ] **Verify the release workflow went green and every asset landed** before announcing
      anything: `gh run list --workflow=release.yml --limit 1`,
      `gh release view vX.Y.Z` (confirm `review-pantheon-vX.Y.Z.tar.gz` AND `SHA256SUMS` are
      both listed as assets, not just one), and `pip index versions review-pantheon` (or the
      package's PyPI project page) to confirm `X.Y.Z` published.
- [ ] **Tick the GitHub Marketplace box — every release, not just the first.** The workflow's
      `gh release create` step above publishes the Release non-interactively, so this is a
      follow-up edit: open the Release in the GitHub UI (Releases → the tag → Edit release) and
      check "Publish this Action to the GitHub Marketplace" before saving. Marketplace does NOT
      automatically adopt a repo's newer releases or a moved `v1` tag — a release that skips this
      checkbox leaves the Marketplace listing pointing at the previous published release even
      though PyPI, the GitHub Release, and `v1` have all advanced. `action.yml`'s branding block
      (`branding:`) already satisfies Marketplace's listing requirements, so this is a checkbox,
      not a follow-up implementation task.

## Moving to a newer Claude Code

The action installs the version named in `pantheon/claude_install.py`. Update it in an ordinary PR to `dev`:

1. Pick a version: `npm view @anthropic-ai/claude-code dist-tags`. `stable` is the usual choice.
2. Change `VERSION`, and the hash of each platform with it. Each hash is `dist.integrity` in
   `https://registry.npmjs.org/@anthropic-ai/claude-code-<platform>/<version>`, without the `sha512-` in front.
3. Run `pytest -q tests/test_claude_install.py`, then a real review with that version on your machine:
   `pantheon gate --branch`. If it offers a reviewer any other tool, the review stops and says so.

## Moving the `v1` major tag

> [!WARNING]
> Moving `v1` re-points **every consumer's `uses: G-Schumacher44/review-pantheon@v1`** — the
> published-action surface (`examples/review-gate.yml`, `docs/SETUP.md`'s Way C, any external repo
> that copied that reference) starts running whatever `v1` now points at on their very next PR,
> no opt-in, no notice. Only ever move it to a tag that just passed the release gate above —
> never straight from a local branch, never before `SHA256SUMS`/the tarball are confirmed
> attached.

```bash
git tag -f v1 vX.Y.Z
git push -f origin v1
```

The `v*` tag ruleset restricts who can force-push tags matching this pattern — if this fails
with a permissions error, that's the ruleset doing its job, not a bug.

## After releasing

- [ ] Spot-check `examples/review-gate.yml`'s `uses: G-Schumacher44/review-pantheon@v1` still
      resolves to the tag you just moved `v1` to (`gh api repos/G-Schumacher44/review-pantheon/git/ref/tags/v1`).
- [ ] `install.sh`'s Way A pins a full commit SHA (`WAY_A_PIN_SHA`/`WAY_A_PIN_RELEASE` near its
      top), deliberately NOT the `v1` tag — moving `v1` above does not re-pin it. A release can't hold its
      own commit SHA, so re-pin right after every release: resolve the new tag's commit the same way,
      update both constants, run `tests/test-install.sh`, and merge that to `dev`.
- [ ] **Bump the Homebrew tap** ([g-schumacher44/homebrew-tap](https://github.com/G-Schumacher44/homebrew-tap),
      `Formula/review-pantheon.rb`): point `url` at the new PyPI sdist and update `sha256`
      (`curl -s https://pypi.org/pypi/review-pantheon/json` → the sdist entry's URL + digest —
      wait for the PyPI publish job above to finish first). Without this, `brew install` keeps
      serving the previous release indefinitely.

## Migrating a pre-#36 installed workflow

Issue #36 deleted the vendored `action/review.yml` reimplementation, so every install method is now
a thin caller of `action.yml`. A repo whose `.github/workflows/review.yml` still carries the OLD
vendored copy behaves differently on fork PRs — a separate `fork-notice` job with the `review` job
skipped at *job* level, so the check reports **skipped**, not **success** — and needs a one-time
migration.

- **Reinstall the generated workflow.** Delete the old `.github/workflows/review.yml`, then re-run
  `install.sh`. A bare re-run is not enough: the installer never overwrites a file lacking its
  GENERATED marker (the old vendored copy has none), so it reports a skip with this same
  delete-and-rerun instruction instead.
- **Fix required checks (do this or every PR blocks).** The old matrix workflow reported per-agent
  contexts — `review (artemis)`, `review (apollo)` — that the generated replacement does not emit;
  it reports one `review` context. If you made the old contexts required, branch protection waits
  forever for checks that can no longer report. Remove the old matrix contexts, require `review`.
- **Customized personas keep working by default.** The generated workflow sets
  `personas_path: .github/review-agents`, so persona copies the migration preserved stay in effect.
  Only if you deleted that line from the generated stub does the gate fall back to the bundled set.
