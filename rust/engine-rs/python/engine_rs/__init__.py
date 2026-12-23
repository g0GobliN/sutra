"""Compiled helpers backing :mod:`sutra.engine`.

The extension is required: ``engine.py`` fails clearly when this package or its
compiled module is missing. It owns patch/log detection, formatting strategies,
preservation, canonical JSON and run-collapse helpers.
"""

from . import _native

looks_like_patch = _native.looks_like_patch
plan_balanced = _native.plan_balanced
format_strategy = getattr(_native, "format_strategy", None)
looks_like_test_or_log = getattr(_native, "looks_like_test_or_log", None)
canonical_json_len = getattr(_native, "canonical_json_len", None)
canonical_json_sha256 = getattr(_native, "canonical_json_sha256", None)
canonical_json_text = getattr(_native, "canonical_json_text", None)
collapse_runs = getattr(_native, "collapse_runs", None)
preserved = getattr(_native, "preserved", None)
version = _native.version

__all__ = ["looks_like_patch", "plan_balanced", "format_strategy", "looks_like_test_or_log", "canonical_json_len", "canonical_json_sha256", "canonical_json_text", "collapse_runs", "preserved", "version"]
