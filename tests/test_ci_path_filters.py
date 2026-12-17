"""Path classification and documentation checks behind path-aware CI gating."""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(name: str, script: str) -> object:
    path = ROOT / "scripts" / script
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


DOCS_ONLY_PATHS = [
    "docs/guide.md",
    "docs/adr/0001-decision.md",
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "GLOSSARY.md",
    "LICENSE",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/CODEOWNERS",
]

CODE_PATHS = [
    "core.py",
    "scripts/classify_changes.py",
    "tests/test_ci_workflow.py",
    "bench/run_benchmarks.py",
    "eval/run_harness.py",
    "rust/core-rs/src/lib.rs",
    "opencode_plugin.js",
    ".github/workflows/ci.yml",
    ".github/dependabot.yml",
    "public/logo/sutra-logo.png",
    "unknown/file.bin",
]


@pytest.mark.parametrize("path", DOCS_ONLY_PATHS)
def test_documentation_only_paths_do_not_trigger_heavy_jobs(path: str) -> None:
    classifier = _load("classify_changes", "classify_changes.py")
    assert classifier.is_docs_only(path)
    assert classifier.classify([path]) == {"code": False, "deps": False}


@pytest.mark.parametrize("path", CODE_PATHS)
def test_code_workflow_and_config_paths_trigger_full_ci(path: str) -> None:
    classifier = _load("classify_changes", "classify_changes.py")
    assert not classifier.is_docs_only(path)
    assert classifier.classify([path])["code"] is True


@pytest.mark.parametrize("path", [
    "pyproject.toml",
    "uv.lock",
    "requirements.txt",
    "requirements-dev.txt",
    "rust/Cargo.toml",
    "rust/Cargo.lock",
    "rust/sutra-node/package.json",
    "package-lock.json",
])
def test_dependency_manifests_and_locks_request_dependency_review(path: str) -> None:
    classifier = _load("classify_changes", "classify_changes.py")
    result = classifier.classify([path])
    assert result["deps"] is True
    assert result["code"] is True


def test_mixed_changes_run_code_and_dependency_review() -> None:
    classifier = _load("classify_changes", "classify_changes.py")
    assert classifier.classify(["docs/README.md", "pyproject.toml"]) == {
        "code": True,
        "deps": True,
    }
    assert classifier.classify(["docs/README.md", "core.py"]) == {
        "code": True,
        "deps": False,
    }


def test_empty_and_non_pull_request_runs_are_fail_safe(tmp_path: pathlib.Path) -> None:
    classifier = _load("classify_changes", "classify_changes.py")
    assert classifier.classify([])["code"] is True
    output = tmp_path / "github-output.txt"
    assert classifier.main(["--event", "push", "--github-output", str(output)]) == 0
    assert output.read_text(encoding="utf-8").splitlines() == [
        "code=true",
        "deps=true",
    ]
    missing = tmp_path / "missing-sha.txt"
    assert classifier.main([
        "--event", "pull_request", "--base", "", "--head", "",
        "--github-output", str(missing),
    ]) == 0
    assert "code=true" in missing.read_text(encoding="utf-8")
    assert "deps=true" in missing.read_text(encoding="utf-8")


def test_markdown_checker_accepts_relative_and_external_links(tmp_path: pathlib.Path) -> None:
    checker = _load("check_markdown_links", "check_markdown_links.py")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text(
        "[README](../README.md)\n"
        "[external](https://example.com)\n"
        "[site root](/docs/guide/)\n"
        "[anchor](#section)\n"
        "[wrapped\n"
        "text](../README.md)\n"
        "```\n[ignored](missing.md)\n```\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("# Readme\n", encoding="utf-8")
    assert checker.main([str(tmp_path)]) == 0


def test_markdown_checker_rejects_a_missing_relative_target(
        tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    checker = _load("check_markdown_links", "check_markdown_links.py")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text(
        "[missing](does-not-exist.md)\n",
        encoding="utf-8",
    )
    assert checker.main([str(tmp_path)]) == 1
    assert "broken relative link 'does-not-exist.md'" in capsys.readouterr().err
