#!/usr/bin/env python3
"""Check that relative links in Markdown files resolve to existing paths."""

from __future__ import annotations

import argparse
import pathlib
import re
import sys
from urllib.parse import unquote

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKIP_DIRECTORIES = frozenset({
    ".git",
    ".venv",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".hypothesis",
    "venv",
    "node_modules",
    "target",
    "dist",
    "build",
    "__pycache__",
})
LINK = re.compile(
    r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)"
)
REFERENCE = re.compile(
    r"^\s*\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+[\"'].*[\"'])?\s*$"
)
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _strip_code(text: str) -> str:
    kept: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        match = FENCE.match(line)
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            continue
        if fence is None:
            kept.append(line)
    without_fences = "\n".join(kept)
    return re.sub(r"`+[^`\n]*`+", "", without_fences)


def relative_links(text: str) -> list[str]:
    """Return relative link targets found in Markdown text."""
    cleaned = _strip_code(text)
    targets: list[str] = []
    for match in LINK.finditer(cleaned):
        target = match.group(1).strip()
        if target and not target.startswith(("#", "//")) and not SCHEME.match(target):
            targets.append(target)
    for line in cleaned.splitlines():
        match = REFERENCE.match(line)
        if not match:
            continue
        target = match.group(1).strip()
        if target and not target.startswith(("#", "//")) and not SCHEME.match(target):
            targets.append(target)
    return targets


def broken_links(path: pathlib.Path, root: pathlib.Path) -> list[tuple[str, str]]:
    """Return ``(source, target)`` pairs whose relative target does not exist."""
    problems: list[tuple[str, str]] = []
    text = path.read_text(encoding="utf-8")
    for target in relative_links(text):
        location = unquote(target.split("#", 1)[0].split("?", 1)[0])
        if not location:
            continue
        if location.startswith("/"):
            target_path = (root / location.lstrip("/")).resolve()
        else:
            target_path = (path.parent / location).resolve()
        if not target_path.exists():
            problems.append((str(path.relative_to(root)), target))
    return problems


def markdown_files(root: pathlib.Path) -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for path in sorted(root.rglob("*.md")):
        relative = path.relative_to(root)
        if any(part in SKIP_DIRECTORIES for part in relative.parts):
            continue
        if path.is_file():
            files.append(path)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "root",
        nargs="?",
        type=pathlib.Path,
        default=ROOT,
        help="repository root to check (defaults to this checkout)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    files = markdown_files(root)
    problems: list[tuple[str, str]] = []
    for path in files:
        problems.extend(broken_links(path, root))
    if problems:
        for source, target in problems:
            print(f"FAIL {source}: broken relative link {target!r}", file=sys.stderr)
        return 1
    print(f"OK   docs: checked {len(files)} Markdown files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
