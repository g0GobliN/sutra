"""Compiled helpers backing :mod:`sutra.engine`.

The extension is optional: ``engine.py`` imports this package lazily and falls
back to the pure-Python implementation when the compiled module is absent.
"""

from . import _native

looks_like_patch = _native.looks_like_patch
plan_balanced = _native.plan_balanced
format_strategy = getattr(_native, "format_strategy", None)
looks_like_test_or_log = getattr(_native, "looks_like_test_or_log", None)
preserved = getattr(_native, "preserved", None)
version = _native.version

__all__ = ["looks_like_patch", "plan_balanced", "format_strategy", "looks_like_test_or_log", "preserved", "version"]
