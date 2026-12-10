"""Tests for the pure-vs-native wheel checks in scripts/verify_dist.py.

Fixtures are tiny in-memory zips built in ``tmp_path``; no real wheels are
needed. Each fixture is structurally complete so that the single behavior under
test is what fails or passes.
"""

from __future__ import annotations

import pathlib
import zipfile

from scripts.verify_dist import (
    RUNTIME_MODULES,
    RUNTIME_SCRIPTS,
    PACKAGE_DATA,
    check_wheel,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _zip(wheel: pathlib.Path, entries: dict[str, str | bytes]) -> pathlib.Path:
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, content in entries.items():
            if isinstance(content, str):
                content = content.encode("utf-8")
            archive.writestr(name, content)
    return wheel


def _metadata(name: str, version: str) -> str:
    return (
        "Metadata-Version: 2.1\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        "Requires-Python: >=3.11\n"
        "License-Expression: MIT\n"
        "Description-Content-Type: text/markdown\n"
    )


def build_pure_wheel(
    tmp_path: pathlib.Path, dist_version: str, init_version: str
) -> pathlib.Path:
    """A structurally valid pure sutra-agent wheel.

    dist-info Version is ``dist_version``; packaged ``sutra/__init__.py``
    declares ``init_version``. They disagree on purpose when the caller asks.
    """
    distinfo = f"sutra_agent-{dist_version}.dist-info"
    wheel = tmp_path / f"sutra_agent-{dist_version}-py3-none-any.whl"
    entries: dict[str, str | bytes] = {}
    entries["sutra/__init__.py"] = f'__version__ = "{init_version}"\n'
    for module in sorted(RUNTIME_MODULES - {"__init__"}):
        entries[f"sutra/{module}.py"] = ""
    for script in sorted(RUNTIME_SCRIPTS):
        entries[f"sutra/scripts/{script}"] = ""
    for data in sorted(PACKAGE_DATA):
        entries[f"sutra/{data}"] = ""
    entries[f"{distinfo}/METADATA"] = _metadata("sutra-agent", dist_version)
    entries[f"{distinfo}/WHEEL"] = "Wheel-Version: 1.0\n"
    entries[f"{distinfo}/RECORD"] = ""
    entries[f"{distinfo}/entry_points.txt"] = (
        "sutra = sutra.cli:main\n"
        "sutra-mcp = sutra.mcp:main\n"
        "sutra-hook = sutra.hook:main\n"
    )
    return _zip(wheel, entries)


def build_native_wheel(
    tmp_path: pathlib.Path,
    artifact: str = "_native.abi3.so",
    version: str = "0.1.0",
    crate: str = "core",
) -> pathlib.Path:
    """A structurally valid native sutra-agent-native-* wheel."""
    package_dir = f"{crate.replace('-', '_')}_rs"
    distinfo = f"sutra_agent_native_{crate}-{version}.dist-info"
    wheel = tmp_path / f"sutra_agent_native_{crate}-{version}-py3-none-any.whl"
    entries: dict[str, str | bytes] = {
        f"{package_dir}/__init__.py": "",
        f"{package_dir}/{artifact}": b"\x00\x01fake-artifact",
        f"{distinfo}/METADATA": _metadata(f"sutra-agent-native-{crate}", version),
        f"{distinfo}/WHEEL": "Wheel-Version: 1.0\n",
        f"{distinfo}/RECORD": "",
    }
    return _zip(wheel, entries)


def run(wheel: pathlib.Path) -> list[str]:
    problems: list[str] = []
    check_wheel(wheel, problems)
    return problems


def test_pure_wheel_distinfo_version_must_agree_with_packaged(tmp_path: pathlib.Path) -> None:
    """A pure wheel whose dist-info disagrees with sutra.__version__ fails."""
    wheel = build_pure_wheel(tmp_path, "0.6.3", "0.6.2")
    problems = run(wheel)
    assert problems, "expected a version-disagreement failure"
    assert any(
        "disagrees with packaged __version__" in problem for problem in problems
    ), problems


def test_pure_wheel_pep440_prerelease_parses(tmp_path: pathlib.Path) -> None:
    """A dist-info Version of 0.6.3rc1 parses and a matching wheel passes."""
    wheel = build_pure_wheel(tmp_path, "0.6.3rc1", "0.6.3rc1")
    problems = run(wheel)
    assert not problems, problems


def test_native_wheel_pyd_artifact_validates(tmp_path: pathlib.Path) -> None:
    """A native wheel shipping _native.pyd (Windows) validates."""
    wheel = build_native_wheel(tmp_path, artifact="_native.pyd")
    problems = run(wheel)
    assert not problems, problems


def test_native_wheel_abi3_artifact_validates(tmp_path: pathlib.Path) -> None:
    """A native wheel shipping _native.abi3.so (POSIX) still validates."""
    wheel = build_native_wheel(tmp_path, artifact="_native.abi3.so")
    problems = run(wheel)
    assert not problems, problems
