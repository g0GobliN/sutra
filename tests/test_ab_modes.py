"""Tests for the per-mode A/B orchestration script.

Hermetic: the module's ``run_command`` seam and ``SUTRA_MODE_FILE`` are
replaced, so no gateway is restarted, no host is started and the operator's
real mode file is never touched. The live probe/restart path is exercised only
through the recorded command list.
"""

from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves a class's module through sys.modules, so register
    # the module before executing it.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


modes = _load("sutra_ab_modes", ROOT / "scripts" / "ab" / "modes.py")


def _completed(command, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        args=list(command), returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture()
def mode_file(tmp_path, monkeypatch):
    path = tmp_path / ".sutra" / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(path))
    return path


def test_parse_modes_keeps_order_and_rejects_unknown_values():
    assert modes.parse_modes("balanced,aggressive,beast") == (
        "balanced", "aggressive", "beast")
    assert modes.parse_modes(" beast, balanced ,beast") == (
        "beast", "balanced")
    with pytest.raises(ValueError):
        modes.parse_modes("balanced,nonsense")
    with pytest.raises(ValueError):
        modes.parse_modes(",")


def test_plan_writes_restarts_probes_then_runs_every_pass(tmp_path):
    out_dir = tmp_path / "live-modes"
    plan = modes.build_plan(("balanced", "beast"), 2, "v3", out_dir)

    assert [step.kind for step in plan] == [
        "mode-file", "restart", "probe", "pass", "pass",
        "mode-file", "restart", "probe", "pass", "pass",
    ]
    passes = [step for step in plan if step.kind == "pass"]
    assert [(step.mode, step.pass_index) for step in passes] == [
        ("balanced", 1), ("balanced", 2), ("beast", 1), ("beast", 2)]
    for step in passes:
        assert step.command[1].replace("\\", "/").endswith("scripts/ab/run.py")
        assert "--host" in step.command and "hermes" in step.command
        assert "--arm" in step.command and "on" in step.command
        assert step.command[step.command.index("--protocol") + 1] == "v3"
        assert step.command[step.command.index("--pass-index") + 1] == str(
            step.pass_index)
        assert step.command[step.command.index("--out") + 1] == str(
            out_dir / step.mode)

    restart = [step for step in plan if step.kind == "restart"][0]
    assert restart.command == ("hermes", "gateway", "restart", "--yes")
    probe = [step for step in plan if step.kind == "probe"][0]
    assert probe.command[:3] == ("hermes", "chat", "-q")
    assert "READY" in probe.command[3]


def test_dry_run_prints_the_plan_and_executes_nothing(
        mode_file, tmp_path, monkeypatch, capsys):
    mode_file.parent.mkdir(parents=True)
    mode_file.write_text("balanced\n", encoding="utf-8")

    def forbidden(command, *, timeout):
        raise AssertionError(f"dry run executed {command!r}")

    monkeypatch.setattr(modes, "run_command", forbidden)
    out_dir = tmp_path / "out"

    rc = modes.main(["--modes", "balanced,beast", "--passes", "2",
                     "--protocol", "v3", "--out", str(out_dir), "--dry-run"])

    assert rc == 0
    text = capsys.readouterr().out
    assert f"out: {out_dir.resolve()}" in text
    assert f"write {mode_file} <- balanced" in text
    assert "hermes gateway restart --yes" in text
    assert "Reply with exactly: READY" in text
    assert "--pass-index 2" in text
    assert str(out_dir.resolve() / "beast") in text
    assert "restore on exit: 'balanced\\n'" in text
    assert mode_file.read_text(encoding="utf-8") == "balanced\n"
    assert not out_dir.exists()


def test_mode_file_write_and_restore_round_trips_exact_bytes(
        mode_file, tmp_path):
    assert modes.read_mode_file(mode_file) is None

    modes.write_mode_file(mode_file, "aggressive")
    assert modes.read_mode_file(mode_file) == "aggressive\n"

    modes.restore_mode_file(mode_file, "off")
    assert modes.read_mode_file(mode_file) == "off"

    modes.restore_mode_file(mode_file, "balanced\n")
    assert modes.read_mode_file(mode_file) == "balanced\n"

    modes.restore_mode_file(mode_file, None)
    assert not mode_file.exists()

    with pytest.raises(ValueError):
        modes.write_mode_file(mode_file, "nonsense")
    assert not mode_file.exists()


def test_a_failed_pass_is_recorded_and_later_state_survives(
        mode_file, tmp_path, monkeypatch, capsys):
    mode_file.parent.mkdir(parents=True)
    mode_file.write_text("off\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    calls = []

    def fake(command, *, timeout):
        calls.append(list(command))
        if command[:3] == ["hermes", "gateway", "restart"]:
            return _completed(command)
        if command[:2] == ["hermes", "chat"]:
            return _completed(command, stdout="READY\n")
        if "--pass-index" in command:
            index = command[command.index("--pass-index") + 1]
            if index == "2":
                return _completed(command, returncode=1,
                                  stderr="runner refused the pass\n")
            return _completed(command, stdout="wrote results file\n")
        if command[:3] == ["hermes", "plugins", "info"]:
            return _completed(command, stdout="Status: enabled\n")
        if command[:3] == ["hermes", "plugins", "enable"]:
            return _completed(command)
        raise AssertionError(f"unexpected command {command!r}")

    monkeypatch.setattr(modes, "run_command", fake)
    report = modes.run_harness(
        ("aggressive",), 2, "v3", out_dir, 60.0)

    passes = [r for r in report.results if r.kind == "pass"]
    assert [(r.pass_index, r.status) for r in passes] == [
        (1, "ok"), (2, "failed")]
    assert "runner refused the pass" in passes[1].detail
    assert report.failures == 1
    assert not report.ok
    # The first pass's record is still in the report and the operator state
    # was restored even though the second pass failed.
    assert mode_file.read_text(encoding="utf-8") == "off\n"
    assert any(c[:3] == ["hermes", "plugins", "enable"] for c in calls)
    assert "mode aggressive: pass 1 ok" in capsys.readouterr().out


def test_an_absent_mode_file_is_removed_again_on_exit(
        mode_file, tmp_path, monkeypatch):

    def fake(command, *, timeout):
        if command[:2] == ["hermes", "chat"]:
            return _completed(command, stdout="READY\n")
        return _completed(command)

    monkeypatch.setattr(modes, "run_command", fake)
    report = modes.run_harness(
        ("balanced",), 1, "v3", tmp_path / "out", 60.0)

    assert report.ok
    assert not mode_file.exists()


def test_a_mode_that_never_becomes_ready_is_recorded_and_the_next_runs(
        mode_file, tmp_path, monkeypatch):
    monkeypatch.setattr(modes, "PROBE_RETRY_DELAY_S", 0)
    probe_modes = []

    def fake(command, *, timeout):
        if command[:2] == ["hermes", "chat"]:
            current = mode_file.read_text(encoding="utf-8").strip()
            probe_modes.append(current)
            if current == "balanced":
                return _completed(command, stdout="still starting\n")
            return _completed(command, stdout="READY\n")
        return _completed(command)

    monkeypatch.setattr(modes, "run_command", fake)
    report = modes.run_harness(
        ("balanced", "aggressive"), 1, "v3", tmp_path / "out", 60.0)

    probes = [r for r in report.results if r.kind == "probe"]
    assert len(probes) == 1
    assert probes[0].mode == "balanced"
    assert probes[0].status == "failed"
    assert probe_modes.count("balanced") == modes.PROBE_ATTEMPTS
    assert probe_modes.count("aggressive") == 1
    passes = [r for r in report.results if r.kind == "pass"]
    assert [(r.mode, r.status) for r in passes] == [("aggressive", "ok")]
    assert report.failures == 1
    assert not mode_file.exists()


def test_cleanup_restores_a_plugin_that_was_disabled(mode_file, tmp_path,
        monkeypatch):
    """A run must not enable a plugin the operator had switched off."""
    mode_file.parent.mkdir(parents=True)
    mode_file.write_text("off\n", encoding="utf-8")
    calls = []

    def fake(command, *, timeout):
        calls.append(list(command))
        if command[:3] == ["hermes", "plugins", "info"]:
            return _completed(command, stdout="Status: disabled\n")
        if command[:3] == ["hermes", "plugins", "disable"]:
            return _completed(command)
        if command[:3] == ["hermes", "gateway", "restart"]:
            return _completed(command)
        if command[:2] == ["hermes", "chat"]:
            return _completed(command, stdout="READY\n")
        if "--pass-index" in command:
            return _completed(command, stdout="wrote results file\n")
        raise AssertionError(f"unexpected command {command!r}")

    monkeypatch.setattr(modes, "run_command", fake)
    modes.run_harness(("off",), 1, "v3", tmp_path / "out", 60.0)
    assert ["hermes", "plugins", "disable", "sutra"] in calls
    assert ["hermes", "plugins", "enable", "sutra"] not in calls
