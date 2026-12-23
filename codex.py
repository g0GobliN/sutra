"""Codex CLI integration: PostToolUse feedback replacement plus MCP recovery.

Codex 0.166.0 supports lifecycle hooks. A ``PostToolUse`` command hook can
return ``continue: false`` with a ``stopReason``: Codex replaces the tool result
with that text, marks the hook run ``Stopped`` and continues the turn. SUTRA
uses that contract to put the compressed copy (and its recovery marker) in front
of the model. The MCP server stays registered for ``sutra_restore``; the hook
and MCP server share one store.

Codex rejects ``updatedMCPToolOutput`` explicitly, so the feedback contract is
the only supported replacement path. The installer writes a user-level
``hooks.json`` entry, using Codex's own ``codex mcp add``/``remove`` commands for
MCP, so the user's ``config.toml`` keeps its comments and other servers. Every
read is bounded; a malformed file or a different existing SUTRA entry is refused
rather than overwritten.

Codex requires a one-time trust review for a user hook. The installer cannot
record that trust without bypassing Codex's security model, so it prints the
``/hooks`` instruction and ``doctor`` reports ``limited`` until the hook is
trusted. No claim of automatic interception is made before that review.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib

try:
    from . import config as _config
except ImportError:  # imported as a top-level module by some tests/scripts
    _config = None
from .ui import print_error, print_info, print_success, trust_label

CLIENT = "codex"
SERVER_NAME = "sutra"
HOOK_MARKER = "sutra-codex-hook.py"
HOOK_MATCHER = "Bash|exec_command"
HOOK_EVENT = "PostToolUse"
SESSION_EVENT = "SessionStart"
SESSION_MATCHER = "startup|resume|clear|compact|fork"
HOOK_TIMEOUT_SECONDS = 60
DOCTOR_CLUE = "SUTRA-CODEX-DOCTOR-CLUE"
ID_RE = re.compile(r"id=(su_[0-9a-f]{32})")
HOST_LIMIT = (
    "Codex replaces the model-visible result with PostToolUse feedback; "
    "the hook needs one-time trust in /hooks and Codex records the run as Stopped"
)


def binary() -> str | None:
    """The Codex CLI, or None when it is not installed."""
    return shutil.which("codex")


def config_home() -> pathlib.Path:
    override = os.environ.get("CODEX_HOME")
    if override:
        return pathlib.Path(override).expanduser()
    return pathlib.Path.home() / ".codex"


def config_path() -> pathlib.Path:
    return config_home() / "config.toml"


def hooks_path() -> pathlib.Path:
    return config_home() / "hooks.json"


def hook_script() -> pathlib.Path:
    return pathlib.Path(__file__).with_name("scripts") / HOOK_MARKER


def _hook_command(python: str) -> str:
    return f"{shlex.quote(python)} {shlex.quote(str(hook_script()))}"


def _run(args: list[str], timeout: int = 45):
    executable = binary()
    if executable is None:
        return None
    env = dict(os.environ)
    env["CODEX_HOME"] = str(config_home())
    try:
        return subprocess.run(
            [executable, *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def _list() -> tuple[list[dict] | None, str | None]:
    result = _run(["mcp", "list", "--json"])
    if result is None:
        return None, "codex did not run"
    if result.returncode != 0:
        return None, (result.stderr or result.stdout or "codex failed").strip()[-300:]
    try:
        payload = json.loads(result.stdout)
    except ValueError as exc:
        return None, f"codex returned invalid JSON: {exc}"
    if not isinstance(payload, list):
        return None, "codex returned a non-list MCP report"
    return [item for item in payload if isinstance(item, dict)], None


def _entry(entries: list[dict] | None) -> dict | None:
    if not entries:
        return None
    for entry in entries:
        if entry.get("name") == SERVER_NAME:
            return entry
    return None


def _env_has_restore_unscoped(env: object) -> bool:
    if isinstance(env, dict):
        return str(env.get("SUTRA_RESTORE_UNSCOPED")) == "1"
    if isinstance(env, list):
        return any(str(item).replace(" ", "") == "SUTRA_RESTORE_UNSCOPED=1"
                   for item in env)
    return False


def _entry_has_restore_env(entry: dict) -> bool:
    transport = entry.get("transport")
    if isinstance(transport, dict) and _env_has_restore_unscoped(
            transport.get("env")):
        return True
    config_entry, error = _config_entry()
    if error is None and config_entry is not None:
        config_transport = config_entry.get("transport")
        return isinstance(config_transport, dict) and _env_has_restore_unscoped(
            config_transport.get("env"))
    return False


def _matches(entry: dict, python: str) -> bool:
    transport = entry.get("transport")
    if not isinstance(transport, dict):
        return False
    return (
        transport.get("type") == "stdio"
        and transport.get("command") == python
        and list(transport.get("args") or []) == ["-m", "sutra.mcp"]
    )


def _config_entry() -> tuple[dict | None, str | None]:
    """Read the MCP entry from config.toml without invoking the Codex CLI."""
    path = config_path()
    if not path.is_file():
        return None, "not configured"
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{path} is not readable TOML: {exc}"
    servers = document.get("mcp_servers")
    if not isinstance(servers, dict):
        return None, "not configured"
    entry = servers.get(SERVER_NAME)
    if not isinstance(entry, dict):
        return None, "not configured"
    return {
        "name": SERVER_NAME,
        "enabled": entry.get("enabled", True),
        "transport": {
            "type": "stdio",
            "command": entry.get("command"),
            "args": list(entry.get("args") or []),
            "env": entry.get("env"),
        },
    }, None


# -- hooks.json --------------------------------------------------------------

def _load_hooks(path: pathlib.Path) -> dict:
    if not path.is_file():
        return {"hooks": {}}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from None
    if not isinstance(document, dict):
        raise ValueError(f"{path} is not a JSON object")
    hooks = document.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{path}: 'hooks' is not an object")
    groups = hooks.get("PostToolUse", [])
    if not isinstance(groups, list):
        raise ValueError(f"{path}: 'hooks.PostToolUse' is not an array")
    return document


def _locate_hook(document: dict, event: str = HOOK_EVENT) -> tuple[int, int] | None:
    groups = document.get("hooks", {}).get(event, [])
    if not isinstance(groups, list):
        return None
    for group_index, group in enumerate(groups):
        if not isinstance(group, dict):
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler_index, handler in enumerate(handlers):
            if (isinstance(handler, dict)
                    and HOOK_MARKER in str(handler.get("command", ""))):
                return group_index, handler_index
    return None


def _group(command: str, event: str = HOOK_EVENT) -> dict:
    group: dict = {
        "hooks": [{
            "type": "command",
            "command": command,
            "timeout": 30,
            "statusMessage": ("Compressing tool output with SUTRA"
                              if event == HOOK_EVENT else
                              "Loading SUTRA cost policy"),
        }],
    }
    if event == HOOK_EVENT:
        group["matcher"] = HOOK_MATCHER
    elif event == SESSION_EVENT:
        group["matcher"] = SESSION_MATCHER
    return group


def _write_hooks(path: pathlib.Path, document: dict) -> pathlib.Path | None:
    from . import installer

    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return installer._write(path, text)
    temporary = path.with_name(path.name + ".sutra-tmp")
    temporary.write_text(text, encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    return None


def _installed_hook() -> dict:
    """Read-only hook state: command, indices and Codex's recorded trust."""
    state: dict = {"installed": False, "path": str(hooks_path()),
                   "command": None, "trusted": None}
    try:
        document = _load_hooks(hooks_path())
    except ValueError as exc:
        state["error"] = str(exc)
        return state
    located = _locate_hook(document)
    if located is None:
        return state
    group_index, handler_index = located
    handler = document["hooks"]["PostToolUse"][group_index]["hooks"][handler_index]
    state.update({
        "installed": True,
        "command": handler.get("command"),
        "group_index": group_index,
        "handler_index": handler_index,
    })
    trust_path = config_path()
    if not trust_path.is_file():
        return state
    try:
        config = tomllib.loads(trust_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    hooks = config.get("hooks")
    table = hooks.get("state") if isinstance(hooks, dict) else None
    if not isinstance(table, dict):
        return state
    key = f"{hooks_path()}:post_tool_use:{group_index}:{handler_index}"
    state["trusted"] = key in table
    return state


def hook_installed() -> bool:
    """Read-only: is a SUTRA PostToolUse handler present in hooks.json?"""
    return bool(_installed_hook()["installed"])


def _policy_uniform_selected() -> bool:
    if _config is None:
        return False
    try:
        return bool(_config.resolve().policy_uniform)
    except Exception:
        return False


def _install_hook(python: str, *, dry_run: bool) -> tuple[int, bool]:
    path = hooks_path()
    try:
        document = _load_hooks(path)
    except ValueError as exc:
        print_error(f"could not read Codex hooks: {exc}")
        return 1, False
    command = _hook_command(python)
    events = [HOOK_EVENT]
    if _policy_uniform_selected():
        events.append(SESSION_EVENT)
    changed = False
    for event in events:
        located = _locate_hook(document, event)
        if located is not None:
            handler = document["hooks"][event][located[0]]["hooks"][located[1]]
            if handler.get("command") == command and handler.get("type") == "command":
                if len(events) == 1:
                    print_info(f"Codex already has the SUTRA {event} hook; nothing to do")
                continue
            if dry_run:
                print_info(f"sutra: dry run, would update the SUTRA {event} hook in {path}")
                continue
            handler["command"] = command
            handler.setdefault("type", "command")
            handler.setdefault("timeout", 30)
            changed = True
            continue
        if dry_run:
            print_info(f"sutra: dry run, would add the SUTRA {event} hook to {path}")
            continue
        document.setdefault("hooks", {}).setdefault(event, []).append(
            _group(command, event))
        changed = True
    if dry_run:
        return 0, False
    if not changed:
        if len(events) == 1:
            return 0, False
        print_info("Codex already has the SUTRA hooks; nothing to do")
        return 0, False
    backup = _write_hooks(path, document)
    for event in events:
        print_success(f"sutra: installed the SUTRA {event} hook in {path}")
    if backup:
        print_info(f"sutra: backup at {backup}")
    print_info("sutra: Codex requires one-time trust: run /hooks and trust the SUTRA hook")
    return 0, True


def _remove_hook(*, dry_run: bool) -> tuple[int, bool]:
    path = hooks_path()
    try:
        document = _load_hooks(path)
    except ValueError as exc:
        print_error(f"could not read Codex hooks: {exc}")
        return 1, False
    located_any = False
    for event in (HOOK_EVENT, SESSION_EVENT):
        while True:
            located = _locate_hook(document, event)
            if located is None:
                break
            located_any = True
            if dry_run:
                print_info(f"sutra: dry run, would remove the SUTRA Codex {event} hook from {path}")
                break
            group_index, handler_index = located
            groups = document["hooks"][event]
            del groups[group_index]["hooks"][handler_index]
            if not groups[group_index].get("hooks"):
                del groups[group_index]
            if not groups:
                document["hooks"].pop(event, None)
    if not located_any:
        print_info("Codex has no SUTRA hooks; nothing to do")
        return 0, False
    if dry_run:
        if located_any:
            print_info(f"sutra: dry run, would remove the SUTRA PostToolUse hook from {path}")
        return 0, False
    if document == {"hooks": {}}:
        path.unlink(missing_ok=True)
    else:
        backup = _write_hooks(path, document)
        if backup:
            print_info(f"sutra: backup at {backup}")
    print_success(f"sutra: removed the SUTRA PostToolUse hook from {path}")
    return 0, True


# -- MCP ---------------------------------------------------------------------

# MCP stdio has no per-call session id, so the installer opts that local
# process into explicit unscoped recovery; the hook still records the host
# session id on each entry it stores.
MCP_ENV = {"SUTRA_RESTORE_UNSCOPED": "1"}


def _install_mcp(python: str, *, dry_run: bool) -> int:
    command = ["mcp", "add", SERVER_NAME, "--env", "SUTRA_RESTORE_UNSCOPED=1",
               "--", python, "-m", "sutra.mcp"]
    if dry_run:
        entry, error = _config_entry() if config_home().is_dir() else (None, None)
        if error not in (None, "not configured"):
            print_error(f"could not read Codex MCP config: {error}")
            return 1
        if entry is not None:
            if not _matches(entry, python):
                print_error("a different sutra MCP entry already exists in Codex; "
                            "run `sutra uninstall --client codex` first")
                return 1
            if _entry_has_restore_env(entry):
                print_info("Codex already has the sutra MCP entry; nothing to do")
                return 0
            print_info("sutra: dry run, would refresh the sutra MCP entry so "
                       "MCP recovery runs unscoped")
            return 0
        print_info(f"sutra: dry run, would run: codex {' '.join(command)}")
        return 0
    if config_home().is_dir():
        entries, error = _list()
    else:
        entries, error = [], None
    if entries is None:
        print_error(f"could not read Codex MCP config: {error}")
        return 1
    entry = _entry(entries)
    if entry is not None:
        if not _matches(entry, python):
            print_error("a different sutra MCP entry already exists in Codex; "
                        "run `sutra uninstall --client codex` first")
            return 1
        if _entry_has_restore_env(entry):
            print_info("Codex already has the sutra MCP entry; nothing to do")
            return 0
        removed = _run(["mcp", "remove", SERVER_NAME], timeout=45)
        if removed is None or removed.returncode != 0:
            detail = ((removed.stderr or removed.stdout) if removed else "codex did not run")
            print_error(f"could not refresh the Codex MCP entry: "
                        f"{(detail or '').strip()[-300:]}")
            return 1
        print_info("sutra: updating the sutra MCP entry for unscoped recovery")
    config_home().mkdir(parents=True, exist_ok=True)
    result = _run(command, timeout=60)
    if result is None or result.returncode != 0:
        detail = ((result.stderr or result.stdout) if result else "codex did not run")
        print_error(f"could not register the Codex MCP server: {(detail or '').strip()[-300:]}")
        return 1
    entries, error = _list()
    installed = _entry(entries) or {}
    if (entries is None or not _matches(installed, python)
            or not _entry_has_restore_env(installed)):
        print_error(f"Codex MCP registration could not be verified: {error or 'entry missing'}")
        _run(["mcp", "remove", SERVER_NAME], timeout=45)
        return 1
    print_success("sutra: registered the sutra MCP server with Codex")
    return 0


def _toml_header_path(line: str) -> tuple[str, ...] | None:
    stripped = line.strip()
    if not stripped.startswith("[") or stripped.startswith("[["):
        return None
    try:
        parsed = tomllib.loads(stripped + "\n")
    except ValueError:
        return None
    keys: list[str] = []
    node: object = parsed
    while isinstance(node, dict) and len(node) == 1:
        key, node = next(iter(node.items()))
        keys.append(key)
    return tuple(keys)


def _strip_mcp_text(text: str) -> str | None:
    """Remove ``mcp_servers.sutra`` tables/keys from TOML text, or None.

    The host owns config.toml, so comments and every unrelated table are kept
    where they are. The caller verifies the result parses and that no other
    content changed before writing it.
    """
    lines = text.splitlines(keepends=True)
    chunks: list[tuple[tuple[str, ...] | None, list[str]]] = []
    current_header: tuple[str, ...] | None = None
    current: list[str] = []
    for line in lines:
        header = _toml_header_path(line)
        if header is not None:
            if current:
                chunks.append((current_header, current))
            current_header, current = header, [line]
        else:
            current.append(line)
    if current:
        chunks.append((current_header, current))

    out: list[str] = []
    removed = False
    for header, chunk in chunks:
        if header is None:
            kept: list[str] = []
            for line in chunk:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    kept.append(line)
                    continue
                key_part = stripped.split("=", 1)[0].strip()
                pieces = [piece.strip().strip('"').strip("'")
                          for piece in key_part.split(".")]
                if pieces[:2] == ["mcp_servers", SERVER_NAME]:
                    removed = True
                    continue
                kept.append(line)
            out.extend(kept)
            continue
        if header[:2] == ("mcp_servers", SERVER_NAME):
            removed = True
            tail = len(chunk)
            comments: list[str] = []
            while tail > 1:
                line = chunk[tail - 1]
                if not line.strip():
                    tail -= 1
                    continue
                if line.lstrip().startswith("#"):
                    comments.insert(0, line)
                    tail -= 1
                    continue
                break
            out.extend(comments)
            continue
        if header == ("mcp_servers",):
            kept: list[str] = []
            for line in chunk[1:]:
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    kept.append(line)
                    continue
                key_part = stripped.split("=", 1)[0].strip()
                pieces = [piece.strip().strip('"').strip("'")
                          for piece in key_part.split(".")]
                # `sutra` and dotted keys under it (`sutra.env`, `sutra.other`)
                # are SUTRA's entry; `sutra_extra` is a different key.
                if pieces and pieces[0] == SERVER_NAME:
                    removed = True
                    continue
                kept.append(line)
            out.append(chunk[0])
            out.extend(kept)
            continue
        out.extend(chunk)
    return "".join(out) if removed else None


def _remove_mcp_from_file(path: pathlib.Path, text: str,
                          document: dict) -> tuple[str | None, str | None]:
    updated = _strip_mcp_text(text)
    if updated is None:
        return None, "no textual [mcp_servers.sutra] section or key was found"
    try:
        after = tomllib.loads(updated)
    except ValueError as exc:
        return None, f"the edited config would not be valid TOML: {exc}"
    servers = after.get("mcp_servers")
    if isinstance(servers, dict) and SERVER_NAME in servers:
        return None, "the sutra entry could not be removed safely"
    before_other = {
        key: value for key, value in document.items() if key != "mcp_servers"
    }
    after_other = {
        key: value for key, value in after.items() if key != "mcp_servers"
    }
    if before_other != after_other:
        return None, "the edit would have changed unrelated config"
    before_servers = document.get("mcp_servers")
    after_servers = after.get("mcp_servers")
    left = ({key: value for key, value in before_servers.items()
             if key != SERVER_NAME} if isinstance(before_servers, dict) else {})
    right = after_servers if isinstance(after_servers, dict) else {}
    if left != right:
        return None, "the edit would have changed another MCP server"
    return updated, None


def _remove_mcp(*, dry_run: bool) -> int:
    path = config_path()
    text = ""
    document: dict = {}
    entry = None
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
            document = tomllib.loads(text)
        except (OSError, ValueError) as exc:
            print_error(f"could not read Codex MCP config: {exc}")
            return 1
        servers = document.get("mcp_servers")
        entry = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
    if dry_run:
        if not isinstance(entry, dict):
            print_info("sutra: Codex has no sutra MCP entry; nothing to do")
            return 0
        print_info("sutra: dry run, would remove the sutra MCP entry from Codex")
        return 0
    if binary() is not None:
        entries, error = _list()
        if entries is None:
            print_error(f"could not read Codex MCP config: {error}")
            return 1
        if _entry(entries) is not None:
            result = _run(["mcp", "remove", SERVER_NAME], timeout=45)
            if result is not None and result.returncode == 0:
                print_success("sutra: removed the sutra MCP entry from Codex")
                return 0
            detail = ((result.stderr or result.stdout) if result else "codex did not run")
            if not isinstance(entry, dict):
                print_error(f"could not remove the Codex MCP entry: "
                            f"{(detail or '').strip()[-300:]}")
                return 1
            print_info(f"sutra: codex mcp remove did not complete "
                       f"({(detail or '').strip()[-200:]}); editing {path} directly")
        elif not isinstance(entry, dict):
            print_info("sutra: Codex has no sutra MCP entry; nothing to do")
            return 0
    elif not isinstance(entry, dict):
        print_info("sutra: Codex has no sutra MCP entry; nothing to do")
        return 0
    updated, problem = _remove_mcp_from_file(path, text, document)
    if updated is None:
        print_error(f"could not remove the sutra MCP entry from {path}: {problem}. "
                    f"Remove [mcp_servers.{SERVER_NAME}] and its subtables by hand.")
        return 1
    from . import installer
    backup = installer._write(path, updated)
    print_success(f"sutra: removed the sutra MCP entry from {path}")
    print_info(f"sutra: backup at {backup}")
    return 0


# -- public operations -------------------------------------------------------

def status() -> dict:
    """Read-only report; ``automatic`` requires an installed, trusted hook."""
    hook = _installed_hook()
    report = {
        "client": CLIENT,
        "binary": binary(),
        "config": str(config_path()),
        "hook": "installed" if hook["installed"] else "not installed",
        "hook_path": hook["path"],
        "trusted": hook.get("trusted"),
        "mcp": "not configured",
        "automatic": bool(hook["installed"] and hook.get("trusted") is True),
        "tier": "automatic" if hook["installed"] else "mcp-only",
        "host_limit": HOST_LIMIT,
    }
    if report["binary"] is None:
        return report
    entry, error = _config_entry()
    if error not in (None, "not configured"):
        report["mcp"] = f"error: {error}"
    elif entry is not None:
        report["mcp"] = ("configured" if entry.get("enabled", True)
                         else "configured, disabled")
    return report


def install(*, python: str | None = None, dry_run: bool = False) -> int:
    """Install the PostToolUse hook and the MCP recovery server."""
    if binary() is None:
        print_error("sutra: codex is not installed; nothing to configure")
        return 1
    python = python or sys.executable
    code, hook_added = _install_hook(python, dry_run=dry_run)
    if code:
        return code
    code = _install_mcp(python, dry_run=dry_run)
    if code and hook_added:
        _remove_hook(dry_run=False)
    return code


def uninstall(*, dry_run: bool = False) -> int:
    """Remove only the hook and MCP entry SUTRA owns.

    The hook is removed even when the Codex binary has since disappeared; a
    leftover hooks.json entry must not outlive the integration.
    """
    code, _ = _remove_hook(dry_run=dry_run)
    return max(code, _remove_mcp(dry_run=dry_run))


def _probe(command: str, python: str) -> tuple[bool, str]:
    """Run the configured hook on a synthetic Bash event and restore its id."""
    text = "\n".join(
        [f"line {index} nominal" for index in range(3000)]
        + [f"{DOCTOR_CLUE}"] + [f"line {index} tail" for index in range(1000)])
    payload = {
        "hook_event_name": "PostToolUse",
        "session_id": "sutra-doctor",
        "tool_name": "Bash",
        "tool_response": text,
    }
    with tempfile.TemporaryDirectory(prefix="sutra-codex-doctor-") as temporary:
        root = pathlib.Path(temporary)
        store = root / "store"
        env = dict(os.environ)
        env.update({"SUTRA_ENABLED": "1", "SUTRA_MODE": "balanced",
                    "SUTRA_STORE": "1",
                    "SUTRA_STORE_DIR": str(store),
                    "HERMES_HOME": str(root),
                    "SUTRA_STATS_FILE": str(root / "stats.jsonl")})
        try:
            argv = shlex.split(command)
            if not argv:
                argv = [python, str(hook_script())]
            result = subprocess.run(
                argv, input=json.dumps(payload), capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=HOOK_TIMEOUT_SECONDS, env=env)
            response = json.loads(result.stdout or "{}")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return False, f"hook did not answer: {exc}"
        output = response.get("stopReason")
        if response.get("continue") is not False or not isinstance(output, str):
            return False, "hook left the synthetic large result unchanged"
        match = ID_RE.search(output)
        if "[sutra:" not in output or match is None:
            return False, "hook did not return a recovery marker"
        keys = ("SUTRA_ENABLED", "SUTRA_STORE", "SUTRA_STORE_DIR",
                "HERMES_HOME", "SUTRA_STATS_FILE")
        saved = {key: os.environ.get(key) for key in keys}
        os.environ.update({key: env[key] for key in keys})
        try:
            from . import core
            raw = core.restore({"id": match.group(1), "mode": "search",
                                "query": DOCTOR_CLUE, "context": 1},
                               session_id="sutra-doctor")
            restored = json.loads(raw)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        if restored.get("status") != "ok" or DOCTOR_CLUE not in restored.get("content", ""):
            return False, "the marker's id did not restore the original clue"
    return True, "hook compressed and restored the synthetic result"


def doctor(*, python: str | None = None) -> dict:
    """Report the real Codex state; trust and a live probe are required."""
    hook = _installed_hook()
    report = {
        "client": CLIENT,
        "binary": binary(),
        "config": str(config_path()),
        "hook": bool(hook["installed"]),
        "trusted": hook.get("trusted"),
        "mcp": "not configured",
        "automatic": False,
        "tier": "mcp-only",
        "host_limit": HOST_LIMIT,
        "ok": False,
        "status": "fail",
        "probe": "codex is not installed",
    }
    if report["binary"] is None:
        report["status"] = "not-installed"
        return report
    if hook.get("error"):
        report["probe"] = f"could not read hooks.json: {hook['error']}"
        return report
    if not hook["installed"]:
        report["probe"] = "the SUTRA PostToolUse hook is not installed"
        return report
    entry, error = _config_entry()
    if error not in (None, "not configured"):
        report["probe"] = f"could not read MCP config: {error}"
        return report
    if entry is not None:
        report["mcp"] = ("configured" if entry.get("enabled", True)
                         else "configured, disabled")
    passed, detail = _probe(str(hook.get("command") or ""),
                            python or sys.executable)
    if not passed:
        report["probe"] = detail
        return report
    if entry is None:
        report["probe"] = "the hook works, but sutra_restore is not registered"
        return report
    if not _matches(entry, python or sys.executable):
        report["mcp"] = "different command"
        report["probe"] = "the registered sutra MCP command does not match this install"
        return report
    if entry.get("enabled", True) is not True:
        report["mcp"] = "configured, disabled"
        report["probe"] = "the sutra MCP server is disabled in Codex"
        return report
    report["automatic"] = bool(hook.get("trusted") is True)
    if report["automatic"]:
        report.update({"ok": True, "status": "ok",
                       "tier": "automatic",
                       "probe": "hook compressed and restored; hook is trusted"})
    else:
        report.update({"ok": True, "status": "limited", "tier": "hook-untrusted",
                       "probe": "hook compressed and restored; run /hooks in "
                                "Codex to trust it before automatic use"})
    return report


def format_doctor(report: dict) -> str:
    if "error" in report:
        return f"codex: error: {report['error']}"
    hook_trust = report.get("trusted")
    return (f"codex: hook={'yes' if report.get('hook') else 'no'} "
            f"trusted={trust_label(hook_trust)} mcp={report.get('mcp')} "
            f"automatic={'yes' if report.get('automatic') else 'no'} "
            f"status={report.get('status')} probe={report.get('probe')}")
