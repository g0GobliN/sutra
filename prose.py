"""Deterministic, preserve-gated prose compaction for request-wide layers.

This helper reuses the conservative phrase table in ``language.py`` and adds a
small set of exact, deterministic cleanups (duplicate sentences/lines, filler
openers, excess whitespace). It never calls a model, never rewrites code-like
lines or fenced blocks, and accepts a candidate only when
``preserve.preservation_ok(original, candidate)`` passes.
"""

from __future__ import annotations

import logging
import re

from . import language, preserve

logger = logging.getLogger(__name__)

_FENCE = ("```", "~~~")
_MARKER_PREFIX = "[sutra:"
_CODE_HINTS = ('"', "'", "`", "${", "{{", "}}", "{", "}", ";", "=", "\t", "->", "::")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_MIN_DUPLICATE_SENTENCE = 32

_FILLERS = (
    (re.compile(r"(?<![\w-])as a reminder,\s*", re.IGNORECASE), ""),
    (re.compile(r"(?<![\w-])in other words,\s*", re.IGNORECASE), ""),
    (re.compile(r"(?<![\w-])simply put,\s*", re.IGNORECASE), ""),
    (re.compile(r"(?<![\w-])it is worth noting that\s+", re.IGNORECASE), ""),
    (re.compile(r"(?<![\w-])needless to say,\s*", re.IGNORECASE), ""),
    (re.compile(r"(?<![\w-])for what it'?s worth,\s*", re.IGNORECASE), ""),
    (re.compile(r"(?<![\w-])at the end of the day,\s*", re.IGNORECASE), ""),
)


def _squeeze(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _dedupe_sentences(text: str, *, min_len: int = _MIN_DUPLICATE_SENTENCE) -> str:
    parts = _SENTENCE_SPLIT.split(text)
    if len(parts) < 2:
        return text
    seen: set[str] = set()
    kept: list[str] = []
    for sentence in parts:
        key = sentence.strip()
        if len(key) >= min_len and key in seen:
            continue
        if len(key) >= min_len:
            seen.add(key)
        kept.append(sentence)
    return " ".join(kept)


def _dedupe_lines(lines: list[str]) -> list[str]:
    out: list[str] = []
    previous = None
    for line in lines:
        key = line.strip()
        if key and key == previous:
            continue
        out.append(line)
        previous = key
    return out


def _line_is_protected(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith(_MARKER_PREFIX) or stripped[:3] in _FENCE:
        return True
    return any(hint in line for hint in _CODE_HINTS)


def _phrase_clean(line: str) -> str:
    out = line
    for pattern, replacement in _FILLERS:
        out = pattern.sub(replacement, out)
    out = _dedupe_sentences(out)
    return _squeeze(out)


def terse_line(line: str, *, level: str = "balanced") -> str:
    """Compact one prose line; protected/code-like lines are returned as-is."""
    if not isinstance(line, str) or not line.strip():
        return line
    if _line_is_protected(line):
        return line
    min_len = 32 if level != "beast" else 24
    stripped = line.strip(" ")
    indent = line[: len(line) - len(line.lstrip(" "))]
    try:
        out = language.compress_text(stripped)
    except Exception:
        return line
    if not isinstance(out, str) or not out:
        return line
    out = _phrase_clean(out)
    out = _dedupe_sentences(out, min_len=min_len)
    if not out.strip():
        return line
    if stripped[:1].isupper() and out[:1].islower():
        out = out[:1].upper() + out[1:]
    return indent + out


def compact_text(text: str, *, level: str = "balanced") -> str:
    """Deterministically shorten prose while preserving protected spans."""
    if not isinstance(text, str) or not text.strip():
        return text
    try:
        lines: list[str] = []
        fence: str | None = None
        for line in text.split("\n"):
            stripped = line.strip()
            marker = stripped[:3]
            if fence is None and marker in _FENCE:
                fence = marker
                lines.append(line)
                continue
            if fence is not None:
                lines.append(line)
                if stripped.startswith(fence):
                    fence = None
                continue
            lines.append(terse_line(line, level=level))
        candidate = "\n".join(_dedupe_lines(lines))
        candidate = _squeeze(candidate)
        if not candidate or candidate == text:
            return text
        if len(candidate.encode("utf-8")) >= len(text.encode("utf-8")):
            return text
        ok, _ = preserve.preservation_ok(text, candidate)
        return candidate if ok else text
    except Exception:
        logger.debug("sutra: prose compaction failed; keeping original", exc_info=True)
        return text


def compact_instructions(text: str, *, level: str = "balanced") -> str:
    """Compact system/developer instruction prose under the same preserve gate."""
    return compact_text(text, level=level)


def compact_tool_description(text: str, *, level: str = "balanced") -> str:
    """Compact one tool description; schemas/names are handled by the caller."""
    if not isinstance(text, str) or not text.strip():
        return text
    try:
        lines: list[str] = []
        fence: str | None = None
        for line in text.split("\n"):
            stripped = line.strip()
            marker = stripped[:3]
            if fence is None and marker in _FENCE:
                fence = marker
                lines.append(line)
                continue
            if fence is not None:
                lines.append(line)
                if stripped.startswith(fence):
                    fence = None
                continue
            if any(hint in line for hint in ("${", "{{", "}}")) or "`" in line:
                lines.append(line)
                continue
            out = language.compress_tool_description(line, ) if hasattr(language, "compress_tool_description") else line
            if "`" in line or any(hint in line for hint in ("${", "{{", "}}")):
                lines.append(line)
            else:
                lines.append(terse_line(out, level=level) if out else line)
        candidate = "\n".join(_dedupe_lines(lines))
        candidate = _squeeze(candidate)
        if not candidate or candidate == text:
            return text
        if len(candidate.encode("utf-8")) >= len(text.encode("utf-8")):
            return text
        ok, _ = preserve.preservation_ok(text, candidate)
        return candidate if ok else text
    except Exception:
        logger.debug("sutra: tool description compaction failed; keeping original", exc_info=True)
        return text


__all__ = ["compact_text", "compact_instructions", "compact_tool_description", "terse_line"]
