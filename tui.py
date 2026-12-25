#!/usr/bin/env python3
"""A terminal dashboard over SUTRA's on-disk state.

SUTRA's core and adapters do the work; this shows what they resolved and
recorded and lets you switch the optimization mode from one screen: the
resolved configuration, the host integrations, the durable savings logs, the
recovery store, the mode table, the settings summary and the live Doctor
report. Keys are the same on every platform.

    sutra                  # the interactive dashboard
    sutra --plain          # print the data panels and exit (pipes, logs)

The screen is drawn with plain ANSI escape sequences and keys are read with
``msvcrt`` on Windows and ``termios`` elsewhere, so it does not depend on the
``curses`` module Windows Python does not ship. When stdout is not a terminal
the plain panels are printed instead, which is what pipes, logs and CI see.

The dashboard is a reader, with one deliberate exception: the Modes picker
writes the mode file through ``config.write_mode``. It never prunes the store,
never edits the savings logs and never prints original tool output or
credentials.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import io
import json
import logging
import os
import re
import shutil
import stat
import sys
import threading
import time
from pathlib import Path

from .theme import (
    BORDER,
    PALETTE_256,
    PALETTE_ANSI,
    PALETTE_LIGHT_256,
    PALETTE_LIGHT_TRUE,
    PALETTE_MONO,
    PALETTE_TRUE,
    Styler,
    colours_allowed,
    fit,
    truecolour,
)

logger = logging.getLogger(__name__)


def _utf8_console() -> None:
    """The panels carry prose with em dashes, and a cp932 console cannot encode
    them: without this the dashboard dies on its own output.

    Windows keeps its own code page, so UTF-8 is asked for explicitly there; a
    console that still cannot encode a character gets a replacement rather than an
    exception.
    """
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            previous = kernel32.GetConsoleOutputCP()
            # The code page belongs to the console, not to this process, and it
            # outlives it: a shell handed back a code page it did not set draws
            # its next prompt over what is already on screen. Change it only when
            # it is not UTF-8, and put it back on the way out.
            if previous and previous != 65001:
                sys.stdout.flush()
                if kernel32.SetConsoleOutputCP(65001):
                    atexit.register(lambda page=previous: _put_code_page(page))
        except Exception:  # no console attached, or no kernel32 to ask
            pass
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def _put_code_page(page: int) -> None:
    """Give the console back the code page this process found."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleOutputCP(page)
    except Exception:  # the console closed before it ran
        pass


_utf8_console()


TABS = ("Dashboard", "Hosts", "Savings", "Store", "Modes", "Settings", "Doctor")
PANELS = TABS + ("Help",)
HOSTS_PANEL = PANELS.index("Hosts")
SAVINGS_PANEL = PANELS.index("Savings")
STORE_PANEL = PANELS.index("Store")
MODES_PANEL = PANELS.index("Modes")
SETTINGS_PANEL = PANELS.index("Settings")
DOCTOR_PANEL = PANELS.index("Doctor")
HELP_PANEL = PANELS.index("Help")

SUPPORTED_HOSTS = ("claude", "opencode", "openchamber", "hermes",
                   "codex", "openclaw", "dsh")
# The savings log names Claude Code's host ``claude-code``; the integration
# rows keep the historical ``claude`` client name.
HOST_KEY_ALIASES = {"claude": "claude-code"}
HOST_UNKNOWN_LABEL = "unattributed (older records)"
HOST_UNKNOWN_SHORT = "unattributed"


def _host_label(name, short: bool = False) -> str:
    if str(name) == "unknown":
        return HOST_UNKNOWN_SHORT if short else HOST_UNKNOWN_LABEL
    return str(name)


def _host_client_key(client) -> str:
    return HOST_KEY_ALIASES.get(str(client), str(client))


def _host_sorted_rows(by_host) -> list[tuple[str, int, int]]:
    rows = []
    for name, row in (by_host or {}).items():
        if not isinstance(row, dict):
            continue
        rows.append((str(name), int(row.get("saved_bytes") or 0),
                     int(row.get("records") or 0)))
    rows.sort(key=lambda item: (-item[1], item[0]))
    return rows

#: Set by ``--dry-run`` (and by tests) so the mode picker never writes.
DRY = False
#: Set by ``--theme`` (and by tests) to override the environment choice.
_THEME_CHOICE: str | None = None
#: Set by ``--ascii`` (and by tests) to render with ASCII glyphs only.
_ASCII_MODE = False

_ASCII_MAP = str.maketrans({
    "\u250c": "+", "\u252c": "+", "\u2510": "+", "\u251c": "+",
    "\u253c": "+", "\u2524": "+", "\u2514": "+", "\u2534": "+",
    "\u2518": "+", "\u2500": "-", "\u2502": "|",
    "\u2599": "#", "\u259d": "+", "\u2588": "#", "\u2591": ".",
    "\u25cf": "*", "\u25c6": "*", "\u25b8": ">", "\u2191": "^",
    "\u2193": "v", "\u2190": "<", "\u2192": ">", "\u2026": "~",
    "\u2014": "-", "\u2013": "-", "\u00b7": "-", "\u2022": "*",
    "\u2713": "+", "\u2717": "x", "\u00d7": "x", "\u2019": "'",
    "\u2018": "'", "\u201c": '"', "\u201d": '"',
})


def to_ascii(text: str) -> str:
    """An ASCII-only spelling of rendered text (glyph fallback for --ascii)."""
    return text.translate(_ASCII_MAP).encode("ascii", "replace").decode("ascii")


def resolve_theme(choice: str | None = None) -> str:
    """Resolve dark/light/ansi/mono; auto uses terminal background hints."""
    raw = str(choice or _THEME_CHOICE
              or os.environ.get("SUTRA_TUI_THEME") or "auto").strip().lower()
    if raw in ("dark", "light", "ansi", "mono"):
        return raw
    if raw != "auto":
        return "dark"
    colourfgbg = str(os.environ.get("COLORFGBG") or "").strip()
    if colourfgbg:
        last = colourfgbg.split(";")[-1].strip()
        if last.isdigit():
            return "light" if int(last) in (7, 15) else "dark"
    background = str(os.environ.get("SUTRA_TUI_BACKGROUND") or "").strip().lower()
    if background in ("light", "dark"):
        return background
    return "dark"


def palette(theme: str | None = None) -> dict[str, str]:
    """The active palette for the resolved theme and console capability."""
    name = resolve_theme(theme)
    if name == "ansi":
        return PALETTE_ANSI
    if name == "mono":
        return PALETTE_MONO
    use_true = truecolour()
    if name == "light":
        return PALETTE_LIGHT_TRUE if use_true else PALETTE_LIGHT_256
    return PALETTE_TRUE if use_true else PALETTE_256


# ------------------------------------------------------------ paths and cache

def home_dir() -> Path:
    """The user's home at call time (HOME changes between tests and profiles)."""
    return Path(os.path.expanduser("~"))


def _home_variants() -> list[str]:
    """The home spelling and its resolved form, without a trailing separator."""
    variants: list[str] = []
    raw = str(home_dir())
    try:
        real = os.path.realpath(raw)
    except OSError:
        real = ""
    for value in (raw, real):
        cleaned = value.rstrip("/\\")
        if cleaned and cleaned not in ("/", "\\") and cleaned not in variants:
            variants.append(cleaned)
    return variants


def short_path(value) -> str:
    """A path with the home directory as ``~``: a screen should not carry a name.

    Compared on one separator spelling, because a config may hold
    ``C:\\Users\\someone\\repos`` while the home is ``C:/Users/someone``, or the
    reverse. The tail is sliced from the same flattened string the prefix
    matched, so the offset is always right.
    """
    text = str(value)
    flat = text.replace("\\", "/")
    for home in _home_variants():
        wide = home.replace("\\", "/").rstrip("/")
        if not wide:
            continue
        separator = "\\" if "\\" in text and "/" not in text else "/"
        if flat == wide:
            return "~"
        if flat.startswith(wide + "/"):
            tail = flat[len(wide) + 1:]
            return "~" + separator + tail.replace("/", separator)
    return text


def redact_text(value) -> str:
    """Replace home-prefixed path spellings inside one human-readable string."""
    text = str(value)
    for home in _home_variants():
        flat = home.replace("\\", "/")
        if home:
            text = text.replace(home, "~")
        if flat and flat != home:
            text = text.replace(flat, "~")
    return text


def _safe_secret_redaction(text: str) -> str:
    """Apply SUTRA's credential-shape redaction when the module is available."""
    try:
        from .redact import redact_secrets
        return redact_secrets(text)
    except Exception:
        return text


_CACHE: dict[str, object] = {}


def clear_cache() -> None:
    """Forget everything read for the previous frame (``r`` and after writes)."""
    _CACHE.clear()


def resolve_config():
    """Resolve the configuration; separate for tests and fail-open wrapping."""
    from . import config as _config
    return _config.resolve()


def cfg():
    """The resolved configuration, cached per refresh."""
    if "config" in _CACHE:
        return _CACHE["config"]
    try:
        value = resolve_config()
        _CACHE["config"] = value
        _CACHE["config_error"] = ""
    except Exception as exc:
        _CACHE["config"] = None
        _CACHE["config_error"] = redact_text(f"{type(exc).__name__}: {exc}")
    return _CACHE["config"]


def config_error_lines() -> list[str]:
    error = str(_CACHE.get("config_error") or "configuration could not be resolved")
    return [
        "The configuration could not be resolved.",
        "",
        f"Reason: {error}",
        "",
        "Run `sutra config show` to see the error.",
    ]


def format_bytes(value) -> str:
    """A byte count: comma-separated below 1 KiB, one decimal above it."""
    try:
        number = max(0, int(value or 0))
    except (TypeError, ValueError):
        number = 0
    if number < 1024:
        return f"{number:,} B"
    for unit, scale in (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if number >= scale:
            return f"{number / scale:.1f} {unit}"
    return f"{number:,} B"


def _onoff(value) -> str:
    return "on" if value else "off"


def _yes_no(value) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    if value is None:
        return "unknown"
    return str(value)


def _trust_state(value) -> tuple[bool | None, str]:
    """Reduce an adapter's hook-trust value to fixed display literals.

    The dashboard only shows yes/no/unknown, so arbitrary adapter values are
    mapped to constant booleans and strings rather than copied into a rendered
    line or the JSON snapshot.
    """
    if value is True:
        return True, "yes"
    if value is False:
        return False, "no"
    return None, "unknown"


# --------------------------------------------------------- savings summaries

#: A balanced run below this measured share gets a gentle "try a deeper mode" hint.
LOW_SAVINGS_PCT = 50.0
#: Rough bytes-per-token rule of thumb for the clearly labelled estimate.
BYTES_PER_TOKEN_ESTIMATE = 4
QUICK_KEYS_LINE = "Quick keys: r refresh · m modes · d doctor"


def progress_bar(percent, width: int = 10) -> str:
    """A fixed-width block bar for a percentage clamped to 0..100."""
    try:
        value = float(percent)
    except (TypeError, ValueError):
        value = 0.0
    if value != value:  # NaN
        value = 0.0
    value = max(0.0, min(100.0, value))
    cells = max(1, int(width))
    filled = max(0, min(cells, int(round(value * cells / 100.0))))
    return "█" * filled + "░" * (cells - filled)


def _rewrite_count(count) -> str:
    try:
        number = max(0, int(count or 0))
    except (TypeError, ValueError):
        number = 0
    return f"{number:,} rewrite" if number == 1 else f"{number:,} rewrites"


def savings_summary(report=None, request=None, error: str = "") -> dict:
    """Combine the durable tool-result and request-stage reports honestly.

    The logs measure bytes rewritten or removed; they are not provider
    billing. The token figure is a labelled heuristic derived from those bytes.
    """
    report = report or {}
    request = request or {}
    tool_records = int(report.get("records") or 0)
    tool_before = int(report.get("original_bytes") or 0)
    tool_after = int(report.get("compressed_bytes") or 0)
    tool_saved = int(report.get("saved_bytes") or 0)
    request_records = int(request.get("records") or 0)
    request_before = int(request.get("before") or 0)
    request_after = int(request.get("after") or 0)
    request_saved = int(request.get("saved") or 0)
    before = tool_before + request_before
    after = tool_after + request_after
    saved = tool_saved + request_saved
    records = tool_records + request_records
    saved_pct = round(100.0 * saved / before, 1) if before > 0 else 0.0
    tool_pct = float(report.get("saved_pct") or 0.0)
    request_pct = float(request.get("saved_pct") or 0.0)
    tool_after_pct = round(100.0 * tool_after / tool_before, 1) if tool_before > 0 else 0.0
    request_after_pct = (round(100.0 * request_after / request_before, 1)
                         if request_before > 0 else 0.0)
    token_estimate = (int(round(saved / BYTES_PER_TOKEN_ESTIMATE))
                      if saved > 0 else 0)
    return {
        "available": not error,
        "error": error,
        "tool_records": tool_records,
        "tool_before": tool_before,
        "tool_after": tool_after,
        "tool_saved": tool_saved,
        "tool_pct": tool_pct,
        "tool_after_pct": tool_after_pct,
        "request_records": request_records,
        "request_before": request_before,
        "request_after": request_after,
        "request_saved": request_saved,
        "request_pct": request_pct,
        "request_after_pct": request_after_pct,
        "records": records,
        "before": before,
        "after": after,
        "saved": saved,
        "saved_pct": saved_pct,
        "token_estimate": token_estimate,
    }


def _top_breakdown(table) -> tuple[str, dict, float] | None:
    """The saved-bytes leader of a by_rule/by_tool table and its share."""
    rows = []
    for name, row in (table or {}).items():
        if not isinstance(row, dict):
            continue
        rows.append((str(name), row, int(row.get("saved_bytes") or 0)))
    if not rows:
        return None
    rows.sort(key=lambda item: (-item[2], item[0]))
    name, row, saved = rows[0]
    total = sum(item[2] for item in rows)
    share = (100.0 * saved / total) if total > 0 else 0.0
    return name, row, share


def _share_rows(table, saved_key: str = "saved_bytes",
                bar_width: int = 10, max_rows: int = 8,
                saved_suffix: str = "", labels: dict | None = None,
                max_width: int = 10) -> list[str]:
    """Proportional rows with each entry's share of the section's saved bytes."""
    rows = []
    for name, row in (table or {}).items():
        if not isinstance(row, dict):
            continue
        saved = int(row.get(saved_key) or 0)
        records = int(row.get("records") or 0)
        raw = str(name)
        rows.append((str((labels or {}).get(raw, raw)), saved, records))
    rows.sort(key=lambda item: (-item[1], item[0]))
    if not rows:
        return []
    total = sum(item[1] for item in rows)
    width = max(6, min(max_width, max(len(item[0]) for item in rows[:max_rows])))
    lines: list[str] = []
    for name, saved, records in rows[:max_rows]:
        pct = (100.0 * saved / total) if total > 0 else 0.0
        lines.append(
            f"    {name[:width]:<{width}} [{progress_bar(pct, bar_width)}] "
            f"{pct:>5.1f}%  {saved:,} B{saved_suffix}  {_rewrite_count(records)}"
        )
    if len(rows) > max_rows:
        lines.append(f"    … and {len(rows) - max_rows} more")
    return lines


def _store_near_quota(info: dict, threshold: float = 0.9) -> bool:
    if not info or not info.get("enabled"):
        return False
    for used_key, max_key in (("entries", "max_entries"), ("bytes", "max_bytes")):
        used = info.get(used_key)
        limit = info.get(max_key)
        try:
            if used is not None and limit and int(limit) > 0:
                if int(used) >= int(limit) * threshold:
                    return True
        except (TypeError, ValueError):
            continue
    return False


def next_steps_lines(config_obj, report, request, hosts, info,
                     savings_error: str = "") -> list[str]:
    """Short, prioritised guidance derived only from the observed state."""
    report = report or {}
    request = request or {}
    hosts = hosts or []
    info = info or {}
    configured = sum(1 for row in hosts if row.get("configured"))
    summary = savings_summary(report, request, savings_error)
    enabled = bool(getattr(config_obj, "enabled", False))
    mode = str(getattr(config_obj, "mode", "") or "")
    source = str(getattr(config_obj, "mode_source", "") or "")
    unreadable_files = _log_unreadable_files(report, request)
    log_problem = savings_log_problem(report, request, savings_error)
    hints: list[tuple[str, str]] = []

    if savings_error or unreadable_files or (
            summary["records"] == 0
            and _log_unreadable_lines(report, request) > 0):
        hints.append(("error",
                      "Savings log could not be read — check the log path and permissions."))
        hints.append(("error",
                      "Run `sutra stats` to check the stats file, then press r."))

    if not enabled:
        env_disabled = str(os.environ.get("SUTRA_ENABLED", "")).strip() == "0"
        if mode == "off" and source == "file" and not env_disabled:
            hints.append(("warning", "SUTRA is off — the mode file says off."))
            hints.append(("warning",
                          "Press m and pick balanced, aggressive or beast, "
                          "or run `sutra mode balanced`."))
        elif mode == "off" and source == "explicit" and not env_disabled:
            hints.append(("warning", "SUTRA_MODE=off is set in the environment."))
            hints.append(("warning",
                          "Unset SUTRA_MODE or run with SUTRA_MODE=balanced, "
                          "or press m."))
        elif env_disabled or source in ("", "default"):
            hints.append(("warning", "SUTRA_ENABLED=0 disables optimization."))
            hints.append(("warning", "Unset it or set it to 1 to process results."))
        else:
            hints.append(("warning", "SUTRA is off — nothing will be optimized."))
            hints.append(("warning",
                          "Press m or run `sutra mode balanced` to turn it back on."))
    elif configured == 0 and not unreadable_files:
        hints.append(("info", "Next: run `sutra setup` or `sutra install --all`"))
    elif not log_problem and summary["records"] == 0:
        hints.append(("info", "Next: use an agent with SUTRA installed"))
        hints.append(("info", "`sutra logs` shows records once a result is rewritten."))

    if not log_problem:
        unreadable = _log_unreadable_lines(report, request)
        if unreadable and summary["records"] > 0:
            hints.append(("warning",
                          f"{unreadable} unreadable log line(s) skipped — "
                          "check the stats files."))
        partial = int(report.get("partial") or 0)
        fail_open = int(report.get("fail_open") or 0)
        if partial or fail_open:
            notes = []
            if partial:
                notes.append(f"partial={partial}")
            if fail_open:
                notes.append(f"fail_open={fail_open}")
            hints.append(("warning",
                          "Log notes: " + " ".join(notes) + " — see Savings."))
    if info.get("error"):
        reason = redact_text(str(info.get("error") or ""))
        hints.append(("error",
                      f"Recovery store is unavailable ({reason}) — set "
                      "SUTRA_STORE_DIR to a writable directory."))
    elif info.get("enabled") is False:
        hints.append(("warning",
                      "Store is off (SUTRA_STORE=0): restores are unavailable."))
    elif _store_near_quota(info):
        hints.append((
            "warning",
            f"Store nearly full ({int(info.get('entries') or 0):,}/"
            f"{int(info.get('max_entries') or 0):,} entries); set "
            "SUTRA_STORE_MAX_ENTRIES or lower SUTRA_STORE_TTL_HOURS."))
    if (not log_problem and enabled and configured > 0
            and summary["records"] > 0
            and mode == "balanced"
            and summary["saved_pct"] < LOW_SAVINGS_PCT):
        hints.append(("warning",
                      f"Balanced is saving {summary['saved_pct']:.1f}% so far."))
        hints.append(("warning",
                      "Press m to try aggressive or beast (deeper, slower)."))
    if not hints:
        hints.append(("success", "All good — your next rewrite will show here."))
    return [f"  • {line}" for _kind, line in hints[:3]]


def _dashboard_host_summary(report) -> list[str]:
    rows = _host_sorted_rows((report or {}).get("by_host"))
    if not rows:
        return []
    total = sum(item[1] for item in rows)
    name, saved, records = rows[0]
    pct = (100.0 * saved / total) if total > 0 else 0.0
    if len(rows) == 1:
        return [f"  host: {_host_label(name)} — {format_bytes(saved)} "
                f"({pct:.1f}% · {_rewrite_count(records)})"]
    lines = [f"  top host: {_host_label(name)} — {format_bytes(saved)} ({pct:.1f}%)"]
    others = []
    for other_name, other_saved, _records in rows[1:3]:
        other_pct = (100.0 * other_saved / total) if total > 0 else 0.0
        others.append(f"{_host_label(other_name, short=True)} "
                      f"{format_bytes(other_saved)} {other_pct:.1f}%")
    if len(rows) > 3:
        others.append(f"+{len(rows) - 3}")
    if others:
        lines.append("  hosts: " + " · ".join(others))
    return lines


def _dashboard_hero_lines(summary: dict, savings_error: str = "", *,
                          request=None, report=None, config_obj=None,
                          configured: int = 0) -> list[str]:
    """The savings-at-a-glance hero at the top of the Dashboard."""
    source = "  source: measured log bytes, not provider billing"
    request = request or {}
    report = report or {}
    unreadable_files = _log_unreadable_files(report, request)
    log_problem = savings_log_problem(report, request, savings_error)
    if log_problem:
        lines = [
            "◆ Savings at a glance — log unreadable",
            f"  ! Savings log could not be read ({log_problem}).",
        ]
        for path in unreadable_files[:2]:
            lines.append(f"    unreadable: {short_path(path)}")
        lines.extend([
            "  Run `sutra stats` to check the stats file, then press r.",
            source,
        ])
        return lines
    enabled = bool(getattr(config_obj, "enabled", True))
    if summary["records"] == 0:
        if configured == 0:
            return [
                "◆ Welcome to SUTRA",
                "  No host is configured yet.",
                "  1. Wire a host: `sutra setup` (or `sutra install --all`)",
                "  2. Use that agent once so SUTRA rewrites a tool result",
                "  3. Return here or run `sutra logs`",
                "  Nothing has been recorded yet.",
                source,
            ]
        return [
            "◆ Waiting for your first rewrite",
            f"  {configured} host(s) configured; no rewritten results recorded yet.",
            "  Use a configured agent once; `sutra logs` shows records after the first rewrite.",
            "  Nothing has been recorded yet.",
            source,
        ]
    pct = summary["saved_pct"]
    lines = [
        "◆ Savings at a glance",
        f"  Saved {format_bytes(summary['saved'])} ({pct:.1f}% smaller)",
        f"  [{progress_bar(pct)}] {summary['saved']:,} B kept out of context",
        f"  before {summary['before']:,} B → after {summary['after']:,} B · "
        f"{_rewrite_count(summary['records'])}",
        f"  request stage {summary['request_saved']:,} B removed "
        f"({summary['request_pct']:.1f}%), {_rewrite_count(summary['request_records'])}",
        f"  token estimate ~{summary['token_estimate']:,} "
        f"({BYTES_PER_TOKEN_ESTIMATE} B/token heuristic; not billing)",
        source,
    ]
    host_summary = _dashboard_host_summary(report)
    if host_summary:
        lines[2:2] = host_summary
    if not enabled:
        lines.insert(1, "  ! SUTRA is off — totals below are historical from the logs.")
    elif (str(getattr(config_obj, "mode", "")) == "balanced"
          and pct < LOW_SAVINGS_PCT):
        lines.append(f"  ! Balanced is saving {pct:.1f}% so far — press m for "
                     "aggressive or beast (deeper, slower).")
    return lines


# --------------------------------------------------------------- data layer

def raw_host_rows() -> list[dict]:
    """The adapter status rows from ``sutra.cli._rows()``."""
    from . import cli
    return cli._rows()


def manual_host_rows() -> list[dict]:
    """Detected MCP-only clients that have no automatic adapter."""
    try:
        from . import cli, discovery
        names = list(getattr(cli, "MANUAL_CLIENTS", ("cursor", "windsurf")))
        rows: list[dict] = []
        for client in names:
            try:
                found = discovery.detect([client])
            except Exception:
                continue
            for row in found:
                if row.get("installed"):
                    rows.append({"client": client, "manual": True, **row})
        return rows
    except Exception:
        return []


def _host_configured(row: dict) -> bool:
    """True when a status row shows a host as configured/active.

    Mirrors ``cli._row_configured`` and adds the dsh doctor vocabulary
    (``status == "pass"`` / attached bundle with wired preset).
    """
    if row.get("error"):
        return False
    if row.get("manual"):
        return False
    if row.get("client") == "openchamber" and not (
            row.get("evidence") or row.get("binary")):
        return False
    if row.get("client") == "dsh":
        return (row.get("status") == "pass"
                or bool(row.get("attached")
                        and row.get("preset") in ("wired", "profile-level")))
    return (
        row.get("hook") in (True, "installed")
        or row.get("installed") is True
        or row.get("plugin") == "installed"
        or row.get("automatic") is True
        or row.get("mcp") in ("connected", "verified", "configured")
    )


def _dashboard_host_row(row: dict) -> dict:
    """Copy an adapter row and give its hook-trust flag a dashboard-specific name.

    The Codex adapter calls the hook-trust state ``trusted``. The dashboard
    stores it under ``hook_trust`` in its own row so the raw adapter mapping
    stays an implementation detail; the value is still shown as ``trusted``.
    """
    data: dict = {}
    for key, value in row.items():
        if key == "trusted":
            data["hook_trust"] = value
        else:
            data[key] = value
    return data


def describe_host(row: dict) -> dict:
    """One plain, redacted host line from a raw adapter status row."""
    row = _dashboard_host_row(row)
    client = str(row.get("client") or "?")
    if row.get("error"):
        detail = redact_text(f"error: {row['error']}")
        return {"client": client, "state": "error", "configured": False,
                "detail": detail, "error": True, "fields": {}}
    fields: dict[str, object] = {}
    if row.get("manual"):
        detail = "MCP-only (no automatic adapter); add the sutra MCP server by hand"
        evidence = row.get("evidence")
        if isinstance(evidence, (list, tuple)):
            evidence = [redact_text(item) for item in evidence]
        elif evidence:
            evidence = redact_text(evidence)
        fields.update({"tier": row.get("tier"), "mechanism": row.get("mechanism"),
                       "evidence": evidence})
        return {"client": client, "state": "manual", "configured": False,
                "detail": redact_text(detail), "error": False, "fields": fields}
    shared_not_detected = (client == "openchamber"
                           and not (row.get("evidence") or row.get("binary")))
    configured = False if shared_not_detected else _host_configured(row)
    state = ("not detected" if shared_not_detected
             else ("configured" if configured else "not configured"))
    if client == "claude":
        fields = {"binary": bool(row.get("binary")),
                  "hook": row.get("hook") is True or row.get("hook") == "installed",
                  "mcp": row.get("mcp") or "unknown",
                  "automatic": bool(row.get("automatic"))}
        detail = (f"binary={_yes_no(bool(row.get('binary')))} "
                  f"hook={_yes_no(fields['hook'])} mcp={fields['mcp']} "
                  f"automatic={_yes_no(fields['automatic'])}")
        if row.get("settings"):
            detail += f" settings={short_path(row['settings'])}"
    elif client == "hermes":
        fields = {"binary": bool(row.get("binary")),
                  "plugin": "installed" if row.get("installed") else "not installed",
                  "enabled": row.get("enabled") is True,
                  "copy": ("unknown" if row.get("current") is None
                           else ("current" if row.get("current") else "stale")),
                  "automatic": bool(row.get("automatic"))}
        detail = (f"binary={_yes_no(bool(row.get('binary')))} "
                  f"plugin={fields['plugin']} enabled={_yes_no(row.get('enabled') is True)} "
                  f"copy={fields['copy']} automatic={_yes_no(fields['automatic'])}")
    elif client == "codex":
        trusted, trusted_text = _trust_state(row.get("hook_trust"))
        fields = {"binary": bool(row.get("binary")),
                  "hook": row.get("hook") or "not installed",
                  "trusted": trusted,
                  "mcp": row.get("mcp") or "unknown",
                  "automatic": bool(row.get("automatic")),
                  "tier": row.get("tier") or "unknown"}
        detail = (f"binary={_yes_no(bool(row.get('binary')))} "
                  f"hook={fields['hook']} trusted={trusted_text} "
                  f"mcp={fields['mcp']} automatic={_yes_no(fields['automatic'])} "
                  f"tier={fields['tier']}")
        if row.get("host_limit"):
            detail += f" limit={redact_text(str(row['host_limit']))}"
    elif client == "openclaw":
        fields = {"binary": bool(row.get("binary")),
                  "plugin": row.get("plugin") or "not installed",
                  "automatic": bool(row.get("automatic"))}
        detail = (f"binary={_yes_no(bool(row.get('binary')))} "
                  f"plugin={fields['plugin']} "
                  f"automatic={_yes_no(fields['automatic'])}")
    elif client in ("opencode", "openchamber"):
        fields = {"binary": bool(row.get("binary")),
                  "plugin": row.get("plugin") or "not installed",
                  "mcp": row.get("mcp") or "unknown",
                  "automatic": bool(row.get("automatic")) and not shared_not_detected}
        detail = (f"binary={_yes_no(bool(row.get('binary')))} "
                  f"plugin={fields['plugin']} mcp={fields['mcp']} "
                  f"automatic={_yes_no(fields['automatic'])}")
        if shared_not_detected:
            detail = ("OpenCode plugin also used by openchamber (not detected) · "
                      + detail)
    elif client == "dsh":
        fields = {"binary": bool(row.get("binary")),
                  "status": row.get("status") or "unknown",
                  "attached": row.get("attached"),
                  "preset": row.get("preset") or "unknown",
                  "copy": row.get("copy") or "unknown",
                  "stage": row.get("stage") or "unknown"}
        problems = row.get("problems") or []
        detail = (f"binary={_yes_no(bool(row.get('binary')))} "
                  f"status={fields['status']} attached={_yes_no(row.get('attached'))} "
                  f"preset={fields['preset']} copy={fields['copy']}")
        if problems:
            detail += " problems=" + "; ".join(redact_text(str(p)) for p in problems)
    else:
        fields = {"binary": bool(row.get("binary")),
                  "automatic": bool(row.get("automatic"))}
        parts = [f"binary={_yes_no(bool(row.get('binary')))}"]
        for key in ("hook", "plugin", "mcp", "automatic", "status", "tier"):
            if key in row and row.get(key) is not None:
                parts.append(f"{key}={redact_text(row.get(key))}")
        detail = " ".join(parts)
    return {"client": client, "state": state, "configured": configured,
            "detail": redact_text(detail), "error": False, "fields": fields}


def host_rows() -> list[dict]:
    """Described host rows, cached per refresh and fail-open."""
    if "hosts" in _CACHE:
        return _CACHE["hosts"]  # type: ignore[return-value]
    rows: list[dict] = []
    try:
        raw = raw_host_rows()
    except Exception as exc:
        raw = [{"client": "hosts",
                "error": f"{type(exc).__name__}: {exc}"}]
    for row in raw or []:
        if isinstance(row, dict):
            rows.append(describe_host(row))
    try:
        manual = manual_host_rows()
    except Exception:
        manual = []
    for row in manual or []:
        if isinstance(row, dict):
            rows.append(describe_host(row))
    _CACHE["hosts"] = rows
    return rows


def _savings_by_host() -> dict:
    config_obj = cfg()
    if config_obj is None:
        return {}
    try:
        report = savings_reports(config_obj).get("report") or {}
        by_host = report.get("by_host") or {}
    except Exception:
        return {}
    return by_host if isinstance(by_host, dict) else {}


def _host_savings_line(by_host: dict, host: str, total_saved: int) -> str:
    row = by_host.get(host)
    if not isinstance(row, dict):
        return "    savings: no savings recorded yet"
    saved = int(row.get("saved_bytes") or 0)
    records = int(row.get("records") or 0)
    pct = (100.0 * saved / total_saved) if total_saved > 0 else 0.0
    return (f"    savings: {saved:,} B saved ({pct:.1f}%) · "
            f"{_rewrite_count(records)}")


def host_lines(selected: int | None = None) -> list[str]:
    rows = host_rows()
    by_host = _savings_by_host()
    total_saved = sum(int(row.get("saved_bytes") or 0)
                      for row in by_host.values() if isinstance(row, dict))
    lines: list[str] = []
    if not rows:
        lines = [
            "No supported host detected.",
            "",
            "Run `sutra detect` to see the evidence on this machine,",
            "or `sutra install --all` to configure detected clients.",
        ]
        configured = 0
        selected_index = None
    else:
        configured = sum(1 for row in rows if row.get("configured"))
        width = max(8, max(len(str(row.get("client", ""))) for row in rows))
        selected_index = None
        if selected is not None:
            try:
                selected_index = max(0, min(len(rows) - 1, int(selected)))
            except (TypeError, ValueError):
                selected_index = 0
        lines = [f"{configured} configured · {len(rows)} host(s) listed", ""]
        for index, row in enumerate(rows):
            client = str(row.get("client", "?"))
            state = str(row.get("state", "unknown"))
            detail = str(row.get("detail", ""))
            marker = "▸ " if selected_index == index else "  "
            lines.append(f"{marker}{client:<{width}}  {state:<14}  "
                         f"{detail}".rstrip())
            lines.append(_host_savings_line(
                by_host, _host_client_key(client), total_saved))
        if not configured:
            lines.extend(["", "No host is configured yet. Run `sutra install --all` "
                              "to configure detected clients."])
    represented = {_host_client_key(row.get("client", "")) for row in rows}
    seen = [name for name in by_host if str(name) not in represented]
    if seen:
        seen.sort(key=lambda name: (
            -int((by_host.get(name) or {}).get("saved_bytes") or 0)
            if isinstance(by_host.get(name), dict) else 0, str(name)))
        lines.extend(["", "Seen in the savings log (no integration row):"])
        for name in seen:
            row = by_host.get(name) if isinstance(by_host.get(name), dict) else {}
            saved = int(row.get("saved_bytes") or 0)
            records = int(row.get("records") or 0)
            pct = (100.0 * saved / total_saved) if total_saved > 0 else 0.0
            lines.append(f"  {_host_label(name):<27}  {saved:,} B saved "
                         f"({pct:.1f}%) · {_rewrite_count(records)}")
    supported = "claude, opencode, openchamber, hermes, codex, openclaw, dsh"
    lines.extend(["", f"Supported hosts ({len(SUPPORTED_HOSTS)}): {supported}",
                  "Run `sutra doctor` to probe every supported host."])
    return lines


def savings_reports(config_obj) -> dict:
    """The durable savings and request-stage reports, cached per refresh."""
    if "savings" in _CACHE:
        return _CACHE["savings"]  # type: ignore[return-value]
    report = request = None
    error = ""
    try:
        from . import metrics
        report = metrics.read_savings_log(config_obj.stats_path)
        request = metrics.read_request_log(config_obj.stats_path)
    except Exception as exc:
        error = redact_text(f"{type(exc).__name__}: {exc}")
    unreadable_files: list[str] = []
    for source in (report, request):
        for path in (source or {}).get("unreadable_files") or []:
            if path and path not in unreadable_files:
                unreadable_files.append(path)
    data = {"report": report, "request": request, "error": error,
            "unreadable_files": unreadable_files}
    _CACHE["savings"] = data
    return data


def _log_unreadable_files(report, request) -> list[str]:
    files: list[str] = []
    for source in (report or {}, request or {}):
        for path in (source or {}).get("unreadable_files") or []:
            if path and path not in files:
                files.append(path)
    return files


def _log_unreadable_lines(report, request) -> int:
    """Unparseable lines across both durable logs."""
    try:
        return (int((report or {}).get("unreadable") or 0)
                + int((request or {}).get("unreadable") or 0))
    except (TypeError, ValueError):
        return 0


def savings_log_problem(report, request, savings_error: str = "") -> str:
    """Why the durable savings logs cannot be trusted as a complete total.

    Returns a short phrase for the status strip/Next steps, or "" when the
    logs were readable and any zero total is genuinely zero records.
    """
    if savings_error:
        return "could not be read"
    if _log_unreadable_files(report, request):
        return "log file unreadable"
    records = (int((report or {}).get("records") or 0)
               + int((request or {}).get("records") or 0))
    unreadable = _log_unreadable_lines(report, request)
    if records == 0 and unreadable > 0:
        return f"{unreadable} unreadable log line(s), no valid records"
    return ""


def savings_lines(config_obj=None) -> list[str]:
    config_obj = config_obj or cfg()
    if config_obj is None:
        return config_error_lines()
    data = savings_reports(config_obj)
    if data.get("error"):
        return [
            "The savings log could not be read.",
            "",
            f"Reason: {data['error']}",
            "",
            f"Log: {short_path(config_obj.stats_path)}",
            "",
            "Run `sutra stats` to check the stats file, then press r.",
        ]
    report = data["report"] or {}
    request = data["request"] or {}
    summary = savings_summary(report, request)
    tool_records = int(report.get("records") or 0)
    request_records = int(request.get("records") or 0)
    unreadable_files = _log_unreadable_files(report, request)
    problem = savings_log_problem(report, request)
    lines: list[str] = []
    if problem and summary["records"] == 0:
        lines.extend([
            "◆ Savings — log unreadable",
            "",
            f"The durable savings log could not be read ({problem}).",
        ])
        for path in unreadable_files:
            lines.append(f"  Could not read: {short_path(path)}")
        lines.extend([
            f"Log: {short_path(report.get('path') or config_obj.stats_path)}",
            "",
            "Run `sutra stats` to check the stats file, then press r.",
        ])
        if request:
            lines.append(f"Request log: {short_path(request.get('path') or '')}")
            if request.get("unreadable"):
                lines.append(f"  Unreadable request lines: {request['unreadable']}")
        if report.get("unreadable"):
            lines.append(f"Unreadable lines skipped: {report['unreadable']}")
        return lines
    if summary["records"] == 0:
        lines.extend([
            "◆ Savings — nothing recorded yet",
            "",
            "No tool-result records yet.",
            "",
            "This panel will show how many bytes SUTRA kept out of",
            "model context: before → after sizes, percent smaller, and",
            "breakdowns by rule, tool and mode.",
            "An untouched installation legitimately has no records yet.",
            "",
            "Get started:",
            "  1. `sutra setup` wires detected agents to SUTRA.",
            "  2. Use a configured agent; each rewrite adds a record.",
            "  3. `sutra logs` prints newest records (sizes, rule, id).",
            f"Log: {short_path(report.get('path') or config_obj.stats_path)}",
            "",
            "Request stage",
            "  no request-stage rewrites recorded yet.",
        ])
        if request:
            lines.append(f"  log          {short_path(request.get('path') or '')}")
            if request.get("unreadable"):
                lines.append(f"  unreadable   {request['unreadable']}")
        if report.get("unreadable"):
            lines.append(f"Unreadable lines skipped: {report['unreadable']}")
        for path in unreadable_files:
            lines.append(f"Could not read: {short_path(path)}")
        return lines

    lines.extend([
        "◆ Savings at a glance",
        f"  [{progress_bar(summary['saved_pct'])}] {summary['saved_pct']:.1f}% smaller",
        f"You saved {summary['saved']:,} B ({summary['saved_pct']:.1f}%) across "
        f"{_rewrite_count(summary['records'])}",
        f"  {summary['saved']:,} B kept out of model context",
        f"  before → after: {summary['before']:,} B → {summary['after']:,} B",
        f"  tool results:  {summary['tool_saved']:,} B saved "
        f"({summary['tool_pct']:.1f}%) across {_rewrite_count(summary['tool_records'])}",
        f"  request stage: {summary['request_saved']:,} B removed "
        f"({summary['request_pct']:.1f}%) across "
        f"{_rewrite_count(summary['request_records'])}",
        f"  token estimate ~{summary['token_estimate']:,} "
        f"({BYTES_PER_TOKEN_ESTIMATE} B/token heuristic; not billing)",
        "  source: measured log bytes; not provider billing",
    ])
    if not getattr(config_obj, "enabled", True):
        lines.insert(len(lines) - 1,
                     "  ! SUTRA is off — these totals are historical from the logs.")
    if unreadable_files:
        lines.append("  ! Some log files could not be read: "
                     + ", ".join(short_path(path) for path in unreadable_files))
        lines.append("    Run `sutra stats` to check the stats file.")
    if _store_near_quota(store_info(config_obj)):
        lines.append("  ! Recovery store is nearly full — raise limits or lower TTL.")

    lines.append("")
    if tool_records:
        original = int(report.get("original_bytes") or 0)
        compressed = int(report.get("compressed_bytes") or 0)
        saved = int(report.get("saved_bytes") or 0)
        tool_pct = summary["tool_pct"]
        lines.extend([
            "◆ Tool-result savings",
            f"  rewrites     {tool_records:,}",
            f"  bytes        {original:,} before → {compressed:,} after",
            f"  saved        {saved:,} B ({tool_pct:.1f}%)",
            f"  before  [{progress_bar(100.0, 12)}] {format_bytes(original)} (100.0%)",
            f"  after   [{progress_bar(summary['tool_after_pct'], 12)}] "
            f"{format_bytes(compressed)} ({summary['tool_after_pct']:.1f}% of before)",
            f"  smaller [{progress_bar(tool_pct, 12)}] {tool_pct:.1f}%",
        ])
        top_rule = _top_breakdown(report.get("by_rule"))
        if top_rule:
            name, row, share = top_rule
            lines.append(
                f"  top rule     {name} — {int(row.get('saved_bytes') or 0):,} B "
                f"({share:.1f}% of saved)")
        top_tool = _top_breakdown(report.get("by_tool"))
        if top_tool:
            name, row, share = top_tool
            lines.append(
                f"  top tool     {name} — {int(row.get('saved_bytes') or 0):,} B "
                f"({share:.1f}% of saved)")
        if report.get("by_rule"):
            lines.extend(["", "  By rule (share of saved bytes)"])
            lines.extend(_share_rows(report.get("by_rule")))
        if report.get("by_tool"):
            lines.extend(["", "  By tool (share of saved bytes)"])
            lines.extend(_share_rows(report.get("by_tool")))
        if report.get("by_host"):
            lines.extend(["", "  By host (share of saved bytes)"])
            lines.extend(_share_rows(
                report.get("by_host"),
                labels={"unknown": HOST_UNKNOWN_LABEL}, max_width=32))
    else:
        lines.extend([
            "◆ Tool-result savings",
            "  No tool-result records yet.",
            "",
            "  Tool-result savings appear when an agent rewrites a tool result;",
            "  `sutra setup` wires detected agents and `sutra logs` shows records.",
            f"  Log: {short_path(report.get('path') or config_obj.stats_path)}",
        ])
        if report.get("unreadable"):
            lines.append(f"  Unreadable lines skipped: {report['unreadable']}")
        for path in report.get("unreadable_files") or []:
            lines.append(f"  Could not read: {short_path(path)}")

    lines.append("")
    if request_records:
        request_pct = summary["request_pct"]
        before = int(request.get("before") or 0)
        after = int(request.get("after") or 0)
        saved = int(request.get("saved") or 0)
        lines.extend([
            f"◆ Request stage — {saved:,} B ({request_pct:.1f}%) removed",
            f"  kept {saved:,} B out of request context across "
            f"{_rewrite_count(request_records)}",
            f"  rewrites     {request_records:,}",
            f"  bytes        {before:,} before → {after:,} after",
            f"  removed      {saved:,} B ({request_pct:.1f}%)",
            f"  before  [{progress_bar(100.0, 12)}] {format_bytes(before)} (100.0%)",
            f"  after   [{progress_bar(summary['request_after_pct'], 12)}] "
            f"{format_bytes(after)} ({summary['request_after_pct']:.1f}% of before)",
            f"  removed [{progress_bar(request_pct, 12)}] {request_pct:.1f}%",
        ])
        if request.get("first_at"):
            lines.append(f"  span         {request['first_at']} → {request.get('last_at', '')}")
        modes = request.get("by_mode") or {}
        rows = []
        for name, row in modes.items():
            if isinstance(row, dict):
                rows.append((str(name), int(row.get("saved") or 0),
                             int(row.get("records") or 0)))
        rows.sort(key=lambda item: (-item[1], item[0]))
        if rows:
            total = sum(item[1] for item in rows)
            width = max(8, min(10, max(len(item[0]) for item in rows[:8])))
            lines.append("  By mode (share of removed bytes)")
            for name, saved_row, records in rows[:8]:
                pct = (100.0 * saved_row / total) if total > 0 else 0.0
                lines.append(
                    f"    mode {name[:width]:<{width}} "
                    f"{_rewrite_count(records)} [{progress_bar(pct, 6)}] "
                    f"{pct:.1f}% {saved_row:,} B removed"
                )
            if len(rows) > 8:
                lines.append(f"    … and {len(rows) - 8} more")
        if request.get("by_host"):
            lines.append("  By host (share of removed bytes)")
            lines.extend(_share_rows(
                request.get("by_host"), saved_key="saved",
                saved_suffix=" removed",
                labels={"unknown": HOST_UNKNOWN_LABEL}, max_width=32))
        if request.get("unreadable"):
            lines.append(f"  unreadable   {request['unreadable']}")
    else:
        lines.append("Request stage")
        lines.append("  no request-stage rewrites recorded yet.")
        if request:
            lines.append(f"  log          {short_path(request.get('path') or '')}")
            if request.get("unreadable"):
                lines.append(f"  unreadable   {request['unreadable']}")

    lines.extend(["", "◆ Logs and notes"])
    if tool_records and report.get("first_at"):
        lines.append(f"  span         {report['first_at']} → {report.get('last_at', '')}")
    if tool_records and report.get("duration_ms_samples"):
        lines.append(
            f"  latency      p50 {report.get('duration_ms_p50', 0.0):g} ms · "
            f"p95 {report.get('duration_ms_p95', 0.0):g} ms "
            f"({report['duration_ms_samples']} sample(s))")
    files = report.get("files") or []
    if len(files) > 1:
        lines.append(f"  rotated log  {short_path(files[0])}")
    lines.append(f"  log          {short_path(report.get('path') or config_obj.stats_path)}")
    if request:
        request_files = request.get("files") or []
        if len(request_files) > 1:
            lines.append(f"  rotated request log {short_path(request_files[0])}")
        lines.append(f"  request log  {short_path(request.get('path') or '')}")
    extras = []
    if report.get("partial"):
        extras.append(f"partial={report['partial']}")
    if report.get("fail_open"):
        extras.append(f"fail_open={report['fail_open']}")
    if report.get("unreadable"):
        extras.append(f"unreadable={report['unreadable']}")
    for path in report.get("unreadable_files") or []:
        extras.append(f"unreadable file: {short_path(path)}")
    if extras:
        lines.append("  notes        " + "  ".join(extras))
    return lines


def recent_store_entries(directory: str, limit: int = 5) -> list[dict]:
    """Newest metadata records, read without touching data files or contents."""
    id_pattern = re.compile(r"^su_[0-9a-f]{32}$")
    found: list[dict] = []
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    for name in names:
        if not name.endswith(".json") or name.startswith("."):
            continue
        path = os.path.join(directory, name)
        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65_536:
                continue
            with open(path, "rb") as handle:
                raw = handle.read(65_536)
            meta = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(meta, dict):
            continue
        ident = str(meta.get("id") or name[:-5])
        if not id_pattern.match(ident):
            continue
        try:
            created = float(meta.get("created_at") or 0)
            size = max(0, int(meta.get("original_bytes") or 0))
        except (TypeError, ValueError):
            continue
        tool = str(meta.get("tool") or "")[:32]
        found.append({"at": created, "bytes": size, "tool": tool,
                      "id": ident[:14]})
    found.sort(key=lambda row: row["at"], reverse=True)
    return found[:limit]


def store_info(config_obj) -> dict:
    """Read-only recovery-store state and bounded metadata scan."""
    info: dict[str, object] = {
        "enabled": bool(config_obj.store_enabled),
        "directory": config_obj.store_dir,
        "key_file": config_obj.store_key_file,
        "ttl_hours": int(config_obj.store_ttl_hours),
        "max_bytes": int(config_obj.store_max_bytes),
        "max_entry_bytes": int(config_obj.store_max_entry_bytes),
        "max_entries": int(config_obj.store_max_entries),
        "recovery_max_bytes": int(config_obj.recovery_max_bytes),
        "recovery_max_matches": int(config_obj.recovery_max_matches),
        "entries": None,
        "bytes": None,
        "error": "",
        "exists": False,
        "recent": [],
        "warning": "",
    }
    directory = str(config_obj.store_dir)
    try:
        info["exists"] = os.path.isdir(directory)
        present = os.path.lexists(directory)
    except OSError:
        info["exists"] = False
        present = False
    if present and not info["exists"]:
        info["error"] = "path is not a directory"
    elif not info["exists"]:
        parent = directory
        while parent and not os.path.exists(parent):
            nxt = os.path.dirname(parent)
            if nxt == parent:
                break
            parent = nxt
        if parent and os.path.exists(parent) and not os.path.isdir(parent):
            info["error"] = "parent path is not a directory"
        elif (info["enabled"] and parent
              and os.path.isdir(parent)
              and not os.access(parent, os.W_OK | os.X_OK)):
            info["error"] = "parent directory is not writable"
    elif info["enabled"] and not os.access(directory, os.R_OK | os.X_OK):
        info["error"] = "directory is not readable"
    try:
        from . import store as _store
        store = _store.store_from_env()
        entries, total = store.usage()
        info["entries"] = int(entries)
        info["bytes"] = int(total)
    except Exception as exc:
        if not info["error"]:
            info["error"] = redact_text(f"{type(exc).__name__}: {exc}")
    if info["exists"] and not info["error"]:
        try:
            info["recent"] = recent_store_entries(directory)
        except Exception:
            info["recent"] = []
    return info


def store_lines(config_obj=None) -> list[str]:
    config_obj = config_obj or cfg()
    if config_obj is None:
        return config_error_lines()
    info = store_info(config_obj)
    import_ok = not bool(info.get("error"))
    lines = ["◆ Recovery store"]
    lines.append(f"  enabled      {_onoff(info['enabled'])}")
    if not info["enabled"]:
        lines.append("  SUTRA_STORE=0: originals are not retained; any entries "
                     "below are existing on disk and no longer written or pruned here.")
    if info.get("error"):
        lines.append(f"  status       unavailable ({info['error']})")
        lines.append("  entries      unknown")
        lines.append("  size         unknown")
    elif info.get("entries") is not None:
        lines.append(f"  entries      {int(info['entries']):,} / {int(info['max_entries']):,}")
        lines.append(f"  size         {format_bytes(info['bytes'])} / "
                     f"{format_bytes(info['max_bytes'])}")
        if _store_near_quota(info):
            pct = (100.0 * int(info["entries"]) / int(info["max_entries"])
                   if int(info["max_entries"]) else 0.0)
            lines.append(f"  ! Store nearly full: {pct:.0f}% of the entry quota "
                         "(set SUTRA_STORE_MAX_ENTRIES or lower SUTRA_STORE_TTL_HOURS)")
    else:
        lines.append("  entries      unknown")
        lines.append("  size         unknown")
    lines.append(f"  path         {short_path(info['directory'])}")
    if info.get("error"):
        lines.append(f"  directory    invalid ({info['error']})")
    else:
        lines.append(f"  directory    {'present' if info['exists'] else 'not created yet'}")
    lines.append(f"  entry cap    {format_bytes(info['max_entry_bytes'])} per entry")
    lines.append(f"  ttl          {int(info['ttl_hours'])} h "
                 f"({int(info['ttl_hours']) / 24:g} days)")
    lines.append(f"  recovery cap {format_bytes(info['recovery_max_bytes'])}, "
                 f"{int(info['recovery_max_matches'])} match(es)")
    recent = info.get("recent") or []
    if recent:
        lines.append("")
        lines.append("Recent entries (metadata only; contents are never shown)")
        for row in recent:
            try:
                at = (time.strftime("%Y-%m-%d %H:%M:%S",
                                    time.localtime(float(row.get("at") or 0)))
                      if row.get("at") else "?")
            except (OSError, ValueError, OverflowError):
                at = "?"
            lines.append(f"  {at}  {str(row.get('id', '')):<14}  "
                         f"{int(row.get('bytes') or 0):>9,} B  "
                         f"{redact_text(row.get('tool') or '-')}")
    elif info["exists"] and import_ok:
        lines.append("")
        lines.append("No entries in the store.")
    lines.append("")
    if import_ok and info["enabled"] and not _store_near_quota(info):
        lines.append("  ✓ Store available for exact recovery")
    lines.append("Read-only: the dashboard never prunes or rewrites the store.")
    return lines


MODE_DESCRIPTIONS = {
    "off": "disables SUTRA completely: no compression, markers, store writes or request changes",
    "balanced": "essential format and wording plans; 25% request floor",
    "aggressive": "more passes and combinations; 10% request floor; deeper search, slower",
    "beast": "largest bounded search; triple combinations; 0% floor; slowest",
}
MODE_NAMES = ("off", "balanced", "aggressive", "beast")


def mode_policies() -> dict:
    from . import mode_policy
    return mode_policy.MODE_POLICIES


def current_mode_index() -> int:
    """Index of the resolved mode in ``MODE_NAMES`` (0 when unavailable)."""
    try:
        config_obj = cfg()
        mode = getattr(config_obj, "mode", "") if config_obj is not None else ""
    except Exception:
        mode = ""
    try:
        return MODE_NAMES.index(str(mode))
    except ValueError:
        return 0


def _policy_block(mode: str, policy, current: bool,
                  selected: bool = False) -> list[str]:
    marker = "▸ " if selected else "  "
    plans = ", ".join(policy.plans) if policy.plans else "none"
    request = policy.request
    cap = ("none" if policy.adaptive_result_cap is None
           else f"{int(policy.adaptive_result_cap):,} B")
    lines = [
        f"{marker}{mode}" + ("  — current" if current else ""),
        f"    {MODE_DESCRIPTIONS.get(mode, '')}",
        f"    passes {policy.passes}  plans {plans}",
        f"    combine {_yes_no(policy.combine)}  triple {_yes_no(policy.triple)}"
        f"  language {_onoff(policy.language)}",
        f"    reuse {policy.reuse}  budget {policy.budget_ms:g} ms"
        f"  min saved {policy.min_saved_bytes:,} B",
        f"    payload max {format_bytes(policy.max_payload_bytes)}",
        f"    request {_onoff(request.enabled)}  keep_last {request.keep_last}"
        f"  max_messages {request.max_messages}",
        f"    min_message {format_bytes(request.min_message_bytes)}"
        f"  min_request {format_bytes(request.min_request_bytes)}",
        f"    floor {request.min_saving_percent}%  preview {_onoff(request.preview)}"
        f" ({format_bytes(request.preview_head)} / {format_bytes(request.preview_tail)})",
        f"    adaptive cap {cap}  policy {policy.policy_level}",
        f"    enhanced parsers {_onoff(policy.enhanced_parsers)}",
    ]
    return lines


def modes_lines(selected: int | None = None) -> list[str]:
    config_obj = cfg()
    if config_obj is None:
        return config_error_lines()
    from . import config as _config
    policies = mode_policies()
    current = config_obj.mode
    if selected is None:
        selected = current_mode_index()
    try:
        selected_index = int(selected)
    except (TypeError, ValueError):
        selected_index = 0
    selected_index = max(0, min(len(MODE_NAMES) - 1, selected_index))
    mode_file = short_path(_config.mode_file_path())
    lines = [
        "◆ Modes",
        f"Current mode: {current} (source: {config_obj.mode_source})",
        f"Mode file: {mode_file}",
    ]
    if os.environ.get("SUTRA_MODE", "").strip():
        lines.append("SUTRA_MODE is set explicitly: the environment overrides "
                     "the mode file. Choosing here still writes the file, "
                     "but this environment wins until it is unset.")
    lines.append("")
    for index, name in enumerate(MODE_NAMES):
        policy = policies.get(name)
        if policy is not None:
            lines.extend(_policy_block(name, policy, name == current,
                                       selected=index == selected_index))
            lines.append("")
    return lines


def mode_items(config_obj=None) -> tuple[list[dict], int]:
    if config_obj is None:
        config_obj = cfg()
    from . import mode_policy
    current = (getattr(config_obj, "mode", mode_policy.DEFAULT_MODE)
               if config_obj is not None else mode_policy.DEFAULT_MODE)
    items: list[dict] = []
    index = 0
    for position, name in enumerate(MODE_NAMES):
        label = name
        if name == current:
            label += "  — current"
            index = position
        description = MODE_DESCRIPTIONS.get(name)
        if description:
            label = f"{label}  — {description}"
        items.append({"label": label, "value": name})
    return items, index


def save_mode(mode: str, *, dry: bool = False) -> str:
    """Persist the chosen mode via ``config.write_mode``; return a message."""
    from . import config as _config
    value = str(mode or "").strip().lower()
    if dry:
        if value not in _config.MODES:
            raise ValueError(f"unknown mode {mode!r}; choose {', '.join(_config.MODES)}")
        return (f"dry run: would save mode {value} to "
                f"{short_path(_config.mode_file_path())}")
    path = _config.write_mode(value)
    clear_cache()
    message = f"mode saved: {value} -> {short_path(path)}"
    if os.environ.get("SUTRA_MODE", "").strip():
        message += " (SUTRA_MODE env still overrides this session)"
    return message


def settings_rows(config_obj=None) -> list[dict]:
    """Selectable Settings rows in display order, with their env variable."""
    if config_obj is None:
        config_obj = cfg()
    if config_obj is None:
        return []
    rows = [
        {"label": "Enabled", "env": "SUTRA_ENABLED"},
        {"label": "Mode", "env": "SUTRA_MODE"},
        {"label": "Policy level", "env": "SUTRA_POLICY"},
        {"label": "Max bytes", "env": "SUTRA_MAX_BYTES"},
        {"label": "Head bytes", "env": "SUTRA_HEAD_BYTES"},
        {"label": "Tail bytes", "env": "SUTRA_TAIL_BYTES"},
        {"label": "Max tokens", "env": "SUTRA_MAX_TOKENS"},
        {"label": "Tokenizer", "env": "SUTRA_TOKENIZER"},
        {"label": "Reuse", "env": "SUTRA_REUSE"},
        {"label": "Reuse min bytes", "env": "SUTRA_REUSE_MIN_BYTES"},
        {"label": "Search mode", "env": "SUTRA_SEARCH"},
        {"label": "Search passes", "env": "SUTRA_SEARCH_PASSES"},
        {"label": "Search budget", "env": "SUTRA_SEARCH_BUDGET_MS"},
        {"label": "Language", "env": "SUTRA_LANGUAGE"},
        {"label": "Search overhead", "env": "SUTRA_SEARCH_OVERHEAD"},
        {"label": "Mode file", "env": "SUTRA_MODE_FILE"},
        {"label": "Stats path", "env": "SUTRA_STATS_FILE"},
        {"label": "Stats max bytes", "env": "SUTRA_STATS_MAX_BYTES"},
        {"label": "Store directory", "env": "SUTRA_STORE_DIR"},
        {"label": "Store key file", "env": "SUTRA_STORE_KEY_FILE"},
        {"label": "Replay path", "env": "SUTRA_REPLAY_FILE"},
    ]
    if getattr(config_obj, "ledger_path", None):
        rows.append({"label": "Ledger path", "env": "SUTRA_LEDGER_FILE"})
    rows.extend([
        {"label": "Request enabled", "env": "SUTRA_PROMPT"},
        {"label": "Keep last", "env": "SUTRA_PROMPT_KEEP_LAST"},
        {"label": "Min message bytes", "env": "SUTRA_PROMPT_MIN_MESSAGE_BYTES"},
        {"label": "Min request bytes", "env": "SUTRA_PROMPT_MIN_REQUEST_BYTES"},
        {"label": "Min saving %", "env": "SUTRA_PROMPT_MIN_SAVING_PERCENT"},
        {"label": "Max messages", "env": "SUTRA_PROMPT_MAX_MESSAGES"},
        {"label": "Store host result", "env": "SUTRA_PROMPT_STORE_HOST"},
        {"label": "Preview", "env": "SUTRA_PROMPT_PREVIEW"},
        {"label": "Preview head/tail", "env": "SUTRA_PROMPT_PREVIEW_HEAD"},
        {"label": "Store enabled", "env": "SUTRA_STORE"},
        {"label": "Store TTL hours", "env": "SUTRA_STORE_TTL_HOURS"},
        {"label": "Store max bytes", "env": "SUTRA_STORE_MAX_BYTES"},
        {"label": "Store max entry bytes", "env": "SUTRA_STORE_MAX_ENTRY_BYTES"},
        {"label": "Store max entries", "env": "SUTRA_STORE_MAX_ENTRIES"},
        {"label": "Recovery max bytes", "env": "SUTRA_RECOVERY_MAX_BYTES"},
        {"label": "Recovery max matches", "env": "SUTRA_RECOVERY_MAX_MATCHES"},
        {"label": "Replay enabled", "env": "SUTRA_REPLAY"},
        {"label": "Replay TTL seconds", "env": "SUTRA_REPLAY_TTL_SECONDS"},
        {"label": "Replay max entries", "env": "SUTRA_REPLAY_MAX_ENTRIES"},
        {"label": "Replay max result bytes", "env": "SUTRA_REPLAY_MAX_RESULT_BYTES"},
        {"label": "Telemetry enabled", "env": "SUTRA_TELEMETRY"},
        {"label": "Telemetry endpoint", "env": "SUTRA_TELEMETRY_ENDPOINT"},
        {"label": "Telemetry sample rate", "env": "SUTRA_TELEMETRY_SAMPLE_RATE"},
    ])
    return rows


def _settings_marker(selected_index: int | None, row_index: int) -> str:
    return ("▸ " if selected_index is not None
            and row_index == selected_index else "  ")


def _settings_row_factory(selected_index: int | None):
    """Build one settings row at a time, numbering rows across sections."""
    row_index = -1

    def hint(name: str) -> str:
        if not name:
            return ""
        suffix = " set" if os.environ.get(name, "").strip() else ""
        return f"  [{name}{suffix}]"

    def row(label: str, value, env_name: str = "") -> str:
        nonlocal row_index
        row_index += 1
        marker = _settings_marker(selected_index, row_index)
        return f"{marker}{label:<24}{value}{hint(env_name)}"

    return row


def _settings_general_lines(config_obj, row) -> list[str]:
    return [
        "◆ General",
        row("Enabled", _onoff(config_obj.enabled), "SUTRA_ENABLED"),
        row("Mode", f"{config_obj.mode} (source: {config_obj.mode_source})",
            "SUTRA_MODE"),
        row("Policy level", config_obj.policy_mode or "off", "SUTRA_POLICY"),
        row("Max bytes", f"{config_obj.max_bytes:,}", "SUTRA_MAX_BYTES"),
        row("Head bytes", f"{config_obj.head_bytes:,}", "SUTRA_HEAD_BYTES"),
        row("Tail bytes", f"{config_obj.tail_bytes:,}", "SUTRA_TAIL_BYTES"),
        row("Max tokens",
            "none" if config_obj.max_tokens is None
            else f"{config_obj.max_tokens:,}", "SUTRA_MAX_TOKENS"),
        row("Tokenizer", config_obj.tokenizer, "SUTRA_TOKENIZER"),
        row("Reuse", f"{_onoff(config_obj.reuse)} "
            f"(active {_onoff(config_obj.reuse_active)})", "SUTRA_REUSE"),
        row("Reuse min bytes", f"{config_obj.reuse_min_bytes:,}",
            "SUTRA_REUSE_MIN_BYTES"),
        row("Search mode", config_obj.search_mode, "SUTRA_SEARCH"),
        row("Search passes", f"{config_obj.search_passes:,}",
            "SUTRA_SEARCH_PASSES"),
        row("Search budget", f"{config_obj.search_budget_ms:,} ms",
            "SUTRA_SEARCH_BUDGET_MS"),
        row("Language", _onoff(config_obj.language), "SUTRA_LANGUAGE"),
        row("Search overhead", config_obj.search_overhead,
            "SUTRA_SEARCH_OVERHEAD"),
    ]


def _settings_policy_lines(policy, policy_error: str) -> list[str]:
    lines = ["◆ Mode policy (resolved, read-only)"]
    if policy is not None:
        lines.append(f"  passes                 {policy.passes}")
        lines.append(f"  plans                  {', '.join(policy.plans) or 'none'}")
        lines.append(f"  combine / triple       {_onoff(policy.combine)} / {_onoff(policy.triple)}")
        lines.append(f"  reuse                  {policy.reuse}")
        lines.append(f"  budget                 {policy.budget_ms:g} ms")
        lines.append(f"  min saved bytes        {policy.min_saved_bytes:,}")
        lines.append(f"  max payload bytes      {policy.max_payload_bytes:,}")
        cap = ("none" if policy.adaptive_result_cap is None
               else f"{policy.adaptive_result_cap:,}")
        lines.append(f"  adaptive result cap    {cap}")
        lines.append(f"  policy level           {policy.policy_level}")
        lines.append(f"  enhanced parsers       {_onoff(policy.enhanced_parsers)}")
    elif policy_error:
        lines.append(f"  policy could not be resolved: {policy_error}")
    return lines


def _settings_request_lines(config_obj, row) -> list[str]:
    return [
        "◆ Request stage",
        row("Request enabled", _onoff(config_obj.prompt_enabled), "SUTRA_PROMPT"),
        row("Keep last", f"{config_obj.prompt_keep_last:,}",
            "SUTRA_PROMPT_KEEP_LAST"),
        row("Min message bytes", f"{config_obj.prompt_min_message_bytes:,}",
            "SUTRA_PROMPT_MIN_MESSAGE_BYTES"),
        row("Min request bytes", f"{config_obj.prompt_min_request_bytes:,}",
            "SUTRA_PROMPT_MIN_REQUEST_BYTES"),
        row("Min saving %", f"{config_obj.prompt_min_saving_percent}%",
            "SUTRA_PROMPT_MIN_SAVING_PERCENT"),
        row("Max messages", f"{config_obj.prompt_max_messages:,}",
            "SUTRA_PROMPT_MAX_MESSAGES"),
        row("Store host result", _onoff(config_obj.prompt_store_host),
            "SUTRA_PROMPT_STORE_HOST"),
        row("Preview", _onoff(config_obj.prompt_preview),
            "SUTRA_PROMPT_PREVIEW"),
        row("Preview head/tail",
            f"{config_obj.prompt_preview_head:,} / "
            f"{config_obj.prompt_preview_tail:,}",
            "SUTRA_PROMPT_PREVIEW_HEAD"),
    ]


def _settings_store_lines(config_obj, row) -> list[str]:
    return [
        "◆ Recovery store",
        row("Store enabled", _onoff(config_obj.store_enabled), "SUTRA_STORE"),
        row("Store TTL hours", f"{config_obj.store_ttl_hours:,}",
            "SUTRA_STORE_TTL_HOURS"),
        row("Store max bytes", f"{config_obj.store_max_bytes:,}",
            "SUTRA_STORE_MAX_BYTES"),
        row("Store max entry bytes", f"{config_obj.store_max_entry_bytes:,}",
            "SUTRA_STORE_MAX_ENTRY_BYTES"),
        row("Store max entries", f"{config_obj.store_max_entries:,}",
            "SUTRA_STORE_MAX_ENTRIES"),
        row("Recovery max bytes", f"{config_obj.recovery_max_bytes:,}",
            "SUTRA_RECOVERY_MAX_BYTES"),
        row("Recovery max matches", f"{config_obj.recovery_max_matches:,}",
            "SUTRA_RECOVERY_MAX_MATCHES"),
        row("Replay enabled", _onoff(config_obj.replay_enabled),
            "SUTRA_REPLAY"),
        row("Replay TTL seconds", f"{config_obj.replay_ttl_seconds:,}",
            "SUTRA_REPLAY_TTL_SECONDS"),
        row("Replay max entries", f"{config_obj.replay_max_entries:,}",
            "SUTRA_REPLAY_MAX_ENTRIES"),
        row("Replay max result bytes",
            f"{config_obj.replay_max_result_bytes:,}",
            "SUTRA_REPLAY_MAX_RESULT_BYTES"),
    ]


def _settings_telemetry_lines(config_obj, row) -> list[str]:
    if os.environ.get("SUTRA_TELEMETRY_ENDPOINT", "").strip():
        endpoint = "configured (value not shown)"
    elif config_obj.telemetry_enabled:
        endpoint = "default localhost:4318"
    else:
        endpoint = "default localhost:4318 (telemetry off)"
    return [
        "◆ Telemetry",
        row("Telemetry enabled", _onoff(config_obj.telemetry_enabled),
            "SUTRA_TELEMETRY"),
        row("Telemetry endpoint", endpoint,
            "SUTRA_TELEMETRY_ENDPOINT"),
        row("Telemetry sample rate",
            f"{config_obj.telemetry_sample_rate:g}",
            "SUTRA_TELEMETRY_SAMPLE_RATE"),
    ]


def _settings_path_lines(config_obj, row, mode_file: str) -> list[str]:
    lines = [
        "◆ Paths",
        row("Mode file", short_path(mode_file), "SUTRA_MODE_FILE"),
        row("Stats path", short_path(config_obj.stats_path),
            "SUTRA_STATS_FILE"),
        row("Stats max bytes", f"{config_obj.stats_max_bytes:,}",
            "SUTRA_STATS_MAX_BYTES"),
        row("Store directory", short_path(config_obj.store_dir),
            "SUTRA_STORE_DIR"),
        row("Store key file", short_path(config_obj.store_key_file),
            "SUTRA_STORE_KEY_FILE"),
        row("Replay path", short_path(config_obj.replay_path),
            "SUTRA_REPLAY_FILE"),
    ]
    if config_obj.ledger_path:
        lines.append(row("Ledger path", short_path(config_obj.ledger_path),
                         "SUTRA_LEDGER_FILE"))
    return lines


def settings_lines(selected: int | None = None) -> list[str]:
    """The resolved settings, with env hints and redacted paths; never secrets."""
    config_obj = cfg()
    if config_obj is None:
        return config_error_lines()
    try:
        policy = config_obj.mode_policy
    except Exception as exc:
        policy = None
        policy_error = redact_text(f"{type(exc).__name__}: {exc}")
    else:
        policy_error = ""
    from . import config as _config

    rows = settings_rows(config_obj)
    selected_index: int | None = None
    if selected is not None:
        try:
            selected_index = int(selected)
        except (TypeError, ValueError):
            selected_index = 0
        if rows:
            selected_index = max(0, min(len(rows) - 1, selected_index))
    row = _settings_row_factory(selected_index)
    active_env = sorted(
        name for name in _SUTRA_ENV_NAMES if os.environ.get(name, "").strip())
    lines = [
        "◆ Resolved settings — read-only",
        "Paths are redacted and no secrets are shown.",
        "Only Mode changes here (Enter opens the picker); other rows are "
        "read-only and Enter names the environment variable to set.",
        "",
    ]
    sections = (
        _settings_general_lines(config_obj, row),
        _settings_path_lines(config_obj, row, _config.mode_file_path()),
        _settings_policy_lines(policy, policy_error),
        _settings_request_lines(config_obj, row),
        _settings_store_lines(config_obj, row),
        _settings_telemetry_lines(config_obj, row),
    )
    for section in sections:
        lines.extend(section)
        lines.append("")
    if active_env:
        lines.append("Environment variables set: " + ", ".join(active_env))
    else:
        lines.append("Environment variables set: none")
    return lines


_SUTRA_ENV_NAMES = (
    "SUTRA_ENABLED", "SUTRA_MODE", "SUTRA_MODE_FILE", "SUTRA_POLICY",
    "SUTRA_MAX_BYTES", "SUTRA_HEAD_BYTES", "SUTRA_TAIL_BYTES",
    "SUTRA_MAX_TOKENS", "SUTRA_TOKENIZER", "SUTRA_REUSE",
    "SUTRA_REUSE_MIN_BYTES", "SUTRA_SEARCH", "SUTRA_SEARCH_PASSES",
    "SUTRA_SEARCH_BUDGET_MS", "SUTRA_LANGUAGE", "SUTRA_SEARCH_OVERHEAD",
    "SUTRA_PROMPT", "SUTRA_PROMPT_KEEP_LAST", "SUTRA_PROMPT_MIN_MESSAGE_BYTES",
    "SUTRA_PROMPT_MIN_REQUEST_BYTES", "SUTRA_PROMPT_MIN_SAVING_PERCENT",
    "SUTRA_PROMPT_MAX_MESSAGES", "SUTRA_PROMPT_STORE_HOST",
    "SUTRA_PROMPT_PREVIEW", "SUTRA_PROMPT_PREVIEW_HEAD",
    "SUTRA_PROMPT_PREVIEW_TAIL", "SUTRA_STORE", "SUTRA_STORE_DIR",
    "SUTRA_STORE_TTL_HOURS", "SUTRA_STORE_MAX_BYTES",
    "SUTRA_STORE_MAX_ENTRY_BYTES", "SUTRA_STORE_MAX_ENTRIES",
    "SUTRA_RECOVERY_MAX_BYTES", "SUTRA_RECOVERY_MAX_MATCHES",
    "SUTRA_REPLAY", "SUTRA_REPLAY_FILE", "SUTRA_REPLAY_TTL_SECONDS",
    "SUTRA_REPLAY_MAX_ENTRIES", "SUTRA_REPLAY_MAX_RESULT_BYTES",
    "SUTRA_TELEMETRY", "SUTRA_TELEMETRY_ENDPOINT",
    "SUTRA_TELEMETRY_SAMPLE_RATE", "SUTRA_STATS_FILE", "SUTRA_STATS_MAX_BYTES",
    "SUTRA_LEDGER_FILE", "SUTRA_HOST",
)


def dashboard_lines() -> list[str]:
    config_obj = cfg()
    if config_obj is None:
        return config_error_lines()
    try:
        policy = config_obj.mode_policy
    except Exception as exc:
        return ["The mode policy could not be resolved.",
                "", f"Reason: {redact_text(f'{type(exc).__name__}: {exc}')}"]
    from . import config as _config
    hosts = host_rows()
    configured = sum(1 for row in hosts if row.get("configured"))
    savings = savings_reports(config_obj)
    savings_error = savings.get("error") or ""
    report = savings.get("report") or {}
    request = savings.get("request") or {}
    info = store_info(config_obj)
    summary = savings_summary(report, request, savings_error)
    lines = _dashboard_hero_lines(summary, savings_error, request=request,
                                  report=report, config_obj=config_obj,
                                  configured=configured)
    if not getattr(config_obj, "enabled", True):
        lines.append("  ! SUTRA is off — nothing will be optimized.")
    elif _store_near_quota(info):
        lines.append("  ! Recovery store is nearly full — see Store and Next steps.")
    lines.extend(["", "◆ Next steps"])
    lines.extend(next_steps_lines(config_obj, report, request, hosts, info,
                                  savings_error))
    lines.extend(["", "◆ Configuration"])
    lines.append(f"Enabled          {_onoff(config_obj.enabled)}")
    lines.append(f"Mode             {config_obj.mode} (source: {config_obj.mode_source})")
    lines.append(f"Policy level     {config_obj.policy_mode or policy.policy_level}")
    lines.append(f"Mode file        {short_path(_config.mode_file_path())}")
    request_policy = policy.request
    lines.append(f"Request stage    {_onoff(request_policy.enabled)}  "
                 f"floor {request_policy.min_saving_percent}%  "
                 f"max_messages {request_policy.max_messages}  "
                 f"keep_last {request_policy.keep_last}")
    lines.append(f"Optimizer        {policy.passes} pass(es)  "
                 f"plans: {', '.join(policy.plans) or 'none'}")
    lines.append(f"Reuse            {policy.reuse} "
                 f"(active {_onoff(config_obj.reuse_active)})")
    cap = ("none" if policy.adaptive_result_cap is None
           else f"{policy.adaptive_result_cap:,} B")
    lines.append(f"Adaptive cap     {cap}")
    lines.append(f"Enhanced parsers {_onoff(policy.enhanced_parsers)}")
    lines.append(f"Telemetry        {_onoff(config_obj.telemetry_enabled)}")
    lines.extend(["", "◆ Logs and totals"])
    if savings_error:
        lines.append(f"Tool results     unavailable ({savings_error})")
        lines.append("Request stage    unavailable")
    else:
        records = int(report.get("records") or 0)
        saved = int(report.get("saved_bytes") or 0)
        lines.append(f"Tool results     {records:,} rewrite(s), {saved:,} B saved "
                     f"({report.get('saved_pct', 0.0)}%)")
        req_records = int(request.get("records") or 0)
        req_saved = int(request.get("saved") or 0)
        lines.append(f"Request stage    {req_records:,} rewrite(s), "
                     f"{req_saved:,} B removed "
                     f"({request.get('saved_pct', 0.0)}%)")
    if info.get("error"):
        store_state = f"unavailable ({info['error']})"
    elif info.get("entries") is not None:
        store_state = (f"{int(info['entries']):,} / {int(info['max_entries']):,} entries · "
                       f"{format_bytes(info['bytes'])} / {format_bytes(info['max_bytes'])}")
    else:
        store_state = "unknown"
    lines.append(f"Store            {store_state}")
    lines.append(f"Store path       {short_path(config_obj.store_dir)}")
    lines.append(f"Stats log        {short_path(config_obj.stats_path)}")
    lines.append(f"Hosts            {configured} configured")
    return lines


def help_lines() -> list[str]:
    return [
        "◆ SUTRA Help",
        "",
        "Keys — the same on Linux and Windows",
        "  1-8, Tab, ← →      change panel (1-7 panels, 8 is Help)",
        "  ↑ ↓, j k           select a row on Modes, Hosts and Settings;",
        "                     scroll the panel at a selection edge or when",
        "                     content overflows on other panels",
        "  PgUp/PgDn          scroll by one screen, clamped to the content",
        "  Home / End, g / G  first or last visible position",
        "  r                  read everything again",
        "  d                  run the live Doctor report in the background",
        "  m                  open the mode picker from anywhere",
        "  Enter              apply the selected mode (Modes), open the",
        "                     picker on the Settings Mode row, show a host",
        "                     doctor command (Hosts), or select in a picker",
        "  Esc                cancel a picker or prompt; in Help it returns",
        "                     to the previous panel (it never quits outside",
        "                     a picker; use q or Ctrl-C to quit)",
        "  ?                  open this Help panel",
        "  q, Ctrl-C          quit",
        "",
        "Panels",
        "  Dashboard   hero for measured savings: bytes kept out of context,",
        "              percent smaller, before → after, rewrites, request",
        "              stage, labelled token estimate and source line; then",
        "              prioritised Next steps and configuration/log totals",
        "  Hosts       integration status rows with per-host savings, hosts",
        "              seen only in the savings log, and supported-host scope;",
        "              Enter shows the selected host's sutra doctor command",
        "  Savings     combined measured story, before/after bars, by-rule,",
        "              by-tool, by-host and by-mode shares, request stage",
        "              and log notes",
        "  Store       recovery store state, quota, TTL, path and recent",
        "              metadata (original contents are never shown)",
        "  Modes       current mode, source, environment override notice and",
        "              the full mode table; ↑↓ select, Enter saves the mode",
        "  Settings    resolved settings, paths and env hints (read-only",
        "              except the Mode row, which opens the mode picker)",
        "  Doctor      live sutra doctor checks, run on demand in the",
        "              background; plain/JSON output prints the command",
        "  Help        this reference",
        "",
        "Savings numbers are measured log bytes rewritten or removed,",
        "not provider billing. The token estimate is a 4 B/token heuristic,",
        "not measured provider tokens; in-process provider counters are",
        "not on disk and are not shown. Modes never guarantee a saving.",
        "",
        "Display and non-interactive modes",
        "  sutra --plain           print data panels and exit (pipes, logs)",
        "  sutra --json            one redacted machine-readable document",
        "  sutra --accessible      flat labelled linear report, no box art",
        "  sutra --ascii           ASCII glyphs only",
        "  sutra --no-color        no colour escapes (NO_COLOR also works)",
        "  sutra --theme dark|light|auto|ansi|mono",
        "  sutra --dry-run         explain mode changes but never write",
        "  SUTRA_TUI_THEME and COLORFGBG inform the auto theme.",
        "",
        "Data sources and limits",
        "  Dashboard, Settings  config.resolve(): the resolved settings",
        "  Hosts                cli._rows() and discovery for manual clients",
        "  Savings              metrics.read_savings_log and read_request_log",
        "                       over the durable JSONL logs (rotation included)",
        "  Store                store.store_from_env().usage() and entry metadata;",
        "                       original contents are never read or shown",
        "  Modes                mode_policy.MODE_POLICIES and the mode file",
        "  Doctor               the live `sutra doctor` report, on demand",
        "",
        "The dashboard only reads, except choosing a mode writes the mode file",
        "through config.write_mode. Paths under your home directory are shown as ~.",
    ]


def _doctor_verdict(report: dict) -> tuple[str, str]:
    """(verdict, reason) for one structured doctor report."""
    client = str(report.get("client") or "?")
    status = str(report.get("status") or "")
    checks = report.get("checks") or []
    if report.get("error"):
        return "error", redact_text(str(report.get("error")))
    if status in ("not-installed", "not-detected"):
        return ("not installed" if status == "not-installed"
                else "not detected"), ""
    if status == "manual":
        return "MCP-only", "add the sutra MCP server by hand"
    failed = next((check for check in checks
                   if check.get("status") == "fail"), None)
    skipped = next((check for check in checks
                    if check.get("status") == "skip"), None)
    if failed:
        return "failed", redact_text(str(failed.get("detail") or ""))
    if status == "pass" or (report.get("ok") is True and status != "partial"):
        summary = " ".join(f"{c.get('name')}={c.get('status')}"
                           for c in checks)
        return "working", summary
    if status == "partial":
        if client == "openchamber" and skipped and (
                "not found" in str(skipped.get("detail") or "").lower()):
            return "not detected", "OpenCode plugin shared; OpenChamber not found"
        reason = redact_text(str((skipped or failed or {}).get("detail") or ""))
        summary = " ".join(f"{c.get('name')}={c.get('status')}"
                           for c in checks)
        if summary and reason:
            reason = f"{summary} · reason: {reason}"
        elif summary:
            reason = summary
        return "needs attention", reason
    if report.get("ok") is False:
        reason = report.get("probe")
        if not isinstance(reason, str):
            reason = ""
        problems = report.get("problems") or []
        if problems:
            reason = "; ".join(redact_text(str(p)) for p in problems)
        return "needs attention", redact_text(reason)
    return "working", ""


def _format_doctor_reports(reports: list[dict]) -> list[str]:
    """A TUI-native Doctor summary; no ASCII report borders pasted in."""
    counts = {"working": 0, "needs attention": 0, "failed": 0,
              "not installed": 0, "not detected": 0, "error": 0,
              "MCP-only": 0}
    rows: list[tuple[str, str, str]] = []
    for report in reports:
        client = str(report.get("client") or "?")
        verdict, reason = _doctor_verdict(report)
        counts[verdict] = counts.get(verdict, 0) + 1
        rows.append((client, verdict, reason))
    summary_parts = []
    for key, label in (("working", "working"),
                       ("needs attention", "needs attention"),
                       ("failed", "failed"),
                       ("not detected", "not detected"),
                       ("not installed", "not installed"),
                       ("MCP-only", "MCP-only"),
                       ("error", "error")):
        if counts.get(key):
            summary_parts.append(f"{counts[key]} {label}")
    lines = [
        "◆ Doctor report",
        "  Summary: " + " · ".join(summary_parts),
        "",
    ]
    width = max(8, min(14, max((len(row[0]) for row in rows), default=8)))
    for client, verdict, reason in rows:
        lines.append(f"  {client:<{width}}  {verdict}")
    details = [(client, reason) for client, verdict, reason in rows
               if reason and verdict in ("needs attention", "failed",
                                         "error", "not detected", "MCP-only")]
    if details:
        lines.append("")
        lines.append("◆ Details")
        marker = {"failed": "✗", "error": "✗", "needs attention": "!",
                  "not detected": "·", "MCP-only": "·"}
        for client, reason in details:
            verdict = next(v for c, v, _r in rows if c == client)
            lines.append(f"  {marker.get(verdict, '·')} {client}: {reason}")
    lines.append("")
    failed = counts.get("failed", 0) + counts.get("error", 0)
    attention = counts.get("needs attention", 0)
    working = counts.get("working", 0)
    not_installed = counts.get("not installed", 0)
    if failed:
        lines.append(f"  ✗ {failed} client(s) failed — see details above.")
    elif attention:
        lines.append(f"  ! {attention} client(s) need attention — see details above.")
    elif working:
        if not_installed:
            lines.append("  ✓ All installed clients are healthy.")
        else:
            lines.append("  ✓ All probed clients are healthy.")
    elif not_installed:
        lines.append("  No automatic integration is installed; run "
                     "`sutra install --all` or add the sutra MCP server by hand.")
    else:
        lines.append("  No supported host was probed.")
    return lines


def run_doctor() -> list[str]:
    """Run the in-process ``sutra doctor`` checks and format them for the TUI."""
    from . import cli
    try:
        reports = cli._doctor_reports() if hasattr(cli, "_doctor_reports") else []
    except Exception as exc:
        return [f"doctor could not run: {type(exc).__name__}: {exc}"]
    if reports:
        return _format_doctor_reports(reports)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli._doctor()
    except Exception as exc:
        return [f"doctor could not run: {type(exc).__name__}: {exc}"]
    lines = out.getvalue().splitlines()
    if not lines:
        lines = [f"doctor exited with status {code} and printed nothing"]
    return lines


def doctor_report() -> list[str]:
    if "doctor" in _CACHE:
        return _CACHE["doctor"]  # type: ignore[return-value]
    try:
        raw = run_doctor()
    except Exception as exc:
        raw = [f"doctor could not run: {type(exc).__name__}: {exc}"]
    lines: list[str] = []
    for line in raw or []:
        text = _safe_secret_redaction(redact_text(str(line)))
        lines.append(text)
    if not lines:
        lines = ["doctor produced no output"]
    _CACHE["doctor"] = lines
    return lines


DOCTOR_LOADING_LINE = "Running Doctor…"


def panel_lines(tab: str, state: dict | None = None, doctor: bool = True,
                field: int = 0, selected: int | None = None) -> list[str]:
    """One panel's body lines, fail-open: a broken source returns a message."""
    del state, field
    try:
        if tab == "Dashboard":
            return dashboard_lines()
        if tab == "Hosts":
            return host_lines() if selected is None else host_lines(selected)
        if tab == "Savings":
            return savings_lines()
        if tab == "Store":
            return store_lines()
        if tab == "Modes":
            return modes_lines() if selected is None else modes_lines(selected)
        if tab == "Settings":
            return (settings_lines() if selected is None
                    else settings_lines(selected))
        if tab == "Doctor":
            if doctor:
                return doctor_report()
            return ["Run `sutra doctor` for the live report."]
        if tab == "Help":
            return help_lines()
    except Exception as exc:
        return [f"{tab} could not be read: "
                f"{_safe_secret_redaction(redact_text(f'{type(exc).__name__}: {exc}'))}",
                "", "Press r to read again."]
    return []


def plain(state: dict | None = None) -> str:
    out: list[str] = []
    for tab in TABS:
        out.append(f"== {tab} ==")
        out.extend(panel_lines(tab, state, doctor=False))
        out.append("")
    return "\n".join(out)


def _redact_payload(value, key: str = ""):
    if isinstance(value, dict):
        return {str(k): _redact_payload(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_payload(item, key) for item in value]
    if isinstance(value, str):
        if key in ("path", "files", "unreadable_files", "directory", "stats_path",
                   "store_dir", "store_key_file", "mode_file", "replay_path",
                   "ledger_path", "home"):
            return short_path(value)
        return _safe_secret_redaction(redact_text(value))
    return value


def snapshot() -> dict:
    """A machine-readable, redacted view of the same data (``--json``)."""
    config_obj = cfg()
    data: dict = {"panels": list(TABS)}
    if config_obj is None:
        data["config_error"] = str(_CACHE.get("config_error") or "")
        return data
    raw = config_obj.as_dict()
    # The endpoint can embed credentials in its userinfo and is never needed
    # in the machine-readable view; Settings reports only that it is configured.
    raw.pop("telemetry_endpoint", None)
    mode_file = None
    try:
        from . import config as _config
        mode_file = _config.mode_file_path()
    except Exception as exc:  # optional field: keep the rest of the snapshot usable
        logger.debug("sutra: could not resolve the mode file path for the "
                     "snapshot: %s", exc)
    redacted = _redact_payload(raw)
    if mode_file:
        redacted["mode_file"] = short_path(mode_file)
    data["config"] = redacted
    data["hosts"] = host_rows()
    savings = savings_reports(config_obj)
    report = savings.get("report")
    request = savings.get("request")
    data["savings"] = _redact_payload({
        "error": savings.get("error", ""),
        "tool_results": ({k: v for k, v in report.items() if k != "files"}
                         if report else None),
        "request_stage": request,
        "by_host": (report or {}).get("by_host") or {},
    })
    info = store_info(config_obj)
    info_public = dict(info)
    info_public["directory"] = short_path(str(info.get("directory", "")))
    info_public["key_file"] = short_path(str(info.get("key_file", "")))
    data["store"] = info_public
    try:
        policies = mode_policies()
        data["modes"] = {name: policy.as_dict() for name, policy in policies.items()}
        data["current_mode"] = config_obj.mode
    except Exception as exc:
        data["modes_error"] = redact_text(str(exc))
    try:
        hosts = host_rows()
        report = savings.get("report") or {}
        request = savings.get("request") or {}
        steps = next_steps_lines(config_obj, report, request, hosts, info,
                                savings.get("error") or "")
        data["next_steps"] = _redact_payload(
            [line.strip()[2:] if line.strip().startswith("• ") else line.strip()
             for line in steps])
    except Exception as exc:
        data["next_steps_error"] = redact_text(str(exc))
    data["doctor"] = {"status": "not-run",
                      "command": "sutra doctor",
                      "hint": "Run `sutra doctor` for the live report."}
    return data


def status_data() -> dict:
    """The resolved state shared by status_line and the header strip."""
    config_obj = cfg()
    if config_obj is None:
        return {"error": "configuration error"}
    try:
        hosts = host_rows()
    except Exception:
        hosts = []
    configured = sum(1 for row in hosts if row.get("configured"))
    savings = savings_reports(config_obj)
    savings_error = savings.get("error") or ""
    report = savings.get("report") or {}
    request = savings.get("request") or {}
    problem = savings_log_problem(report, request, savings_error)
    summary = savings_summary(report, request, savings_error)
    return {
        "config": config_obj,
        "enabled": bool(getattr(config_obj, "enabled", False)),
        "mode": str(getattr(config_obj, "mode", "") or ""),
        "mode_source": str(getattr(config_obj, "mode_source", "") or ""),
        "hosts": configured,
        "records": summary["records"],
        "saved": summary["saved"],
        "saved_pct": summary["saved_pct"],
        "savings_error": savings_error,
        "problem": problem,
        "summary": summary,
        "report": report,
        "request": request,
    }


def _status_chips(info: dict, dry: bool = False) -> list[tuple[str, str, str, str]]:
    """(key, short, compact, full) chips for the header status strip."""
    if info.get("error"):
        return [("state", "configuration error", "configuration error",
                 "configuration error")]
    chips: list[tuple[str, str, str, str]] = []
    if dry:
        chips.append(("dry", "DRY RUN", "DRY RUN", "DRY RUN"))
    enabled = bool(info.get("enabled"))
    chips.append(("state", "on" if enabled else "off",
                  "enabled on" if enabled else "enabled off",
                  "enabled on" if enabled else "enabled off"))
    if info.get("savings_error") or info.get("problem"):
        words = ("savings unavailable" if info.get("savings_error")
                 else "savings log unreadable")
        chips.append(("savings", words, words, words))
    elif int(info.get("records") or 0) == 0:
        chips.append(("savings", "no savings", "no savings yet",
                      "no savings recorded yet"))
    else:
        saved = format_bytes(info.get("saved"))
        pct = float(info.get("saved_pct") or 0.0)
        chips.append(("savings", f"{saved} saved",
                      f"saved {saved} ({pct:.1f}%)",
                      f"saved {saved} ({pct:.1f}% smaller)"))
    mode = str(info.get("mode") or "")
    source = str(info.get("mode_source") or "")
    chips.append(("mode", mode, f"mode {mode} ({source})",
                  f"mode {mode} ({source})"))
    configured = int(info.get("hosts") or 0)
    chips.append(("hosts", f"{configured} host" + ("" if configured == 1 else "s"),
                  f"hosts {configured}", f"hosts {configured} configured"))
    records = int(info.get("records") or 0)
    chips.append(("records", f"{records:,} rewrites",
                  f"{records:,} rewrite(s)", f"{records:,} rewrite(s)"))
    return chips


def status_line() -> str:
    """One full status sentence (used by tests and wide terminals)."""
    info = status_data()
    if info.get("error"):
        return "configuration error"
    chips = _status_chips(info, dry=False)
    return "  ·  ".join(chip[3] for chip in chips)


def status_strip(inner: int, dry: bool = False) -> str:
    """Status strip that never clips mid-token: tiers drop whole chips."""
    info = status_data()
    if info.get("error"):
        return "configuration error"
    chips = _status_chips(info, dry=dry)
    available = max(1, inner - 1)
    tiers = (
        [chip[3] for chip in chips],
        [chip[2] for chip in chips],
        [chip[1] for chip in chips],
    )
    for texts in tiers:
        joined = " · ".join(texts)
        if len(joined) <= available:
            return joined
    # Greedy short-chip selection in priority order.
    by_key = {chip[0]: chip[1] for chip in chips}
    order = ["dry", "state", "savings", "mode", "hosts", "records"]
    chosen: list[str] = []
    for key in order:
        text = by_key.get(key)
        if not text:
            continue
        candidate = " · ".join([*chosen, text])
        if len(candidate) <= available or not chosen:
            chosen.append(text)
    return " · ".join(chosen)[:available]


# --------------------------------------------------------------- the screen

SIDE_WIDTH = 20  # the panel list on the left
SIDE_WIDTH_MID = 14  # narrower list on mid-width terminals
NARROW_WIDTH = 52  # below this the panel list is hidden and content uses the width
MID_WIDTH = 96
MAX_CONTENT_WIDTH = 112  # reading measure cap on ultrawide terminals
COMPACT_HEIGHT = 17  # below this the promise row and inner rule are omitted
MARK = "▙▝"


def side_width_for(width: int) -> int:
    """The panel-list width for a terminal width (0 hides it)."""
    if width < NARROW_WIDTH:
        return 0
    if width < MID_WIDTH:
        return SIDE_WIDTH_MID
    return SIDE_WIDTH


def _content_geometry(width: int) -> tuple[int, int, int, int]:
    """(side width, content width, left pad, right pad) for a frame width."""
    inner = max(1, width - 2)
    side = side_width_for(width)
    available = max(1, inner - side - 1) if side else inner
    content = min(available, MAX_CONTENT_WIDTH)
    spare = available - content
    left = spare // 2
    return side, content, left, spare - left


def visible_rows(height: int | None = None) -> int:
    """Body rows visible in a frame, with the same geometry as ``render``."""
    try:
        value = int(height if height is not None else DEFAULT_HEIGHT)
    except (TypeError, ValueError):
        value = DEFAULT_HEIGHT
    value = max(12, value)
    return max(1, value - (7 if value < COMPACT_HEIGHT else 9))


def wrap_line(line: str, width: int) -> list[str]:
    """Word-wrap one line to display cells, preserving a hanging indent."""
    text = str(line).rstrip()
    columns = max(1, int(width))
    if len(text) <= columns:
        return [text]
    leading = len(text) - len(text.lstrip(" "))
    prefix = " " * leading
    continuation = " " * (leading + 2 if leading else 2)
    remaining = text.lstrip(" ")
    if not remaining:
        return [text[:columns]]
    out: list[str] = []
    while remaining:
        room = columns - len(prefix)
        if room < 1:
            prefix = ""
            room = columns
        if len(prefix) + len(remaining) <= columns:
            out.append((prefix + remaining).rstrip())
            break
        window = remaining[:room]
        cut = window.rfind(" ")
        if cut <= 0:
            piece = remaining[:room]
            remaining = remaining[room:]
        else:
            piece = remaining[:cut].rstrip()
            remaining = remaining[cut + 1:].lstrip(" ")
        out.append((prefix + piece).rstrip())
        prefix = continuation
    return out or [""]


def wrap_lines(lines: list[str], width: int) -> list[str]:
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(wrap_line(line, width))
    return wrapped


FOOTER_OPTIONAL = ("Tab panel", "r refresh", "m mode picker", "d doctor")
FOOTER_PANEL_PRIMARY = {"Modes": "↑↓ select", "Hosts": "↑↓ select",
                        "Settings": "↑↓ select"}
FOOTER_PANEL_SECONDARY = {"Modes": "Enter apply", "Hosts": "Enter doctor",
                          "Settings": "Enter info"}


def footer_line(inner: int, panel: str | None = None, *,
                overflow: bool = False) -> str:
    """Key hints tiered by width; ? keys and q quit always fit at >=40 cols."""
    primary = FOOTER_PANEL_PRIMARY.get(panel or "")
    secondary = FOOTER_PANEL_SECONDARY.get(panel or "")
    scroll = "↑↓ scroll" if overflow and not primary else None
    mandatory = ["? keys", "q quit"]
    chosen = set(mandatory)
    # Try the descriptive mode label, then a compact one if space is tight.
    optional = []
    if primary:
        optional.append(primary)
    optional.extend(["Tab panel", "r refresh"])
    if scroll:
        optional.append(scroll)
    if secondary:
        optional.append(secondary)
    optional.append("d doctor")

    def render_choices(parts: set[str]) -> str:
        ordered = [p for p in (primary, secondary, scroll, "Tab panel",
                               "r refresh", "m mode picker", "m mode",
                               "d doctor", "? keys", "q quit")
                   if p and p in parts]
        return " " + "  ·  ".join(ordered) + " "

    # Navigation, refresh and the mode picker hint are prioritised so a
    # 60-column footer keeps them; panel-specific hints join as width allows.
    ordered_priority = ["Tab panel", "r refresh"]
    if primary:
        ordered_priority.append(primary)
    # We will insert one of the mode labels below.
    for part in ordered_priority:
        candidate = chosen | {part}
        if len(render_choices(candidate)) <= inner:
            chosen = candidate
    for label in ("m mode picker", "m mode"):
        candidate = chosen | {label}
        if len(render_choices(candidate)) <= inner:
            chosen = candidate
            break
    for part in optional:
        if part in chosen or part in ("Tab panel", "r refresh"):
            continue
        candidate = chosen | {part}
        if len(render_choices(candidate)) <= inner:
            chosen = candidate
    return render_choices(chosen)


PICKER_HINT = "↑↓ choose · type to filter · Enter select · Esc cancel"
PICKER_HINT_MEDIUM = "↑↓ choose · Enter select · Esc cancel"
PICKER_HINT_SHORT = "Enter select · Esc cancel"


def picker_hint(inner: int, no_match: bool = False) -> str:
    options = []
    if no_match:
        options.extend(["No matches — Esc cancel · Backspace to edit",
                        "No matches — Esc cancel"])
    options.extend([PICKER_HINT, PICKER_HINT_MEDIUM, PICKER_HINT_SHORT,
                    "Esc cancel"])
    for text in options:
        padded = " " + text + " "
        if len(padded) <= inner:
            return padded
    return " Esc cancel "


def filtered_choices(choices: dict) -> list[dict]:
    """Picker items matching the current case-insensitive substring filter."""
    items = list(choices.get("items") or [])
    query = str(choices.get("filter") or "").lower()
    if not query:
        return items
    return [item for item in items
            if query in str(item.get("label", "")).lower()
            or query in str(item.get("value", "")).lower()]


def picker_body(choices: dict, capacity: int) -> list[str]:
    """The picker drawn in the content pane: title, filter and visible window."""
    items = filtered_choices(choices)
    lines = [str(choices.get("title") or "Select")]
    if choices.get("notice"):
        lines.append("! " + str(choices["notice"]))
    query = str(choices.get("filter") or "")
    if query:
        lines.append(f"filter: {query}")
    remaining = max(0, capacity - len(lines))
    if not items:
        lines.append("  (no matches) — Esc cancel")
        return lines[:capacity] if capacity > 0 else []
    index = min(max(0, int(choices.get("index", 0))), len(items) - 1)
    if remaining <= 0:
        return lines[:capacity]
    if len(items) <= remaining:
        start = 0
    else:
        start = max(0, min(index - remaining // 2, len(items) - remaining))
    for position in range(start, min(len(items), start + remaining)):
        marker = "▸ " if position == index else "  "
        lines.append(marker + str(items[position].get("label", "")))
    return lines


def _render_too_small(width: int, height: int, ascii_mode: bool) -> str:
    """A narrow-terminal fallback that never wraps past the real width."""
    width = max(1, int(width))
    height = max(1, int(height))
    messages = ["Terminal too small (need 40×12).",
                "Resize, or run sutra --plain."]
    if ascii_mode:
        messages = [to_ascii(item) for item in messages]
    lines: list[str] = []
    for message in messages:
        lines.extend(wrap_line(message, width))
    lines = lines[:height]
    while len(lines) < height:
        lines.append("")
    padded = [fit(line, width) for line in lines]
    joined = "\r\n".join(padded)
    return "\x1b[H" + joined + "\x1b[J"


def render(view: dict, width: int, height: int, colour: bool = True, *,
           theme: str | None = None, ascii_only: bool | None = None) -> str:
    """The whole screen as one string, ready to write at the home position.

    Every line is exactly ``width`` columns, so a stale frame can never leave
    half a line behind. Pure: it takes the view the loop prepared.
    """
    ascii_mode = _ASCII_MODE if ascii_only is None else bool(ascii_only)
    try:
        width = int(width)
        height = int(height)
    except (TypeError, ValueError):
        width, height = 40, 12
    if width < 40 or height < 12:
        return _render_too_small(width, height, ascii_mode)
    style = Styler(colour, palette(theme))
    panel_index = int(view.get("panel", 0)) % len(PANELS)
    panel = PANELS[panel_index]
    inner = width - 2
    side_width, content_width, pad_left, pad_right = _content_geometry(width)
    body_width = max(1, content_width - 1)
    compact = height < COMPACT_HEIGHT
    main_rows = max(1, height - (6 if compact else 7))
    body_capacity = visible_rows(height)
    choices = view.get("choices")
    dry = bool(view.get("dry", DRY))
    scroll_above = scroll_below = False
    display: list[str] = []
    start = 0
    if choices:
        raw = picker_body(choices, max(1, body_capacity))
        display = wrap_lines(raw, body_width)
        start = 0
        shown = display[:body_capacity]
        scroll_below = len(display) > body_capacity
        raw_visible = shown
    else:
        raw_body = view.get("body") or ["(nothing here yet)"]
        display = wrap_lines(raw_body, body_width)
        if view.get("width") == width:
            start = max(0, min(_safe_int(view.get("offset", 0), 0),
                               max(0, len(display) - body_capacity)))
        else:
            raw_offset = max(0, _safe_int(view.get("offset", 0), 0))
            raw_offset = min(raw_offset, max(0, len(raw_body) - 1))
            start = 0
            for line in raw_body[:raw_offset]:
                start += len(wrap_line(line, body_width))
            start = max(0, min(start, max(0, len(display) - body_capacity)))
            selected_raw = next((index for index, item in enumerate(raw_body)
                                 if str(item).startswith("▸ ")), None)
            if selected_raw is not None:
                sel_start = sum(len(wrap_line(item, body_width))
                                for item in raw_body[:selected_raw])
                sel_end = sel_start + len(wrap_line(raw_body[selected_raw],
                                                    body_width)) - 1
                if sel_end >= start + body_capacity:
                    start = sel_end - body_capacity + 1
                elif sel_start < start:
                    start = sel_start
                start = max(0, min(start, max(0, len(display) - body_capacity)))
        raw_visible = display[start:start + body_capacity]
        scroll_above = start > 0
        scroll_below = start + body_capacity < len(display)
        if len(raw_visible) < body_capacity:
            raw_visible = raw_visible + [""] * (body_capacity - len(raw_visible))

    def content_cell(text: str, columns: int) -> str:
        """One content cell; headings/selection/states carry semantic style."""
        padded = (" " + text) if text else ""
        if padded.startswith(" ▸"):
            return " " + style.accent("▸") + fit(padded[2:], columns - 2)
        if text.startswith("◆"):
            return style.title(fit(padded, columns))
        if text.startswith("  [") or text.startswith("  Saved ") or text.startswith("  ✓"):
            role_style = (style.semantic(fit(padded, columns), "success")
                          if text.startswith("  ✓")
                          else style.accent(fit(padded, columns)))
            return role_style
        if text.startswith("  !") or text.startswith("  ✗"):
            role = "error" if text.startswith("  ✗") else "warning"
            return style.semantic(fit(padded, columns), role)
        if text.startswith("  + "):
            return style.semantic(fit(padded, columns), "info")
        return fit(padded, columns)

    def right_pad(content: str) -> str:
        return (" " * pad_left) + content + (" " * pad_right)

    lines: list[str] = []
    # Brand row: compact block mark derived from the SUTRA mark + wordmark.
    seal = f" {MARK} SUTRA "
    family = " sutra alive "
    if len(seal) + len(family) + 2 <= inner:
        rule = BORDER["hline"] * (inner - len(seal) - len(family))
        lines.append(BORDER["top"][0] + style.title(seal) + style.frame(rule)
                     + style.dim(family) + BORDER["top"][2])
    else:
        lines.append(BORDER["top"][0] + style.title(fit(seal, inner))
                     + BORDER["top"][2])
    if not compact:
        promise = "Cut your coding agent's token costs by 60–90% on measured workloads"
        if len("  " + promise) <= inner:
            lines.append(style.frame(BORDER["vline"])
                         + style.dim(fit("  " + promise, inner))
                         + style.frame(BORDER["vline"]))
        else:
            banner = ("DRY RUN — mode changes are not saved" if dry
                      else ("SUTRA is off — nothing will be optimized"
                            if not _enabled_for_strip() else ""))
            if banner:
                lines.append(style.frame(BORDER["vline"])
                             + style.semantic(fit("  " + banner, inner), "warning")
                             + style.frame(BORDER["vline"]))
            else:
                cue = "measured log bytes, not provider billing"
                if len("  " + cue) > inner:
                    cue = "measured log bytes, not billing"
                lines.append(style.frame(BORDER["vline"])
                             + style.dim(fit("  " + cue if len("  " + cue) <= inner
                                             else "", inner))
                             + style.frame(BORDER["vline"]))
    strip = status_strip(inner, dry=dry)
    lines.append(style.frame(BORDER["vline"])
                 + style.dim(fit(" " + strip, inner))
                 + style.frame(BORDER["vline"]))
    # Separator between header and the main layout.
    if side_width:
        side_rule = BORDER["hline"] * side_width
        pane_rule = BORDER["hline"] * (inner - side_width - 1)
        lines.append(style.frame(BORDER["mid"][0] + side_rule
                                 + BORDER["mid"][1] + pane_rule
                                 + BORDER["mid"][2]))
    else:
        lines.append(style.frame(BORDER["mid"][0] + BORDER["hline"] * inner
                                 + BORDER["mid"][2]))
    for row in range(main_rows):
        body_offset = 1 if compact else 2
        if row == 0:
            if side_width:
                side = (style.dim(fit(" PANELS", side_width)) if choices
                        else style.title(fit(" PANELS", side_width)))
            else:
                side = ""
            if choices:
                title_text = " Mode picker"
            else:
                location = f"{panel_index + 1}/{len(PANELS)} " if not side_width else ""
                title_text = f" {location}{panel}"
            cue = ""
            if scroll_above and scroll_below:
                cue = (f"  ↑↓ {start + 1}-"
                       f"{min(start + body_capacity, len(display))}/{len(display)}")
            elif scroll_below:
                cue = f"  ↓ {len(display) - start - body_capacity} more"
            elif scroll_above:
                cue = f"  ↑ {start} above"
            title_full = title_text + cue
            if len(title_full) > content_width:
                title_full = title_text[:content_width]
            right = style.title(fit(title_full, content_width))
        elif not compact and row == 1:
            side = fit("", side_width) if side_width else ""
            right = style.frame(fit(" " + BORDER["hline"] * max(0, content_width - 2),
                                    content_width))
        else:
            if side_width:
                side_index = row - body_offset
                if 0 <= side_index < len(PANELS):
                    label = f" {side_index + 1}. {PANELS[side_index]}"
                    if side_index == panel_index and not choices:
                        side = style.selected(fit("▸" + label[1:], side_width))
                    else:
                        side = (style.dim(fit(label, side_width)) if choices
                                else fit(label, side_width))
                else:
                    side = fit("", side_width)
            else:
                side = ""
            body_index = row - body_offset
            text = raw_visible[body_index] if 0 <= body_index < len(raw_visible) else ""
            right = content_cell(text, content_width)
        if side_width:
            lines.append(style.frame(BORDER["vline"]) + side
                         + style.frame(BORDER["vline"])
                         + right_pad(right)
                         + style.frame(BORDER["vline"]))
        else:
            lines.append(style.frame(BORDER["vline"]) + right
                         + style.frame(BORDER["vline"]))

    # Footer hangs off the same frame.
    if side_width:
        side_rule = BORDER["hline"] * side_width
        pane_rule = BORDER["hline"] * (inner - side_width - 1)
        lines.append(style.frame(BORDER["mid"][0] + side_rule
                                 + BORDER["bottom"][1] + pane_rule
                                 + BORDER["mid"][2]))
    else:
        lines.append(style.frame(BORDER["mid"][0] + BORDER["hline"] * inner
                                 + BORDER["mid"][2]))

    prompt = view.get("prompt")
    if prompt:
        buffer = str(view.get("buffer", ""))
        if view.get("secret"):
            buffer = "•" * len(buffer)
        footer = f" {prompt}{buffer}"
    elif choices:
        no_match = not filtered_choices(choices)
        footer = picker_hint(inner, no_match=no_match)
    elif view.get("message"):
        footer = " " + str(view["message"])
    else:
        footer = footer_line(inner, panel,
                             overflow=(scroll_above or scroll_below))
    if prompt or choices:
        tail = style.accent(fit(footer, inner))
    elif view.get("message") and str(view.get("message")).lower().startswith(
            ("not saved", "error", "unavailable")):
        tail = style.semantic(fit(footer, inner), "error")
    else:
        tail = style.dim(fit(footer, inner))
    lines.append(style.frame(BORDER["vline"]) + tail + style.frame(BORDER["vline"]))
    lines.append(style.frame(BORDER["bottom"][0] + BORDER["hline"] * inner
                             + BORDER["bottom"][2]))

    joined = "\r\n".join(lines)
    if ascii_mode:
        joined = to_ascii(joined)
    if not colour:
        return "\x1b[H" + joined + "\x1b[J"
    return "\x1b[H" + style.base() + joined + "\x1b[0m\x1b[J"


def _enabled_for_strip() -> bool:
    try:
        config_obj = cfg()
        return True if config_obj is None else bool(getattr(config_obj, "enabled", False))
    except Exception:
        return False


DEFAULT_HEIGHT = 30


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _view_content_width(view: dict) -> int | None:
    try:
        width = int(view.get("width") or 0)
    except (TypeError, ValueError):
        return None
    if width < 40:
        return None
    _side, content_width, _left, _right = _content_geometry(width)
    return max(1, content_width - 1)


def _body_display(view: dict) -> list[str]:
    body = list(view.get("body") or [])
    width = _view_content_width(view)
    if width is None:
        return body
    return wrap_lines(body, width)


def _max_offset(view: dict) -> int:
    display = _body_display(view)
    return max(0, len(display) - visible_rows(view.get("height", DEFAULT_HEIGHT)))


def _clamp_offset(view: dict) -> None:
    offset = _safe_int(view.get("offset", 0), 0)
    view["offset"] = max(0, min(offset, _max_offset(view)))


def _selected_line(body: list[str]) -> int | None:
    for index, line in enumerate(body):
        if str(line).startswith("▸ "):
            return index
    return None


def _selection_count(panel: str) -> int:
    if panel == "Modes":
        try:
            return len(MODE_NAMES) if cfg() is not None else 0
        except Exception:
            return 0
    if panel == "Hosts":
        try:
            return len(host_rows())
        except Exception:
            return 0
    if panel == "Settings":
        try:
            return len(settings_rows())
        except Exception:
            return 0
    return 0


def _keep_selected_visible(view: dict) -> None:
    body = list(view.get("body") or [])
    line = _selected_line(body)
    if line is None:
        return
    visible = visible_rows(view.get("height", DEFAULT_HEIGHT))
    offset = _safe_int(view.get("offset", 0), 0)
    width = _view_content_width(view)
    if width is None:
        if line < offset:
            offset = line
        elif line >= offset + visible:
            offset = line - visible + 1
        view["offset"] = max(0, min(offset, max(0, len(body) - visible)))
        return
    display = wrap_lines(body, width)
    start = sum(len(wrap_line(item, width)) for item in body[:line])
    end = start + max(1, len(wrap_line(body[line], width))) - 1
    if start < offset:
        offset = start
    elif end >= offset + visible:
        offset = end - visible + 1
    view["offset"] = max(0, min(offset, max(0, len(display) - visible)))


def _scroll(view: dict, delta: int) -> None:
    view["offset"] = _safe_int(view.get("offset", 0), 0) + delta
    _clamp_offset(view)


def view_of(state: dict | None = None) -> dict:
    view = {"panel": 0, "offset": 0, "selected": 0, "field": 0, "message": "",
            "prompt": None, "action": None, "editing": None, "secret": False,
            "buffer": "", "choices": None, "body": [],
            "height": DEFAULT_HEIGHT, "width": 0, "state": state or {},
            "async_doctor": False}
    return load(view)


def load(view: dict) -> dict:
    """Read the panel the view points at, keeping the scroll inside it."""
    view["panel"] = int(view.get("panel", 0)) % len(PANELS)
    view.setdefault("height", DEFAULT_HEIGHT)
    panel = PANELS[view["panel"]]
    previous_panel = view.get("_loaded_panel")
    selected = _safe_int(view.get("selected", 0), 0)
    if previous_panel != panel:
        selected = current_mode_index() if panel == "Modes" else 0
    count = _selection_count(panel)
    if panel in ("Modes", "Hosts", "Settings"):
        selected = max(0, min(count - 1, selected)) if count > 0 else 0
    view["selected"] = selected
    view["_loaded_panel"] = panel
    if (panel == "Doctor" and view.get("async_doctor")
            and "doctor" not in _CACHE):
        if view.get("_doctor_cancelled"):
            view["body"] = ["Doctor run cancelled.", "",
                            "Press r or d to run the report again."]
        else:
            view["body"] = [
                DOCTOR_LOADING_LINE,
                "",
                "The live report runs in the background.",
                "Esc cancels; the screen stays responsive.",
            ]
            if not view.get("_doctor_running"):
                view["_doctor_needs_start"] = True
    else:
        view["body"] = panel_lines(panel, selected=selected)
    if view.get("choices"):
        view["offset"] = 0
    else:
        _clamp_offset(view)
        if panel in ("Modes", "Hosts", "Settings"):
            _keep_selected_visible(view)
    return view


# ------------------------------------------------------------------ the keys


def decode_key(text: str) -> tuple[str, str]:
    """Turn a read sequence into (key name, unread rest).

    Handles CSI and SS3 sequences including ``\x1b[5~``/``\x1b[6~`` PgUp/PgDn,
    ``\x1b[1~``/``\x1b[4~``/``\x1b[7~``/``\x1b[8~`` Home/End and
    ``\x1bOH``/``\x1bOF``. Unknown escape sequences are ignored (never
    treated as Escape/quit); only a lone ESC is Escape.
    """
    if not text:
        return "", ""
    first = text[0]
    if first != "\x1b":
        simple = {"\r": "enter", "\n": "enter", "\t": "tab",
                  "\x7f": "backspace", "\x08": "backspace",
                  "\x03": "ctrl-c"}
        return simple.get(first, first), text[1:]
    if len(text) == 1:
        return "escape", ""
    rest = text[1:]
    if rest[0] == "[":
        index = 1
        while index < len(rest) and not ("@" <= rest[index] <= "~"):
            index += 1
        if index >= len(rest):
            return "", text
        params = rest[1:index]
        final = rest[index]
        remainder = rest[index + 1:]
        names = {"A": "up", "B": "down", "C": "right", "D": "left",
                 "H": "home", "F": "end", "Z": "backtab"}
        if final in names:
            return names[final], remainder
        if final == "~":
            code = params.split(";")[0]
            tilde = {"1": "home", "7": "home", "4": "end", "8": "end",
                     "5": "pageup", "6": "pagedown"}
            if code in tilde:
                return tilde[code], remainder
        return "", remainder
    if rest[0] == "O":
        if len(rest) < 2:
            return "", text
        final = rest[1]
        ss3 = {"A": "up", "B": "down", "C": "right", "D": "left",
               "H": "home", "F": "end"}
        return ss3.get(final, ""), rest[2:]
    return "", rest[1:]


def windows_keys() -> dict:
    """msvcrt's two-byte arrow codes, as names."""
    return {"H": "up", "P": "down", "M": "right", "K": "left",
            "I": "pageup", "Q": "pagedown", "G": "home", "O": "end"}


def _enable_windows_vt() -> None:
    """Windows consoles have to be told to interpret ANSI escape sequences."""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:  # no console, or a Windows too old to have the mode
        pass


class Terminal:
    """Alternate screen, hidden cursor, single keys — restored on the way out."""

    def __enter__(self) -> "Terminal":
        _enable_windows_vt()
        self._pending = b""
        self.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        self.saved = None
        if os.name != "nt":
            try:
                import termios
                import tty
                self.fd = sys.stdin.fileno()
                self.saved = termios.tcgetattr(self.fd)
                tty.setcbreak(self.fd)
            except (ImportError, OSError, ValueError):
                self.saved = None
        return self

    def __exit__(self, *exc) -> None:
        if self.saved is not None:
            try:
                import termios
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
            except (ImportError, OSError, ValueError):
                pass
        self.write("\x1b[0m\x1b[?25h\x1b[?1049l")

    def write(self, text: str) -> None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):  # a closed pipe: nothing to draw on
            pass

    def size(self) -> tuple[int, int]:
        size = shutil.get_terminal_size((100, 30))
        return size.columns, size.lines

    def key(self, timeout: float | None = None) -> str:
        if os.name == "nt":
            return self._windows_key(timeout)
        return self._posix_key(timeout)

    def _windows_key(self, timeout: float | None = None) -> str:
        import msvcrt
        if timeout is not None:
            deadline = time.monotonic() + max(0.0, timeout)
            while not msvcrt.kbhit():
                if time.monotonic() >= deadline:
                    return ""
                time.sleep(0.02)
        char = msvcrt.getwch()
        if char in ("\x00", "\xe0"):
            return windows_keys().get(msvcrt.getwch(), "")
        name, _ = decode_key(char)
        return name

    def _take_byte(self, timeout: float | None) -> bytes:
        """One byte from the terminal, waiting at most ``timeout`` seconds.

        Reads from the descriptor itself so ``select`` sees the same bytes that
        have not been consumed yet; anything read past the first byte waits in
        ``self._pending`` for the next key.
        """
        pending = getattr(self, "_pending", b"")
        if pending:
            self._pending = pending[1:]
            return pending[:1]
        if timeout is not None:
            import select
            try:
                ready, _, _ = select.select([self.fd], [], [], timeout)
            except (OSError, ValueError):
                return b""
            if not ready:
                return b""
        try:
            chunk = os.read(self.fd, 64)
        except OSError:
            return b""
        if not chunk:
            return b""
        self._pending = chunk[1:]
        return chunk[:1]

    def _posix_key(self, timeout: float | None = None) -> str:
        import codecs
        first = self._take_byte(timeout)
        if not first:
            return ""
        if first != b"\x1b":
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            text = decoder.decode(first)
            while not text:
                extra = self._take_byte(0.05)
                if not extra:
                    break
                text = decoder.decode(extra)
            if not text:
                text = decoder.decode(b"", final=True)
            name, _ = decode_key(text[:1])
            return name
        second = self._take_byte(0.08)
        if not second:
            return "escape"
        buffer = "\x1b" + second.decode("latin-1", "replace")
        if buffer[1] in "[O":
            while len(buffer) < 16:
                if buffer[1] == "[":
                    tail = buffer[2:]
                    if tail and "@" <= tail[-1] <= "~":
                        break
                elif buffer[1] == "O" and len(buffer) >= 3:
                    break
                extra = self._take_byte(0.05)
                if not extra:
                    break
                buffer += extra.decode("latin-1", "replace")
        name, rest = decode_key(buffer)
        if rest:
            self._pending = (rest.encode("latin-1", "replace")
                             + getattr(self, "_pending", b""))
        return name


# ----------------------------------------------------------------- the loop


def open_mode_picker(view: dict) -> dict:
    items, index = mode_items()
    dry = bool(view.get("dry", DRY))
    try:
        from . import config as _config
        path = short_path(_config.mode_file_path())
    except Exception:
        path = "~/.sutra/mode"
    if dry:
        title = "Mode picker · dry run: nothing will be written"
    else:
        title = f"Mode picker · writes {path}"
    notice = ""
    if os.environ.get("SUTRA_MODE", "").strip():
        notice = "SUTRA_MODE is set explicitly; it still overrides the mode file."
    view["choices"] = {"title": title, "items": items,
                       "index": index, "kind": "mode", "filter": "",
                       "notice": notice}
    view["message"] = ""
    view["offset"] = 0
    return view


def choose_item(view: dict, kind: str, item: dict) -> dict:
    """Apply a selected picker item."""
    if kind == "mode":
        value = str(item.get("value") or "")
        dry = bool(view.get("dry", DRY))
        try:
            view["message"] = redact_text(save_mode(value, dry=dry))
        except (OSError, ValueError) as exc:
            view["message"] = redact_text(f"not saved: {exc}")
        panel = PANELS[int(view.get("panel", 0)) % len(PANELS)]
        if panel == "Modes" and value in MODE_NAMES:
            view["selected"] = MODE_NAMES.index(value)
        load(view)
    return view


def apply_selected_mode(view: dict) -> None:
    """Apply the mode highlighted on the Modes panel."""
    if cfg() is None:
        view["message"] = ("mode selection unavailable: "
                           "configuration could not be resolved")
        return
    selected = _safe_int(view.get("selected", 0), 0)
    selected = max(0, min(len(MODE_NAMES) - 1, selected))
    value = MODE_NAMES[selected]
    dry = bool(view.get("dry", DRY))
    try:
        view["message"] = redact_text(save_mode(value, dry=dry))
    except (OSError, ValueError) as exc:
        view["message"] = redact_text(f"not saved: {exc}")
    view["selected"] = selected
    load(view)


def settings_enter(view: dict) -> None:
    """Act on the selected Settings row without pretending to edit it."""
    rows = settings_rows()
    if not rows:
        view["message"] = "settings are unavailable"
        return
    selected = _safe_int(view.get("selected", 0), 0)
    selected = max(0, min(len(rows) - 1, selected))
    item = rows[selected]
    env = str(item.get("env") or "")
    label = str(item.get("label") or "setting")
    if env == "SUTRA_MODE":
        open_mode_picker(view)
        return
    if env:
        view["message"] = redact_text(
            f"{label} is read-only here; set {env} in the environment to change it")
    else:
        view["message"] = redact_text(f"{label} is read-only here")


def host_enter(view: dict) -> None:
    """Show the selected host's doctor command without changing anything."""
    rows = host_rows()
    if not rows:
        view["message"] = "no host rows to inspect"
        return
    selected = _safe_int(view.get("selected", 0), 0)
    selected = max(0, min(len(rows) - 1, selected))
    client = str(rows[selected].get("client") or "?")
    safe = _safe_secret_redaction(redact_text(client))
    view["message"] = redact_text(f"run `sutra doctor --client {safe}`")


def apply_key(view: dict, key: str) -> dict:
    """One key press. Returns the view to draw next."""

    def set_panel(index: int) -> None:
        view["panel"] = index % len(PANELS)
        view["offset"] = 0
        panel = PANELS[view["panel"]]
        view["selected"] = current_mode_index() if panel == "Modes" else 0
        load(view)

    prompt = view.get("prompt")
    if prompt:
        if key == "escape":
            view["prompt"], view["buffer"] = None, ""
            view["secret"], view["action"], view["editing"] = False, None, None
            view["message"] = "cancelled"
        elif key == "enter":
            entry = str(view.get("buffer", "")).strip()
            view["prompt"], view["buffer"] = None, ""
            view["secret"], view["action"], view["editing"] = False, None, None
            view["message"] = f"entered: {entry}" if entry else "cancelled"
            load(view)
        elif key == "backspace":
            view["buffer"] = str(view.get("buffer", ""))[:-1]
        elif len(key) == 1 and key.isprintable():
            view["buffer"] = str(view.get("buffer", "")) + key
        return view

    choices = view.get("choices")
    if choices:
        items = filtered_choices(choices)
        total = len(items)
        index = min(max(0, int(choices.get("index", 0))), max(0, total - 1))
        if key == "escape":
            view["choices"] = None
            view["message"] = "cancelled"
        elif key == "enter":
            if total:
                item = items[index]
                kind = str(choices.get("kind") or "")
                view["choices"] = None
                view["message"] = ""
                choose_item(view, kind, item)
        elif key in ("down", "j"):
            choices["index"] = min(max(0, total - 1), index + 1)
        elif key in ("up", "k"):
            choices["index"] = max(0, index - 1)
        elif key == "pagedown":
            choices["index"] = min(max(0, total - 1), index + 10)
        elif key == "pageup":
            choices["index"] = max(0, index - 10)
        elif key == "home":
            choices["index"] = 0
        elif key == "end":
            choices["index"] = max(0, total - 1)
        elif key == "backspace":
            choices["filter"] = str(choices.get("filter") or "")[:-1]
            choices["index"] = 0
        elif key == "ctrl-c":
            view["quit"] = True
        elif len(key) == 1 and key.isprintable():
            choices["filter"] = str(choices.get("filter") or "") + key
            choices["index"] = 0
        return view

    view["message"] = ""
    panel = PANELS[int(view.get("panel", 0)) % len(PANELS)]
    selection_count = (_selection_count(panel)
                       if panel in ("Modes", "Hosts", "Settings") else 0)
    if key in ("q", "ctrl-c"):
        view["quit"] = True
    elif key == "escape":
        if view.get("_doctor_running") or (
                panel == "Doctor" and view.get("async_doctor")
                and "doctor" not in _CACHE
                and not view.get("_doctor_cancelled")):
            view["_doctor_cancelled"] = True
            view["message"] = "doctor run cancelled"
            load(view)
        elif panel == "Help":
            previous = _safe_int(view.get("_return_panel", 0), 0)
            view["panel"] = previous % len(PANELS)
            view["offset"] = 0
            view["message"] = "closed Help"
            load(view)
        else:
            view["message"] = "Esc cancelled (q quits)"
    elif key in ("right", "tab"):
        set_panel(view["panel"] + 1)
    elif key in ("left", "backtab"):
        set_panel(view["panel"] - 1)
    elif len(key) == 1 and key in "12345678":
        set_panel(int(key) - 1)
    elif key == "?":
        view["_return_panel"] = int(view.get("panel", 0)) % len(PANELS)
        set_panel(HELP_PANEL)
    elif key == "d":
        _CACHE.pop("doctor", None)
        view["_doctor_cancelled"] = False
        view["_doctor_running"] = False
        set_panel(DOCTOR_PANEL)
        view["message"] = "" if view.get("async_doctor") else "doctor run"
    elif key == "m":
        open_mode_picker(view)
    elif key == "enter":
        if panel == "Modes":
            apply_selected_mode(view)
        elif panel == "Settings":
            settings_enter(view)
        elif panel == "Hosts":
            host_enter(view)
    elif selection_count > 0 and key in ("down", "j", "up", "k"):
        step = 1 if key in ("down", "j") else -1
        selected = _safe_int(view.get("selected", 0), 0)
        target = max(0, min(selection_count - 1, selected + step))
        if target == selected:
            if _max_offset(view) > 0:
                _scroll(view, step)
                _keep_selected_visible(view)
        else:
            view["selected"] = target
            load(view)
    elif key in ("down", "j"):
        _scroll(view, 1)
    elif key in ("up", "k"):
        _scroll(view, -1)
    elif key == "pagedown":
        _scroll(view, visible_rows(view.get("height", DEFAULT_HEIGHT)))
    elif key == "pageup":
        _scroll(view, -visible_rows(view.get("height", DEFAULT_HEIGHT)))
    elif key in ("home", "g"):
        view["offset"] = 0
    elif key in ("end", "G"):
        view["offset"] = _max_offset(view)
    elif key == "r":
        clear_cache()
        view["_doctor_cancelled"] = False
        view["message"] = "read again"
        load(view)
    if not view.get("choices"):
        _clamp_offset(view)
    return view


def _term_key(term, timeout: float) -> str:
    try:
        return term.key(timeout)
    except TypeError:
        return term.key()


def run_dashboard(no_color: bool = False, theme: str | None = None,
                  ascii_mode: bool = False) -> int:
    view = view_of()
    view["async_doctor"] = True
    last_size: tuple[int, int] | None = None
    with Terminal() as term:
        while not view.get("quit"):
            width, height = term.size()
            frame_width = width - 1 if width > 40 else width
            if last_size is not None and (width, height) != last_size:
                term.write("\x1b[2J")
            last_size = (width, height)
            view["height"] = height
            view["width"] = frame_width if width >= 40 else 0
            if not view.get("choices"):
                _clamp_offset(view)
            if view.pop("_doctor_needs_start", False):
                if (not view.get("choices") and panel_name(view) == "Doctor"
                        and "doctor" not in _CACHE
                        and not view.get("_doctor_cancelled")):
                    view["_doctor_running"] = True
                    view["message"] = ""

                    def worker(target: dict = view) -> None:
                        try:
                            doctor_report()
                        except Exception as exc:  # pragma: no cover - fail-open
                            _CACHE["doctor"] = [
                                "doctor could not run: "
                                f"{type(exc).__name__}: {exc}"]
                        finally:
                            target["_doctor_running"] = False
                            target["_doctor_done"] = True

                    threading.Thread(target=worker, daemon=True).start()
            if view.pop("_doctor_done", False):
                if view.get("_doctor_cancelled"):
                    view["_doctor_running"] = False
                else:
                    view["_doctor_running"] = False
                    view = load(view)
            term.write(render(view, frame_width, height,
                              colours_allowed(no_color), theme=theme,
                              ascii_only=ascii_mode))
            timeout = 0.08 if view.get("_doctor_running") else 0.15
            key = _term_key(term, timeout)
            if not key:
                continue
            view = apply_key(view, key)
    return 0


def panel_name(view: dict) -> str:
    return PANELS[int(view.get("panel", 0)) % len(PANELS)]


def accessible_report() -> str:
    """Flat labelled linear output for screen readers and pipes."""
    out: list[str] = [
        "SUTRA terminal dashboard - linear report",
        "Slogan: Cut your coding agent's token costs by 60-90% on measured workloads",
        "",
    ]
    for tab in TABS:
        body = panel_lines(tab, doctor=False)
        out.append(f"Section: {tab}")
        for line in body:
            text = str(line)
            if text.startswith("◆ "):
                text = text[2:]
            elif text.startswith("  • "):
                text = "- " + text[4:]
            elif text.startswith("  ! "):
                text = "Warning: " + text[4:]
            elif text.startswith("  ✓ "):
                text = "OK: " + text[4:]
            elif text.startswith("  ✗ "):
                text = "Error: " + text[4:]
            elif text.startswith("  source: "):
                text = "Source: " + text[10:]
            text = text.replace("▸ ", "> ").replace("▸", ">")
            out.append(to_ascii(text))
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None, prog: str = "sutra") -> int:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="SUTRA terminal dashboard over on-disk state.",
        epilog=("Examples:\n"
                "  sutra\n"
                "  sutra --plain\n"
                "  sutra --json\n"
                "  sutra --theme light\n"
                "  sutra --accessible"),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plain", action="store_true",
                        help="print every data panel and exit")
    parser.add_argument("--json", action="store_true",
                        help="print the redacted state as one JSON document and exit")
    parser.add_argument("--accessible", action="store_true",
                        help="print a flat labelled linear report (no box art)")
    parser.add_argument("--no-color", action="store_true",
                        help="do not emit colour escape sequences")
    parser.add_argument("--ascii", action="store_true",
                        help="draw with ASCII glyphs only")
    parser.add_argument("--theme", choices=("auto", "dark", "light", "ansi", "mono"),
                        default=None,
                        help="colour theme (default auto: terminal hint or dark)")
    parser.add_argument("--dry-run", action="store_true",
                        help="let the mode picker explain but never write")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    global DRY, _THEME_CHOICE, _ASCII_MODE
    previous = (DRY, _THEME_CHOICE, _ASCII_MODE)
    DRY = bool(args.dry_run)
    _THEME_CHOICE = args.theme
    _ASCII_MODE = bool(args.ascii)
    clear_cache()
    try:
        if args.json:
            print(json.dumps(snapshot(), indent=2, sort_keys=True, default=str))
            return 0
        if args.accessible:
            print(accessible_report())
            return 0
        if args.plain or not sys.stdout.isatty() or not sys.stdin.isatty():
            print(to_ascii(plain()) if args.ascii else plain())
            return 0
        return run_dashboard(no_color=args.no_color, theme=args.theme,
                             ascii_mode=args.ascii)
    except KeyboardInterrupt:
        return 130
    finally:
        DRY, _THEME_CHOICE, _ASCII_MODE = previous


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
