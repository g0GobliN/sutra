"""Compiled line scanner backing :func:`sutra.parsers.find`.

The extension is optional: ``parsers.py`` imports this package lazily and
falls back to the pure-Python detectors when the compiled module is absent.
"""

from . import _native

find = _native.find
compiler_lines = getattr(_native, "compiler_lines", None)
word_in = _native.word_in
parser_order = _native.parser_order
version = _native.version

__all__ = ["find", "compiler_lines", "word_in", "parser_order", "version"]
