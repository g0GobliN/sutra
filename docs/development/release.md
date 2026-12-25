# Releasing SUTRA

SUTRA is published to PyPI as **`sutra-agent`**. The import package and the
console commands remain `sutra`; the name `sutra` on PyPI belongs to an unrelated
project, which is why the distribution carries a suffix.

Releases are built and uploaded by GitHub Actions through
[PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/). The build
job never holds an upload credential: each publish job exchanges a GitHub OIDC
identity for a short-lived token that PyPI accepts only from the publisher
registered for this repository, workflow and environment. No long-lived PyPI
API token is stored in the repository, in a workflow file, or on a maintainer's
machine.

This document describes the process any authorized maintainer can follow. It is
not a grant of permission: production publishing is restricted to maintainers
who can approve the protected `pypi` environment (see
[Publication model](#publication-model)).

## Distribution identity

| | Value |
|---|---|
| Distribution name | `sutra-agent` |
| Import package | `sutra` |
| Console commands | `sutra`, `sutra-mcp`, `sutra-hook` |
| Repository | [`g0GobliN/sutra`](https://github.com/g0GobliN/sutra) |
| Publishing workflow | `.github/workflows/release.yml` |
| Production environment | `pypi` |
| Rehearsal environment | `testpypi` |

These values are part of the trust configuration. Changing the distribution
name, the workflow filename, the repository, or an environment name invalidates
the publisher registration on the index and requires it to be registered again.

## Publication model

- **TestPyPI** (`https://test.pypi.org`) is a rehearsal index. Nothing published
  there reaches users, and it is safe to publish the same version there while
  validating a release.
- **PyPI** (`https://pypi.org`) is production. A version published there is
  visible to every user and cannot be reused.
- The workflow's `publish-pypi` job targets the `pypi` environment. Create both
  the `pypi` and `testpypi` environments in the repository settings before the
  first release (see [repository-settings.md](repository-settings.md)); configure
  `pypi` with required reviewers so the job pauses until an authorized maintainer
  approves it. `testpypi` needs no required reviewers because a rehearsal cannot
  affect users.
- Contributors can prepare, test and review a release change, but cannot publish
  it without environment approval and a valid Trusted Publishing registration.

The workflow is started manually (`workflow_dispatch`) with the release tag to
build, the target index (`testpypi` or `pypi`) and an optional
`artifact_run_id`; pushing a tag does not publish or start a build. It builds
from the tag, never from a moving branch tip, and the build refuses to continue
when the tag, `__init__.py` and `plugin.yaml` disagree.

A run builds once. `test` checks out the tagged commit and runs the product
suite before anything is produced, so a tag whose commit fails the tests never
yields an artifact. `build` then produces `dist/` and a `SHA256SUMS` manifest, uploads
them as one immutable workflow artifact, and every later job downloads that
artifact. Production is a promotion of those same bytes: `publish-pypi` needs
`verify-testpypi`, so a dispatch cannot reach PyPI without publishing to
TestPyPI, installing from it and comparing the served files with the manifest.
There is no workflow input that skips the rehearsal.

Builds are not byte-reproducible across every runner toolchain revision: the
archives carry timestamps, so a rebuild of the same tag can differ. A separate
rehearsal therefore records the bytes that TestPyPI serves, and a later
production dispatch must reuse that exact artifact rather than build again. Set
`artifact_run_id` to the successful rehearsal run's id; `build` then verifies the
run belongs to this repository, was dispatched for this tag, and built the tag's
commit, downloads its `dist` artifact and checks `SHA256SUMS`, instead of
running `python -m build`. The rest of the run is unchanged, so the checksum,
TestPyPI served-file comparison and protected production approval still apply.

## Trusted publisher registration

Both indexes need an entry for this repository. The entries are identical except
for the index and the environment:

| | PyPI | TestPyPI |
|---|---|---|
| Project name | `sutra-agent` | `sutra-agent` |
| Owner | `g0GobliN` | `g0GobliN` |
| Repository | `sutra` | `sutra` |
| Workflow | `release.yml` | `release.yml` |
| Environment | `pypi` | `testpypi` |

Register or inspect the entries from the account's publishing settings:

- PyPI: <https://pypi.org/manage/account/publishing/>
- TestPyPI: <https://test.pypi.org/manage/account/publishing/>

Before an index accepts the entry, the account must meet that index's
authentication requirements. PyPI requires a verified primary email address;
TestPyPI additionally requires two-factor authentication before account changes.
Authorized maintainers are responsible for enabling the security features their
accounts require and for retaining recovery credentials in the team's approved
secret storage. Recovery codes and passwords are never committed to this
repository or pasted into issues, pull requests or chat.

Until the project's first upload, the project does not exist on the index, so
the registration is a **pending publisher** created from the account's
publishing settings rather than from a project page. Using it for the first time
creates the project and converts the pending entry into a regular publisher in
the same upload. A pending publisher does **not** reserve the name: if another
account publishes `sutra-agent` first, the pending entry becomes unusable.

Keep the environment names exactly as listed. They are part of the identity PyPI
verifies, and renaming an environment means registering the publisher again.

## Versioning and changelog

A release version is declared in two files and must agree everywhere:

- `__init__.py` — `__version__`, which `sutra --version` and the built metadata
  read;
- `plugin.yaml` — `version`, which the Hermes plugin manifest reports.

`scripts/check_version.py <tag>` compares both against a tag such as `v1.2.3`,
requires a matching `CHANGELOG.md` heading, and fails with the mismatch or the
missing heading before anything is built. `build` runs it first; its `--notes`
mode prints the section under that heading, which the workflow appends to the
run summary as the release notes. Bump both files and add the heading in the
same commit.

`CHANGELOG.md` follows [Keep a Changelog](https://keepachangelog.com/) style:
entries accumulate under `## Unreleased`, and a release moves them under a
`## <version> (unreleased)` heading. The heading keeps `(unreleased)` until the
version is actually on PyPI; only then does it take the publication date. The
heading itself must exist for the tag, in either form, or the build stops.
Describe user-visible behaviour, not the internal sequence of commits.

## Preparing a release

1. Bump the version in `__init__.py` and `plugin.yaml`.
2. Move the `CHANGELOG.md` entries from `Unreleased` under the new version.
3. Update the `README.md` install section if what users install or run changed.
4. Open a pull request and wait for CI. Every job must pass:
   - the product suite on Python 3.11, 3.12, 3.13 and 3.14 on Linux and Windows;
     the macOS 3.13 job runs on pushes to `main` and manual runs, not pull
     requests (see [repository-settings.md](repository-settings.md));
   - `ruff check .` and the GitHub configuration validator, which `lint.yml`
     runs separately from the product suite, plus the Markdown link check;
   - `hermes plugins validate .` at the pinned Hermes revision;
   - the `package` job, which builds the sdist and wheel, runs
     `twine check --strict`, validates the archive contents, installs the
     wheel in a clean environment and exercises the installed CLI: `detect`,
     `doctor`, `status`, the adapter dry runs for `hermes`, `claude`,
     `opencode`, `openclaw` and `codex`, and OpenCode and OpenClaw
     install/reinstall/uninstall round trips;
   - the hyphen-checkout job, which proves the suite runs from a directory whose
     name is not a valid Python module name (as GitHub tarballs extract).
5. Merge the pull request. The release is built from a tag on the merged commit,
   so the merged tree is what users receive.

## Building and validating from a checkout

The same checks CI runs can be reproduced before tagging:

```bash
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
python scripts/verify_dist.py dist --version X.Y.Z
python scripts/verify_dist.py dist --check-index
sha256sum dist/*.whl dist/*.tar.gz > SHA256SUMS
sha256sum -c SHA256SUMS
```

`verify_dist.py` inspects the archives rather than their metadata. It requires
every runtime module, bundled adapter script, `plugin.yaml` and
`opencode_plugin.js` in the wheel; it rejects tests, caches, benchmark and probe
trees, and absolute paths; and it checks that metadata
declares `License-Expression: Apache-2.0`, that the only unconditional runtime
requirement is `cryptography>=46` (anything else is rejected), and that the four
console entry points exist. With `--check-index` it asks PyPI
whether that version already exists and fails the build before an upload could be
rejected halfway.

A successful run ends with:

```text
OK sutra_agent-X.Y.Z-cp39-abi3-<platform>.whl ... and sutra_agent-X.Y.Z.tar.gz are a sutra-agent X.Y.Z release
```

## TestPyPI rehearsal

Tag the merged commit, then run the workflow against TestPyPI:

```bash
git tag vX.Y.Z
git push origin vX.Y.Z
```

In GitHub: **Actions → Release → Run workflow**, with `tag=vX.Y.Z` and
`target=testpypi`. The run:

1. checks out the tag and verifies the tag and declared versions agree;
2. builds one cp39-abi3 `sutra-agent` wheel for each supported platform
   (Linux x86_64/aarch64, macOS x86_64/aarch64, Windows x64) plus the sdist
   from the same tag, bundles those files once, runs `twine check --strict`,
   validates the archive contents and refuses a version PyPI already serves;
3. records `SHA256SUMS` over those exact files and uploads `dist/` plus that
   manifest as one immutable workflow artifact;
4. installs the **sdist** and the matching platform wheel in clean
   environments on Python 3.11, 3.12, 3.13 and 3.14, then exercises
   `sutra --version`, `sutra config`, `sutra compress`, `sutra restore`,
   `sutra-hook` and `sutra status --json`;
5. re-verifies the checksums and publishes that artifact to TestPyPI through
   OIDC;
6. waits for TestPyPI to serve the version, installs it there, runs
   `sutra --version`, downloads the served files and compares their SHA-256
   values with `SHA256SUMS`.

Steps 1–6 also run when the target is `pypi`; no dispatch reaches production
without them.

Verify the artifact the way a user would, in a fresh environment:

```bash
python3 -m venv /tmp/sutra-check
/tmp/sutra-check/bin/pip install --index-url https://pypi.org/simple/ "cryptography>=46"
/tmp/sutra-check/bin/pip install --no-deps \
    --index-url https://test.pypi.org/simple/ sutra-agent==X.Y.Z
/tmp/sutra-check/bin/sutra --version
```

The expected output is `sutra X.Y.Z`. The runtime dependency (`cryptography>=46`,
plus its transitive `cffi`) is installed from PyPI first; `--no-deps` then only
installs the TestPyPI-hosted wheel. Omit the first command only when the
dependency is already present; never run `--no-deps` without it. The release
publishes one platform-specific cp39-abi3 `sutra-agent` wheel per supported
platform (Linux x86_64/aarch64, macOS x86_64/aarch64, Windows x64) plus the
sdist, all under the single `sutra-agent` PyPI project; there is no pure
`py3-none-any` fallback wheel and no separate native project. `cryptography`
publishes wheels for supported platforms, while Intel macOS and 32-bit Windows
builds are not covered by current `cryptography` wheels and require a source
build (Rust/OpenSSL) or leave store encryption unavailable.

## Production publication

Run **Actions → Release → Run workflow** again with the same tag,
`target=pypi` and `artifact_run_id` set to the successful rehearsal run's id
(the number in its URL). Production is a promotion, not a second build:

- `bundle` downloads the rehearsal's `dist` artifact, confirms that run was
  dispatched for this tag and built its commit, and re-checks `SHA256SUMS`;
  it does not rebuild the platform wheels. Without `artifact_run_id` the
  build matrix rebuilds, which is only safe when TestPyPI does not already
  serve the version — a rebuild that differs from the rehearsal fails the next
  step by design;
- the smoke, TestPyPI publication and TestPyPI verification jobs still run,
  in that order; `skip-existing: true` lets the TestPyPI upload succeed when
  the rehearsal already published the version, and the served-file comparison
  still fails the run if TestPyPI serves different bytes;
- `publish-pypi` requires `verify-testpypi` and `bundle`, so a failed or
  skipped rehearsal blocks production — there is no dispatch input that
  bypasses it;
- `publish-pypi` has no checkout and no build step. It downloads the `dist`
  artifact, runs `sha256sum -c SHA256SUMS`, and only then uploads;
- the job targets the protected `pypi` environment, so it pauses for a required
  reviewer. Approval is the final human authorization step; the workflow then
  uploads the wheel, the sdist and a signed attestation through OIDC.

`tests/test_release_workflow.py` reads the workflow and fails if the production
job stops depending on `verify-testpypi`, starts rebuilding, or loses the
checksum verification.

The final job downloads the verified `dist` artifact, re-checks
`SHA256SUMS`, installs `sutra-agent==X.Y.Z` from PyPI with a 20-minute bounded
retry for simple-index propagation, and runs `sutra --version` and `sutra config`.
Each attempt is logged with the remaining window and the retry delay grows from
10 to 60 seconds. It then compares the served version, wheel and sdist hashes
with the built manifest, so a successful upload that cannot be installed, a
wrong version, or differing bytes fails the workflow instead of passing
silently.

## npm package

The optional Node binding is published separately from PyPI as
**`@goblin01/core`**. The package version matches the release tag, and one
tarball contains the five prebuilt binaries under
`prebuilds/<triple>/sutra_node.node` (Linux x86_64/aarch64, macOS x86_64/arm64,
Windows x64).

Publishing is handled by `.github/workflows/npm-publish.yml`:

- it runs when a GitHub Release is published, or manually with
  `workflow_dispatch`, the release tag and an optional `prebuild_run_id`;
- it checks out the tag, verifies the tag and declared versions agree with
  `scripts/check_version.py`, and sets the package version from the tag;
- it downloads the successful Prebuild workflow run for the tag commit (or the
  requested `prebuild_run_id`), stages all five artifacts and checks the npm
  tarball contains every prebuild;
- it publishes with the `NPM_TOKEN` repository secret through `setup-node`'s
  `registry-url`, then installs the published version in a clean directory and
  loads the native binding on Linux x86_64.

The Prebuild workflow itself remains artifact-only and holds no registry
token. Prebuild artifacts are retained for 90 days, so publish a release before
they expire; the workflow refuses to republish a version npm already serves.

## Post-publication verification

- Open <https://pypi.org/project/sutra-agent/> and confirm the long description
  renders as expected: headings, tables and links should display.
- PyPI has no separate project-icon upload; the project logo comes from the
  README's top image, which must be an absolute HTTPS URL. PyPI's image proxy
  caches by URL, so a changed logo must use a fresh filename in `README.md`
  (see [`public/logo/README.md`](../../public/logo/README.md)); overwriting the old
  asset leaves the cached image on the page.
- Confirm the release shows the wheel, the sdist and the attestation.
- Install from PyPI in a clean environment:

  ```bash
  python3 -m venv ~/.sutra-venv
  ~/.sutra-venv/bin/pip install sutra-agent
  ~/.sutra-venv/bin/sutra --version
  ~/.sutra-venv/bin/sutra install --dry-run
  ```

  `install --dry-run` exits 1 with an explanation when no supported client is
  installed; that is expected on a bare machine, not a failed installation.
  The bootstrap installers run `sutra install` automatically after the package
  verifies and tolerate that non-zero exit without failing the install. Check
  that `./scripts/install.sh --dry-run` reports the automatic wiring and that
  adding `--no-integrations` reports the opt-out.

- The README install section is what PyPI renders as the long description for
  this version, and that description is frozen per release. Update it before
  tagging; an edit after publication does not change the released page.

## Troubleshooting

- **The version already exists on the index.** The build job stops before any
  upload. Choose a new version; an index never accepts the same version twice.
  This is also why an interrupted upload is not repaired by re-tagging: publish
  the next patch version instead.
- **The upload failed partway through.** Keep the accepted files, investigate
  the transport or permission error, and publish a new version. Do not delete
  and re-upload files under the same name: PyPI blocks reuse of deleted
  filenames as well.
- **A broken release is live.** Use *Yank* on the PyPI release page. Yanking
  hides the version from new resolutions without deleting it or breaking a pin;
  publish a fixed version afterwards and never reuse the yanked number.
- **Trusted Publishing fails with a claim mismatch.** Compare the five fields in
  the table above with the publisher on the index and with the `environment:`
  names in `.github/workflows/release.yml`. Environment names are compared
  exactly, including case.
- **The package job fails on contents.** Run `scripts/verify_dist.py` in your checkout; it
  names the missing or unexpected file. A new runtime module or bundled asset
  must be added to `RUNTIME_MODULES` or `PACKAGE_DATA` in that script and to
  `[tool.setuptools.package-data]` in `pyproject.toml` in the same change.
- **Production refuses to start.** `publish-pypi` needs `verify-testpypi`; a
  failed or skipped TestPyPI job (including a ref that is neither `main` nor the
  release tag) leaves it unstarted. Re-run the dispatch from the release ref and
  fix the TestPyPI failure rather than editing the job graph.
- **`sha256sum -c` fails on a promotion candidate.** The downloaded artifact is
  not the one that was verified. Stop; do not upload. Re-check `artifact_run_id`
  and the tag it was built from; never upload bytes that failed the manifest.
- **TestPyPI already serves a different build of this version.** The run built
  again instead of promoting the rehearsal artifact. Re-dispatch with
  `artifact_run_id` from the run whose files TestPyPI serves; a rebuild cannot
  replace an existing version on the index. Publish a new version if the
  rehearsal itself was wrong.
- **The TestPyPI install cannot find the package.** Confirm the run reached
  `verify-testpypi` and that the version exists on TestPyPI; index propagation can
  lag the upload. Both verification jobs poll the JSON API and the real simple
  index for up to 20 minutes, logging each attempt with bounded backoff before
  failing.
- **A release was started with the wrong tag.** Nothing is uploaded until the
  build and smoke jobs pass; if a publish job already ran on TestPyPI, fix the
  problem and publish the next version to production. Tags that were never
  published can be deleted before they are used, but never move a tag that PyPI
  has already served.

## Release checklist

- [ ] Version bumped in `__init__.py` and `plugin.yaml`, with a matching
  `## <version>` heading in `CHANGELOG.md`.
- [ ] Pull request merged with every CI job green, including `package`.
- [ ] Tag pushed for the merged commit.
- [ ] TestPyPI rehearsal passed, including install-back verification.
- [ ] Installing `cryptography>=46` from PyPI and then
      `pip install --no-deps --index-url https://test.pypi.org/simple/
      sutra-agent==X.Y.Z` reports the expected version.
- [ ] Workflow artifact checksums verified before the TestPyPI upload, before
      production and against the hashes PyPI serves afterwards.
- [ ] Production run approved for the `pypi` environment, promoting the same
      `dist` artifact without a rebuild.
- [ ] PyPI page renders and the published version installs and runs.
- [ ] `npm view @goblin01/core@X.Y.Z version` reports the release version and a
      clean `npm install @goblin01/core@X.Y.Z` loads the native binding.
- [ ] Install instructions in the README updated if they changed.
