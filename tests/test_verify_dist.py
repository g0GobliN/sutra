"""Tests for the single-distribution platform wheel and sdist checks.

Fixtures are tiny in-memory archives built in ``tmp_path``; no real wheels are
needed. Each fixture is structurally complete so that the single behavior under
test is what fails or passes.
"""

from __future__ import annotations

import pathlib
import tarfile
import zipfile

from scripts.verify_dist import (
    RUNTIME_MODULES,
    RUNTIME_SCRIPTS,
    PACKAGE_DATA,
    check_sdist,
    check_wheel,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE_PACKAGES = ("core_rs", "engine_rs", "language_rs", "parsers_rs")
PLATFORM = "manylinux_2_34_x86_64"


def _zip(wheel: pathlib.Path, entries: dict[str, str | bytes]) -> pathlib.Path:
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, content in entries.items():
            if isinstance(content, str):
                content = content.encode("utf-8")
            archive.writestr(name, content)
    return wheel


def _metadata(name: str = "sutra-agent", version: str = "0.6.3",
              extra: str = "") -> str:
    return (
        "Metadata-Version: 2.1\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        "Requires-Python: >=3.11\n"
        "License-Expression: Apache-2.0\n"
        "Description-Content-Type: text/markdown\n"
        "Requires-Dist: cryptography>=46\n"
        + extra
    )


def _wheel_meta(platform: str = PLATFORM, purelib: bool = False,
                tag_override: str | None = None) -> str:
    tag = tag_override or f"cp39-abi3-{platform}"
    return (
        "Wheel-Version: 1.0\n"
        "Generator: setuptools\n"
        f"Root-Is-Purelib: {'true' if purelib else 'false'}\n"
        f"Tag: {tag}\n"
    )


def build_platform_wheel(
    tmp_path: pathlib.Path,
    dist_version: str = "0.6.3",
    init_version: str | None = None,
    *,
    filename: str | None = None,
    artifact: str = "_native.abi3.so",
    drop_artifact: str | None = None,
    metadata_extra: str = "",
    wheel_meta: str | None = None,
    include_entry_points: bool = True,
) -> pathlib.Path:
    """A structurally valid single sutra-agent platform wheel."""
    if init_version is None:
        init_version = dist_version
    distinfo = f"sutra_agent-{dist_version}.dist-info"
    wheel = tmp_path / (
        filename or f"sutra_agent-{dist_version}-cp39-abi3-{PLATFORM}.whl"
    )
    entries: dict[str, str | bytes] = {}
    entries["sutra/__init__.py"] = f'__version__ = "{init_version}"\n'
    for module in sorted(RUNTIME_MODULES - {"__init__"}):
        entries[f"sutra/{module}.py"] = ""
    for script in sorted(RUNTIME_SCRIPTS):
        entries[f"sutra/scripts/{script}"] = ""
    for data in sorted(PACKAGE_DATA):
        entries[f"sutra/{data}"] = ""
    for package in NATIVE_PACKAGES:
        entries[f"{package}/__init__.py"] = "from . import _native\n"
        if package != drop_artifact:
            entries[f"{package}/{artifact}"] = b"\x00\x01fake-artifact"
    entries[f"{distinfo}/METADATA"] = _metadata("sutra-agent", dist_version, metadata_extra)
    entries[f"{distinfo}/WHEEL"] = wheel_meta or _wheel_meta()
    entries[f"{distinfo}/RECORD"] = ""
    if include_entry_points:
        entries[f"{distinfo}/entry_points.txt"] = (
            "sutra = sutra.cli:main\n"
            "sutra-mcp = sutra.mcp:main\n"
            "sutra-hook = sutra.hook:main\n"
            "sutra-tui = sutra.tui:main\n"
        )
    return _zip(wheel, entries)


def run(wheel: pathlib.Path) -> list[str]:
    problems: list[str] = []
    check_wheel(wheel, problems)
    return problems


def test_platform_wheel_validates(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(tmp_path)
    assert not run(wheel)


def test_windows_pyd_artifact_validates(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(
        tmp_path, artifact="_native.pyd",
        filename="sutra_agent-0.6.3-cp39-abi3-win_amd64.whl",
        wheel_meta=_wheel_meta("win_amd64"),
    )
    assert not run(wheel)


def test_old_pure_fallback_wheel_is_rejected(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(
        tmp_path,
        filename="sutra_agent-0.6.3-py3-none-any.whl",
        drop_artifact="core_rs",
        wheel_meta=_wheel_meta("any", purelib=True, tag_override="py3-none-any"),
    )
    problems = run(wheel)
    assert any("platform-specific" in problem or "not allowed" in problem
               for problem in problems), problems


def test_missing_one_bundled_extension_artifact_fails(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(tmp_path, drop_artifact="parsers_rs")
    problems = run(wheel)
    assert any("parsers_rs" in problem and "exactly one" in problem
               for problem in problems), problems


def test_unexpected_runtime_dependency_fails(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(
        tmp_path, metadata_extra="Requires-Dist: requests>=2\n")
    problems = run(wheel)
    assert any("unexpected runtime requirement" in problem for problem in problems), problems


def test_separate_native_distribution_requirement_fails(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(
        tmp_path, metadata_extra="Requires-Dist: sutra-agent-native-core>=0.1.0\n")
    problems = run(wheel)
    assert any("separate native distribution" in problem for problem in problems), problems


def test_native_extra_is_rejected(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(
        tmp_path, metadata_extra='Provides-Extra: native\n')
    problems = run(wheel)
    assert any("native extra" in problem for problem in problems), problems


def test_missing_cryptography_requirement_fails(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    distinfo = "sutra_agent-0.6.3.dist-info"
    entries[f"{distinfo}/METADATA"] = _metadata().replace(
        "Requires-Dist: cryptography>=46\n", "").encode()
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    problems = run(wheel)
    assert any("lacks runtime requirement" in problem for problem in problems), problems


def test_distinfo_version_must_agree_with_packaged_version(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(tmp_path, "0.6.3", "0.6.2")
    problems = run(wheel)
    assert any("disagrees with packaged __version__" in problem
               for problem in problems), problems


def test_missing_packaged_version_fails(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["sutra/__init__.py"] = b"# no __version__ here\n"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    problems = run(wheel)
    assert any("could not read __version__" in problem for problem in problems), problems


def test_purelib_wheel_metadata_is_rejected(tmp_path: pathlib.Path) -> None:
    wheel = build_platform_wheel(
        tmp_path,
        wheel_meta=_wheel_meta(purelib=True),
    )
    problems = run(wheel)
    assert any("Root-Is-Purelib: false" in problem for problem in problems), problems


def test_old_separate_native_distribution_wheel_is_rejected(tmp_path: pathlib.Path) -> None:
    distinfo = "sutra_agent_native_core-0.1.0.dist-info"
    wheel = tmp_path / "sutra_agent_native_core-0.1.0-cp39-abi3-linux_x86_64.whl"
    _zip(wheel, {
        "core_rs/__init__.py": "",
        "core_rs/_native.abi3.so": b"x",
        f"{distinfo}/METADATA": _metadata("sutra-agent-native-core", "0.1.0"),
        f"{distinfo}/WHEEL": _wheel_meta("linux_x86_64"),
        f"{distinfo}/RECORD": "",
    })
    problems = run(wheel)
    assert any("unexpected distribution" in problem for problem in problems), problems


def _sdist(tmp_path: pathlib.Path, version: str = "0.6.3", *,
           drop: str | None = None, extra: dict[str, bytes] | None = None) -> pathlib.Path:
    root = f"sutra_agent-{version}"
    paths: dict[str, bytes] = {
        "pyproject.toml": b"[project]\nname='sutra-agent'\n",
        "setup.cfg": b"[bdist_wheel]\npy_limited_api = cp39\n",
        "MANIFEST.in": b"",
        "README.md": b"readme",
        "LICENSE": b"license",
        "NOTICE": b"notice",
        "plugin.yaml": b"",
        "build_support/backend.py": b"",
        "rust/Cargo.toml": b"[workspace]\n",
        "rust/Cargo.lock": b"version = 3\n",
    }
    for module in RUNTIME_MODULES:
        paths[f"{module}.py"] = b""
    for data in PACKAGE_DATA:
        paths[data] = b""
    for script in RUNTIME_SCRIPTS | {"check_version.py"}:
        paths[f"scripts/{script}"] = b""
    for crate, package in zip(
            ("core-rs", "engine-rs", "language-rs", "parsers-rs"), NATIVE_PACKAGES):
        for name in ("Cargo.toml", "Cargo.lock", "build.rs", "src/lib.rs"):
            paths[f"rust/{crate}/{name}"] = b""
        paths[f"rust/{crate}/python/{package}/__init__.py"] = b""
    for crate in ("sutra-core", "sutra-store"):
        paths[f"rust/{crate}/Cargo.toml"] = b""
        paths[f"rust/{crate}/src/lib.rs"] = b""
    if drop:
        paths.pop(drop, None)
    if extra:
        paths.update(extra)
    archive_path = tmp_path / f"sutra_agent-{version}.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        for relative, content in paths.items():
            import io
            info = tarfile.TarInfo(f"{root}/{relative}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return archive_path


def test_sdist_with_rust_sources_validates(tmp_path: pathlib.Path) -> None:
    problems: list[str] = []
    version = check_sdist(_sdist(tmp_path), None, problems)
    assert version == "0.6.3"
    assert not problems, problems


def test_sdist_missing_rust_source_or_compiled_cache_fails(tmp_path: pathlib.Path) -> None:
    problems: list[str] = []
    check_sdist(_sdist(tmp_path, drop="rust/core-rs/src/lib.rs"), None, problems)
    assert any("rust/core-rs/src/lib.rs" in problem for problem in problems), problems

    problems = []
    check_sdist(
        _sdist(tmp_path, extra={"core_rs/_native.abi3.so": b"x"}),
        None, problems,
    )
    assert any("compiled or cache" in problem for problem in problems), problems

    problems = []
    check_sdist(
        _sdist(tmp_path, version="0.6.3",
               extra={"pyproject.toml": b"Requires-Dist: sutra-agent-native-core"}),
        None, problems,
    )
    assert any("separate native distributions" in problem for problem in problems), problems
