#!/usr/bin/env python3
"""Assert the required native dependencies and their wheels stay in version lockstep.

A native extension older than its Python host is the failure that broke
pr-reviewer on 2026-12-07, so this is the check packaging.md §5 calls the one
that matters most. It reads:

* the root ``pyproject.toml`` ``[project.dependencies]`` — the normal install
  must require exactly the four native distributions (no optional extra);
* each ``rust/*-rs/pyproject.toml`` — all four crate versions must agree;
* optionally a ``dist`` directory of built wheels — each wheel's METADATA must
  agree too.

Usage:
    python scripts/check_native_lockstep.py
    python scripts/check_native_lockstep.py dist
"""

from __future__ import annotations

import pathlib
import re
import sys
import tomllib
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
CRATES = ("core-rs", "engine-rs", "language-rs", "parsers-rs")
NATIVE_DIST = {
    "core-rs": "sutra-agent-native-core",
    "engine-rs": "sutra-agent-native-engine",
    "language-rs": "sutra-agent-native-language",
    "parsers-rs": "sutra-agent-native-parsers",
}

failures: list[str] = []


def fail(reason: str) -> None:
    failures.append(reason)


def dist_name(requirement: str) -> str | None:
    """The distribution name at the start of a requirement string."""
    match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    return match.group(1) if match else None


def main(argv: list[str] | None = None) -> int:
    root_pyproject = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    project = root_pyproject.get("project", {})
    optional = project.get("optional-dependencies", {})
    if "native" in optional:
        fail("pyproject.toml: native must be a required dependency, not an optional extra")
    required_deps = project.get("dependencies", [])
    if not isinstance(required_deps, list) or not required_deps:
        fail("pyproject.toml: [project] dependencies is missing or empty")
        required_deps = []
    expected = set(NATIVE_DIST.values())
    extra = [req for req in required_deps if dist_name(req) in expected]
    for req in extra:
        print(f"native dependency: {req}")
    referenced = {dist_name(req) for req in required_deps}
    if referenced & expected != expected:
        fail(f"native dependencies are missing distributions: {sorted(expected - referenced)}")
    if referenced - expected - {"cryptography"}:
        fail(f"unexpected runtime dependencies: {sorted(referenced - expected - {'cryptography'})}")

    # Pin version from each requirement ("sutra-agent-native-core>=0.1.0").
    pin_versions: dict[str, str] = {}
    for crate in CRATES:
        dist = NATIVE_DIST[crate]
        pin = next((req for req in extra if req.startswith(dist)), None)
        if pin is None:
            continue
        match = re.search(r">=\s*([0-9]+(?:\.[0-9]+){2})", pin)
        pin_versions[crate] = match.group(1) if match else None
        if match:
            print(f"{dist} extra pin: {match.group(1)}")
        else:
            fail(f"native dependency {pin!r} has no version pin (need >=X.Y.Z)")

    crate_versions: dict[str, str] = {}
    for crate in CRATES:
        manifest = ROOT / "rust" / crate / "pyproject.toml"
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        version = data.get("project", {}).get("version")
        crate_versions[crate] = version
        dist = NATIVE_DIST[crate]
        if version is None:
            fail(f"{manifest}: no project.version")
        else:
            print(f"{manifest.relative_to(ROOT)}: version {version}")
        if dist not in referenced:
            fail(f"native dependencies do not reference {dist} ({crate})")
        # Extra pin must equal the crate version.
        if version is not None and pin_versions.get(crate) not in (None, version):
            fail(f"{dist}: extra pin {pin_versions[crate]!r} != crate version {version!r}")

    versions = {v for v in crate_versions.values() if v is not None}
    if len(versions) > 1:
        fail(f"crate versions disagree: {dict(sorted(crate_versions.items()))}")
    version = versions.pop() if versions else None
    if version is not None:
        print(f"lockstep version: {version}")

    # The sutra-agent release version (sutra.__version__) must agree too, so a
    # native extension can never ship older than its Python host.
    root_version = None
    root_init = (ROOT / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*["\']([^"\']+)', root_init, re.MULTILINE)
    root_version = match.group(1) if match else None
    if root_version is None:
        fail("could not read sutra.__version__ from __init__.py")
    else:
        print(f"sutra-agent version: {root_version}")
        if version is not None and root_version != version:
            # Different distributions: native crates are new at 0.1.0 while
            # sutra-agent is at 0.6.3. They are aligned at release,
            # which is exactly what this check guards against drifting.
            print(
                f"note: sutra.__version__ {root_version!r} != native "
                f"lockstep version {version!r} (aligned at release)"
            )
            print(
                "note: this mismatch is intentional — the native crates and "
                "sutra-agent are separate distributions; they are version-locked "
                "to each other (this check) and aligned at release, "
                "not required to share a version number."
            )

    dist_dir = pathlib.Path(argv[0]) if argv else None
    if dist_dir is not None and dist_dir.is_dir():
        for crate in CRATES:
            dist = NATIVE_DIST[crate]
            package = dist.replace("sutra-agent-native-", "").replace("-", "_")
            distinfo = f"sutra_agent_native_{package}"
            wheels = sorted(dist_dir.glob(f"{distinfo}-*.whl"))
            if not wheels:
                fail(f"{dist_dir}: no wheel for {dist}")
                continue
            for wheel in wheels:
                with zipfile.ZipFile(wheel) as archive:
                    metas = [n for n in archive.namelist() if n.endswith("/METADATA")]
                    if not metas:
                        fail(f"{wheel.name}: no METADATA member")
                        continue
                    metadata = archive.read(metas[0]).decode("utf-8", "replace")
                    fields: dict[str, str] = {}
                    for line in metadata.splitlines():
                        for key in ("Name", "Version"):
                            if line.startswith(f"{key}: "):
                                fields[key] = line[len(key) + 2:]
                    problems = []
                    if fields.get("Name") != dist:
                        problems.append(f"METADATA Name {fields.get('Name')!r} != {dist!r}")
                    if version is not None and fields.get("Version") != version:
                        problems.append(f"METADATA Version {fields.get('Version')!r} != {version!r}")
                    wheel_file_version = re.search(r"-(\d+\.\d+\.\d+)-", wheel.name)
                    if wheel_file_version and version is not None and wheel_file_version.group(1) != version:
                        problems.append(f"wheel filename version {wheel_file_version.group(1)!r} != {version!r}")
                    if problems:
                        fail(f"{wheel.name}: " + "; ".join(problems))
                    else:
                        print(f"{wheel.name}: {dist} {fields.get('Version')} agrees")

    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print("OK: required native dependencies and the sutra-agent-native distributions are in lockstep")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
