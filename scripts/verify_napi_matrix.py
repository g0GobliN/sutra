#!/usr/bin/env python3
"""Check that the napi packaging metadata cannot drift from the prebuild matrix.

The `napi` CLI is not installed in this environment, so instead of
`napi prepublish --dry-run` this script validates:

  1. `rust/sutra-node/package.json` names `@sutra/core`, has `main`,
     `files` covering the entry point, the native artifact and prebuilds,
     and an `napi.triples` block listing exactly the five supported triples
     (Windows ARM64 excluded because napi8 has no toolchain path there).
  2. Every triple has an `optionalDependencies` stub in the shape `napi
     prepublish` generates (`@sutra/core-<os>-<arch>` plus `-gnu`/`-msvc`
     where the triple carries an ABI).
  3. `.github/workflows/prebuild.yml` builds exactly the same five triples,
     so the package metadata and the CI matrix cannot drift apart.

It prints one OK line per check and exits non-zero on any mismatch.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "rust" / "sutra-node" / "package.json"
WORKFLOW = ROOT / ".github" / "workflows" / "prebuild.yml"

EXPECTED_TRIPLES = [
    "x86_64-unknown-linux-gnu",
    "x86_64-apple-darwin",
    "aarch64-apple-darwin",
    "x86_64-pc-windows-msvc",
    "aarch64-unknown-linux-gnu",
]

ARCH_MAP = {"x86_64": "x64", "aarch64": "arm64"}
OS_MAP = {"linux": "linux", "darwin": "darwin", "windows": "win32"}
ABI_SUFFIX = {"gnu": "-gnu", "msvc": "-msvc"}

failures: list[str] = []


def fail(reason: str) -> None:
    failures.append(reason)


def ok(message: str) -> None:
    print(f"OK   {message}")


def triple_to_optional_dep(triple: str) -> str:
    parts = triple.split("-")
    if len(parts) not in (3, 4):
        fail(f"unexpected triple shape: {triple!r}")
        return ""
    arch = ARCH_MAP.get(parts[0])
    os_name = OS_MAP.get(parts[2])
    if arch is None or os_name is None:
        fail(f"cannot map triple to npm platform arch: {triple!r}")
        return ""
    suffix = ABI_SUFFIX.get(parts[3], "") if len(parts) == 4 else ""
    return f"@sutra/core-{os_name}-{arch}{suffix}"


def main() -> int:
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))

    if package.get("name") != "@sutra/core":
        fail(f"package name is {package.get('name')!r}, expected @sutra/core")
    else:
        ok("package name is @sutra/core")

    if not package.get("version"):
        fail("missing version")
    else:
        ok(f"version declared: {package['version']}")

    if package.get("main") != "index.js":
        fail(f"main is {package.get('main')!r}, expected index.js")
    else:
        ok("main is index.js")

    files = package.get("files", [])
    for wanted in ("index.js", "sutra_node.node", "prebuilds/**"):
        if wanted not in files:
            fail(f"files list missing {wanted!r}")
    if all(w in files for w in ("index.js", "sutra_node.node", "prebuilds/**")):
        ok("files list covers index.js, sutra_node.node and prebuilds/**")

    napi = package.get("napi")
    if not isinstance(napi, dict):
        fail("missing napi block")
    else:
        binary = napi.get("binaryName")
        if binary != "sutra_node":
            fail(f"napi.binaryName is {binary!r}, expected sutra_node")
        else:
            ok("napi.binaryName is sutra_node")
        triples_block = napi.get("triples") or {}
        triples = (
            list(triples_block.get("defaults", []))
            + list(triples_block.get("additional", []))
        )
        if triples != EXPECTED_TRIPLES:
            fail(f"napi triples are {triples}, expected {EXPECTED_TRIPLES}")
        else:
            ok(f"napi triples list the five supported triples ({len(triples)})")

        # Every triple the package ships must also be a case in index.js's
        # platform/arch -> triple mapping, so the two cannot drift.
        index_text = (
            ROOT / "rust" / "sutra-node" / "index.js"
        ).read_text(encoding="utf-8")
        import re as _re

        index_triples = sorted(
            {
                match
                for match in _re.findall(
                    r'"([a-z0-9_]+-[a-z0-9-]+-(?:gnu|msvc|darwin))"', index_text
                )
            }
        )
        if not index_triples:
            fail("index.js prebuild resolution table found no triples")
        else:
            missing = [t for t in triples if t not in index_triples]
            if missing:
                fail(
                    f"package.json triples {missing} are missing from index.js resolution"
                )
            else:
                ok(
                    f"index.js prebuild resolution covers all {len(triples)} package triples"
                )

    optional = package.get("optionalDependencies", {})
    expected_deps = {t: triple_to_optional_dep(t) for t in EXPECTED_TRIPLES}
    for triple, dep in expected_deps.items():
        if optional.get(dep) != package["version"]:
            fail(f"optionalDependencies missing stub {dep} == {package['version']}")
    if all(optional.get(dep) == package["version"] for dep in expected_deps.values()):
        ok(
            "optionalDependencies stubs match the five triples "
            + ", ".join(sorted(expected_deps.values()))
        )

    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    matrix_triples = [
        item["triple"]
        for item in (workflow.get("jobs") or {}).get("prebuild", {}).get("strategy", {}).get("matrix", {}).get("include", [])
    ]
    if sorted(matrix_triples) != sorted(EXPECTED_TRIPLES):
        fail(f"workflow matrix triples are {matrix_triples}, expected {EXPECTED_TRIPLES}")
    else:
        ok(f"workflow prebuild matrix builds the same five triples ({len(matrix_triples)})")

    text = WORKFLOW.read_text(encoding="utf-8")

    # The Build step and the Stage step must agree on where cargo puts the
    # artifact: if Build writes to rust/sutra-node/target (no cd) but Stage
    # copies from target at repo root, every job fails at cp. Parse the two
    # run blocks out of the workflow and assert the stage copy sources live
    # under the build target directory.
    import re as _re

    def step_section(step_name: str, text: str) -> str:
        marker = f"\n      - name: {step_name}"
        start = text.find(marker)
        if start == -1:
            return ""
        end = text.find("\n      - ", start + len(marker))
        if end == -1:
            end = len(text)
        return text[start:end]

    build_section = step_section("Build the binding", text)
    stage_section = step_section("Stage the artifact", text)

    build_ok = bool(build_section) and bool(stage_section)
    if not build_section:
        fail("could not locate 'Build the binding' step in prebuild.yml")
    if not stage_section:
        fail("could not locate 'Stage the artifact' step in prebuild.yml")
    if build_ok:
        manifest = _re.search(r"--manifest-path\s+(\S+)", build_section)
        if not manifest:
            fail("Build step does not pass --manifest-path; cannot verify stage paths")
            build_ok = False
        else:
            build_target = os.path.join(os.path.dirname(manifest.group(1)), "target")
            if "cd " in build_section:
                fail("Build step changes directory; stage copy source may not match cargo's target dir")
                build_ok = False
            artifacts = _re.findall(r'artifact="([^"]+)"', stage_section)
            if not artifacts:
                fail("Stage step defines no artifact= copy source")
                build_ok = False
            else:
                bad = [a for a in artifacts if not a.startswith(build_target + "/")]
                if bad:
                    fail(f"Stage copy sources {bad} are not under build target dir {build_target}")
                    build_ok = False
    if build_ok:
        manifest = _re.search(r"--manifest-path\s+(\S+)", build_section)
        build_target = os.path.join(os.path.dirname(manifest.group(1)), "target")
        ok(
            f"Build target dir {build_target} and Stage copy sources agree: no `cd`, "
            f"{len(artifacts)} artifact(s) under cargo target dir"
        )

    text = WORKFLOW.read_text(encoding="utf-8")
    code_lines = [
        line for line in text.splitlines()
        if not line.lstrip().startswith("#")
    ]
    for forbidden in ("npm publish", "napi publish", "NPM_TOKEN", "NPM_AUTH_TOKEN"):
        if any(forbidden in line for line in code_lines):
            fail(f"workflow contains forbidden token: {forbidden}")
    if not any(forbidden in line for line in code_lines for forbidden in ("npm publish", "napi publish", "NPM_TOKEN", "NPM_AUTH_TOKEN")):
        ok("workflow never publishes and needs no registry token")

    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
        return 1
    print(f"ALL OK ({len(EXPECTED_TRIPLES)} triples, package + matrix in sync)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
