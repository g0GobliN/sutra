"""Compiled plan helpers backing :func:`sutra.engine.compress`.

The extension is optional: ``engine.py`` imports this package lazily and keeps
the pure-Python plan when the compiled module is absent or declines a payload
(anything it cannot reproduce byte-for-byte).
"""

from . import _native

compress_plain = _native.compress_plain
elide_middle = _native.elide_middle
version = _native.version

__all__ = ["compress_plain", "elide_middle", "version"]
