"""Claude Code's automatic integration: hook settings and MCP registration.

The settings edit is exercised in a temporary ``CLAUDE_CONFIG_DIR``; the MCP
calls are a fake runner here, and the real CLI is covered by the live test at
the bottom (skipped when ``claude`` is absent). No user config is read.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

from conftest import plugin_module

claude_code = plugin_module("claude_code")
cli = plugin_module("cli")


def _completed(returncode=0, stdout="", stderr=""):
    import types
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    config = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(claude_code, "binary", lambda: "/usr/bin/claude")
    return config


def _settings(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _fake_runner(monkeypatch, handler):
    monkeypatch.setattr(claude_code, "_run", handler)


def test_add_hook_is_idempotent_and_preserves_other_hooks():
    document = {
        "theme": "dark",
        "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}],
            "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]}],
        },
    }
    command, args = "/venv/python", ["-m", "sutra.hook"]
    assert claude_code.add_hook(document, command, args) is True
    assert claude_code.add_hook(document, command, args) is False
    assert document["theme"] == "dark"
    handlers = [item for group in document["hooks"]["PostToolUse"] for item in group["hooks"]]
    assert {"type": "command", "command": "lint"} in handlers
    assert {"type": "command", "command": command, "args": args, "timeout": 60} in handlers
    assert len(document["hooks"]["PostToolUse"]) == 2


def test_remove_hook_removes_only_ours_and_prunes_empty_containers():
    document = {
        "hooks": {
            "PostToolUse": [
                {"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]},
                {"hooks": [{"type": "command", "command": "/venv/python",
                            "args": ["-m", "sutra.hook"], "timeout": 60}]},
            ]
        }
    }
    assert claude_code.remove_hook(document, "/venv/python", ["-m", "sutra.hook"]) is True
    assert document == {"hooks": {"PostToolUse": [
        {"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]}]}}
    assert claude_code.remove_hook(document, "/venv/python", ["-m", "sutra.hook"]) is False


def test_remove_hook_drops_the_whole_hooks_key_when_it_was_only_ours():
    document = {"hooks": {"PostToolUse": [{"hooks": [
        {"type": "command", "command": "/venv/python", "args": ["-m", "sutra.hook"]}]}]}}
    assert claude_code.remove_hook(document, "/venv/python", ["-m", "sutra.hook"]) is True
    assert document == {}


def test_a_hook_from_another_interpreter_is_replaced_and_removed():
    document = {}
    assert claude_code.add_hook(document, "/old/venv/python", ["-m", "sutra.hook"]) is True
    assert claude_code.find_hook(document) == ("/old/venv/python", ["-m", "sutra.hook"])

    assert claude_code.add_hook(document, "/new/venv/python", ["-m", "sutra.hook"]) is True
    handlers = [item for group in document["hooks"]["PostToolUse"] for item in group["hooks"]]
    assert handlers == [{"type": "command", "command": "/new/venv/python",
                         "args": ["-m", "sutra.hook"], "timeout": 60}]
    assert claude_code.remove_sutra_hooks(document) is True
    assert document == {}


def test_a_malformed_hooks_shape_is_refused_not_overwritten():
    document = {"hooks": {"PostToolUse": "not-an-array"}}
    with pytest.raises(ValueError, match="not an array"):
        claude_code.add_hook(document, "/venv/python", ["-m", "sutra.hook"])
    assert document == {"hooks": {"PostToolUse": "not-an-array"}}


def test_mcp_add_args_put_the_server_name_before_the_variadic_env_option():
    args = claude_code._mcp_add_args("/venv/python")
    assert args == ["mcp", "add", "--scope", "user", "--transport", "stdio",
                    "sutra", "-e", "SUTRA_RESTORE_UNSCOPED=1",
                    "--", "/venv/python", "-m", "sutra.mcp"]
    assert args.index("sutra") < args.index("-e")
    assert args.index("--") > args.index("-e")


def test_install_orders_mcp_add_for_a_cli_that_parses_env_as_variadic(
        isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {})
    calls = []

    def fake_run(args, timeout=60):
        calls.append(args)
        if args[:2] == ["mcp", "get"]:
            if any(call[:2] == ["mcp", "add"] for call in calls):
                return _completed(stdout="Command: /venv/python\nArgs: -m sutra.mcp\n"
                                          "Status: \u2714 Connected\n")
            return _completed(returncode=1, stdout='No MCP server named "sutra".\n')
        if args[:2] == ["mcp", "add"]:
            # Claude Code 2.1.330 reads -e values until an option or `--` and
            # rejects anything without `=`, such as a swallowed server name.
            env_start = args.index("-e") + 1
            env_end = next(index for index in range(env_start, len(args))
                           if args[index].startswith("-") or args[index] == "--")
            for value in args[env_start:env_end]:
                if "=" not in value:
                    return _completed(returncode=1, stderr=(
                        f"Invalid environment variable format: {value}, "
                        "environment variables should be added as: -e KEY1=value1"))
            assert args.index("sutra") < env_start
            return _completed(stdout="Added stdio MCP server sutra\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    monkeypatch.setattr(claude_code, "doctor", lambda **_: {"ok": True})
    assert claude_code.install(python="/venv/python") == 0
    assert "registered the sutra MCP server" in capsys.readouterr().out


def test_install_writes_the_hook_and_registers_mcp(isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {"theme": "dark"})
    configured = {"value": False}
    calls = []

    def fake_run(args, timeout=60):
        calls.append(args)
        if args[:2] == ["mcp", "get"]:
            if configured["value"]:
                return _completed(stdout="Command: /venv/python\nArgs: -m sutra.mcp\n"
                                          "Status: \u2714 Connected\n")
            return _completed(returncode=1, stdout='No MCP server named "sutra".\n')
        if args[:2] == ["mcp", "add"]:
            configured["value"] = True
            return _completed(stdout="Added stdio MCP server sutra\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    monkeypatch.setattr(claude_code, "doctor", lambda **_: {"ok": True})
    assert claude_code.install(python="/venv/python") == 0
    assert claude_code.install(python="/venv/python") == 0

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["theme"] == "dark"
    handlers = [item for group in document["hooks"]["PostToolUse"] for item in group["hooks"]]
    assert handlers == [{"type": "command", "command": "/venv/python",
                         "args": ["-m", "sutra.hook"], "timeout": 60}]
    adds = [call for call in calls if call[:2] == ["mcp", "add"]]
    assert len(adds) == 1, "a second install must not add a duplicate MCP server"
    assert "connected" in capsys.readouterr().out


def test_reinstall_refreshes_an_old_mcp_entry_and_preserves_other_servers(
        isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {"theme": "dark"})
    config_path = claude_code.config_dir() / ".claude.json"
    config_path.write_text(json.dumps({
        "mcpServers": {
            "other": {"type": "stdio", "command": "/bin/other", "args": []},
            "sutra": {
                "type": "stdio",
                "command": "/venv/python",
                "args": ["-m", "sutra.mcp"],
            },
        },
    }), encoding="utf-8")
    calls = []

    def document():
        return json.loads(config_path.read_text(encoding="utf-8"))

    def fake_run(args, timeout=60):
        calls.append(args)
        if args[:2] == ["mcp", "get"]:
            return _completed(stdout="Command: /venv/python\nArgs: -m sutra.mcp\n"
                                      "Status: \u2714 Connected\n")
        if args[:2] == ["mcp", "remove"]:
            current = document()
            current["mcpServers"].pop("sutra")
            config_path.write_text(json.dumps(current), encoding="utf-8")
            return _completed(stdout="Removed\n")
        if args[:2] == ["mcp", "add"]:
            python = args[args.index("--") + 1]
            env = {}
            for index, value in enumerate(args):
                if value == "-e" and index + 1 < len(args):
                    key, _, item = args[index + 1].partition("=")
                    env[key] = item
            current = document()
            current["mcpServers"]["sutra"] = {
                "type": "stdio", "command": python,
                "args": ["-m", "sutra.mcp"], "env": env,
            }
            config_path.write_text(json.dumps(current), encoding="utf-8")
            return _completed(stdout="Added stdio MCP server sutra\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    monkeypatch.setattr(claude_code, "doctor", lambda **_: {"ok": True})
    assert claude_code.install(python="/venv/python") == 0
    saved = document()
    assert saved["mcpServers"]["other"] == {
        "type": "stdio", "command": "/bin/other", "args": []}
    assert saved["mcpServers"]["sutra"]["env"] == {
        "SUTRA_RESTORE_UNSCOPED": "1"}
    assert sum(1 for call in calls if call[:2] == ["mcp", "remove"]) == 1
    assert sum(1 for call in calls if call[:2] == ["mcp", "add"]) == 1

    assert claude_code.install(python="/venv/python") == 0
    assert sum(1 for call in calls if call[:2] == ["mcp", "remove"]) == 1
    assert sum(1 for call in calls if call[:2] == ["mcp", "add"]) == 1
    assert document() == saved


def test_install_refuses_a_different_existing_mcp_entry(isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {})

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(stdout="Command: /other/python\nArgs: -m sutra.mcp\n"
                                      "Status: \u2714 Connected\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert claude_code.install(python="/venv/python") == 1
    assert json.loads(path.read_text(encoding="utf-8")) == {}
    assert "different sutra MCP entry" in capsys.readouterr().err


def test_a_failed_mcp_registration_rolls_back_a_new_hook(isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {"theme": "dark"})

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(returncode=1, stdout="not found\n")
        if args[:2] == ["mcp", "add"]:
            return _completed(returncode=1, stderr="cannot start sutra.mcp\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert claude_code.install(python="/venv/python") == 1
    assert json.loads(path.read_text(encoding="utf-8")) == {"theme": "dark"}
    assert list(path.parent.glob("settings.json.bak-*"))
    assert "rolled back" in capsys.readouterr().err


def test_a_failed_mcp_registration_removes_a_settings_file_it_created(
        isolated, monkeypatch, capsys):
    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(returncode=1, stdout="not found\n")
        if args[:2] == ["mcp", "add"]:
            return _completed(returncode=1, stderr="boom\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert claude_code.install(python="/venv/python") == 1
    assert not claude_code.settings_path().exists()
    assert "rolled back" in capsys.readouterr().err


def test_dry_run_writes_nothing_and_runs_no_claude(isolated, monkeypatch, capsys):
    def fake_run(args, timeout=60):
        raise AssertionError(f"dry run must not call {args}")

    _fake_runner(monkeypatch, fake_run)
    assert cli.main(["uninstall", "--client", "claude", "--dry-run"]) == 0
    assert not (isolated / ".claude.json").exists()
    assert cli.main(["install", "--client", "claude", "--dry-run"]) == 0
    assert not claude_code.settings_path().exists()
    assert not (isolated / ".claude.json").exists()
    output = capsys.readouterr().out
    assert "dry run" in output and "PostToolUse" in output and "claude mcp add" in output


def test_cli_uninstall_removes_the_hook_without_the_host(isolated, monkeypatch):
    path = claude_code.settings_path()
    document = {"theme": "dark"}
    command, args = claude_code.hook_command()
    assert claude_code.add_hook(document, command, args)
    _settings(path, document)
    monkeypatch.setattr(claude_code, "binary", lambda: None)

    assert cli.main(["uninstall", "--client", "claude"]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == {"theme": "dark"}


def test_uninstall_without_binary_removes_mcp_entry_and_keeps_other_config(
        isolated, monkeypatch, capsys):
    settings = claude_code.settings_path()
    document = {"theme": "dark"}
    command, args = claude_code.hook_command()
    assert claude_code.add_hook(document, command, args)
    _settings(settings, document)
    config_path = claude_code.config_dir() / ".claude.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({
        "theme": "dark",
        "mcpServers": {
            "other": {"type": "stdio", "command": "/bin/other", "args": []},
            "sutra": {
                "type": "stdio",
                "command": "/venv/python",
                "args": ["-m", "sutra.mcp"],
                "env": {"SUTRA_RESTORE_UNSCOPED": "1"},
            },
        },
        "projects": {"/tmp/keep": {"allowedTools": []}},
    }), encoding="utf-8")
    monkeypatch.setattr(claude_code, "binary", lambda: None)
    monkeypatch.setattr(claude_code, "_run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("uninstall without the binary must not invoke claude")))

    assert cli.main(["uninstall", "--client", "claude"]) == 0

    after = json.loads(config_path.read_text(encoding="utf-8"))
    assert "sutra" not in after["mcpServers"]
    assert after["mcpServers"]["other"] == {
        "type": "stdio", "command": "/bin/other", "args": []}
    assert after["theme"] == "dark"
    assert after["projects"] == {"/tmp/keep": {"allowedTools": []}}
    assert json.loads(settings.read_text(encoding="utf-8")) == {"theme": "dark"}
    assert list(config_path.parent.glob(".claude.json.bak-*"))
    output = capsys.readouterr().out
    assert "removed the sutra MCP server" in output


def test_uninstall_falls_back_to_direct_edit_when_claude_mcp_remove_fails(
        isolated, monkeypatch, capsys):
    config_path = claude_code.config_dir() / ".claude.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({
        "mcpServers": {
            "sutra": {
                "type": "stdio",
                "command": "/venv/python",
                "args": ["-m", "sutra.mcp"],
            },
            "other": {"type": "stdio", "command": "/bin/other", "args": []},
        },
    }), encoding="utf-8")

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(stdout="Command: /venv/python\nArgs: -m sutra.mcp\n"
                                      "Status: \u2714 Connected\n")
        if args[:2] == ["mcp", "remove"]:
            return _completed(returncode=1, stderr="cli refused\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert claude_code.uninstall() == 0
    after = json.loads(config_path.read_text(encoding="utf-8"))
    assert "sutra" not in after["mcpServers"]
    assert after["mcpServers"]["other"] == {
        "type": "stdio", "command": "/bin/other", "args": []}
    assert list(config_path.parent.glob(".claude.json.bak-*"))
    assert "editing the config directly" in capsys.readouterr().out


def test_uninstall_edits_disk_entry_when_claude_does_not_list_it(
        isolated, monkeypatch, capsys):
    config_path = claude_code.config_dir() / ".claude.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({
        "mcpServers": {
            "sutra": {
                "type": "stdio",
                "command": "/venv/python",
                "args": ["-m", "sutra.mcp"],
            },
            "other": {"type": "stdio", "command": "/bin/other", "args": []},
        },
    }), encoding="utf-8")

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(returncode=1, stdout="No MCP server named sutra.\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert claude_code.uninstall() == 0
    after = json.loads(config_path.read_text(encoding="utf-8"))
    assert "sutra" not in after["mcpServers"]
    assert after["mcpServers"]["other"] == {
        "type": "stdio", "command": "/bin/other", "args": []}
    assert "removed the sutra MCP server from" in capsys.readouterr().out


def test_uninstall_cleans_other_claude_configs_after_cli_remove(
        isolated, monkeypatch, capsys):
    settings_config = claude_code.config_dir() / ".claude.json"
    settings_config.parent.mkdir(parents=True, exist_ok=True)
    settings_config.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    home_config = Path.home() / ".claude.json"
    home_config.parent.mkdir(parents=True, exist_ok=True)
    home_config.write_text(json.dumps({
        "mcpServers": {
            "sutra": {
                "type": "stdio",
                "command": "/venv/python",
                "args": ["-m", "sutra.mcp"],
            },
        },
    }), encoding="utf-8")

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(stdout="Command: /venv/python\nArgs: -m sutra.mcp\n"
                                      "Status: \u2714 Connected\n")
        if args[:2] == ["mcp", "remove"]:
            return _completed(stdout="Removed\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert claude_code.uninstall() == 0
    after = json.loads(home_config.read_text(encoding="utf-8"))
    assert "sutra" not in after["mcpServers"]
    assert "removed the sutra MCP server" in capsys.readouterr().out


def test_uninstall_removes_only_the_hook_and_mcp(isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {"theme": "dark"})
    removed = {"value": False}

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(stdout="Command: /venv/python\nArgs: -m sutra.mcp\n"
                                      "Status: \u2714 Connected\n")
        if args[:2] == ["mcp", "remove"]:
            removed["value"] = True
            return _completed(stdout="Removed\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    monkeypatch.setattr(claude_code, "doctor", lambda **_: {"ok": True})
    assert claude_code.install(python="/venv/python") == 0
    assert claude_code.uninstall(python="/venv/python") == 0
    assert removed["value"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"theme": "dark"}


def test_status_reports_hook_and_mcp_without_writing(isolated, monkeypatch, capsys):
    path = claude_code.settings_path()
    _settings(path, {})

    def fake_run(args, timeout=60):
        if args[:2] == ["mcp", "get"]:
            return _completed(returncode=1, stdout="not found\n")
        raise AssertionError(args)

    _fake_runner(monkeypatch, fake_run)
    assert cli.main(["status", "--json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    claude = next(row for row in rows if row["client"] == "claude")
    assert claude["hook"] is False
    assert claude["mcp"] == "not configured"
    assert claude["automatic"] is False
    assert path.exists()


ROOT = Path(__file__).resolve().parents[1]


def _mcp_config(command, args, env=None):
    path = claude_code.config_dir() / ".claude.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"type": "stdio", "command": command, "args": args}
    entry["env"] = ({"SUTRA_RESTORE_UNSCOPED": "1"} if env is None else env)
    path.write_text(json.dumps({"mcpServers": {"sutra": entry}}), encoding="utf-8")
    return path


def test_doctor_proves_the_real_hook_compresses_and_restores(isolated, monkeypatch):
    """The doctor runs the installed hook and the configured MCP server."""
    command, args = sys.executable, [str(ROOT / "scripts" / "sutra-claude-code-hook.py")]
    document = {}
    assert claude_code.add_hook(document, command, args) is True
    _settings(claude_code.settings_path(), document)
    _mcp_config(sys.executable, [str(ROOT / "scripts" / "sutra-mcp-server.py")])

    monkeypatch.setattr(claude_code, "_run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("doctor must not invoke the Claude CLI")))
    report = claude_code.doctor(hook=(command, args))
    assert report["ok"] is True, report
    assert report["hook"] is True
    assert report["policy_hook"] is True
    assert report["mcp"] == "verified"
    assert report["recovered"] is True
    assert report["original_bytes"] > 24_576
    assert report["compressed_bytes"] < report["original_bytes"]
    assert "compressed and restored" in claude_code.format_doctor(report)


def test_doctor_still_proves_the_hook_while_the_user_mode_is_off(
        isolated, monkeypatch):
    command, args = sys.executable, [str(ROOT / "scripts" / "sutra-claude-code-hook.py")]
    document = {}
    assert claude_code.add_hook(document, command, args) is True
    _settings(claude_code.settings_path(), document)
    _mcp_config(sys.executable, [str(ROOT / "scripts" / "sutra-mcp-server.py")])
    monkeypatch.setenv("SUTRA_MODE", "off")
    monkeypatch.setattr(claude_code, "_run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("doctor must not invoke the Claude CLI")))
    report = claude_code.doctor(hook=(command, args))
    assert report["ok"] is True, report
    assert report["recovered"] is True
    assert report["mcp"] == "verified"


def test_status_and_doctor_do_not_invoke_claude_or_write_its_config(
        isolated, monkeypatch):
    _settings(claude_code.settings_path(), {})
    path = _mcp_config(sys.executable, ["-m", "sutra.mcp"])
    before = path.read_bytes()
    monkeypatch.setattr(claude_code, "_run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("diagnosis must not invoke the Claude CLI")))
    report = claude_code.status()
    assert report["mcp"] == "configured"
    assert path.read_bytes() == before
    assert not list(isolated.glob(".claude.json.backup.*"))


def test_doctor_reports_a_missing_host_even_with_settings(isolated, monkeypatch):
    _settings(claude_code.settings_path(), {})
    monkeypatch.setattr(claude_code, "binary", lambda: None)
    report = claude_code.doctor()
    assert report["status"] == "fail"
    assert report["ok"] is False
    assert "executable is missing" in report["probe"]


def test_doctor_reports_a_missing_hook_without_probing(isolated, monkeypatch):
    _settings(claude_code.settings_path(), {})
    _fake_runner(monkeypatch, lambda arguments, timeout=60: _completed(
        returncode=1, stdout="not found\n"))
    report = claude_code.doctor()
    assert report["ok"] is False
    assert report["hook"] is False
    assert "not installed" in report["probe"]


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_live_claude_rolls_back_when_the_server_cannot_connect(isolated, monkeypatch, capsys):
    """The real CLI is used, but ``/bin/echo`` cannot be an MCP server.

    A written hook with no working recovery path is not a partial success: the
    install must remove both the MCP entry it added and the hook, and say so.
    """
    monkeypatch.setattr(claude_code, "binary", lambda: shutil.which("claude"))
    assert claude_code.install(python="/bin/echo") == 1
    assert not claude_code.settings_path().exists()
    existing, _ = claude_code._mcp_get()
    assert existing is False
    assert "rolled back" in capsys.readouterr().err
