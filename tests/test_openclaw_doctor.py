"""Doctor proof for the installed OpenClaw plugin, not just its file.

The positive case runs the real generated plugin through Node and the real
Python CLI against a temporary store. The negative case is a diff that must
come back byte-identical. Missing/foreign/broken installs must fail without
executing anything untrusted.
"""

import json
import os
import shutil
import sys

import pytest

from conftest import expose_package

from conftest import plugin_module

openclaw = plugin_module("openclaw")
claude_code = plugin_module("claude_code")
cli = plugin_module("cli")


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    """Set up isolated OpenClaw config directory using SUTRA_OPENCLAW_CONFIG."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir(parents=True)
    config = config_dir / "openclaw.json"
    config.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    # Add openclaw binary to PATH so shutil.which("openclaw") finds it
    oc_bin = "/tmp/oc-home/node_modules/.bin"
    monkeypatch.setenv("PATH", f"{oc_bin}:{os.environ.get('PATH', '')}")
    home = tmp_path / "sutra-home"
    assert openclaw.install(python=sys.executable, home=home,
                            config_path=config_dir) == 0
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    monkeypatch.setenv("PYTHONPATH", str(library))
    return tmp_path, config_dir, home


def _checks(report):
    return {check["name"]: check for check in report["checks"]}


def test_doctor_passes_roundtrip_and_protected_output(installed):
    root, config_dir, home = installed
    plugin = openclaw.plugin_path(config_dir)
    before = plugin.read_bytes()
    # The production entry point passes the resolved interpreter; calling
    # doctor() without it makes the entry check skip on a host that has node,
    # so the status here would depend on the machine rather than on the plugin.
    report = openclaw.doctor(node=shutil.which("node"))
    checks = _checks(report)

    assert report["ok"] is True, report
    # ``status`` is the report's own summary of its checks: "pass" exactly when
    # none of them was skipped. Assert that relationship and each skip's stated
    # reason, so the test holds on a machine that has the host tools and on one
    # that does not, instead of pinning one machine's answer.
    skipped = sorted(name for name, check in checks.items()
                     if check["status"] == "skip")
    assert report["status"] == ("partial" if skipped else "pass"), (skipped, report)
    assert checks["plugin"]["status"] == "pass"
    assert checks["interpreter"]["status"] == "pass"
    assert checks["cli_roundtrip"]["status"] == "pass"
    assert "compressed and restored" in checks["cli_roundtrip"]["detail"]
    assert checks["protected_output"]["status"] == "pass"
    assert "byte-identical" in checks["protected_output"]["detail"]
    # The two optional checks depend on host tooling. Either they ran, or the
    # check names the tool that is absent - never a silent skip.
    for name, binary in (("host", "openclaw"), ("plugin_hook", "node")):
        check = checks[name]
        assert check["status"] in ("pass", "skip"), check
        if check["status"] == "skip":
            assert binary in check["detail"], check
    if checks["plugin_hook"]["status"] == "pass":
        assert "OpenClaw contract" in checks["plugin_hook"]["detail"]
    assert plugin.read_bytes() == before
    assert not (home / "store").exists()


def test_doctor_still_verifies_while_the_user_mode_is_off(installed, monkeypatch):
    monkeypatch.setenv("SUTRA_MODE", "off")
    report = openclaw.doctor(node=shutil.which("node"))
    checks = _checks(report)
    assert report["ok"] is True, report
    assert checks["cli_roundtrip"]["status"] == "pass"
    assert checks["protected_output"]["status"] == "pass"


def test_doctor_reports_a_missing_plugin_without_running_anything(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(tmp_path / "empty"))
    report = openclaw.doctor(path=tmp_path / "missing.js")
    checks = _checks(report)
    assert report["ok"] is False
    assert report["status"] == "fail"
    assert checks["plugin"]["status"] == "fail"
    assert all(checks[name]["status"] == "skip"
               for name in ("interpreter", "cli_roundtrip", "protected_output",
                            "plugin_hook", "host"))


def test_doctor_refuses_a_foreign_plugin(isolated_plugin, tmp_path):
    path = isolated_plugin
    path.write_text("// another plugin\n", encoding="utf-8")
    report = openclaw.doctor(path=path)
    checks = _checks(report)
    assert report["ok"] is False
    assert checks["plugin"]["status"] == "fail"
    assert "foreign" in report["probe"]
    assert checks["cli_roundtrip"]["status"] == "skip"


@pytest.fixture()
def isolated_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(tmp_path / "openclaw"))
    path = openclaw.plugin_path()
    path.parent.mkdir(parents=True)
    return path


def test_doctor_reports_a_missing_interpreter(tmp_path, monkeypatch):
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir(parents=True)
    config = config_dir / "openclaw.json"
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    assert openclaw.install(python="/definitely/missing/sutra-python",
                            home=tmp_path / "home", config_path=config_dir) == 0
    report = openclaw.doctor()
    checks = _checks(report)
    assert report["ok"] is False
    assert report["status"] == "fail"
    assert checks["interpreter"]["status"] == "fail"
    assert "does not resolve" in checks["interpreter"]["detail"]
    assert checks["cli_roundtrip"]["status"] == "skip"
    assert checks["plugin_hook"]["status"] == "skip"


def test_node_absence_is_skipped_not_a_failure(installed):
    report = openclaw.doctor(node="")
    checks = _checks(report)
    assert report["ok"] is True
    assert report["status"] == "partial"
    assert checks["plugin_hook"]["status"] == "skip"
    assert "node" in checks["plugin_hook"]["detail"]
    if shutil.which("openclaw") is None:
        assert checks["host"]["status"] == "skip"


def test_doctor_reports_a_missing_manifest(installed):
    _root, config_dir, _home = installed
    openclaw.manifest_path(config_dir).unlink()
    report = openclaw.doctor(node=shutil.which("node"))
    checks = _checks(report)
    assert report["ok"] is False
    assert checks["manifest"]["status"] == "fail"
    assert "missing" in checks["manifest"]["detail"]


def test_cli_doctor_passes_openclaw_only(installed, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(claude_code, "binary", lambda: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-empty"))
    assert cli.main(["doctor", "--client", "openclaw", "--json"]) == 0
    reports = json.loads(capsys.readouterr().out)
    assert len(reports) == 1
    assert reports[0]["client"] == "openclaw"
    assert reports[0]["ok"] is True


def test_cli_doctor_returns_nonzero_for_a_real_failure(tmp_path, monkeypatch, capsys):
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir(parents=True)
    config = config_dir / "openclaw.json"
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    assert openclaw.install(python="/missing/python",
                            home=tmp_path / "home", config_path=config_dir) == 0
    capsys.readouterr()  # discard the installer's success line
    monkeypatch.setattr(claude_code, "binary", lambda: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-empty"))
    assert cli.main(["doctor", "--client", "openclaw", "--json"]) == 1
    reports = json.loads(capsys.readouterr().out)
    assert reports[0]["status"] == "fail"
    assert reports[0]["ok"] is False

def test_an_entry_that_loads_without_registering_is_reported(tmp_path):
    node = shutil.which("node")
    if node is None:
        import pytest

        pytest.skip("node is not installed")
    esm = tmp_path / "sutra.js"
    # Marked as generated, so the probe reaches the loader and reports the failure
    # that matters: an ES module loads under import but registers nothing.
    esm.write_text(openclaw.MARKER + "\nexport default { id: 'sutra' }\n",
                   encoding="utf-8")

    check = openclaw._entry_check(esm, node)
    assert check["status"] == "fail", check
    assert "does not declare its contract" in check["detail"]


def test_an_entry_whose_register_throws_is_reported(tmp_path):
    """The shape says nothing about wiring up; the probe runs register itself."""
    node = shutil.which("node")
    if node is None:
        import pytest

        pytest.skip("node is not installed")
    plugin = tmp_path / "sutra.js"
    plugin.write_text(
        openclaw.MARKER + "\nmodule.exports = { id: 'sutra', contracts: { tools: ['sutra_restore'],"
        " agentToolResultMiddleware: ['openclaw'] },"
        " register() { throw new Error('no context') } }\n",
        encoding="utf-8")

    check = openclaw._entry_check(plugin, node)
    assert check["status"] == "fail", check
    assert "register() throws" in check["detail"]


def test_an_entry_that_registers_nothing_is_reported(tmp_path):
    node = shutil.which("node")
    if node is None:
        import pytest

        pytest.skip("node is not installed")
    plugin = tmp_path / "sutra.js"
    plugin.write_text(
        openclaw.MARKER + "\nmodule.exports = { id: 'sutra', contracts: { tools: ['sutra_restore'],"
        " agentToolResultMiddleware: ['openclaw'] },"
        " register() {} }\n",
        encoding="utf-8")

    check = openclaw._entry_check(plugin, node)
    assert check["status"] == "fail", check
    assert "registers nothing" in check["detail"]


def test_a_generated_plugin_loads_under_require(tmp_path):
    node = shutil.which("node")
    if node is None:
        import pytest

        pytest.skip("node is not installed")
    plugin = tmp_path / "sutra.js"
    plugin.write_text(openclaw.render(python="/usr/bin/python3", home=tmp_path / "home"),
                      encoding="utf-8")

    check = openclaw._entry_check(plugin, node)
    assert check["status"] == "pass", check
