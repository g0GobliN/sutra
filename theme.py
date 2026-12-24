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

# The SUTRA mark: indigo field, parchment ink, brass accent and muted shadow,
# plus semantic state roles. Muted is lifted from #807B98 (4.26:1) to #8E89A6
# (5.14:1 on the indigo field) so secondary text meets WCAG AA 4.5:1.
PALETTE_TRUE = {"bg": "48;2;25;25;47",      # indigo field #19192F
                "ink": "38;2;236;229;205",   # parchment #ECE5CD
                "brass": "38;2;214;178;94",  # the ring #D6B25E
                "muted": "38;2;142;137;166",  # tablet shadow #8E89A6
                "success": "38;2;123;216;143",  # #7BD88F
                "warning": "38;2;242;193;78",   # #F2C14E
                "error": "38;2;255;123;114",    # #FF7B72
                "info": "38;2;139;213;232"}     # #8BD5E8
# The closest a 256-colour console gets: midnight navy, pale wheat, brass.
PALETTE_256 = {"bg": "48;5;17", "ink": "38;5;230",
               "brass": "38;5;179", "muted": "38;5;103",
               "success": "38;5;114", "warning": "38;5;221",
               "error": "38;5;203", "info": "38;5;117"}

# Light theme: parchment field, dark ink, dark brass; same semantic roles.
PALETTE_LIGHT_TRUE = {"bg": "48;2;244;239;227",  # #F4EFE3
                      "ink": "38;2;30;28;42",      # #1E1C2A
                      "brass": "38;2;122;91;18",   # #7A5B12
                      "muted": "38;2;93;90;112",   # #5D5A70
                      "success": "38;2;27;107;58",  # #1B6B3A
                      "warning": "38;2;138;90;0",   # #8A5A00
                      "error": "38;2;163;38;27",    # #A3261B
                      "info": "38;2;30;82;112"}
PALETTE_LIGHT_256 = {"bg": "48;5;230", "ink": "38;5;235",
                     "brass": "38;5;94", "muted": "38;5;240",
                     "success": "38;5;22", "warning": "38;5;130",
                     "error": "38;5;124", "info": "38;5;23"}

# ANSI: the terminal's own 16-colour palette owns contrast; no field paint.
PALETTE_ANSI = {"bg": "49", "ink": "39", "brass": "33", "muted": "90",
                "success": "32", "warning": "33", "error": "31", "info": "36"}
# Mono: attributes only (bold/dim), default foreground and background.
PALETTE_MONO = {"bg": "49", "ink": "39", "brass": "39", "muted": "39",
                "success": "39", "warning": "39", "error": "39", "info": "39"}


def truecolour() -> bool:
    """Only when the console says it can mix the mark's own colours."""
    colourterm = str(os.environ.get("COLORTERM", "")).lower()
    term = str(os.environ.get("TERM", "")).lower()
    return ("truecolor" in colourterm or "24bit" in colourterm
            or "truecolor" in term)


def palette() -> dict[str, str]:
    return PALETTE_TRUE if truecolour() else PALETTE_256


def palette_for(theme: str = "dark",
                use_truecolour: bool | None = None) -> dict[str, str]:
    """Palette for a resolved theme name (dark, light, ansi or mono)."""
    name = str(theme or "dark").strip().lower()
    if name == "ansi":
        return PALETTE_ANSI
    if name == "mono":
        return PALETTE_MONO
    use_true = truecolour() if use_truecolour is None else bool(use_truecolour)
    if name == "light":
        return PALETTE_LIGHT_TRUE if use_true else PALETTE_LIGHT_256
    return PALETTE_TRUE if use_true else PALETTE_256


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

    def semantic(self, text: str, role: str) -> str:
        return self.paint(text, role if role in self.colours else "ink")


def fit(text: str, width: int) -> str:
    """Exactly ``width`` columns, cut if it is longer."""
    if width <= 0:
        return ""
    return text[:width].ljust(width)


__all__ = [
    "BORDER",
    "PALETTE_TRUE",
    "PALETTE_256",
    "PALETTE_LIGHT_TRUE",
    "PALETTE_LIGHT_256",
    "PALETTE_ANSI",
    "PALETTE_MONO",
    "palette_for",
    "Styler",
    "colours_allowed",
    "fit",
    "palette",
    "truecolour",
]
