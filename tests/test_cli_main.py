"""The ``sutra`` console command surface exposed by ``cli.main()``.

``install``, ``uninstall``, ``doctor``, ``detect`` and ``status`` run in
process. The client adapters they call are replaced with in-memory fakes, so
no real agent binary, user config directory or network call is involved.
``compress``/``restore``/``config`` go through scripts/sutra-cli.py and are
covered by tests/test_cli_adapter.py.
"""

import json
import os
import sys
import types
from pathlib import Path

import pytest

from conftest import plugin_module

cli = plugin_module("cli")
installer = plugin_module("installer")

PACKAGE = "sutra_plugin"
CLIENTS = ("claude_code", "hermes", "codex", "opencode", "openclaw", "dsh")


@pytest.fixture(autouse=True)
def _isolated_cli_home(tmp_path, monkeypatch):
    """Keep install/status/detect tests away from real host configs on PATH/HOME."""
    home = tmp_path / "user-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.delenv("SUTRA_OPENCODE_CONFIG", raising=False)
    yield home


def test_cli_tests_use_an_isolated_home(_isolated_cli_home):
    """The temporary home and XDG paths are what the CLI tests see."""
    assert Path.home() == _isolated_cli_home
    assert Path(os.environ["XDG_CONFIG_HOME"]) == _isolated_cli_home / ".config"
    assert Path(os.environ["XDG_DATA_HOME"]) == _isolated_cli_home / ".local" / "share"
    assert Path(os.environ["XDG_CACHE_HOME"]) == _isolated_cli_home / ".cache"


def _fake_client_module(name, *, binary=False):
    here = Path.home() / ".sutra-fake"
    return types.SimpleNamespace(
        binary=lambda: binary,
        settings_path=lambda: here / f"{name}-settings.json",
        config_path=lambda: here / f"{name}-config.json",
        plugin_dir=lambda: here / "plugins",
        plugin_path=lambda config_path=None: here / "plugins" / "sutra.js",
        default_home=lambda: here,
        configured=lambda config_path=None: False,
        install=lambda dry_run=False, **_kwargs: 0,
        uninstall=lambda dry_run=False, **_kwargs: 0,
        doctor=lambda **_kwargs: {"client": name, "status": "not-installed"},
        status=lambda: {"client": name},
        bundle_dir=lambda home=None: here / "sutra-host",
        home=lambda explicit=None: here,
        BUNDLE_FILES=("package.json", "cordis.patch.yml", "index.js"),
    )


def _install_fakes(monkeypatch, present=()):
    """Replace every client adapter module with an in-memory fake.

    Function bodies inside cli.py re-import their adapters with
    ``from . import <name>``, which resolves through the package object's
    attributes (set by cli.py's own top-level import), so both the package
    attribute and ``sys.modules`` entry must be replaced. cli.py also binds
    ``openclaw`` as a module global from its top-level import, so that
    binding is replaced as well.
    """
    package = sys.modules[PACKAGE]
    fakes = {
        name: _fake_client_module(name, binary=name in present)
        for name in CLIENTS
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(package, name, fake, raising=False)
        monkeypatch.setitem(sys.modules, f"{PACKAGE}.{name}", fake)
    monkeypatch.setattr(cli, "openclaw", fakes["openclaw"])
    monkeypatch.setattr(cli, "dsh", fakes["dsh"])
    real_which = installer.shutil.which
    monkeypatch.setattr(
        installer.shutil, "which",
        lambda name, *a, **k: None if name == "dsh" else real_which(name, *a, **k),
    )
    discovery_fake = types.SimpleNamespace(detect=lambda clients=None: [])
    monkeypatch.setattr(package, "discovery", discovery_fake, raising=False)
    monkeypatch.setitem(
        sys.modules, f"{PACKAGE}.discovery", discovery_fake,
    )


def test_version_prints_version_and_exits_zero(capsys):
    assert cli.main(["--version"]) == 0
    out = capsys.readouterr().out
    assert "sutra" in out and cli.__version__ in out


def test_help_prints_usage_and_bare_sutra_prints_plain_dashboard(capsys,
                                                                 monkeypatch,
                                                                 tmp_path):
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "usage:" in out.lower() and "install" in out
    # In a non-TTY test capture, bare `sutra` falls back to the plain
    # dashboard instead of waiting for keys.
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "== Dashboard ==" in out and "== Doctor ==" in out
    assert "usage:" not in out.lower()


def test_bare_sutra_routes_tui_flags_and_removed_tui_subcommand(capsys,
                                                                 monkeypatch):
    seen = []
    tui_module = plugin_module("tui")
    monkeypatch.setattr(tui_module, "main",
                        lambda argv=None, prog="sutra": seen.append(
                            (list(argv or []), prog)) or 0)
    for argv in ([], ["--plain"], ["--json"], ["--no-color"],
                 ["--dry-run"], ["--theme", "light"], ["--theme=light"],
                 ["--ascii"], ["--accessible"]):
        assert cli.main(argv) == 0
        assert seen[-1] == (list(argv), "sutra")
    assert cli.main(["tui"]) == 2
    assert "unknown command" in capsys.readouterr().err
    assert cli.main(["--bogus"]) == 2
    assert "unknown command" in capsys.readouterr().err
    assert cli.main(["--json", "status"]) == 2
    assert "unknown command" in capsys.readouterr().err
    assert cli.main(["--version"]) == 0
    assert "sutra" in capsys.readouterr().out


def test_unknown_command_exits_two(capsys):
    assert cli.main(["frobnicate"]) == 2
    assert "unknown command" in capsys.readouterr().err


def test_script_commands_receive_the_full_argv(monkeypatch):
    seen = []
    monkeypatch.setattr(
        cli.runner, "run_script",
        lambda script, argv, **kwargs: seen.append((script, list(argv))) or 0)
    assert cli._main(["compress", "--tool", "x"]) == 0
    assert cli._main(["restore", "--id", "su_x"]) == 0
    assert seen == [
        ("sutra-cli.py", ["compress", "--tool", "x"]),
        ("sutra-cli.py", ["restore", "--id", "su_x"]),
    ]


def test_install_with_no_detected_client_exits_one_and_explains(
    monkeypatch, capsys, tmp_path,
):
    _install_fakes(monkeypatch)
    # ``_install_fakes`` leaves every real binary visible except ``dsh``, so the
    # test would fail on any machine that happens to have a host installed. Hide
    # them all by pointing PATH at an empty directory.
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli.main(["install", "--dry-run"]) == 1
    err = capsys.readouterr().err
    assert "no supported client detected" in err


def test_dry_run_summary_says_what_would_happen():
    assert cli._dry_run_label("claude=not configured") == "claude=would configure"
    assert cli._dry_run_label("opencode=hook-only") == "opencode=would add MCP"
    assert cli._dry_run_label("codex=configured") == "codex=configured"


def test_install_required_client_not_installed_fails(monkeypatch, capsys):
    _install_fakes(monkeypatch, present=("claude_code",))
    assert cli.main(["install", "--client", "codex"]) == 1
    assert "codex is not installed" in capsys.readouterr().err


def test_install_required_client_that_is_installed_succeeds(
    monkeypatch, capsys,
):
    _install_fakes(monkeypatch, present=("claude_code",))
    assert cli.main(["install", "--client", "claude", "--dry-run"]) == 0
    assert "dry-run summary" in capsys.readouterr().out


def test_install_json_with_custom_config_is_one_configured_document(tmp_path, capsys):
    config = tmp_path / "opencode.json"
    config.write_text('{"theme": "dark"}', encoding="utf-8")

    assert cli.main([
        "install", "--client", "opencode", "--config", str(config), "--json",
    ]) == 0

    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "success"
    assert data["skipped"] == 0
    assert data["integrated_clients"] == ["opencode: configured"]


def test_install_summary_uses_the_explicit_opencode_config(tmp_path, capsys):
    config = tmp_path / "opencode.json"
    config.write_text('{"theme": "dark"}', encoding="utf-8")

    assert cli.main([
        "install", "--client", "opencode", "--config", str(config),
    ]) == 0

    assert "opencode=configured" in capsys.readouterr().out


def test_install_opencode_dry_run_writes_nothing(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    assert cli.main(["install", "--client", "opencode", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "no OpenCode config found" in out
    assert "dry run would skip the MCP recovery entry" in out
    assert not Path.home().joinpath(".config", "opencode", "opencode.json").exists()


def test_install_opencode_with_existing_config_dry_run_changes_nothing(
    monkeypatch, capsys, tmp_path,
):
    _install_fakes(monkeypatch)
    config = tmp_path / "opencode.json"
    config.write_text('{"foo": 1}', encoding="utf-8")
    assert cli.main(
        ["install", "--client", "opencode", "--config", str(config), "--dry-run"],
    ) == 0
    assert "dry run" in capsys.readouterr().out
    assert config.read_text(encoding="utf-8") == '{"foo": 1}'


def test_install_all_dry_run_succeeds_without_real_clients(
    monkeypatch, capsys,
):
    _install_fakes(monkeypatch)
    assert cli.main(["install", "--all", "--dry-run"]) == 0
    assert "dry-run summary" in capsys.readouterr().out


def test_uninstall_opencode_dry_run_writes_nothing(monkeypatch):
    _install_fakes(monkeypatch)
    assert cli.main(["uninstall", "--client", "opencode", "--dry-run"]) == 0


def test_detect_json_is_read_only(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    assert cli.main(["detect", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["read_only"] is True
    assert data["clients"] == []


def test_doctor_json_reports_not_installed_clients_without_failing(
    monkeypatch, capsys,
):
    _install_fakes(monkeypatch)
    assert cli.main(["doctor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list)
    assert all(report["status"] == "not-installed" for report in data)


def test_status_json_returns_one_when_nothing_is_configured(
    monkeypatch, capsys,
):
    _install_fakes(monkeypatch)
    assert cli.main(["status", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list)
    assert data[0]["mcp"] == "not configured"


def test_install_explains_a_detected_client_without_an_adapter(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    assert cli.main(["install", "--client", "cursor"]) == 1
    output = capsys.readouterr()
    assert "no SUTRA installer" in output.err
    assert "MCP-only" in output.err
    assert "docs/guides/automatic-install.md" in output.err


def test_uninstall_of_a_manual_client_is_an_honest_noop(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    assert cli.main(["uninstall", "--client", "windsurf"]) == 0
    assert "nothing to uninstall" in capsys.readouterr().out


def test_doctor_explains_a_manual_client_without_failing(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    assert cli.main(["doctor", "--client", "cursor", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["status"] == "manual"
    assert data[0]["tier"] == "mcp-only"


def test_install_json_counts_skipped_clients_separately(monkeypatch, capsys):
    def operation(client, args, *, required):
        return 0

    monkeypatch.setattr(cli, "_install_one", operation)
    monkeypatch.setattr(cli, "_rows", lambda: [])
    args = types.SimpleNamespace(client=["hermes", "claude"], config=None,
                                 dry_run=False, all=False, json=True)
    assert cli._apply("install", args) == 0
    data = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert data["status"] == "partial"
    assert data["success"] == 0
    assert data["skipped"] == 2
    assert data["integrated_clients"] == ["hermes: skipped", "claude: skipped"]


def test_detect_does_not_offer_install_for_a_manual_only_client(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    package = sys.modules[PACKAGE]
    monkeypatch.setattr(package, "discovery", types.SimpleNamespace(
        detect=lambda clients=None: [{"client": "cursor", "installed": True}],
        format_detect=lambda rows: "cursor detected"), raising=False)
    assert cli.main(["detect"]) == 0
    output = capsys.readouterr().out
    assert "MCP-only" in output
    assert "install --all" not in output


def test_detect_counts_only_installed_clients_as_detected(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    package = sys.modules[PACKAGE]
    monkeypatch.setattr(package, "discovery", types.SimpleNamespace(
        detect=lambda clients=None: [
            {"client": "cursor", "installed": True},
            {"client": "codex", "installed": False},
        ],
        format_detect=lambda rows: "detection table"), raising=False)
    assert cli.main(["detect"]) == 0
    output = capsys.readouterr().out
    assert "Steps skipped: 1/2" in output
    assert "cursor: detected" in output
    assert "codex: not detected" in output


def test_detect_with_nothing_installed_does_not_suggest_installing(
    monkeypatch, capsys,
):
    _install_fakes(monkeypatch)
    package = sys.modules[PACKAGE]
    monkeypatch.setattr(package, "discovery", types.SimpleNamespace(
        detect=lambda clients=None: [{"client": "openclaw", "installed": False,
                                      "evidence": []}],
        format_detect=lambda rows: "detection table"), raising=False)
    assert cli.main(["detect"]) == 0
    output = capsys.readouterr().out
    assert "No supported clients detected" in output
    assert "install --all" not in output


def test_status_prints_a_present_dsh_row_with_its_own_fields(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_rows", lambda: [{
        "client": "dsh",
        "status": "pass",
        "profile": "desktop",
        "copy": "current",
        "attached": True,
        "preset": "wired",
        "binary": "/usr/bin/dsh",
        "files": ["package.json", "cordis.patch.yml", "index.js"],
        "problems": [],
    }])
    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert "dsh: binary=yes status=pass profile=desktop copy=current " \
           "attached=yes preset=wired" in output
    assert "opencode:" not in output
    assert "dsh: configured" in output


def test_status_does_not_call_an_unconfigured_client_a_failure(monkeypatch, capsys):
    _install_fakes(monkeypatch)
    assert cli.main(["status"]) == 1
    output = capsys.readouterr().out
    assert "opencode: not configured" in output
    assert "Steps failed" not in output
    assert "Action required" not in output


def test_doctor_with_no_integrations_does_not_claim_everything_is_healthy(
    monkeypatch, capsys,
):
    _install_fakes(monkeypatch)
    assert cli.main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "No automatic integration is installed" in output
    assert "All probed clients are healthy" not in output
    assert "Action required" not in output
