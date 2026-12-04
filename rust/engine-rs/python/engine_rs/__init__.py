"""Compiled helpers backing :mod:`sutra.engine`.

The extension is optional: ``engine.py`` imports this package lazily and falls
back to the pure-Python implementation when the compiled module is absent.
"""

from . import _native

looks_like_patch = _native.looks_like_patch
version = _native.version

__all__ = ["looks_like_patch", "version"]
