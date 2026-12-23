"""Packaging metadata for the single platform-specific sutra-agent wheel."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CRATES = ("core-rs", "engine-rs", "language-rs", "parsers-rs")
EXTENSION_PACKAGES = ("core_rs", "engine_rs", "language_rs", "parsers_rs")


def test_platform_wheel_configuration_is_in_lockstep() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_native_lockstep.py")],
        cwd=str(ROOT), capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_single_distribution_declares_no_separate_native_packages() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["name"] == "sutra-agent"
    assert project["dependencies"] == ["cryptography>=46"]
    assert "native" not in project.get("optional-dependencies", {})
    for items in project.get("optional-dependencies", {}).values():
        for requirement in items:
            assert not requirement.startswith("sutra-agent-native-"), requirement

    build = pyproject["build-system"]
    assert any(req.startswith("setuptools-rust") for req in build["requires"])
    assert build["build-backend"] == "backend"
    assert "build_support" in build["backend-path"]
    assert (ROOT / "build_support" / "backend.py").is_file()
    backend = (ROOT / "build_support" / "backend.py").read_text(encoding="utf-8")
    assert "Rust toolchain (cargo)" in backend
    assert "build_wheel" in backend and "build_editable" in backend
    assert "build_sdist" not in backend or "sdist" in backend

    tool = pyproject["tool"]
    packages = tool["setuptools"]["packages"]
    assert packages == ["sutra", *EXTENSION_PACKAGES]
    package_dir = tool["setuptools"]["package-dir"]
    for crate, package in zip(CRATES, EXTENSION_PACKAGES):
        assert package_dir[package] == f"rust/{crate}/python/{package}"
        assert not (ROOT / "rust" / crate / "pyproject.toml").exists(), (
            f"stale separate native package metadata for {crate}")

    ext_modules = tool["setuptools-rust"]["ext-modules"]
    assert len(ext_modules) == 4
    assert {entry["target"] for entry in ext_modules} == {
        f"{package}._native" for package in EXTENSION_PACKAGES
    }
    for entry in ext_modules:
        assert entry["binding"] == "PyO3"
        assert "pyo3/extension-module" in entry["features"]
        assert "pyo3/abi3-py39" in entry["features"]
        assert entry["strip"].lower() == "all"


def test_wheelhouse_script_builds_and_validates_the_platform_wheel() -> None:
    script = (ROOT / "scripts" / "build_native_wheels.sh").read_text(encoding="utf-8")
    assert "-m build --sdist" in script
    assert "-m build --wheel" in script
    assert "check_native_lockstep.py" in script
    assert "verify_dist.py" in script
    assert "manylinux_2_34_x86_64" in script
    assert "manylinux_2_34_aarch64" in script
    assert "SUTRA_BUILD_SDIST" in script
    assert "maturin" not in script


def test_draft_native_workflow_is_manual_and_builds_platform_wheels() -> None:
    yaml = pytest.importorskip("yaml")
    path = ROOT / ".github" / "workflows" / "native-wheelhouse.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    triggers = data.get("on", data.get(True))
    assert isinstance(triggers, dict) and list(triggers) == ["workflow_dispatch"]
    text = path.read_text(encoding="utf-8")
    assert "twine" not in text and "npm publish" not in text
    assert "id-token" not in text
    jobs = data["jobs"]
    platform_jobs = jobs["platform-wheels"]["strategy"]["matrix"]["include"]
    targets = {entry["target"] for entry in platform_jobs}
    assert targets == {
        "x86_64-unknown-linux-gnu",
        "aarch64-unknown-linux-gnu",
        "x86_64-apple-darwin",
        "aarch64-apple-darwin",
        "x86_64-pc-windows-msvc",
    }
    # The wheel is cp39-abi3; the smoke matrix exercises the supported
    # Python minors against the same built wheel.
    smoke = jobs["wheel-smoke"]["strategy"]["matrix"]
    python_versions = {entry["python"] for entry in smoke["include"]}
    assert python_versions == {"3.11", "3.12", "3.13", "3.14"}
    assert "scripts/build_native_wheels.sh" in text
