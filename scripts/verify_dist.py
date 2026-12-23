#!/usr/bin/env python3
"""Validate a built sdist and platform wheel before either is uploaded.

`twine check` proves the metadata renders. This proves the *contents*: the one
`sutra-agent` distribution carries its runtime modules, adapter scripts, plugin
data and all four compiled Rust extension packages in one platform-specific
wheel; the sdist carries the Rust workspace needed to build them; no
development artifact, cache, local path or separate native wheel requirement
came along; and, with ``--check-index``, the version is not already on PyPI.

Usage:
    python scripts/verify_dist.py dist
    python scripts/verify_dist.py dist --check-index
"""

from __future__ import annotations

import argparse
import configparser
import json
import pathlib
import re
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
NAME = "sutra-agent"
DIST_NAME = "sutra_agent"
IMPORT_NAME = "sutra"
NATIVE_PACKAGES = ("core_rs", "engine_rs", "language_rs", "parsers_rs")
CRATES = ("core-rs", "engine-rs", "language-rs", "parsers-rs")
SHARED_CRATES = ("sutra-core", "sutra-store")

RUNTIME_MODULES = frozenset({
    "__init__", "__main__", "_native_bindings", "cache", "cache_state", "calls", "claude_code", "cli", "codex", "config", "context",
    "core", "cost", "discovery", "dsh", "engine", "failure", "hermes", "hook",
    "mode_policy", "hybrid", "prose",
    "impact", "installer", "jsonc", "language", "mcp", "metrics", "opencode", "openclaw",
    "optimize", "orchestrator", "parsers", "policy", "preserve", "prompt", "proxy",
    "providers", "recovery", "redact", "redundancy", "replay", "repomap", "reuse",
    "runner", "scoring", "store", "store_crypto", "telemetry", "theme", "tui", "ui", "update", "utf8",
})
RUNTIME_SCRIPTS = frozenset({
    "_sutra.py", "sutra-cli.py", "sutra-mcp-server.py", "sutra-claude-code-hook.py",
    "sutra-codex-hook.py",
})
# `scripts/check_version.py` is release tooling. The wheel excludes it (it ships
# only what an install needs); the sdist includes it explicitly through
# `MANIFEST.in`, so its presence does not depend on the setuptools version.
DEV_SCRIPTS = frozenset({"check_version.py"})
PACKAGE_DATA = frozenset({
    "plugin.yaml", "opencode_plugin.js", "openclaw_plugin.js",
    "dsh_host_index.js", "dsh_host_package.json", "dsh_host_cordis.patch.yml",
})

# A path fragment that means a development artifact reached the archive.
FORBIDDEN = (
    "tests/", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv",
    "/.git/", "probes/", "bench/", "spikes/", "docs/", ".cloud-attachments",
    ".freebuff", ".pyc", ".DS_Store", "build_support/__pycache__",
)
TEXT_SUFFIXES = (".py", ".md", ".txt", ".yaml", ".yml", ".toml", ".cfg", ".js")

# A platform wheel bundles all four abi3 extensions in the one distribution.
NATIVE_SUFFIXES = (".abi3.so", ".pyd")
WHEEL_TAG_RE = re.compile(r"^cp39-abi3-([^-]+)$")
WHEEL_NAME_RE = re.compile(rf"^{DIST_NAME}-([^-]+)-cp39-abi3-([^-]+)\.whl$")

# The only unconditional runtime requirement. No separate native distribution
# may be required; the compiled extensions live inside this wheel.
EXPECTED_RUNTIME_REQUIREMENTS = frozenset({"cryptography>=46"})


def _fail(problems: list[str], message: str) -> None:
    problems.append(message)


def _native_artifacts(names: list[str]) -> list[str]:
    """Archive members that are compiled `_native` artifacts."""
    found = []
    for name in names:
        base = name.rsplit("/", 1)[-1]
        if base.startswith("_native") and base.endswith(NATIVE_SUFFIXES):
            found.append(name)
    return found


def _scan_text(names: list[str], reader, problems: list[str], where: str) -> None:
    """Refuse an archive that embedded this checkout's absolute paths."""
    # Avoid an accidental scan of the home directory when running in a
    # minimal container where Path.home() is not meaningful.
    markers = {str(ROOT)}
    home = pathlib.Path.home()
    if str(home) not in {"/", ""}:
        markers.add(str(home))
    for name in names:
        if not name.endswith(TEXT_SUFFIXES):
            continue
        try:
            text = reader(name).decode("utf-8")
        except (UnicodeDecodeError, KeyError):
            continue
        for marker in markers:
            if marker and marker in text:
                _fail(problems, f"{where}: {name} embeds the local path {marker!r}")


def _check_forbidden(names: list[str], problems: list[str], where: str) -> None:
    for name in names:
        for fragment in FORBIDDEN:
            if fragment in name:
                _fail(problems, f"{where}: development path {name!r} "
                                f"matched {fragment!r}")


def _metadata_requirements(metadata: str, problems: list[str]) -> None:
    unconditional: set[str] = set()
    for line in metadata.splitlines():
        if line.startswith("Requires-Dist:") and "extra ==" not in line:
            unconditional.add(line[len("Requires-Dist:"):].strip())
        if line.startswith("Requires-Dist:") and "sutra-agent-native" in line:
            _fail(problems, f"wheel: requires separate native distribution {line!r}")
        if line.strip() == "Provides-Extra: native":
            _fail(problems, "wheel: must not declare a native extra")
    if unconditional != EXPECTED_RUNTIME_REQUIREMENTS:
        missing_reqs = sorted(EXPECTED_RUNTIME_REQUIREMENTS - unconditional)
        extra_reqs = sorted(unconditional - EXPECTED_RUNTIME_REQUIREMENTS)
        if missing_reqs:
            _fail(problems, f"wheel: METADATA lacks runtime requirement(s) {missing_reqs}")
        if extra_reqs:
            _fail(problems, f"wheel: unexpected runtime requirement(s) {extra_reqs}")


def _check_sutra_tree(names: list[str], reader, problems: list[str]) -> None:
    """Validate the pure-Python `sutra` package in a wheel or sdist root."""
    packaged = {n[len(IMPORT_NAME) + 1:] for n in names if n.startswith(IMPORT_NAME + "/")}
    modules = {p for p in packaged if p.endswith(".py") and "/" not in p}
    scripts = {p.split("/", 1)[1] for p in packaged if p.startswith("scripts/")}
    extras = packaged - modules - {f"scripts/{s}" for s in scripts}
    extras -= PACKAGE_DATA
    expected_modules = {f"{m}.py" for m in RUNTIME_MODULES}
    if modules != expected_modules:
        _fail(problems, f"wheel: runtime modules differ: "
                        f"missing {sorted(expected_modules - modules)}, "
                        f"unexpected {sorted(modules - expected_modules)}")
    if scripts != RUNTIME_SCRIPTS:
        _fail(problems, f"wheel: bundled scripts differ: "
                        f"missing {sorted(RUNTIME_SCRIPTS - scripts)}, "
                        f"unexpected {sorted(scripts - RUNTIME_SCRIPTS)}")
    if extras:
        _fail(problems, f"wheel: unexpected package files {sorted(extras)}")


def _check_native_packages(names: list[str], problems: list[str], where: str) -> None:
    """Each bundled extension package carries its initializer and one artifact."""
    for package in NATIVE_PACKAGES:
        prefix = package + "/"
        entries = {n[len(prefix):] for n in names if n.startswith(prefix)}
        artifacts = sorted(entry for entry in entries if entry.startswith("_native"))
        expected_artifacts = {entry for entry in artifacts
                              if entry in ("_native.abi3.so", "_native.pyd")}
        if len(artifacts) != 1 or len(expected_artifacts) != 1:
            _fail(problems, f"{where}: {package} must ship exactly one "
                            f"_native.abi3.so/_native.pyd artifact, found {artifacts}")
        if entries - set(artifacts) != {"__init__.py"}:
            _fail(problems, f"{where}: {package} has unexpected files "
                            f"{sorted(entries - set(artifacts))}")


def check_wheel(wheel: pathlib.Path, problems: list[str]) -> str | None:
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if not n.endswith("/")]
        reader = archive.read

        distinfos = {n.split("/", 1)[0] for n in names
                     if n.split("/", 1)[0].endswith(".dist-info")}
        if len(distinfos) != 1:
            _fail(problems, f"wheel: expected one dist-info directory, saw {sorted(distinfos)}")
            return None
        distinfo = next(iter(distinfos))
        match = re.fullmatch(rf"{DIST_NAME}-(.+)\.dist-info", distinfo)
        if match is None:
            _fail(problems, f"wheel: unexpected distribution {distinfo!r}; "
                            f"only the single {NAME} distribution may ship")
            return None
        version = match.group(1)

        filename_match = WHEEL_NAME_RE.fullmatch(wheel.name)
        if filename_match is None:
            _fail(problems, f"wheel: {wheel.name!r} is not a platform-specific "
                            f"cp39-abi3 {NAME} wheel")
            return version
        file_version, file_platform = filename_match.groups()
        if file_version != version:
            _fail(problems, f"wheel: filename version {file_version!r} != "
                            f"dist-info version {version!r}")
        if file_platform == "any":
            _fail(problems, "wheel: py3-none-any or -any platform wheel is not allowed")

        tops = {name.split("/", 1)[0] for name in names}
        expected_tops = {IMPORT_NAME, *NATIVE_PACKAGES, distinfo}
        if tops != expected_tops:
            _fail(problems, f"wheel: unexpected top-level entries "
                            f"{sorted(tops ^ expected_tops)}")
        if not {IMPORT_NAME, *NATIVE_PACKAGES} <= tops:
            return version

        _check_sutra_tree(names, reader, problems)
        _check_native_packages(names, problems, "wheel")

        required = {f"{distinfo}/{n}" for n in
                    ("METADATA", "WHEEL", "RECORD", "entry_points.txt")}
        missing = sorted(required - set(names))
        if missing:
            _fail(problems, f"wheel: missing metadata files {missing}")

        metadata = reader(f"{distinfo}/METADATA").decode("utf-8", "replace")
        for expected in (f"Name: {NAME}", f"Version: {version}",
                         "Requires-Python: >=3.11", "License-Expression: Apache-2.0",
                         "Description-Content-Type: text/markdown"):
            if expected not in metadata:
                _fail(problems, f"wheel: METADATA lacks {expected!r}")
        _metadata_requirements(metadata, problems)

        wheel_meta = reader(f"{distinfo}/WHEEL").decode("utf-8", "replace")
        if "Root-Is-Purelib: false" not in wheel_meta:
            _fail(problems, "wheel: WHEEL must declare Root-Is-Purelib: false")
        tags = [line.split(":", 1)[1].strip() for line in wheel_meta.splitlines()
                if line.startswith("Tag: ")]
        parsed = [WHEEL_TAG_RE.fullmatch(tag) for tag in tags]
        if not tags or any(match is None for match in parsed):
            _fail(problems, f"wheel: WHEEL tags must be platform-specific "
                            f"cp39-abi3 tags, saw {tags}")
        elif not any(match.group(1) == file_platform for match in parsed if match):
            _fail(problems, f"wheel: WHEEL tags {tags} do not include filename "
                            f"platform {file_platform!r}")

        entry_points = reader(f"{distinfo}/entry_points.txt").decode("utf-8", "replace")
        for line in ("sutra = sutra.cli:main", "sutra-mcp = sutra.mcp:main",
                     "sutra-hook = sutra.hook:main",
                     "sutra-tui = sutra.tui:main"):
            if line not in entry_points:
                _fail(problems, f"wheel: entry point {line!r} is missing")

        init_py = reader(f"{IMPORT_NAME}/__init__.py").decode("utf-8", "replace")
        match = re.search(r'^__version__\s*=\s*["\']([^"\']+)', init_py, re.MULTILINE)
        if match is None:
            _fail(problems, f"wheel: could not read __version__ from "
                            f"{IMPORT_NAME}/__init__.py")
        elif match.group(1) != version:
            _fail(problems, f"wheel: dist-info version {version!r} disagrees "
                            f"with packaged __version__ {match.group(1)!r}")

        _check_forbidden(names, problems, "wheel")
        _scan_text([n for n in names if n.endswith(TEXT_SUFFIXES)],
                   reader, problems, "wheel")
        return version


def check_sdist(sdist: pathlib.Path, version: str | None, problems: list[str]) -> str | None:
    with tarfile.open(sdist) as archive:
        members = [m for m in archive.getmembers() if m.isfile()]
        names = [m.name for m in members]
        prefixes = {n.split("/", 1)[0] for n in names}
        if len(prefixes) != 1:
            _fail(problems, f"sdist: expected one top-level directory, saw {sorted(prefixes)}")
            return None
        prefix = prefixes.pop() + "/"
        relative = {n[len(prefix):] for n in names}

        root = prefix.rstrip("/")
        if root.startswith(f"{DIST_NAME}-"):
            sdist_version = root[len(DIST_NAME) + 1:]
        else:
            sdist_version = None
            _fail(problems, f"sdist: archive root {prefix!r} lacks the {DIST_NAME} name")
        if version and root != f"{DIST_NAME}-{version}":
            _fail(problems, f"sdist: archive root {prefix!r} does not match version {version}")

        required = {
            "pyproject.toml", "setup.cfg", "MANIFEST.in", "README.md", "LICENSE",
            "NOTICE", "plugin.yaml", "build_support/backend.py",
            "rust/Cargo.toml", "rust/Cargo.lock",
        }
        required |= {f"{m}.py" for m in RUNTIME_MODULES}
        required |= PACKAGE_DATA
        for crate in CRATES:
            required |= {
                f"rust/{crate}/Cargo.toml",
                f"rust/{crate}/Cargo.lock",
                f"rust/{crate}/build.rs",
                f"rust/{crate}/src/lib.rs",
            }
        for crate in SHARED_CRATES:
            required |= {f"rust/{crate}/Cargo.toml", f"rust/{crate}/src/lib.rs"}
        for crate, package in zip(CRATES, NATIVE_PACKAGES):
            required.add(f"rust/{crate}/python/{package}/__init__.py")
        missing = sorted(required - relative)
        if missing:
            _fail(problems, f"sdist: missing {missing}")

        scripts = {p.split("/", 1)[1] for p in relative if p.startswith("scripts/")
                   and p.count("/") == 1}
        expected_scripts = RUNTIME_SCRIPTS | DEV_SCRIPTS
        if scripts != expected_scripts:
            _fail(problems, f"sdist: scripts differ: missing "
                            f"{sorted(expected_scripts - scripts)}, "
                            f"unexpected {sorted(scripts - expected_scripts)}")

        compiled = sorted(name for name in relative
                          if name.endswith((".so", ".pyd", ".dylib", ".dll", ".node", ".pyc"))
                          or "__pycache__" in name)
        if compiled:
            _fail(problems, f"sdist: must not ship compiled or cache artifacts "
                            f"{compiled[:10]}")
        targets = sorted(name for name in relative if "/target/" in name)
        if targets:
            _fail(problems, f"sdist: must not ship Cargo target output "
                            f"{targets[:5]}")

        _check_forbidden(sorted(relative), problems, "sdist")

        def read(name: str) -> bytes:
            handle = archive.extractfile(prefix + name)
            if handle is None:
                raise KeyError(name)
            return handle.read()

        if "pyproject.toml" in relative:
            pyproject = read("pyproject.toml").decode("utf-8", "replace")
            if "sutra-agent-native-" in pyproject:
                _fail(problems, "sdist: pyproject still references separate native distributions")
        if "setup.cfg" in relative:
            config = configparser.ConfigParser()
            config.read_string(read("setup.cfg").decode("utf-8", "replace"))
            if config.get("bdist_wheel", "py_limited_api", fallback="") != "cp39":
                _fail(problems, "sdist: setup.cfg must configure py_limited_api = cp39")
        _scan_text([n for n in relative if n.endswith(TEXT_SUFFIXES)],
                   read, problems, "sdist")
        return sdist_version


def check_index(version: str, problems: list[str]) -> None:
    url = f"https://pypi.org/pypi/{NAME}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        _fail(problems, f"index: {url} answered HTTP {exc.code}")
        return
    except OSError as exc:
        _fail(problems, f"index: could not read {url}: {exc}")
        return
    if version in data.get("releases", {}):
        _fail(problems, f"index: {NAME} {version} is already on PyPI; "
                        f"a release must never reuse a version number")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the built sdist and wheel.")
    parser.add_argument("dist", type=pathlib.Path, help="directory holding the build")
    parser.add_argument("--version", default=None, help="expected version, e.g. 0.3.0")
    parser.add_argument("--check-index", action="store_true",
                        help="refuse a version that PyPI already serves")
    args = parser.parse_args(argv)

    wheels = sorted(args.dist.glob("*.whl"))
    sdists = sorted(args.dist.glob("*.tar.gz"))
    problems: list[str] = []
    if not wheels and not sdists:
        problems.append(f"{args.dist}: no wheel or sdist found")
    # A multi-platform release directory may contain one wheel per platform;
    # each wheel must validate on its own and none may be the old pure wheel.
    if len(sdists) > 1:
        problems.append(f"{args.dist}: expected at most one sdist, found {len(sdists)}")
    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        return 1

    version = None
    for wheel in wheels:
        wheel_version = check_wheel(wheel, problems)
        if version is None:
            version = wheel_version
        elif wheel_version is not None and wheel_version != version:
            problems.append(f"{wheel.name}: version {wheel_version!r} != {version!r}")
    if sdists:
        sdist_version = check_sdist(sdists[0], version, problems)
        if version is None:
            version = sdist_version
    if args.version and version != args.version:
        problems.append(f"built version {version!r} does not match expected {args.version!r}")
    if version and args.check_index:
        check_index(version, problems)

    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        return 1
    parts = [w.name for w in wheels] + [s.name for s in sdists]
    print(f"OK {' and '.join(parts)} are a {NAME} {version} release")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
