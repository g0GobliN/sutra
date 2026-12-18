"""``sutra setup``: detect supported hosts, install each adapter, verify.

The client adapters are replaced with in-memory fakes, so no real agent
binary, user config directory, or network call is involved. ``cli.main`` is
called in-process, exactly as tests/test_cli_main.py does.
"""

import json
import sys
import types
from pathlib import Path

from conftest import plugin_module

cli = plugin_module("cli")
installer = plugin_module("installer")

PACKAGE = "sutra_plugin"
CLIENTS = ("claude_code", "hermes", "codex", "opencode", "openclaw", "dsh")


def _fake_client_module(name, *, binary=False, installed=False):
    def _here():
        # Resolve lazily so the fake follows the (hermetically patched)
        # environment rather than a path captured at fixture time.
        return Path.home() / ".sutra-fake"

    def install(dry_run=False, **_kwargs):
        plugin = _here() / "plugins" / "sutra.js"
        if not dry_run:
            plugin.parent.mkdir(parents=True, exist_ok=True)
            plugin.write_text("// sutra fake plugin\n", encoding="utf-8")
        return 0

    def doctor(**_kwargs):
        plugin = _here() / "plugins" / "sutra.js"
        if binary or plugin.exists():
            return {"client": name, "status": "ok", "ok": True,
                    "automatic": bool(binary)}
        return {"client": name, "status": "not-installed", "ok": True,
                "automatic": False, "probe": "client is not installed"}

    return types.SimpleNamespace(
        binary=lambda: binary,
        settings_path=lambda: _here() / f"{name}-settings.json",
        config_path=lambda: _here() / f"{name}-config.json",
        plugin_dir=lambda: _here() / "plugins",
        plugin_path=lambda config_path=None: _here() / "plugins" / "sutra.js",
        default_home=lambda: _here(),
        configured=lambda config_path=None: installed,
        install=install,
        uninstall=lambda dry_run=False, **_kwargs: 0,
        doctor=doctor,
        status=lambda: {"client": name},
        bundle_dir=lambda home=None: _here() / "sutra-host",
        home=lambda explicit=None: _here(),
        BUNDLE_FILES=("package.json", "cordis.patch.yml", "index.js"),
    )


def _install_fakes(monkeypatch, present=()):
    """Replace every client adapter module with an in-memory fake.

    Mirrors tests/test_cli_main.py::_install_fakes: cli.py re-imports its
    adapters with ``from . import <name>``, so both the package attribute and
    ``sys.modules`` entry must be replaced.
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


def _hermetic(monkeypatch, tmp_path):
    """Isolate HOME/PATH and every path input the adapters read.

    Setting HOME alone is not enough: installer.opencode_config() prefers
    XDG_CONFIG_HOME over ~/.config, and Path.home() on Windows ignores HOME
    and reads USERPROFILE/HOMEDRIVE+HOMEPATH instead. Clear them all so
    nothing leaks into the developer's real config directories and the test
    follows the same precedence the code does regardless of platform.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    # Windows uses USERPROFILE (or HOMEDRIVE+HOMEPATH) for Path.home().
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOMEDRIVE", str(tmp_path.drive or "C:"))
    monkeypatch.setenv("HOMEPATH", "\\")
    for name in (
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "SUTRA_OPENCODE_CONFIG",
        "SUTRA_OPENCODE_HOME",
        "SUTRA_OPENCLAW_CONFIG",
        "SUTRA_OPENCLAW_HOME",
        "HERMES_HOME",
        "CODEX_HOME",
        "DSH_HOME",
        "DSH_PROFILE",
        "CLAUDE_CONFIG_DIR",
    ):
        monkeypatch.delenv(name, raising=False)


def test_setup_with_no_detected_client_exits_nonzero_and_explains(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: [])

    assert cli.main(["setup"]) == 1
    err = capsys.readouterr().err
    assert "no supported client detected" in err
    assert "--client" in err


def test_setup_dry_run_json_reports_detected_client_and_writes_nothing(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main(["setup", "--dry-run", "--json"]) == 0

    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["command"] == "setup"
    assert data["dry_run"] is True
    assert data["status"] == "partial"
    assert data["message"] == "dry run: nothing was written"
    assert data["clients"] == ["opencode"]
    assert data["results"][0]["client"] == "opencode"
    assert data["results"][0]["installed"] is False

    # Stdout is exactly one JSON object and nothing on disk changed.
    assert out.count("\n") == 1
    assert not (tmp_path / ".sutra").exists()
    assert not (tmp_path / ".config").exists()


def test_setup_all_includes_dsh_excludes_manual_clients(
    monkeypatch, capsys, tmp_path,
):
    # --all runs every client in installer.CLIENTS (which includes dsh) and
    # never the manual-only clients (cursor, windsurf).
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)

    assert cli.main(["setup", "--all", "--dry-run", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["clients"] == list(installer.CLIENTS)
    assert "dsh" in data["clients"]
    assert "cursor" not in data["clients"]
    assert "windsurf" not in data["clients"]
    assert data["dry_run"] is True
    assert data["status"] == "partial"
    assert data["results"][0]["client"] in installer.CLIENTS


def test_setup_yes_installs_and_doctor_reports_ok(monkeypatch, capsys, tmp_path):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch, present=("opencode",))
    # Compute the config path through the product's own resolver so the test
    # follows the same precedence (HOME/.config/opencode once XDG_CONFIG_HOME
    # is cleared) that the installer code uses.
    config = installer.opencode_config()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('{}', encoding="utf-8")
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main(["setup", "--client", "opencode", "--yes", "--json"]) == 0

    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok"
    assert data["results"][0]["installed"] is True
    assert data["results"][0]["doctor"]["status"] == "ok"

    # The installer really wrote the MCP entry into the config file.
    assert installer.opencode_configured(config)
    # And the adapter's install really ran (it writes the plugin).
    assert (tmp_path / ".sutra-fake" / "plugins" / "sutra.js").is_file()


def test_setup_respects_xdg_config_home(monkeypatch, capsys, tmp_path):
    """Regression: with XDG_CONFIG_HOME set (CI condition), setup still
    installs into the resolver's chosen config and asserts pass.

    Reproduces the GitHub Actions failure where XDG_CONFIG_HOME was set but
    the test asserted against ~/.config/opencode/opencode.jsonc instead of
    $XDG_CONFIG_HOME/opencode/opencode.jsonc.
    """
    _hermetic(monkeypatch, tmp_path)
    xdg = tmp_path / "xdg" / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    _install_fakes(monkeypatch, present=("opencode",))
    # Even though HOME points at tmp_path, opencode_config() must prefer
    # XDG_CONFIG_HOME.
    config = installer.opencode_config()
    assert config.parent == xdg / "opencode"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('{}', encoding="utf-8")
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main(["setup", "--client", "opencode", "--yes", "--json"]) == 0

    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok"
    assert data["results"][0]["installed"] is True
    # The entry landed in XDG_CONFIG_HOME, not ~/.config.
    assert installer.opencode_configured(config)
    assert not (tmp_path / ".config" / "opencode" / "opencode.jsonc").exists()


def test_setup_json_is_exactly_one_object(monkeypatch, capsys, tmp_path):
    _install_fakes(monkeypatch)
    _hermetic(monkeypatch, tmp_path)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["hermes"])

    assert cli.main(["setup", "--dry-run", "--json"]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1
    json.loads(lines[0])


def test_setup_never_prompts_when_stdin_is_not_a_tty(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    def raise_if_prompted(*_args, **_kwargs):
        raise RuntimeError("setup prompted on a non-TTY stdin")

    monkeypatch.setattr("builtins.input", raise_if_prompted)

    assert cli.main(["setup", "--dry-run"]) == 0
    capsys.readouterr()  # consume any output


def test_setup_with_a_manual_client_explains_instead_of_installing(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)

    assert cli.main(["setup", "--client", "cursor"]) == 1
    err = capsys.readouterr().err
    assert "no SUTRA installer" in err
    assert "MCP-only" in err


def test_setup_dsh_doctor_report_is_non_empty(monkeypatch, capsys, tmp_path):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["dsh"])

    # Simulate dsh.doctor()'s real shape: a report WITHOUT a "client" key
    # (dsh.doctor() returns {"status":..., "bundle":..., ...}). _doctor must
    # setdefault the client name so _setup's lookup can match it.
    real_dsh_shape = {"status": "fail", "bundle": "...", "problems": []}
    monkeypatch.setattr(cli.dsh, "doctor", lambda **_kwargs: dict(real_dsh_shape))
    # dsh is on PATH in this environment, so _doctor detects it; make the
    # fake look configured so the simulated doctor is exercised.
    monkeypatch.setattr(cli.dsh, "configured", lambda: True)

    assert cli.main(["setup", "--client", "dsh", "--dry-run", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    report = data["results"][0]["doctor"]
    # The doctor field must be a non-null, non-empty object matched by name,
    # and setup must not count an unverifiable client as done.
    assert report
    assert report["client"] == "dsh"
    assert report["status"] == "fail"
    assert data["results"][0]["installed"] is False


def test_setup_healthy_doctor_report_counts_as_installed(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    # Simulate a healthy doctor report: ok: True + status "ok".
    def fake_doctor(as_json=False, clients=None):
        if as_json:
            print(json.dumps([{"client": "opencode", "ok": True, "status": "ok"}]))
        return 0

    monkeypatch.setattr(cli, "_doctor", fake_doctor)
    assert cli.main(["setup", "--client", "opencode", "--yes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok"
    assert data["results"][0]["installed"] is True
    assert data["results"][0]["doctor"]["status"] == "ok"


def test_setup_ok_status_without_ok_key_is_installed(
    monkeypatch, capsys, tmp_path,
):
    # Regression for cli.py: a doctor report {"status": "ok"} with NO "ok"
    # key must still count as installed. _doctor normalizes ok from status.
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    def fake_doctor(as_json=False, clients=None):
        if as_json:
            print(json.dumps([{"client": "opencode", "status": "ok"}]))
        return 0

    monkeypatch.setattr(cli, "_doctor", fake_doctor)
    assert cli.main(["setup", "--client", "opencode", "--yes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok"
    assert data["results"][0]["installed"] is True
    assert data["results"][0]["doctor"]["status"] == "ok"


def test_setup_missing_doctor_report_is_not_ok(monkeypatch, capsys, tmp_path):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    # Simulate a doctor that ran but reported nothing for the selected client.
    def fake_doctor(as_json=False, clients=None):
        if as_json:
            print("[]")
        return 0

    monkeypatch.setattr(cli, "_doctor", fake_doctor)
    # Without --dry-run, an unverifiable client is non-ok: non-zero exit.
    assert cli.main(["setup", "--client", "opencode", "--yes"]) != 0


def _healthy_doctor(monkeypatch, client="opencode"):
    def fake_doctor(as_json=False, clients=None, out_reports=None):
        reports = [{"client": client, "ok": True, "status": "ok"}]
        if out_reports is not None:
            out_reports.extend(reports)
        if as_json:
            print(json.dumps(reports))
        return 0

    monkeypatch.setattr(cli, "_doctor", fake_doctor)


def test_setup_recommends_balanced_without_writing_a_mode_file(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    _healthy_doctor(monkeypatch)
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main(["setup", "--client", "opencode", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "optimization mode: balanced" in out
    assert "recommended default: balanced" in out
    assert "sutra mode aggressive|beast|off" in out
    assert not mode_file.exists()


def test_setup_mode_flag_writes_the_mode_file_after_success(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    _healthy_doctor(monkeypatch)
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main([
        "setup", "--client", "opencode", "--yes", "--mode", "aggressive",
    ]) == 0
    out = capsys.readouterr().out
    assert mode_file.read_text(encoding="utf-8").strip() == "aggressive"
    assert f"mode aggressive written to {mode_file}" in out
    assert "recommended default: balanced" in out
    assert plugin_module("config").resolve().mode == "aggressive"


def test_setup_mode_dry_run_writes_nothing_and_json_reports_mode(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main([
        "setup", "--client", "opencode", "--dry-run",
        "--mode", "aggressive", "--json",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["dry_run"] is True
    mode = data["mode"]
    assert mode["current"] == "balanced"
    assert mode["recommended"] == "balanced"
    assert mode["selected"] == "aggressive"
    assert mode["written"] is None
    assert "sutra mode aggressive|beast|off" in mode["change_with"]
    assert not mode_file.exists()


def test_setup_mode_json_reports_written_path(monkeypatch, capsys, tmp_path):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    _healthy_doctor(monkeypatch)
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main([
        "setup", "--client", "opencode", "--yes",
        "--mode", "beast", "--json",
    ]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "ok"
    assert data["mode"]["selected"] == "beast"
    assert data["mode"]["written"] == str(mode_file)
    assert data["mode"]["current"] == "beast"
    assert data["mode"]["recommended"] == "balanced"
    assert mode_file.read_text(encoding="utf-8").strip() == "beast"


def test_setup_dry_run_reports_would_configure_without_error_report(
    monkeypatch, capsys, tmp_path,
):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch)
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])

    assert cli.main(["setup", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "setup summary: opencode=would configure" in out
    assert "opencode=skipped" not in out
    assert "Installation completed with" not in out
    assert "Steps failed" not in out
    assert not (tmp_path / ".sutra").exists()
    assert not (tmp_path / ".config").exists()
