#!/usr/bin/env python3
"""Validate a built sdist and wheel before either is uploaded.

`twine check` proves the metadata renders. This proves the *contents*: every
runtime module, the bundled adapter scripts, the plugin manifest, the generated
OpenCode plugin and the licence are present; no test suite, cache, development
script or local absolute path came along; and, with ``--check-index``, the
version is not already on PyPI (an upload of an existing version always fails,
and a failure after a partial upload is worse than one before it).

Usage:
    python scripts/verify_dist.py dist
    python scripts/verify_dist.py dist --check-index
"""

from __future__ import annotations

import argparse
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
IMPORT_NAME = "sutra"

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
    ".freebuff", ".pyc", ".DS_Store",
)
TEXT_SUFFIXES = (".py", ".md", ".txt", ".yaml", ".yml", ".toml", ".cfg", ".js")

# The pure distribution must never ship compiled artifacts; each native
# distribution ships exactly one `_native` artifact: its own crate's
# `_native.abi3.so` (`.pyd` on Windows). Nothing else may carry `_native`.
NATIVE_SUFFIXES = (".abi3.so", ".pyd")

# The only unconditional runtime requirement. It must be present and nothing
# else may be added without updating this list and the audit workflow.
EXPECTED_RUNTIME_REQUIREMENTS = frozenset({
    "cryptography>=46",
    "sutra-agent-native-core>=0.1.0",
    "sutra-agent-native-engine>=0.1.0",
    "sutra-agent-native-language>=0.1.0",
    "sutra-agent-native-parsers>=0.1.0",
})
NATIVE_DISTINFO_PREFIX = "sutra_agent_native_"


def _crate_from_distinfo(distinfo: str) -> str | None:
    """sutra_agent_native_core-0.1.0.dist-info -> core; None if not native."""
    if not distinfo.startswith(NATIVE_DISTINFO_PREFIX):
        return None
    rest = distinfo[len(NATIVE_DISTINFO_PREFIX):]
    crate = rest.split("-", 1)[0]
    return crate or None


def _native_artifacts(names: list[str]) -> list[str]:
    """Archive members that are compiled `_native` artifacts."""
    found = []
    for name in names:
        base = name.rsplit("/", 1)[-1]
        if "_native" in base and base.endswith(NATIVE_SUFFIXES):
            found.append(name)
    return found


def _pure_wheel_forbids_native(names: list[str], problems: list[str]) -> None:
    """The sutra-agent wheel must contain no compiled artifact at all."""
    artifacts = _native_artifacts(names)
    if artifacts:
        _fail(problems, f"pure wheel: must ship no _native artifact, found {sorted(artifacts)}")


def _fail(problems: list[str], message: str) -> None:
    problems.append(message)


def _version_from_wheel(names: list[str], reader) -> str | None:
    target = f"{IMPORT_NAME}/__init__.py"
    if target not in names:
        return None
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)',
                      reader(target).decode("utf-8"), re.MULTILINE)
    return match.group(1) if match else None


def _scan_text(names: list[str], reader, problems: list[str], where: str) -> None:
    """Refuse an archive that embedded this checkout's absolute paths."""
    markers = {str(ROOT), str(pathlib.Path.home())}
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


def check_wheel(wheel: pathlib.Path, problems: list[str]) -> str | None:
    with zipfile.ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if not n.endswith("/")]
        reader = archive.read

        distinfos = {n.split("/")[0] for n in archive.namelist() if n.split("/")[0].endswith(".dist-info")}
        version = None
        for distinfo in sorted(distinfos):
            match = re.search(
                r"-((?:\d+!)?\d+(?:\.\d+)*(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?)\.dist-info/?$",
                distinfo,
            )
            if match:
                version = match.group(1)
                break
        if version is None:
            _fail(problems, "wheel: no dist-info with a parsable version")
            return None

        # Identify whether this is the pure sutra-agent wheel or a native
        # sutra-agent-native-* wheel from its dist-info directory.
        crate = None
        for distinfo in distinfos:
            guessed = _crate_from_distinfo(distinfo)
            if guessed is not None:
                crate = guessed
                break

        if crate is None:
            return _check_pure_wheel(archive, names, reader, version, problems)
        return _check_native_wheel(archive, names, reader, version, crate, problems)

def _distinfo_for(wheel_file: str, names: list[str]) -> str:
    """Return the dist-info directory that owns `wheel_file` within the archive."""
    parts = wheel_file.split("/")
    for index in range(len(parts) - 1, 0, -1):
        candidate = "/".join(parts[:index]) + ".dist-info/"
        if candidate in names:
            return candidate
    return ""

def _check_pure_wheel(archive: zipfile.ZipFile, names: list[str],
                      reader, version: str, problems: list[str]) -> str | None:
    distinfo = f"sutra_agent-{version}.dist-info"
    tops = {name.split("/")[0] for name in names}
    if tops != {IMPORT_NAME, distinfo}:
        _fail(problems, f"wheel: unexpected top-level entries {sorted(tops)}")

    packaged = {n[len(IMPORT_NAME) + 1:] for n in names if n.startswith(IMPORT_NAME + "/")}
    modules = {p for p in packaged if p.endswith(".py") and "/" not in p}
    scripts = {p.split("/", 1)[1] for p in packaged if p.startswith("scripts/")}
    extras = packaged - modules - {f"scripts/{s}" for s in scripts}
    # Bundled client adapters are data, not importable modules.
    extras -= PACKAGE_DATA
    if modules != {f"{m}.py" for m in RUNTIME_MODULES}:
        _fail(problems, f"wheel: runtime modules differ: "
                        f"missing {sorted({f'{m}.py' for m in RUNTIME_MODULES} - modules)}, "
                        f"unexpected {sorted(modules - {f'{m}.py' for m in RUNTIME_MODULES})}")
    if scripts != RUNTIME_SCRIPTS:
        _fail(problems, f"wheel: bundled scripts differ: "
                        f"missing {sorted(RUNTIME_SCRIPTS - scripts)}, "
                        f"unexpected {sorted(scripts - RUNTIME_SCRIPTS)}")
    if extras:
        _fail(problems, f"wheel: unexpected package files {sorted(extras)}")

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
    # Unconditional runtime requirements are pinned to the expected set;
    # optional extras carry an `extra == "..."` marker and are not matched.
    unconditional: set[str] = set()
    for line in metadata.splitlines():
        if line.startswith("Requires-Dist:") and "extra ==" not in line:
            unconditional.add(line[len("Requires-Dist:"):].strip())
    if unconditional != EXPECTED_RUNTIME_REQUIREMENTS:
        missing_reqs = sorted(EXPECTED_RUNTIME_REQUIREMENTS - unconditional)
        extra_reqs = sorted(unconditional - EXPECTED_RUNTIME_REQUIREMENTS)
        if missing_reqs:
            _fail(problems, f"wheel: METADATA lacks runtime requirement(s) {missing_reqs}")
        if extra_reqs:
            _fail(problems, f"wheel: unexpected runtime requirement(s) {extra_reqs}")

    entry_points = reader(f"{distinfo}/entry_points.txt").decode("utf-8", "replace")
    for line in ("sutra = sutra.cli:main", "sutra-mcp = sutra.mcp:main",
                 "sutra-hook = sutra.hook:main",
                 "sutra-tui = sutra.tui:main"):
        if line not in entry_points:
            _fail(problems, f"wheel: entry point {line!r} is missing")

    # The dist-info version must agree with the packaged __version__ so a
    # wheel whose METADATA disagrees with sutra.__version__ cannot pass.
    # Runs once, outside the entry-points loop.
    init_py = reader(f"{IMPORT_NAME}/__init__.py").decode("utf-8", "replace")
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)', init_py, re.MULTILINE)
    if match is None:
        _fail(problems, f"wheel: could not read __version__ from {IMPORT_NAME}/__init__.py")
    elif match.group(1) != version:
        _fail(problems, f"wheel: dist-info version {version!r} disagrees "
                      f"with packaged __version__ {match.group(1)!r}")

    # Pure wheel: no compiled artifact at all.
    _pure_wheel_forbids_native(names, problems)

    _check_forbidden(names, problems, "wheel")
    _scan_text([n for n in names if n.endswith(TEXT_SUFFIXES)], reader, problems, "wheel")
    return version


def _check_native_wheel(archive: zipfile.ZipFile, names: list[str],
                        reader, version: str, crate: str, problems: list[str]) -> str | None:
    distinfo = f"sutra_agent_native_{crate.replace('-', '_')}-{version}.dist-info"
    tops = {name.split("/")[0] for name in names}
    if distinfo not in tops:
        _fail(problems, f"wheel: expected dist-info {distinfo!r}, saw {sorted(tops)}")

    artifacts = _native_artifacts(names)
    package_dir = artifacts[0].rsplit("/", 1)[0] if artifacts else None

    if len(artifacts) != 1:
        _fail(problems, f"native wheel ({crate}): must ship exactly one _native "
                        f"artifact, found {sorted(artifacts)}")
    else:
        package_dir = artifacts[0].rsplit("/", 1)[0]
        # Accept the abi3 shared object on POSIX and the extension module on Windows.
        expected = (
            f"{package_dir}/_native.abi3.so",
            f"{package_dir}/_native.pyd",
        )
        found = artifacts[0]
        if found not in expected:
            _fail(problems, f"native wheel ({crate}): expected one of {expected!r}, "
                          f"found {found!r}")

    packaged = {n[len(package_dir) + 1:] for n in names
                if package_dir and n.startswith(package_dir + "/")} if package_dir else set()
    modules = {p for p in packaged if p.endswith(".py") and "/" not in p}

    # The wheel filename and METADATA must agree on the crate version.
    wheel_name = archive.filename if hasattr(archive, "filename") else ""
    wheel_version = re.search(r"-(\d+\.\d+\.\d+)-", wheel_name)
    if wheel_version and wheel_version.group(1) != version:
        _fail(problems, f"native wheel ({crate}): filename version "
                      f"{wheel_version.group(1)!r} != METADATA version {version!r}")

    required = {f"{distinfo}/{n}" for n in
                ("METADATA", "WHEEL", "RECORD")}
    missing = sorted(required - set(names))
    if missing:
        _fail(problems, f"wheel: missing metadata files {missing}")

    metadata = reader(f"{distinfo}/METADATA").decode("utf-8", "replace")
    fields: dict[str, str] = {}
    for line in metadata.splitlines():
        for key in ("Name", "Version"):
            if line.startswith(f"{key}: "):
                fields[key] = line[len(key) + 2:]
    if fields.get("Name") != f"sutra-agent-native-{crate}":
        _fail(problems, f"wheel: METADATA Name {fields.get('Name')!r} "
                        f"!= sutra-agent-native-{crate!r}")
    if fields.get("Version") != version:
        _fail(problems, f"wheel: METADATA Version {fields.get('Version')!r} "
                        f"!= {version!r}")
    unexpected = {m[:-3] for m in modules if m[:-3] != "__init__"}
    if unexpected:
        _fail(problems, f"wheel: native crate ships unexpected modules {sorted(unexpected)}")

    _check_forbidden(names, problems, "wheel")
    _scan_text([n for n in names if n.endswith(TEXT_SUFFIXES)], reader, problems, "wheel")
    return version


def check_sdist(sdist: pathlib.Path, version: str | None, problems: list[str]) -> None:
    with tarfile.open(sdist) as archive:
        members = [m for m in archive.getmembers() if m.isfile()]
        names = [m.name for m in members]
        prefixes = {n.split("/")[0] for n in names}
        if len(prefixes) != 1:
            _fail(problems, f"sdist: expected one top-level directory, saw {sorted(prefixes)}")
            return
        prefix = prefixes.pop() + "/"
        relative = {n[len(prefix):] for n in names}

        if version and prefix.rstrip("/") != f"sutra_agent-{version}":
            _fail(problems, f"sdist: archive root {prefix!r} does not match version {version}")

        required = {"pyproject.toml", "README.md", "LICENSE", "NOTICE", "MANIFEST.in",
                    "plugin.yaml"} | {f"{m}.py" for m in RUNTIME_MODULES}
        missing = sorted(required - relative)
        if missing:
            _fail(problems, f"sdist: missing {missing}")

        scripts = {p.split("/", 1)[1] for p in relative if p.startswith("scripts/")
                   and p.count("/") == 1}
        if scripts != RUNTIME_SCRIPTS | DEV_SCRIPTS:
            _fail(problems, f"sdist: scripts differ: missing "
                            f"{sorted((RUNTIME_SCRIPTS | DEV_SCRIPTS) - scripts)}, "
                            f"unexpected {sorted(scripts - (RUNTIME_SCRIPTS | DEV_SCRIPTS))}")

        _check_forbidden(sorted(relative), problems, "sdist")

        def read(name: str) -> bytes:
            handle = archive.extractfile(prefix + name)
            if handle is None:
                raise KeyError(name)
            return handle.read()

        _scan_text([n for n in relative if n.endswith(TEXT_SUFFIXES)], read, problems, "sdist")


def check_index(version: str, problems: list[str]) -> None:
    url = f"https://pypi.org/pypi/{NAME}/json"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return  # the project does not exist yet: a first publication is fine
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
    if len(wheels) > 1:
        problems.append(f"{args.dist}: expected at most one wheel, found {len(wheels)}")
    if len(sdists) > 1:
        problems.append(f"{args.dist}: expected at most one sdist, found {len(sdists)}")
    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        return 1

    version = None
    if wheels:
        version = check_wheel(wheels[0], problems)
    if sdists:
        check_sdist(sdists[0], version, problems)
    if args.version and version != args.version:
        problems.append(f"built version {version!r} does not match expected {args.version!r}")
    if version and args.check_index:
        check_index(version, problems)

    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        return 1
    parts = []
    if wheels:
        parts.append(wheels[0].name)
    if sdists:
        parts.append(sdists[0].name)
    parts = [w.name for w in wheels] + [s.name for s in sdists]
    print(f"OK {' and '.join(parts)} are a {NAME} {version} release")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
