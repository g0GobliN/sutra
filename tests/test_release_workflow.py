"""Production must promote the one verified build, and must never skip the rehearsal.

`.github/workflows/release.yml` is the only path a release can be published
through, so these tests read it as text and assert the job graph: production
needs the TestPyPI verification, which needs the TestPyPI publication, which
needs the single build. Production downloads that artifact, re-verifies its
SHA-256 manifest and contains no checkout or build step of its own.

The file is parsed with a small job-block reader rather than PyYAML: the suite
runs under pytest alone, so a YAML
parser must not become a test dependency. The reader asserts that it found the
expected jobs, so a reformat that defeats it fails loudly instead of passing.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
RELEASE_DOC = ROOT / "docs" / "development" / "release.md"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _job_blocks() -> dict[str, str]:
    """Return every `jobs:` entry as its raw block text."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.rstrip() == "jobs:")
    except StopIteration:
        raise AssertionError("release.yml has no top-level jobs: mapping") from None
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            if current is not None:
                blocks[current].append(line)
            continue
        if _indent(line) == 0:
            break
        if _indent(line) == 2 and line.rstrip().endswith(":"):
            current = line.strip()[:-1]
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: "\n".join(body) for name, body in blocks.items()}


def _needs(block: str) -> set[str]:
    """Read a job's `needs:` value in its scalar, inline-list or block-list form."""
    lines = block.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^ {4}needs:\s*(.*)$", line)
        if not match:
            continue
        inline = match.group(1).strip()
        if inline.startswith("["):
            return {item.strip().strip("'\"")
                    for item in inline.strip("[]").split(",") if item.strip()}
        if inline:
            return {inline.strip("'\"")}
        values = set()
        for follow in lines[index + 1:]:
            if not follow.strip():
                continue
            item = re.match(r"^ {6}-\s+(.+)$", follow)
            if not item:
                break
            values.add(item.group(1).strip().strip("'\""))
        return values
    return set()


def _step_block(job: str, name: str) -> str:
    """Return the raw block of one named step inside a job."""
    marker = f"      - name: {name}\n"
    start = job.index(marker) + len(marker)
    end = job.find("\n      - ", start)
    return job[start:] if end == -1 else job[start:end]


def test_the_release_jobs_are_present():
    jobs = _job_blocks()
    assert {"build", "bundle", "smoke", "publish-testpypi", "verify-testpypi",
            "publish-pypi", "verify-pypi"} <= set(jobs)


def test_the_workflow_builds_platform_wheels_in_the_matrix():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "python -m build" not in text, (
        "platform wheels must come from the single-wheel build script")
    build = _job_blocks()["build"]
    assert "bash scripts/build_native_wheels.sh native-dist python" in build
    assert "SUTRA_BUILD_SDIST: ${{ matrix.sdist }}" in build
    assert "maturin" not in build
    matrix = text.split("  build:\n", 1)[1].split("\n  bundle:\n", 1)[0]
    for target in ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
                   "x86_64-apple-darwin", "aarch64-apple-darwin",
                   "x86_64-pc-windows-msvc"):
        assert target in matrix, target
    assert "native-dist-${{ matrix.label }}" in build


def test_production_needs_the_testpypi_verification():
    production = _job_blocks()["publish-pypi"]
    needs = _needs(production)
    assert "verify-testpypi" in needs, (
        "publish-pypi must depend on verify-testpypi; depending only on build "
        "or smoke lets a production dispatch skip the TestPyPI rehearsal")
    assert "bundle" in needs


def test_the_rehearsal_is_not_conditional_on_the_target():
    jobs = _job_blocks()
    for name in ("publish-testpypi", "verify-testpypi"):
        conditions = "\n".join(line for line in jobs[name].splitlines()
                               if re.match(r"^ {4}if:", line))
        assert "inputs.target" not in conditions, (
            f"{name} must run for a production dispatch too; conditioning it on "
            f"the target is the release bypass this workflow had")
    assert {"bundle", "smoke"} <= _needs(jobs["publish-testpypi"])
    assert {"bundle", "publish-testpypi"} <= _needs(jobs["verify-testpypi"])
    assert _needs(jobs["smoke"]) == {"bundle"}


def test_the_testpypi_verification_checks_the_served_files():
    verify = _job_blocks()["verify-testpypi"]
    assert "test.pypi.org/simple/" in verify, "the package must be installed from TestPyPI"
    assert "sutra-agent==${VERSION}" in verify
    assert "SHA256SUMS" in verify, "the served files must be compared with the build"
    assert "digests" in verify and "sha256" in verify
    assert "sutra --version" in verify


def test_production_promotes_and_never_rebuilds():
    production = _job_blocks()["publish-pypi"]
    assert "actions/checkout" not in production, "production must not check out the tree"
    assert "build_native_wheels" not in production
    assert "python -m build" not in production
    assert "actions/download-artifact@" in production
    assert "SHA256SUMS" in production
    checked = production.index("sha256sum -c SHA256SUMS")
    published = production.index("gh-action-pypi-publish")
    assert checked < published, "the checksums must be verified before the upload"
    assert "packages-dir: dist/" in production


def test_production_uses_oidc_and_the_protected_environment():
    production = _job_blocks()["publish-pypi"]
    assert re.search(r"^ {4}environment:\n {6}name: pypi$", production, re.MULTILINE)
    assert "id-token: write" in production
    assert "attestations: true" in production
    assert "inputs.target == 'pypi'" in production


def test_promotion_jobs_ignore_the_skipped_build_ancestor():
    """Promoting a rehearsal artifact skips build; implicit success() would skip
    every downstream job because the skipped build is in the needs chain."""
    jobs = _job_blocks()
    requirements = {
        "smoke": [],
        "publish-testpypi": ["needs.smoke.result == 'success'"],
        "verify-testpypi": ["needs.publish-testpypi.result == 'success'"],
        "publish-pypi": ["needs.verify-testpypi.result == 'success'",
                         "inputs.target == 'pypi'"],
        "verify-pypi": ["needs.publish-pypi.result == 'success'"],
    }
    for name, extra in requirements.items():
        conditions = [line for line in jobs[name].splitlines()
                      if re.match(r"^ {4}if:", line)]
        assert len(conditions) == 1, f"{name} needs an explicit status condition"
        condition = conditions[0]
        assert "!cancelled()" in condition, f"{name} must not use implicit success()"
        assert "needs.bundle.result == 'success'" in condition, (
            f"{name} must ignore the skipped build ancestor when promoting")
        for text in extra:
            assert text in condition, f"{name} must check {text}"


def test_a_rehearsal_artifact_can_be_promoted_without_rebuilding():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "artifact_run_id:" in text, (
        "production must be able to reuse the exact artifact a separate "
        "TestPyPI rehearsal verified; a rebuild can differ byte for byte")
    jobs = _job_blocks()
    assert "if: inputs.artifact_run_id == ''" in jobs["build"]
    bundle = jobs["bundle"]
    assert "inputs.artifact_run_id != ''" in bundle
    assert "gh run download" in bundle
    assert "--name dist" in bundle
    assert "sha256sum -c SHA256SUMS" in bundle
    assert "head_sha" in bundle and "head_branch" in bundle, (
        "a reused artifact must come from a run for this tag's commit")
    assert "pattern: native-dist-*" in bundle
    assert "merge-multiple: true" in bundle


def test_bundle_uploads_one_checksummed_dist_artifact():
    bundle = _job_blocks()["bundle"]
    assert bundle.count("upload-artifact") == 1
    assert "SHA256SUMS" in bundle
    assert "sha256sum dist/*.whl dist/*.tar.gz > SHA256SUMS" in bundle
    assert "sha256sum -c SHA256SUMS" in bundle
    assert "if-no-files-found: error" in bundle
    assert "overwrite: false" in bundle
    # The manifest identifies the bytes; it must not land inside the directory
    # that the publish action uploads.
    assert "dist/SHA256SUMS" not in bundle


def test_the_pypi_verification_checks_served_files_and_retries():
    verify = _job_blocks()["verify-pypi"]
    assert "actions/download-artifact@" in verify
    assert "sha256sum -c SHA256SUMS" in verify
    assert "https://pypi.org/simple/" in verify
    assert "sutra-agent==${VERSION}" in verify
    assert "SHA256SUMS" in verify
    assert "digests" in verify and "sha256" in verify


def test_the_smoke_sdist_build_finds_rust_when_home_is_overridden():
    smoke = _job_blocks()["smoke"]
    steps = (
        "Install the Rust toolchain for the sdist build",
        "Install the sdist and exercise the console scripts",
        "Install the matching platform wheel without Rust",
    )
    for name in steps:
        block = _step_block(smoke, name)
        assert "HOME: ${{ runner.temp }}/home" in block, (
            f"{name} must use the shared isolated HOME")
    assert "RUSTUP_HOME:" not in smoke and "CARGO_HOME:" not in smoke, (
        "runner context is only available step-level, so toolchain paths "
        "must come from the shared step HOME")
    for name in steps[:2]:
        assert 'mkdir -p "$HOME"' in _step_block(smoke, name)
    assert "rustup default stable" in _step_block(smoke, steps[0])
    assert "pip install --quiet dist/*.tar.gz" in _step_block(smoke, steps[1])


def test_post_publish_index_polling_is_bounded_to_twenty_minutes_with_logs():
    for name in ("verify-testpypi", "verify-pypi"):
        verify = _job_blocks()[name]
        assert "deadline = time.monotonic() + 20 * 60" in verify, (
            f"{name} must bound the JSON wait to 20 minutes")
        assert "deadline=$((SECONDS + 1200))" in verify, (
            f"{name} must bound the simple-index install wait to 20 minutes")
        assert "retrying in" in verify, (
            f"{name} must log every retry with its remaining window")
        assert "within 20 minutes" in verify, (
            f"{name} must fail after the bounded window")
        assert 'data.get("info", {}).get("version")' in verify, (
            f"{name} must still require the served project version to match")


def test_the_release_document_describes_the_same_path():
    text = RELEASE_DOC.read_text(encoding="utf-8")
    assert "SHA256SUMS" in text
    assert "verify-testpypi" in text
    assert "20 minutes" in text
    assert "promotion" in text, "production must be documented as a promotion"
    assert "artifact_run_id" in text, (
        "the release guide must explain how to promote the rehearsal artifact")
    assert "The build and smoke jobs repeat" not in text, (
        "the documentation still claims production rebuilds the distribution")


def test_the_workflow_is_dispatch_only_and_holds_no_secret():
    text = WORKFLOW.read_text(encoding="utf-8")
    triggers = text.split("\njobs:", 1)[0]
    assert "workflow_dispatch:" in triggers
    for forbidden in ("  push:", "  pull_request:", "  schedule:", "  workflow_run:"):
        assert forbidden not in triggers, (
            f"release must not trigger on {forbidden.strip(': ')}")
    assert "secrets." not in text, (
        "publishing exchanges an OIDC identity for a token; no secret belongs "
        "in this workflow")


def test_the_tagged_commit_is_tested_before_anything_is_built():
    jobs = _job_blocks()
    test_job = jobs["test"]
    assert "ref: ${{ inputs.tag }}" in test_job, (
        "the tests must run on the commit the tag points at")
    assert "python -m pytest tests -q" in test_job
    assert _needs(jobs["build"]) == {"test"}, (
        "the build must wait for the tagged commit's suite")
    assert {"test", "build"} <= _needs(jobs["bundle"])
    assert "needs.test.result == 'success'" in jobs["bundle"]


def test_the_build_records_the_changelog_section_as_release_notes():
    build = _job_blocks()["build"]
    assert "scripts/check_version.py" in build
    assert "--notes" in build
    assert "GITHUB_STEP_SUMMARY" in build, (
        "the run summary is where the release notes are read from")
    assert "matrix.sdist == '1'" in build
