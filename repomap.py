"""A bounded, deterministic map of what already exists in a repository.

Reusing an existing helper is only cheap when finding it does not cost a search.
A repository map builds that index in-process: list tracked source files, pull the
top-level definitions out with a regex per language, and print one line per
folder inside a character budget, listing shared code first when the budget is
tight.

``sutra map`` is that technique, kept dependency-free: standard library only, in-process, and honest about its limits (a regex is not a parser, so
nested and dynamic definitions are missed).

The map is advisory. It is never used to decide what SUTRA may drop, and it
does not read file contents into the model by itself: the caller prints it or
ignores it.

Repository contents are untrusted input: the scanner only reads regular files
inside the given root (never symlinks, special files or oversized files), drops
path components that are not plain allowlisted names, and caps folder names,
definition names, line length and traversal work so a hostile checkout cannot
inject control characters or unbounded text into the map.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

SOURCE_SUFFIXES = {
    ".py": "py", ".pyi": "py",
    ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js",
    ".ts": "js", ".tsx": "js",
    ".go": "go", ".rs": "rs", ".rb": "rb",
    ".java": "jvm", ".kt": "jvm", ".swift": "jvm", ".cs": "jvm", ".php": "jvm",
}
SKIP_DIRS = {
    "node_modules", ".git", "dist", "build", "out", "vendor", "venv", ".venv",
    "__pycache__", "coverage", ".next", "target", "migrations", "fixtures",
    "tests", "test", "__tests__", "spec", "specs",
}
SKIP_FILES = re.compile(
    r"(^|/)(test_[^/]*|[^/]*(_test|\.test|\.spec|\.gen|\.min|\.d)\.[a-z]+)$")
SHARED = re.compile(
    r"(util|helper|lib|common|shared|service|component|hook|core|model|schema|api)",
    re.IGNORECASE)
DEFAULT_BUDGET = 2000
MAX_FILES = 4000
MAX_DEPTH = 6
MAX_FILE_BYTES = 512 * 1024
MAX_NAMES_PER_FOLDER = 64
MAX_NAME_CHARS = 64
MAX_FOLDER_SEGMENT = 64
MAX_PATH_SEGMENT = 128
MAX_FOLDER_PATH = 240
MAX_LINE_CHARS = 512
# Bound directory traversal independently of the caller's max_files value.
_MAX_TRAVERSAL_FILES = MAX_FILES * 5
# Folder and file components are plain names, never control characters,
# whitespace, quotes, backticks or prompt text.
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9._-]+$")

_PATTERNS = {
    "py": (re.compile(r"^(?:async\s+)?def\s+([A-Za-z]\w*)", re.MULTILINE),
           re.compile(r"^class\s+([A-Za-z]\w*)", re.MULTILINE)),
    "js": (re.compile(
        r"^export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
        re.MULTILINE),
        re.compile(r"^export\s*\{([^}]*)\}", re.MULTILINE)),
    "go": (re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Z]\w*)", re.MULTILINE),
           re.compile(r"^type\s+([A-Z]\w*)", re.MULTILINE)),
    "rs": (re.compile(
        r"^pub\s+(?:async\s+)?(?:fn|struct|enum|trait|type)\s+(\w+)",
        re.MULTILINE),),
    "rb": (re.compile(r"^\s*(?:def|class|module)\s+([A-Za-z][\w.]*)",
                      re.MULTILINE),),
    "jvm": (re.compile(
        r"^\s*(?:public\s+)?(?:static\s+)?(?:final\s+)?(?:class|interface|enum|record)\s+(\w+)",
        re.MULTILINE),),
}


def _safe_component(name: str, limit: int) -> bool:
    """True when *name* is a plain allowlisted path component."""
    if not name or len(name) > limit or name in (".", ".."):
        return False
    return bool(_SAFE_COMPONENT.fullmatch(name))


def _safe_folder(path: str) -> str | None:
    """Return the display form of a folder path, or None when unsafe."""
    if path == "":
        return "."
    if not isinstance(path, str) or len(path) > MAX_FOLDER_PATH:
        return None
    parts = path.split("/")
    if any(not _safe_component(part, MAX_FOLDER_SEGMENT) for part in parts):
        return None
    return path


def _relative_parts(relative: str) -> list[str] | None:
    """Split a repository-relative path only when every component is safe."""
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        return None
    if relative.startswith("/") or "\\" in relative:
        return None
    parts = relative.split("/")
    if not parts:
        return None
    if any(not _safe_component(part, MAX_FOLDER_SEGMENT) for part in parts[:-1]):
        return None
    if not _safe_component(parts[-1], MAX_PATH_SEGMENT):
        return None
    folder = "/".join(parts[:-1])
    if len(folder) > MAX_FOLDER_PATH:
        return None
    return parts


def _safe_identifier(name: str) -> bool:
    return (
        isinstance(name, str) and bool(name) and len(name) <= MAX_NAME_CHARS
        and name.isprintable() and name.isidentifier()
    )


def _contained_regular(root: Path, parts: list[str]) -> Path | None:
    """Resolve *parts* under *root* without leaving it or following symlinks.

    Every intermediate component must be a real directory and the final one a
    regular file. A symlink anywhere in the path, a special file, or a resolved
    path outside *root* returns None.
    """
    current = root
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode):
            return None
        if index < len(parts) - 1:
            if not stat.S_ISDIR(info.st_mode):
                return None
        elif not stat.S_ISREG(info.st_mode):
            return None
    try:
        resolved = current.resolve()
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved


@dataclass(frozen=True)
class Folder:
    """One folder's definitions, in file order."""

    path: str
    names: tuple[str, ...]
    shared: bool

    def line(self) -> str:
        folder = _safe_folder(self.path)
        if folder is None:
            return ""
        names: list[str] = []
        for name in self.names:
            if not _safe_identifier(name) or name in names:
                continue
            names.append(name)
            if len(names) >= MAX_NAMES_PER_FOLDER:
                break
        text = f"{folder}/: {', '.join(names)}"
        if len(text) > MAX_LINE_CHARS:
            text = text[:MAX_LINE_CHARS - 3] + "..."
        return text


def _git_files(root: Path) -> list[str] | None:
    """Tracked files, or None when this is not a usable git checkout."""
    try:
        completed = subprocess.run(
            ["git", "ls-files", "-z"], cwd=root, capture_output=True,
            timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    entries = completed.stdout.split(b"\0")[:_MAX_TRAVERSAL_FILES]
    return [entry.decode("utf-8", errors="replace") for entry in entries if entry]


def _walk_files(root: Path) -> list[str]:
    found: list[str] = []
    try:
        walker = os.walk(root, onerror=lambda _error: None, followlinks=False)
        for current, directories, files in walker:
            if len(found) >= _MAX_TRAVERSAL_FILES:
                break
            try:
                depth = len(Path(current).relative_to(root).parts)
            except (OSError, ValueError):
                directories[:] = []
                continue
            if depth >= MAX_DEPTH:
                directories[:] = []
                continue
            safe_dirs: list[str] = []
            for name in sorted(directories):
                if name.startswith(".") or name in SKIP_DIRS:
                    continue
                if not _safe_component(name, MAX_FOLDER_SEGMENT):
                    continue
                candidate = Path(current) / name
                try:
                    info = os.lstat(candidate)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    continue
                safe_dirs.append(name)
            directories[:] = safe_dirs
            for name in sorted(files):
                if len(found) >= _MAX_TRAVERSAL_FILES:
                    break
                if not _safe_component(name, MAX_PATH_SEGMENT):
                    continue
                candidate = Path(current) / name
                try:
                    info = os.lstat(candidate)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    continue
                try:
                    relative = candidate.relative_to(root)
                except ValueError:
                    continue
                found.append(str(relative).replace(os.sep, "/"))
    except OSError:
        return found
    return found


def _read_source(path: Path) -> str | None:
    """Read a bounded regular source file, or None when it should be skipped."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            return None
        with open(path, "rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_FILE_BYTES:
        return None
    return data.decode("utf-8", errors="replace")


def _names(path: Path, language: str) -> tuple[str, ...]:
    text = _read_source(path)
    if text is None:
        return ()
    names: list[str] = []
    for pattern in _PATTERNS.get(language, ()):
        for match in pattern.finditer(text):
            captured = match.group(1)
            for part in captured.split(","):
                name = part.strip().split(" as ")[-1].strip()
                name = name.split(".")[-1].strip()
                if (_safe_identifier(name) and name not in names
                        and len(names) < MAX_NAMES_PER_FOLDER):
                    names.append(name)
    return tuple(names)


def build(root: str | Path = ".", *, budget: int = DEFAULT_BUDGET,
          max_files: int = MAX_FILES) -> str:
    """Return a character-budgeted map of top-level definitions by folder."""
    if budget <= 0:
        raise ValueError("budget must be positive")
    try:
        root_path = Path(root).resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        return ""
    try:
        if not root_path.is_dir():
            return ""
    except OSError:
        return ""
    listed = _git_files(root_path)
    if listed is None:
        listed = _walk_files(root_path)
    folders: dict[str, list[str]] = {}
    seen_files = 0
    for relative in listed:
        if seen_files >= max_files:
            break
        if not relative or relative.startswith("."):
            continue
        if SKIP_FILES.search(relative):
            continue
        parts = _relative_parts(relative)
        if parts is None:
            continue
        if any(part in SKIP_DIRS for part in parts[:-1]):
            continue
        suffix = Path(parts[-1]).suffix.lower()
        language = SOURCE_SUFFIXES.get(suffix)
        if language is None:
            continue
        file_path = _contained_regular(root_path, parts)
        if file_path is None:
            continue
        names = _names(file_path, language)
        if not names:
            continue
        seen_files += 1
        folder = "/".join(parts[:-1])
        if _safe_folder(folder) is None:
            continue
        entry = folders.setdefault(folder, [])
        for name in names:
            if len(entry) >= MAX_NAMES_PER_FOLDER:
                break
            if name not in entry:
                entry.append(name)

    ordered = sorted(
        (Folder(folder, tuple(names), bool(SHARED.search(folder)))
         for folder, names in folders.items()),
        key=lambda entry: (not entry.shared, entry.path))

    lines: list[str] = []
    used = 0
    truncated = False
    for folder in ordered:
        line = folder.line()
        if not line:
            continue
        if used + len(line) + 1 > budget:
            truncated = True
            break
        lines.append(line)
        used += len(line) + 1
    if truncated:
        note = f"... map truncated at {budget} characters"
        if used + len(note) + 1 <= budget:
            lines.append(note)
    return "\n".join(lines)


def build_lines(root: str | Path = ".", *, budget: int = DEFAULT_BUDGET,
                max_files: int = MAX_FILES) -> list[str]:
    """Same as :func:`build`, but as lines (useful for tests and JSON output)."""
    text = build(root, budget=budget, max_files=max_files)
    return text.splitlines() if text else []


__all__ = [
    "DEFAULT_BUDGET",
    "Folder",
    "MAX_FILE_BYTES",
    "MAX_FOLDER_SEGMENT",
    "MAX_LINE_CHARS",
    "MAX_NAMES_PER_FOLDER",
    "build",
    "build_lines",
]
