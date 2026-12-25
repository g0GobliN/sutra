# Repository settings

SUTRA's governance lives in two places. Files in this repository describe the
automation, and a diff shows every change to them. Settings on github.com decide
whether that automation can block a merge, who approves a release, and which
tokens a workflow receives. A workflow cannot set those, and a merged file does
not prove they are on.

This page separates the two, records what was inspected on 2026-12-18, and lists
the changes that need an administrator. Re-check a value before relying on it;
GitHub state changes outside this repository.

## Enforced by files in this repository

| File | Runs on | What it enforces |
| --- | --- | --- |
| `.github/workflows/ci.yml` | pull request, push to `main`, `v*` tag | path-classified: code PRs run the suite on Python 3.11–3.14 Linux and Windows, `package`, `validate` and `hyphen-checkout`; macOS 3.13 runs on pushes and manual runs, not pull requests; validates the installed wheel and CLI, Hermes plugin validation and live adapter tests, and tag/version agreement |
| `.github/workflows/lint.yml` | pull request, push to `main`, `v*` tag | `ruff check .` at the pinned version and the GitHub configuration validator; a separate `docs links` job runs `scripts/check_markdown_links.py` for every change |
| `.github/workflows/security.yml` | pull request, push to `main`, weekly, manual | `pip-audit` over every non-dev runtime requirement and workflow trust-boundary checks; path-classified on pull requests |
| `.github/workflows/codeql.yml` | pull request, push to `main`, weekly, manual | CodeQL on the Python sources with the `security-extended` query pack; path-classified on pull requests |
| `.github/workflows/dependency-review.yml` | pull request that changes a dependency manifest or lock file | fails a pull request that introduces a high or critical advisory; requires the repository dependency graph to compare manifests |
| `.github/workflows/release.yml` | manual dispatch only | tests the tagged commit, builds once, publishes checksums, rehearses on TestPyPI, then promotes the same artifact to PyPI behind the `pypi` environment |
| `.github/workflows/prebuild.yml` | `v*` tag, manual | builds the five Node binding triples and uploads workflow artifacts; publishes nothing |
| `.github/workflows/npm-publish.yml` | GitHub Release published, manual | downloads the Prebuild artifacts for the tag, stages the five prebuilds and publishes `@goblin01/core` to npm with the `NPM_TOKEN` repository secret |
| `.github/workflows/benchmark.yml` | pull request, push to `main`, manual | path-classified: code changes measure the fixtures on 3.11–3.14 and upload benchmark artifacts |
| `.github/workflows/stale.yml` | weekly | marks inactive issues after 180 days, closes after 45 more, and exempts assigned, milestone, security and pinned items |
| `.github/dependabot.yml` | weekly | grouped action and telemetry updates |
| `.github/CODEOWNERS` | every pull request | names the owner of each area |
| `.github/ISSUE_TEMPLATE/` | new issue | bug, feature and documentation forms; security reports route to the private advisory page |
| `.github/PULL_REQUEST_TEMPLATE.md` | new pull request | summary, testing, compatibility, security and documentation evidence |

Path-aware gating runs in `scripts/classify_changes.py`: on pull requests a
documentation-only change skips the heavy test, benchmark, security and CodeQL
jobs while the lint workflow still runs Ruff, the configuration validator and
the Markdown link check. A dependency-review job runs only when a dependency
manifest or lock file changes. Pushes to `main`, tags and manual runs do not use
the docs-only shortcut.

## Inspected on github.com

### Ruleset for `main`

One active repository ruleset named `main` (id 29757607, branch target, updated
2026-12-17) applies to the default branch with no bypass actors. Treat the values
below as the state at inspection time, not as something this repository
guarantees.

| Setting | Current value |
| --- | --- |
| Require a pull request before merging | yes |
| Required approving reviews | 0 |
| Dismiss stale approvals on new commits | no |
| Require review from code owners | no |
| Required status checks | none (`required_status_checks` is empty); strict current-branch policy is set |
| Require conversation resolution | no |
| Require linear history | no |
| Allow force pushes | no |
| Allow branch deletion | no |
| Code scanning rule | CodeQL alerts at errors/warnings, security alerts high or higher |
| Bypass actors | none |

### Security features

| Setting | State |
| --- | --- |
| Dependency graph | enabled at inspection; the SBOM endpoint returned 147 packages, so dependency review can compare manifests |
| Dependabot alerts / vulnerability alerts | enabled at inspection; the vulnerability-alerts endpoint returned 204 with no open alerts |
| Dependabot security updates | disabled |
| Secret scanning | enabled |
| Secret scanning push protection | enabled |
| Secret scanning validity checks | disabled |
| Secret scanning non-provider patterns | disabled |
| Code scanning alerts | 0 open alerts at inspection (5 fixed); the ruleset requires CodeQL alerts at errors/warnings and security alerts high or higher |

### Actions

| Setting | State |
| --- | --- |
| Actions enabled | yes, all actions allowed |
| Default `GITHUB_TOKEN` permission | read-only |
| Require actions pinned to a full-length commit SHA | no |
| Allow GitHub Actions to approve pull requests | no |

### Environments

| Environment | Protection |
| --- | --- |
| `pypi` | no protection rules or deployment branch policy; administrators may bypass (created 2026-12-18) |
| `testpypi` | no protection rules or deployment branch policy; administrators may bypass (created 2026-12-18) |

GitHub lists only the `pypi` and `testpypi` environments. The unused
`github-pages` environment and `gh-pages` branch from the retired benchmark page
were removed on 2026-12-21. The `pypi` and `testpypi` environments were created
by the release workflow on 2026-12-18 and Trusted Publishing is registered for
both (the 0.1.0 release published successfully), but neither environment has
protection rules or a deployment branch policy yet. See [release.md](release.md).

### Repository metadata

Verified on 2026-12-18, the repository description reads
"Cut your coding agent's token costs by 60–90%. SUTRA shrinks what it sends to
the model — tool outputs, history, instructions, tool catalogs — and restores
any removed text exactly. Works with Claude Code, Codex CLI, OpenCode, Hermes,
DeepSeek Harness, MCP." The homepage is `https://sutra-alive.vercel.app/`.
Fifteen topics are set: `agent-tools`, `ai-agents`, `claude-code`, `cli`,
`codex`, `context-compression`, `cost-optimization`, `cursor`,
`developer-tools`, `llm`, `mcp`, `open-source`, `prompt-caching`, `python` and
`token-optimization`. The headline range refers to the deterministic and
full-prompt measurements; it is not a statistical billing forecast or a claim
about broad live task quality.

### Merge and repository flags

Merge commits, squash merges and rebase merges are all allowed. Automatic merge
is off, branch deletion after merge is off, and commit sign-off is not required.
Issues, projects, a wiki and discussions are enabled.

## Administrator actions

None of these can be done by a workflow. The dependency graph and vulnerability
alerts were enabled through the GitHub API after the first inspection, and the
CodeQL alerts were resolved; the remaining items are owner decisions or still
outstanding.

1. **Choose required status checks.** The ruleset currently requires no named
   status checks. Add the CI jobs you want to block merges (for example the
   Python `test` legs, `lint`, and `docs links`) after confirming their exact
   check names. `dependency-review` and CodeQL analysis are path-gated or can be
   absent for some pull-request shapes, so do not require a check that will not
   report on every pull request.
2. **Keep dependency graph and alerting enabled.** Dependency review is
   path-gated to manifest and lock-file changes and uses GitHub's dependency
   graph to compare a change. The graph and vulnerability alerts are enabled;
   Dependabot security updates remain disabled. Enable Dependabot security
   updates if automatic fix pull requests are wanted, and keep watching the
   CodeQL alert count as the code changes.
3. **Protect the release environments.** The `pypi` and `testpypi`
   environments now exist and Trusted Publishing is registered for both, but
   neither has protection rules or a deployment branch policy. Configure
   `pypi` with required reviewers and a tag or branch restriction (for example
   `v*`) so production publication needs approval, and add any restriction you
   want on `testpypi`.
4. **Enable "Require actions pinned to a full-length commit SHA".** Every
   action in this repository is pinned to a SHA, and the lint workflow enforces
   that in the file it validates. The repository setting closes the gap for any
   workflow added later.
5. **Enable secret scanning validity checks** and consider non-provider
   patterns once you accept the extra alert volume.
6. **Keep review requirements at 0 while there is a single maintainer.** GitHub
   does not count an author's own review, and it does not accept a code owner's
   review of their own change. Requiring one approval or code-owner review
   would make every pull request unmergeable until a second maintainer with
   write access exists; `CODEOWNERS` already routes the review request.
7. **Review merge and cleanup flags.** Decide whether to disable any of merge
   commit, squash or rebase merging, enable automatic merge, or delete branches
   after merge; the current repository flags are recorded above. Consider
   whether the wiki and projects should stay enabled alongside `docs/`.

## Re-checking

```bash
gh api repos/g0GobliN/sutra --jq '{default_branch, allow_merge_commit, allow_squash_merge,
  allow_rebase_merge, allow_auto_merge, delete_branch_on_merge, has_wiki, has_discussions, security_and_analysis}'
gh api repos/g0GobliN/sutra/rulesets
gh api repos/g0GobliN/sutra/rulesets/29757607
gh api repos/g0GobliN/sutra/actions/permissions
gh api repos/g0GobliN/sutra/actions/permissions/workflow
gh api repos/g0GobliN/sutra/environments
gh api repos/g0GobliN/sutra/code-scanning/alerts --jq 'group_by(.state) | map({state: .[0].state, count: length})'
gh api repos/g0GobliN/sutra/dependency-graph/sbom --jq '.sbom.packages | length'
gh repo view g0GobliN/sutra --json description,repositoryTopics
```

The workflows' own trust boundaries are checked without GitHub access:

```bash
python scripts/check_github_config.py
```

## What is deliberately absent

- No funding configuration: there is no sponsorship account, and a
  configuration pointing at a profile page promises nothing.
- No public security issue form: `SECURITY.md` and the issue chooser both point
  at the private advisory page, and a form that collects vulnerability details
  in public would contradict them.
- No GitHub release artifacts: Python publishing is Trusted Publishing from a
  tagged build, and the changelog is the release record. The npm workflow uses
  the GitHub Release event as its publication trigger and uploads no assets.
