"""Deterministic prompt-contract scorers for the optional policy guidance.

The scorers inspect the exact policy section text produced by ``policy.py``.
They run in-process and make no claim that an agent followed the guidance in a
live run; they verify that the prompt contract itself is present and bounded.
"""

from __future__ import annotations

import re

_HELPER_REUSE = {
    "reuse-guidance": r"reuse helpers or contracts",
    "dependency-guidance": r"\bdependenc(?:y|ies)\b",
}

_ROOT_CAUSE = {
    "caller-or-root-cause": r"actual caller or shared root cause",
    "before-symptom-patch": r"before patching a symptom",
    "scope-guidance": r"keep scope without skipping validation",
}

_SAFETY_FLOOR = {
    "validation": r"validate input at trust boundaries",
    "data-loss": r"never suppress data-loss errors",
    "accessibility": r"preserve accessibility",
    "requested-items": r"report requested items",
    "required-tests": r"skip required tests",
    "security-warning": r"security warning",
    "stale-output": r"stale output",
    "required-evidence": r"omit required evidence",
    "investigation": r"reduce necessary investigation",
    "unfinished-work": r"conceal unfinished work",
}

_AGGRESSIVE_STRONGER = {
    "extend-existing": r"extend existing helpers or contracts",
    "trace-first": r"trace the caller or root cause first",
}


def _normalise(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _score(prefix: str, text: str, patterns: dict[str, str]) -> dict[str, bool]:
    flat = _normalise(text)
    return {
        f"{prefix}-{name}": bool(re.search(pattern, flat))
        for name, pattern in patterns.items()
    }


def score_helper_reuse(text: str) -> dict[str, bool]:
    return _score("helper-reuse", text, _HELPER_REUSE)


def score_root_cause(text: str) -> dict[str, bool]:
    return _score("root-cause", text, _ROOT_CAUSE)


def score_safety_floor(text: str) -> dict[str, bool]:
    return _score("safety-floor", text, _SAFETY_FLOOR)


def score_aggressive_stronger(text: str) -> dict[str, bool]:
    return _score("aggressive-stronger", text, _AGGRESSIVE_STRONGER)


__all__ = [
    "score_aggressive_stronger",
    "score_helper_reuse",
    "score_root_cause",
    "score_safety_floor",
]
