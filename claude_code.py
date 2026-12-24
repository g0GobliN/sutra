"""Claude Code integration: the native hook plus the MCP recovery server.

Verified against the official Claude Code documentation (hooks, settings, MCP)
and Claude Code 2.1.268:

- User settings live at ``~/.claude/settings.json``, or
  ``$CLAUDE_CONFIG_DIR/settings.json`` when that variable is set.
- A ``PostToolUse`` command hook may return
  ``hookSpecificOutput.updatedToolOutput`` to replace the tool result for any
  tool (the older ``updatedMCPToolOutput`` was MCP-only).
- MCP servers are registered with ``claude mcp add --scope user``; the user
  config is ``$CLAUDE_CONFIG_DIR/.claude.json`` or ``~/.claude.json``.

The hook is the automatic path: Claude Code runs it without the user invoking
SUTRA. The MCP server is only needed for recovery (``sutra_restore``). Both are
installed together so a marker can be followed immediately.

This module owns the settings edit and the CLI calls; it never prints file
contents, and every write is backed up first.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

from .ui import (
    print_error,
    print_success,
    format_error,
)

SERVER_NAME = "sutra"
HOOK_EVENT = "PostToolUse"
SESSION_EVENT = "SessionStart"
HOOK_TIMEOUT_SECONDS = 60
DOCTOR_CLUE = "sutra-doctor-clue-2f8c"
DOCTOR_LINES = 3000
ID_RE = re.compile(r"id=(su_[0-9a-f]{32})")


def binary() -> str | None:
    """The Claude Code CLI, or None when it is not installed."""
    return shutil.which("claude")


def config_dir() -> pathlib.Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    if override:
        return pathlib.Path(override).expanduser()
    return pathlib.Path.home() / ".claude"


def settings_path() -> pathlib.Path:
    return config_dir() / "settings.json"


def hook_command(python: str | None = None) -> tuple[str, list[str]]:
    """The exact command Claude Code should run for the hook.

    ``python -m sutra.hook`` is used instead of a console-script path so the
    hook keeps working when the install directory changes or is not on PATH.
    """
    return (python or sys.executable, ["-m", "sutra.hook"])


def _handler(command: str, args: list[str]) -> dict:
    return {
        "type": "command",
        "command": command,
        "args": list(args),
        "timeout": HOOK_TIMEOUT_SECONDS,
    }


def _same_handler(handler: object, command: str, args: list[str]) -> bool:
    if not isinstance(handler, dict):
        return False
    return (handler.get("type") == "command"
            and handler.get("command") == command
            and list(handler.get("args") or []) == list(args))


def _handlers(document: dict, event: str = HOOK_EVENT):
    """Yield every hook handler object in one event's groups."""
    hooks = document.get("hooks")
    if not isinstance(hooks, dict):
        return
    groups = hooks.get(event)
    if not isinstance(groups, list):
        return
    for group in groups:
        if not isinstance(group, dict):
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler in handlers:
            yield handler


def _is_sutra_handler(handler: object) -> bool:
    """True for a handler this project owns, including an old interpreter.

    The installer uses ``<python> -m sutra.hook``. A user who followed the
    checkout instructions may instead have ``sutra-hook`` with no arguments.
    Both are SUTRA's; a different Python path is a reinstall, not a second
    integration.
    """
    if not isinstance(handler, dict) or handler.get("type") != "command":
        return False
    command = handler.get("command")
    if not isinstance(command, str) or not command:
        return False
    args = list(handler.get("args") or [])
    if args == ["-m", "sutra.hook"]:
        return True
    name = pathlib.Path(command).name
    return not args and name in {"sutra-hook", "sutra-hook.exe", "sutra-hook.py"}


def find_hook(document: dict, event: str = HOOK_EVENT) -> tuple[str, list[str]] | None:
    """The first SUTRA handler for one event, whatever Python installed it."""
    for handler in _handlers(document, event):
        if _is_sutra_handler(handler):
            return handler["command"], list(handler.get("args") or [])
    return None


def has_hook(document: dict, command: str, args: list[str],
             event: str = HOOK_EVENT) -> bool:
    return any(_same_handler(item, command, args)
               for item in _handlers(document, event))


def _add_event_handler(document: dict, event: str, command: str,
                       args: list[str]) -> bool:
    existing = find_hook(document, event)
    if existing == (command, list(args)):
        return False
    if existing is not None:
        _remove_matching(document, _is_sutra_handler, event)
    hooks = document.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError('the "hooks" setting is not an object')
    groups = hooks.setdefault(event, [])
    if not isinstance(groups, list):
        raise ValueError(f'"hooks.{event}" is not an array')
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError(f'"hooks.{event}" contains a non-object entry')
        handlers = group.setdefault("hooks", [])
        if not isinstance(handlers, list):
            raise ValueError(f'"hooks.{event}[].hooks" is not an array')
    # An omitted matcher means every tool; keep it in its own group so other
    # matchers and handlers are untouched.
    groups.append({"hooks": [_handler(command, args)]})
    return True


def add_hook(document: dict, command: str, args: list[str]) -> bool:
    """Add our PostToolUse and SessionStart handlers.

    A malformed ``hooks`` shape is refused rather than overwritten: the file
    is the user's, and guessing at a broken structure risks losing other
    hooks. An existing SUTRA handler is replaced, so upgrading the venv
    updates the command instead of adding a duplicate. The SessionStart hook
    delivers the bounded cost policy and stays silent when SUTRA is off.
    """
    changed = _add_event_handler(document, HOOK_EVENT, command, args)
    changed = _add_event_handler(
        document, SESSION_EVENT, command, args) or changed
    return changed


def _remove_matching(document: dict, matches, event: str = HOOK_EVENT) -> bool:
    """Remove matching handlers; prune only containers we emptied."""
    changed = False
    hooks = document.get("hooks")
    if not isinstance(hooks, dict):
        return False
    groups = hooks.get(event)
    if not isinstance(groups, list):
        return False
    kept_groups = []
    for group in groups:
        if not isinstance(group, dict):
            kept_groups.append(group)
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            kept_groups.append(group)
            continue
        kept = [item for item in handlers if not matches(item)]
        if len(kept) != len(handlers):
            changed = True
        if kept:
            if kept != handlers:
                group = {**group, "hooks": kept}
            kept_groups.append(group)
        # else: the group held only our handler; drop it with the handler.
    if not changed:
        return False
    if kept_groups:
        hooks[event] = kept_groups
    else:
        hooks.pop(event, None)
        if not hooks:
            document.pop("hooks", None)
    return True


def remove_hook(document: dict, command: str, args: list[str],
                event: str = HOOK_EVENT) -> bool:
    """Remove exactly the handler built from this command and args."""
    return _remove_matching(
        document, lambda item: _same_handler(item, command, args), event)


def remove_sutra_hooks(document: dict) -> bool:
    """Remove every SUTRA-owned handler, regardless of interpreter path."""
    changed = False
    hooks = document.get("hooks")
    events = list(hooks.keys()) if isinstance(hooks, dict) else [HOOK_EVENT]
    for event in events:
        changed = _remove_matching(document, _is_sutra_handler, event) or changed
    return changed


def load_settings(path: pathlib.Path) -> dict:
    if not path.exists():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} is not readable JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ValueError(f"{path}'s root is not a JSON object")
    return document


def _write_json(path: pathlib.Path, document: dict) -> None:
    from .installer import _write  # avoid import cycle: installer imports this module lazily

    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    if path.exists():
        _write(path, text)
        return
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                     dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _run(args: list[str], timeout: int = 60):
    executable = binary()
    if not executable:
        return None
    return subprocess.run([executable, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


# The stdio MCP server has no per-call session context, so the installer opts
# that one MCP process into explicit unscoped recovery; the hook still stores
# each entry with the host session id.
MCP_ENV = {"SUTRA_RESTORE_UNSCOPED": "1"}


def _mcp_add_args(python: str) -> list[str]:
    # Newer Claude CLIs parse -e as variadic; the server name must come first
    # or it is rejected as an environment pair.
    return ["mcp", "add", "--scope", "user", "--transport", "stdio",
            SERVER_NAME, "-e", "SUTRA_RESTORE_UNSCOPED=1",
            "--", python, "-m", "sutra.mcp"]


def _mcp_get() -> tuple[bool, str]:
    result = _run(["mcp", "get", SERVER_NAME], timeout=45)
    if result is None:
        return False, "the claude command is no longer on PATH"
    if result.returncode != 0:
        return False, "not configured"
    return True, result.stdout or ""


def mcp_config_paths() -> list[pathlib.Path]:
    """Where Claude Code may keep the user-scope MCP registry, read-only."""
    paths = [config_dir() / ".claude.json", pathlib.Path.home() / ".claude.json"]
    unique: list[pathlib.Path] = []
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _mcp_entry_readonly() -> tuple[dict | None, str]:
    """Read the user-scope MCP entry without running the Claude CLI.

    ``claude mcp get`` creates ``.claude.json`` when it does not exist, so
    status and doctor must not use it. The file is the source of truth, and a
    missing or malformed file is reported rather than repaired.
    """
    for path in mcp_config_paths():
        try:
            if not path.is_file():
                continue
            if path.stat().st_size > 8 * 1024 * 1024:
                return None, f"{path} is too large to inspect safely"
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return None, f"{path} is not readable JSON: {exc}"
        if not isinstance(document, dict):
            return None, f"{path}'s root is not a JSON object"
        servers = document.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        entry = servers.get(SERVER_NAME)
        if isinstance(entry, dict):
            return entry, str(path)
    return None, "not configured"


def _mcp_entries_on_disk() -> tuple[list[pathlib.Path], str | None]:
    """Claude config files that hold a SUTRA user-scope MCP entry, read-only."""
    found: list[pathlib.Path] = []
    for path in mcp_config_paths():
        try:
            if not path.is_file():
                continue
            if path.stat().st_size > 8 * 1024 * 1024:
                return [], f"{path} is too large to inspect safely"
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return [], f"{path} is not readable JSON: {exc}"
        if not isinstance(document, dict):
            return [], f"{path}'s root is not a JSON object"
        servers = document.get("mcpServers")
        if isinstance(servers, dict) and isinstance(servers.get(SERVER_NAME), dict):
            found.append(path)
    return found, None


def _remove_mcp_entry_from_file(
        path: pathlib.Path) -> tuple[pathlib.Path | None, bool, str | None]:
    """Remove only the SUTRA server key from a Claude config, with a backup."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, False, f"{path} is not readable JSON: {exc}"
    if not isinstance(document, dict):
        return None, False, f"{path}'s root is not a JSON object"
    servers = document.get("mcpServers")
    if not isinstance(servers, dict) or SERVER_NAME not in servers:
        return None, False, None
    del servers[SERVER_NAME]
    from . import installer

    try:
        backup = installer._write(
            path, json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    except OSError as exc:
        return None, False, f"could not write {path}: {exc}"
    return backup, True, None


def _entry_has_restore_env(entry: dict) -> bool:
    env = entry.get("env")
    return isinstance(env, dict) and str(env.get("SUTRA_RESTORE_UNSCOPED")) == "1"


def _entry_is_sutra(entry: dict) -> bool:
    args = entry.get("args")
    if not (isinstance(entry.get("command"), str) and entry.get("command")
            and isinstance(args, list) and all(isinstance(arg, str) for arg in args)):
        return False
    if args[-2:] == ["-m", "sutra.mcp"]:
        return True
    # A checkout install documents the bundled server path instead of -m.
    return len(args) == 1 and pathlib.Path(args[0]).name == "sutra-mcp-server.py"


def _mcp_restore_probe(entry: dict, entry_id: str, env: dict) -> tuple[bool, str]:
    """Start the configured MCP server and restore the probe id through it."""
    command = entry.get("command")
    args = entry.get("args")
    if (not isinstance(command, str) or not command
            or not isinstance(args, list)
            or not all(isinstance(arg, str) for arg in args)):
        return False, "the MCP entry has no usable command and args"
    initialize = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                   "clientInfo": {"name": "sutra-doctor", "version": "1"}},
    }
    call = {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "sutra_restore",
                   "arguments": {"id": entry_id, "mode": "search",
                                 "query": DOCTOR_CLUE, "context": 1}},
    }
    payload = "\n".join(json.dumps(item) for item in (initialize, call)) + "\n"
    probe_env = dict(env)
    entry_env = entry.get("env")
    if isinstance(entry_env, dict):
        for key, value in entry_env.items():
            if isinstance(key, str) and isinstance(value, str):
                probe_env[key] = value
    try:
        result = subprocess.run(
            [command, *args], input=payload, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30, env=probe_env)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"the configured MCP server did not start: {exc}"
    for line in (result.stdout or "").splitlines():
        try:
            response = json.loads(line)
        except ValueError:
            continue
        content = (response.get("result") or {}).get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                continue
            try:
                restored = json.loads(item["text"])
            except ValueError:
                continue
            if (restored.get("status") == "ok"
                    and DOCTOR_CLUE in restored.get("content", "")):
                return True, "the configured MCP server restored the probe"
    return False, "the configured MCP server did not restore the probe"


def _mcp_matches(text: str, python: str) -> bool:
    """Check the command and args reported by ``claude mcp get``."""
    command = args = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Command:"):
            command = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Args:"):
            args = stripped.split(":", 1)[1].strip()
    return command == python and args == "-m sutra.mcp"


def _mcp_connected(text: str) -> bool:
    for line in text.splitlines():
        if line.strip().startswith("Status:"):
            return "Connected" in line and "Failed" not in line
    return False


def _doctor_payload(root: pathlib.Path) -> tuple[dict, str]:
    """A real ``PostToolUse`` event whose full text is only on disk.

    Claude Code hands a hook the first 30,000 characters of a large Bash
    result and puts the rest in ``persistedOutputPath``. The probe reproduces
    that shape, so a passing doctor proves the installed hook reads the full
    file, not just the preview.
    """
    project = root / "projects" / "sutra-doctor"
    session = project / "session"
    results = session / "tool-results"
    results.mkdir(parents=True, exist_ok=True)
    lines = [f"doctor line {index} padding" for index in range(DOCTOR_LINES)]
    lines[len(lines) // 2] = f"CLUE: {DOCTOR_CLUE}"
    full = "\n".join(lines)
    path = results / "result.txt"
    # The declared size is the on-disk byte count; text-mode writes would add
    # CRLF on Windows and make the host's size check reject its own fixture.
    path.write_bytes(full.encode("utf-8"))
    transcript = project / "session.jsonl"
    transcript.write_bytes(b"{}\n")
    payload = {
        "hook_event_name": HOOK_EVENT,
        "session_id": "sutra-doctor",
        "tool_name": "Bash",
        "transcript_path": str(transcript),
        "tool_response": {
            "stdout": full[:29_999], "stderr": "", "interrupted": False,
            "isImage": False, "noOutputExpected": False,
            "persistedOutputPath": str(path),
            "persistedOutputSize": len(full.encode()),
        },
    }
    return payload, full


def _probe_output(updated: object) -> str:
    if isinstance(updated, str):
        return updated
    if isinstance(updated, dict) and isinstance(updated.get("stdout"), str):
        return updated["stdout"]
    return ""


def _restore_probe(entry_id: str, store_dir: pathlib.Path) -> dict:
    """Restore through the same in-process seam the CLI and MCP use."""
    from . import core

    keys = ("SUTRA_ENABLED", "SUTRA_STORE", "SUTRA_STORE_DIR", "HERMES_HOME",
            "SUTRA_STATS_FILE")
    saved = {key: os.environ.get(key) for key in keys}
    os.environ.update({
        "SUTRA_ENABLED": "1", "SUTRA_STORE": "1",
        "SUTRA_STORE_DIR": str(store_dir),
        "HERMES_HOME": str(store_dir.parent.parent),
        "SUTRA_STATS_FILE": str(store_dir.parent / "doctor-stats.jsonl"),
    })
    try:
        raw = core.restore({"id": entry_id, "mode": "search",
                            "query": DOCTOR_CLUE, "context": 1},
                           session_id="sutra-doctor")
        return json.loads(raw)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def doctor(*, python: str | None = None,
           hook: tuple[str, list[str]] | None = None) -> dict:
    """Prove the installed hook compresses and restores a real event.

    Configuration alone is not proof: this runs the same command Claude Code
    runs, with a synthetic payload shaped like the host's persisted-output
    event, then resolves the marker's id through the recovery seam. The probe
    uses a temporary store and never touches the user's entries or stats.
    """
    report: dict[str, object] = {
        "client": "claude",
        "settings": str(settings_path()),
        "hook": False,
        "policy_hook": False,
        "mcp": "not configured",
        "probe": "not run",
        "ok": False,
        "status": "fail",
    }
    if binary() is None:
        report.update({"status": "fail",
                       "probe": "the Claude Code executable is missing; the installed "
                                "hook and MCP entry cannot be used"})
        return report
    try:
        document = load_settings(settings_path())
    except ValueError as exc:
        report["error"] = str(exc)
        return report
    if hook is None:
        found = find_hook(document)
        if found is None:
            report["probe"] = "hook is not installed in the user settings"
            return report
        command, args = found
        report["hook"] = True
    else:
        command, args = hook
        report["hook"] = has_hook(document, command, args)
    report["policy_hook"] = has_hook(document, command, args, SESSION_EVENT)
    entry, mcp_detail = _mcp_entry_readonly()
    if entry is not None:
        report["mcp"] = "configured" if _entry_is_sutra(entry) else "different command"
        report["mcp_config"] = mcp_detail
    elif mcp_detail != "not configured":
        report["mcp"] = f"error: {mcp_detail}"
    if report["hook"] is not True:
        report["probe"] = "the named hook is not installed in the user settings"
        return report

    with tempfile.TemporaryDirectory(prefix="sutra-doctor-") as temporary:
        root = pathlib.Path(temporary)
        store = root / "store"
        try:
            payload, full = _doctor_payload(root)
        except OSError as exc:
            report["probe"] = f"could not build the probe: {exc}"
            return report
        env = dict(os.environ)
        env.update({"SUTRA_ENABLED": "1", "SUTRA_MODE": "balanced",
                    "SUTRA_STORE": "1",
                    "SUTRA_STORE_DIR": str(store),
                    "HERMES_HOME": str(root),
                    "SUTRA_STATS_FILE": str(root / "stats.jsonl")})
        try:
            result = subprocess.run(
                [command, *args], input=json.dumps(payload), capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=HOOK_TIMEOUT_SECONDS, env=env)
            response = json.loads(result.stdout or "{}")
            updated = response.get("hookSpecificOutput", {}).get("updatedToolOutput")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report["probe"] = f"hook did not answer: {exc}"
            return report
        output = _probe_output(updated)
        match = ID_RE.search(output)
        if "[sutra:" not in output or match is None:
            report["probe"] = "hook left the synthetic large result unchanged"
            return report
        if DOCTOR_CLUE in output:
            report["probe"] = "hook did not omit the buried clue"
            return report
        try:
            restored = _restore_probe(match.group(1), store)
        except Exception as exc:  # a broken recovery path is a failed probe
            report["probe"] = f"restore raised: {exc}"
            return report
        status = restored.get("status") if isinstance(restored, dict) else None
        content = restored.get("content", "") if isinstance(restored, dict) else ""
        recovered = status == "ok" and isinstance(content, str) and DOCTOR_CLUE in content
        report.update({
            "original_bytes": len(full.encode()),
            "compressed_bytes": len(output.encode()),
            "id": match.group(1),
            "recovered": recovered,
            "probe": ("compressed and restored" if status == "ok"
                      else f"restore status: {status}"),
        })
        if report["mcp"] == "configured" and entry is not None:
            verified, detail = _mcp_restore_probe(entry, match.group(1), env)
            report["mcp"] = "verified" if verified else f"configured, restore failed: {detail}"
        report["ok"] = (report["hook"] is True
                        and report["mcp"] == "verified"
                        and report["recovered"] is True)
        report["status"] = "pass" if report["ok"] else "fail"
    return report


def format_doctor(report: dict) -> str:
    if "error" in report:
        return f"claude: error: {report['error']}"
    probe = report.get("probe", "not run")
    if report.get("recovered"):
        probe += (f" ({report.get('original_bytes', 0):,} B -> "
                  f"{report.get('compressed_bytes', 0):,} B)")
    return (f"claude: hook={'yes' if report.get('hook') is True else 'no'} "
            f"policy_hook={'yes' if report.get('policy_hook') is True else 'no'} "
            f"mcp={report.get('mcp')} automatic={'yes' if report.get('ok') else 'no'} "
            f"status={report.get('status')} probe={probe}")


def install(*, python: str | None = None, dry_run: bool = False) -> int:
    """Install the hook and MCP entry; verify both. Returns an exit code."""
    if not binary():
        print_error("claude is not installed; nothing to configure")
        return 1
    python = python or sys.executable
    command, args = hook_command(python)
    path = settings_path()
    existed = path.exists()
    try:
        document = load_settings(path)
        changed = add_hook(document, command, args)
    except ValueError as exc:
        print(f"sutra: refusing to edit Claude Code settings: {exc}",
              file=sys.stderr)
        return 1

    if dry_run:
        # The Claude CLI creates ~/.claude.json even for `mcp get`, so a dry run
        # must not invoke it. Report the intended action instead.
        if changed:
            print(f"sutra: dry run, {path} would gain the PostToolUse and "
                  f"SessionStart hooks ({command} {' '.join(args)})")
        else:
            print_success(f"{path} already has the PostToolUse and SessionStart "
                          f"hooks; nothing to do")
        print(f"sutra: dry run, would run if absent: claude {' '.join(_mcp_add_args(python))}")
        return 0

    existing, detail = _mcp_get()
    if existing and not _mcp_matches(detail, python):
        print("sutra: a different sutra MCP entry already exists in Claude Code; "
              "run `sutra uninstall --client claude` first", file=sys.stderr)
        return 1

    stale_mcp = False
    if existing:
        entry, _ = _mcp_entry_readonly()
        if (entry is not None and _entry_is_sutra(entry)
                and not _entry_has_restore_env(entry)):
            stale_mcp = True
    if stale_mcp:
        removed = _run(["mcp", "remove", SERVER_NAME, "--scope", "user"], timeout=45)
        if removed is None or removed.returncode != 0:
            message = ((removed.stderr or removed.stdout or "").strip()
                       if removed is not None else "claude failed")
            print(f"sutra: could not refresh the sutra MCP server entry: "
                  f"{message or 'claude failed'}", file=sys.stderr)
            return 1
        existing = False

    if changed:
        try:
            _write_json(path, document)
        except (OSError, ValueError) as exc:
            friendly = format_error("write-error", details=str(exc), step1="Run `sutra doctor` to diagnose", step2="Check file permissions and disk space")
            print_error(friendly)
            return 1
        print_success(f"PostToolUse and SessionStart hooks installed in {path}")
    else:
        print_success(f"the PostToolUse and SessionStart hooks are already installed "
                      f"in {path}; nothing to do")

    added_mcp = False
    if not existing:
        result = _run(_mcp_add_args(python), timeout=60)
        if result is None or result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip() if result else ""
            print(f"sutra: could not register the MCP server: {message or 'claude failed'}",
                  file=sys.stderr)
            _rollback_hook(path, document, command, args, existed=existed)
            return 1
        added_mcp = True
        print("sutra: registered the sutra MCP server (user scope)")

    connected, detail = _mcp_get()
    if connected and _mcp_connected(detail):
        print("sutra: Claude Code reports the MCP server connected")
    elif connected:
        print("sutra: the hook is installed, but Claude Code could not connect "
              "the MCP server; run `claude mcp get sutra` for the error", file=sys.stderr)
        if added_mcp:
            _run(["mcp", "remove", SERVER_NAME, "--scope", "user"], timeout=45)
        _rollback_hook(path, document, command, args, existed=existed)
        return 1

    report = doctor(python=python)
    print("sutra: " + format_doctor(report))
    if not report.get("ok"):
        print("sutra: the automatic integration is installed but the doctor probe "
              "failed; run `sutra doctor` after fixing the reported issue",
              file=sys.stderr)
        return 1
    return 0


def _rollback_hook(path: pathlib.Path, document: dict, command: str,
                    args: list[str], *, existed: bool) -> None:
    """Remove a hook written by a failed install, keeping the user's file."""
    try:
        remove_sutra_hooks(document)
        if existed:
            _write_json(path, document)
        else:
            path.unlink(missing_ok=True)
        print("sutra: rolled back the hook because the MCP recovery server "
              "could not be connected", file=sys.stderr)
    except (OSError, ValueError) as exc:
        print(f"sutra: could not roll back {path}: {exc}; run `sutra uninstall "
              "--client claude`", file=sys.stderr)


def uninstall(*, python: str | None = None, dry_run: bool = False) -> int:
    python = python or sys.executable
    command, args = hook_command(python)
    path = settings_path()
    try:
        document = load_settings(path)
        changed = remove_sutra_hooks(document)
    except ValueError as exc:
        print(f"sutra: refusing to edit Claude Code settings: {exc}",
              file=sys.stderr)
        return 1

    if dry_run:
        # Do not ask the Claude CLI: `mcp get` creates ~/.claude.json.
        if changed:
            print(f"sutra: dry run, {path} would lose the PostToolUse hook")
        print("sutra: dry run, would remove the sutra MCP server if registered")
        return 0

    if changed:
        try:
            _write_json(path, document)
        except (OSError, ValueError) as exc:
            friendly = format_error("write-error", details=str(exc), step1="Run `sutra doctor` to diagnose", step2="Check file permissions and disk space")
            print_error(friendly)
            return 1
        print(f"sutra: removed the PostToolUse hook from {path}")

    entries, disk_problem = _mcp_entries_on_disk()
    if binary() is not None:
        existing, _ = _mcp_get()
        if existing:
            result = _run(["mcp", "remove", SERVER_NAME, "--scope", "user"], timeout=45)
            message = (result.stderr or result.stdout or "").strip() if result else ""
            if result is not None and result.returncode == 0:
                print("sutra: removed the sutra MCP server")
                entries, disk_problem = _mcp_entries_on_disk()
                if not entries and not disk_problem:
                    return 0
            elif "not found" in message.lower():
                print("sutra: removed the sutra MCP server")
                entries, disk_problem = _mcp_entries_on_disk()
                if not entries and not disk_problem:
                    return 0
            elif not entries:
                detail = (f"could not read Claude Code MCP config: {disk_problem}"
                          if disk_problem else
                          f"could not remove the MCP server: {message}")
                print(f"sutra: {detail}", file=sys.stderr)
                return 1
            else:
                print(f"sutra: claude mcp remove did not complete "
                      f"({message[-200:]}); editing the config directly")
        elif not entries:
            if disk_problem:
                print(f"sutra: could not read Claude Code MCP config: {disk_problem}",
                      file=sys.stderr)
                return 1
            print("sutra: Claude Code has no sutra MCP entry; nothing to do")
            return 0
    elif not entries:
        if disk_problem:
            print(f"sutra: could not read Claude Code MCP config: {disk_problem}",
                  file=sys.stderr)
            return 1
        print("sutra: Claude Code has no sutra MCP entry; nothing to do")
        return 0

    if disk_problem:
        print(f"sutra: could not read Claude Code MCP config: {disk_problem}",
              file=sys.stderr)
        return 1
    errors = 0
    for entry_path in entries:
        backup, removed, problem = _remove_mcp_entry_from_file(entry_path)
        if problem:
            print(f"sutra: could not remove the MCP server from {entry_path}: {problem}",
                  file=sys.stderr)
            errors = 1
            continue
        if not removed:
            continue
        print(f"sutra: removed the sutra MCP server from {entry_path}")
        if backup:
            print(f"sutra: backup at {backup}")
    return 1 if errors else 0


def status() -> dict:
    """A read-only report; never edits a file."""
    path = settings_path()
    command, args = hook_command()
    report = {
        "client": "claude",
        "binary": binary(),
        "settings": str(path),
        "hook": False,
        "mcp": "not configured",
        "automatic": False,
    }
    try:
        report["hook"] = find_hook(load_settings(path)) is not None
        report["automatic"] = report["hook"] is True
    except ValueError as exc:
        report["hook"] = f"error: {exc}"
    entry, detail = _mcp_entry_readonly()
    if entry is not None:
        report["mcp"] = "configured" if _entry_is_sutra(entry) else "different command"
        report["mcp_config"] = detail
    elif detail != "not configured":
        report["mcp"] = f"error: {detail}"
    return report
