"""Local packaging metadata for the required native wheelhouse."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CRATES = ("core-rs", "engine-rs", "language-rs", "parsers-rs")
NATIVE_NAMES = {
    f"sutra-agent-native-{crate.removesuffix('-rs')}" for crate in CRATES
}


def test_native_requirements_and_crate_versions_are_in_lockstep() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_native_lockstep.py")],
        cwd=str(ROOT), capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_native_dependencies_list_every_native_distribution() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    dependencies = project["dependencies"]
    assert "native" not in project.get("optional-dependencies", {})
    for name in NATIVE_NAMES:
        assert any(req.startswith(name + ">=") for req in dependencies), (
            name, dependencies)
    for crate in CRATES:
        manifest = tomllib.loads(
            (ROOT / "rust" / crate / "pyproject.toml").read_text(encoding="utf-8")
        )
        assert manifest["project"]["name"] in NATIVE_NAMES


def test_wheelhouse_script_covers_validation() -> None:
    script = (ROOT / "scripts" / "build_native_wheels.sh").read_text(encoding="utf-8")
    for crate in CRATES:
        assert crate in script
    assert "check_native_lockstep.py" in script
    assert "verify_dist.py" in script



def test_draft_native_workflow_is_manual_and_not_publishing() -> None:
    yaml = pytest.importorskip("yaml")
    path = ROOT / ".github" / "workflows" / "native-wheelhouse.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    triggers = data.get("on", data.get(True))
    assert isinstance(triggers, dict) and list(triggers) == ["workflow_dispatch"]
    text = path.read_text(encoding="utf-8")
    assert "twine" not in text and "npm publish" not in text
    assert "id-token" not in text
    jobs = data["jobs"]
    targets = {
        entry["target"]
        for entry in jobs["python-wheels"]["strategy"]["matrix"]["include"]
    }
    assert targets == {
        "x86_64-unknown-linux-gnu",
        "aarch64-unknown-linux-gnu",
        "x86_64-apple-darwin",
        "aarch64-apple-darwin",
        "x86_64-pc-windows-msvc",
    }
    node_triples = {
        entry["triple"]
        for entry in jobs["node-prebuilds"]["strategy"]["matrix"]["include"]
    }
    assert node_triples == targets
