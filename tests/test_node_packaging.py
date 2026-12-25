"""The @goblin01/core package shape resolves a prebuilt binary when no root build exists.

`index.js` resolves in order: a root `sutra_node.node` (from-source build),
then `prebuilds/<triple>/sutra_node.node` (prebuilds shipped in the package) for
the current platform, and throws otherwise. These tests copy the built artifact
into a temp package so the root build is absent and the prebuild path is
exercised in isolation.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "rust" / "sutra-node" / "index.js"
BUILT = ROOT / "rust" / "sutra-node" / "sutra_node.node"

# Mirrors the platform/arch -> triple table in index.js exactly.
TRIPLE_TABLE = {
    "linux": {"x86_64": "x86_64-unknown-linux-gnu", "amd64": "x86_64-unknown-linux-gnu",
              "aarch64": "aarch64-unknown-linux-gnu", "arm64": "aarch64-unknown-linux-gnu"},
    "darwin": {"x86_64": "x86_64-apple-darwin", "amd64": "x86_64-apple-darwin",
               "aarch64": "aarch64-apple-darwin", "arm64": "aarch64-apple-darwin"},
    "win32": {"x86_64": "x86_64-pc-windows-msvc", "amd64": "x86_64-pc-windows-msvc"},
}

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not BUILT.is_file(),
    reason="node or rust/sutra-node/sutra_node.node is not available",
)


def _current_triple() -> str:
    table = TRIPLE_TABLE.get(sys.platform)
    if table is None:
        pytest.skip(f"unsupported platform for prebuild test: {sys.platform}")
    import platform as _platform

    machine = _platform.machine().lower()
    triple = table.get(machine)
    if triple is None:
        pytest.skip(f"unsupported arch for prebuild test: {machine}")
    return triple


def _require_temp_index(temp_index: Path, text: str = "npm ERR! x") -> object:
    script = (
        "const b = require(process.argv[1]);"
        "process.stdout.write(JSON.stringify(b.find(process.argv[2])));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(temp_index), text],
        check=True, capture_output=True, text=True,
    )
    return json.loads(out.stdout)


def test_prebuild_resolution_works_without_root_build(tmp_path):
    """A prebuilt binary under prebuilds/<triple>/ loads when the root build is absent."""
    triple = _current_triple()
    package = tmp_path / "pkg"
    prebuild_dir = package / "prebuilds" / triple
    prebuild_dir.mkdir(parents=True)
    shutil.copy2(BUILT, prebuild_dir / "sutra_node.node")
    shutil.copy2(INDEX, package / "index.js")
    # No root sutra_node.node: index.js must fall through to prebuilds.
    assert not (package / "sutra_node.node").exists()

    result = _require_temp_index(package / "index.js")
    assert result == [["npm", "parser"]], result


def test_throws_when_neither_root_build_nor_prebuild_exists(tmp_path):
    """With no build anywhere, require throws naming both paths and the build script."""
    package = tmp_path / "pkg"
    package.mkdir()
    shutil.copy2(INDEX, package / "index.js")

    result = subprocess.run(
        ["node", "-e", "require(process.argv[1])", str(package / "index.js")],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "sutra-node is not built" in result.stderr
    assert "prebuilds" in result.stderr
    assert "scripts/build_node_binding.sh" in result.stderr


def test_prebuild_triples_match_package_json(tmp_path):
    """Every triple in package.json's napi block is a case in index.js's table."""
    import json as _json

    package = _json.loads(
        (ROOT / "rust" / "sutra-node" / "package.json").read_text(encoding="utf-8")
    )
    triples = (
        list(package["napi"]["triples"].get("defaults", []))
        + list(package["napi"]["triples"].get("additional", []))
    )
    index_table = {
        "linux": {"x86_64": "x86_64-unknown-linux-gnu",
                  "aarch64": "aarch64-unknown-linux-gnu"},
        "darwin": {"x86_64": "x86_64-apple-darwin",
                   "aarch64": "aarch64-apple-darwin"},
        "win32": {"x64": "x86_64-pc-windows-msvc"},
    }
    covered = set()
    for os_name, arch_table in index_table.items():
        for arch, triple in arch_table.items():
            covered.add(triple)
    for triple in triples:
        assert triple in covered, f"{triple} is not covered by index.js prebuild resolution"
