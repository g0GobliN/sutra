"""Compiled line scanner backing :func:`sutra.parsers.find`.

The extension is required: ``parsers.py`` fails clearly when this package or
its compiled module is missing. It owns legacy parser detection, compiler line
selection and the generated word-boundary check.
"""

from . import _native

find = _native.find
compiler_lines = getattr(_native, "compiler_lines", None)
word_in = _native.word_in
parser_order = _native.parser_order
version = _native.version

__all__ = ["find", "compiler_lines", "word_in", "parser_order", "version"]
