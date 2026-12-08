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
    here = Path.home() / ".sutra-fake"
    plugin = here / "plugins" / "sutra.js"

    def install(dry_run=False, **_kwargs):
        if not dry_run:
            plugin.parent.mkdir(parents=True, exist_ok=True)
            plugin.write_text("// sutra fake plugin\n", encoding="utf-8")
        return 0

    def doctor(**_kwargs):
        if binary or plugin.exists():
            return {"client": name, "status": "ok", "ok": True,
                    "automatic": bool(binary)}
        return {"client": name, "status": "not-installed", "ok": True,
                "automatic": False, "probe": "client is not installed"}

    return types.SimpleNamespace(
        binary=lambda: binary,
        settings_path=lambda: here / f"{name}-settings.json",
        config_path=lambda: here / f"{name}-config.json",
        plugin_dir=lambda: here / "plugins",
        plugin_path=lambda config_path=None: plugin,
        default_home=lambda: here,
        configured=lambda config_path=None: installed,
        install=install,
        uninstall=lambda dry_run=False, **_kwargs: 0,
        doctor=doctor,
        status=lambda: {"client": name},
        bundle_dir=lambda home=None: here / "sutra-host",
        home=lambda explicit=None: here,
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
    """Isolate HOME/PATH so nothing touches the real home directory."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))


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


def test_setup_yes_installs_and_doctor_reports_ok(monkeypatch, capsys, tmp_path):
    _hermetic(monkeypatch, tmp_path)
    _install_fakes(monkeypatch, present=("opencode",))
    config = tmp_path / ".config" / "opencode" / "opencode.jsonc"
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
