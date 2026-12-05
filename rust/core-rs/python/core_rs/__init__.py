"""Compiled plan helpers backing :func:`sutra.engine._elide_middle`.

The extension is optional: ``engine.py`` imports this package lazily and keeps
the pure-Python elision when the compiled module is absent or declines a
payload (anything it cannot reproduce byte-for-byte).
"""

from . import _native

elide_middle = _native.elide_middle
version = _native.version

__all__ = ["elide_middle", "version"]
