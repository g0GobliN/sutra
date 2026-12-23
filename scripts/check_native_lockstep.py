#!/usr/bin/env python3
"""Validate the single-distribution platform wheel configuration.

The native extensions are no longer separate `sutra-agent-native-*` projects:
all four compile into the one platform-specific `sutra-agent` wheel. This
check asserts that the packaging metadata, crate manifests and (when a build
directory is passed) the built wheel agree:

* ``pyproject.toml`` requires no separate native distribution, has no native
  extra, declares the four extension packages and their setuptools-rust
  extension modules, and records the single build backend;
* each extension crate declares an ``_native`` cdylib and a package initializer
  that imports it, with matching crate versions;
* ``setup.cfg`` selects the cp39 abi3 limited API;
* optionally a build directory's wheel is a platform-specific cp39-abi3
  ``sutra-agent`` wheel carrying all four compiled extension artifacts, with no
  separate native requirement in its metadata.

Usage:
    python scripts/check_native_lockstep.py
    python scripts/check_native_lockstep.py dist
"""

from __future__ import annotations

import configparser
import pathlib
import re
import sys
import tomllib
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
CRATES = {
    "core-rs": "core_rs",
    "engine-rs": "engine_rs",
    "language-rs": "language_rs",
    "parsers-rs": "parsers_rs",
}

failures: list[str] = []


def fail(reason: str) -> None:
    failures.append(reason)


def _dist_name(requirement: str) -> str | None:
    match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return match.group(1) if match else None


def main(argv: list[str] | None = None) -> int:
    root_pyproject = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    build_system = root_pyproject.get("build-system", {})
    requires = build_system.get("requires", [])
    if not any(req.startswith("setuptools-rust") for req in requires):
        fail("pyproject.toml: build-system must require setuptools-rust")
    if build_system.get("build-backend") != "backend":
        fail("pyproject.toml: build-backend must be the local backend shim")
    if "build_support" not in build_system.get("backend-path", []):
        fail("pyproject.toml: build backend-path must include build_support")
    if not (ROOT / "build_support" / "backend.py").is_file():
        fail("build_support/backend.py is missing")

    project = root_pyproject.get("project", {})
    optional = project.get("optional-dependencies", {})
    if "native" in optional:
        fail("pyproject.toml: must not declare a native optional extra")
    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list) or not dependencies:
        fail("pyproject.toml: [project] dependencies is missing or empty")
        dependencies = []
    for requirement in dependencies:
        name = _dist_name(requirement) or ""
        if name.startswith("sutra-agent-native"):
            fail(f"pyproject.toml: separate native distribution still required: {requirement}")
    if "cryptography>=46" not in dependencies:
        fail("pyproject.toml: missing cryptography>=46 runtime dependency")
    extras = [req for items in optional.values() for req in items]
    for requirement in [*dependencies, *extras]:
        if _dist_name(requirement or "").startswith("sutra-agent-native"):
            fail(f"pyproject.toml: unexpected separate native requirement {requirement!r}")

    tool = root_pyproject.get("tool", {})
    setuptools = tool.get("setuptools", {})
    packages = set(setuptools.get("packages", []))
    required_packages = {"sutra", *CRATES.values()}
    if packages != required_packages:
        fail(f"pyproject.toml: tool.setuptools.packages must be "
             f"{sorted(required_packages)}, saw {sorted(packages)}")
    package_dir = setuptools.get("package-dir", {})
    for crate, package in CRATES.items():
        expected_dir = f"rust/{crate}/python/{package}"
        if package_dir.get(package) != expected_dir:
            fail(f"pyproject.toml: package-dir[{package!r}] must be {expected_dir!r}")
        init = ROOT / expected_dir / "__init__.py"
        if not init.is_file():
            fail(f"missing Python package initializer {init.relative_to(ROOT)}")
        elif "from . import _native" not in init.read_text(encoding="utf-8"):
            fail(f"{init.relative_to(ROOT)} does not import _native")

    ext_modules = tool.get("setuptools-rust", {}).get("ext-modules", [])
    expected_targets = {f"{package}._native": f"rust/{crate}/Cargo.toml"
                        for crate, package in CRATES.items()}
    seen: dict[str, dict] = {}
    for entry in ext_modules:
        target = entry.get("target")
        if target in seen:
            fail(f"pyproject.toml: duplicate Rust extension target {target!r}")
        seen[target] = entry
    if set(seen) != set(expected_targets):
        fail(f"pyproject.toml: Rust extension targets differ: "
             f"missing {sorted(set(expected_targets) - set(seen))}, "
             f"unexpected {sorted(set(seen) - set(expected_targets))}")
    for target, manifest in sorted(expected_targets.items()):
        entry = seen.get(target)
        if entry is None:
            continue
        if entry.get("path") != manifest:
            fail(f"pyproject.toml: {target} path {entry.get('path')!r} != {manifest!r}")
        if entry.get("binding") != "PyO3":
            fail(f"pyproject.toml: {target} binding must be PyO3")
        features = set(entry.get("features", []))
        if not {"pyo3/extension-module", "pyo3/abi3-py39"} <= features:
            fail(f"pyproject.toml: {target} must enable pyo3 extension-module and abi3-py39")
        if str(entry.get("strip", "")).lower() not in ("all", "true"):
            fail(f"pyproject.toml: {target} should strip release symbols")
        if not (ROOT / manifest).is_file():
            fail(f"pyproject.toml: {target} manifest {manifest} is missing")

    config = configparser.ConfigParser()
    config_path = ROOT / "setup.cfg"
    if config_path.is_file():
        config.read_string(config_path.read_text(encoding="utf-8"))
        if config.get("bdist_wheel", "py_limited_api", fallback="") != "cp39":
            fail("setup.cfg: [bdist_wheel] py_limited_api must be cp39")
    else:
        fail("setup.cfg is missing; abi3 wheel tagging needs py_limited_api = cp39")

    crate_versions: dict[str, str] = {}
    for crate in CRATES:
        manifest = ROOT / "rust" / crate / "Cargo.toml"
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        package = data.get("package", {})
        version = package.get("version")
        crate_versions[crate] = version
        if version is None:
            fail(f"{manifest.relative_to(ROOT)}: no package version")
        lib = data.get("lib", {})
        if "cdylib" not in lib.get("crate-type", []):
            fail(f"{manifest.relative_to(ROOT)}: [lib] crate-type must include cdylib")
        print(f"{manifest.relative_to(ROOT)}: version {version}")
    versions = {v for v in crate_versions.values() if v is not None}
    if len(versions) > 1:
        fail(f"extension crate versions disagree: {dict(sorted(crate_versions.items()))}")
    if versions:
        print(f"extension crate version: {next(iter(versions))}")

    root_init = (ROOT / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)', root_init, re.MULTILINE)
    root_version = match.group(1) if match else None
    if root_version is None:
        fail("could not read sutra.__version__ from __init__.py")
    else:
        print(f"sutra-agent version: {root_version}")
        if versions and root_version != next(iter(versions)):
            print(
                f"note: internal extension crate version {next(iter(versions))!r} "
                f"differs from sutra-agent {root_version!r}; the crates are not "
                "separate distributions and ship inside this wheel only"
            )

    dist_dir = pathlib.Path(argv[0]) if argv else None
    if dist_dir is not None and dist_dir.is_dir():
        wheels = sorted(dist_dir.glob("sutra_agent-*.whl"))
        if not wheels:
            fail(f"{dist_dir}: no sutra-agent platform wheel found")
        for wheel in wheels:
            if wheel.name.endswith("-py3-none-any.whl"):
                fail(f"{wheel.name}: pure fallback wheel must not be built")
                continue
            if not re.match(r"^sutra_agent-([^-]+)-cp39-abi3-[^-]+\.whl$", wheel.name):
                fail(f"{wheel.name}: expected a cp39-abi3 platform wheel")
            with zipfile.ZipFile(wheel) as archive:
                names = archive.namelist()
                metas = [n for n in names if n.endswith(".dist-info/METADATA")]
                if len(metas) != 1:
                    fail(f"{wheel.name}: expected one dist-info METADATA")
                    continue
                metadata = archive.read(metas[0]).decode("utf-8", "replace")
                fields = {}
                for line in metadata.splitlines():
                    for key in ("Name", "Version"):
                        if line.startswith(f"{key}: "):
                            fields[key] = line[len(key) + 2:]
                if fields.get("Name") != "sutra-agent":
                    fail(f"{wheel.name}: METADATA Name {fields.get('Name')!r} != 'sutra-agent'")
                if root_version is not None and fields.get("Version") != root_version:
                    fail(f"{wheel.name}: METADATA Version {fields.get('Version')!r} "
                         f"!= {root_version!r}")
                for line in metadata.splitlines():
                    if line.startswith("Requires-Dist:") and "sutra-agent-native" in line:
                        fail(f"{wheel.name}: requires separate native distribution: {line}")
                artifacts = [n for n in names if "_native" in n
                             and n.endswith((".abi3.so", ".pyd"))]
                expected_artifacts = {
                    f"{package}/_native.abi3.so" for package in CRATES.values()
                } | {f"{package}/_native.pyd" for package in CRATES.values()}
                if len(artifacts) != len(CRATES):
                    fail(f"{wheel.name}: expected {len(CRATES)} bundled extension "
                         f"artifacts, found {sorted(artifacts)}")
                for package in CRATES.values():
                    found = [n for n in artifacts if n.startswith(package + "/")]
                    if len(found) != 1 or found[0] not in expected_artifacts:
                        fail(f"{wheel.name}: {package} must carry one _native.abi3.so "
                             f"or _native.pyd artifact, found {found}")
                # Filename version must match METADATA too.
                name_version = wheel.name.split("-", 2)[1]
                if fields.get("Version") != name_version:
                    fail(f"{wheel.name}: filename version {name_version!r} != "
                         f"METADATA {fields.get('Version')!r}")
                bad_native_dists = [n for n in names
                                    if n.startswith("sutra_agent_native_")]
                if bad_native_dists:
                    fail(f"{wheel.name}: unexpected separate native dist files "
                         f"{bad_native_dists[:4]}")
                print(f"{wheel.name}: sutra-agent {fields.get('Version')} agrees")

    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("OK: single sutra-agent platform wheel and its bundled extensions are in lockstep")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
