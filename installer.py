"""Apply a SUTRA MCP entry to a client's config file.

`jsonc.py` owns the text edits; this module owns the file: where the config
lives, the atomic write, the timestamped backup, and the two operations the
CLI calls. Every write names a backup first, and a dry run writes nothing.
"""

from __future__ import annotations

import logging
import os
import pathlib
import shutil
import sys
import time

from .ui import (
    print_step,
    print_summary,
    print_error,
    print_info,
    print_success,
    print_warning,
    emit_json,
    _should_emit_json,
)

try:
    from . import jsonc
except ImportError:
    import jsonc

__all__ = ["detect_clients", "install", "opencode_config", "opencode_configured",
           "preflight", "uninstall"]

LOGGER = logging.getLogger(__name__)

# Clients with a verified configuration path. ``hermes`` is native middleware;
# ``claude`` is the native PostToolUse hook; ``opencode`` gets a generated
# plugin; ``openchamber`` shares OpenCode's config tree and adapter; ``openclaw``
# gets the generated OpenClaw plugin; ``codex`` gets a PostToolUse feedback hook
# plus MCP recovery.
CLIENTS = ("hermes", "claude", "opencode", "openchamber", "openclaw", "codex", "dsh")


def opencode_config(explicit: str | None = None) -> pathlib.Path:
    if explicit:
        return pathlib.Path(explicit).expanduser()
    override = os.environ.get("SUTRA_OPENCODE_CONFIG")
    if override:
        return pathlib.Path(override).expanduser()
    base = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "opencode"
    for name in ("opencode.jsonc", "opencode.json"):
        candidate = base / name
        if candidate.is_file():
            return candidate
    return base / "opencode.json"


def detect_clients() -> list[str]:
    """Clients present on this machine, in a stable order.

    Detection is intentionally narrow: a binary on PATH, or an existing
    OpenCode/OpenClaw config or SUTRA plugin. A client that is not installed
    is never configured on speculation.
    """
    found: list[str] = []
    try:
        from . import hermes
        if hermes.binary() or hermes.plugin_dir().exists() or hermes.config_path().exists():
            found.append("hermes")
    except Exception:  # a detection failure must not make install unusable
        pass
    try:
        from . import claude_code
        if claude_code.binary() or claude_code.settings_path().exists():
            found.append("claude")
    except Exception:  # a detection failure must not make install unusable
        pass
    if shutil.which("opencode") or opencode_config().is_file():
        found.append("opencode")
    try:
        from . import opencode
        if getattr(opencode, "openchamber_evidence", lambda: None)():
            found.append("openchamber")
    except (ImportError, OSError) as exc:
        LOGGER.debug("sutra: could not probe OpenChamber: %s", exc)
    try:
        from . import codex
        if codex.binary() or codex.config_path().exists():
            found.append("codex")
    except Exception:  # a detection failure must not make install unusable
        pass
    try:
        from . import openclaw
        if (shutil.which("openclaw") or openclaw.plugin_path().is_file()
                or openclaw.named_in_config() or openclaw.unreadable_config()):
            found.append("openclaw")
    except Exception:  # a detection failure must not make install unusable
        pass
    try:
        from . import dsh
        if shutil.which("dsh") or dsh.configured():
            found.append("dsh")
    except Exception:  # a detection failure must not make install unusable
        pass
    return found


def opencode_configured(path: pathlib.Path | None = None) -> bool:
    """True when the OpenCode config names a sutra MCP entry."""
    path = path or opencode_config()
    try:
        return jsonc.has_entry(path.read_text(encoding="utf-8"))
    except OSError:
        return False


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    """Atomic write with a timestamped backup beside the original.

    The stamp has one-second resolution, so a second write inside the same
    second would otherwise overwrite the first backup — and the first backup
    is the only copy of the bytes before the first edit.
    """
    stamp = time.strftime("%Y%m%dT%H%M%S")
    backup = path.with_name(path.name + ".bak-" + stamp)
    suffix = 1
    while backup.exists():
        suffix += 1
        backup = path.with_name(f"{path.name}.bak-{stamp}-{suffix}")
    shutil.copy2(path, backup)
    temp = path.with_name(path.name + ".sutra-tmp")
    # newline="" preserves CRLF configs on Windows; text-mode translation here
    # would rewrite every unrelated line ending.
    with temp.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    shutil.copymode(path, temp)
    os.replace(temp, path)
    return backup


def _python() -> str:
    return sys.executable or "python3"


def install(path: pathlib.Path, *, dry_run: bool = False) -> int:
    """Register the MCP entry in `path`; return a process exit code."""
    return _apply(path, installing=True, dry_run=dry_run)


def uninstall(path: pathlib.Path, *, dry_run: bool = False) -> int:
    """Remove the MCP entry from `path`; return a process exit code."""
    return _apply(path, installing=False, dry_run=dry_run)


def _report_config_error(path: pathlib.Path, exc: Exception) -> None:
    print_error(
        f"could not edit {path}: {exc}\n"
        f"  The config is not valid JSON/JSONC. Fix the syntax in {path} and run the command again."
    )


def preflight(path: pathlib.Path, *, installing: bool = True) -> bool:
    """Read and parse `path` without writing; print an accurate error on failure."""
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            text = handle.read()
    except OSError as exc:
        print_error(f"could not read {path}: {exc}")
        return False
    try:
        if installing:
            updated, _ = jsonc.with_entry(text, _python())
            jsonc.without_legacy_sutra_plugin(updated, str(path))
        else:
            jsonc.without_entry(text)
    except ValueError as exc:
        _report_config_error(path, exc)
        return False
    return True


def _apply(path: pathlib.Path, *, installing: bool, dry_run: bool) -> int:
    if not path.is_file():
        if installing:
            print_step(1, 6, "info", "Detecting clients", tty=_should_emit_json() is False)
            print_error(f"{path} does not exist; open OpenCode once so it writes its config, or pass --config", tty=_should_emit_json() is False)
            return 1
        print_warning(f"{path} does not exist; nothing to uninstall")
        return 0
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            text = handle.read()
    except OSError as exc:
        print_error(f"could not read {path}: {exc}")
        return 1
    try:
        if installing:
            updated, changed = jsonc.with_entry(text, _python())
            updated, legacy_changed = jsonc.without_legacy_sutra_plugin(updated, str(path))
            changed = changed or legacy_changed
        else:
            updated, changed = jsonc.without_entry(text)
            legacy_changed = False
    except ValueError as exc:
        _report_config_error(path, exc)
        return 1
    if not changed:
        state = "has" if installing else "has no"
        print_success(f"{path} already {state} sutra MCP entry; nothing to do")
        return 0
    if dry_run:
        print_warning(f"dry run, {path} would change (no file was written)")
        return 0
    _write(path, updated)
    if legacy_changed:
        print_info(f"{path}: removed legacy SUTRA file entry from the plugin "
                   f"array; OpenCode loads plugins/sutra.js automatically")
    # Step 5: Writing the change
    changed_verb = "Registered" if installing else "Removed"
    entry_state = "registered" if installing else "removed"
    print_step(5, 6, "success", f"{changed_verb} sutra MCP entry",
               tty=_should_emit_json() is False)

    # Emit JSON if in non-TTY mode
    if _should_emit_json():
        emit_json(
            step=5,
            total=6,
            status="success",
            message=f"{changed_verb} sutra MCP entry",
            integrated_clients=[{"client": "opencode", "status": entry_state}],
        )

    # Final summary
    print_summary(
        5,
        0,
        0,
        integrated_clients=[f"opencode MCP entry {entry_state} in {path}"],
        next_steps=([
            "Run `sutra doctor` to verify the installation",
            "Restart OpenCode to pick up the new MCP entry",
        ] if installing else [
            "Restart OpenCode so it drops the sutra MCP entry",
        ]),
        tty=_should_emit_json() is False,
        title=("SUTRA INSTALLATION REPORT" if installing
               else "SUTRA UNINSTALLATION REPORT"),
    )

    if installing:
        print_warning("Restart OpenCode to confirm `sutra` appears in its MCP list")
    return 0
