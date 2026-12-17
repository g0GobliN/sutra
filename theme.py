"""SUTRA's shared terminal theme: palette, style roles and border family.

This module is the single source of truth for the indigo field, parchment ink,
brass accent and muted shadow used by both the terminal dashboard (``tui.py``)
and the human-facing CLI output (``ui.py``). Colour capability detection lives
here too, so every SUTRA surface degrades the same way: true colour when the
console advertises it, 256-colour otherwise, and no escapes when colour is not
allowed.
"""

from __future__ import annotations

import os

# The box-drawing family shared by the TUI frame and CLI panels.
BORDER = {
    "top": ("┌", "┬", "┐"), "mid": ("├", "┼", "┤"),
    "bottom": ("└", "┴", "┘"), "hline": "─", "vline": "│",
}

# The same three roles as the SUTRA mark: indigo field, parchment ink, brass.
PALETTE_TRUE = {"bg": "48;2;25;25;47",      # indigo field
                "ink": "38;2;236;229;205",   # parchment
                "brass": "38;2;214;178;94",  # the ring
                "muted": "38;2;128;123;152"}  # the tablet's shadow
# The closest a 256-colour console gets: midnight navy, pale wheat, brass.
PALETTE_256 = {"bg": "48;5;17", "ink": "38;5;230",
               "brass": "38;5;179", "muted": "38;5;103"}


def truecolour() -> bool:
    """Only when the console says it can mix the mark's own colours."""
    colourterm = str(os.environ.get("COLORTERM", "")).lower()
    term = str(os.environ.get("TERM", "")).lower()
    return ("truecolor" in colourterm or "24bit" in colourterm
            or "truecolor" in term)


def palette() -> dict[str, str]:
    return PALETTE_TRUE if truecolour() else PALETTE_256


def colours_allowed(no_color: bool = False) -> bool:
    if no_color or os.environ.get("NO_COLOR"):
        return False
    if str(os.environ.get("TERM", "")).lower() in ("dumb", ""):
        return os.name == "nt"  # a Windows console with VT enabled handles them
    return True


class Styler:
    """Indigo field, parchment ink, brass accent — off when colour is."""

    def __init__(self, enabled: bool, colours: dict[str, str] | None = None):
        self.enabled = enabled
        self.colours = colours if colours is not None else palette()

    def paint(self, text: str, role: str = "ink", *, bold: bool = False,
              dim: bool = False) -> str:
        if not self.enabled:
            return text
        codes = ["0"] + (["1"] if bold else []) + (["2"] if dim else [])
        codes.extend([self.colours[role], self.colours["bg"]])
        return "\x1b[" + ";".join(codes) + "m" + text + self.base()

    def base(self) -> str:
        """Ink on the field: what an unstyled character gets, and the restore."""
        if not self.enabled:
            return ""
        return f"\x1b[0;{self.colours['ink']};{self.colours['bg']}m"

    def title(self, text: str) -> str:
        return self.paint(text, "brass", bold=True)

    def accent(self, text: str) -> str:
        return self.paint(text, "brass")

    def dim(self, text: str) -> str:
        return self.paint(text, "muted")

    def frame(self, text: str) -> str:
        return self.paint(text, "muted")

    def selected(self, text: str) -> str:
        return self.paint(text, "brass", bold=True)


def fit(text: str, width: int) -> str:
    """Exactly ``width`` columns, cut if it is longer."""
    if width <= 0:
        return ""
    return text[:width].ljust(width)


__all__ = [
    "BORDER",
    "PALETTE_TRUE",
    "PALETTE_256",
    "Styler",
    "colours_allowed",
    "fit",
    "palette",
    "truecolour",
]
