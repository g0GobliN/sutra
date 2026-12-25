"""The `sutra` console command: the one owner of the command surface.

It parses the arguments, then hands each command to its owner: `install`,
`uninstall` and `status` to the client integrations, and the tool contract
(compress, restore, config) to the bundled `scripts/sutra-cli.py` through
`runner`.

`install` configures every client it can verify. Claude Code gets the native
PostToolUse hook (automatic replacement) plus the MCP recovery server; OpenCode
gets the generated automatic plugin plus, when its config exists, the MCP
recovery entry. The OpenCode plugin runs the Python core per oversized result;
there is no daemon or network listener.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import os
import shutil
import sys
import types
from pathlib import Path

from . import __version__, dsh, installer, openclaw, runner
from .redact import redacts_output
from .ui import (
    format_error,
    print_error,
    print_info,
    print_success,
    print_warning,
    print_summary,
    print_panel,
    emit_json,
    theme_session,
    trust_label,
    _json_env,
)

# Commands whose stdout is a data channel, not human-facing output: theming
# them would corrupt restored bytes or machine JSON.
_MACHINE_OUTPUT_COMMANDS = frozenset({
    "compress", "restore", "shorten-results",
    "process-result", "pre-execute", "optimize-request",
})

# Reports degrade instead of failing; this is where a degraded one says so.
LOGGER = logging.getLogger(__name__)

# Detected by `sutra detect`, but deliberately not installed: neither host has
# a supported output-replacement hook, so SUTRA can only be added to their MCP
# config by hand. Naming one must explain that instead of an argparse error.
MANUAL_CLIENTS = ("cursor", "windsurf")

USAGE = """sutra {version}

usage:
  sutra [--plain] [--json] [--accessible] [--ascii] [--no-color]
        [--theme dark|light|auto|ansi|mono] [--dry-run]
        (bare `sutra` opens the terminal dashboard over config, hosts, savings,
         store, modes and doctor; non-TTY input prints the plain panels and exits)
  sutra install [--client hermes|claude|opencode|openchamber|openclaw|codex|dsh]... [--all] [--config PATH] [--dry-run] [--json]
  sutra uninstall [--client hermes|claude|opencode|openchamber|openclaw|codex|dsh]... [--all] [--config PATH] [--dry-run] [--json]
  sutra detect [--client NAME]... [--json]   (read-only client discovery)
  sutra status [--json]
  sutra setup [--client hermes|claude|opencode|openchamber|openclaw|codex|dsh]... [--all] [--yes] [--config PATH] [--mode off|balanced|aggressive|beast] [--dry-run] [--json]
        (guided install: detect supported hosts, install each adapter, verify
         with `sutra doctor`, and persist the chosen optimization mode; never
         interactive when stdin is not a TTY)
  sutra doctor [--client hermes|claude|opencode|openchamber|openclaw|codex|dsh]... [--json]  (prove integrations)
  sutra compress [--tool NAME] [--file PATH]   (stdin otherwise; unchanged when off)
  sutra restore --id ID [--session-id ID] [--unscoped] [--mode bytes|lines|search|full] ...
  sutra mode [off|balanced|aggressive|beast] [--clear] [--json]
        (off disables SUTRA completely, identical to SUTRA_ENABLED=0)
  sutra config show [--json]   (the resolved configuration, paths redacted)
  sutra integrations list [--json]
        (supported hosts, which are detected, and how each adapter runs)
  sutra logs [--file PATH] [--limit N] [--json]
        (the newest savings records: sizes, rule and recovery id, never output)
  sutra benchmark [--lines N] [--runs N] [--json]
        (time a rewrite over a generated payload; store redirected to a temp dir)
  sutra map [--root PATH] [--budget N] [--json]
  sutra explain [architecture|pipeline|paths] [--json]
        (which Rust extensions loaded, the stage order, and the paths in use;
        home directories are redacted)
  sutra redundancy check --key K [--dependency PATH]... [--command CMD] [--file PATH] [--json]
  sutra redundancy record --key K [--dependency PATH]... [--result FINGERPRINT] [--file PATH]
  sutra redundancy forget --key K [--file PATH]
  sutra context [--file PATH] [--budget N] [--unit tokens|bytes] [--near-duplicates] [--json]
  sutra cache [--json] [--write-cost W --read-cost R --miss-cost M --reuses N]
  sutra stats [--file PATH] [--json]   (aggregate the durable savings log)
  sutra impact report [--days N] [--json]   (show opt-in impact measurements)
  sutra impact sync                         (send queued aggregates for an active enrollment)
  sutra proxy [--host H] [--port P] [--upstream URL] [--verbose]
             (forward a host's requests through the request stage; point the host's
              base URL at it, e.g. ANTHROPIC_BASE_URL=http://127.0.0.1:8787)
  sutra shorten-results [--session ID]   (rewrite tool outputs handed over one by one;
              JSON {{"texts": [...]}} on stdin, {{"texts": [...], "changed": N}} back)
  sutra optimize-request [--session ID] [--expected-output-tokens N]
              [--output-saving-fraction F] [--cached-prefix-tokens N] [--inject-policy]
              (optimize a full provider request object from stdin; JSON report on stdout)
  sutra cost [--baseline-input N] [--baseline-output N] [--optimized-input N] [--optimized-output N]
             [--baseline-cached N] [--optimized-cached N] [--input-price P] [--output-price P]
             [--cached-price P] [--json]   (accounting with your own prices)
  sutra cost --original-input N [--billed-input N] [--cached N] [--output N] [--model-calls N]
             [--tool-calls N] [--processing-ms MS] [--validation-ms MS] [--provider-ms MS]
             [--total-ms MS] [--extra-cost C] [--tokenizer NAME] [--useful-tasks N]
             [--baseline-estimated] [--input-price P --output-price P] [--json]
  sutra update [--apply]   (check the package index; --apply upgrades this environment)
  sutra eval run|compare   (development harness; needs a repository checkout)
  sutra --version

`install` auto-detects installed clients unless a `--client` is named. It
writes a backup beside every file it edits and a dry run writes nothing.

`setup` auto-detects installed clients unless `--client` or `--all` names
them, installs the selected adapters, and verifies with `sutra doctor`. It
recommends the default `balanced` optimization mode and accepts `--mode` to
persist another choice after a successful setup. It prompts once on a TTY and
never prompts when stdin is piped, so CI and scripts cannot hang. `--dry-run`
writes nothing; `--json` prints one machine-readable result object and nothing
else.
"""


def _parser(action: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"sutra {action}",
        description=f"{action.capitalize()} SUTRA's client integrations.")
    parser.add_argument("--client", action="append",
                        choices=list(installer.CLIENTS) + list(MANUAL_CLIENTS),
                        help=("limit the operation to this client (repeatable); "
                              "cursor and windsurf are MCP-only, configured by hand"))
    parser.add_argument("--all", action="store_true",
                        help="every supported client, present or not")
    parser.add_argument("--config", default=None,
                        help="override the OpenCode config path")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the change; write nothing")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable output")
    return parser


def _selected(args) -> list[str]:
    if args.client:
        return list(dict.fromkeys(args.client))
    if args.config:
        # Backward-compatible: --config has always meant OpenCode.
        return ["opencode"]
    if args.all:
        return list(installer.CLIENTS)
    return installer.detect_clients()


def _mark_skipped(args, client: str) -> None:
    skipped = getattr(args, "_skipped_clients", None)
    if skipped is None:
        skipped = []
        try:
            setattr(args, "_skipped_clients", skipped)
        except Exception:
            return
    if client not in skipped:
        skipped.append(client)


def _restore_opencode_plugin(path: Path, before: bytes | None, dry_run: bool) -> None:
    if dry_run:
        return
    try:
        if before is None:
            path.unlink(missing_ok=True)
            try:
                path.parent.rmdir()
            except OSError as exc:
                LOGGER.debug("sutra: could not remove empty plugin directory %s: %s",
                             path.parent, exc)
        else:
            path.write_bytes(before)
    except OSError as exc:
        print_warning(f"sutra: could not roll back {path}: {exc}")


def _install_one(client: str, args, *, required: bool) -> int:
    if client in MANUAL_CLIENTS:
        print_error(
            f"{client} has no SUTRA installer: it is MCP-only and its built-in "
            "tool output cannot be replaced. Add the sutra MCP server by hand "
            "(see docs/guides/automatic-install.md), or install a supported client: "
            + ", ".join(installer.CLIENTS))
        return 1
    if client == "claude":
        from . import claude_code
        if not claude_code.binary():
            if required:
                print_error("claude is not installed")
                return 1
            print_warning("claude is not installed; skipped")
            _mark_skipped(args, client)
            return 0
        return claude_code.install(dry_run=args.dry_run)
    if client == "hermes":
        from . import hermes
        if not hermes.binary():
            if required:
                print_error("hermes is not installed")
                return 1
            print_warning("hermes is not installed; skipped")
            _mark_skipped(args, client)
            return 0
        return hermes.install(dry_run=args.dry_run)
    if client == "codex":
        from . import codex
        if not codex.binary():
            if required:
                print_error("codex is not installed")
                return 1
            print_warning("codex is not installed; skipped")
            _mark_skipped(args, client)
            return 0
        return codex.install(dry_run=args.dry_run)
    if client == "dsh":
        if dsh.binary() is None and not args.dry_run:
            if required:
                print_error("dsh is not installed")
                return 1
            print_warning("dsh is not installed; skipped")
            _mark_skipped(args, client)
            return 0
        return dsh.install(dry_run=args.dry_run)
    if client == "openclaw":
        # OpenClaw may not be installed on this host yet; the plugin itself is
        # still worth writing so it is ready when OpenClaw appears.
        if shutil.which("openclaw") is None:
            print_warning("openclaw is not installed; writing the plugin so it "
                          "is ready when OpenClaw starts")
        return openclaw.install(dry_run=args.dry_run)
    from . import opencode
    path = installer.opencode_config(args.config)
    if args.config and not path.exists():
        print_error(f"{path} does not exist; pass a path that exists")
        return 1
    if path.exists() and not path.is_file():
        print_error(f"{path} is not a file; pass the path to your OpenCode config")
        return 1
    if path.is_file() and not installer.preflight(path, installing=True):
        return 1
    plugin_file = opencode.plugin_path(args.config)
    plugin_before = None
    if not args.dry_run and plugin_file.is_file():
        try:
            plugin_before = plugin_file.read_bytes()
        except OSError as exc:
            LOGGER.debug("sutra: could not snapshot %s before install: %s",
                         plugin_file, exc)
    status = opencode.install(dry_run=args.dry_run, config_path=args.config)
    if status:
        return status
    if not path.exists():
        if args.dry_run:
            print_warning("dry run, no OpenCode config found; dry run would skip the MCP recovery entry")
        else:
            print_warning("no OpenCode config found; the automatic plugin is installed, MCP recovery entry skipped")
        return 0
    try:
        config_status = installer.install(path, dry_run=args.dry_run)
    except BaseException:
        _restore_opencode_plugin(plugin_file, plugin_before, args.dry_run)
        raise
    if config_status and not args.dry_run:
        _restore_opencode_plugin(plugin_file, plugin_before, args.dry_run)
    return config_status


def _uninstall_one(client: str, args, *, required: bool) -> int:
    # Uninstall never requires the host binary: the artifacts SUTRA wrote must
    # still be removable after a client is uninstalled or renamed. Each adapter
    # handles a missing host and reports what it could not clean up.
    if client in MANUAL_CLIENTS:
        print_info(f"{client} is MCP-only and SUTRA never installs into it; "
                   "nothing to uninstall")
        return 0
    if client == "claude":
        from . import claude_code
        return claude_code.uninstall(dry_run=args.dry_run)
    if client == "hermes":
        from . import hermes
        return hermes.uninstall(dry_run=args.dry_run)
    if client == "codex":
        from . import codex
        return codex.uninstall(dry_run=args.dry_run)
    if client == "dsh":
        return dsh.uninstall(dry_run=args.dry_run)
    if client == "openclaw":
        return openclaw.uninstall(dry_run=args.dry_run)
    from . import opencode
    status = opencode.uninstall(dry_run=args.dry_run, config_path=args.config)
    path = installer.opencode_config(args.config)
    if path.exists():
        status = max(status, installer.uninstall(path, dry_run=args.dry_run))
    return status


def _apply(action: str, args) -> int:
    clients = _selected(args)
    if not clients:
        message = ("no supported client detected; name one with --client "
                   "(hermes, claude, opencode, openchamber, openclaw, codex, dsh); "
                   "cursor and windsurf are MCP-only and configured by hand")
        json_mode = getattr(args, "json", False) or _json_env()
        if json_mode:
            emit_json(status="fail", message=message,
                      error={"category": "no-clients", "message": message})
        else:
            print_error(message)
        return 1
    required = bool(args.client)
    status = 0
    results: dict[str, int] = {}
    recorded_skipped = set(getattr(args, "_skipped_clients", []) or [])
    json_mode = getattr(args, "json", False) or _json_env()
    for client in clients:
        operation = _install_one if action == "install" else _uninstall_one
        try:
            if json_mode:
                # The adapters predate --json and print their own progress and
                # summaries. Keep stdout machine-readable: discard those lines
                # and let this command emit the one JSON object callers parse.
                with contextlib.redirect_stdout(io.StringIO()):
                    code = operation(client, args, required=required)
            else:
                code = operation(client, args, required=required)
        except Exception as exc:  # one broken adapter must not block the others
            if isinstance(exc, PermissionError):
                friendly = format_error(
                    "permission-error",
                    details=str(exc),
                    step1="Run `sutra doctor` to diagnose the issue",
                    step2="Check file permissions and ensure the config is not read-only",
                )
            else:
                # Never replace the adapter's own error with a generic category:
                # the exception text is the only clue to what actually broke.
                friendly = (f"{client} {action} failed: "
                            f"{type(exc).__name__}: {exc}\n"
                            f"💡 Run `sutra doctor --client {client}` to diagnose.")
            print_error(friendly)
            code = 1
        results[client] = code
        status = max(status, code)
    recorded_skipped.update(getattr(args, "_skipped_clients", []) or [])
    verb = "install" if action == "install" else "uninstall"
    if json_mode:
        skipped_clients: list[str] = []
        if action == "install":
            # A zero exit only means the adapter did not fail: a client whose
            # host is absent is skipped, and must not be reported as configured.
            try:
                rows = {row.get("client"): row for row in _rows(args.config)
                        if row.get("client") and "error" not in row}
            except Exception:
                rows = {}
            skipped_clients = [
                client for client, code in results.items()
                if code == 0 and (client in recorded_skipped
                                  or client not in rows
                                  or not _row_configured(rows[client]))
            ]
        succeeded = sum(1 for client, code in results.items()
                        if code == 0 and client not in skipped_clients)
        failed = sum(1 for code in results.values() if code != 0)
        if failed:
            json_status = "fail"
        elif skipped_clients:
            json_status = "partial"
        else:
            json_status = "success"
        integrated_clients = []
        for client, code in results.items():
            if code != 0:
                label = "failed"
            elif client in skipped_clients:
                label = "skipped"
            else:
                label = "configured" if action == "install" else "removed"
            integrated_clients.append(f"{client}: {label}")
        if action == "install":
            next_steps = ["Run `sutra doctor` to verify the installation"]
        else:
            next_steps = ["Run `sutra doctor` to verify the removal"]
        emit_json(
            step=len(results),
            total=len(results),
            status=json_status,
            message=f"{verb.capitalize()} complete",
            success=succeeded,
            failed=failed,
            skipped=len(skipped_clients),
            integrated_clients=integrated_clients,
            next_steps=next_steps,
        )
    elif action == "install":
        _install_summary(clients, results, args.dry_run, args.config,
                         recorded_skipped)
    return status


def _dry_run_label(label: str) -> str:
    """Say what the dry run *would* do, not what the current state is."""
    replacements = (
        ("=not configured", "=would configure"),
        ("=hook-only", "=would add MCP"),
        ("=installed, not enabled", "=would enable"),
        ("=configured, MCP skipped", "=would configure, MCP skipped"),
    )
    for old, new in replacements:
        if label.endswith(old):
            return label[: -len(old)] + new
    return label


def _mode_info() -> dict[str, object]:
    """The current optimization mode and its recommendation, for summaries."""
    from . import config as _config

    cfg = _config.resolve()
    return {
        "current": cfg.mode,
        "source": cfg.mode_source,
        "recommended": _config.DEFAULT_MODE,
        "change_with": "sutra mode aggressive|beast|off",
    }


def _print_mode_line(info: dict[str, object] | None = None) -> None:
    info = info or _mode_info()
    print(
        f"sutra: optimization mode: {info['current']} "
        f"(source: {info['source']}; recommended default: {info['recommended']}); "
        f"change with `{info['change_with']}`")


def _mode_payload() -> dict:
    """The resolved mode, its policy and engines, shared by `sutra mode` and `--json`."""
    from . import config as _config
    from . import orchestrator

    cfg = _config.resolve()
    policy = orchestrator.policy_for(cfg)
    return {
        "mode": cfg.mode,
        "source": cfg.mode_source,
        "mode_file": _config.mode_file_path(),
        "policy": policy.as_dict(),
        "engines": [engine.as_dict() for engine in orchestrator.engines()],
    }


def _install_summary(clients: list[str], results: dict[str, int], dry_run: bool,
                     config_path: str | None = None,
                     skipped_clients: set[str] | None = None) -> None:
    """One concise, truthful line after an install attempt."""
    try:
        rows = {row.get("client"): row for row in _rows(config_path)
                if row.get("client") and "error" not in row}
    except Exception:  # a summary must never turn a completed install into a failure
        rows = {}
    labels: list[str] = []
    skipped_clients = skipped_clients or set()
    for client in clients:
        if results.get(client, 1) != 0:
            labels.append(f"{client}=failed")
            continue
        if client in skipped_clients:
            labels.append(f"{client}=skipped")
            continue
        row = rows.get(client)
        if row is None and dry_run and client == "openclaw":
            # OpenClaw needs no host process: a dry run will write the plugin
            # even though no status row exists yet. "skipped" would be false.
            labels.append("openclaw=would configure")
            continue
        if row is None:
            labels.append(f"{client}=skipped")
        elif client == "claude":
            if row.get("hook") is True and row.get("mcp") == "configured":
                labels.append("claude=configured")
            elif row.get("hook") is True:
                labels.append("claude=hook-only")
            else:
                labels.append("claude=not configured")
        elif client == "hermes":
            if row.get("installed") and row.get("enabled") is True:
                labels.append("hermes=active")
            elif row.get("installed"):
                labels.append("hermes=installed, not enabled")
            else:
                labels.append("hermes=not configured")
        elif client in ("opencode", "openchamber"):
            if row.get("plugin") == "installed" and row.get("mcp") == "configured":
                labels.append(f"{client}=configured")
            elif row.get("plugin") == "installed":
                labels.append(f"{client}=configured, MCP skipped")
            else:
                labels.append(f"{client}=not configured")
        elif client == "openclaw":
            if row.get("plugin") == "installed":
                labels.append("openclaw=configured")
            else:
                labels.append("openclaw=not configured")
        elif client == "dsh":
            if row.get("status") == "pass":
                labels.append("dsh=configured")
            elif row.get("files"):
                if row.get("preset") in ("wired", "profile-level"):
                    labels.append("dsh=installed, restart needed")
                else:
                    labels.append("dsh=installed, preset not wired")
            else:
                labels.append("dsh=not configured")
        else:
            if row.get("hook") != "installed":
                labels.append("codex=not configured")
            elif row.get("mcp") != "configured":
                labels.append("codex=hook-only")
            elif row.get("trusted") is not True:
                labels.append("codex=requires /hooks trust")
            else:
                labels.append("codex=active")
    if dry_run:
        labels = [_dry_run_label(label) for label in labels]
    prefix = "sutra: dry-run summary: " if dry_run else "sutra: install summary: "
    print(prefix + " ".join(labels))
    if not dry_run:
        print("sutra: run `sutra doctor` to verify the installed paths")
    try:
        _print_mode_line()
    except Exception:  # a summary must never hide a completed install
        LOGGER.debug("sutra: could not resolve the optimization mode", exc_info=True)


def _rows(config_path: str | None = None) -> list[dict]:
    import shutil

    rows: list[dict] = []
    try:
        from . import claude_code
        if claude_code.binary() or claude_code.settings_path().exists():
            rows.append(claude_code.status())
    except Exception as exc:  # a broken settings file is reported, not raised
        rows.append({"client": "claude", "error": str(exc)})
    from . import opencode
    opencode_path = installer.opencode_config(config_path)
    installed_plugin = opencode.configured(config_path)
    opencode_row = {
        "client": "opencode",
        "binary": shutil.which("opencode"),
        "config": str(opencode_path),
        "mcp": "configured" if installer.opencode_configured(opencode_path) else "not configured",
        "plugin": "installed" if installed_plugin else "not installed",
        "automatic": installed_plugin,
        "home": str(opencode.default_home()),
    }
    rows.append(opencode_row)
    rows.append({
        **opencode_row,
        "client": "openchamber",
        "binary": shutil.which("openchamber"),
        "evidence": getattr(opencode, "openchamber_evidence", lambda: None)(),
    })
    try:
        from . import openclaw
        if shutil.which("openclaw") or openclaw.plugin_path().exists():
            openclaw_path = openclaw.plugin_path()
            rows.append({
                "client": "openclaw",
                "binary": shutil.which("openclaw"),
                "config": str(openclaw_path),
                "plugin": "installed" if openclaw.configured() else "not installed",
                "automatic": openclaw.configured(),
                "home": str(openclaw.default_home()),
            })
    except Exception:  # a broken adapter or missing openclaw is silently skipped
        pass
    try:
        from . import dsh
        if shutil.which("dsh") or dsh.bundle_dir().exists():
            rows.append({"client": "dsh", **dsh.doctor()})
    except Exception as exc:  # a broken bundle is reported, not raised
        rows.append({"client": "dsh", "error": str(exc)})
    try:
        from . import hermes
        if hermes.binary() or hermes.plugin_dir().exists() or hermes.config_path().exists():
            rows.append(hermes.status())
    except Exception as exc:
        rows.append({"client": "hermes", "error": str(exc)})
    try:
        from . import codex
        if codex.binary() or codex.config_path().exists():
            rows.append(codex.status())
    except Exception as exc:
        rows.append({"client": "codex", "error": str(exc)})
    return rows


def _optimization_line() -> str:
    """One quiet line: what SUTRA will do for this profile, without internals."""
    from . import configuration, policy

    cfg = configuration()
    return (f"sutra: optimization={'on' if cfg.enabled else 'off'} "
            f"mode={cfg.mode} policy={policy.mode(cfg)} "
            f"reuse={'on' if cfg.reuse_active else 'off'} "
            f"recovery={'on' if cfg.store_enabled else 'off'} "
            f"max_bytes={cfg.max_bytes}")


def _row_configured(row: dict) -> bool:
    """True when a status row shows a client as configured/active."""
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


@redacts_output
def _status(as_json: bool = False) -> int:
    """Report what SUTRA configured for each host, redacted before it is printed."""
    rows = _rows()
    configured = any(_row_configured(row) for row in rows)
    if as_json:
        import json
        print(json.dumps(rows, indent=2))
        return 0 if configured else 1
    for row in rows:
        if "error" in row:
            print(f"{row['client']}: error: {row['error']}")
            continue
        if row["client"] == "claude":
            hook = "yes" if row.get("hook") is True else "no"
            print(f"claude: binary={'yes' if row.get('binary') else 'no'} "
                  f"hook={hook} mcp={row.get('mcp')} "
                  f"automatic={'yes' if row.get('automatic') else 'no'} "
                  f"settings={row.get('settings')}")
        elif row["client"] == "hermes":
            current = row.get("current")
            print(f"hermes: binary={'yes' if row.get('binary') else 'no'} "
                  f"plugin={'installed' if row.get('installed') else 'not installed'} "
                  f"enabled={'yes' if row.get('enabled') is True else 'no'} "
                  f"copy={'unknown' if current is None else ('current' if current else 'stale')} "
                  f"automatic={'yes' if row.get('automatic') else 'no'} "
                  f"plugin_path={row.get('plugin')}")
        elif row["client"] == "codex":
            hook_trust = row.get("trusted")
            print(f"codex: binary={'yes' if row.get('binary') else 'no'} "
                  f"hook={row.get('hook', 'not installed')} "
                  f"trusted={trust_label(hook_trust)} mcp={row.get('mcp')} "
                  f"automatic={'yes' if row.get('automatic') else 'no'} "
                  f"tier={row.get('tier')} reason={row.get('host_limit')}")
        elif row["client"] == "openclaw":
            print(f"openclaw: binary={'yes' if row.get('binary') else 'no'} "
                  f"plugin={row.get('plugin')} "
                  f"automatic={'yes' if row.get('automatic') else 'no'} "
                  f"config={row.get('config')}")
        elif row["client"] == "dsh":
            print(f"dsh: binary={'yes' if row.get('binary') else 'no'} "
                  f"status={row.get('status')} profile={row.get('profile')} "
                  f"copy={row.get('copy')} "
                  f"attached={'yes' if row.get('attached') else 'no'} "
                  f"preset={row.get('preset')}")
        elif row["client"] in ("opencode", "openchamber"):
            print(f"{row['client']}: binary={'yes' if row.get('binary') else 'no'} "
                  f"plugin={row.get('plugin')} mcp={row.get('mcp')} "
                  f"automatic={'yes' if row.get('automatic') else 'no'} "
                  f"config={row.get('config')}")
        else:
            print(f"{row['client']}: binary={'yes' if row.get('binary') else 'no'} "
                  f"config={row.get('config')}")
    print(_optimization_line())
    configured_count = sum(1 for row in rows if _row_configured(row))
    error_count = sum(1 for row in rows if "error" in row)
    unconfigured = len(rows) - configured_count - error_count
    print_summary(
        configured_count,
        error_count,
        unconfigured,
        integrated_clients=[
            f"{row.get('client', '?')}: {'configured' if _row_configured(row) else 'not configured'}"
            for row in rows
        ],
        next_steps=(["Run `sutra install --all` to configure detected clients"]
                    if not configured else None),
        title="SUTRA STATUS REPORT",
    )
    return 0 if configured else 1


def _detect(as_json: bool = False, clients: list[str] | None = None) -> int:
    from . import discovery

    rows = discovery.detect(clients)
    if as_json:
        emit_json(read_only=True, clients=rows)
    else:
        print(discovery.format_detect(rows))
        installable = [row for row in rows
                       if row.get("client") in installer.CLIENTS
                       and row.get("installed")]
        manual = [row for row in rows
                  if row.get("client") in MANUAL_CLIENTS and row.get("installed")]
        if installable:
            next_steps = ["Run `sutra install --all` to configure detected clients"]
        elif manual:
            next_steps = ["Cursor/Windsurf are MCP-only; add the sutra MCP server "
                          "by hand (docs/guides/automatic-install.md)"]
        else:
            next_steps = ["No supported clients detected"]
        detected = [row for row in rows if row.get("installed")]
        print_summary(
            len(detected),
            0,
            len(rows) - len(detected),
            integrated_clients=[
                f"{row.get('client', '?')}: "
                f"{'detected' if row.get('installed') else 'not detected'}"
                for row in rows
            ],
            next_steps=next_steps,
            title="SUTRA DETECTION REPORT",
        )
    return 0


def _not_installed(client: str) -> dict:
    return {
        "client": client,
        "status": "not-installed",
        "ok": True,
        "automatic": False,
        "probe": "client is not installed",
    }


def _manual_client_report(client: str) -> dict:
    return {
        "client": client,
        "status": "manual",
        "ok": True,
        "automatic": False,
        "tier": "mcp-only",
        "probe": "no SUTRA adapter; add the sutra MCP server by hand",
    }


def _doctor_reports(clients: list[str] | None = None) -> list[dict]:
    """Collect the structured ``sutra doctor`` reports without printing."""
    import shutil

    from . import claude_code, codex, dsh, hermes, opencode, openclaw

    selected = clients or ["claude", "opencode", "openchamber", "hermes",
                           "codex", "openclaw", "dsh"]
    reports: list[dict] = []
    for client in selected:
        try:
            if client in MANUAL_CLIENTS:
                reports.append(_manual_client_report(client))
            elif client == "claude":
                reports.append(claude_code.doctor() if (
                    claude_code.binary() or claude_code.settings_path().exists())
                    else _not_installed(client))
            elif client == "opencode":
                reports.append(opencode.doctor() if (
                    shutil.which("opencode") or opencode.plugin_path().exists())
                    else _not_installed(client))
            elif client == "openchamber":
                evidence = getattr(opencode, "openchamber_evidence", lambda: None)()
                report = opencode.doctor(client="openchamber") if (
                    evidence or opencode.plugin_path().exists()) \
                    else _not_installed(client)
                report["client"] = "openchamber"
                reports.append(report)
            elif client == "hermes":
                reports.append(hermes.doctor() if (
                    hermes.binary() or hermes.plugin_dir().exists()
                    or hermes.config_path().exists()) else _not_installed(client))
            elif client == "codex":
                reports.append(codex.doctor() if (
                    codex.binary() or codex.config_path().exists())
                    else _not_installed(client))
            elif client == "openclaw":
                reports.append(openclaw.doctor(node=shutil.which("node")) if (
                    shutil.which("openclaw") or openclaw.plugin_path().exists())
                    else _not_installed(client))
            elif client == "dsh":
                report = dsh.doctor() if (
                    shutil.which("dsh") or dsh.configured()
                    or dsh.bundle_dir().exists()) \
                    else _not_installed(client)
                report.setdefault("client", "dsh")
                reports.append(report)
        except Exception as exc:  # a broken adapter must not hide the other three
            reports.append({"client": client, "status": "fail", "ok": False,
                            "automatic": False,
                            "error": f"{type(exc).__name__}: {exc}"})
    # Normalize the success signal so every client's report carries a
    # consistent `ok`: dsh reports status="pass" with no ok key, while the
    # other adapters (and _not_installed/_manual_client_report) always set
    # ok explicitly.
    for report in reports:
        if isinstance(report, dict) and "ok" not in report:
            report["ok"] = not report.get("error") \
                and report.get("status") in ("ok", "pass")
    return reports


@redacts_output
def _doctor(as_json: bool = False, clients: list[str] | None = None,
            out_reports: list | None = None) -> int:
    """Probe each host and report, redacted before anything reaches the terminal."""
    from . import claude_code, codex, dsh, hermes, opencode, openclaw
    reports = _doctor_reports(clients)
    if out_reports is not None:
        out_reports.extend(reports)
    failed_count = sum(
        1 for report in reports
        if report.get("error")
        or report.get("status") == "fail"
        or (report.get("ok") is False
            and report.get("status") not in ("not-installed", "limited"))
    )
    failed = failed_count > 0
    if as_json:
        import json
        print(json.dumps(reports, indent=2))
        return 1 if failed else 0
    for report in reports:
        client = report.get("client")
        if report.get("status") == "not-installed":
            print(f"{client}: not installed")
            continue
        if report.get("status") == "manual":
            print(f"{client}: MCP-only (no SUTRA adapter); add the sutra MCP "
                  "server by hand (docs/guides/automatic-install.md)")
            continue
        if report.get("error"):
            print(f"{client}: error: {report['error']}")
            continue
        if client == "claude":
            formatter = claude_code.format_doctor
        elif client in ("opencode", "openchamber"):
            formatter = opencode.format_doctor
        elif client == "hermes":
            formatter = hermes.format_doctor
        elif client == "openclaw":
            formatter = openclaw.format_doctor
        elif client == "dsh":
            formatter = dsh.format_doctor
        else:
            formatter = codex.format_doctor
        print(formatter(report))
    installed_count = sum(
        1 for report in reports
        if report.get("status") not in ("not-installed", "manual")
    )
    not_installed_count = sum(
        1 for report in reports if report.get("status") == "not-installed"
    )
    if failed:
        next_steps = ["Run `sutra install --all` to configure missing clients"]
    elif installed_count == 0 and any(
            report.get("status") == "manual" for report in reports):
        next_steps = ["Cursor/Windsurf are MCP-only; add the sutra MCP server "
                      "by hand (docs/guides/automatic-install.md)"]
    elif installed_count == 0:
        next_steps = ["No automatic integration is installed; run "
                      "`sutra install --all` or add the sutra MCP server by hand"]
    elif any(report.get("status") == "manual" for report in reports):
        next_steps = ["Cursor/Windsurf are MCP-only; add the sutra MCP server "
                      "by hand (docs/guides/automatic-install.md)"]
    else:
        next_steps = ["All probed clients are healthy"]
    print_summary(
        len(reports) - failed_count - not_installed_count,
        failed_count,
        not_installed_count,
        integrated_clients=[
            f"{report.get('client', '?')}: {report.get('status', '?')}"
            for report in reports
        ],
        next_steps=next_steps,
        title="SUTRA DOCTOR REPORT",
    )
    return 1 if failed else 0


def _setup(argv: list[str]) -> int:
    """Guided install: detect supported hosts, install each adapter, verify.

    A thin composition of `installer.detect_clients()`, the installer's apply
    path (`_install_one`) and `_doctor`. No discovery or install logic is
    duplicated here.
    """
    from . import config as _config

    parser = argparse.ArgumentParser(
        prog="sutra setup",
        description="Detect supported agent hosts, install the SUTRA adapter "
                    "for each selected client, verify with `sutra doctor`, and "
                    "optionally persist the optimization mode.")
    parser.add_argument("--client", action="append",
                        choices=list(installer.CLIENTS) + list(MANUAL_CLIENTS),
                        help="limit setup to this client (repeatable)")
    parser.add_argument("--all", action="store_true",
                        help="every supported client, present or not")
    parser.add_argument("--yes", action="store_true",
                        help="skip the confirmation prompt and proceed")
    parser.add_argument("--config", default=None,
                        help="override the OpenCode config path")
    parser.add_argument("--mode", choices=list(_config.MODES), default=None,
                        help="optimization mode to persist after a successful "
                             "setup (default: leave the mode file unchanged)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would change; write nothing")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable output")
    args = parser.parse_args(argv)

    json_mode = args.json or _json_env()

    if args.client:
        selected = list(dict.fromkeys(args.client))
        required = True
    elif args.all:
        selected = list(installer.CLIENTS)
        required = False
    elif args.config:
        # Backward-compatible: --config has always meant OpenCode.
        selected = ["opencode"]
        required = False
    else:
        selected = installer.detect_clients()
        required = False

    if not selected:
        message = ("no supported client detected; name one with --client "
                   "(hermes, claude, opencode, openchamber, openclaw, codex, dsh); "
                   "cursor and windsurf are MCP-only and configured by hand")
        if json_mode:
            emit_json(status="fail", message=message,
                      error={"category": "no-clients", "message": message})
            return 1
        print_error(message)
        return 1

    # Confirm interactively only when the user did not pick the clients
    # themselves: `--config` only names the OpenCode path, it is not a
    # self-selection, so a TTY user still gets asked before installing.
    # Piped or CI runs (stdin is not a TTY) must never hang.
    if (not args.client and not args.all and not args.yes
            and sys.stdin.isatty()):
        joined = ", ".join(selected)
        try:
            answer = input(f"sutra setup: detected {joined}. Set them up now? [Y/n] ")
        except EOFError:
            answer = "n"
        if answer.strip().lower() in ("n", "no"):
            print_error("setup cancelled; nothing was changed")
            return 1

    results: dict[str, int] = {}
    skipped_clients: set[str] = set()
    install_output = io.StringIO()
    for client in selected:
        # Reuse the installer's apply path verbatim: the same code `install`
        # calls, including its dry-run (no writes) and manual-client handling.
        namespace = types.SimpleNamespace(
            client=client, config=args.config,
            dry_run=args.dry_run, json=args.json, all=args.all)
        try:
            if json_mode:
                # Keep stdout machine-readable: the adapters print their own
                # progress; discard it and let this command emit one object.
                with contextlib.redirect_stdout(install_output):
                    code = _install_one(client, namespace, required=required)
            else:
                code = _install_one(client, namespace, required=required)
        except Exception as exc:  # one broken adapter must not block the others
            friendly = (f"{client} setup failed: "
                        f"{type(exc).__name__}: {exc}\n"
                        f"💡 Run `sutra doctor --client {client}` to diagnose.")
            print_error(friendly)
            code = 1
        results[client] = code
        skipped_clients.update(getattr(namespace, "_skipped_clients", []) or [])

    doctor_output = io.StringIO()
    try:
        if args.dry_run and not json_mode:
            # Nothing was installed, so a doctor run against the old state is
            # not a verification; the preview lines above are the report.
            reports = []
            doctor_code = 0
        elif json_mode:
            with contextlib.redirect_stdout(doctor_output):
                doctor_code = _doctor(as_json=True, clients=selected)
            try:
                reports = json.loads(doctor_output.getvalue() or "[]")
            except (json.JSONDecodeError, ValueError):
                reports = [{"client": "setup", "status": "fail", "ok": False,
                            "error": "doctor output could not be parsed"}]
        else:
            reports = []
            doctor_code = _doctor(as_json=False, clients=selected,
                                  out_reports=reports)
    except Exception as exc:  # doctor must not crash setup
        doctor_code = 1
        reports = [{"client": "setup", "status": "fail", "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"}]

    entries: list[dict] = []
    for client in selected:
        code = results[client]
        report = next((r for r in reports
                       if isinstance(r, dict) and r.get("client") == client), None)
        # Normalize ok from status (dsh and other adapters report status
        # "ok"/"pass" with no ok key) before the positive assertion.
        # A contradictory report (error set) is never trusted as healthy.
        if isinstance(report, dict) and "ok" not in report:
            report["ok"] = not report.get("error") \
                and report.get("status") in ("ok", "pass")
        # Positive assertion: only a verified, healthy doctor report counts
        # as installed. Anything absent, unknown, fail, partial, limited,
        # manual or not-installed is not installed.
        installed = bool(report) and code == 0 \
            and report.get("ok") is True \
            and report.get("status") in ("ok", "pass")
        entries.append({
            "client": client,
            "installed": installed,
            "install_code": code,
            "doctor": report,
        })

    all_installed = all(entry["installed"] for entry in entries)
    failed = any(entry["install_code"] != 0 for entry in entries) \
        or doctor_code != 0
    if args.dry_run:
        status = "partial"
        message = "dry run: nothing was written"
    elif failed:
        status = "fail"
        message = "setup failed for one or more clients"
    elif all_installed:
        status = "ok"
        message = "setup complete"
    else:
        status = "partial"
        message = "some selected clients were not installed"

    try:
        mode_state = _mode_info()
    except Exception as exc:  # setup reporting never crashes on config
        mode_state = {
            "current": "unknown", "source": "unknown",
            "recommended": _config.DEFAULT_MODE,
            "change_with": "sutra mode aggressive|beast|off",
            "error": f"{type(exc).__name__}: {exc}",
        }
    mode_state.update({
        "selected": args.mode,
        "mode_file": _config.mode_file_path(),
        "written": None,
    })
    mode_error = ""
    if args.mode and not args.dry_run:
        if status == "ok":
            try:
                mode_state["written"] = _config.write_mode(args.mode)
                mode_state["current"] = args.mode
                mode_state["source"] = "file"
            except (OSError, ValueError) as exc:
                mode_error = str(exc)
                status = "fail"
                message = f"setup completed, but the mode could not be written: {exc}"
        else:
            mode_state["note"] = "mode not written because setup did not complete"
    if mode_error:
        mode_state["error"] = mode_error

    if json_mode:
        emit_json(
            command="setup",
            dry_run=args.dry_run,
            status=status,
            message=message,
            clients=selected,
            results=entries,
            mode=mode_state,
            failed=sum(1 for entry in entries if not entry["installed"]),
            ok=sum(1 for entry in entries if entry["installed"]),
            next_steps=(["Run `sutra doctor` to verify the installation"]
                        if status == "ok" else
                        ["Install the missing hosts, then re-run `sutra setup`",
                         "Run `sutra doctor --client <name>` to diagnose"]),
        )
        # --dry-run is a read-only preview: nothing was asked to succeed or
        # fail, so an honest preview exits 0. Scripts should read the
        # machine-readable status/failed/ok fields instead of the exit code.
        # Without --dry-run, only a fully verified setup is exit 0.
        if args.dry_run:
            return 0
        return 0 if status == "ok" else 1

    labels = []
    for entry in entries:
        client = entry["client"]
        if entry["install_code"] != 0:
            labels.append(f"{client}=failed")
        elif args.dry_run and not json_mode:
            labels.append(f"{client}=skipped" if client in skipped_clients
                          else f"{client}=would configure")
        elif entry["installed"]:
            labels.append(f"{client}=configured")
        else:
            labels.append(f"{client}=skipped")
    if args.dry_run and not json_mode:
        print_panel(
            "SUTRA SETUP DRY RUN",
            ["sutra: setup summary: " + " ".join(labels),
             "sutra: dry run: nothing was written"])
    else:
        print("sutra: setup summary: " + " ".join(labels))
    if not args.dry_run:
        print("sutra: run `sutra doctor` to verify the installed paths")
    _print_mode_line(mode_state)
    if args.mode:
        if mode_state["written"]:
            print(f"sutra: mode {args.mode} written to {mode_state['written']}")
        elif args.dry_run:
            print(f"sutra: dry run: would write mode {args.mode} to "
                  f"{mode_state['mode_file']}")
        elif mode_error:
            print_error(f"sutra: could not write mode {args.mode}: {mode_error}")
        else:
            print(f"sutra: mode {args.mode} not written because setup did not "
                  "complete")
    # --dry-run is a read-only preview: exit 0. Without --dry-run, only a
    # fully verified setup is exit 0; partial results are non-zero so scripts
    # can tell setup did not complete.
    if args.dry_run:
        return 0
    return 0 if status == "ok" else 1


def _map(argv: list[str]) -> int:
    from . import repomap

    parser = argparse.ArgumentParser(
        prog="sutra map",
        description=("Print a character-budgeted map of the repository's "
                     "top-level definitions, so reuse is cheaper than a "
                     "search. Read-only and deterministic."))
    parser.add_argument("--root", default=".", help="repository root")
    parser.add_argument("--budget", type=int, default=repomap.DEFAULT_BUDGET,
                        help="maximum characters in the map")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable output")
    args = parser.parse_args(argv)
    try:
        lines = repomap.build_lines(args.root, budget=args.budget)
    except (OSError, ValueError) as exc:
        print_error(f"sutra map: {exc}")
        return 2
    if args.json:
        print(json.dumps({"root": str(args.root), "budget": args.budget,
                          "lines": lines}, indent=2, sort_keys=True))
    else:
        for line in lines:
            print(line)
    return 0


def _context(argv: list[str]) -> int:
    from . import context as context_module

    parser = argparse.ArgumentParser(
        prog="sutra context",
        description=("Select context items under a token or byte budget with "
                     "dependency preservation, mandatory items and optional "
                     "near-duplicate removal. Reads JSON from --file or stdin; "
                     "writes nothing."))
    parser.add_argument("--file", default=None,
                        help="JSON items, or an object with items and budget "
                             "('-' reads stdin, the default)")
    parser.add_argument("--budget", type=int, default=None,
                        help="total budget; required unless the JSON has one")
    parser.add_argument("--unit", choices=("tokens", "bytes"), default="tokens")
    parser.add_argument("--near-duplicates", action="store_true",
                        help="report and drop near-duplicates nothing else needs")
    parser.add_argument("--near-distance", type=int,
                        default=context_module.DEFAULT_NEAR_DISTANCE,
                        help="SimHash distance treated as near-duplicate")
    parser.add_argument("--weights", default=None,
                        help="five floats: relevance,importance,dependency,"
                             "usefulness,recency")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable output")
    args = parser.parse_args(argv)

    try:
        if args.file and args.file != "-":
            with open(args.file, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        else:
            payload = json.load(sys.stdin)
        budget = args.budget
        if isinstance(payload, dict):
            raw_items = payload.get("items", [])
            if budget is None:
                budget = payload.get("budget")
        else:
            raw_items = payload
        if budget is None:
            raise ValueError("no budget given (--budget or JSON budget)")
        if not isinstance(raw_items, list):
            raise ValueError("items must be a JSON list")
        items = [context_module.Item.from_dict(entry) for entry in raw_items]
        weights = None
        if args.weights:
            parts = [part.strip() for part in args.weights.split(",")]
            if len(parts) != 5:
                raise ValueError("--weights needs five comma-separated numbers")
            weights = context_module.Weights(
                relevance=float(parts[0]), importance=float(parts[1]),
                dependency=float(parts[2]), usefulness=float(parts[3]),
                recency=float(parts[4]))
        result = context_module.select(
            items, budget, unit=args.unit, weights=weights,
            near_duplicates=args.near_duplicates,
            near_distance=args.near_distance)
    except (OSError, ValueError, TypeError, context_module.CycleError) as exc:
        print_error(f"sutra context: {exc}")
        return 2

    if args.json:
        print(json.dumps(result.as_dict(), indent=2, sort_keys=True))
        return 0
    print(f"selected {len(result.selected)} of {len(result.selected) + len(result.dropped)} "
          f"items, {result.total_cost}/{result.budget} {result.unit}, "
          f"value {result.value:.6f}")
    print(f"algorithm: {result.algorithm}")
    if result.estimated:
        print("token costs: estimated from bytes (items without token_cost)")
    if not result.feasible:
        print_error(f"budget conflict: {result.conflict}")
    for item_id in result.selected:
        print(f"  keep  {item_id}")
    for item_id, reason in result.dropped:
        print(f"  drop  {item_id}: {reason}")
    for dropped, kept in result.duplicates:
        print(f"  near-duplicate {dropped} ~ {kept}")
    return 0 if result.feasible else 1


def _redundancy(argv: list[str]) -> int:
    from . import redundancy

    parser = argparse.ArgumentParser(
        prog="sutra redundancy",
        description=("Classify whether repeated tool work may be reused "
                     "(SAFE_TO_REUSE), needs revalidation, or must execute. "
                     "Verification commands always must execute. Reads and "
                     "writes a JSON ledger; runs nothing."))
    parser.add_argument("action", choices=("check", "record", "forget"))
    parser.add_argument("--key", default=None,
                        help="call key from redundancy.call_fingerprint")
    parser.add_argument("--tool", default="",
                        help="tool name; with --arguments, computes the key")
    parser.add_argument("--arguments", default="",
                        help="canonical call arguments; with --tool, computes the key")
    parser.add_argument("--dependency", action="append", default=[],
                        metavar="PATH",
                        help="file the result depends on (repeatable)")
    parser.add_argument("--root", default=".",
                        help="directory dependency paths are relative to")
    parser.add_argument("--command", default="",
                        help="the command, so verification shapes are refused")
    parser.add_argument("--result", default="",
                        help="fingerprint of the recorded result")
    parser.add_argument("--ttl", type=int, default=None,
                        help="seconds until the record expires (default 3600)")
    parser.add_argument("--file", default=None,
                        help="ledger path (default SUTRA_REDUNDANCY_FILE or "
                             "~/.sutra/redundancy.json)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    key = args.key or (redundancy.call_fingerprint(args.tool, args.arguments)
                       if args.tool else "")
    if not key:
        print_error("sutra redundancy: pass --key or --tool with --arguments")
        return 2
    ledger = (redundancy.Ledger(args.file, ttl_seconds=args.ttl)
              if args.file else redundancy.Ledger.from_env())
    if args.action == "record":
        current = redundancy.snapshot(args.dependency, root=args.root)
        ledger.record(key, dependencies=current,
                      result_fingerprint=args.result,
                      ttl_seconds=args.ttl)
        if args.json:
            print(json.dumps({"key": key, "recorded": True,
                              "dependencies": current.as_dict()},
                             indent=2, sort_keys=True))
        else:
            print(f"recorded {key[:12]}… with "
                  f"{len(current.files)} dependency file(s)")
        return 0
    if args.action == "forget":
        removed = ledger.forget(key)
        if args.json:
            print(json.dumps({"key": key, "removed": removed},
                             indent=2, sort_keys=True))
        else:
            print("forgotten" if removed else "no such record")
        return 0
    current = redundancy.snapshot(args.dependency, root=args.root)
    decision = ledger.classify(key, dependencies=current,
                               command=args.command)
    if args.json:
        print(json.dumps(decision.as_dict(), indent=2, sort_keys=True))
    else:
        print(f"{decision.classification}: {decision.reason}")
        if decision.changed:
            print("changed: " + ", ".join(decision.changed))
    return 0 if decision.reusable else 1


def _cache(argv: list[str]) -> int:
    from . import cache

    parser = argparse.ArgumentParser(
        prog="sutra cache",
        description=("Report which of the five cache layers this project "
                     "actually owns, and optionally evaluate the break-even "
                     "arithmetic for one layer. Runs nothing and calls no "
                     "provider."))
    parser.add_argument("--write-cost", type=float, default=None,
        help="cost to write one cache entry, in your billing unit")
    parser.add_argument("--read-cost", type=float, default=None,
        help="cost to serve one hit")
    parser.add_argument("--miss-cost", type=float, default=None,
        help="cost of the call the cache replaces")
    parser.add_argument("--reuses", type=int, default=None,
        help="reuses to evaluate")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    payload = cache.report()
    costs = (args.write_cost, args.read_cost, args.miss_cost, args.reuses)
    if any(value is not None for value in costs):
        if any(value is None for value in costs):
            print_error("sutra cache: pass all of --write-cost, --read-cost, "
                        "--miss-cost and --reuses, or none")
            return 2
        try:
            payload["economics"] = cache.parse_costs(
                args.write_cost, args.read_cost, args.miss_cost, args.reuses)
        except (TypeError, ValueError) as exc:
            print_error(f"sutra cache: {exc}")
            return 2
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    for entry in payload["layers"]:
        print(f"{entry['layer']:<20} {entry['status']}")
        print(f"  stores: {entry['stores']}")
        print(f"  note:   {entry['note']}")
    economics = payload.get("economics")
    if economics:
        print("")
        print("economics: " + economics["formula"])
        print(f"  saving per reuse: {economics['saving_per_reuse']}")
        break_even = economics["break_even_reuses"]
        print("  break-even reuses: "
              + ("never (a hit costs at least a miss)" if break_even is None
                 else f"{break_even}"))
        print(f"  net at {economics['reuses']} reuses: {economics['net']} "
              f"(worth it: {economics['worth_it']})")
    return 0


def _stats(argv: list[str]) -> int:
    """Aggregate the durable savings log; process counters are not readable here."""
    import json as _json

    from . import config as _config
    from . import metrics as _metrics

    parser = argparse.ArgumentParser(
        prog="sutra stats",
        description=("Aggregate the durable savings log: how many tool results were "
                     "rewritten, how many bytes were saved, and by which rule and "
                     "tool. Counters that live in a host process (restores, "
                     "request-stage rewrites, observed provider usage) are not "
                     "visible to this command."))
    parser.add_argument("--file", default=None,
                        help="savings log to read (default: the configured stats path)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    path = (os.path.abspath(os.path.expanduser(args.file)) if args.file
            else _config.resolve().stats_path)
    try:
        report = _metrics.read_savings_log(path)
    except OSError as exc:
        print_error(f"sutra stats: cannot read {path}: {exc}")
        return 1
    request_report = _metrics.read_request_log(path)
    if args.json:
        report["request_stage"] = request_report
        print(_json.dumps(report, indent=2, sort_keys=True))
        return 0
    if report["records"]:
        print(f"sutra stats: {path}")
    else:
        print(f"sutra stats: no tool-result rewrites in {path}")
        if report["unreadable"]:
            print(f"unreadable lines: {report['unreadable']}")
        print("The log is written when a tool result is rewritten; an untouched "
              "installation legitimately has no records yet.")
    if report["records"]:
        if len(report["files"]) > 1:
            print(f"including the rotated log {report['files'][0]}")
        print(f"  rewrites: {report['records']}")
        print(f"  bytes: {report['original_bytes']:,} before "
              f"→ {report['compressed_bytes']:,} after "
              f"({report['saved_bytes']:,} saved, {report['saved_pct']}%)")
        if report["duration_ms_samples"]:
            print(f"  latency: p50 {report['duration_ms_p50']:g} ms, "
                  f"p95 {report['duration_ms_p95']:g} ms per rewrite")
        if report["partial"] or report["fail_open"] or report["unreadable"]:
            print(f"  partial: {report['partial']}  fail open: {report['fail_open']}  "
                  f"unreadable lines: {report['unreadable']}")
        if report["first_at"]:
            print(f"  from {report['first_at']} to {report['last_at']}")
        for title, key in (("rule", "by_rule"), ("tool", "by_tool"),
                           ("host", "by_host")):
            rows = sorted(report[key].items(),
                          key=lambda item: (-item[1]["saved_bytes"], item[0]))
            if not rows:
                continue
            print(f"  by {title}:")
            for name, row in rows[:8]:
                label = ("unattributed (older records)" if name == "unknown"
                         else name)
                print(f"    {label}: {row['records']} rewrite(s), "
                      f"{row['saved_bytes']:,} bytes saved")
    if request_report["records"]:
        print(f"request stage: {request_report['records']} rewrite(s), "
              f"{request_report['saved']:,} bytes removed "
              f"({request_report['saved_pct']}%)")
        rows = sorted(request_report["by_mode"].items(),
                      key=lambda item: (-item[1]["saved"], item[0]))
        for name, row in rows[:8]:
            print(f"  by mode {name}: {row['records']} rewrite(s), "
                  f"{row['saved']:,} bytes removed")
    else:
        print(f"request stage: no rewrite recorded in "
              f"{request_report['path']}")
    print("Counters for restores and observed provider usage live in the host "
          "process (`sutra.metrics_snapshot()`); this log holds rewritten tool "
          "results and the request-stage rewrites beside it.")
    return 0


def _optimize_request_report(request: dict, decision) -> dict:
    """The JSON report ``sutra optimize-request`` prints for one decision."""
    changed = bool(getattr(decision, "changed", False))
    output = (getattr(decision, "request", None)
              if changed and isinstance(getattr(decision, "request", None), dict)
              else request)
    saved_bytes = getattr(decision, "saved_bytes", 0) or 0
    saved_tokens = getattr(decision, "saved_tokens", None)
    if saved_tokens is None:
        tokens_before = getattr(decision, "tokens_before", 0) or 0
        tokens_after = getattr(decision, "tokens_after", 0) or 0
        saved_tokens = max(0, tokens_before - tokens_after)
    weighted_before = getattr(decision, "weighted_before", None)
    weighted_after = getattr(decision, "weighted_after", None)
    output_benefit = getattr(decision, "output_benefit", 0.0) or 0.0
    cache_penalty = getattr(decision, "cache_penalty", 0.0) or 0.0
    net_weighted_saving = None
    if (isinstance(weighted_before, (int, float))
            and isinstance(weighted_after, (int, float))):
        net_weighted_saving = (weighted_before - weighted_after
                               + output_benefit - cache_penalty)
    return {
        "request": output,
        "changed": changed,
        "saved_bytes": saved_bytes,
        "saved_tokens": saved_tokens,
        "weighted_before": weighted_before,
        "weighted_after": weighted_after,
        "output_benefit": output_benefit,
        "cache_penalty": cache_penalty,
        "net_weighted_saving": net_weighted_saving,
        "tokenizer": getattr(decision, "tokenizer", "") or "",
        "weights": getattr(decision, "weights", {}) or {},
        "baseline_sha256": getattr(decision, "baseline_sha256", "") or "",
        "restores": getattr(decision, "restores", 0) or 0,
        "retries": getattr(decision, "retries", 0) or 0,
        "layers": getattr(decision, "layers", []) or [],
        "reason": getattr(decision, "reason", ""),
    }


def _policy_command(argv: list[str]) -> int:
    """Show the resolved agent policy, variant and host carrier state."""
    from . import config as _config
    from . import policy as policy_module

    parser = argparse.ArgumentParser(
        prog="sutra policy",
        description="Show the resolved cost policy, variant and host carrier "
                    "state.")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--text", action="store_true",
                        help="print only the resolved policy text")
    args = parser.parse_args(argv)
    try:
        cfg = _config.resolve()
        info = policy_module.describe(cfg)
        info["text"] = policy_module.section(cfg)
        info["inject"] = policy_module.carrier_text(cfg)
    except Exception as exc:  # noqa: BLE001 - report, never trace
        message = f"sutra policy: cannot resolve the policy: {exc}"
        if args.json:
            print(json.dumps({"error": message}, indent=2, sort_keys=True))
        else:
            print_error(message)
        return 1
    if args.json:
        print(json.dumps(info, indent=2, sort_keys=True))
        return 0
    if args.text:
        print(info["text"])
        return 0
    print(f"policy: mode={info['mode']} variant={info['variant']} "
          f"section={info['section']} chars={info['chars']} "
          f"carrier={'on' if info['uniform'] else 'off'}")
    return 0


def _optimize_request(argv: list[str]) -> int:
    """Optimize one full provider request passed as JSON on stdin.

    This is the operator entry point to the request-wide controller: the same
    layers, retainer/store rules and savings floor the host request stages use,
    with a JSON report on stdout carrying bytes, weighted cost and per-layer
    results. Errors never damage the request; an unreadable document is an
    error, while a processing failure returns the original object unchanged.
    """
    from . import config as _config
    from . import metrics as _metrics
    from . import prompt as _prompt

    parser = argparse.ArgumentParser(
        prog="sutra optimize-request",
        description="Optimize a full provider request object from JSON on stdin.",
    )
    parser.add_argument(
        "--session",
        default="",
        help="Session id recorded with the stored copies (falls back to the payload).",
    )
    parser.add_argument("--expected-output-tokens", type=int, default=0,
                        help="Expected output tokens for benefit estimates.")
    parser.add_argument("--output-saving-fraction", type=float, default=0.0,
                        help="Expected share of output saved by policy guidance.")
    parser.add_argument("--cached-prefix-tokens", type=int, default=0,
                        help="Observed or projected cached-prefix token count.")
    parser.add_argument("--inject-policy", action="store_true",
                        help="Allow conditional cost-policy guidance when it pays off.")
    args = parser.parse_args(argv)
    try:
        request = json.load(sys.stdin)
    except (OSError, ValueError) as exc:
        print_error(
            f"sutra optimize-request: cannot read the request: {type(exc).__name__}")
        return 1
    if not isinstance(request, dict):
        print_error("sutra optimize-request: expected a request object on stdin")
        return 1
    try:
        cfg = _config.resolve()
        from . import hybrid as hybrid_module
        from . import policy as policy_module

        if (not cfg.enabled or cfg.mode == "off"
                or (not cfg.prompt_enabled
                    and not policy_module.uniform_enabled(cfg))):
            print(json.dumps(_optimize_request_report(
                request,
                types.SimpleNamespace(
                    changed=False, request=None, bytes_before=0, bytes_after=0,
                    tokens_before=0, tokens_after=0, weighted_before=None,
                    weighted_after=None, layers=[],
                    reason="the request stage is disabled"))))
            return 0

        session_id = str(args.session or request.get("session_id") or "")
        retain = (_prompt.host_retainer(session_id=session_id)
                  if cfg.prompt_store_host else None)
        injected = policy_module.inject_request(request, cfg)
        effective = injected if injected is not None else request
        decision = hybrid_module.optimize_request(
            effective,
            cfg=cfg,
            retain=retain,
            cached_prefix_tokens=args.cached_prefix_tokens,
            expected_output_tokens=args.expected_output_tokens,
            output_saving_fraction=args.output_saving_fraction,
            inject_policy=args.inject_policy,
        )
        if injected is not None and not decision.changed:
            decision = types.SimpleNamespace(
                changed=True, request=injected, reason="appended policy guidance",
                saved_bytes=0, saved_tokens=0, tokens_before=0, tokens_after=0,
                weighted_before=None, weighted_after=None, output_benefit=0.0,
                cache_penalty=0.0, tokenizer="", weights={}, baseline_sha256="",
                restores=0, retries=0, layers=[])
        _metrics.record_request_rewrite(
            decision, mode=cfg.mode, session_id=session_id, config=cfg)
        print(json.dumps(_optimize_request_report(effective, decision)))
        return 0
    except Exception as exc:  # a controller failure must never cost the request
        print(json.dumps(_optimize_request_report(
            request,
            types.SimpleNamespace(
                changed=False, request=None, bytes_before=0, bytes_after=0,
                tokens_before=0, tokens_after=0, weighted_before=None,
                weighted_after=None, layers=[],
                reason=f"request optimization failed open: {type(exc).__name__}"))))
        return 0


def _shorten_spoken_results(
    texts: list,
    spoken_texts: list,
    messages,
    *,
    cfg,
    retain,
    session_id: str,
    metrics_module,
) -> dict:
    """Optimize OpenCode's per-string protocol with writable spoken texts."""
    from . import hybrid as hybrid_module

    if not isinstance(messages, list) or not messages:
        return {"texts": list(texts), "spoken_texts": list(spoken_texts),
                "changed": 0}
    synthetic: list[dict] = []
    groups: list[int] = []
    for message_index, message in enumerate(messages):
        if not isinstance(message, dict):
            return {"texts": list(texts), "spoken_texts": list(spoken_texts),
                    "changed": 0}
        role = message.get("role")
        if not isinstance(role, str) or not role:
            role = "assistant"
        spoken_role = "user" if role == "user" else (
            "system" if role in ("system", "developer") else "assistant")
        items = message.get("items")
        if not isinstance(items, list):
            items = []
            text = message.get("text")
            if isinstance(text, str) and text:
                items.append({"type": "text", "text": text})
            results = message.get("results")
            if isinstance(results, list):
                items.extend({"type": "result", "index": index}
                             for index in results)
        for entry in items:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == "result":
                index = entry.get("index")
                if (not isinstance(index, int) or isinstance(index, bool)
                        or index < 0 or index >= len(texts)):
                    continue
                value = texts[index]
                if not isinstance(value, str):
                    continue
                synthetic.append({
                    "role": "tool",
                    "content": value,
                    "_group": message_index,
                    "_ref": index,
                })
                groups.append(message_index)
                continue
            index = entry.get("index")
            text = None
            spoken_ref = None
            if (isinstance(index, int) and not isinstance(index, bool)
                    and 0 <= index < len(spoken_texts)
                    and isinstance(spoken_texts[index], str)):
                text = spoken_texts[index]
                spoken_ref = index
            else:
                candidate = entry.get("text")
                if isinstance(candidate, str):
                    text = candidate
            if not isinstance(text, str) or not text:
                continue
            item = {
                "role": spoken_role,
                "content": text,
                "_group": message_index,
            }
            if spoken_ref is not None:
                item["_spoken_ref"] = spoken_ref
            synthetic.append(item)
            groups.append(message_index)
    decision = hybrid_module.optimize_request(
        {"messages": synthetic},
        cfg=cfg,
        retain=retain,
        min_saving_percent=cfg.prompt_min_saving_percent,
        _message_groups=groups,
        _message_count=len(messages),
    )
    metrics_module.record_request_rewrite(
        decision, mode=cfg.mode, session_id=session_id, config=cfg)
    rewritten_texts = list(texts)
    rewritten_spoken = list(spoken_texts)
    if decision.changed and isinstance(decision.request, dict):
        for item in decision.request.get("messages", []):
            if not isinstance(item, dict):
                continue
            value = item.get("content")
            if not isinstance(value, str):
                continue
            ref = item.get("_ref")
            if (isinstance(ref, int) and not isinstance(ref, bool)
                    and 0 <= ref < len(rewritten_texts)):
                rewritten_texts[ref] = value
            spoken_ref = item.get("_spoken_ref")
            if (isinstance(spoken_ref, int) and not isinstance(spoken_ref, bool)
                    and 0 <= spoken_ref < len(rewritten_spoken)):
                rewritten_spoken[spoken_ref] = value
    changed = sum(
        1 for before, after in zip(texts, rewritten_texts)
        if isinstance(before, str) and after != before)
    changed += sum(
        1 for before, after in zip(spoken_texts, rewritten_spoken)
        if isinstance(before, str) and after != before)
    return {
        "texts": rewritten_texts,
        "spoken_texts": rewritten_spoken,
        "changed": changed,
    }


def _shorten_results(argv: list[str]) -> int:
    """Shorten tool outputs handed over with message context, JSON in and JSON out.

    OpenCode's ``chat.messages.transform`` hook lets a plugin rewrite the
    results already inside the assembled conversation, but it hands them over
    as separate bodies rather than as one request. The plugin sends each
    message's role, spoken text and result indexes alongside the texts, and this
    command applies the same policy as ``prompt.prepare``: keep-last, byte and
    savings floors, citation/dependency protection, duplicate collapse and
    bounded retention. An entry changes only when the store keeps a copy first,
    and an entry the store refuses comes back unchanged.
    """
    from . import config as _config
    from . import metrics as _metrics
    from . import prompt as _prompt

    parser = argparse.ArgumentParser(
        prog="sutra shorten-results",
        description="Rewrite tool outputs handed over one by one (JSON on stdin).",
    )
    parser.add_argument(
        "--session",
        default="",
        help="Session id recorded with the stored copies (falls back to the payload).",
    )
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError) as exc:
        print_error(f"sutra shorten-results: cannot read the request: {type(exc).__name__}")
        return 1
    if not isinstance(payload, dict) or not isinstance(payload.get("texts"), list):
        print_error("sutra shorten-results: expected {\"texts\": [...]} on stdin")
        return 1
    texts = payload["texts"]
    spoken_texts = payload.get("spoken_texts")
    cfg = _config.resolve()
    if not cfg.enabled or not cfg.prompt_enabled or cfg.mode == "off":
        if isinstance(spoken_texts, list):
            print(json.dumps({"texts": texts, "spoken_texts": spoken_texts,
                              "changed": 0}))
        else:
            print(json.dumps({"texts": texts, "changed": 0}))
        return 0
    session_id = str(args.session or payload.get("session_id") or "")
    retain = (_prompt.host_retainer(session_id=session_id)
              if cfg.prompt_store_host else None)
    if isinstance(spoken_texts, list):
        report = _shorten_spoken_results(
            texts, spoken_texts, payload.get("messages"),
            cfg=cfg, retain=retain, session_id=session_id,
            metrics_module=_metrics)
        print(json.dumps(report))
        return 0
    preview = bool(cfg.prompt_preview)
    messages = payload.get("messages")
    rewritten, decision = _prompt.prepare_structured(
        texts,
        messages,
        keep_last=cfg.prompt_keep_last,
        min_message_bytes=cfg.prompt_min_message_bytes,
        min_request_bytes=cfg.prompt_min_request_bytes,
        max_messages=cfg.prompt_max_messages,
        head_bytes=cfg.prompt_preview_head if preview else 0,
        tail_bytes=cfg.prompt_preview_tail if preview else 0,
        min_saving_percent=cfg.prompt_min_saving_percent,
        retain=retain,
    )
    _metrics.record_request_rewrite(
        decision, mode=cfg.mode, session_id=session_id, config=cfg)
    changed = 0
    if decision.changed:
        changed = sum(
            1 for before, after in zip(texts, rewritten)
            if isinstance(before, str) and after != before)
    print(json.dumps({"texts": rewritten, "changed": changed}))
    return 0


def _pre_execute(argv: list[str]) -> int:
    """Decide whether a tool call repeats one whose result is already stored.

    A host that can stop a tool call before it runs asks this seam, because no
    host SUTRA integrates with lets a plugin hand back a substitute result.
    The answer is either "run it" or "do not: this exact call already produced
    bytes that are still in the store, and the agent can restore them with
    ``sutra_restore``". Nothing is executed here and no result is returned.

    Every path that is not a verified hit answers "allow": a tool call must
    never be lost to the optimization layer.
    """
    from . import calls as _calls

    parser = argparse.ArgumentParser(
        prog="sutra pre-execute",
        description="Answer whether a tool call repeats a stored one (JSON on stdin).",
    )
    parser.parse_args(argv)
    allow = json.dumps({"decision": "allow"})
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError):
        print(allow)
        return 0
    if not isinstance(payload, dict):
        print(allow)
        return 0
    tool_name = payload.get("tool_name")
    # A payload that carries no arguments field at all is not a call we can
    # identify, and one that carries null arguments has no identity either.
    # Both run: the index only ever answers questions about exact calls.
    if "arguments" not in payload:
        print(allow)
        return 0
    arguments = payload["arguments"]
    if not isinstance(tool_name, str) or not tool_name or arguments is None:
        print(allow)
        return 0
    session_id = str(payload.get("session_id") or "")
    if not session_id:
        # The index is per session, so a host that sends none disables the
        # deny path entirely. Say it once per call instead of failing quietly.
        print_error(
            "sutra pre-execute: the payload carries no session id, so no call "
            "can be recognised as a repeat"
        )
        print(allow)
        return 0
    try:
        entry_id = _calls.lookup(session_id, tool_name, arguments)
    except Exception:  # an index we cannot read is not a reason to block a call
        print(allow)
        return 0
    if entry_id is None:
        print(allow)
        return 0
    print(json.dumps({
        "decision": "deny",
        "id": entry_id,
        "reason": (
            f"sutra: this exact {tool_name} call already ran in this session and "
            f"its result is stored as {entry_id}. Running it again would read the "
            f"same bytes; restore them with sutra_restore {entry_id} and continue."
        ),
    }))
    return 0


def _process_result(argv: list[str]) -> int:
    """Rewrite one tool result a host hands over as its own payload.

    Some hosts let a plugin replace a tool result but never expose the
    conversation, so there is no request to rewrite: the payload on stdin is
    the whole unit of work. Each text entry goes through the seam a native
    host uses, the store keeps the original first, and an entry whose original
    cannot be kept comes back unchanged.
    """
    from . import core as _core

    parser = argparse.ArgumentParser(
        prog="sutra process-result",
        description="Rewrite one tool result (JSON on stdin).",
    )
    parser.add_argument(
        "--session",
        default="",
        help="Session id recorded with the stored copies (falls back to the payload).",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Print, per entry, the rule that decided the outcome and why.",
    )
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError) as exc:
        print_error(f"sutra process-result: cannot read the payload: {type(exc).__name__}")
        return 1
    if not isinstance(payload, dict) or not isinstance(payload.get("texts"), list):
        print_error("sutra process-result: expected {\"texts\": [...]} on stdin")
        return 1
    tool_name = str(payload.get("tool_name") or "")
    session_id = str(args.session or payload.get("session_id") or "")
    texts = payload["texts"]
    # The call identity covers a whole result. It travels only with a result
    # that has exactly one text entry to store, because the recovery id it
    # would produce can bring back one entry, not a set of them.
    arguments = payload.get("arguments") if len(texts) == 1 else None
    rewritten = []
    decisions = []
    changed = False
    for text in texts:
        if not isinstance(text, str):
            rewritten.append(text)
            if args.explain:
                decisions.append({
                    "changed": False,
                    "rule": "not-text",
                    "reason": "the entry is not a string",
                    "original_bytes": 0,
                    "compressed_bytes": 0,
                    "saved_bytes": 0,
                    "id": None,
                    "duration_ms": 0.0,
                })
            continue
        # One call for both outputs: the decision and the text a host already
        # receives come from the same seam, so asking for the reason cannot
        # change the result.
        outcome = _core.process_entry(
            text, tool_name=tool_name, session_id=session_id,
            arguments=arguments)
        rewritten.append(outcome.output)
        changed = changed or outcome.changed
        if args.explain:
            decisions.append({
                "changed": outcome.changed,
                "rule": outcome.rule,
                "reason": outcome.reason,
                "original_bytes": outcome.original_bytes,
                "compressed_bytes": outcome.compressed_bytes,
                "saved_bytes": outcome.saved_bytes,
                "id": outcome.id,
                "duration_ms": outcome.duration_ms,
            })
    out: dict[str, object] = {"texts": rewritten, "changed": changed}
    if args.explain:
        out["decisions"] = decisions
    # ensure_ascii=True keeps the reply pure ASCII on the wire: middle dot
    # becomes \u00b7, CJK becomes escapes, JSON.parse restores them exactly.
    # Without it, Windows Python (cp1252 console) emits raw non-ASCII bytes
    # that Node UTF-8 decoding turns into U+FFFD replacement characters.
    print(json.dumps(out, ensure_ascii=True))
    return 0


def _cost(argv: list[str]) -> int:
    from . import cost as cost_module

    parser = argparse.ArgumentParser(
        prog="sutra cost",
        description=("Report token and cost savings from explicit measurements and "
                     "your own prices. SUTRA ships no price table and makes no "
                     "provider call here."))
    parser.add_argument("--baseline-input", type=int, default=0)
    parser.add_argument("--baseline-output", type=int, default=0)
    parser.add_argument("--baseline-cached", type=int, default=0)
    parser.add_argument("--optimized-input", type=int, default=0)
    parser.add_argument("--optimized-output", type=int, default=0)
    parser.add_argument("--optimized-cached", type=int, default=0)
    parser.add_argument("--input-price", type=float, default=None,
                        help="price per million input tokens (optional)")
    parser.add_argument("--output-price", type=float, default=None,
                        help="price per million output tokens (optional)")
    parser.add_argument("--cached-price", type=float, default=None,
                        help="price per million cached input tokens (optional)")
    parser.add_argument("--cache-write-price", type=float, default=None,
                        help="price per million cache-write tokens (optional)")
    parser.add_argument("--usage-file", default=None,
                        help="read provider usage metadata from this JSON file")
    parser.add_argument("--provider", default=None,
                        choices=["openai", "anthropic", "google", "deepseek"],
                        help="provider whose usage shape the file holds")
    parser.add_argument("--original-input", type=int, default=None,
                        help="full accounting: input tokens before optimization")
    parser.add_argument("--billed-input", type=int, default=None,
                        help="full accounting: input tokens the provider billed")
    parser.add_argument("--cached", type=int, default=None,
                        help="full accounting: provider-reported cached input tokens")
    parser.add_argument("--output", type=int, default=None,
                        help="full accounting: output tokens")
    parser.add_argument("--model-calls", type=int, default=None)
    parser.add_argument("--tool-calls", type=int, default=None)
    parser.add_argument("--processing-ms", type=float, default=None)
    parser.add_argument("--validation-ms", type=float, default=None)
    parser.add_argument("--provider-ms", type=float, default=None)
    parser.add_argument("--total-ms", type=float, default=None)
    parser.add_argument("--extra-cost", type=float, default=None,
                        help="SUTRA's own cost, in the same unit as the prices")
    parser.add_argument("--tokenizer", default="",
                        help="tokenizer name used for both measurements")
    parser.add_argument("--useful-tasks", type=int, default=None,
                        help="completed tasks, for quality-adjusted efficiency")
    parser.add_argument("--baseline-estimated", action="store_true",
                        help="mark the baseline as an estimate, not a measurement")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    reported = None
    if args.usage_file is not None:
        from . import providers as providers_module
        if args.provider is None:
            print_error("sutra cost: --usage-file needs --provider")
            return 2
        try:
            with open(args.usage_file, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            reported = providers_module.usage_from(args.provider, payload)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print_error(f"sutra cost: {exc}")
            return 2
        if args.original_input is None:
            print_error("sutra cost: --usage-file needs --original-input, the "
                        "provider reports the optimized run only")
            return 2
    elif args.provider is not None:
        print_error("sutra cost: --provider needs --usage-file")
        return 2
    pricing = None
    if args.input_price is not None and args.output_price is not None:
        try:
            pricing = cost_module.Pricing(
                input_per_million=args.input_price,
                output_per_million=args.output_price,
                cached_input_per_million=args.cached_price,
                cache_write_per_million=args.cache_write_price)
        except ValueError as exc:
            print_error(f"sutra cost: {exc}")
            return 2
    full = args.original_input is not None
    if full:
        try:
            accounting = cost_module.Accounting(
                original_input_tokens=args.original_input or 0,
                billed_input_tokens=(
                    reported.input_tokens if reported is not None
                    else (args.billed_input
                          if args.billed_input is not None
                          else (args.optimized_input
                                if args.optimized_input else 0))),
                cached_input_tokens=(
                    reported.cached_input_tokens if reported is not None
                    else (args.cached if args.cached is not None
                          else args.optimized_cached)),
                cache_write_input_tokens=(
                    reported.cache_write_tokens if reported is not None else 0),
                output_tokens=(reported.output_tokens if reported is not None
                               else (args.output if args.output is not None
                                     else args.optimized_output)),
                model_calls=args.model_calls or 0,
                tool_calls=args.tool_calls or 0,
                processing_ms=args.processing_ms or 0.0,
                validation_ms=args.validation_ms or 0.0,
                provider_latency_ms=args.provider_ms,
                total_latency_ms=args.total_ms,
                extra_cost=args.extra_cost or 0.0,
                tokenizer=args.tokenizer,
                baseline_estimated=args.baseline_estimated,
                useful_tasks=args.useful_tasks)
        except ValueError as exc:
            print_error(f"sutra cost: {exc}")
            return 2
        report = cost_module.accounting_report(accounting, pricing)
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        tokens = report["tokens"]
        print(f"tokens: {tokens['original_total']} -> "
              f"{tokens['optimized_total']} (saved {tokens['saved']})")
        if tokens["percent_saved"] is None:
            print("percent saved: unavailable (no measured input tokens)")
        else:
            print(f"percent saved: {tokens['percent_saved']}% "
                  f"({tokens['reduction_basis']})")
        calls = report["calls"]
        print(f"calls: {calls['models']} model, {calls['tools']} tool")
        latency = report["latency"]
        print(f"overhead: {latency['overhead_ms']} ms "
              f"(processing {latency['processing_ms']} + validation "
              f"{latency['validation_ms']})")
        cost = report["cost"]
        print(f"cost: {cost['basis']}")
        if cost["basis"] == "explicit pricing":
            print(f"  baseline: {cost['baseline']:.6f}"
                  f"{' (estimated)' if cost['estimated_baseline'] else ''}")
            print(f"  actual:   {cost['actual']:.6f} "
                  f"(includes {cost['extra_cost']} overhead)")
            print(f"  net saved: {cost['net_savings']:.6f}")
        quality = report["quality"]
        if quality["efficiency"] is not None:
            print(f"efficiency: {quality['efficiency']} useful tasks per unit cost")
        return 0

    try:
        baseline = cost_module.Usage(args.baseline_input, args.baseline_output,
                                     args.baseline_cached)
        optimized = cost_module.Usage(args.optimized_input, args.optimized_output,
                                      args.optimized_cached)
    except ValueError as exc:
        print_error(f"sutra cost: {exc}")
        return 2
    report = cost_module.savings_report(baseline=baseline, optimized=optimized,
                                        pricing=pricing)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    print(f"tokens: {report['baseline']['tokens']} -> "
          f"{report['optimized']['tokens']} "
          f"(saved {report['saved_tokens']})")
    if report["percent_saved"] is None:
        print(f"percent saved: unavailable ({report['percent_saved_reason']})")
    else:
        print(f"percent saved: {report['percent_saved']}%")
    cost = report["cost"]
    print(f"cost: {cost['basis']}")
    if cost["basis"] == "explicit pricing":
        print(f"  baseline: ${cost['baseline_usd']:.6f}")
        print(f"  optimized: ${cost['optimized_usd']:.6f}")
        print(f"  saved: ${cost['saved_usd']:.6f}")
    return 0


def _core_bindings() -> list[dict]:
    """Report that the required Rust extension modules loaded.

    The four native distributions are required dependencies, so the honest
    answer is what the loader resolved at import time, not what the source
    tree contains.
    """
    from . import engine as _engine
    from . import language as _language
    from . import parsers as _parsers

    return [
        {
            "name": "scanner",
            "crate": "rust/parsers-rs",
            "native": getattr(_parsers, "_RUST_SCANNER", None) is not None,
            "covers": "parsers.find and _word_in",
        },
        {
            "name": "wording",
            "crate": "rust/language-rs",
            "native": getattr(_language, "_RUST_LANGUAGE", None) is not None,
            "covers": "language.compress_text, compress_tool_description, compress_line and phrases",
        },
        {
            "name": "patch",
            "crate": "rust/engine-rs",
            "native": getattr(_engine, "_RUST_PATCH", None) is not None,
            "covers": "engine._looks_like_patch, _looks_like_test_or_log, format_strategy, preserved, canonical JSON and run collapse",
        },
        {
            "name": "elision",
            "crate": "rust/core-rs",
            "native": getattr(_engine, "_RUST_ELIDE", None) is not None,
            "covers": "engine._elide_middle, shape, cut_line, salient_middle and collapse_repeats",
        },
    ]


def _explain_architecture() -> dict:
    from . import __version__ as _version

    return {
        "version": _version,
        # `module` is the package handling the value, not the CLI file: the
        # question this answers is which implementation ran.
        "python": {"module": __package__ or __name__,
                   "executable": _redact_path(sys.executable)},
        "engines": _core_bindings(),
        "native_required": True,
    }


def _engine_row(engine) -> dict:
    """Describe one search engine, degrading instead of failing the report."""
    describe = getattr(engine, "as_dict", None)
    if callable(describe):
        try:
            return dict(describe())
        except Exception as exc:  # noqa: BLE001 - a report must not fail on one engine
            # Say what broke: a silent fallback turns a bug in one engine into
            # a report that looks complete.
            LOGGER.warning("engine %s could not describe itself: %s",
                           getattr(engine, "name", "?"), exc)
    return {"name": getattr(engine, "name", "?"), "what": "the engine could not describe itself"}


def _explain_pipeline() -> dict:
    from . import config as _config
    from . import orchestrator

    cfg = _config.resolve()
    return {
        "mode": cfg.mode,
        "mode_source": cfg.mode_source,
        "stages": [
            {"stage": "classify", "what": "work kind and parser claims"},
            {"stage": "elide", "what": "head/tail plan, failure lines kept"},
            {"stage": "wording", "what": "lossless rewrites and prose compression"},
            {"stage": "search", "what": f"search mode {cfg.search_mode}",
             "passes": cfg.search_passes, "budget_ms": cfg.search_budget_ms},
            {"stage": "render", "what": "marker with the recovery id"},
        ],
        "search": [_engine_row(engine) for engine in orchestrator.engines()],
    }


def _redact_path(value: str) -> str:
    """Replace the home directory, which names a person and not a setting.

    Redacts any path-like value (absolute or ``~``-relative), whatever its
    config key — the key list below must not leak a future path field.

    The comparison uses the resolved home so `~/work/../sutra` and a symlinked
    home are redacted too; a path that resolves outside it is printed as given,
    which the command's help states.
    """
    home = os.path.realpath(os.path.expanduser("~"))
    if not home or home == "/":
        return value
    # Only redact path-like values; a bare word such as a mode name is not a path.
    if not os.path.isabs(value) and not value.startswith("~"):
        return value
    resolved = os.path.realpath(value)
    if resolved == home:
        return "~"
    if not resolved.startswith(home + os.sep):
        return value
    # Keep the spelling the setting was written with; only the home prefix is
    # replaced, so a symlinked or `..`-laden path becomes `~/...` rather than
    # an absolute path that names the person.
    if os.path.isabs(value):
        return "~" + value[len(os.path.expanduser("~")):] if value.startswith(
            os.path.expanduser("~")) else "~" + resolved[len(home):]
    return "~" + resolved[len(home):]


def _redact_text(value: str) -> str:
    """Replace every home-prefixed path inside a human-readable string."""
    home = os.path.expanduser("~")
    if not home or home == "/":
        return value
    return value.replace(home, "~")


def _explain_paths() -> dict:
    from . import config as _config

    cfg = _config.resolve()
    paths = {}
    for key in ("store_dir", "stats_path", "replay_path", "ledger_path"):
        # A configured-but-empty path is a misconfiguration this command exists
        # to surface, so it is reported as empty instead of dropped.
        value = getattr(cfg, key, None)
        paths[key] = _redact_path(value) if value else ""
    return paths


_EXPLAIN_TOPICS = {
    "architecture": _explain_architecture,
    "pipeline": _explain_pipeline,
    "paths": _explain_paths,
}


_INACTIVE_STATES = ("not installed", "not detected", "manual", "n/a")


def _integration_rows() -> list[dict]:
    """One row per supported client: detected, installed and how it runs."""
    from . import discovery

    reports = {row["client"]: row for row in discovery.detect(None)}
    rows = []
    for client in dict.fromkeys([*installer.CLIENTS, *MANUAL_CLIENTS]):
        report = reports.get(client, {})
        installed = bool(report.get("installed"))
        if client in MANUAL_CLIENTS:
            kind = "manual"
        elif installed:
            kind = "automatic"
        else:
            kind = "not detected"
        evidence = report.get("evidence") or ""
        if isinstance(evidence, (list, tuple)):
            # Detection evidence names the files it found, which live under the
            # home directory; diagnostics redact those by default.
            evidence = [str(item) for item in evidence]
        else:
            evidence = [str(evidence)] if evidence else []
        rows.append({
            "client": client,
            "kind": kind,
            "automatic": kind == "automatic",
            "evidence": [_redact_text(item) for item in evidence],
        })
    return rows


def _integrations(argv: list[str]) -> int:
    """List every supported integration and how far it is set up."""
    import argparse as _argparse
    import json as _json

    parser = _argparse.ArgumentParser(
        prog="sutra integrations",
        description="List supported agent hosts, whether they are detected and "
                    "how the adapter runs. Read-only; no configuration is written.")
    parser.add_argument("action", nargs="?", default="list", choices=["list"])
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    rows = _integration_rows()
    active = [row["client"] for row in rows if row["kind"] != "not detected"]
    if args.json:
        print(_json.dumps({"integrations": rows, "detected": len(active),
                           "supported": len(rows)},
                          indent=2, sort_keys=True))
        return 0
    for row in rows:
        detail = "; ".join(row["evidence"])
        print(f"{row['client']:10s} {row['kind']:13s} {detail}".rstrip())
    print(f"{len(active)} detected of {len(rows)} supported")
    return 0


_LOG_FIELDS = ("at", "tool", "rule", "original_bytes", "compressed_bytes",
               "omitted_bytes", "duration_ms", "stored", "id")


def _read_log_records(path: str, limit: int) -> tuple[list[dict], int]:
    """Return the newest records and how many unreadable lines were skipped.

    Records carry sizes and ids, never the tool output itself, so tailing the
    log cannot leak private payloads; a malformed line is counted and skipped.
    """
    records: list[dict] = []
    unreadable = 0
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    unreadable += 1
                    continue
                if isinstance(record, dict) and "at" in record:
                    records.append(record)
                else:
                    unreadable += 1
    except OSError as exc:
        raise OSError(str(exc)) from exc
    return records[-limit:], unreadable


def _logs(argv: list[str]) -> int:
    """Show the newest durable records, without the tool output they describe."""
    import argparse as _argparse

    from . import config as _config

    parser = _argparse.ArgumentParser(
        prog="sutra logs",
        description="Show the newest records in the savings log: when, which "
                    "tool, which rule, the sizes and the recovery id. The tool "
                    "output itself is never logged, so it cannot be shown here.")
    parser.add_argument("--file", default=None,
                        help="savings log to read (default: the configured stats path)")
    parser.add_argument("--limit", type=int, default=20,
                        help="how many of the newest records to show (default 20)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    path = (os.path.abspath(os.path.expanduser(args.file)) if args.file
            else _config.resolve().stats_path)
    try:
        records, unreadable = _read_log_records(path, max(1, args.limit))
    except OSError as exc:
        message = f"sutra logs: cannot read {_redact_text(path)}: {exc.strerror or exc}"
        if args.json:
            # `--json` always answers with JSON, including when it fails, so a
            # caller can parse the reply without special-casing the exit code.
            print(json.dumps({"path": _redact_text(path), "error": message},
                             indent=2, sort_keys=True))
            return 1
        print_error(message)
        return 1
    if args.json:
        print(json.dumps({"path": _redact_text(path), "records": records,
                          "unreadable": unreadable}, indent=2, sort_keys=True))
        return 0
    if not records:
        print(f"sutra logs: no records in {_redact_text(path)}")
        if unreadable:
            print(f"unreadable lines: {unreadable}")
        return 0
    print(f"sutra logs: {_redact_text(path)} (newest {len(records)})")
    for record in records:
        saved = int(record.get("original_bytes") or 0) - int(
            record.get("compressed_bytes") or 0)
        ident = record.get("id")
        print(f"  {record.get('at', '?')}  {str(record.get('tool') or '-'):10s} "
              f"{str(record.get('rule') or '-'):18s} "
              f"{int(record.get('original_bytes') or 0):>9,} B "
              f"{saved:>9,} saved"
              + (f"  id={ident}" if ident else ""))
    if unreadable:
        print(f"unreadable lines: {unreadable}")
    return 0


def _benchmark(argv: list[str]) -> int:
    """Time one compression over a generated payload and report the numbers."""
    import argparse as _argparse
    import dataclasses as _dataclasses
    import statistics
    import tempfile
    import time as _time

    from . import config as _config
    from . import core as _core

    parser = _argparse.ArgumentParser(
        prog="sutra benchmark",
        description="Time the current build against a generated tool result. "
                    "The store is redirected to a temporary directory so the "
                    "run cannot evict a real entry.")
    parser.add_argument("--lines", type=int, default=700,
                        help="how many lines the payload has (default 700)")
    parser.add_argument("--runs", type=int, default=5,
                        help="how many rewrites to time (default 5)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if args.lines < 10:
        print_error("sutra benchmark: --lines must be at least 10")
        return 2
    if args.runs < 1:
        print_error("sutra benchmark: --runs must be at least 1")
        return 2
    lines = args.lines
    runs = max(1, args.runs)
    payload = "".join(
        f"2026-12-06 10:00:{index % 60:02d} INFO worker {index % 7} "
        f"finished job {index} in {index % 13}ms\n"
        for index in range(lines))
    original = len(payload.encode("utf-8"))
    # Both the store and the log go to the temporary directory: a benchmark
    # must not evict a real entry or add rows to the operator's savings log.
    scratch = tempfile.mkdtemp(prefix="sutra-bench-")
    cfg = _dataclasses.replace(
        _config.resolve(),
        store_dir=os.path.join(scratch, "store"),
        stats_path=os.path.join(scratch, "stats.jsonl"),
    )
    samples = []
    output = ""
    saved = 0
    for _ in range(runs):
        started = _time.perf_counter()
        outcome = _core.process_text(payload, cfg=cfg, tool_name="benchmark")
        samples.append((_time.perf_counter() - started) * 1000.0)
        output = outcome.output
        saved = outcome.saved_bytes
    compressed = len(output.encode("utf-8"))
    # The median is the headline; with few runs p95 collapses onto the slowest
    # sample, so it is reported as the maximum instead of pretending otherwise.
    p50 = statistics.median(samples)
    p95 = sorted(samples)[max(0, int(runs * 0.95) - 1)] if runs > 1 else samples[0]
    payload_row = {"lines": lines, "original_bytes": original,
                   "compressed_bytes": compressed, "saved_bytes": saved,
                   "runs": runs, "p50_ms": round(p50, 2),
                   "p95_ms": round(p95, 2)}
    if args.json:
        print(json.dumps({"payload": payload_row,
                          "config": {"mode": cfg.mode,
                                     "max_bytes": cfg.max_bytes,
                                     "head_bytes": cfg.head_bytes,
                                     "tail_bytes": cfg.tail_bytes}},
                         indent=2, sort_keys=True))
        return 0
    print(f"sutra benchmark: {lines} generated lines, {runs} run(s)")
    print(f"  bytes: {original:,} before → {compressed:,} after "
          f"({saved:,} saved, {saved / original * 100:.1f}%)")
    print(f"  latency: p50 {payload_row['p50_ms']:g} ms, "
          f"p95 {payload_row['p95_ms']:g} ms per rewrite")
    print(f"  mode: {cfg.mode}  budget: {cfg.max_bytes:,} B "
          f"(head {cfg.head_bytes:,}, tail {cfg.tail_bytes:,})")
    if compressed < original:
        print("  the payload was rewritten, so this measures the real path")
    else:
        print("  the payload was returned unchanged; raise --lines for a rewrite")
    return 0


def _config_show(argv: list[str]) -> int:
    """Print the resolved configuration, redacting the paths it names."""
    import argparse as _argparse
    import json as _json

    from . import config as _config

    parser = _argparse.ArgumentParser(
        prog="sutra config show",
        description="Print the resolved configuration. Read-only; file paths "
                    "have the home directory redacted.")
    # `sutra config` alone keeps working: the action word is optional and
    # `show` is the only one, so the documented form needs no edit.
    parser.add_argument("action", nargs="?", default="show", choices=["show"],
                        help="the action to take (only `show` exists)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    try:
        cfg = _config.resolve()
    except Exception as exc:  # noqa: BLE001 - the command reports, never traces
        message = f"sutra config: cannot resolve the configuration: {exc}"
        if args.json:
            print(_json.dumps({"error": message}, indent=2, sort_keys=True))
        else:
            print_error(message)
        return 1
    payload = {}
    for key, value in vars(cfg).items():
        if key.startswith("_"):
            continue
        if isinstance(value, str):
            value = _redact_path(value)
        payload[key] = value
    payload["store_key_file"] = _redact_path(cfg.store_key_file)
    payload["mode_features"] = cfg.mode_policy.as_dict()
    if args.json:
        print(_json.dumps(payload, indent=2, sort_keys=True))
        return 0
    for key in sorted(payload):
        print(f"{key}: {payload[key]}")
    return 0


def _explain(argv: list[str]) -> int:
    """Describe the running core, the pipeline and the paths it uses."""
    import json as _json

    parser = argparse.ArgumentParser(
        prog="sutra explain",
        description=("Describe what is running: the core version and which Rust "
        "extensions loaded, the stage order a result goes through, or the "
        "paths the store and logs use. Read-only; home directories are "
        "redacted."))
    parser.add_argument("topic", nargs="?", default="architecture",
        choices=sorted(_EXPLAIN_TOPICS), help="what to explain")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    payload = _EXPLAIN_TOPICS[args.topic]()
    if args.json:
        print(_json.dumps(payload, indent=2, sort_keys=True))
        return 0
    if args.topic == "architecture":
        print(f"sutra {payload['version']} at {payload['python']['module']}")
        for row in payload["engines"]:
            state = "native" if row["native"] else "missing"
            print(f"  {row['name']:9s} {row['crate']:18s} {state}: {row['covers']}")
        print(f"  native runtime required: {payload.get('native_required', True)}")
        return 0
    if args.topic == "pipeline":
        print(f"mode: {payload['mode']} (source: {payload['mode_source']})")
        for stage in payload["stages"]:
            extra = (f" passes={stage['passes']} budget_ms={stage['budget_ms']}"
                     if "passes" in stage else "")
            print(f"  {stage['stage']:9s} {stage['what']}{extra}")
        return 0
    for key, value in sorted(payload.items()):
        print(f"{key}: {value}")
    return 0


_TUI_FLAGS = frozenset({"--plain", "--json", "--no-color", "--dry-run",
                        "--theme", "--ascii", "--accessible"})


def _is_tui_invocation(argv: list[str]) -> bool:
    if not argv or not argv[0].startswith("-"):
        return False
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--theme":
            index += 2
            if index > len(argv):
                return False
        elif token.startswith("--theme=") or token in _TUI_FLAGS:
            index += 1
        else:
            return False
    return True


def _theme_enabled(argv: list[str]) -> bool:
    """Theme human-facing output when colours are appropriate."""
    if (not argv or _json_env() or "--json" in argv
            or "--accessible" in argv):
        return False
    if argv[0] in _TUI_FLAGS or any(
            item.startswith("--theme=") for item in argv):
        return False
    return argv[0] not in _MACHINE_OUTPUT_COMMANDS


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    with theme_session(enabled=_theme_enabled(argv)):
        return _main(argv)


_HELP_COMMANDS = frozenset({"-h", "--help", "help"})
_VERSION_COMMANDS = frozenset({"--version", "-V", "version"})
_SCRIPT_COMMANDS = frozenset({"compress", "restore"})


def _parse_install(argv: list[str]) -> int:
    action = argv[0]
    args = _parser(action).parse_args(argv[1:])
    return _apply(action, args)


def _status_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="sutra status",
                                     description="Report detected client integrations.")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    return _status(as_json=args.json)


def _detect_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="sutra detect",
        description="Read-only discovery of supported agents; writes nothing.")
    from . import discovery
    clients = getattr(discovery, "CLIENTS", (
        "hermes", "claude", "opencode", "openclaw", "cursor", "codex",
        "dsh", "windsurf"))
    parser.add_argument("--client", action="append",
                        choices=list(clients),
                        help="limit the report to this client (repeatable)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    return _detect(as_json=args.json, clients=args.client)


def _doctor_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="sutra doctor",
        description="Prove the installed automatic integrations work.")
    parser.add_argument("--client", action="append",
                        choices=(list(installer.CLIENTS) + list(MANUAL_CLIENTS)),
                        help="limit the probe to this client (repeatable)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    return _doctor(as_json=args.json, clients=args.client)


def _run_impact(argv: list[str]) -> int:
    from .impact import cli as impact_cli

    return impact_cli(argv)


def _run_proxy(argv: list[str]) -> int:
    from .proxy import run as run_proxy

    return run_proxy(argv)


def _run_script(argv: list[str]) -> int:
    return runner.run_script(
        "sutra-cli.py", argv,
        missing="sutra: sutra-cli.py is missing from this installation")


def _command_handler(command: str):
    handlers = {
        "setup": _setup,
        "status": _status_command,
        "detect": _detect_command,
        "doctor": _doctor_command,
        "explain": _explain,
        "integrations": _integrations,
        "config": _config_show,
        "logs": _logs,
        "benchmark": _benchmark,
        "mode": _mode,
        "cache": _cache,
        "cost": _cost,
        "stats": _stats,
        "impact": _run_impact,
        "shorten-results": _shorten_results,
        "optimize-request": _optimize_request,
        "policy": _policy_command,
        "process-result": _process_result,
        "pre-execute": _pre_execute,
        "proxy": _run_proxy,
        "context": _context,
        "redundancy": _redundancy,
        "map": _map,
        "eval": _eval_main,
        "update": _update,
    }
    return handlers.get(command)


def _main(argv: list[str]) -> int:
    if not argv:
        from . import tui
        return tui.main([], prog="sutra")
    if argv[0] in _HELP_COMMANDS:
        print(USAGE.format(version=__version__))
        return 0
    command, rest = argv[0], argv[1:]
    if command in _VERSION_COMMANDS:
        print(f"sutra {__version__}")
        return 0
    if _is_tui_invocation(argv):
        from . import tui
        return tui.main(argv, prog="sutra")
    if command in ("install", "uninstall"):
        return _parse_install(argv)
    if command in _SCRIPT_COMMANDS:
        return _run_script(argv)
    handler = _command_handler(command)
    if handler is not None:
        if command in ("process-result", "shorten-results", "optimize-request"):
            from . import metrics as _metrics
            with _metrics.host_scope("cli"):
                return handler(rest)
        return handler(rest)
    print_error(f"unknown command {command!r}; run `sutra --help`")
    return 2


def _mode(argv: list[str]) -> int:
    """Show or persist the unified optimization mode (off/balanced/aggressive/beast)."""
    import json as _json

    from . import config as _config

    parser = argparse.ArgumentParser(
        prog="sutra mode",
        description="Show or set SUTRA's optimization mode. The choice is "
                    "persisted for future processes; running hosts resolve it "
                    "on their next tool result. off disables SUTRA completely, "
                    "identical to SUTRA_ENABLED=0.")
    parser.add_argument("name", nargs="?", default=None,
                        choices=list(_config.MODES),
                        help="mode to persist")
    parser.add_argument("--clear", action="store_true",
                        help="remove the persisted mode file")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    if args.clear:
        path = _config.mode_file_path()
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if args.json:
                print(_json.dumps({
                    "action": "clear",
                    "error": str(exc),
                    "mode_file": path,
                }, indent=2))
            else:
                print_error(f"sutra mode: could not remove {path}: {exc}")
            return 1
        if args.json:
            payload = _mode_payload()
            payload.update({"action": "clear", "cleared": path})
            print(_json.dumps(payload, indent=2))
            return 0
        print(f"sutra mode: cleared {path}")
        return 0
    if args.name is not None:
        try:
            path = _config.write_mode(args.name)
        except (OSError, ValueError) as exc:
            if args.json:
                print(_json.dumps({
                    "action": "set",
                    "error": str(exc),
                    "mode_file": _config.mode_file_path(),
                }, indent=2))
            else:
                print_error(f"sutra mode: {exc}")
            return 1
        if args.json:
            payload = _mode_payload()
            payload.update({"action": "set", "written": path})
            print(_json.dumps(payload, indent=2))
            return 0
        print(f"sutra mode: {args.name} persisted to {path}")
        return 0
    from . import orchestrator

    cfg = _config.resolve()
    policy = orchestrator.policy_for(cfg)
    if args.json:
        print(_json.dumps(_mode_payload(), indent=2))
        return 0
    print(f"mode: {cfg.mode} (source: {cfg.mode_source})")
    print(f"policy: passes={policy.passes} combine={policy.combine} "
          f"triple={policy.triple} wording={policy.language} "
          f"reuse={policy.reuse} budget_ms={policy.budget_ms:g}")
    print(f"persisted: {_config.mode_file_path()}")
    for engine in orchestrator.engines():
        state = "automatic" if engine.automatic else "on request"
        print(f"  {engine.name:9s} {engine.plane:9s} {state}: {engine.note}")
    return 0


def _update(argv: list[str]) -> int:
    """Check the configured package index, and upgrade only when asked."""
    from . import update as update_module

    parser = argparse.ArgumentParser(
        prog="sutra update",
        description="Check the configured package index for a newer release; "
                    "--apply upgrades this environment with pip.")
    parser.add_argument("--apply", action="store_true",
                        help="install the newer release into this environment")
    args = parser.parse_args(argv)

    try:
        current = update_module.installed_version()
    except Exception:
        print_error(f"{update_module.PACKAGE} is not installed in this Python environment")
        return 2

    if update_module.is_source_checkout():
        print_info("this is a source checkout (editable install); update it with `git pull`")
        return 1 if args.apply else 0

    try:
        latest = update_module.latest_version()
    except Exception as exc:
        if not args.apply:
            print_error(f"could not check for updates: {type(exc).__name__}: {exc}")
            return 2
        print_info(f"could not check for updates ({type(exc).__name__}); asking pip directly")
        latest = current

    newer = update_module.is_newer(latest, current)
    ahead = update_module.is_newer(current, latest)

    if args.apply:
        if newer:
            print_info(f"sutra {latest} is available (installed: {current})")
        elif ahead:
            print_info(f"sutra {current} is newer than the latest published release ({latest})")
            print_info("asking pip for the newest version this environment can install")
        else:
            print_info(f"sutra {current} is current; asking pip for any newer build")
        try:
            code = update_module.upgrade()
        except update_module.UpdateError as exc:
            print_error(f"{exc}; the installed version is unchanged")
            return 1
        if code != 0:
            print_error(f"pip exited with status {code}; the installed version is unchanged")
            return 1
        try:
            installed = update_module.installed_version()
        except Exception:
            installed = latest
        if installed == current:
            print_success(f"sutra {installed} is already the latest version pip can install")
        else:
            print_success(f"sutra is now {installed}; restart any agent that loads it")
        return 0

    if ahead:
        print_info(f"sutra {current} is newer than the latest published release ({latest})")
        print_info("this looks like an unreleased or development build")
        return 0
    if not newer:
        print_success(f"sutra {current} is the latest release")
        return 0

    print_info(f"sutra {latest} is available (installed: {current})")
    print_info("run `sutra update --apply`, or "
               f"`{sys.executable} -m pip install --upgrade {update_module.PACKAGE}`")
    return 0


def _eval_main(argv: list[str]) -> int:
    """Delegate to the eval harness (eval/run_harness.py).

    Imported lazily so the harness never becomes a hard dependency of the
    sutra CLI, and so ``eval/`` stays importable from the project root.
    """
    repo_root = Path(__file__).resolve().parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    try:
        from eval.run_harness import main as _harness_main
    except ImportError:
        print_error("the eval harness is a development tool and is not part "
                    "of an installed package")
        print_info("run it from a repository checkout: python eval/run_harness.py")
        return 2

    return _harness_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
