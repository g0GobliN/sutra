"""The installer edits a client's config without owning it.

OpenCode's config may be JSONC: a real one carries comments and other servers.
These tests pin the two properties that matter: the `sutra` entry is added or
removed, and every other byte of the file survives.
"""

import json
import pathlib
import sys
import types

import pytest

from conftest import plugin_module

installer = plugin_module("installer")
jsonc = plugin_module("jsonc")
cli = plugin_module("cli")

PYTHON = sys.executable or "python3"


JSON_CONFIG = """{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "example-mcp": {
      "type": "local",
      "command": ["/usr/local/bin/example-mcp"],
      "enabled": true
    }
  }
}
"""

JSONC_CONFIG = """{
  // OpenCode reads JSONC; this comment must survive an install.
  "$schema": "https://opencode.ai/config.json",
  "provider": {"openai": {"options": {"baseURL": "http://127.0.0.1:8787/v1"}}},
  "mcp": {
    /* another server, with a comment of its own */
    "github": {
      "type": "local",
      "command": ["npx", "-y", "@modelcontextprotocol/server-github"],
      "enabled": true,
      "environment": {"GITHUB_PERSONAL_ACCESS_TOKEN": "{env:GITHUB_TOKEN}"}
    },
    "filesystem": {
      "type": "local",
      "command": ["npx", "-y", "@modelcontextprotocol/server-filesystem", "/home"],
      "enabled": true
    }
  }
}
"""


def test_install_adds_one_entry_and_keeps_the_rest_parseable(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_text(JSON_CONFIG, encoding="utf-8")
    updated, changed = jsonc.with_entry(JSON_CONFIG, PYTHON)
    assert changed
    path.write_text(updated, encoding="utf-8")

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["mcp"]["sutra"] == {
        "type": "local",
        "command": [PYTHON, "-m", "sutra.mcp"],
        "enabled": True,
        "environment": {"SUTRA_RESTORE_UNSCOPED": "1"},
    }
    assert document["mcp"]["example-mcp"]["command"] == ["/usr/local/bin/example-mcp"]
    assert document["$schema"] == "https://opencode.ai/config.json"


def test_install_preserves_jsonc_comments_and_neighbours():
    updated, changed = jsonc.with_entry(JSONC_CONFIG, PYTHON)
    assert changed
    assert "// OpenCode reads JSONC; this comment must survive an install." in updated
    assert "/* another server, with a comment of its own */" in updated
    assert '"GITHUB_PERSONAL_ACCESS_TOKEN": "{env:GITHUB_TOKEN}"' in updated
    assert '"sutra": {' in updated
    # the new entry is inside "mcp", not appended after the document
    assert updated.index('"sutra"') < updated.rindex("}")


def test_installing_twice_changes_nothing():
    once, changed = jsonc.with_entry(JSON_CONFIG, PYTHON)
    assert changed
    twice, changed_again = jsonc.with_entry(once, PYTHON)
    assert not changed_again
    assert twice == once


def test_install_creates_the_mcp_block_when_absent():
    source = '{\n  "theme": "dark"\n}\n'
    updated, changed = jsonc.with_entry(source, PYTHON)
    assert changed
    document = json.loads(updated)
    assert document["theme"] == "dark"
    assert document["mcp"]["sutra"]["command"][-1] == "sutra.mcp"


def test_a_different_existing_entry_is_refused_not_overwritten():
    source = json.dumps({"mcp": {"sutra": {"type": "local",
                                          "command": ["other"], "enabled": True}}})
    with pytest.raises(ValueError, match="uninstall"):
        jsonc.with_entry(source, PYTHON)


def test_uninstall_removes_only_sutra_and_leaves_valid_json():
    installed, _ = jsonc.with_entry(JSON_CONFIG, PYTHON)
    updated, changed = jsonc.without_entry(installed)
    assert changed
    document = json.loads(updated)
    assert "sutra" not in document["mcp"]
    assert "example-mcp" in document["mcp"]


def test_uninstall_keeps_a_jsonc_comment_intact():
    installed, _ = jsonc.with_entry(JSONC_CONFIG, PYTHON)
    updated, changed = jsonc.without_entry(installed)
    assert changed
    assert "// OpenCode reads JSONC; this comment must survive an install." in updated
    assert '"sutra"' not in updated
    assert '"github"' in updated and '"filesystem"' in updated


def test_uninstall_when_absent_is_a_no_op():
    _, changed = jsonc.without_entry(JSON_CONFIG)
    assert not changed


def test_a_dry_run_writes_nothing(tmp_path, capsys):
    path = tmp_path / "opencode.jsonc"
    path.write_text(JSONC_CONFIG, encoding="utf-8")
    before = path.read_bytes()
    code = cli.main(["install", "--config", str(path), "--dry-run"])
    assert code == 0
    assert path.read_bytes() == before
    assert "dry run" in capsys.readouterr().out
    assert not list(tmp_path.glob("*.bak-*"))


def test_a_real_install_writes_a_backup_and_is_idempotent(tmp_path, capsys):
    path = tmp_path / "opencode.json"
    path.write_text(JSON_CONFIG, encoding="utf-8")
    assert cli.main(["install", "--config", str(path)]) == 0
    assert list(tmp_path.glob("opencode.json.bak-*"))
    assert cli.main(["install", "--config", str(path)]) == 0
    assert "nothing to do" in capsys.readouterr().out
    assert len(list(tmp_path.glob("opencode.json.bak-*"))) == 1


COMMENTED_TAIL_CONFIG = """{
  "mcp": {
    "other": { "type": "local", "command": ["x"] } // keep this note
  }
}
"""

TRAILING_COMMA_CONFIG = """{
  "mcp": {
    "other": { "type": "local", "command": ["x"] },
  }
}
"""

PLAIN_TAIL_CONFIG = """{
  "mcp": {
    "other": { "type": "local", "command": ["x"] }
  }
}
"""


def test_a_comment_after_the_last_member_stays_with_that_member():
    updated, changed = jsonc.with_entry(COMMENTED_TAIL_CONFIG, PYTHON)
    assert changed
    # The note belongs to `other`; it must not migrate onto the new entry's brace.
    assert ('"other": { "type": "local", "command": ["x"] }, // keep this note'
            in updated)
    assert "} // keep this note" not in updated
    restored, changed = jsonc.without_entry(updated)
    assert changed
    assert restored == COMMENTED_TAIL_CONFIG


def test_a_trailing_comma_is_preserved_only_where_it_existed():
    # The comma shape was JSONC before the install and stays JSONC after it:
    # the comma is carried past the new entry, not dropped and not duplicated.
    updated, changed = jsonc.with_entry(TRAILING_COMMA_CONFIG, PYTHON)
    assert changed
    with pytest.raises(json.JSONDecodeError):
        json.loads(updated)
    restored, changed = jsonc.without_entry(updated)
    assert changed
    assert restored == TRAILING_COMMA_CONFIG

    # The plain shape was strict JSON before the install and stays strict after;
    # no comma is invented, and uninstall restores it byte for byte too.
    plain, changed = jsonc.with_entry(PLAIN_TAIL_CONFIG, PYTHON)
    assert changed
    assert set(json.loads(plain)["mcp"]) == {"other", "sutra"}
    restored_plain, changed = jsonc.without_entry(plain)
    assert changed
    assert restored_plain == PLAIN_TAIL_CONFIG


def test_crlf_config_round_trips_without_rewriting_line_endings(tmp_path):
    path = tmp_path / "opencode.json"
    source = (b'{\r\n  "theme": "dark",\r\n  "mcp": {}\r\n}\r\n')
    path.write_bytes(source)
    assert cli.main(["install", "--config", str(path)]) == 0
    installed = path.read_bytes()
    assert b"\r\n" in installed
    assert b"\n" not in installed.replace(b"\r\n", b"")
    assert cli.main(["uninstall", "--config", str(path)]) == 0
    assert path.read_bytes() == source


def test_two_writes_in_one_second_do_not_overwrite_the_earlier_backup(tmp_path, monkeypatch):
    path = tmp_path / "opencode.json"
    path.write_text(JSON_CONFIG, encoding="utf-8")
    frozen = types.SimpleNamespace(strftime=lambda _format: "20260101T000000")
    monkeypatch.setattr(installer, "time", frozen)
    assert cli.main(["install", "--config", str(path)]) == 0
    assert cli.main(["uninstall", "--config", str(path)]) == 0
    backups = sorted(tmp_path.glob("opencode.json.bak-*"))
    assert len(backups) == 2
    assert backups[0].read_text(encoding="utf-8") == JSON_CONFIG
    assert '"sutra"' in backups[1].read_text(encoding="utf-8")


def test_config_discovery_prefers_jsonc_and_honours_the_override(tmp_path, monkeypatch):
    base = tmp_path / "opencode"
    base.mkdir()
    (base / "opencode.json").write_text("{}", encoding="utf-8")
    (base / "opencode.jsonc").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert installer.opencode_config().name == "opencode.jsonc"
    assert installer.opencode_config(str(tmp_path / "given.json")).name == "given.json"


def test_one_adapter_exception_does_not_stop_the_next(monkeypatch, capsys):
    calls = []

    def operation(client, args, *, required):
        calls.append(client)
        if client == "claude":
            raise RuntimeError("broken adapter")
        return 0

    monkeypatch.setattr(cli, "_install_one", operation)
    monkeypatch.setattr(cli, "_rows", lambda: [])
    args = types.SimpleNamespace(client=["claude", "hermes"], config=None,
                                 dry_run=True, all=False)
    assert cli._apply("install", args) == 1
    assert calls == ["claude", "hermes"]
    output = capsys.readouterr()
    assert "claude install failed" in output.err
    assert "RuntimeError: broken adapter" in output.err
    assert "claude=failed" in output.out
    assert "hermes=skipped" in output.out


def test_uninstall_reports_a_removal_not_a_registration(tmp_path, capsys):
    path = tmp_path / "opencode.json"
    path.write_text(JSON_CONFIG, encoding="utf-8")
    assert installer.install(path) == 0
    capsys.readouterr()
    assert installer.uninstall(path) == 0
    output = capsys.readouterr().out
    assert "Removed sutra MCP entry" in output
    assert "Registered" not in output
    assert "SUTRA UNINSTALLATION REPORT" in output


def test_piped_install_does_not_auto_emit_machine_json(tmp_path, capsys):
    path = tmp_path / "opencode.json"
    path.write_text(JSON_CONFIG, encoding="utf-8")

    assert installer.install(path) == 0

    output = capsys.readouterr().out
    assert '"integrated_clients"' not in output
    assert "SUTRA INSTALLATION REPORT" in output


def test_the_package_declares_its_console_entry_points():
    import tomllib
    root = pathlib.Path(__file__).resolve().parent.parent
    document = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert document["project"]["scripts"] == {
        "sutra": "sutra.cli:main",
        "sutra-mcp": "sutra.mcp:main",
        "sutra-hook": "sutra.hook:main",
    }
    # PyPI's `sutra` is an unrelated 0.2.2 package (KWR-Water/sutra), so the
    # distribution cannot use that name; the import package and commands stay
    # `sutra`.
    assert document["project"]["name"] == "sutra-agent"


OLD_SUTRA_CONFIG = """{
  // Keep this comment and the other server untouched on upgrade.
  "mcp": {
    "example-mcp": {
      "type": "local",
      "command": ["/usr/local/bin/example-mcp"],
      "enabled": true
    },
    "sutra": {
      "type": "local",
      "command": [__PYTHON__, "-m", "sutra.mcp"],
      "enabled": true
    }
  }
}
""".replace("__PYTHON__", json.dumps(PYTHON))


def test_upgrade_adds_the_restore_env_to_an_existing_sutra_entry():
    updated, changed = jsonc.with_entry(OLD_SUTRA_CONFIG, PYTHON)
    assert changed
    assert "// Keep this comment and the other server untouched on upgrade." in updated
    assert '"example-mcp": {\n      "type": "local",' in updated
    document = json.loads(updated.replace(
        "  // Keep this comment and the other server untouched on upgrade.\n", ""))
    assert document["mcp"]["sutra"]["environment"] == {
        "SUTRA_RESTORE_UNSCOPED": "1"}
    assert document["mcp"]["sutra"]["command"] == [
        PYTHON, "-m", "sutra.mcp"]
    assert document["mcp"]["example-mcp"]["command"] == [
        "/usr/local/bin/example-mcp"]
    again, changed_again = jsonc.with_entry(updated, PYTHON)
    assert not changed_again
    assert again == updated


def test_upgrade_keeps_other_environment_variables_on_sutra_entry():
    source = json.dumps({
        "mcp": {
            "mine": {"type": "local", "command": ["/bin/mine"]},
            "sutra": {
                "type": "local",
                "command": [PYTHON, "-m", "sutra.mcp"],
                "enabled": True,
                "environment": {"MY_FLAG": "keep", "SUTRA_RESTORE_UNSCOPED": "0"},
            },
        },
    }, indent=2)
    updated, changed = jsonc.with_entry(source, PYTHON)
    assert changed
    document = json.loads(updated)
    assert document["mcp"]["sutra"]["environment"] == {
        "MY_FLAG": "keep", "SUTRA_RESTORE_UNSCOPED": "1"}
    assert document["mcp"]["mine"] == {"type": "local", "command": ["/bin/mine"]}


def test_cli_install_refreshes_an_older_sutra_entry_and_is_idempotent(
        tmp_path, capsys):
    path = tmp_path / "opencode.jsonc"
    path.write_text(OLD_SUTRA_CONFIG, encoding="utf-8")
    assert cli.main(["install", "--config", str(path), "--dry-run"]) == 0
    assert path.read_text(encoding="utf-8") == OLD_SUTRA_CONFIG

    assert cli.main(["install", "--config", str(path)]) == 0
    updated = path.read_text(encoding="utf-8")
    assert '"SUTRA_RESTORE_UNSCOPED": "1"' in updated
    assert "// Keep this comment and the other server untouched on upgrade." in updated
    assert '"example-mcp"' in updated
    assert len(list(tmp_path.glob("opencode.jsonc.bak-*"))) == 1

    capsys.readouterr()
    before = path.read_bytes()
    assert cli.main(["install", "--config", str(path)]) == 0
    assert path.read_bytes() == before
    assert "nothing to do" in capsys.readouterr().out
    assert len(list(tmp_path.glob("opencode.jsonc.bak-*"))) == 1


LEGACY_CONFIG_PATH = "/home/user/.config/opencode/opencode.jsonc"
LEGACY_PLUGIN_URI = "file:///home/user/.config/opencode/plugins/sutra.js"
LEGACY_PLUGIN_CONFIG = f"""{{
  // user comment
  "plugin": [
    "file:///opt/other/plugins/other.js",
    "{LEGACY_PLUGIN_URI}"
  ],
  "theme": "dark"
}}
"""


def test_install_removes_a_legacy_sutra_plugin_file_entry():
    updated, changed = jsonc.without_legacy_sutra_plugin(
        LEGACY_PLUGIN_CONFIG, LEGACY_CONFIG_PATH)
    assert changed
    assert "// user comment" in updated
    document = json.loads(updated.replace("  // user comment\n", ""))
    assert document["plugin"] == ["file:///opt/other/plugins/other.js"]
    assert jsonc.legacy_sutra_plugin_entries(
        LEGACY_PLUGIN_CONFIG, LEGACY_CONFIG_PATH) == [LEGACY_PLUGIN_URI]
    again, changed_again = jsonc.without_legacy_sutra_plugin(
        updated, LEGACY_CONFIG_PATH)
    assert not changed_again and again == updated


def test_legacy_plugin_entry_detection_is_limited_to_the_config_plugin_file():
    source = json.dumps({"plugin": [
        "opencode-mem@3.1.1",
        "file:///home/user/.config/opencode/plugins/sutra",
        "./plugins/other.js",
        "./plugins/sutra.js",
        LEGACY_PLUGIN_URI,
        "/other/project/plugins/sutra.js",
    ]})
    assert jsonc.legacy_sutra_plugin_entries(source, LEGACY_CONFIG_PATH) == [
        "./plugins/sutra.js",
        LEGACY_PLUGIN_URI,
    ]


def test_removed_legacy_entry_takes_its_comments_and_leaves_shared_ones():
    source = f"""{{
  // config note
  "plugin": [
    "file:///opt/other/plugins/other.js",
    // legacy note
    "{LEGACY_PLUGIN_URI}", // trailing legacy note
  ],
  "theme": "dark"
}}
"""
    updated, changed = jsonc.without_legacy_sutra_plugin(
        source, LEGACY_CONFIG_PATH)
    assert changed
    assert "legacy note" not in updated
    assert "trailing legacy note" not in updated
    assert "// config note" in updated
    document = json.loads(updated.replace("  // config note\n", ""))
    assert document == {
        "plugin": ["file:///opt/other/plugins/other.js"],
        "theme": "dark",
    }


def test_removed_last_entry_with_a_trailing_comma_leaves_no_stray_comma():
    source = (
        '{"plugin": ["other", "' + LEGACY_PLUGIN_URI
        + '", /* legacy note */\n  ]}')
    updated, changed = jsonc.without_legacy_sutra_plugin(
        source, LEGACY_CONFIG_PATH)
    assert changed
    assert "legacy note" not in updated
    assert json.loads(updated) == {"plugin": ["other"]}
    assert ",]" not in updated.replace(" ", "").replace("\n", "")


def test_legacy_entry_trailing_same_line_comment_is_removed():
    source = (
        '{"plugin": ["other", "' + LEGACY_PLUGIN_URI
        + '", // legacy note\n "next"]}')
    updated, changed = jsonc.without_legacy_sutra_plugin(
        source, LEGACY_CONFIG_PATH)
    assert changed
    assert "legacy note" not in updated
    assert json.loads(updated)["plugin"] == ["other", "next"]


def test_non_string_plugin_members_are_preserved():
    source = json.dumps({"plugin": [
        LEGACY_PLUGIN_URI, {"name": "x"}, ["nested"], 3, "other",
    ]})
    updated, changed = jsonc.without_legacy_sutra_plugin(
        source, LEGACY_CONFIG_PATH)
    assert changed
    assert json.loads(updated) == {
        "plugin": [{"name": "x"}, ["nested"], 3, "other"]}


def test_cli_install_repairs_a_legacy_plugin_entry_and_keeps_other_plugins(
        tmp_path, capsys):
    path = tmp_path / "opencode.jsonc"
    legacy = (tmp_path / "plugins" / "sutra.js").as_uri()
    path.write_text(
        '{\n  // user comment\n  "plugin": [\n'
        '    "file:///opt/other/plugins/other.js",\n'
        f"    {json.dumps(legacy)}\n"
        '  ],\n  "theme": "dark"\n}\n', encoding="utf-8")
    assert cli.main(["install", "--config", str(path)]) == 0
    output = capsys.readouterr().out
    assert "removed legacy SUTRA file entry" in output
    assert list(tmp_path.glob("opencode.jsonc.bak-*"))
    document = json.loads(
        path.read_text(encoding="utf-8").replace("  // user comment\n", ""))
    assert document["plugin"] == ["file:///opt/other/plugins/other.js"]
    assert document["theme"] == "dark"
    assert document["mcp"]["sutra"]["command"][-1] == "sutra.mcp"
    assert "// user comment" in path.read_text(encoding="utf-8")
