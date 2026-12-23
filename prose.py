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
    """Collapse horizontal whitespace in one unprotected prose line."""
    return re.sub(r"[ \t]{2,}", " ", text)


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


def _dedupe_prose_lines(lines: list[str], protected: list[bool]) -> list[str]:
    """Drop only consecutive duplicate unprotected non-empty prose lines."""
    out: list[str] = []
    previous = None
    previous_prose = False
    for line, is_protected in zip(lines, protected):
        key = line.strip()
        if is_protected or not key:
            out.append(line)
            previous = None
            previous_prose = False
            continue
        if previous_prose and key == previous:
            continue
        out.append(line)
        previous = key
        previous_prose = True
    return out


def _line_is_protected(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith(_MARKER_PREFIX) or stripped[:3] in _FENCE:
        return True
    if stripped.startswith(">"):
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


def _native_prose(name: str):
    """The compiled helper when the optional extension is loaded, else None."""
    native = getattr(language, "_RUST_LANGUAGE", None)
    return getattr(native, name, None) if native is not None else None


def compact_text(text: str, *, level: str = "balanced") -> str:
    """Deterministically shorten prose while preserving protected spans."""
    if not isinstance(text, str) or not text.strip():
        return text
    native = _native_prose("compact_prose")
    if native is not None:
        try:
            rewritten = native(text, level=level)
        except Exception:
            logger.debug("sutra: native prose compaction failed; using Python",
                         exc_info=True)
        else:
            if rewritten is not None:
                return rewritten
    return _compact_text_python(text, level=level)


def _compact_text_python(text: str, *, level: str = "balanced") -> str:
    if not isinstance(text, str) or not text.strip():
        return text
    try:
        lines: list[str] = []
        protected: list[bool] = []
        fence: str | None = None
        for line in text.split("\n"):
            stripped = line.strip()
            marker = stripped[:3]
            if fence is None and marker in _FENCE:
                fence = marker
                lines.append(line)
                protected.append(True)
                continue
            if fence is not None:
                lines.append(line)
                protected.append(True)
                if stripped.startswith(fence):
                    fence = None
                continue
            if _line_is_protected(line):
                lines.append(line)
                protected.append(True)
                continue
            lines.append(terse_line(line, level=level))
            protected.append(False)
        candidate = "\n".join(_dedupe_prose_lines(lines, protected))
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
    native = _native_prose("compact_prose_tool_description")
    if native is not None:
        try:
            rewritten = native(text, level=level)
        except Exception:
            logger.debug("sutra: native tool-description compaction failed; "
                         "using Python", exc_info=True)
        else:
            if rewritten is not None:
                return rewritten
    return _compact_tool_description_python(text, level=level)


def _compact_tool_description_python(text: str, *, level: str = "balanced") -> str:
    if not isinstance(text, str) or not text.strip():
        return text
    try:
        lines: list[str] = []
        protected: list[bool] = []
        fence: str | None = None
        for line in text.split("\n"):
            stripped = line.strip()
            marker = stripped[:3]
            if fence is None and marker in _FENCE:
                fence = marker
                lines.append(line)
                protected.append(True)
                continue
            if fence is not None:
                lines.append(line)
                protected.append(True)
                if stripped.startswith(fence):
                    fence = None
                continue
            if _line_is_protected(line):
                lines.append(line)
                protected.append(True)
                continue
            out = (language.compress_tool_description(line)
                   if hasattr(language, "compress_tool_description") else line)
            if not isinstance(out, str) or not out:
                out = line
            if _line_is_protected(out):
                lines.append(out)
            else:
                lines.append(terse_line(out, level=level))
            protected.append(False)
        candidate = "\n".join(_dedupe_prose_lines(lines, protected))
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
