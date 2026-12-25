"""The npm package metadata and publish workflow stay in lockstep."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "rust" / "sutra-node" / "package.json"
WORKFLOW = ROOT / ".github" / "workflows" / "npm-publish.yml"
PREBUILD = ROOT / ".github" / "workflows" / "prebuild.yml"

TRIPLES = (
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
    "x86_64-apple-darwin",
    "aarch64-apple-darwin",
    "x86_64-pc-windows-msvc",
)


def test_package_metadata_describes_the_published_tarball() -> None:
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    assert package["name"] == "@goblin01/core"
    assert package["version"] == "0.1.5"
    assert package["main"] == "index.js"
    assert "prebuilds/**" in package["files"]
    assert "sutra_node.node" not in package["files"], (
        "a from-source root build must never be packed into the npm tarball")
    assert not package.get("optionalDependencies"), (
        "the five prebuilds ship in one package, not optional platform packages")
    assert "not published" not in package["description"]
    napi_triples = (
        package["napi"]["triples"].get("defaults", [])
        + package["napi"]["triples"].get("additional", [])
    )
    assert sorted(napi_triples) == sorted(TRIPLES)


def test_napi_matrix_metadata_is_consistent() -> None:
    pytest.importorskip("yaml")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "verify_napi_matrix.py")],
        cwd=str(ROOT), capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_publish_workflow_runs_on_release_or_manual_dispatch() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    triggers = text.split("\njobs:", 1)[0]
    assert "  release:\n    types: [published]" in triggers
    assert "  workflow_dispatch:" in triggers
    for forbidden in ("  push:", "  pull_request:", "  schedule:", "  workflow_run:"):
        assert forbidden not in triggers, (
            f"npm publish must not trigger on {forbidden.strip(': ')}")
    assert "permissions:\n  contents: read\n  actions: read" in text
    assert "secrets.NPM_TOKEN" in text
    assert "registry-url: \"https://registry.npmjs.org\"" in text
    assert "npm publish --access public" in text
    assert "cargo build" not in text, "publishing must not rebuild the binding"
    assert "scripts/build_node_binding" not in text


def test_publish_workflow_downloads_and_checks_every_prebuild() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "npm pack --dry-run --json" in text
    assert "prebuild-*" in text
    assert "gh run download" in text
    for triple in TRIPLES:
        assert triple in text, triple
    assert "sutra_node.node" in text
    assert "pkg.version = process.env.VERSION" in text
    assert "check_version.py" in text
    assert "verify_napi_matrix.py" in text


def test_publish_workflow_verifies_the_installed_package() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert 'npm install --no-audit --no-fund "@goblin01/core@${VERSION}"' in text
    assert 'require("@goblin01/core")' in text
    assert "within 10 minutes" in text
    assert 'npm view "@goblin01/core@${VERSION}"' in text


def test_publish_workflow_can_publish_from_a_ref_newer_than_the_tag() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    triggers, body = text.split("\njobs:", 1)
    assert "      source_ref:\n" in triggers
    assert "source_ref:" in triggers
    assert "ref: ${{ inputs.source_ref || github.event.release.tag_name || inputs.tag }}" in body
    assert 'git ls-remote --tags origin "refs/tags/$TAG" "refs/tags/$TAG^{}"' in body
    assert 'git merge-base --is-ancestor "$tag_sha" HEAD' in body
    assert 'echo "tag_sha=$tag_sha" >> "$GITHUB_OUTPUT"' in body
    assert 'if [ -n "$SOURCE_REF" ] && [ -z "$REQUESTED_RUN_ID" ]; then' in body
    assert "prebuild_run_id is required when source_ref is set" in body
    assert 'expected_sha="$TAG_SHA"' in body
    assert "Prebuilds must come from the tagged commit" in body
    assert "check_version.py \"$TAG\"" in body
    assert 'pkg.name !== "@goblin01/core"' in body


def test_plugin_loaders_look_for_the_published_package_name() -> None:
    for name in ("opencode_plugin.js", "openclaw_plugin.js", "dsh_host_index.js"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "@goblin01" in text, name
        assert '"@sutra"' not in text and "'@sutra'" not in text, name
        assert "node_modules" in text, name


def test_prebuild_workflow_stays_artifact_only() -> None:
    text = PREBUILD.read_text(encoding="utf-8")
    code = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "npm publish" not in code
    assert "NPM_TOKEN" not in code
