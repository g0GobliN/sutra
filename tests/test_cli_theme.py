"""Shared SUTRA theme: palette contract, CLI TTY rendering and plain fallback."""

from conftest import plugin_module

import io
import json
import logging
import re
import sys
import types
from unittest import mock

import pytest

theme = plugin_module("theme")
ui = plugin_module("ui")
cli = plugin_module("cli")
tui = plugin_module("tui")
installer = plugin_module("installer")

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

TRUE = {
    "bg": "48;2;25;25;47",
    "ink": "38;2;236;229;205",
    "brass": "38;2;214;178;94",
    "muted": "38;2;142;137;166",
    "success": "38;2;123;216;143",
    "warning": "38;2;242;193;78",
    "error": "38;2;255;123;114",
    "info": "38;2;139;213;232",
}
FALLBACK = {
    "bg": "48;5;17",
    "ink": "38;5;230",
    "brass": "38;5;179",
    "muted": "38;5;103",
    "success": "38;5;114",
    "warning": "38;5;221",
    "error": "38;5;203",
    "info": "38;5;117",
}


class _Tty(io.StringIO):
    """A UTF-8 text stream that claims to be a terminal."""

    encoding = "utf-8"

    def isatty(self):
        return True

    def flush(self):
        super().flush()


def plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def _truecolor(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("SUTRA_JSON", raising=False)


def _use_tty(monkeypatch):
    out, err = _Tty(), _Tty()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    return out, err


# ------------------------------------------------------------------- theme

def test_theme_is_the_single_owner_of_the_exact_palette_and_border():
    assert theme.PALETTE_TRUE == TRUE
    assert theme.PALETTE_256 == FALLBACK
    assert theme.BORDER == {
        "top": ("┌", "┬", "┐"), "mid": ("├", "┼", "┤"),
        "bottom": ("└", "┴", "┘"), "hline": "─", "vline": "│",
    }
    assert tui.PALETTE_TRUE == theme.PALETTE_TRUE == ui.PALETTE_TRUE
    assert tui.PALETTE_256 == theme.PALETTE_256 == ui.PALETTE_256
    assert tui.BORDER is theme.BORDER
    assert tui.Styler is theme.Styler
    assert tui.colours_allowed is theme.colours_allowed
    assert tui.truecolour is theme.truecolour


def test_styler_roles_paint_exact_truecolour_and_256_codes(monkeypatch):
    _truecolor(monkeypatch)
    style = theme.Styler(True)
    assert style.base() == (
        f"\x1b[0;{TRUE['ink']};{TRUE['bg']}m")
    assert style.title("x") == (
        f"\x1b[0;1;{TRUE['brass']};{TRUE['bg']}mx"
        f"\x1b[0;{TRUE['ink']};{TRUE['bg']}m")
    assert style.frame("─") == (
        f"\x1b[0;{TRUE['muted']};{TRUE['bg']}m─"
        f"\x1b[0;{TRUE['ink']};{TRUE['bg']}m")
    assert theme.Styler(False).base() == ""
    assert theme.Styler(False).title("x") == "x"

    monkeypatch.setenv("COLORTERM", "")
    monkeypatch.setenv("TERM", "xterm-256color")
    assert theme.palette() == FALLBACK
    assert theme.Styler(True).base() == (
        f"\x1b[0;{FALLBACK['ink']};{FALLBACK['bg']}m")


def test_tui_still_renders_with_the_shared_palette():
    view = {"panel": 0, "offset": 0, "selected": 0, "field": 0, "message": "",
            "prompt": None, "action": None, "editing": None, "secret": False,
            "buffer": "", "choices": None, "body": ["line one"],
            "state": {}}
    with mock.patch.object(tui, "status_line", return_value="status"):
        with mock.patch.object(tui, "truecolour", return_value=True):
            drawn = tui.render(view, 80, 20, colour=True)
    assert drawn.startswith(
        "\x1b[H" + theme.Styler(True, TRUE).base())
    assert "▙▝ SUTRA" in plain(drawn)
    assert TRUE["ink"] in drawn and TRUE["bg"] in drawn
    assert TRUE["brass"] in drawn and TRUE["muted"] in drawn
    assert "\x1b[0m\x1b[J" in drawn


# ------------------------------------------------------------- theme session

def test_theme_session_always_resets_on_success_and_base_exceptions(monkeypatch):
    _truecolor(monkeypatch)
    for exc in (None, RuntimeError, KeyboardInterrupt, SystemExit):
        stream = _Tty()
        raised = False
        try:
            with ui.theme_session(stream) as active:
                assert active is not None and active.enabled
                stream.write("body")
                if exc is not None:
                    raise exc("stop")
        except BaseException:
            raised = exc is not None
        assert raised is (exc is not None)
        output = stream.getvalue()
        assert output.startswith(theme.Styler(True).base())
        assert output.endswith("\x1b[0m")
        assert output.count("\x1b[0m") >= 1
        assert ui.active_styler() is None


class _FailingWrite(_Tty):
    """A terminal whose write fails on one selected call."""

    def __init__(self, fail_on: int):
        super().__init__()
        self.fail_on = fail_on
        self.writes: list[str] = []

    def write(self, text):
        self.writes.append(text)
        if len(self.writes) == self.fail_on:
            raise OSError("stream closed")
        return super().write(text)


def test_theme_session_logs_a_failing_base_write_without_crashing(monkeypatch, caplog):
    _truecolor(monkeypatch)
    stream = _FailingWrite(fail_on=1)
    with caplog.at_level(logging.DEBUG, logger=ui.logger.name):
        with ui.theme_session(stream) as active:
            assert active is not None and active.enabled
    assert ui.active_styler() is None
    assert stream.writes == [theme.Styler(True).base()]
    assert "theme base sequence" in caplog.text


def test_theme_session_attempts_reset_and_logs_when_reset_write_fails(
        monkeypatch, caplog):
    _truecolor(monkeypatch)
    stream = _FailingWrite(fail_on=2)
    with caplog.at_level(logging.DEBUG, logger=ui.logger.name):
        with ui.theme_session(stream) as active:
            assert active is not None
    assert ui.active_styler() is None
    assert stream.writes == [theme.Styler(True).base(), "\x1b[0m"]
    assert "theme reset sequence" in caplog.text


def test_theme_session_is_off_for_non_tty_no_color_dumb_term_and_json(monkeypatch):
    class Plain(io.StringIO):
        encoding = "utf-8"

    _truecolor(monkeypatch)
    with ui.theme_session(Plain()) as active:
        assert active is None

    stream = _Tty()
    monkeypatch.setenv("NO_COLOR", "1")
    with ui.theme_session(stream) as active:
        assert active is None
    assert stream.getvalue() == ""

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(theme.os, "name", "posix")
    stream = _Tty()
    with ui.theme_session(stream) as active:
        assert active is None
    assert stream.getvalue() == ""

    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("SUTRA_JSON", "1")
    stream = _Tty()
    with ui.theme_session(stream) as active:
        assert active is None
    assert stream.getvalue() == ""


# --------------------------------------------------------------- CLI output

def _status_rows():
    return [
        {"client": "opencode", "binary": False, "plugin": "installed",
         "mcp": "configured", "automatic": True,
         "config": "~/.config/opencode/opencode.jsonc"},
        {"client": "claude", "binary": False, "hook": False,
         "mcp": "not configured", "automatic": False,
         "settings": "~/.claude/settings.json"},
    ]


def test_status_on_a_tty_uses_theme_palette_panel_and_reset(monkeypatch, tmp_path):
    _truecolor(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: _status_rows())
    monkeypatch.setattr(cli, "_optimization_line", lambda: "sutra: optimization=on")
    out, err = _use_tty(monkeypatch)

    assert cli.main(["status"]) == 0

    rendered = out.getvalue()
    assert rendered.startswith(f"\x1b[0;{TRUE['ink']};{TRUE['bg']}m")
    assert rendered.endswith("\x1b[0m")
    assert TRUE["brass"] in rendered and TRUE["muted"] in rendered
    assert TRUE["ink"] in rendered and TRUE["bg"] in rendered
    body = plain(rendered)
    assert "● SUTRA" in body
    assert "SUTRA STATUS REPORT" in body
    assert "opencode: configured" in body
    assert "claude: not configured" in body
    assert "No further actions required." in body
    for glyph in "┌┐└┘│├┤":
        assert glyph in body
    assert err.getvalue() == ""
    assert ui.active_styler() is None


def test_status_on_a_tty_uses_256_palette_when_truecolour_is_unavailable(
        monkeypatch, tmp_path):
    monkeypatch.setenv("COLORTERM", "")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("SUTRA_JSON", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: _status_rows())
    monkeypatch.setattr(cli, "_optimization_line", lambda: "sutra: optimization=on")
    out, _err = _use_tty(monkeypatch)

    assert cli.main(["status"]) == 0

    rendered = out.getvalue()
    for role in ("bg", "ink", "brass", "muted"):
        assert FALLBACK[role] in rendered
    assert "48;2;" not in rendered
    assert rendered.endswith("\x1b[0m")


def test_no_color_non_tty_and_json_have_no_ansi(monkeypatch, tmp_path, capsys):
    _truecolor(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: _status_rows())
    monkeypatch.setattr(cli, "_optimization_line", lambda: "sutra: optimization=on")

    # Non-TTY (pytest capture) stays plain.
    assert cli.main(["status"]) == 0
    plain_out = capsys.readouterr().out
    assert "\x1b[" not in plain_out
    assert "SUTRA STATUS REPORT" in plain_out

    # NO_COLOR on a TTY stays plain.
    out, _err = _use_tty(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    assert cli.main(["status"]) == 0
    assert "\x1b[" not in out.getvalue()
    assert "SUTRA STATUS REPORT" in plain(out.getvalue())
    monkeypatch.delenv("NO_COLOR", raising=False)

    # --json on a TTY emits valid JSON without escapes.
    out, _err = _use_tty(monkeypatch)
    assert cli.main(["status", "--json"]) == 0
    json_out = out.getvalue()
    assert "\x1b[" not in json_out
    data = json.loads(json_out)
    assert isinstance(data, list) and data

    # SUTRA_JSON=1 also suppresses the theme session.
    out, _err = _use_tty(monkeypatch)
    monkeypatch.setenv("SUTRA_JSON", "1")
    assert cli.main(["--version"]) == 0
    assert "\x1b[" not in out.getvalue()
    assert "sutra" in out.getvalue()


def test_machine_commands_and_tui_are_not_wrapped_by_the_theme(monkeypatch):
    assert not cli._theme_enabled([])
    assert not cli._theme_enabled(["--plain"])
    assert not cli._theme_enabled(["--json"])
    assert not cli._theme_enabled(["--theme", "light"])
    assert not cli._theme_enabled(["--accessible"])
    assert not cli._theme_enabled(["compress"])
    assert not cli._theme_enabled(["restore", "--id", "x"])
    assert not cli._theme_enabled(["shorten-results"])
    assert not cli._theme_enabled(["process-result"])
    assert not cli._theme_enabled(["pre-execute"])
    assert not cli._theme_enabled(["status", "--json"])
    assert cli._theme_enabled(["status"])
    assert cli._theme_enabled(["--help"])


def test_cli_resets_on_exception_keyboardinterrupt_and_systemexit(monkeypatch, tmp_path):
    _truecolor(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))

    # Python exception from a command still restores the terminal.
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("boom")))
    out, err = _use_tty(monkeypatch)
    with pytest.raises(RuntimeError):
        cli.main(["status"])
    assert out.getvalue().endswith("\x1b[0m")
    assert TRUE["brass"] in err.getvalue()
    assert ui.active_styler() is None

    # KeyboardInterrupt.
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: (_ for _ in ()).throw(
        KeyboardInterrupt()))
    out, _err = _use_tty(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["status"])
    assert out.getvalue().endswith("\x1b[0m")
    assert ui.active_styler() is None

    # argparse SystemExit (bad flag).
    out, err = _use_tty(monkeypatch)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["status", "--not-a-real-flag"])
    assert exit_info.value.code == 2
    assert out.getvalue().endswith("\x1b[0m")
    assert ui.active_styler() is None


def test_stderr_error_uses_theme_roles(monkeypatch, tmp_path):
    _truecolor(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    out, err = _use_tty(monkeypatch)

    assert cli.main(["frobnicate"]) == 2

    assert "unknown command" in plain(err.getvalue())
    assert f"\x1b[0;1;{TRUE['brass']};{TRUE['bg']}m" in err.getvalue()
    assert out.getvalue().startswith(
        f"\x1b[0;{TRUE['ink']};{TRUE['bg']}m")
    assert out.getvalue().endswith("\x1b[0m")
    assert ui.active_styler() is None


def test_summary_panel_keeps_labels_titles_steps_and_failure_notice(monkeypatch):
    _truecolor(monkeypatch)
    out, _err = _use_tty(monkeypatch)
    with ui.theme_session(out) as active:
        assert active is not None
        ui.print_summary(
            1, 1, 0,
            integrated_clients=["claude: configured", "codex: failed"],
            next_steps=["Run `sutra doctor` to verify the installation"],
            title="SUTRA INSTALLATION REPORT",
        )
    rendered = out.getvalue()
    body = plain(rendered)
    assert "● SUTRA" in body
    assert "SUTRA INSTALLATION REPORT" in body
    assert "Steps completed: 1/2" in body
    assert "Steps failed: 1/2" in body
    assert "claude: configured" in body
    assert "codex: failed" in body
    assert "Action required" in body and "Review errors" in body
    assert "Run `sutra doctor` to verify the installation" in body
    assert f"\x1b[0;1;{TRUE['brass']};{TRUE['bg']}m" in rendered
    assert f"\x1b[0;{TRUE['muted']};{TRUE['bg']}m" in rendered
    for glyph in "┌┐└┘│├┤":
        assert glyph in body
    assert rendered.endswith("\x1b[0m")


def test_summary_success_omits_action_required_and_keeps_next_step_text(monkeypatch):
    _truecolor(monkeypatch)
    out, _err = _use_tty(monkeypatch)
    with ui.theme_session(out):
        ui.print_summary(1, 0, 0, integrated_clients=["cursor: detected"],
                         next_steps=None, title="SUTRA DETECTION REPORT")
    body = plain(out.getvalue())
    assert "Action required" not in body
    assert "Review errors" not in body
    assert "No further actions required." in body
    assert "SUTRA DETECTION REPORT" in body


def test_ui_helpers_use_theme_roles_on_tty(monkeypatch):
    _truecolor(monkeypatch)
    out, err = _use_tty(monkeypatch)
    with ui.theme_session(out):
        ui.print_step(1, 2, "success", "Installed adapter")
        ui.print_progress_bar(1, 2, label="Working")
        ui.print_success("done")
        ui.print_warning("careful")
        ui.print_info("for info")
        friendly = ui.format_error(
            "write-error", details="disk full", step1="free space",
            step2="retry")
        ui.print_error(friendly)
        assert ui.colorize("title", "heading").startswith("\x1b[0;1;")
        assert ui.icon("success").startswith("\x1b[0;1;")
    rendered_out = out.getvalue()
    stripped = plain(rendered_out)
    assert "Step 1/2: Installed adapter" in stripped
    assert "Working" in stripped and "1/2 (50%)" in stripped
    assert "done" in stripped and "careful" in stripped and "for info" in stripped
    assert TRUE["brass"] in rendered_out and TRUE["muted"] in rendered_out
    assert rendered_out.endswith("\x1b[0m")
    rendered_err = err.getvalue()
    assert "Could not write the configuration file" in plain(rendered_err)
    assert "disk full" in plain(rendered_err)
    assert TRUE["brass"] in rendered_err
    assert "\x1b[" in rendered_err


def test_explicit_tty_false_stays_plain_inside_active_theme_session(monkeypatch):
    _truecolor(monkeypatch)
    out, err = _use_tty(monkeypatch)
    with ui.theme_session(out) as active:
        assert active is not None
        out_start, err_start = len(out.getvalue()), len(err.getvalue())
        ui.print_summary(1, 0, 0, title="PLAIN SUMMARY", tty=False)
        ui.print_panel("PLAIN PANEL", ["panel body"], tty=False)
        ui.print_step(1, 2, "success", "plain step", tty=False)
        ui.print_progress_bar(1, 2, label="plain bar", tty=False)
        ui.print_success("plain success", tty=False)
        ui.print_warning("plain warning", tty=False)
        ui.print_info("plain info", tty=False)
        ui.print_error("plain error", tty=False)
        assert "\x1b[" not in ui.icon("success", tty=False)
        assert "\x1b[" not in ui.format_error("timeout", tty=False)
        appended_out = out.getvalue()[out_start:]
        appended_err = err.getvalue()[err_start:]
    assert "\x1b[" not in appended_out
    assert "\x1b[" not in appended_err
    assert "PLAIN SUMMARY" in appended_out
    assert "PLAIN PANEL" in appended_out and "panel body" in appended_out
    assert "plain step" in appended_out and "plain bar" in appended_out
    assert "plain success" in appended_out and "plain warning" in appended_out
    assert "plain info" in appended_out
    assert "plain error" in appended_err


def test_ui_helpers_stay_plain_and_ascii_on_non_tty(capsys):
    ui.print_step(1, 2, "success", "Installed adapter")
    ui.print_progress_bar(1, 2, label="Working")
    ui.print_success("done")
    ui.print_warning("careful")
    ui.print_info("for info")
    ui.print_error("failed")
    captured = capsys.readouterr()
    assert "\x1b[" not in captured.out
    assert "Step 1/2: Installed adapter" in captured.out
    assert "✓  done" in captured.out
    assert "⚠  careful" in captured.out
    assert "for info" in captured.out
    assert "\x1b[" not in captured.err
    assert "✗  failed" in captured.err


# ---------------------------------------------------------------- smoke run

def _fake_client(name, tmp_path, *, binary=False, plugin="installed"):
    here = tmp_path / ".sutra-fake"

    def install(dry_run=False, **_kwargs):
        return 0

    def doctor(**kwargs):
        return {"client": name, "status": "not-installed", "ok": True,
                "automatic": False, "probe": "client is not installed"}

    return types.SimpleNamespace(
        binary=lambda: binary,
        settings_path=lambda: tmp_path / "absent-settings.json",
        config_path=lambda: tmp_path / "absent-config.json",
        plugin_dir=lambda: tmp_path / "absent-plugins",
        plugin_path=lambda config_path=None: tmp_path / "absent-plugin.js",
        default_home=lambda: here,
        configured=lambda config_path=None: plugin == "installed",
        install=install,
        uninstall=lambda dry_run=False, **_kwargs: 0,
        doctor=doctor,
        status=lambda: {"client": name},
        bundle_dir=lambda home=None: tmp_path / "absent-bundle",
        home=lambda explicit=None: here,
        format_doctor=lambda report: f"{name}: not installed",
        BUNDLE_FILES=("package.json", "cordis.patch.yml", "index.js"),
    )


def test_smoke_human_commands_render_themed_on_a_tty(monkeypatch, tmp_path):
    _truecolor(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                 "SUTRA_OPENCODE_CONFIG", "SUTRA_OPENCODE_HOME",
                 "SUTRA_OPENCLAW_CONFIG", "SUTRA_OPENCLAW_HOME",
                 "SUTRA_MODE_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))

    package = sys.modules[cli.__package__]
    fakes = {name: _fake_client(name, tmp_path)
             for name in ("claude_code", "hermes", "codex", "opencode",
                          "openclaw", "dsh")}
    for name, fake in fakes.items():
        monkeypatch.setattr(package, name, fake, raising=False)
        monkeypatch.setitem(sys.modules, f"{cli.__package__}.{name}", fake)
    monkeypatch.setattr(cli, "openclaw", fakes["openclaw"])
    monkeypatch.setattr(cli, "dsh", fakes["dsh"])
    monkeypatch.setattr(installer, "detect_clients", lambda: ["opencode"])
    monkeypatch.setattr(cli, "_rows", lambda *a, **k: _status_rows())
    monkeypatch.setattr(cli, "_optimization_line", lambda: "sutra: optimization=on")
    discovery_fake = types.SimpleNamespace(
        detect=lambda clients=None: [
            {"client": "opencode", "installed": True, "evidence": []}],
        format_detect=lambda rows: "opencode detected")
    monkeypatch.setattr(package, "discovery", discovery_fake, raising=False)
    monkeypatch.setitem(sys.modules, f"{cli.__package__}.discovery", discovery_fake)

    cases = [
        (["--help"], "usage:"),
        (["status"], "SUTRA STATUS REPORT"),
        (["detect"], "SUTRA DETECTION REPORT"),
        (["doctor"], "SUTRA DOCTOR REPORT"),
        (["stats", "--file", str(tmp_path / "absent.jsonl")],
         "no tool-result rewrites"),
        (["setup", "--dry-run"], "setup summary"),
    ]
    for argv, expected in cases:
        out, err = _use_tty(monkeypatch)
        cli.main(argv)
        rendered = out.getvalue()
        assert rendered.startswith(
            f"\x1b[0;{TRUE['ink']};{TRUE['bg']}m"), argv
        assert rendered.endswith("\x1b[0m"), argv
        assert expected in plain(rendered), argv
        if argv[:1] in (["status"], ["detect"], ["doctor"], ["setup"]):
            assert TRUE["brass"] in rendered, argv
            assert TRUE["muted"] in rendered, argv
        assert ui.active_styler() is None, argv
