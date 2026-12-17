"""Behavior of the bootstrap installers around automatic agent wiring.

The scripts are exercised against a stubbed virtual environment so the tests
prove invocation order, opt-out flags and failure tolerance without touching a
real interpreter, package index or agent configuration.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="bootstrapper behavior tests use POSIX stub executables",
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SH = ROOT / "scripts" / "install.sh"
INSTALL_PS1 = ROOT / "scripts" / "install.ps1"

PYTHON_STUB = """#!/usr/bin/env bash
if [ "$1" = "--version" ]; then
    echo "Python 3.13.0"
    exit 0
fi
if [ "$1" = "-c" ]; then
    echo "3.13"
    exit 0
fi
exit 0
"""

VENV_PYTHON_STUB = """#!/usr/bin/env bash
printf '%s\\n' "python $*" >> "$FAKE_LOG"
exit 0
"""

SUTRA_STUB = """#!/usr/bin/env bash
printf '%s\\n' "sutra $*" >> "$FAKE_LOG"
if [ "$1" = "--version" ]; then
    echo "sutra 0.0.0"
    exit 0
fi
if [ "$1" = "install" ]; then
    if [ -n "${FAKE_INSTALL_OUTPUT:-}" ]; then
        printf '%s\\n' "$FAKE_INSTALL_OUTPUT"
    fi
    exit "${FAKE_INSTALL_EXIT:-0}"
fi
exit 0
"""


def _write_executable(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def stub_env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    scripts = tmp_path / "bin"
    scripts.mkdir()
    python = scripts / "fake-python"
    _write_executable(python, PYTHON_STUB)

    venv = tmp_path / "venv"
    venv_bin = venv / "bin"
    venv_bin.mkdir(parents=True)
    _write_executable(venv_bin / "python", VENV_PYTHON_STUB)
    _write_executable(venv_bin / "sutra", SUTRA_STUB)

    log = tmp_path / "calls.log"
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "SUTRA_VENV": str(venv),
        "SUTRA_PYTHON": str(python),
        "FAKE_LOG": str(log),
    }
    return env, venv, log


def _run_sh(args, env):
    return subprocess.run(
        ["bash", str(INSTALL_SH), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(log: pathlib.Path) -> list[str]:
    if not log.exists():
        return []
    return log.read_text(encoding="utf-8").splitlines()


def test_install_sh_wires_detected_hosts_after_version_check(stub_env):
    env, _venv, log = stub_env
    result = _run_sh([], env)
    assert result.returncode == 0, result.stderr
    calls = _calls(log)
    assert "sutra --version" in calls
    assert calls[-1] == "sutra install"
    assert calls.index("sutra --version") < calls.index("sutra install")
    assert "wiring detected agent hosts" in result.stdout
    assert "wired automatically" in result.stdout
    assert "sutra doctor" in result.stdout


def test_install_sh_no_integrations_flag_skips_wiring(stub_env):
    env, _venv, log = stub_env
    result = _run_sh(["--no-integrations"], env)
    assert result.returncode == 0, result.stderr
    calls = _calls(log)
    assert "sutra --version" in calls
    assert "sutra install" not in calls
    assert "Agent wiring was skipped" in result.stdout


def test_install_sh_no_integrations_env_skips_wiring(stub_env):
    env, _venv, log = stub_env
    env["SUTRA_NO_INTEGRATIONS"] = "1"
    result = _run_sh([], env)
    assert result.returncode == 0, result.stderr
    assert "sutra install" not in _calls(log)
    assert "Agent wiring was skipped" in result.stdout


def test_install_sh_dry_run_reports_wiring_without_invoking_it(stub_env):
    env, _venv, log = stub_env
    result = _run_sh(["--dry-run"], env)
    assert result.returncode == 0, result.stderr
    assert not log.exists()
    assert "would wire detected agent hosts" in result.stdout
    assert "dry run; nothing was written" in result.stdout

    opt_out = _run_sh(["--dry-run", "--no-integrations"], env)
    assert opt_out.returncode == 0, opt_out.stderr
    assert "would skip agent wiring" in opt_out.stdout


def test_install_sh_no_clients_exit_does_not_abort(stub_env):
    env, _venv, log = stub_env
    env["FAKE_INSTALL_EXIT"] = "1"
    env["FAKE_INSTALL_OUTPUT"] = "no supported client detected; name one with --client"
    result = _run_sh([], env)
    assert result.returncode == 0, result.stderr
    assert "sutra install" in _calls(log)
    assert "no supported agent host was detected" in result.stderr
    assert "sutra: installed." in result.stdout
    assert "/sutra install" in result.stderr


def test_install_sh_adapter_failure_does_not_abort(stub_env):
    env, _venv, log = stub_env
    env["FAKE_INSTALL_EXIT"] = "1"
    env["FAKE_INSTALL_OUTPUT"] = "claude install failed: broken adapter"
    result = _run_sh([], env)
    assert result.returncode == 0, result.stderr
    assert "sutra install" in _calls(log)
    assert "exited with status 1" in result.stderr
    assert "some integrations may not be configured" in result.stderr
    assert "sutra: installed." in result.stdout


@pytest.fixture
def stub_ps_env(tmp_path):
    if shutil.which("pwsh") is None:
        pytest.skip("pwsh not available")
    home = tmp_path / "home"
    home.mkdir()
    scripts = tmp_path / "bin"
    scripts.mkdir()
    python = scripts / "fake-python"
    _write_executable(python, PYTHON_STUB)

    venv = tmp_path / "venv"
    venv_scripts = venv / "Scripts"
    venv_scripts.mkdir(parents=True)
    _write_executable(venv_scripts / "python.exe", VENV_PYTHON_STUB)
    _write_executable(venv_scripts / "sutra.exe", SUTRA_STUB)

    log = tmp_path / "calls.log"
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "SUTRA_VENV": str(venv),
        "SUTRA_PYTHON": str(python),
        "FAKE_LOG": str(log),
    }
    return env, venv, log


def _run_ps(args, env):
    return subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(INSTALL_PS1), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_install_ps1_wires_hosts_and_tolerates_failure(stub_ps_env):
    env, _venv, log = stub_ps_env
    result = _run_ps(["-Venv", env["SUTRA_VENV"]], env)
    assert result.returncode == 0, result.stderr
    calls = _calls(log)
    assert "sutra --version" in calls
    assert calls[-1] == "sutra install"
    assert "wired automatically" in result.stdout

    log.unlink()
    env["FAKE_INSTALL_EXIT"] = "1"
    env["FAKE_INSTALL_OUTPUT"] = "no supported client detected; name one with --client"
    failed = _run_ps(["-Venv", env["SUTRA_VENV"]], env)
    assert failed.returncode == 0, failed.stderr
    assert "sutra install" in _calls(log)
    assert "no supported agent host was detected" in failed.stdout + failed.stderr
    assert "sutra: installed." in failed.stdout


def test_install_ps1_opt_out_and_dry_run(stub_ps_env):
    env, _venv, log = stub_ps_env
    result = _run_ps(["-Venv", env["SUTRA_VENV"], "-NoIntegrations"], env)
    assert result.returncode == 0, result.stderr
    assert "sutra install" not in _calls(log)
    assert "Agent wiring was skipped" in result.stdout

    log.unlink()
    env["SUTRA_NO_INTEGRATIONS"] = "1"
    result = _run_ps(["-Venv", env["SUTRA_VENV"]], env)
    assert result.returncode == 0, result.stderr
    assert "sutra install" not in _calls(log)

    log.unlink()
    env.pop("SUTRA_NO_INTEGRATIONS")
    dry = _run_ps(["-Venv", env["SUTRA_VENV"], "-DryRun"], env)
    assert dry.returncode == 0, dry.stderr
    assert not log.exists()
    assert "would wire detected agent hosts" in dry.stdout
    dry_opt_out = _run_ps(
        ["-Venv", env["SUTRA_VENV"], "-DryRun", "-NoIntegrations"], env)
    assert dry_opt_out.returncode == 0, dry_opt_out.stderr
    assert "would skip agent wiring" in dry_opt_out.stdout
