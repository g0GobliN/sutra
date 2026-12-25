"""Doctor proof for the installed OpenCode plugin, not just its file.

The positive case runs the real generated plugin through Node and the real
Python CLI against a temporary store. The negative case is a diff that must
come back byte-identical. Missing/foreign/broken installs must fail without
executing anything untrusted.
"""

import json
import shutil
import sys

import pytest

from conftest import expose_package

from conftest import plugin_module

opencode = plugin_module("opencode")
claude_code = plugin_module("claude_code")
cli = plugin_module("cli")


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    home = tmp_path / "sutra-home"
    assert opencode.install(python=sys.executable, home=home,
                            config_path=config) == 0
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    monkeypatch.setenv("PYTHONPATH", str(library))
    return tmp_path, config, home


def _checks(report):
    return {check["name"]: check for check in report["checks"]}


def test_doctor_passes_roundtrip_and_protected_output(installed):
    root, _, home = installed
    plugin = opencode.plugin_path()
    before = plugin.read_bytes()
    report = opencode.doctor()
    checks = _checks(report)

    assert report["ok"] is True, report
    expected = ("pass" if shutil.which("opencode") and shutil.which("node")
                else "partial")
    assert report["status"] == expected
    assert checks["plugin"]["status"] == "pass"
    assert checks["host"]["status"] == ("pass" if shutil.which("opencode") else "skip")
    assert checks["interpreter"]["status"] == "pass"
    assert checks["cli_roundtrip"]["status"] == "pass"
    assert "compressed and restored" in checks["cli_roundtrip"]["detail"]
    assert checks["protected_output"]["status"] == "pass"
    assert "byte-identical" in checks["protected_output"]["detail"]
    if shutil.which("node"):
        assert checks["plugin_hook"]["status"] == "pass"
        assert "OpenCode contract" in checks["plugin_hook"]["detail"]
    else:
        assert checks["plugin_hook"]["status"] == "skip"
    assert plugin.read_bytes() == before
    assert not (home / "store").exists()


def test_doctor_still_verifies_while_the_user_mode_is_off(
        installed, monkeypatch):
    monkeypatch.setenv("SUTRA_MODE", "off")
    report = opencode.doctor()
    checks = _checks(report)
    assert report["ok"] is True, report
    assert checks["cli_roundtrip"]["status"] == "pass"
    assert checks["protected_output"]["status"] == "pass"


def test_doctor_reports_a_missing_plugin_without_running_anything(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty"))
    report = opencode.doctor(path=tmp_path / "missing.js")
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
    report = opencode.doctor(path=path)
    checks = _checks(report)
    assert report["ok"] is False
    assert checks["plugin"]["status"] == "fail"
    assert "foreign" in report["probe"]
    assert checks["cli_roundtrip"]["status"] == "skip"


@pytest.fixture()
def isolated_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = opencode.plugin_path()
    path.parent.mkdir(parents=True)
    return path


def test_doctor_reports_a_missing_interpreter(tmp_path, monkeypatch):
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert opencode.install(python="/definitely/missing/sutra-python",
                            home=tmp_path / "home", config_path=config) == 0
    report = opencode.doctor()
    checks = _checks(report)
    assert report["ok"] is False
    assert report["status"] == "fail"
    assert checks["interpreter"]["status"] == "fail"
    assert "does not resolve" in checks["interpreter"]["detail"]
    assert checks["cli_roundtrip"]["status"] == "skip"
    assert checks["plugin_hook"]["status"] == "skip"


def test_node_absence_is_skipped_not_a_failure(installed):
    report = opencode.doctor(node="")
    checks = _checks(report)
    assert report["ok"] is True
    assert report["status"] == "partial"
    assert checks["plugin_hook"]["status"] == "skip"
    assert "node" in checks["plugin_hook"]["detail"]
    if shutil.which("opencode") is None:
        assert checks["host"]["status"] == "skip"


def test_cli_doctor_passes_opencode_only(installed, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(claude_code, "binary", lambda: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-empty"))
    assert cli.main(["doctor", "--client", "opencode", "--json"]) == 0
    reports = json.loads(capsys.readouterr().out)
    assert len(reports) == 1
    assert reports[0]["client"] == "opencode"
    assert reports[0]["ok"] is True


def test_doctor_for_openchamber_reports_its_host_and_formatting(installed):
    root, _, _ = installed
    evidence = root / "openchamber" / "preferences.json"
    evidence.parent.mkdir()
    evidence.write_text("{}\n", encoding="utf-8")

    report = opencode.doctor(client="openchamber")
    checks = _checks(report)

    assert report["ok"] is True, report
    assert report["client"] == "openchamber"
    assert checks["host"]["status"] == "pass"
    assert str(evidence) in checks["host"]["detail"]
    assert opencode.format_doctor(report).startswith("openchamber: ")


def test_doctor_for_openchamber_without_host_evidence_is_partial(
        installed, monkeypatch):
    monkeypatch.setattr(opencode, "openchamber_evidence", lambda: None)
    report = opencode.doctor(client="openchamber")
    checks = _checks(report)
    assert report["ok"] is True
    assert report["status"] == "partial"
    assert checks["host"]["status"] == "skip"


def test_cli_doctor_returns_nonzero_for_a_real_failure(tmp_path, monkeypatch, capsys):
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert opencode.install(python="/missing/python",
                            home=tmp_path / "home", config_path=config) == 0
    capsys.readouterr()  # discard the installer's success line
    monkeypatch.setattr(claude_code, "binary", lambda: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-empty"))
    assert cli.main(["doctor", "--client", "opencode", "--json"]) == 1
    reports = json.loads(capsys.readouterr().out)
    assert reports[0]["status"] == "fail"
    assert reports[0]["ok"] is False


def test_doctor_fails_when_an_extra_function_export_breaks_the_loader(installed):
    _, _, _ = installed
    plugin = opencode.plugin_path()
    original = plugin.read_text(encoding="utf-8")
    try:
        plugin.write_text(original.replace(
            "export default SutraPluginDefinition",
            "export { decodeStdout }\nexport default SutraPluginDefinition",
        ), encoding="utf-8")
        report = opencode.doctor()
        checks = _checks(report)
        assert report["ok"] is False
        assert checks["loader"]["status"] == "fail"
        assert "exactly one function" in checks["loader"]["detail"]
        assert checks["plugin_hook"]["status"] == "fail"
    finally:
        plugin.write_text(original, encoding="utf-8")


def test_doctor_fails_when_the_v2_default_definition_is_missing(installed):
    _, _, _ = installed
    plugin = opencode.plugin_path()
    original = plugin.read_text(encoding="utf-8")
    try:
        plugin.write_text(original.replace(
            "export default SutraPluginDefinition", "// omitted default"
        ), encoding="utf-8")
        report = opencode.doctor()
        checks = _checks(report)
        assert report["ok"] is False
        assert checks["loader"]["status"] == "fail"
        assert "default" in checks["loader"]["detail"].lower()
    finally:
        plugin.write_text(original, encoding="utf-8")


def test_doctor_reports_and_install_repairs_a_legacy_plugin_entry(
        installed, monkeypatch, capsys):
    root, config, home = installed
    legacy = opencode.plugin_path(config).as_uri()
    monkeypatch.setenv("SUTRA_OPENCODE_HOME", str(home))
    original = config.read_text(encoding="utf-8")
    config.write_text(original.replace(
        "{\n", "{\n  \"plugin\": [\"file:///tmp/other.js\", "
        + json.dumps(legacy) + "],\n", 1), encoding="utf-8")

    report = opencode.doctor()
    checks = _checks(report)
    assert report["ok"] is False
    assert report["status"] == "fail"
    assert checks["config"]["status"] == "fail"
    assert "sutra install --client opencode" in checks["config"]["detail"]

    capsys.readouterr()
    assert cli.main(["install", "--client", "opencode", "--config",
                     str(config)]) == 0
    repaired = json.loads(config.read_text(encoding="utf-8"))
    assert repaired["plugin"] == ["file:///tmp/other.js"]
    assert "sutra" in repaired["mcp"]
    assert opencode.plugin_path(config).is_file()

    report = opencode.doctor()
    checks = _checks(report)
    assert report["ok"] is True, report
    assert checks["config"]["status"] == "pass"
