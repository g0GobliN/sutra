"""Compiled plan helpers backing :func:`sutra.engine.compress`.

The extension is required: ``engine.py`` fails clearly when this package or its
compiled module is missing. Python owns orchestration; these helpers own the
plain/traceback elision plan, shape/cut, salient middle and repeat collapsing.
"""

from . import _native

compress_plain = _native.compress_plain
compress_traceback = getattr(_native, "compress_traceback", None)
elide_middle = _native.elide_middle
salient_middle = _native.salient_middle
shape = _native.shape
cut_line = _native.cut_line
preview_salient = _native.preview_salient
collapse_repeats = _native.collapse_repeats
version = _native.version

__all__ = [
    "compress_plain", "compress_traceback", "elide_middle", "salient_middle",
    "shape", "cut_line", "preview_salient", "collapse_repeats", "version",
]
