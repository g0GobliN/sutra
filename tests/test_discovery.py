"""Read-only client discovery: evidence, capability tiers and no writes.

The probes are deterministic in these tests; version subprocesses are replaced
so the suite neither depends on the developer's installed hosts nor lets a host
binary mutate a temporary home.
"""

import json
import types

import pytest

from conftest import plugin_module

discovery = plugin_module("discovery")
cli = plugin_module("cli")


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Path.expanduser uses USERPROFILE on Windows; keep the fixture isolated
    # from the runner's real profile there too.
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("SUTRA_OPENCODE_CONFIG", raising=False)
    monkeypatch.delenv("SUTRA_OPENCLAW_CONFIG", raising=False)
    monkeypatch.delenv("SUTRA_OPENCLAW_HOME", raising=False)
    monkeypatch.delenv("DSH_HOME", raising=False)
    monkeypatch.delenv("DSH_PROFILE", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(discovery.shutil, "which", lambda _name: None)
    monkeypatch.setattr(discovery, "_probe_version", lambda _path: ("9.9.9", None))
    return tmp_path, home, xdg


def test_empty_known_directories_are_not_evidence(isolated):
    root, home, xdg = isolated
    for relative in (".hermes", ".cursor", ".codex", ".claude", ".openclaw"):
        (home / relative).mkdir()
    for relative in ("devin", "opencode", "openchamber", "hermes", "cursor", "codex"):
        (xdg / relative).mkdir()

    rows = discovery.detect()
    assert not any(row["installed"] for row in rows)
    assert all(row["tier"] == "not installed" for row in rows)
    assert all(row["automatic"] is False for row in rows)
    assert all(row["evidence"] == [] for row in rows)


def test_executable_is_concrete_evidence_with_a_parsed_version(isolated, monkeypatch):
    root, _, _ = isolated
    executable = root / "bin" / "claude"
    executable.parent.mkdir()
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(discovery, "_executable", lambda *names: str(executable))
    monkeypatch.setattr(discovery, "_probe_version",
                        lambda _path: ("2.1.316", None))

    rows = discovery.detect(["claude"])
    assert len(rows) == 1
    row = rows[0]
    assert row["client"] == "claude"
    assert row["installed"] is True
    assert row["tier"] == "automatic"
    assert row["automatic"] is True
    assert row["version"] == "2.1.316"
    assert row["version_error"] is None
    assert row["executable"] == str(executable)
    assert row["evidence"] == [f"executable {executable} (2.1.316)"]


def test_config_file_is_evidence_but_not_an_automatic_claim(isolated):
    root, home, _ = isolated
    mcp = home / ".cursor" / "mcp.json"
    mcp.parent.mkdir(parents=True)
    mcp.write_text("{}\n", encoding="utf-8")

    row = discovery.detect(["cursor"])[0]
    assert row["installed"] is True
    assert row["tier"] == "mcp-only"
    assert row["automatic"] is False
    assert row["mechanism"].startswith("MCP server")
    assert row["config"] == str(mcp)
    assert row["evidence"] == [f"config {mcp}"]


def test_hermes_config_yields_automatic_tier_without_a_binary(isolated):
    root, home, _ = isolated
    config = home / ".hermes" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("plugins: []\n", encoding="utf-8")

    row = discovery.detect(["hermes"])[0]
    assert row["installed"] is True
    assert row["tier"] == "automatic"
    assert row["automatic"] is True
    assert row["config"] == str(config)
    assert row["executable"] is None


def test_openclaw_config_naming_the_plugin_is_evidence_without_a_binary(isolated):
    root, home, _ = isolated
    config = home / ".openclaw" / "openclaw.json"
    config.parent.mkdir(parents=True)
    plugin = home / ".openclaw" / "plugins" / "sutra.js"
    # json.dumps, not an f-string: a Windows path needs escaped backslashes.
    config.write_text(
        json.dumps({"plugins": {"load": {"paths": [str(plugin)]},
                                "allow": ["sutra"]}}) + "\n",
        encoding="utf-8")

    row = discovery.detect(["openclaw"])[0]
    assert row["installed"] is True
    assert row["tier"] == "automatic"
    assert row["automatic"] is True
    assert row["config"] == str(config)
    assert row["evidence"] == [f"config {config}"]
    assert row["mechanism"].startswith("generated ")


def test_an_openclaw_config_that_does_not_name_sutra_is_not_evidence(isolated):
    root, home, _ = isolated
    config = home / ".openclaw" / "openclaw.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"theme": "dark"}\n', encoding="utf-8")

    row = discovery.detect(["openclaw"])[0]
    assert row["installed"] is False, row
    assert row["config"] is None, row


def test_an_openclaw_config_that_cannot_be_parsed_is_still_evidence(isolated):
    """A config SUTRA cannot read is a host it cannot inspect, not an absent one."""
    root, home, _ = isolated
    config = home / ".openclaw" / "openclaw.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"plugins": ', encoding="utf-8")

    row = discovery.detect(["openclaw"])[0]
    assert row["installed"] is True, row
    assert row["config"] == str(config)


def test_openclaw_generated_plugin_is_evidence_before_the_host_exists(isolated):
    root, home, _ = isolated
    plugin = home / ".openclaw" / "plugins" / "sutra.js"
    plugin.parent.mkdir(parents=True)
    plugin.write_text("// Generated by sutra install for OpenClaw.\n",
                      encoding="utf-8")

    row = discovery.detect(["openclaw"])[0]
    assert row["installed"] is True
    assert row["automatic"] is True
    assert row["executable"] is None
    assert row["config"] == str(plugin)
    assert row["evidence"] == [f"config {plugin}"]


def test_a_failing_probe_is_not_reported_as_a_version(monkeypatch):
    output = ("node:internal/modules/cjs/loader:1459\n"
              "Error: Cannot find module 'claude'\n"
              "Node.js v24.14.0\n")
    monkeypatch.setattr(
        discovery.subprocess, "run",
        lambda *_a, **_k: types.SimpleNamespace(
            returncode=1, stdout="", stderr=output))

    version, error = discovery._probe_version("/usr/bin/claude")
    assert version is None
    assert error.startswith("version probe exited with status 1")
    assert "loader" not in (version or "")
    assert "24.14.0" not in (version or "")


def test_a_version_is_found_after_other_output(monkeypatch):
    monkeypatch.setattr(
        discovery.subprocess, "run",
        lambda *_a, **_k: types.SimpleNamespace(
            returncode=0, stdout="warning: update available\nclaude 2.1.316\n",
            stderr=""))

    assert discovery._probe_version("/usr/bin/claude") == ("2.1.316", None)


def test_output_without_a_version_is_reported_as_an_error(monkeypatch):
    monkeypatch.setattr(
        discovery.subprocess, "run",
        lambda *_a, **_k: types.SimpleNamespace(
            returncode=0, stdout="Claude Code\n", stderr=""))

    version, error = discovery._probe_version("/usr/bin/claude")
    assert version is None
    assert error == "version probe printed no version: Claude Code"


def test_a_failed_version_probe_does_not_hide_an_installed_binary(isolated, monkeypatch):
    root, _, _ = isolated
    monkeypatch.setattr(discovery, "_executable", lambda *names: "/usr/bin/codex")
    monkeypatch.setattr(discovery, "_probe_version",
                        lambda _path: (None, "version probe timed out"))

    row = discovery.detect(["codex"])[0]
    assert row["installed"] is True
    assert row["tier"] == "mcp-only"
    assert row["version"] is None
    assert row["version_error"] == "version probe timed out"
    assert "version probe timed out" in row["evidence"][0]


def test_cli_json_is_a_read_only_envelope_with_client_filter(isolated, capsys):
    root, home, _ = isolated
    mcp = home / ".cursor" / "mcp.json"
    mcp.parent.mkdir(parents=True)
    mcp.write_text("{}\n", encoding="utf-8")

    assert cli.main(["detect", "--json", "--client", "cursor"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["read_only"] is True
    assert len(payload["clients"]) == 1
    assert payload["clients"][0]["client"] == "cursor"
    assert payload["clients"][0]["tier"] == "mcp-only"

    assert cli.main(["detect", "--client", "opencode"]) == 0
    output = capsys.readouterr().out
    assert "opencode" in output
    assert "not installed" in output
    assert "mechanism=none" in output

    assert cli.main(["detect", "--client", "openclaw"]) == 0
    assert "openclaw" in capsys.readouterr().out


def test_detect_never_writes_or_mutates_configuration(isolated, capsys):
    root, home, xdg = isolated
    config = home / ".cursor" / "mcp.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"mcpServers": {"existing": {}}}\n', encoding="utf-8")
    opencode_config = xdg / "opencode" / "opencode.json"
    opencode_config.parent.mkdir(parents=True)
    opencode_config.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")

    def snapshot():
        return {
            str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mode)
            for path in sorted(root.rglob("*")) if path.is_file()
        }

    before = snapshot()
    assert discovery.detect()
    assert cli.main(["detect"]) == 0
    assert cli.main(["detect", "--json"]) == 0
    capsys.readouterr()
    after = snapshot()
    assert after == before
    assert not list(home.rglob("*.bak-*"))
    assert not list(xdg.rglob("*.bak-*"))


def test_openchamber_config_is_detected_as_automatic(isolated):
    root, home, xdg = isolated
    config = xdg / "openchamber" / "preferences.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}\n", encoding="utf-8")

    row = discovery.detect(["openchamber"])[0]
    assert row["installed"] is True
    assert row["tier"] == "automatic"
    assert row["automatic"] is True
    assert row["config"] == str(config)
    assert "OpenChamber" in row["mechanism"]


def test_openchamber_generated_plugin_is_detected_before_the_host_exists(isolated):
    root, home, xdg = isolated
    config = xdg / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}\n", encoding="utf-8")
    plugin = xdg / "opencode" / "plugins" / "sutra.js"
    plugin.parent.mkdir(parents=True)
    plugin.write_text("// Generated by sutra install for OpenCode.\n",
                      encoding="utf-8")

    row = discovery.detect(["openchamber"])[0]
    assert row["installed"] is True
    assert row["automatic"] is True
    assert row["config"] == str(plugin)


def test_dsh_profile_config_is_detected_as_automatic(isolated):
    root, home, _ = isolated
    manifest = home / ".dsh" / "profiles" / "desktop" / "package.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"dependencies": {}}\n', encoding="utf-8")

    row = discovery.detect(["dsh"])[0]
    assert row["installed"] is True
    assert row["tier"] == "automatic"
    assert row["automatic"] is True
    assert "post-execute" in row["mechanism"]
    assert row["config"] == str(manifest)
    assert row["evidence"] == [f"config {manifest}"]


def test_detect_accepts_dsh_on_the_cli(isolated, capsys):
    assert cli.main(["detect", "--client", "dsh"]) == 0
    assert "dsh" in capsys.readouterr().out


def test_openclaw_mechanism_names_the_hooks_it_registers(isolated):
    row = discovery.detect(["openclaw"])[0]
    mechanism = discovery._AUTOMATIC["openclaw"]
    assert "agentToolResultMiddleware" in mechanism
    assert "manifest/contracts" in mechanism
    assert "tool.execute.after" not in mechanism
    assert row["client"] == "openclaw"
