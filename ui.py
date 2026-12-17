"""SUTRA CLI — Humanized user interface module.

Provides rich, GUI-like text output for CLI commands:
- Progress indicators with step counters and checkmarks
- Color-coded status icons (✓ ✗ ⚠ →)
- Summary panels at command completion
- Friendly, actionable error messages (no raw tracebacks)
- Inline next-step suggestions
- TTY-aware: degrades gracefully when colors are unavailable

Human-facing output uses the shared SUTRA theme (indigo field, parchment ink,
brass accent, muted frame) on a colour-capable terminal. Pipes, ``NO_COLOR``,
``TERM=dumb`` and JSON output stay plain text with no escape sequences.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Sequence

import json
import logging
import os
import sys

from .theme import (
    BORDER,
    PALETTE_256 as PALETTE_256,
    PALETTE_TRUE as PALETTE_TRUE,
    Styler,
    colours_allowed,
    fit,
    palette as palette,
    truecolour as truecolour,
)

# --- Theme state and TTY capability ------------------------------------------

logger = logging.getLogger(__name__)

_ACTIVE_STYLER: ContextVar[Styler | None] = ContextVar(
    "sutra_cli_theme", default=None)

_TERMINAL_WRITE_ERRORS = (OSError, ValueError, UnicodeError)


def _write_theme_control(stream, text: str, label: str) -> bool:
    """Write one terminal control sequence and log stream failures.

    Returns True once the text was written, so the caller still attempts the
    matching reset even if flushing the base sequence failed.
    """
    try:
        stream.write(text)
    except _TERMINAL_WRITE_ERRORS as exc:
        logger.debug("sutra: could not write the theme %s sequence: %s",
                     label, exc)
        return False
    try:
        stream.flush()
    except _TERMINAL_WRITE_ERRORS as exc:
        logger.debug("sutra: could not flush the theme %s sequence: %s",
                     label, exc)
    return True


def active_styler() -> Styler | None:
    """The active CLI theme styler, when a theme session is running."""
    return _ACTIVE_STYLER.get()


@contextmanager
def theme_session(stream=None, *, enabled: bool = True):
    """Paint the indigo field for one command and always restore the terminal.

    Styling is enabled only when ``enabled`` is true, the output stream is a
    TTY, colour is allowed (``NO_COLOR``/``TERM=dumb`` rules), and JSON output
    is not requested. The reset runs on normal return, exceptions,
    ``KeyboardInterrupt`` and ``SystemExit`` alike.
    """
    stream = sys.stdout if stream is None else stream
    if not (enabled and not _json_env() and _stream_is_tty(stream)
            and colours_allowed()):
        yield None
        return

    styler = Styler(True)
    token = _ACTIVE_STYLER.set(styler)
    wrote = False
    try:
        wrote = _write_theme_control(stream, styler.base(), "base")
        yield styler
    finally:
        try:
            if wrote:
                _write_theme_control(stream, "\x1b[0m", "reset")
        finally:
            _ACTIVE_STYLER.reset(token)


def _stream_is_tty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _is_tty() -> bool:
    """Return True if stdout is a terminal and colors should be used."""
    return _stream_is_tty(sys.stdout)


def _has_no_color() -> bool:
    """Check if NO_COLOR env var is set."""
    return os.environ.get("NO_COLOR", "") != ""


def _has_force_color() -> bool:
    """Check if FORCE_COLOR env var is set (always use colors)."""
    return os.environ.get("FORCE_COLOR", "") != ""


def _styling(tty: bool | None = None, *, stream=None) -> tuple[Styler | None, bool]:
    """Return ``(styler, owned)`` for one ui call.

    ``owned`` is True when this call created its own styler outside a theme
    session and therefore has to restore the terminal itself.
    """
    if tty is False:
        return None, False
    active = active_styler()
    if active is not None:
        return (active if active.enabled else None), False
    if not colours_allowed():
        return None, False
    target = sys.stdout if stream is None else stream
    if not (_stream_is_tty(target) or _has_force_color()):
        return None, False
    return Styler(True), True


# --- ANSI color codes --------------------------------------------------------

# Legacy colour keys are mapped onto the shared theme's roles in colorize().
_COLORS = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "fg_red": "\033[31m",
    "fg_green": "\033[32m",
    "fg_yellow": "\033[33m",
    "fg_blue": "\033[34m",
    "fg_cyan": "\033[36m",
    "bg_red": "\033[41m",
    "bg_yellow": "\033[43m",
}

_ROLE_ALIASES = {
    "bold": "title", "heading": "title", "title": "title",
    "dim": "muted", "muted": "muted", "frame": "frame", "border": "frame",
    "accent": "accent", "selected": "accent",
    "fg_yellow": "accent", "warning": "accent",
    "fg_green": "success", "success": "success",
    "fg_red": "error", "error": "error", "fail": "error",
    "fg_cyan": "info", "info": "info",
    "fg_blue": "skipped", "skipped": "skipped",
    "bg_red": "error", "bg_yellow": "accent",
}


def _paint_role(style: Styler, text: str, role_key: str) -> str:
    key = str(role_key or "").lower()
    role = _ROLE_ALIASES.get(key)
    if role is None:
        return text
    if role == "title":
        return style.title(text)
    if role == "muted":
        return style.dim(text)
    if role == "frame":
        return style.frame(text)
    if role == "accent":
        return style.accent(text)
    if role in ("success", "error"):
        return style.paint(text, "brass", bold=True)
    if role == "skipped":
        return style.dim(text)
    return style.paint(text, "ink")


# --- Console encoding fallback -------------------------------------------------
#
# Windows consoles frequently report a legacy code page (cp932, cp1252, ...)
# that cannot encode the box-drawing and status glyphs used below. Printing a
# summary must never crash the command, so every line goes through _emit(),
# which substitutes ASCII equivalents when the destination cannot encode the
# text. Values with no faithful ASCII form are replaced, never guessed at.

_ASCII_FALLBACK = str.maketrans({
    "\u250c": "+", "\u2510": "+", "\u2514": "+", "\u2518": "+",
    "\u251c": "+", "\u2524": "+", "\u252c": "+", "\u2534": "+",
    "\u253c": "+", "\u2502": "|", "\u2500": "-",
    "\u2554": "+", "\u2557": "+", "\u255a": "+", "\u255d": "+",
    "\u2560": "+", "\u2563": "+", "\u2566": "+", "\u2569": "+",
    "\u2551": "|", "\u2550": "=", "\u00b7": ".", "\u2022": "-",
    "\u203a": ">", "\u25cf": "*", "\u25b8": ">",
    "\u2713": "OK", "\u2717": "X", "\u26a0": "!", "\u2139": "i",
    "\u2192": ">", "\u27a4": ">", "\u2014": "-", "\u2013": "-",
    "\u0394": "delta", "\u2705": "[ok]", "\u274c": "[x]",
    "\U0001f4cb": "!", "\U0001f4a1": ">", "\U0001f50d": "?",
    "\u23f1": "!", "\u2588": "#", "\u2591": ".",
})

_ENCODING_PROBE = ("\u2713\u2551\u2550\u26a0\u2192\u2705\u27a4"
                   "\u250c\u2502\u2500\u25cf\u25b8\u2022")
_ENCODING_CACHE: dict[str, bool] = {}


def _stream_encodes(stream) -> bool:
    """True when ``stream`` can encode the glyphs this module prints."""
    encoding = getattr(stream, "encoding", None) or ""
    cached = _ENCODING_CACHE.get(encoding)
    if cached is None:
        try:
            _ENCODING_PROBE.encode(encoding or "ascii")
            cached = True
        except (UnicodeEncodeError, LookupError):
            cached = False
        _ENCODING_CACHE[encoding] = cached
    return cached


def _render(text: str, stream) -> str:
    """Return ``text`` as ASCII when ``stream`` cannot encode it."""
    if _stream_encodes(stream):
        return text
    rendered = text.translate(_ASCII_FALLBACK)
    # The table covers the glyphs this CLI prints; a value from a config file
    # or task description can still carry something else. Printing must never
    # raise, so replace whatever the destination still cannot encode.
    encoding = getattr(stream, "encoding", None) or "ascii"
    try:
        rendered.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        rendered = rendered.encode(encoding, "replace").decode(encoding)
    return rendered


def _emit(text: str = "", /, *, file=None, end: str = "\n", flush: bool = False) -> None:
    """Print through the encoding fallback."""
    stream = file if file is not None else sys.stdout
    print(_render(text, stream), end=end, file=stream, flush=flush)


def colorize(text: str, color_key: str) -> str:
    """Wrap text with SUTRA theme styling, respecting TTY/NO_COLOR settings.

    Args:
        text: The text to colorize.
        color_key: A legacy colour key or theme role name.

    Returns:
        Styled text (or plain text if colors are disabled).
    """
    style, owned = _styling(None)
    if style is None:
        return text
    result = _paint_role(style, text, color_key)
    if owned:
        return result + "\x1b[0m"
    return result


_ICONS = {
    "success": "✓", "fail": "✗", "warning": "⚠",
    "skipped": "→", "info": "ℹ",
}


def _icon_styled(style: Styler, status: str) -> str:
    glyph = _ICONS.get(status, "ℹ")
    return _paint_role(style, glyph, status)


def icon(
    status: str,
    /,
    *,
    tty: bool | None = None,
) -> str:
    """Return a status icon with appropriate color.

    Args:
        status: One of 'success', 'fail', 'warning', 'skipped', 'info'.
        tty: Override TTY detection. Defaults to auto-detect.

    Returns:
        Colored icon string (e.g. '\033[32m✓\033[0m' or just '✓').
    """
    base = _ICONS.get(status, "ℹ")
    style, owned = _styling(tty)
    if style is None:
        return base
    result = _icon_styled(style, status)
    if owned:
        result += "\x1b[0m"
    return result


# --- Step progress rendering ---------------------------------------------------


def print_step(
    step: int,
    total: int,
    status: str,
    message: str,
    /,
    *,
    tty: bool | None = None,
) -> None:
    """Render a single progress step line.

    Args:
        step: Current step number (1-indexed).
        total: Total number of steps.
        status: 'success', 'fail', 'warning', 'skipped', or 'info'.
        message: Description of what this step does.
        tty: Override TTY detection.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        glyph = _ICONS.get(status, "ℹ")
        _emit(f"Step {step}/{total}: {message} {glyph}")
        return
    line = (style.title(f"Step {step}/{total}:") + " "
            + style.paint(message, "ink") + " "
            + _icon_styled(style, status))
    if owned:
        line += "\x1b[0m"
    _emit(line)


def print_progress_bar(
    current: int,
    total: int,
    /,
    *,
    label: str = "",
    width: int = 40,
    tty: bool | None = None,
) -> None:
    """Render a simple progress bar (blocks only shown on TTY).

    Args:
        current: Current step (1-indexed).
        total: Total steps.
        label: Optional label to prepend.
        width: Bar width in characters.
        tty: Override TTY detection.
    """
    if _json_env():
        return
    percent = current / total
    pct = percent * 100
    style, owned = _styling(tty)
    if style is not None:
        filled = int(width * percent)
        bar = (style.accent("█" * filled)
               + style.dim("░" * (width - filled)))
        label_text = style.paint(label, "ink") + " " if label else ""
        counts = style.paint(f"{current}/{total} ({pct:.0f}%)", "ink")
        bar_str = f"\r{label_text}[{bar}] {counts}"
        if owned:
            bar_str += "\x1b[0m"
        _emit(bar_str, end="", flush=True)
        return
    if not _is_tty():
        # On non-TTY, just print a simple status line
        _emit(f"\r{label} {current}/{total} ({pct:.0f}%)", end="", flush=True)
        return

    filled = int(width * percent)
    bar = "█" * filled + "░" * (width - filled)
    bar_str = f"\r{label} [{bar}] {current}/{total} ({pct:.0f}%)"
    _emit(bar_str, end="", flush=True)


# --- Summary panel ------------------------------------------------------------


def _summary_counts(success_tty: bool, success: int, failed: int,
                    skipped: int, total: int) -> list[str]:
    if success_tty:
        parts = []
        if success > 0:
            parts.append(f"✓  Steps completed: {success}/{total}")
        if failed > 0:
            parts.append(f"✗  Steps failed: {failed}/{total}")
        if skipped > 0:
            parts.append(f"→  Steps skipped: {skipped}/{total}")
        return parts
    parts = []
    if success > 0:
        parts.append(f"✅  Steps completed: {success}/{total}")
    if failed > 0:
        parts.append(f"❌  Steps failed: {failed}/{total}")
    if skipped > 0:
        parts.append(f"→  Steps skipped: {skipped}/{total}")
    return parts


def _summary_status_line(total: int, success: int, failed: int,
                         skipped: int) -> str:
    if total == 0:
        return "→  No steps to run"
    if success == total and failed == 0 and skipped == 0:
        return "✓  All steps completed successfully"
    if failed == 0 and skipped > 0:
        return f"→  Completed: {success} succeeded, {skipped} skipped"
    if failed == 0:
        return f"→  All steps completed ({success}/{total} steps)"
    if skipped == 0:
        return f"⚠  Installation completed with {failed} error(s)"
    return (f"⚠  Installation completed with {failed} error(s) "
            f"and {skipped} skipped")


def _render_summary_plain(*, title: str, success: int, failed: int,
                          skipped: int,
                          integrated_clients: list[str] | None,
                          next_steps: list[str] | None) -> list[str]:
    total = success + failed + skipped
    lines = [
        "[" + "=" * 70 + "]",
        f"  {title}",
        "[" + "-" * 70 + "]",
    ]
    count_parts = _summary_counts(False, success, failed, skipped, total)
    count_line = "  ".join(count_parts)
    lines.append(f"  {count_line}")
    lines.append("[" + "-" * 70 + "]")
    if integrated_clients:
        for client_info in integrated_clients:
            lines.append(f"  {client_info}")
    lines.append("[" + "-" * 70 + "]")
    if failed > 0:
        lines.append("  📋  Action required: Review errors above, "
                     "then run `sutra doctor`")
        lines.append("[" + "-" * 70 + "]")
    if next_steps:
        for step in next_steps:
            lines.append(f"  ➤  {step}")
    else:
        lines.append("  ➤  No further actions required.")
    lines.append("[" + "-" * 70 + "]")
    status_line = _summary_status_line(total, success, failed, skipped)
    lines.append(f"  {status_line}")
    lines.append("[" + "=" * 70 + "]")
    return lines


def _render_summary_themed(style: Styler, *, title: str, success: int,
                           failed: int, skipped: int,
                           integrated_clients: list[str] | None,
                           next_steps: list[str] | None) -> list[str]:
    """TUI-style box panel: muted frame, brass seal/title, parchment body."""
    total = success + failed + skipped
    inner = 70

    def border(left: str, right: str) -> str:
        return style.frame(left + BORDER["hline"] * inner + right)

    def row(text: str, role: str = "ink", *, bold: bool = False) -> str:
        return (style.frame(BORDER["vline"])
                + style.paint(fit(text, inner), role, bold=bold)
                + style.frame(BORDER["vline"]))

    def marker_row(text: str) -> str:
        prefix = "  "
        marker = "▸"
        rest_width = inner - len(prefix) - len(marker)
        return (style.frame(BORDER["vline"])
                + style.paint(prefix, "ink")
                + style.accent(marker)
                + style.paint(fit("  " + text, rest_width), "ink")
                + style.frame(BORDER["vline"]))

    seal = " ● SUTRA "
    heading = f" {title} "
    if len(seal) + len(heading) + 3 <= inner:
        rule = inner - 3 - len(seal) - len(heading)
        header = (style.frame(BORDER["top"][0])
                  + style.frame(BORDER["hline"])
                  + style.title(seal)
                  + style.frame(BORDER["hline"])
                  + style.paint(heading, "brass", bold=True)
                  + style.frame(BORDER["hline"] * (rule + 1))
                  + style.frame(BORDER["top"][2]))
    else:
        header = (style.frame(BORDER["top"][0])
                  + style.title(fit(seal, inner))
                  + style.frame(BORDER["top"][2]))

    lines = [header]
    lines.append(border(BORDER["mid"][0], BORDER["mid"][2]))
    for part in _summary_counts(True, success, failed, skipped, total):
        lines.append(row("  " + part))
    lines.append(border(BORDER["mid"][0], BORDER["mid"][2]))
    if integrated_clients:
        for client_info in integrated_clients:
            lines.append(row("  " + client_info))
    lines.append(border(BORDER["mid"][0], BORDER["mid"][2]))
    if failed > 0:
        lines.append(row("  ⚠  Action required: Review errors above, "
                         "then run `sutra doctor`", "brass", bold=True))
        lines.append(border(BORDER["mid"][0], BORDER["mid"][2]))
    if next_steps:
        for step in next_steps:
            lines.append(marker_row(step))
    else:
        lines.append(marker_row("No further actions required."))
    lines.append(border(BORDER["mid"][0], BORDER["mid"][2]))
    status_line = _summary_status_line(total, success, failed, skipped)
    status_role = "brass" if (failed > 0 or total == 0 or skipped > 0) else "ink"
    lines.append(row("  " + status_line, status_role, bold=failed > 0))
    lines.append(border(BORDER["bottom"][0], BORDER["bottom"][2]))
    return lines


def print_summary(
    success: int,
    failed: int,
    skipped: int,
    /,
    *,
    integrated_clients: list[str] | None = None,
    next_steps: list[str] | None = None,
    tty: bool | None = None,
    title: str = "SUTRA INSTALLATION REPORT",
) -> None:
    """Render a summary panel at command completion.

    Args:
        success: Number of steps that succeeded.
        failed: Number of steps that failed.
        skipped: Number of steps that were skipped.
        integrated_clients: List of client names and their status.
        next_steps: List of suggested next-step messages.
        tty: Override TTY detection.
        title: Panel title.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        lines = _render_summary_plain(
            title=title, success=success, failed=failed, skipped=skipped,
            integrated_clients=integrated_clients, next_steps=next_steps)
    else:
        lines = _render_summary_themed(
            style, title=title, success=success, failed=failed,
            skipped=skipped, integrated_clients=integrated_clients,
            next_steps=next_steps)
        if owned:
            lines[-1] = lines[-1] + "\x1b[0m"

    for line in lines:
        _emit(line)


def print_panel(
    title: str,
    lines: Sequence[str],
    /,
    *,
    tty: bool | None = None,
    width: int = 72,
) -> None:
    """Render a titled TUI-style box panel around human-readable lines.

    Non-TTY output stays plain text: the title followed by each line.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        _emit(title)
        for line in lines:
            _emit(line)
        return
    inner = max(20, width - 2)

    def border(left: str, right: str) -> str:
        return style.frame(left + BORDER["hline"] * inner + right)

    heading = f" {title} "
    if len(heading) + 2 <= inner:
        rule = inner - len(heading) - 2
        header = (style.frame(BORDER["top"][0])
                  + style.frame(BORDER["hline"])
                  + style.paint(heading, "brass", bold=True)
                  + style.frame(BORDER["hline"] * (rule + 1))
                  + style.frame(BORDER["top"][2]))
    else:
        header = (style.frame(BORDER["top"][0])
                  + style.title(fit(heading, inner))
                  + style.frame(BORDER["top"][2]))
    rendered = [header, border(BORDER["mid"][0], BORDER["mid"][2])]
    for line in lines:
        rendered.append(style.frame(BORDER["vline"])
                        + style.paint(fit("  " + str(line), inner), "ink")
                        + style.frame(BORDER["vline"]))
    rendered.append(border(BORDER["bottom"][0], BORDER["bottom"][2]))
    if owned:
        rendered[-1] += "\x1b[0m"
    for line in rendered:
        _emit(line)


# --- Friendly error messaging -------------------------------------------------


_ERROR_TEMPLATES = {
    "permission-error": (
        "⚠  What happened: {details}\n"
        "→  Suggested next steps:\n"
        "  • {step1}\n"
        "  • {step2}"
    ),
    "not-installed": (
        "⚠  {client} is not installed.\n"
        "→  Install {client} first, or skip with `--skip-{client}`."
    ),
    "corrupt-config": (
        "⚠  Configuration file appears to be corrupted or contains invalid JSON.\n"
        "•  A backup was created at {backup_path}.\n"
        "→  To restore from backup: `sutra restore --id {backup_id}`."
    ),
    "client-not-configured": (
        "⚠  {client} was detected but not fully configured.\n"
        "→  Run `sutra config` to complete the setup for {client}."
    ),
    "timeout": (
        "⏱  The operation timed out.\n"
        "→  The CLI may be unresponsive. Try again or check your connection."
    ),
    "unsupported-operation": (
        "⚠  The requested operation is not supported for {client}.\n"
        "→  Run `sutra doctor --client {client}` to see what is supported and configured."
    ),
    "write-error": (
        "⚠  Could not write the configuration file.\n"
        "•  Details: {details}\n"
        "→  Suggested next steps:\n"
        "  • {step1}\n"
        "  • {step2}"
    ),
}


def trust_label(value: object) -> str:
    """Map a hook-trust state to a fixed yes/no/unknown display literal."""
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "unknown"


def format_error(
    category: str,
    /,
    *,
    details: str = "",
    client: str | None = None,
    backup_path: str | None = None,
    backup_id: str | None = None,
    step1: str | None = None,
    step2: str | None = None,
    tty: bool | None = None,
) -> str:
    """Return a friendly, actionable error message for the given category.

    Replaces raw Python tracebacks with user-friendly messages that suggest
    concrete next steps.

    Args:
        category: Error category key (matches _ERROR_TEMPLATES).
        details: Additional details to include in the message.
        client: Client name (e.g. 'opencode', 'claude', 'codex').
        backup_path: Path to backup file.
        backup_id: Backup ID for restore.
        step1: First suggested step.
        step2: Second suggested step.
        tty: Override TTY detection for theme styling.

    Returns:
        Formatted error string ready for display.
    """
    template = _ERROR_TEMPLATES.get(category, "⚠  An unexpected error occurred.")

    if category == "permission-error":
        filled_details = details or "The operation was denied permission."
        s1 = step1 or "Run `sutra doctor` to diagnose the issue"
        s2 = step2 or "Change file permissions if the path is known"
        message = template.format(details=filled_details, step1=s1, step2=s2)
    elif category == "not-installed":
        c = client or "the requested client"
        message = template.format(client=c)
    elif category == "corrupt-config":
        message = template.format(
            backup_path=backup_path or "a backup file",
            backup_id=backup_id or "the backup ID",
        )
    elif category == "client-not-configured":
        c = client or "the client"
        message = template.format(client=c)
    elif category == "timeout":
        message = template
    elif category == "unsupported-operation":
        c = client or "the client"
        message = template.format(client=c)
    elif category == "write-error":
        message = template.format(
            details=details or "the configuration file could not be written",
            step1=step1 or "Run `sutra doctor` to diagnose",
            step2=step2 or "Check file permissions and free disk space",
        )
    elif details:
        message = f"⚠  Error: {details}\n→  Run `sutra doctor` to diagnose."
    else:
        message = "⚠  An unexpected error occurred. Run `sutra doctor` to diagnose."

    style, owned = _styling(tty)
    if style is not None:
        message = style.paint(message, "brass", bold=True)
        if owned:
            message += "\x1b[0m"
    return message


# --- Output control helpers ----------------------------------------------------


def print_success(message: str, /, *, tty: bool | None = None) -> None:
    """Print a success message with a themed checkmark.

    Args:
        message: The success message.
        tty: Override TTY detection.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        _emit(f"{_ICONS['success']}  {message}")
        return
    msg = _icon_styled(style, "success") + "  " + style.paint(message, "ink")
    if owned:
        msg += "\x1b[0m"
    _emit(msg)


def print_warning(message: str, /, *, tty: bool | None = None) -> None:
    """Print a warning message with a themed triangle.

    Args:
        message: The warning message.
        tty: Override TTY detection.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        _emit(f"{_ICONS['warning']}  {message}")
        return
    msg = _icon_styled(style, "warning") + "  " + style.paint(message, "ink")
    if owned:
        msg += "\x1b[0m"
    _emit(msg)


def print_info(message: str, /, *, tty: bool | None = None) -> None:
    """Print an informational message with themed formatting.

    Args:
        message: The info message.
        tty: Override TTY detection.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        _emit(message)
        return
    msg = style.paint(message, "ink")
    if owned:
        msg += "\x1b[0m"
    _emit(msg)


def print_error(message: str, /, *, tty: bool | None = None) -> None:
    """Print an error message with a themed cross to stderr.

    Args:
        message: The error message.
        tty: Override TTY detection.
    """
    if _json_env():
        return
    style, owned = _styling(tty)
    if style is None:
        _emit(f"{_ICONS['fail']}  {message}", file=sys.stderr)
        return
    if "\x1b[" in message:
        msg = _icon_styled(style, "fail") + "  " + message
    else:
        msg = style.paint(f"{_ICONS['fail']}  {message}", "brass", bold=True)
    if owned:
        msg += "\x1b[0m"
    _emit(msg, file=sys.stderr)


# --- Environment-aware output: JSON mode --------------------------------------


def emit_json(
    *,
    step: int | None = None,
    total: int | None = None,
    status: str | None = None,
    message: str | None = None,
    success: int | None = None,
    failed: int | None = None,
    skipped: int | None = None,
    integrated_clients: Sequence[object] | None = None,
    next_steps: list[str] | None = None,
    error: dict | None = None,
    **extra: object,
) -> None:
    """Emit structured JSON output when SUTRA_JSON=1 is set.

    This allows programmatic consumption of SUTRA output while the human-
    readable UI is shown on stdout when running interactively.

    Args:
        step: Current step number.
        total: Total steps.
        status: Step status.
        message: Step message.
        success: Success count.
        failed: Failed count.
        skipped: Skipped count.
        integrated_clients: Client status info.
        next_steps: Next step suggestions.
        error: Error dict with category and message.
        extra: Additional fields merged into the emitted object.
    """
    data: dict[str, object] = {}

    if step is not None:
        data["step"] = step
    if total is not None:
        data["total"] = total
    if status is not None:
        data["status"] = status
    if message is not None:
        data["message"] = message
    if success is not None:
        data["success"] = success
    if failed is not None:
        data["failed"] = failed
    if skipped is not None:
        data["skipped"] = skipped
    if integrated_clients is not None:
        data["integrated_clients"] = integrated_clients
    if next_steps is not None:
        data["next_steps"] = next_steps
    if error is not None:
        data["error"] = error
    for key, value in extra.items():
        data[key] = value

    output = json.dumps(data, ensure_ascii=False)
    # JSON must stay valid: escape non-ASCII rather than substituting glyphs.
    if not _stream_encodes(sys.stdout):
        output = json.dumps(data, ensure_ascii=True)
    print(output)


def _should_emit_json() -> bool:
    """True only when JSON output was explicitly requested.

    Being piped is not a request for machine output: the adapters write human
    progress to stdout as well, which would corrupt a JSON stream. The CLI's
    documented --json flag and SUTRA_JSON=1 are the explicit selectors.
    """
    return _json_env()


def _json_env() -> bool:
    """Check if SUTRA_JSON=1 was explicitly set (structured JSON requested)."""
    return os.environ.get("SUTRA_JSON", "") == "1"
