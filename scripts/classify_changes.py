#!/usr/bin/env python3
"""Classify changed repository paths for path-aware CI gating.

On a pull request the changed paths come from ``git diff base...head``. Every
other event is a full run: both ``code`` and ``deps`` are true. The classifier
is fail-safe: unknown paths are code, an empty diff still runs the code matrix,
and a diff that cannot be computed falls back to a full run.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys
from collections.abc import Iterable

ROOT = pathlib.Path(__file__).resolve().parent.parent

TOP_LEVEL_MARKDOWN = frozenset({
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "GLOSSARY.md",
})
DOCUMENTATION_EXACT = frozenset({
    "LICENSE",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/CODEOWNERS",
})
DOCUMENTATION_PREFIXES = (
    "docs/",
    "public/",  # README/site images; not packaged in the wheel or sdist
    ".github/ISSUE_TEMPLATE/",
)
DEPENDENCY_FILES = frozenset({
    "pyproject.toml",
    "uv.lock",
    "Cargo.toml",
    "Cargo.lock",
    "package.json",
    "package-lock.json",
})


def _normalise(path: str) -> str:
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path


def is_docs_only(path: str) -> bool:
    """Return true when a path is documentation, not buildable code."""
    candidate = _normalise(path)
    if not candidate:
        return False
    if candidate in DOCUMENTATION_EXACT or candidate in TOP_LEVEL_MARKDOWN:
        return True
    if "/" not in candidate and candidate.endswith(".md"):
        return True
    return candidate.startswith(DOCUMENTATION_PREFIXES)


def needs_dependency_review(path: str) -> bool:
    """Return true when a path is a dependency manifest or lock file."""
    candidate = _normalise(path)
    name = pathlib.PurePosixPath(candidate).name
    if name in DEPENDENCY_FILES:
        return True
    return name.startswith("requirements") and name.endswith(".txt")


def classify(paths: Iterable[str]) -> dict[str, bool]:
    """Classify changed paths into the code and dependency-review gates."""
    changed = [path for path in (_normalise(item) for item in paths) if path]
    if not changed:
        return {"code": True, "deps": False}
    return {
        "code": any(not is_docs_only(path) for path in changed),
        "deps": any(needs_dependency_review(path) for path in changed),
    }


def changed_paths(base: str, head: str, root: pathlib.Path = ROOT) -> list[str]:
    completed = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def write_outputs(outputs: dict[str, bool], github_output: str) -> None:
    lines = [
        f"{key}={'true' if value else 'false'}"
        for key, value in outputs.items()
    ]
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
    for line in lines:
        print(line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--event",
        default=os.environ.get("GITHUB_EVENT_NAME", ""),
        help="GitHub event name; only pull_request computes a diff",
    )
    parser.add_argument("--base", default="", help="pull request base commit")
    parser.add_argument("--head", default="", help="pull request head commit")
    parser.add_argument("--root", type=pathlib.Path, default=ROOT,
                        help="repository checkout to diff")
    parser.add_argument("--github-output", default="", help="GitHub Actions output file")
    args = parser.parse_args(argv)

    if args.event != "pull_request":
        print(f"non-pull-request event {args.event!r}: full run")
        write_outputs({"code": True, "deps": True}, args.github_output)
        return 0

    if not args.base or not args.head:
        print("warning: pull request base/head commit missing; full run", file=sys.stderr)
        write_outputs({"code": True, "deps": True}, args.github_output)
        return 0

    try:
        paths = changed_paths(args.base, args.head, args.root)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"warning: could not diff {args.base}...{args.head}: {exc}; full run",
              file=sys.stderr)
        write_outputs({"code": True, "deps": True}, args.github_output)
        return 0

    result = classify(paths)
    print(f"changed paths: {len(paths)}")
    for path in paths:
        print(f"  {path}")
    write_outputs(result, args.github_output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
