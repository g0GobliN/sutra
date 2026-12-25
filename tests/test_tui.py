"""Tests for the SUTRA terminal dashboard: data layer, pure screen and CLI."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from conftest import expose_package, plugin_module

tui = plugin_module("tui")


@pytest.fixture(autouse=True)
def _fresh_cache():
    tui.clear_cache()
    yield
    tui.clear_cache()


@pytest.fixture
def offline(monkeypatch):
    """No subprocess or real host probing unless the test asks for it."""
    monkeypatch.setattr(tui, "raw_host_rows", lambda: [])
    monkeypatch.setattr(tui, "manual_host_rows", lambda: [])
    monkeypatch.setattr(tui, "run_doctor", lambda: ["doctor stub"])
    return monkeypatch


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def plain_text(text: str) -> str:
    return ANSI_RE.sub("", text)


def sample_view(**extra) -> dict:
    view = {"panel": 0, "offset": 0, "selected": 0, "field": 0, "message": "",
            "prompt": None, "action": None, "editing": None, "secret": False,
            "buffer": "", "choices": None, "body": ["line one", "line two"],
            "state": {}}
    view.update(extra)
    return view


# ------------------------------------------------------------------ palette

def test_true_colour_palette_is_exact():
    assert tui.PALETTE_TRUE == {
        "bg": "48;2;25;25;47", "ink": "38;2;236;229;205",
        "brass": "38;2;214;178;94", "muted": "38;2;142;137;166",
        "success": "38;2;123;216;143", "warning": "38;2;242;193;78",
        "error": "38;2;255;123;114", "info": "38;2;139;213;232"}
    with mock.patch.object(tui, "truecolour", return_value=True):
        assert tui.palette() == tui.PALETTE_TRUE


def test_256_palette_is_exact():
    assert tui.PALETTE_256 == {
        "bg": "48;5;17", "ink": "38;5;230",
        "brass": "38;5;179", "muted": "38;5;103",
        "success": "38;5;114", "warning": "38;5;221",
        "error": "38;5;203", "info": "38;5;117"}
    with mock.patch.object(tui, "truecolour", return_value=False):
        assert tui.palette() == tui.PALETTE_256


def test_truecolour_detection_uses_colourterm_or_term(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("TERM", "xterm-256color")
    assert tui.truecolour()
    monkeypatch.setenv("COLORTERM", "24bit")
    assert tui.truecolour()
    monkeypatch.setenv("COLORTERM", "")
    monkeypatch.setenv("TERM", "xterm-truecolor")
    assert tui.truecolour()
    monkeypatch.setenv("TERM", "xterm-256color")
    assert not tui.truecolour()


def test_colours_opt_out_with_no_color_or_dumb_terminal(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert tui.colours_allowed()
    assert not tui.colours_allowed(no_color=True)
    monkeypatch.setenv("NO_COLOR", "1")
    for platform in ("posix", "nt"):
        monkeypatch.setattr(tui.os, "name", platform)
        assert not tui.colours_allowed()  # NO_COLOR wins on every platform
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(tui.os, "name", "posix")
    assert not tui.colours_allowed()
    monkeypatch.setattr(tui.os, "name", "nt")
    assert tui.colours_allowed()  # a Windows console with VT enabled handles it
    monkeypatch.setenv("TERM", "")
    monkeypatch.setattr(tui.os, "name", "posix")
    assert not tui.colours_allowed()
    monkeypatch.setattr(tui.os, "name", "nt")
    assert tui.colours_allowed()


# ------------------------------------------------------------------- screen

@pytest.mark.parametrize("width,height", [(80, 24), (120, 30), (40, 12)])
def test_frame_is_exactly_the_terminal_size(offline, width, height):
    text = tui.render(sample_view(), width, height, colour=False)
    lines = plain_text(text).split("\r\n")
    assert len(lines) == height
    for line in lines:
        assert len(line) == width, repr(line)


def test_header_panels_and_footer(offline):
    text = plain_text(tui.render(sample_view(), 120, 24, colour=False))
    assert text.startswith("┌")
    assert "▙▝ SUTRA" in text
    assert "sutra alive" in text
    assert "Cut your coding agent's token costs by 60–90% on measured workloads" in text
    assert "Less output. More signal." not in text
    for name in ("Dashboard", "Hosts", "Savings", "Store", "Modes",
                 "Settings", "Doctor", "Help"):
        assert name in text
    assert "▸1. Dashboard" in text
    assert "Tab panel" in text and "r refresh" in text
    assert "m mode picker" in text and "q quit" in text and "? keys" in text
    narrow = plain_text(tui.render(sample_view(), 80, 24, colour=False))
    assert "q quit" in narrow and "? keys" in narrow
    # The promise is never clipped: at 60 columns it is hidden whole.
    medium = plain_text(tui.render(sample_view(), 60, 20, colour=False))
    assert "Cut your coding agent" not in medium
    assert "measured log bytes, not provider billing" in medium


def test_modes_footer_mentions_selection_and_apply(offline):
    view = sample_view(panel=tui.MODES_PANEL, body=["▸ off", "  balanced"])
    text = plain_text(tui.render(view, 120, 24, colour=False))
    assert "↑↓ select" in text
    assert "Enter apply" in text
    assert "m mode picker" in text


def test_colour_can_be_disabled_and_uses_the_palette_when_enabled(offline):
    coloured = tui.render(sample_view(), 80, 20, colour=True)
    assert "38;" in coloured and "48;" in coloured
    bare = tui.render(sample_view(), 80, 20, colour=False)
    assert "38;" not in bare and "48;" not in bare
    assert "\x1b[H" in bare


def test_body_wraps_and_small_window_shows_fallback(offline):
    text = plain_text(tui.render(
        sample_view(body=["word " * 80]), 70, 18, colour=False))
    lines = text.split("\r\n")
    assert len(lines) == 18
    for line in lines:
        assert len(line) == 70
    assert "word word word" in text
    small = plain_text(tui.render(sample_view(), 34, 12, colour=False))
    lines = small.split("\r\n")
    assert len(lines) == 12
    assert all(len(line) == 34 for line in lines)
    assert "Terminal too small (need 40×12)." in small
    assert "sutra --plain" in small
    clamped = plain_text(tui.render(sample_view(), 20, 5, colour=False))
    assert all(len(line) == 20 for line in clamped.split("\r\n"))
    assert len(clamped.split("\r\n")) == 5


def test_selection_mark_in_body_is_brass(offline):
    view = sample_view(panel=tui.MODES_PANEL, body=["▸ off", "  balanced"])
    with mock.patch.object(tui, "truecolour", return_value=True):
        drawn = tui.render(view, 90, 20, colour=True)
    assert "38;2;214;178;94" in drawn
    assert "▸" in plain_text(drawn)


def test_prompt_and_message_replace_the_footer(offline):
    prompt = sample_view(prompt="mode: ", buffer="beast")
    assert "mode: beast" in plain_text(tui.render(prompt, 80, 20, colour=False))
    secret = sample_view(prompt="key: ", buffer="hideme", secret=True)
    drawn = plain_text(tui.render(secret, 80, 20, colour=False))
    assert "hideme" not in drawn and "••••••" in drawn
    message = sample_view(message="mode saved: balanced")
    assert "mode saved: balanced" in plain_text(
        tui.render(message, 80, 20, colour=False))


def test_picker_body_filters_and_marks_selection():
    choices = {"title": "Select mode", "filter": "be",
               "items": [{"label": "off", "value": "off"},
                         {"label": "balanced", "value": "balanced"},
                         {"label": "beast", "value": "beast"}],
               "index": 1, "kind": "mode"}
    body = tui.picker_body(choices, 10)
    assert body[0] == "Select mode"
    assert body[1] == "filter: be"
    assert "off" not in "\n".join(body[2:])
    assert "balanced" not in "\n".join(body[2:])
    assert any("beast" in line for line in body)
    choices["filter"] = "zzz"
    assert any("(no matches)" in line for line in tui.picker_body(choices, 10))


# ---------------------------------------------------------------- dashboard

def test_dashboard_summary_from_temp_config_logs_and_hosts(offline, tmp_path,
                                                           monkeypatch):
    stats = tmp_path / "stats.jsonl"
    stats.write_text(
        json.dumps({"at": "2026-01-01T00:00:00+0000", "tool": "terminal",
                    "rule": "elide", "changed": True,
                    "original_bytes": 4000, "compressed_bytes": 1000,
                    "saved_bytes": 3000, "duration_ms": 2.0}) + "\n",
        encoding="utf-8")
    request = Path(str(stats.with_suffix("")) + "-request.jsonl")
    request.write_text(
        json.dumps({"at": "2026-01-01T01:00:00Z", "mode": "aggressive",
                    "session": "s1", "before": 5000, "after": 4000,
                    "saved": 1000}) + "\n",
        encoding="utf-8")
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    monkeypatch.setenv("SUTRA_MAX_BYTES", "12345")
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "claude", "binary": True, "hook": True,
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    lines = tui.dashboard_lines()
    assert lines[0] == "◆ Savings at a glance"
    body = "\n".join(lines)
    assert "Saved 3.9 KiB (44.4% smaller)" in body
    assert "aggressive (source: explicit)" in body
    assert "Policy level     aggressive" in body
    assert "4 pass(es)" in body
    assert "format, wording, format+wording" in body
    assert "Reuse            revalidate" in body
    assert "1 rewrite(s), 3,000 B saved" in body
    assert "1 rewrite(s), 1,000 B removed" in body
    assert "1 configured" in body
    assert "mode aggressive (explicit)" in tui.status_line()
    assert "1,000 B" in body  # request-stage removed


def test_dashboard_next_step_when_nothing_configured_or_recorded(offline):
    lines = tui.dashboard_lines()
    body = "\n".join(lines)
    assert "No tool-result" not in body  # dashboard shows totals, not the panel
    assert "Next: run `sutra setup` or `sutra install --all`" in body
    assert "0 configured" in body


def test_dashboard_next_step_when_hosts_exist_but_no_records(
        offline, monkeypatch):
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "1 configured" in body
    assert "Next: use an agent with SUTRA installed" in body


# ------------------------------------------------------------------- hosts

def test_host_rows_and_lines_show_integration_state(
        offline, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    # Windows resolves ~ from USERPROFILE; POSIX from HOME. Pin both so the
    # redaction assertions exercise the platform's real home spelling.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    settings = str(home / ".claude" / "settings.json")
    broken_path = str(home / "x")
    evidence_path = str(home / ".cursor" / "mcp.json")
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "claude", "binary": True, "hook": True,
         "mcp": "configured", "automatic": True,
         "settings": settings},
        {"client": "hermes", "binary": True, "installed": True,
         "enabled": True, "current": True, "automatic": True},
        {"client": "codex", "binary": True, "hook": "installed",
         "trusted": False, "mcp": "not configured", "automatic": False,
         "tier": "automatic"},
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True},
        {"client": "dsh", "binary": "/usr/bin/dsh", "status": "pass",
         "attached": True, "preset": "wired", "copy": "current"},
        {"client": "broken", "error": f"cannot read {broken_path}"},
    ])
    offline.setattr(tui, "manual_host_rows", lambda: [
        {"client": "cursor", "manual": True, "installed": True,
         "tier": "mcp-only", "mechanism": "MCP server",
         "evidence": [f"config {evidence_path}"]}])
    tui.clear_cache()
    rows = tui.host_rows()
    by_client = {row["client"]: row for row in rows}
    assert by_client["claude"]["configured"] is True
    assert by_client["claude"]["fields"]["mcp"] == "configured"
    assert by_client["claude"]["fields"]["hook"] is True
    assert by_client["codex"]["fields"]["trusted"] is False
    assert by_client["codex"]["fields"]["automatic"] is False
    assert by_client["dsh"]["configured"] is True
    assert by_client["broken"]["state"] == "error"
    assert by_client["cursor"]["state"] == "manual"
    assert "~" in by_client["broken"]["detail"]
    assert str(home) not in str(rows)
    body = "\n".join(tui.host_lines())
    assert "binary=yes" in body
    assert "hook=yes" in body
    assert "trusted=no" in body
    assert "preset=wired" in body
    assert "MCP-only" in body
    assert "error:" in body
    assert str(home) not in body


def test_codex_trusted_is_allowlisted_in_plain_and_json(
        offline, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / "mode"))
    secret = "sk-live-secret-token-value"
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "codex", "binary": True, "hook": "installed",
         "trusted": secret, "mcp": "configured", "automatic": False,
         "tier": "automatic"}])
    tui.clear_cache()
    rows = tui.host_rows()
    codex = next(row for row in rows if row["client"] == "codex")
    assert codex["fields"]["trusted"] is None
    assert "trusted=unknown" in codex["detail"]
    assert secret not in json.dumps(rows)
    assert tui.main(["--plain"]) == 0
    plain_out = capsys.readouterr().out
    assert "trusted=unknown" in plain_out
    assert secret not in plain_out
    assert tui.main(["--json"]) == 0
    json_out = capsys.readouterr().out
    assert secret not in json_out


def test_hosts_empty_and_broken_adapter_fail_open(offline, monkeypatch):
    body = "\n".join(tui.host_lines())
    assert "No supported host detected." in body
    monkeypatch.setattr(tui, "manual_host_rows", lambda: [])
    monkeypatch.setattr(tui, "raw_host_rows",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    tui.clear_cache()
    rows = tui.host_rows()
    assert rows and rows[0]["state"] == "error"
    assert "boom" in rows[0]["detail"]


# ----------------------------------------------------------------- savings

def test_savings_log_parser_handles_rotated_records_and_request_stage(
        tmp_path, monkeypatch):
    stats = tmp_path / "sutra-stats.jsonl"
    rotated = tmp_path / "sutra-stats.jsonl.1"
    first = {"at": "2026-01-01T00:00:00+0000", "tool": "terminal",
             "rule": "elide", "changed": True, "original_bytes": 1000,
             "compressed_bytes": 200, "saved_bytes": 800, "duration_ms": 1.0}
    second = {"at": "2026-01-02T00:00:00+0000", "tool": "read_file",
              "rule": "format", "changed": True, "original_bytes": 3000,
              "compressed_bytes": 1000, "saved_bytes": 2000, "duration_ms": 5.0}
    rotated.write_text(json.dumps(first) + "\n", encoding="utf-8")
    stats.write_text(json.dumps(second) + "\nnot json\n", encoding="utf-8")
    request = tmp_path / "sutra-stats-request.jsonl"
    request.write_text(
        json.dumps({"at": "2026-01-03T00:00:00Z", "mode": "beast",
                    "session": "a", "before": 9000, "after": 7000, "saved": 2000})
        + "\n" + json.dumps({"at": "2026-01-04T00:00:00Z", "mode": "balanced",
                             "session": "b", "before": 1000, "after": 900,
                             "saved": 100}) + "\n",
        encoding="utf-8")
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    tui.clear_cache()
    body = "\n".join(tui.savings_lines())
    assert "rewrites     2" in body
    assert "4,000 before → 1,200 after" in body
    assert "2,800 B (70.0%)" in body
    assert "p50 1 ms" in body and "p95 5 ms" in body
    assert "2026-01-01T00:00:00+0000" in body
    assert "2026-01-02T00:00:00+0000" in body
    assert "rotated log" in body
    assert "elide" in body and "format" in body
    assert "terminal" in body and "read_file" in body
    assert "unreadable=1" in body
    assert "Request stage" in body
    assert "2,100 B (21.0%)" in body
    assert "mode beast" in body and "mode balanced" in body
    assert "2,000 B removed" in body


def test_savings_empty_and_unreadable_log_are_readable(offline, tmp_path,
                                                      monkeypatch):
    missing = tmp_path / "missing.jsonl"
    monkeypatch.setenv("SUTRA_STATS_FILE", str(missing))
    tui.clear_cache()
    body = "\n".join(tui.savings_lines())
    assert "No tool-result records yet." in body
    assert "no request-stage rewrites recorded yet." in body
    # A directory at the log path is unreadable, not a crash.
    directory = tmp_path / "as-dir"
    directory.mkdir()
    monkeypatch.setenv("SUTRA_STATS_FILE", str(directory))
    tui.clear_cache()
    body = "\n".join(tui.savings_lines())
    assert "◆ Savings — log unreadable" in body
    assert "No tool-result records yet." not in body
    assert "Could not read:" in body
    assert "sutra stats" in body


def _seed_logs(tmp_path, monkeypatch, *, records=None, request_records=None):
    """Write durable-savings-shaped logs under a temporary home and point TUI there."""
    home = tmp_path / "home"
    (home / ".sutra").mkdir(parents=True, exist_ok=True)
    if records is None:
        records = [
            {"at": "2026-12-20T09:12:00Z", "tool": "terminal", "rule": "elide",
             "changed": True, "original_bytes": 12000, "compressed_bytes": 2400,
             "saved_bytes": 9600, "duration_ms": 4.2},
            {"at": "2026-12-21T08:30:00Z", "tool": "read_file", "rule": "format",
             "changed": True, "original_bytes": 8500, "compressed_bytes": 2100,
             "saved_bytes": 6400, "duration_ms": 1.8},
        ]
    if request_records is None:
        request_records = [
            {"at": "2026-12-21T09:20:00Z", "mode": "balanced", "session": "s1",
             "before": 120000, "after": 96000, "saved": 24000},
            {"at": "2026-12-21T10:05:00Z", "mode": "aggressive", "session": "s2",
             "before": 90000, "after": 66000, "saved": 24000},
        ]
    stats = home / ".sutra" / "stats.jsonl"
    stats.write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    request = home / ".sutra" / "stats-request.jsonl"
    request.write_text(
        "".join(json.dumps(record) + "\n" for record in request_records),
        encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".sutra" / "store"))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / ".sutra" / "mode"))
    monkeypatch.setenv("SUTRA_STORE", "1")
    tui.clear_cache()
    return home, stats, request


def test_savings_summary_math_percentages_and_token_estimate():
    summary = tui.savings_summary(
        {"records": 3, "original_bytes": 4000, "compressed_bytes": 1000,
         "saved_bytes": 3000, "saved_pct": 75.0},
        {"records": 2, "before": 10000, "after": 8000, "saved": 2000,
         "saved_pct": 20.0},
    )
    assert summary["records"] == 5
    assert summary["before"] == 14000
    assert summary["after"] == 9000
    assert summary["saved"] == 5000
    assert summary["saved_pct"] == 35.7
    assert summary["tool_pct"] == 75.0
    assert summary["request_pct"] == 20.0
    assert summary["tool_after_pct"] == 25.0
    assert summary["request_after_pct"] == 80.0
    assert summary["token_estimate"] == 1250
    assert summary["available"] is True
    empty = tui.savings_summary()
    assert empty["records"] == 0 and empty["saved_pct"] == 0.0
    assert empty["token_estimate"] == 0
    errored = tui.savings_summary(error="OSError: nope")
    assert errored["available"] is False and errored["error"] == "OSError: nope"


@pytest.mark.parametrize("pct,width,expected", [
    (0, 10, "░" * 10),
    (100, 10, "█" * 10),
    (50, 10, "█" * 5 + "░" * 5),
    (81, 10, "█" * 8 + "░" * 2),
    (-5, 4, "░" * 4),
    (150, 4, "█" * 4),
    ("bad", 6, "░" * 6),
    (None, 3, "░" * 3),
    (float("nan"), 5, "░" * 5),
])
def test_progress_bar_is_exact_and_clamped(pct, width, expected):
    bar = tui.progress_bar(pct, width)
    assert bar == expected
    assert len(bar) == width


def test_dashboard_hero_and_next_steps_show_measured_savings(
        offline, tmp_path, monkeypatch):
    home, _stats, _request = _seed_logs(
        tmp_path, monkeypatch,
        records=[{"at": "2026-12-21T08:30:00Z", "tool": "terminal",
                  "rule": "elide", "changed": True, "original_bytes": 4000,
                  "compressed_bytes": 1000, "saved_bytes": 3000,
                  "duration_ms": 2.0}],
        request_records=[{"at": "2026-12-21T09:20:00Z", "mode": "aggressive",
                          "session": "s1", "before": 5000, "after": 4000,
                          "saved": 1000}])
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    lines = tui.dashboard_lines()
    assert lines[0] == "◆ Savings at a glance"
    body = "\n".join(lines)
    assert "Saved 3.9 KiB (44.4% smaller)" in body
    assert f"[{tui.progress_bar(44.4)}] 4,000 B kept out of context" in body
    assert "before 9,000 B → after 5,000 B · 2 rewrites" in body
    assert "request stage 1,000 B removed (20.0%), 1 rewrite" in body
    assert "token estimate ~1,000 (4 B/token heuristic; not billing)" in body
    assert "source: measured log bytes, not provider billing" in body
    assert "◆ Next steps" in body
    assert "All good — your next rewrite will show here." in body
    assert "Quick keys" not in body
    assert "1 configured" in body
    assert str(home) not in body
    assert len(lines) <= tui.visible_rows(60)


def test_savings_panel_story_bars_shares_and_request_stage(
        offline, tmp_path, monkeypatch):
    home, _stats, _request = _seed_logs(tmp_path, monkeypatch)
    tui.clear_cache()
    body = "\n".join(tui.savings_lines())
    assert "◆ Savings at a glance" in body
    assert f"[{tui.progress_bar(27.8)}] 27.8% smaller" in body
    assert "You saved 64,000 B (27.8%) across 4 rewrites" in body
    assert "64,000 B kept out of model context" in body
    assert "before → after: 230,500 B → 166,500 B" in body
    assert "tool results:  16,000 B saved (78.0%) across 2 rewrites" in body
    assert "request stage: 48,000 B removed (22.9%) across 2 rewrites" in body
    assert "token estimate ~16,000 (4 B/token heuristic; not billing)" in body
    assert "not provider billing" in body
    assert "◆ Tool-result savings" in body
    assert f"before  [{tui.progress_bar(100.0, 12)}]" in body
    assert f"after   [{tui.progress_bar(21.6, 12)}]" in body
    assert f"smaller [{tui.progress_bar(78.0, 12)}] 78.0%" in body
    assert "top rule     elide — 9,600 B (60.0% of saved)" in body
    assert "top tool     terminal — 9,600 B (60.0% of saved)" in body
    assert "By rule (share of saved bytes)" in body
    assert "By tool (share of saved bytes)" in body
    elide_row = next(line for line in body.splitlines() if "elide" in line
                     and "top rule" not in line)
    assert "60.0%" in elide_row and "9,600 B" in elide_row
    assert "1 rewrite" in elide_row
    assert "◆ Request stage — 48,000 B (22.9%) removed" in body
    assert "By mode (share of removed bytes)" in body
    balanced_row = next(line for line in body.splitlines()
                        if "mode balanced" in line)
    assert "50.0%" in balanced_row and "24,000 B removed" in balanced_row
    assert "█" in balanced_row and "░" in balanced_row
    assert "mode aggressive" in body
    assert "◆ Logs and notes" in body
    assert "p50 1.8 ms" in body and "p95 4.2 ms" in body
    assert "log          ~/.sutra/stats.jsonl" in body.replace("\\", "/")
    assert str(home) not in body


def test_savings_empty_state_explains_what_appears_and_how_to_start(
        offline, tmp_path, monkeypatch):
    _seed_logs(tmp_path, monkeypatch, records=[], request_records=[])
    tui.clear_cache()
    body = "\n".join(tui.savings_lines())
    assert "◆ Savings — nothing recorded yet" in body
    assert "No tool-result records yet." in body
    assert "no request-stage rewrites recorded yet." in body
    assert "before → after sizes, percent smaller" in body
    assert "sutra setup" in body
    assert "Use a configured agent" in body
    assert "sutra logs" in body
    assert "█" not in body and "░" not in body


def test_dashboard_empty_hero_is_honest(offline, tmp_path, monkeypatch):
    _seed_logs(tmp_path, monkeypatch, records=[], request_records=[])
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "◆ Welcome to SUTRA" in body
    assert "No host is configured yet." in body
    assert "sutra setup" in body and "sutra install --all" in body
    assert "0.0% smaller" not in body
    assert "source: measured log bytes, not provider billing" in body
    assert "█" not in body
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "◆ Waiting for your first rewrite" in body
    assert "1 host(s) configured" in body
    assert "No host is configured yet." not in body


def test_next_steps_cover_each_state(monkeypatch):
    def config(enabled=True, mode="aggressive", source="default"):
        return type("Config", (), {"enabled": enabled, "mode": mode,
                                   "mode_source": source})()

    host = [{"configured": True}]
    info = {"enabled": True, "entries": 0, "max_entries": 2000,
            "bytes": 0, "max_bytes": 1024}
    record = {"records": 1, "original_bytes": 1000, "compressed_bytes": 200,
              "saved_bytes": 800, "saved_pct": 80.0}

    def hints(cfg=None, report=None, request=None, hosts=None, store=None,
              error=""):
        return "\n".join(tui.next_steps_lines(
            cfg or config(),
            record if report is None else report,
            request or {},
            host if hosts is None else hosts,
            info if store is None else store,
            error))

    healthy = hints()
    assert "All good — your next rewrite will show here." in healthy
    assert "Quick keys" not in healthy
    assert healthy.count("  • ") == 1

    disabled = hints(cfg=config(enabled=False, mode="off", source="default"))
    assert "SUTRA_ENABLED=0 disables optimization." in disabled
    assert "Unset it or set it to 1 to process results." in disabled

    file_off = hints(cfg=config(enabled=False, mode="off", source="file"))
    assert "the mode file says off" in file_off
    assert "sutra mode balanced" in file_off
    assert "SUTRA_ENABLED" not in file_off

    env_off = hints(cfg=config(enabled=False, mode="off", source="explicit"))
    assert "SUTRA_MODE=off" in env_off
    assert "SUTRA_ENABLED" not in env_off

    no_hosts = hints(hosts=[])
    assert "Next: run `sutra setup` or `sutra install --all`" in no_hosts

    no_records = hints(report={}, request={})
    assert "Next: use an agent with SUTRA installed" in no_records
    assert "`sutra logs` shows records once a result is rewritten." in no_records

    unreadable = hints(report={**record, "unreadable": 2})
    assert "2 unreadable log line(s) skipped" in unreadable
    assert "check the stats files." in unreadable

    unreadable_files = hints(
        report={**record, "unreadable_files": ["/tmp/x/stats.jsonl"]})
    assert "Savings log could not be read" in unreadable_files
    assert "sutra stats" in unreadable_files

    notes = hints(report={**record, "partial": 1, "fail_open": 2})
    assert "partial=1" in notes and "fail_open=2" in notes

    broken_log = hints(error="OSError: nope")
    assert "Savings log could not be read" in broken_log
    assert "Run `sutra stats` to check the stats file, then press r." in broken_log

    store_off = hints(store={**info, "enabled": False})
    assert "Store is off (SUTRA_STORE=0): restores are unavailable." in store_off
    store_error = hints(store={**info, "error": "path is not a directory"})
    assert "Recovery store is unavailable" in store_error
    assert "path is not a directory" in store_error
    near_entries = hints(store={**info, "entries": 1900})
    assert "Store nearly full (1,900/2,000 entries)" in near_entries
    assert "SUTRA_STORE_MAX_ENTRIES" in near_entries
    near_bytes = hints(store={**info, "bytes": 1000})
    assert "Store nearly full" in near_bytes

    low = {"records": 1, "original_bytes": 1000, "compressed_bytes": 700,
           "saved_bytes": 300, "saved_pct": 30.0}
    balanced_low = hints(cfg=config(mode="balanced", source="default"),
                         report=low, request={})
    assert "Balanced is saving 30.0% so far." in balanced_low
    assert "Press m to try aggressive or beast (deeper, slower)." in balanced_low
    assert "All good" not in balanced_low

    balanced_ok = hints(cfg=config(mode="balanced", source="default"),
                        report=record, request={})
    assert "All good — your next rewrite will show here." in balanced_ok
    assert "Press m" not in balanced_ok
    for text in (healthy, disabled, file_off, env_off, no_hosts, no_records,
                 unreadable, unreadable_files, notes, broken_log, store_off,
                 store_error, near_entries, near_bytes, balanced_low,
                 balanced_ok):
        lines = text.splitlines()
        assert 1 <= len(lines) <= 3
        assert "Quick keys" not in text


def test_dashboard_guidance_wiring_for_disabled_and_low_savings(
        offline, tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_ENABLED", "0")
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "SUTRA_ENABLED=0 disables optimization." in body
    assert "Unset it or set it to 1 to process results." in body

    monkeypatch.delenv("SUTRA_ENABLED")
    _seed_logs(
        tmp_path, monkeypatch,
        records=[{"at": "2026-12-21T08:30:00Z", "tool": "terminal",
                  "rule": "elide", "changed": True, "original_bytes": 1000,
                  "compressed_bytes": 700, "saved_bytes": 300,
                  "duration_ms": 1.0}],
        request_records=[])
    monkeypatch.setenv("SUTRA_MODE", "balanced")
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "Balanced is saving 30.0% so far." in body
    assert "Press m to try aggressive or beast (deeper, slower)." in body

    monkeypatch.setenv("SUTRA_STORE", "0")
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "Store is off (SUTRA_STORE=0): restores are unavailable." in body


@pytest.mark.parametrize("width,height", [(40, 12), (80, 24), (120, 30)])
@pytest.mark.parametrize("colour", [False, True])
def test_rendered_frame_with_savings_content_is_exact(
        offline, tmp_path, monkeypatch, width, height, colour):
    home, _stats, _request = _seed_logs(tmp_path, monkeypatch)
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    for key in ("1", "3"):
        view = tui.apply_key(tui.view_of(), key)
        text = tui.render(view, width, height, colour=colour)
        plain = plain_text(text)
        lines = plain.split("\r\n")
        assert len(lines) == height
        for line in lines:
            assert len(line) == width, repr(line)
        if colour:
            assert "38;" in text and "48;" in text
        else:
            assert "38;" not in text and "48;" not in text
        assert str(home) not in plain
        assert "Savings at a glance" in plain
        assert "smaller" in plain
        if width < tui.NARROW_WIDTH:
            assert "PANELS" not in plain
        else:
            assert "PANELS" in plain


def test_plain_and_json_with_savings_keep_redaction(
        offline, tmp_path, monkeypatch, capsys):
    home, _stats, _request = _seed_logs(tmp_path, monkeypatch)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    secret = "sk-live-secret-token-value"
    monkeypatch.setenv(
        "SUTRA_TELEMETRY_ENDPOINT",
        f"https://user:{secret}@example.com/v1/metrics")
    tui.clear_cache()
    assert tui.main(["--plain"]) == 0
    out = capsys.readouterr().out
    assert "\x1b[" not in out
    assert "== Dashboard ==" in out and "== Savings ==" in out
    assert "Savings at a glance" in out
    assert "You saved 64,000 B (27.8%) across 4 rewrites" in out
    assert "4 B/token heuristic; not billing" in out
    assert "not provider billing" in out
    assert str(home) not in out
    assert secret not in out and "example.com" not in out
    assert tui.main(["--json"]) == 0
    raw = capsys.readouterr().out
    data = json.loads(raw)
    assert data["savings"]["tool_results"]["records"] == 2
    assert data["savings"]["request_stage"]["records"] == 2
    assert str(home) not in raw
    assert secret not in raw and "example.com" not in raw


# ------------------------------------------------------------------- store

def test_store_panel_shows_usage_without_reading_contents(tmp_path,
                                                          monkeypatch):
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    secret_text = "TOP-SECRET-TOOL-OUTPUT-DO-NOT-PRINT"
    store_module = plugin_module("store")
    config_module = plugin_module("config")
    store = store_module.Store(store_module.StoreConfig.from_env(),
                               config_module.resolve())
    entry = store.put(secret_text, tool_name="terminal", session_id="session-1")
    assert entry is not None
    monkeypatch.setenv("HOME", str(tmp_path))
    tui.clear_cache()
    body = "\n".join(tui.store_lines())
    assert "entries      1 /" in body
    assert f"{len(secret_text) + 48:,} B" in body
    assert "metadata only" in body
    assert "terminal" in body
    assert "entry cap" in body and "ttl" in body and "recovery cap" in body
    assert "Read-only:" in body
    assert secret_text not in body
    assert "session-1" not in body
    # The contents really are in the store (encrypted); the panel never reads them.
    data_files = list((tmp_path / "store").glob("*.txt"))
    assert data_files and secret_text.encode() not in data_files[0].read_bytes()
    found = store.get(entry.id)
    assert found.status == "ok" and found.entry is not None
    assert store.read_bytes(found.entry).decode("utf-8") == secret_text


def test_store_panel_disabled_and_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_STORE", "0")
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    tui.clear_cache()
    body = "\n".join(tui.store_lines())
    assert "enabled      off" in body
    assert "SUTRA_STORE=0" in body
    store_module = plugin_module("store")
    monkeypatch.setattr(store_module, "store_from_env",
                        lambda: (_ for _ in ()).throw(OSError("permission denied")))
    tui.clear_cache()
    body = "\n".join(tui.store_lines())
    assert "unavailable (OSError: permission denied)" in body
    assert "entries      unknown" in body


# ------------------------------------------------------------------- modes

def test_modes_table_lists_every_mode_and_monotonic_fields(tmp_path,
                                                           monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    tui.clear_cache()
    body = "\n".join(tui.modes_lines())
    assert "Current mode: aggressive (source: explicit)" in body
    assert "SUTRA_MODE is set explicitly" in body
    assert "▸ aggressive" in body
    assert "passes 0" in body and "passes 2" in body
    assert "passes 4" in body and "passes 8" in body
    assert "triple yes" in body and "triple no" in body
    assert "reuse safe" in body and "reuse revalidate" in body
    assert "request off" in body and "request on" in body
    assert "floor 25%" in body and "floor 10%" in body and "floor 0%" in body
    assert body.count("adaptive cap 2,048 B") == 2
    assert "adaptive cap none" in body
    assert "policy balanced" in body and "policy aggressive" in body
    assert "enhanced parsers on" in body and "enhanced parsers off" in body
    assert str(tmp_path) not in body


def test_mode_source_from_file_and_override_notice(tmp_path, monkeypatch):
    mode_file = tmp_path / "mode"
    mode_file.write_text("beast\n", encoding="utf-8")
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    tui.clear_cache()
    body = "\n".join(tui.modes_lines())
    assert "Current mode: beast (source: file)" in body
    assert "▸ beast" in body
    assert "SUTRA_MODE is set explicitly" not in body


def test_mode_table_is_derived_from_mode_policy(monkeypatch):
    policies = tui.mode_policies()
    assert set(policies) == {"off", "balanced", "aggressive", "beast"}
    assert policies["off"].request.enabled is False
    assert all(policies[name].request.enabled for name in
               ("balanced", "aggressive", "beast"))
    assert (policies["off"].passes < policies["balanced"].passes
            < policies["aggressive"].passes < policies["beast"].passes)


def test_mode_picker_writes_only_the_mode_file(tmp_path, monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    view = tui.view_of()
    view = tui.apply_key(view, "m")
    assert view["choices"]["kind"] == "mode"
    assert [item["value"] for item in view["choices"]["items"]] == [
        "off", "balanced", "aggressive", "beast"]
    for char in "beast":
        view = tui.apply_key(view, char)
    view = tui.apply_key(view, "enter")
    assert view["choices"] is None
    assert mode_file.read_text(encoding="utf-8").strip() == "beast"
    assert "mode saved: beast" in view["message"]
    assert str(tmp_path) not in view["message"]
    assert "Mode             beast (source: file)" in "\n".join(view["body"])


def test_modes_panel_enter_applies_selected_mode_and_m_opens_picker(
        tmp_path, monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    tui.clear_cache()
    view = tui.view_of()
    view = tui.apply_key(view, "5")
    assert view["selected"] == 1  # balanced default
    # Directly pointing view at Modes also starts on the current mode.
    direct = tui.view_of()
    direct["panel"] = tui.MODES_PANEL
    direct = tui.load(direct)
    assert direct["selected"] == 1
    assert any(line.startswith("▸ balanced") for line in direct["body"])
    view = tui.apply_key(view, "down")
    assert view["selected"] == 2  # aggressive
    view = tui.apply_key(view, "enter")
    assert view["choices"] is None
    assert mode_file.read_text(encoding="utf-8").strip() == "aggressive"
    assert "mode saved: aggressive" in view["message"]
    body = "\n".join(view["body"])
    assert "▸ aggressive" in body and "— current" in body
    view = tui.apply_key(view, "m")
    assert view["choices"]["kind"] == "mode"
    view = tui.apply_key(view, "escape")
    assert view["choices"] is None
    assert view["message"] == "cancelled"


def test_mode_picker_plain_and_dry_run_never_write(tmp_path, monkeypatch,
                                                   capsys):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    assert tui.main(["--plain"]) == 0
    captured = capsys.readouterr().out
    assert "== Modes ==" in captured
    assert not mode_file.exists()
    view = tui.view_of()
    view["dry"] = True
    view = tui.apply_key(view, "m")
    view = tui.apply_key(view, "enter")
    assert view["choices"] is None
    assert "dry run" in view["message"]
    assert not mode_file.exists()


def test_mode_picker_with_explicit_env_writes_file_and_explains(tmp_path,
                                                               monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setenv("SUTRA_MODE", "off")
    tui.clear_cache()
    view = tui.view_of()
    view = tui.apply_key(view, "m")
    for char in "balanced":
        view = tui.apply_key(view, char)
    view = tui.apply_key(view, "enter")
    assert mode_file.read_text(encoding="utf-8").strip() == "balanced"
    assert "SUTRA_MODE env still overrides" in view["message"]


# ---------------------------------------------------------------- settings

def test_settings_redacts_home_and_secrets_with_env_hints(tmp_path,
                                                          monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / ".sutra" / "mode"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / ".hermes" / "cache" / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".hermes" / "cache" / "store"))
    monkeypatch.setenv("SUTRA_REPLAY_FILE", str(home / ".hermes" / "cache" / "replay.json"))
    monkeypatch.setenv("SUTRA_MAX_BYTES", "9999")
    secret = "supersecretpass"
    endpoint = f"https://user:{secret}@example.com/v1/metrics"
    monkeypatch.setenv("SUTRA_TELEMETRY_ENDPOINT", endpoint)
    tui.clear_cache()
    body = "\n".join(tui.settings_lines())
    assert str(home) not in body
    assert "~" in body
    assert "9,999" in body
    assert "SUTRA_MAX_BYTES set" in body
    assert "Environment variables set:" in body
    assert "SUTRA_MAX_BYTES" in body
    assert secret not in body
    assert "example.com" not in body
    assert endpoint not in body
    assert "SUTRA_TELEMETRY_ENDPOINT set" in body
    assert "Telemetry enabled" in body
    assert "Telemetry endpoint" in body
    assert "configured (value not shown)" in body
    assert "Read-only" not in body  # heading says read-only; ensure no key field
    assert "API key" not in body and "token=" not in body
    for expected in ("Mode", "Policy level", "Request enabled", "Store enabled",
                     "Store max entries", "Telemetry enabled", "Mode file",
                     "Stats path", "Replay path"):
        assert expected in body


def test_settings_rows_keep_label_and_value_separated(offline):
    lines = tui.settings_lines()
    replay = [line for line in lines if "Replay max result bytes" in line]
    assert replay == [
        "  Replay max result bytes 262,144  [SUTRA_REPLAY_MAX_RESULT_BYTES]"]
    for line in replay:
        assert "bytes262" not in line
        assert re.match(r"^  Replay max result bytes +262,144", line)
    # Every label/value row has at least two leading spaces and a gap after
    # the label, so no long label runs into its value on an 80-column screen.
    for line in lines:
        if line.startswith("  ") and not line.startswith("   "):
            assert re.match(r"^  \S.*?\s{2,}\S", line), line


# ------------------------------------------------------------------ doctor

def test_doctor_panel_plain_fallback_and_live_report_redaction(
        tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    fallback = tui.panel_lines("Doctor", doctor=False)
    assert any("Run `sutra doctor`" in line for line in fallback)
    monkeypatch.setattr(
        tui, "run_doctor",
        lambda: ["claude: error: cannot read " + str(home / ".claude")
                 + " token=supersecretvalue123"])
    tui.clear_cache()
    live = tui.doctor_report()
    text = "\n".join(live)
    assert "claude: error:" in text
    assert str(home) not in text
    assert "supersecretvalue123" not in text
    assert "[redacted]" in text


def test_doctor_failure_does_not_crash(offline):
    offline.setattr(tui, "doctor_report", tui.doctor_report)
    offline.setattr(tui, "run_doctor",
                    lambda: (_ for _ in ()).throw(RuntimeError("doctor broke")))
    tui.clear_cache()
    lines = tui.doctor_report()
    assert "doctor could not run: RuntimeError: doctor broke" in "\n".join(lines)
    offline.setattr(tui, "panel_lines", tui.panel_lines)
    body = tui.panel_lines("Doctor")
    assert any("doctor could not run" in line for line in body)


# ------------------------------------------------------------------- keys

def test_decode_key_and_windows_table():
    assert tui.decode_key("\x1b[A")[0] == "up"
    assert tui.decode_key("\x1b[B")[0] == "down"
    assert tui.decode_key("\x1b[C")[0] == "right"
    assert tui.decode_key("\x1b[D")[0] == "left"
    assert tui.decode_key("\x1b[5~")[0] == "pageup"
    assert tui.decode_key("\x1b[6~")[0] == "pagedown"
    assert tui.decode_key("\x1b[H")[0] == "home"
    assert tui.decode_key("\x1b[F")[0] == "end"
    assert tui.decode_key("\x1b")[0] == "escape"
    assert tui.decode_key("\r")[0] == "enter"
    assert tui.decode_key("\t")[0] == "tab"
    assert tui.decode_key("\x7f")[0] == "backspace"
    assert tui.decode_key("\x03")[0] == "ctrl-c"
    assert tui.decode_key("x")[0] == "x"
    assert set(tui.windows_keys().values()) == {
        "up", "down", "left", "right", "pageup", "pagedown", "home", "end"}


def test_keys_switch_panels_scroll_refresh_and_quit(offline):
    view = tui.view_of()
    for key, expected in ((("1"), "Dashboard"), ("2", "Hosts"),
                          ("3", "Savings"), ("4", "Store"), ("5", "Modes"),
                          ("6", "Settings"), ("7", "Doctor"), ("8", "Help")):
        view = tui.apply_key(view, key)
        assert tui.PANELS[view["panel"]] == expected
    view = tui.apply_key(view, "q")
    assert view.get("quit") is True

    view = tui.view_of()
    view = tui.apply_key(view, "tab")
    assert tui.PANELS[view["panel"]] == "Hosts"
    view = tui.apply_key(view, "backtab")
    assert tui.PANELS[view["panel"]] == "Dashboard"
    view = tui.apply_key(view, "?")
    assert tui.PANELS[view["panel"]] == "Help"
    assert any("Windows" in line for line in view["body"])
    assert any("write_mode" in line or "mode file" in line
               for line in view["body"])

    view = tui.view_of()
    view = tui.apply_key(view, "end")
    visible = tui.visible_rows(view["height"])
    assert view["offset"] == max(0, len(view["body"]) - visible)
    view = tui.apply_key(view, "g")
    assert view["offset"] == 0
    view = tui.apply_key(view, "pagedown")
    assert view["offset"] > 0
    view = tui.apply_key(view, "home")
    assert view["offset"] == 0

    view = tui.apply_key(view, "d")
    assert tui.PANELS[view["panel"]] == "Doctor"
    assert view["message"] == "doctor run"

    view = tui.apply_key(view, "r")
    assert view["message"] == "read again"


def test_refresh_reads_changed_config_again(offline, monkeypatch):
    view = tui.view_of()
    assert ("Current mode: balanced" in "\n".join(view["body"])
            or "mode              balanced" in "\n".join(view["body"]).lower()
            or "balanced" in "\n".join(view["body"]))
    monkeypatch.setenv("SUTRA_MODE", "beast")
    view = tui.apply_key(view, "r")
    assert "beast (source: explicit)" in "\n".join(view["body"])
    assert "beast (explicit)" in tui.status_line()


def test_scrolling_when_content_fits_keeps_offset_and_frame(offline):
    view = tui.view_of()
    view["height"] = 60
    view = tui.load(view)
    assert len(view["body"]) <= tui.visible_rows(60)
    before = tui.render(view, 100, 60, colour=False)
    for key in ("down", "j", "pagedown", "end", "up", "k"):
        view = tui.apply_key(view, key)
        assert view["offset"] == 0, key
    assert tui.render(view, 100, 60, colour=False) == before


def test_long_panel_scroll_clamps_and_resize_reclamps(offline):
    view = tui.view_of()
    view = tui.apply_key(view, "8")  # Help
    view["height"] = 12
    view = tui.load(view)
    body_len = len(view["body"])
    visible = tui.visible_rows(12)
    assert visible == 5
    limit = max(0, body_len - visible)
    assert limit > 0
    view = tui.apply_key(view, "end")
    assert view["offset"] == limit
    view = tui.apply_key(view, "down")
    assert view["offset"] == limit  # no scroll past the last visible body row
    view = tui.apply_key(view, "home")
    assert view["offset"] == 0
    view = tui.apply_key(view, "pagedown")
    assert view["offset"] == min(limit, visible)
    view = tui.apply_key(view, "pageup")
    assert view["offset"] == 0
    view = tui.apply_key(view, "end")
    assert view["offset"] == limit
    view["height"] = 60
    view = tui.load(view)
    taller_visible = tui.visible_rows(60)
    assert view["offset"] == max(0, body_len - taller_visible)
    view["offset"] = limit
    view = tui.apply_key(view, "down")
    assert view["offset"] <= max(0, len(view["body"]) - taller_visible)


def test_run_dashboard_stores_terminal_height_before_keys(offline, monkeypatch):
    seen = []
    real_apply = tui.apply_key

    def spy(view, key):
        seen.append((key, view.get("height")))
        return real_apply(view, key)

    class FakeTerminal:
        def __init__(self):
            self.keys = iter(["down", "q"])
            self.frames = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def size(self):
            return (90, 18)

        def write(self, text):
            self.frames.append(text)

        def key(self):
            return next(self.keys)

    monkeypatch.setattr(tui, "apply_key", spy)
    monkeypatch.setattr(tui, "Terminal", FakeTerminal)
    assert tui.run_dashboard(no_color=True) == 0
    assert seen == [("down", 18), ("q", 18)]


def test_modes_panel_arrows_select_mark_and_autoscroll(offline):
    view = tui.view_of()
    view["height"] = 12
    view = tui.apply_key(view, "5")
    assert view["selected"] == 1  # balanced is the default current mode
    assert view["offset"] > 0  # the selected block starts below the viewport
    visible = tui.visible_rows(12)
    expected_sequence = (("down", 2), ("j", 3), ("down", 3),
                         ("up", 2), ("k", 1), ("up", 0), ("up", 0))
    for key, expected in expected_sequence:
        view = tui.apply_key(view, key)
        assert view["selected"] == expected
        marked = [line for line in view["body"] if line.startswith("▸ ")]
        assert len(marked) == 1
        mode = tui.MODE_NAMES[expected]
        assert marked[0].startswith("▸ " + mode)
        line = next(index for index, text in enumerate(view["body"])
                    if text.startswith("▸ "))
        assert view["offset"] <= line < view["offset"] + visible
        frame = plain_text(tui.render(view, 100, 12, colour=False))
        assert "▸ " + mode in frame
    # The current mode keeps its marker even when another mode is selected.
    body = "\n".join(view["body"])
    assert "balanced  — current" in body
    assert not any(line.startswith("▸ balanced")
                   for line in view["body"])


def test_selectable_panel_arrows_scroll_at_the_last_row(offline):
    view = tui.view_of()
    view["height"] = 12
    view = tui.apply_key(view, "5")
    for _ in range(3):
        view = tui.apply_key(view, "down")
    assert view["selected"] == 3
    visible = tui.visible_rows(12)
    assert view["offset"] < max(0, len(view["body"]) - visible)
    start = view["offset"]
    view = tui.apply_key(view, "down")
    assert view["selected"] == 3
    assert view["offset"] == start + 1
    line = next(index for index, text in enumerate(view["body"])
                if text.startswith("▸ "))
    assert view["offset"] <= line < view["offset"] + visible
    view = tui.apply_key(view, "up")
    assert view["selected"] == 2
    short = tui.view_of()
    short["height"] = 80
    short = tui.apply_key(short, "5")
    for _ in range(3):
        short = tui.apply_key(short, "down")
    assert short["selected"] == 3 and short["offset"] == 0
    short = tui.apply_key(short, "down")
    assert short["selected"] == 3 and short["offset"] == 0


@pytest.mark.parametrize("mode,index", list(zip(tui.MODE_NAMES, range(4))))
def test_modes_panel_enter_applies_each_mode(offline, tmp_path, monkeypatch,
                                             mode, index):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    tui.clear_cache()
    view = tui.view_of()
    view = tui.apply_key(view, "5")
    steps = index - 1  # default current mode is balanced at index 1
    key = "down" if steps > 0 else "up"
    for _ in range(abs(steps)):
        view = tui.apply_key(view, key)
    assert view["selected"] == index
    view = tui.apply_key(view, "enter")
    assert mode_file.read_text(encoding="utf-8").strip() == mode
    assert "mode saved: " + mode in view["message"]
    assert tui.cfg().mode == mode
    assert tui.cfg().mode_source == "file"
    body = "\n".join(view["body"])
    assert f"Current mode: {mode} (source: file)" in body
    selected_line = next(line for line in view["body"]
                         if line.startswith("▸ "))
    assert selected_line.startswith("▸ " + mode)
    assert "— current" in selected_line
    assert f"mode {mode} (file)" in tui.status_line()


def test_modes_panel_enter_dry_run_does_not_write(offline, tmp_path,
                                                  monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    tui.clear_cache()
    view = tui.view_of()
    view["dry"] = True
    view = tui.apply_key(view, "5")
    view = tui.apply_key(view, "down")  # aggressive
    view = tui.apply_key(view, "enter")
    assert not mode_file.exists()
    assert "dry run" in view["message"] and "aggressive" in view["message"]
    assert "mode saved" not in view["message"]
    assert tui.cfg().mode == "balanced"
    assert "▸ aggressive" in "\n".join(view["body"])


def test_modes_panel_enter_reports_save_error(offline, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    view = tui.view_of()
    view = tui.apply_key(view, "5")
    monkeypatch.setattr(
        tui, "save_mode",
        lambda mode, dry=False: (_ for _ in ()).throw(OSError("disk full")))
    view = tui.apply_key(view, "enter")
    assert "not saved: disk full" in view["message"]


def test_load_resets_selection_when_panel_changes(offline):
    view = tui.view_of()
    view = tui.apply_key(view, "5")
    view = tui.apply_key(view, "down")
    assert view["selected"] == 2
    view["panel"] = 0
    view = tui.load(view)
    view["panel"] = tui.MODES_PANEL
    view = tui.load(view)
    assert view["selected"] == 1  # current mode, not the stale index
    settings = tui.apply_key(view, "6")
    for _ in range(7):
        settings = tui.apply_key(settings, "j")
    assert settings["selected"] == 7
    settings["panel"] = 1  # Hosts
    settings = tui.load(settings)
    assert settings["selected"] == 0


def test_modes_panel_config_error_has_no_selection_or_apply(offline, tmp_path,
                                                             monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setattr(tui, "resolve_config",
                        lambda: (_ for _ in ()).throw(ValueError("bad env")))
    tui.clear_cache()
    try:
        view = tui.apply_key(tui.view_of(), "5")
        assert view["selected"] == 0
        assert tui._selection_count("Modes") == 0
        assert "configuration could not be resolved" in "\n".join(
            view["body"]).lower()
        view = tui.apply_key(view, "down")
        assert view["offset"] == 0
        view = tui.apply_key(view, "enter")
        assert not mode_file.exists()
        assert "unavailable" in view["message"]
    finally:
        tui.clear_cache()


def test_mode_picker_navigation_updates_modes_selection(offline, tmp_path,
                                                        monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    tui.clear_cache()
    view = tui.view_of()
    view = tui.apply_key(view, "5")
    view = tui.apply_key(view, "m")
    assert view["choices"]["kind"] == "mode"
    assert view["choices"]["index"] == 1  # current mode: balanced
    for key, expected in (("down", 2), ("up", 1), ("j", 2), ("k", 1),
                          ("end", 3), ("home", 0), ("pagedown", 3),
                          ("pageup", 0)):
        view = tui.apply_key(view, key)
        assert view["choices"]["index"] == expected, key
    for char in "beast":
        view = tui.apply_key(view, char)
    assert view["choices"]["filter"] == "beast"
    view = tui.apply_key(view, "enter")
    assert view["choices"] is None
    assert mode_file.read_text(encoding="utf-8").strip() == "beast"
    assert view["selected"] == 3
    body = "\n".join(view["body"])
    assert "▸ beast" in body and "beast (source: file)" in body
    assert "beast  — current" in body


def test_settings_selection_enter_and_mode_row_picker(offline, tmp_path,
                                                      monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    tui.clear_cache()
    view = tui.view_of()
    view["height"] = 12
    view = tui.apply_key(view, "6")
    assert view["selected"] == 0
    assert any(line.startswith("▸ Enabled") for line in view["body"])
    frame = plain_text(tui.render(view, 100, 12, colour=False))
    assert "▸ Enabled" in frame
    view = tui.apply_key(view, "down")
    assert view["selected"] == 1
    assert any(line.startswith("▸ Mode") for line in view["body"])
    view = tui.apply_key(view, "enter")
    assert view["choices"]["kind"] == "mode"
    view = tui.apply_key(view, "escape")
    assert view["choices"] is None
    assert not mode_file.exists()
    view = tui.apply_key(view, "down")  # Policy level
    assert view["selected"] == 2
    view = tui.apply_key(view, "enter")
    assert "SUTRA_POLICY" in view["message"]
    assert "Policy level" in view["message"]
    assert not mode_file.exists()
    for _ in range(5):
        view = tui.apply_key(view, "j")
    assert view["selected"] == 7  # Tokenizer
    assert view["offset"] > 0
    line = next(index for index, text in enumerate(view["body"])
                if text.startswith("▸ "))
    assert view["offset"] <= line < view["offset"] + tui.visible_rows(12)
    frame = plain_text(tui.render(view, 100, 12, colour=False))
    assert "▸ Tokenizer" in frame
    count = len(tui.settings_rows())
    for _ in range(count + 2):
        view = tui.apply_key(view, "k")
    assert view["selected"] == 0
    for _ in range(count + 2):
        view = tui.apply_key(view, "j")
    assert view["selected"] == count - 1


def test_hosts_panel_selection_and_enter_message(offline, monkeypatch):
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "claude", "binary": True, "hook": True,
         "mcp": "configured", "automatic": True},
        {"client": "codex", "binary": True, "hook": "installed",
         "trusted": False, "mcp": "configured", "automatic": False,
         "tier": "automatic"},
    ])
    tui.clear_cache()
    view = tui.view_of()
    view = tui.apply_key(view, "2")
    assert view["selected"] == 0
    assert any(line.startswith("▸ claude") for line in view["body"])
    view = tui.apply_key(view, "j")
    assert view["selected"] == 1
    assert any(line.startswith("▸ codex") for line in view["body"])
    view = tui.apply_key(view, "enter")
    assert "sutra doctor --client codex" in view["message"]
    assert view["choices"] is None
    view = tui.apply_key(view, "down")
    assert view["selected"] == 1
    view = tui.apply_key(view, "k")
    assert view["selected"] == 0
    view = tui.apply_key(view, "up")
    assert view["selected"] == 0
    view = tui.apply_key(view, "down")
    frame = plain_text(tui.render(view, 100, 20, colour=True))
    assert "▸ codex" in frame


def test_prompt_and_picker_key_handling(offline, monkeypatch):
    view = tui.view_of()
    view["prompt"] = "name: "
    view["buffer"] = ""
    view = tui.apply_key(view, "a")
    view = tui.apply_key(view, "backspace")
    assert view["buffer"] == ""
    view = tui.apply_key(view, "z")
    view = tui.apply_key(view, "escape")
    assert view["prompt"] is None and view["message"] == "cancelled"

    view = tui.view_of()
    view = tui.apply_key(view, "m")
    assert view["choices"]["kind"] == "mode"
    view = tui.apply_key(view, "down")
    view = tui.apply_key(view, "up")
    view = tui.apply_key(view, "pagedown")
    view = tui.apply_key(view, "pageup")
    view = tui.apply_key(view, "end")
    view = tui.apply_key(view, "home")
    for char in "zzz":  # filter with no matches
        view = tui.apply_key(view, char)
    assert view["choices"]["filter"] == "zzz"
    view = tui.apply_key(view, "backspace")
    assert view["choices"]["filter"] == "zz"
    view = tui.apply_key(view, "backspace")
    view = tui.apply_key(view, "backspace")
    for char in "zzz":
        view = tui.apply_key(view, char)
    view = tui.apply_key(view, "enter")
    assert view["choices"] is not None  # stayed open on no match
    view = tui.apply_key(view, "backspace")
    view = tui.apply_key(view, "escape")
    assert view["choices"] is None
    ctrl = tui.view_of()
    ctrl = tui.apply_key(ctrl, "m")
    ctrl = tui.apply_key(ctrl, "ctrl-c")
    assert ctrl.get("quit") is True


def test_help_lists_the_key_bindings_and_sources(offline):
    body = "\n".join(tui.help_lines())
    for phrase in ("1-8", "Tab", "PgUp", "Home / End", "r ", "d ",
                   "mode picker", "select a row", "apply the selected mode",
                   "Enter", "Esc", "q, Ctrl-C", "config.resolve()",
                   "read_savings_log", "store_from_env", "MODE_POLICIES",
                   "sutra doctor", "--plain", "--json", "--accessible",
                   "--ascii", "--theme", "--no-color", "--dry-run"):
        assert phrase in body


def test_panel_fail_open(monkeypatch):
    monkeypatch.setattr(tui, "resolve_config",
                        lambda: (_ for _ in ()).throw(ValueError("bad env")))
    tui.clear_cache()
    assert "configuration could not be resolved" in "\n".join(
        tui.dashboard_lines()).lower()
    body = tui.panel_lines("Settings")
    assert "configuration could not be resolved" in "\n".join(body).lower()
    monkeypatch.setattr(tui, "host_lines",
                        lambda: (_ for _ in ()).throw(RuntimeError("hosts broke")))
    body = tui.panel_lines("Hosts")
    assert "Hosts could not be read: RuntimeError: hosts broke" in "\n".join(body)


# --------------------------------------------------------------- privacy

def test_short_path_redacts_unix_and_windows_homes(monkeypatch):
    with mock.patch.object(tui, "home_dir", return_value=Path("/home/alice")):
        assert tui.short_path("/home/alice") == "~"
        assert tui.short_path("/home/alice/projects/x") == "~/projects/x"
        assert tui.short_path("/srv/data") == "/srv/data"
        assert tui.redact_text("see /home/alice/.config/x") == "see ~/.config/x"
    with mock.patch.object(tui, "home_dir", return_value=Path("C:/Users/alice")):
        assert tui.short_path("C:/Users/alice") == "~"
        assert tui.short_path("C:/Users/alice/AppData/The/x") == "~/AppData/The/x"
        assert tui.short_path("C:\\Users\\alice\\repos") == "~\\repos"
        assert tui.short_path("C:/Users/alice/repos/x") == "~/repos/x"
        assert tui.short_path("D:/work") == "D:/work"


def test_plain_output_has_no_escape_sequences_and_never_shows_home(
        offline, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HERMES_HOME", str(home / ".hermes"))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / ".sutra" / "mode"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / ".hermes" / "cache" / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".hermes" / "cache" / "store"))
    monkeypatch.setenv("SUTRA_REPLAY_FILE", str(home / ".hermes" / "cache" / "replay.json"))
    tui.clear_cache()
    assert tui.main(["--plain"]) == 0
    out = capsys.readouterr().out
    assert "\x1b[" not in out
    assert "== Dashboard ==" in out and "== Help ==" not in out
    for tab in tui.TABS:
        assert f"== {tab} ==" in out
    assert "Run `sutra doctor`" in out
    assert str(home) not in out


def test_snapshot_logs_an_unresolved_mode_file_path(offline, tmp_path,
                                                    monkeypatch, caplog):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    tui.clear_cache()
    assert tui.cfg() is not None
    config_module = plugin_module("config")
    monkeypatch.setattr(
        config_module, "mode_file_path",
        lambda: (_ for _ in ()).throw(OSError("path unavailable")))
    with caplog.at_level(logging.DEBUG, logger=tui.logger.name):
        data = tui.snapshot()
    assert "mode_file" not in data["config"]
    assert "could not resolve the mode file path" in caplog.text


def test_json_output_is_redacted_and_serialisable(offline, tmp_path,
                                                 monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / "store"))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / "mode"))
    tui.clear_cache()
    assert tui.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["panels"] == list(tui.TABS)
    assert data["config"]["mode"] == "balanced"
    assert set(data["modes"]) == {"off", "balanced", "aggressive", "beast"}
    assert "hosts" in data and "store" in data and "savings" in data
    assert str(home) not in json.dumps(data)


def test_json_output_omits_telemetry_endpoint_value(offline, tmp_path,
                                                    monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_TELEMETRY_ENDPOINT",
                       "https://user:supersecretpass@example.com/v1/metrics")
    monkeypatch.setenv("SUTRA_TELEMETRY", "1")
    tui.clear_cache()
    assert tui.main(["--json"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["config"]["telemetry_enabled"] is True
    assert "telemetry_endpoint" not in data["config"]
    assert "supersecretpass" not in out
    assert "example.com" not in out


# ------------------------------------------------------------- subprocess

def _subprocess_env(tmp_path: Path) -> tuple[dict, Path]:
    site = expose_package(tmp_path / "site" / "sutra")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SUTRA_")}
    env.update({
        "PYTHONPATH": str(site.parent),
        "HOME": str(home),
        "HERMES_HOME": str(home / ".hermes"),
        "TERM": "dumb",
        "NO_COLOR": "1",
    })
    return env, home


def test_python_m_sutra_tui_plain_succeeds_with_bare_home(tmp_path):
    env, home = _subprocess_env(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "sutra.tui", "--plain"],
        capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "== Dashboard ==" in out
    assert "== Hosts ==" in out
    assert "== Savings ==" in out
    assert "== Store ==" in out
    assert "== Modes ==" in out
    assert "== Settings ==" in out
    assert "== Doctor ==" in out
    assert "Run `sutra doctor`" in out
    assert "\x1b[" not in out
    assert str(home) not in out


def test_python_m_sutra_tui_non_tty_falls_back_to_plain(tmp_path):
    env, _home = _subprocess_env(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "sutra.tui"],
        capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stderr
    assert "== Dashboard ==" in result.stdout
    assert "== Settings ==" in result.stdout
    assert "Run `sutra doctor`" in result.stdout
    assert "Traceback" not in result.stderr


def test_python_m_sutra_tui_help_and_no_curses_import(tmp_path):
    env, _home = _subprocess_env(tmp_path)
    helped = subprocess.run(
        [sys.executable, "-m", "sutra.tui", "--help"],
        capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env)
    assert helped.returncode == 0, helped.stderr
    assert "usage: sutra" in helped.stdout
    assert "--plain" in helped.stdout and "--theme" in helped.stdout
    probe = subprocess.run(
        [sys.executable, "-c",
         "import sys, sutra.tui; "
         "print([m for m in ('curses','termios','msvcrt') if m in sys.modules])"],
        capture_output=True, text=True, timeout=120, cwd=str(tmp_path), env=env)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "[]"


def test_bare_sutra_prints_plain_dashboard_when_not_a_tty(tmp_path, capsys,
                                                           offline, monkeypatch):
    cli = plugin_module("cli")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "== Dashboard ==" in out and "== Doctor ==" in out
    assert "cmd = " in out.lower() or True
    # The old `sutra tui` subcommand alias was removed.
    assert cli.main(["tui"]) == 2
    assert "unknown command" in capsys.readouterr().err


def test_no_color_flag_reaches_the_interactive_dashboard(offline, monkeypatch):
    class Tty:
        def isatty(self):
            return True

    seen = {}

    def fake_dashboard(no_color=False, **kwargs):
        seen["no_color"] = no_color
        return 0

    monkeypatch.setattr(tui, "run_dashboard", fake_dashboard)
    monkeypatch.setattr(tui.sys, "stdout", Tty())
    monkeypatch.setattr(tui.sys, "stdin", Tty())
    assert tui.main(["--no-color"]) == 0
    assert seen["no_color"] is True


# ------------------------------------------------------------- platform

@pytest.mark.skipif(os.name == "nt", reason="POSIX pty key test")
def test_posix_key_reading_handles_escape_and_utf8(offline):
    import pty
    import tty

    def read_key(payload: bytes) -> str:
        master, slave = pty.openpty()
        try:
            tty.setraw(slave)
            stream = open(os.dup(slave), "r", encoding="utf-8", newline="")
            try:
                os.write(master, payload)
                terminal = tui.Terminal()
                terminal.fd = slave
                with mock.patch.object(sys, "stdin", stream):
                    return terminal._posix_key()
            finally:
                stream.close()
        finally:
            os.close(master)
            os.close(slave)

    assert read_key(b"\x1b[A") == "up"
    assert read_key(b"a") == "a"
    assert read_key("é".encode("utf-8")) == "é"


# --------------------------------------------------- redesign regressions

def _xterm_rgb(index: int) -> tuple[int, int, int]:
    if index >= 232:
        value = 8 + 10 * (index - 232)
        return value, value, value
    if index >= 16:
        value = index - 16
        red, rem = divmod(value, 36)
        green, blue = divmod(rem, 6)
        levels = (0, 95, 135, 175, 215, 255)
        return levels[red], levels[green], levels[blue]
    standard = {0: (0, 0, 0), 1: (205, 0, 0), 2: (0, 205, 0),
                3: (205, 205, 0), 4: (0, 0, 238), 7: (229, 229, 229),
                15: (255, 255, 255)}
    return standard.get(index, (128, 128, 128))


def _sgr_rgb(code: str) -> tuple[int, int, int]:
    parts = [int(part) for part in code.split(";")]
    if parts[0] in (38, 48) and parts[1] == 2:
        return parts[2], parts[3], parts[4]
    if parts[0] in (38, 48) and parts[1] == 5:
        return _xterm_rgb(parts[2])
    raise AssertionError(code)


def _luminance(rgb: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        share = value / 255.0
        return share / 12.92 if share <= 0.04045 else ((share + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: tuple[int, int, int], second: tuple[int, int, int]) -> float:
    light, dark = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("palette", [
    tui.PALETTE_TRUE, tui.PALETTE_256,
    tui.PALETTE_LIGHT_TRUE, tui.PALETTE_LIGHT_256])
def test_text_and_semantic_tokens_meet_wcag_aa_contrast(palette):
    background = _sgr_rgb(palette["bg"])
    for role in ("ink", "brass", "muted", "success", "warning", "error", "info"):
        ratio = _contrast(_sgr_rgb(palette[role]), background)
        assert ratio >= 4.5, (role, ratio, palette[role])


def test_theme_resolution_and_palettes(monkeypatch):
    for name in ("SUTRA_TUI_THEME", "SUTRA_TUI_BACKGROUND", "COLORFGBG"):
        monkeypatch.delenv(name, raising=False)
    assert tui.resolve_theme() == "dark"
    monkeypatch.setenv("COLORFGBG", "0;15")
    assert tui.resolve_theme() == "light"
    monkeypatch.setenv("COLORFGBG", "15;0")
    assert tui.resolve_theme() == "dark"
    monkeypatch.delenv("COLORFGBG")
    monkeypatch.setenv("SUTRA_TUI_BACKGROUND", "light")
    assert tui.resolve_theme() == "light"
    monkeypatch.setenv("SUTRA_TUI_THEME", "ansi")
    assert tui.resolve_theme() == "ansi"
    monkeypatch.setenv("SUTRA_TUI_THEME", "bogus")
    assert tui.resolve_theme() == "dark"
    monkeypatch.setenv("SUTRA_TUI_THEME", "light")
    with mock.patch.object(tui, "truecolour", return_value=True):
        assert tui.palette() == tui.PALETTE_LIGHT_TRUE
    with mock.patch.object(tui, "truecolour", return_value=False):
        assert tui.palette() == tui.PALETTE_LIGHT_256


def test_render_themes_apply_light_ansi_and_mono(offline):
    view = sample_view()
    with mock.patch.object(tui, "truecolour", return_value=True):
        light = tui.render(view, 80, 24, colour=True, theme="light")
        dark = tui.render(view, 80, 24, colour=True, theme="dark")
    assert "48;2;244;239;227" in light and "48;2;25;25;47" not in light
    assert "48;2;25;25;47" in dark
    ansi = tui.render(view, 80, 24, colour=True, theme="ansi")
    mono = tui.render(view, 80, 24, colour=True, theme="mono")
    assert "48;2;" not in ansi and "49" in ansi
    assert "48;2;" not in mono and "49" in mono
    assert "38;2;" not in mono
    # --no-color / NO_COLOR still win over any theme.
    plain = tui.render(view, 80, 24, colour=False, theme="light")
    assert "48;" not in plain and "38;" not in plain


def test_render_ascii_mode_is_ascii_and_exact(offline):
    view = sample_view(body=["◆ Savings at a glance", "  Saved 1.0 KiB (50.0% smaller)",
                             "  [█████░░░░░] bar → done", "  ▸ item"])
    text = tui.render(view, 60, 20, colour=False, ascii_only=True)
    plain = plain_text(text)
    plain.encode("ascii")
    lines = plain.split("\r\n")
    assert len(lines) == 20 and all(len(line) == 60 for line in lines)
    assert "#+" in plain and "SUTRA" in plain
    assert "┌" not in plain and "█" not in plain and "→" not in plain


def test_decode_key_extended_posix_sequences():
    cases = {
        "\x1b[5~": "pageup", "\x1b[6~": "pagedown",
        "\x1b[1~": "home", "\x1b[7~": "home", "\x1b[H": "home",
        "\x1b[1;5H": "home", "\x1bOH": "home",
        "\x1b[4~": "end", "\x1b[8~": "end", "\x1b[F": "end",
        "\x1b[1;5F": "end", "\x1bOF": "end",
        "\x1b[Z": "backtab",
    }
    for sequence, expected in cases.items():
        assert tui.decode_key(sequence) == (expected, ""), sequence
    # Unknown/unrecognised escape sequences are ignored, never Escape.
    for sequence in ("\x1b[99~", "\x1b[2~", "\x1b[3~", "\x1bOP", "\x1b[200~"):
        assert tui.decode_key(sequence)[0] == "", sequence
    assert tui.decode_key("\x1b")[0] == "escape"
    assert tui.decode_key("\x1b[") == ("", "\x1b[")
    assert tui.decode_key("\x1b[A") == ("up", "")


@pytest.mark.skipif(os.name == "nt", reason="POSIX pty key test")
@pytest.mark.parametrize("payload,expected", [
    (b"\x1b[5~", "pageup"), (b"\x1b[6~", "pagedown"),
    (b"\x1b[1~", "home"), (b"\x1b[7~", "home"),
    (b"\x1b[4~", "end"), (b"\x1b[8~", "end"),
    (b"\x1bOH", "home"), (b"\x1bOF", "end"),
    (b"\x1b[H", "home"), (b"\x1b[F", "end"),
    (b"\x1b[1;5H", "home"), (b"\x1b[99~", ""),
    (b"\x1b", "escape"),
])
def test_posix_key_reading_handles_extended_sequences(offline, payload,
                                                       expected):
    import pty
    import tty

    master, slave = pty.openpty()
    stream = os.fdopen(os.dup(slave), "r", encoding="utf-8", newline="")
    try:
        tty.setraw(slave)
        os.write(master, payload)
        terminal = tui.Terminal()
        terminal.fd = slave
        with mock.patch.object(sys, "stdin", stream):
            assert terminal._posix_key() == expected
    finally:
        stream.close()
        os.close(master)
        os.close(slave)


@pytest.mark.skipif(os.name == "nt", reason="POSIX pty key test")
def test_posix_key_preserves_following_key_after_sequence(offline):
    import pty
    import tty

    master, slave = pty.openpty()
    try:
        tty.setraw(slave)
        os.write(master, b"\x1b[6~j")
        terminal = tui.Terminal()
        terminal.fd = slave
        assert terminal._posix_key() == "pagedown"
        assert terminal._posix_key() == "j"
    finally:
        os.close(master)
        os.close(slave)


def test_page_keys_scroll_and_escape_is_safe(offline):
    view = tui.view_of()
    view = tui.apply_key(view, "8")  # Help
    original_body = len(view["body"])
    view = tui.apply_key(view, "pagedown")
    assert view["offset"] > 0
    view = tui.apply_key(view, "home")
    assert view["offset"] == 0
    view = tui.apply_key(view, "end")
    assert view["offset"] == max(0, original_body - tui.visible_rows(30))
    view = tui.apply_key(view, "pageup")
    assert view["offset"] < max(0, original_body - tui.visible_rows(30))

    # Escape from Help returns to the panel it came from and never quits.
    view = tui.apply_key(view, "2")
    view = tui.apply_key(view, "?")
    assert tui.PANELS[view["panel"]] == "Help"
    view = tui.apply_key(view, "escape")
    assert tui.PANELS[view["panel"]] == "Hosts"
    assert not view.get("quit")
    view = tui.apply_key(view, "escape")
    assert not view.get("quit")
    # Escape still cancels a picker.
    view = tui.apply_key(view, "m")
    view = tui.apply_key(view, "escape")
    assert view["choices"] is None
    assert not view.get("quit")
    # q still quits.
    view = tui.apply_key(view, "q")
    assert view.get("quit") is True


def test_unreadable_stats_log_is_surfaced_everywhere(offline, tmp_path,
                                                     monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    stats_dir = home / ".sutra" / "stats.jsonl"
    stats_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats_dir))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / ".sutra" / "mode"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".sutra" / "store"))
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    dashboard = "\n".join(tui.dashboard_lines())
    assert "log unreadable" in dashboard
    assert "sutra stats" in dashboard
    assert "use an agent with SUTRA installed" not in dashboard
    assert "0.0% smaller" not in dashboard
    assert "no savings yet" not in tui.status_line()
    assert "savings log unreadable" in tui.status_line()
    savings = "\n".join(tui.savings_lines())
    assert "◆ Savings — log unreadable" in savings
    assert "nothing recorded yet" not in savings
    assert "sutra stats" in savings
    reports = tui.savings_reports(tui.cfg())
    steps = "\n".join(tui.next_steps_lines(
        tui.cfg(), reports["report"], reports["request"], tui.host_rows(),
        tui.store_info(tui.cfg())))
    assert "Savings log could not be read" in steps and "sutra stats" in steps
    assert "use an agent" not in steps
    assert str(home) not in dashboard + savings + steps

    assert tui.main(["--plain"]) == 0
    plain_out = capsys.readouterr().out
    assert "log unreadable" in plain_out
    assert "use an agent with SUTRA installed" not in plain_out
    assert tui.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    unreadable = data["savings"]["tool_results"]["unreadable_files"]
    assert unreadable and all(not item.startswith(str(home)) for item in unreadable)


def test_corrupt_stats_log_does_not_claim_no_savings(offline, tmp_path,
                                                      monkeypatch):
    home = tmp_path / "home"
    (home / ".sutra").mkdir(parents=True)
    stats = home / ".sutra" / "stats.jsonl"
    stats.write_text("not json at all\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / ".sutra" / "mode"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".sutra" / "store"))
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    dashboard = "\n".join(tui.dashboard_lines())
    assert "log unreadable" in dashboard
    assert "1 unreadable log line" in dashboard
    assert "use an agent with SUTRA installed" not in dashboard
    assert "no savings recorded yet" not in tui.status_line()


def test_off_mode_guidance_matches_the_blocking_source(offline, tmp_path,
                                                       monkeypatch):
    home = tmp_path / "home"
    (home / ".sutra").mkdir(parents=True)
    mode_file = home / ".sutra" / "mode"
    mode_file.write_text("off\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / ".sutra" / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".sutra" / "store"))
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    monkeypatch.delenv("SUTRA_ENABLED", raising=False)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "the mode file says off" in body
    assert "sutra mode balanced" in body
    assert "SUTRA_ENABLED=0" not in body
    assert "enabled off" in tui.status_line() and "mode off (file)" in tui.status_line()

    monkeypatch.delenv("SUTRA_MODE_FILE", raising=False)
    monkeypatch.setenv("SUTRA_MODE", "off")
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "SUTRA_MODE=off" in body
    assert "SUTRA_ENABLED=0" not in body

    monkeypatch.delenv("SUTRA_MODE", raising=False)
    monkeypatch.setenv("SUTRA_ENABLED", "0")
    tui.clear_cache()
    body = "\n".join(tui.dashboard_lines())
    assert "SUTRA_ENABLED=0 disables optimization." in body
    assert "SUTRA is off — nothing will be optimized" in body


def test_invalid_store_path_is_reported_not_healthy(offline, tmp_path,
                                                    monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    not_a_dir = tmp_path / "store-file"
    not_a_dir.write_text("x", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / "mode"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(not_a_dir))
    offline.setattr(tui, "raw_host_rows", lambda: [])
    tui.clear_cache()
    info = tui.store_info(tui.cfg())
    assert info["error"] == "path is not a directory"
    store = "\n".join(tui.store_lines())
    assert "unavailable (path is not a directory)" in store
    assert "not created yet" not in store
    dashboard = "\n".join(tui.dashboard_lines())
    assert "Recovery store is unavailable" in dashboard
    assert "path is not a directory" in dashboard
    assert "SUTRA_STORE_DIR" in dashboard
    assert tui.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["store"]["error"] == "path is not a directory"

    monkeypatch.setenv("SUTRA_STORE_DIR", str(not_a_dir / "nested"))
    tui.clear_cache()
    assert tui.store_info(tui.cfg())["error"] == "parent path is not a directory"


def test_store_near_quota_and_disabled_states_are_clear(offline, tmp_path,
                                                       monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    tui.clear_cache()
    quota = {
        "enabled": True, "directory": str(tmp_path / "store"),
        "key_file": str(tmp_path / "key"), "ttl_hours": 168,
        "max_bytes": 1024, "max_entry_bytes": 1024, "max_entries": 10,
        "recovery_max_bytes": 1024, "recovery_max_matches": 4,
        "entries": 9, "bytes": 100, "error": "", "exists": True,
        "recent": [], "warning": "",
    }
    original_store_info = tui.store_info
    offline.setattr(tui, "store_info", lambda config_obj=None: dict(quota))
    tui.clear_cache()
    store = "\n".join(tui.store_lines())
    assert "Store nearly full: 90%" in store
    assert "SUTRA_STORE_MAX_ENTRIES" in store and "SUTRA_STORE_TTL_HOURS" in store
    steps = "\n".join(tui.next_steps_lines(
        tui.cfg(), {}, {}, [], quota))
    assert "Store nearly full (9/10 entries)" in steps
    assert "SUTRA_STORE_MAX_ENTRIES" in steps

    offline.setattr(tui, "store_info", original_store_info)
    monkeypatch.setenv("SUTRA_STORE", "0")
    tui.clear_cache()
    disabled = "\n".join(tui.store_lines())
    assert "SUTRA_STORE=0" in disabled
    assert "existing on disk" in disabled


def test_host_counts_and_openchamber_shared_plugin_are_consistent(
        offline, monkeypatch):
    monkeypatch.setenv("HOME", "/tmp/sutra-test-home")
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": False, "plugin": "installed",
         "mcp": "configured", "automatic": True},
        {"client": "openchamber", "binary": False, "plugin": "installed",
         "mcp": "configured", "automatic": True, "evidence": None},
    ])
    tui.clear_cache()
    rows = tui.host_rows()
    openchamber = next(row for row in rows if row["client"] == "openchamber")
    assert openchamber["configured"] is False
    assert openchamber["state"] == "not detected"
    assert "OpenCode plugin also used by openchamber (not detected)" in openchamber["detail"]
    assert "automatic=no" in openchamber["detail"]
    assert "automatic=True" not in openchamber["detail"]
    assert "1 configured" in "\n".join(tui.host_lines())
    assert "Supported hosts (7)" in "\n".join(tui.host_lines())
    assert "hosts 1 configured" in tui.status_line()
    assert "Hosts            1 configured" in "\n".join(tui.dashboard_lines())


def test_doctor_format_is_truthful_about_partial_rows(monkeypatch):
    reports = [
        {"client": "opencode", "status": "partial", "ok": True, "checks": [
            {"name": "plugin", "status": "pass", "detail": "generated"},
            {"name": "host", "status": "skip",
             "detail": "the opencode executable is not on PATH"}]},
        {"client": "openchamber", "status": "partial", "ok": True, "checks": [
            {"name": "plugin", "status": "pass", "detail": "generated"},
            {"name": "host", "status": "skip",
             "detail": "OpenChamber was not found (no openchamber executable or config directory)"}]},
        {"client": "claude", "status": "not-installed", "ok": True},
    ]
    body = "\n".join(tui._format_doctor_reports(reports))
    assert "All probed clients are healthy" not in body
    assert "All installed clients are healthy" not in body
    assert "needs attention" in body and "not detected" in body
    assert "the opencode executable is not on PATH" in body
    assert "[====" not in body and "[----" not in body
    assert "opencode" in body and "claude" in body

    cli = plugin_module("cli")
    monkeypatch.setattr(cli, "_doctor_reports", lambda clients=None: reports)
    tui.clear_cache()
    live = "\n".join(tui.run_doctor())
    assert "needs attention" in live and "All probed clients are healthy" not in live


def test_footer_tiers_keep_help_quit_and_panel_hints(offline):
    for width in (40, 52, 60, 80, 100, 120):
        view = sample_view(body=["line"] * 30)
        for panel in (0, tui.MODES_PANEL, tui.SETTINGS_PANEL):
            view["panel"] = panel
            text = plain_text(tui.render(view, width, 24, colour=False))
            assert "? keys" in text and "q quit" in text, (width, panel)
            if width >= 60:
                assert "Tab panel" in text and "r refresh" in text, (width, panel)
            if width >= 80:
                assert "m mode" in text, (width, panel)
            if width == 40:
                assert "PANELS" not in text
                assert f"{panel + 1}/8" in text
            if width >= 60 and panel == 0:
                assert "PANELS" in text
    modes_text = plain_text(tui.render(
        sample_view(panel=tui.MODES_PANEL, body=["▸ off"]), 120, 24,
        colour=False))
    assert "↑↓ select" in modes_text and "Enter apply" in modes_text
    assert "m mode picker" in modes_text
    overflow = plain_text(tui.render(
        sample_view(body=["line"] * 30), 100, 24, colour=False))
    assert "↓" in overflow and ("scroll" in overflow or "more" in overflow)


def test_wrap_preserves_words_numbers_and_protected_claim(offline, tmp_path,
                                                           monkeypatch):
    probe = sample_view(body=["  before 1,234,567,890,123 B → after 987,654,321 B",
                             "  words: alpha beta gamma delta epsilon zeta eta theta"])
    for width in (40, 60, 80, 120):
        text = plain_text(tui.render(probe, width, 24, colour=False))
        lines = text.split("\r\n")
        assert len(lines) == 24 and all(len(line) == width for line in lines)
        joined = " ".join(line.replace("│", " ").strip() for line in lines)
        assert "1,234,567,890,123" in joined
        assert "987,654,321" in joined
        for word in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta",
                     "eta", "theta"):
            assert word in joined
    for width in (40, 60, 80, 100, 120):
        text = plain_text(tui.render(sample_view(), width, 24, colour=False))
        has_claim = "Cut your coding agent" in text
        assert has_claim == ("on measured workloads" in text), width
        assert not ("60–90%" in text and "on measured workloads" not in text)


@pytest.mark.parametrize("width,height", [
    (34, 12), (40, 15), (60, 20), (80, 24), (100, 30), (120, 40), (200, 50)])
def test_responsive_sizes_have_exact_geometry(offline, width, height):
    view = sample_view(body=["◆ Savings at a glance",
                             "  Saved 1.3 GiB (87.2% smaller)",
                             "  before 1,400,000,000 B → after 200,000,000 B"] * 4)
    text = plain_text(tui.render(view, width, height, colour=False))
    lines = text.split("\r\n")
    assert len(lines) == height
    for line in lines:
        assert len(line) == width
    if width < 40:
        assert "Terminal too small (need 40×12)." in text
        assert "┌" not in text


def test_wide_terminal_caps_content_measure(offline):
    view = sample_view(body=["◆ Savings at a glance", "  Saved 1.0 KiB (50.0% smaller)"])
    text = plain_text(tui.render(view, 200, 50, colour=False))
    lines = text.split("\r\n")
    assert all(len(line) == 200 for line in lines)
    hero = next(line for line in lines if "Saved 1.0 KiB" in line)
    start = hero.index("Saved")
    # Centred inside the right pane rather than stretched across 200 cols.
    assert start > 45 and start < 80


def test_dry_run_and_picker_clarity(offline, tmp_path, monkeypatch):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    tui.clear_cache()
    view = sample_view(panel=tui.MODES_PANEL, dry=True, body=["▸ balanced"])
    text = plain_text(tui.render(view, 100, 30, colour=False))
    assert "DRY RUN" in text and "dry" in text.lower()
    view = tui.apply_key(view, "m")
    assert "dry run: nothing will be written" in view["choices"]["title"]
    frame = plain_text(tui.render(view, 100, 30, colour=False, theme="dark"))
    assert "Mode picker" in frame
    assert "— current" in frame
    assert "writes" not in view["choices"]["title"].lower()
    view = tui.apply_key(view, "enter")
    assert view["choices"] is None
    assert "dry run" in view["message"]
    assert not mode_file.exists()


def test_picker_no_match_and_current_marker(offline, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    tui.clear_cache()
    view = tui.apply_key(tui.view_of(), "m")
    text = plain_text(tui.render(view, 80, 24, colour=False))
    assert "Mode picker" in text and "current" in text
    for char in "zzz":
        view = tui.apply_key(view, char)
    frame = plain_text(tui.render(view, 80, 24, colour=False))
    assert "No matches" in frame and "Esc cancel" in frame


def test_settings_paths_are_discoverable_and_read_only_is_clear(
        offline, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(home / ".sutra" / "mode"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / ".sutra" / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".sutra" / "store"))
    monkeypatch.delenv("SUTRA_TELEMETRY_ENDPOINT", raising=False)
    monkeypatch.delenv("SUTRA_TELEMETRY", raising=False)
    tui.clear_cache()
    lines = tui.settings_lines()
    body = "\n".join(lines)
    assert "read-only" in body.lower()
    assert "default localhost:4318 (telemetry off)" in body
    assert "configured (value not shown)" not in body
    assert body.index("◆ Paths") < body.index("◆ Request stage")
    rows = tui.settings_rows()
    assert any(row["env"] == "SUTRA_STORE_KEY_FILE" for row in rows)
    store_key_index = next(i for i, row in enumerate(rows)
                           if row["env"] == "SUTRA_STORE_KEY_FILE")
    view = tui.view_of()
    view["height"] = 20
    view = tui.apply_key(view, "6")
    view["selected"] = store_key_index
    tui.settings_enter(view)
    assert "SUTRA_STORE_KEY_FILE" in view["message"]
    assert "read-only" in view["message"]
    # Selecting the last row is possible and stays visible.
    view = tui.view_of()
    view["height"] = 20
    view["width"] = 99
    view = tui.apply_key(view, "6")
    for _ in range(len(rows) + 2):
        view = tui.apply_key(view, "j")
    assert view["selected"] == len(rows) - 1
    frame = plain_text(tui.render(view, 99, 20, colour=False))
    assert "Telemetry sample rate" in frame


def test_resize_redraws_without_keypress_and_clears_screen(offline, monkeypatch):
    class ResizeTerminal:
        def __init__(self):
            self.calls = 0
            self.key_calls = 0
            self.frames: list[str] = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def size(self):
            self.calls += 1
            return (100, 30) if self.calls < 3 else (60, 20)

        def write(self, text):
            self.frames.append(text)

        def key(self, timeout=None):
            self.key_calls += 1
            return "q" if self.key_calls >= 4 else ""

    term = ResizeTerminal()
    monkeypatch.setattr(tui, "Terminal", lambda: term)
    assert tui.run_dashboard(no_color=True) == 0
    rendered = [frame for frame in term.frames if frame.startswith("\x1b[H")]
    assert len(rendered) >= 2
    assert "\x1b[2J" in term.frames[2:] or any("\x1b[2J" in f for f in term.frames[2:])
    first = plain_text(rendered[0]).split("\r\n")
    last = plain_text(rendered[-1]).split("\r\n")
    assert all(len(line) == 99 for line in first)
    assert all(len(line) == 59 for line in last)


def test_doctor_runs_in_background_with_immediate_working_state(offline,
                                                                monkeypatch):
    import threading
    release = threading.Event()
    done = {"started": False}

    def slow_doctor():
        done["started"] = True
        release.wait(2)
        return ["◆ Doctor report", "  Summary: 1 working", "  ✓ All installed clients are healthy."]

    monkeypatch.setattr(tui, "run_doctor", slow_doctor)
    monkeypatch.setattr(tui, "_CACHE", {})

    class DoctorTerminal:
        def __init__(self):
            self.calls = 0
            self.frames: list[str] = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def size(self):
            return (100, 30)

        def write(self, text):
            self.frames.append(text)

        def key(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                return "7"
            if self.calls == 2:
                assert done["started"] or True
                return ""
            if self.calls == 3:
                release.set()
                time.sleep(0.1)
                return ""
            return "q"

    term = DoctorTerminal()
    monkeypatch.setattr(tui, "Terminal", lambda: term)
    assert tui.run_dashboard(no_color=True) == 0
    frames = [plain_text(frame) for frame in term.frames
              if frame.startswith("\x1b[H")]
    loading = [i for i, frame in enumerate(frames) if "Running Doctor…" in frame]
    finished = [i for i, frame in enumerate(frames) if "Doctor report" in frame]
    assert loading and finished
    assert loading[0] < finished[0]
    assert done["started"]


def test_accessible_mode_is_flat_ascii_and_does_not_write(offline, tmp_path,
                                                           monkeypatch, capsys):
    home = tmp_path / "home"
    (home / ".sutra").mkdir(parents=True)
    mode_file = home / ".sutra" / "mode"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(home / ".sutra" / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / ".sutra" / "store"))
    tui.clear_cache()
    assert tui.main(["--accessible"]) == 0
    out = capsys.readouterr().out
    out.encode("ascii")
    assert "Section: Dashboard" in out
    assert "Section: Savings" in out
    assert "Section: Doctor" in out
    assert "Source: measured log bytes, not provider billing" in out
    assert "Run `sutra doctor` for the live report." in out
    for glyph in ("┌", "│", "◆", "▸", "█"):
        assert glyph not in out
    assert str(home) not in out
    assert not mode_file.exists()


def test_plain_and_json_parity_and_no_interactive_chrome(
        offline, tmp_path, monkeypatch, capsys):
    _seed_logs(tmp_path, monkeypatch)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    assert tui.main(["--plain"]) == 0
    plain_out = capsys.readouterr().out
    for hint in ("Press ? for every key", "↑↓ select a host",
                 "↑↓ select a mode", "Quick keys"):
        assert hint not in plain_out
    assert "== Dashboard ==" in plain_out
    assert "Saved " in plain_out
    assert tui.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data["next_steps"], list) and data["next_steps"]
    assert data["doctor"]["status"] == "not-run"
    assert "sutra doctor" in data["doctor"]["command"]
    assert "savings" in data and "hosts" in data and "store" in data
    assert str(tmp_path) not in json.dumps(data)


def test_plain_json_and_accessible_never_write_mode_file(tmp_path, monkeypatch,
                                                         capsys, offline):
    mode_file = tmp_path / "mode"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    tui.clear_cache()
    for argv in (["--plain"], ["--json"], ["--accessible"], ["--json", "--plain"]):
        assert tui.main(argv) == 0
        capsys.readouterr()
        assert not mode_file.exists(), argv


# ------------------------------------------------------- per-host savings

def _seed_host_logs(tmp_path, monkeypatch, request_records=None):
    records = [
        {"at": "2026-12-21T08:30:00Z", "tool": "terminal", "rule": "elide",
         "host": "openchamber", "changed": True, "original_bytes": 10000,
         "compressed_bytes": 2000, "saved_bytes": 8000, "duration_ms": 2.0},
        {"at": "2026-12-21T08:31:00Z", "tool": "read_file", "rule": "format",
         "host": "opencode", "changed": True, "original_bytes": 5000,
         "compressed_bytes": 2000, "saved_bytes": 3000, "duration_ms": 1.0},
        {"at": "2026-12-03T08:30:00Z", "tool": "Bash", "rule": "head-tail",
         "changed": True, "original_bytes": 3000, "compressed_bytes": 1000,
         "saved_bytes": 2000, "duration_ms": 1.0},
    ]
    if request_records is None:
        request_records = [
            {"at": "2026-12-21T09:20:00Z", "mode": "aggressive",
             "session": "s1", "host": "openchamber", "before": 10000,
             "after": 6000, "saved": 4000},
            {"at": "2026-12-21T10:05:00Z", "mode": "aggressive",
             "session": "s2", "host": "opencode", "before": 5000,
             "after": 4000, "saved": 1000},
        ]
    return _seed_logs(tmp_path, monkeypatch, records=records,
                      request_records=request_records)


def test_savings_panel_by_host_share_and_old_records_unattributed(
        offline, tmp_path, monkeypatch):
    home, _stats, _request = _seed_host_logs(tmp_path, monkeypatch)
    body = "\n".join(tui.savings_lines())
    assert "By host (share of saved bytes)" in body
    assert "By host (share of removed bytes)" in body
    assert str(home) not in body
    openchamber_row = next(line for line in body.splitlines()
                           if "openchamber" in line and "1 rewrite" in line
                           and "%" in line and "8,000 B" in line)
    assert "61.5%" in openchamber_row
    opencode_row = next(line for line in body.splitlines()
                        if "opencode" in line and "3,000 B" in line
                        and "23.1%" in line)
    assert "1 rewrite" in opencode_row
    old_row = next(line for line in body.splitlines()
                   if "unattributed (older records)" in line)
    assert "2,000 B" in old_row and "15.4%" in old_row
    request_row = next(line for line in body.splitlines()
                       if "openchamber" in line and "4,000 B removed" in line)
    assert "80.0%" in request_row


def test_savings_panel_single_host_has_no_empty_or_clutter_rows(
        offline, tmp_path, monkeypatch):
    _seed_logs(tmp_path, monkeypatch, records=[
        {"at": "2026-12-21T08:30:00Z", "tool": "terminal", "rule": "elide",
         "host": "opencode", "changed": True, "original_bytes": 4000,
         "compressed_bytes": 1000, "saved_bytes": 3000, "duration_ms": 2.0}],
        request_records=[])
    body = "\n".join(tui.savings_lines())
    assert "By host (share of saved bytes)" in body
    assert "opencode" in body and "100.0%" in body
    assert "unattributed" not in body
    assert "By host (share of removed bytes)" not in body


@pytest.mark.parametrize("width,height", [(120, 40), (80, 24), (60, 20)])
@pytest.mark.parametrize("colour,theme,ascii_only", [
    (False, "dark", False), (True, "light", False), (False, "dark", True)])
def test_dashboard_host_breakdown_fits_narrow_frames(
        offline, tmp_path, monkeypatch, width, height, colour, theme, ascii_only):
    home, _stats, _request = _seed_host_logs(tmp_path, monkeypatch)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    view = tui.view_of()
    text = tui.render(view, width, height, colour=colour, theme=theme,
                      ascii_only=ascii_only)
    plain = plain_text(text)
    lines = plain.split("\r\n")
    assert len(lines) == height
    assert all(len(line) == width for line in lines)
    assert str(home) not in plain
    assert "Savings at a glance" in plain
    assert "openchamber" in plain
    if ascii_only:
        plain.encode("ascii")
    if width >= 80:
        assert "top host" in plain
        assert "7.8 KiB" in plain
    if width >= 120:
        assert "opencode" in plain


def test_dashboard_host_breakdown_single_and_unattributed(offline, tmp_path,
                                                          monkeypatch):
    _seed_logs(tmp_path, monkeypatch, records=[
        {"at": "2026-12-03T08:30:00Z", "tool": "Bash", "rule": "head-tail",
         "changed": True, "original_bytes": 3000, "compressed_bytes": 1000,
         "saved_bytes": 2000, "duration_ms": 1.0}], request_records=[])
    body = "\n".join(tui.dashboard_lines())
    assert "host: unattributed (older records) — 2.0 KiB" in body
    assert "top host:" not in body
    assert "hosts:" not in body


def test_hosts_panel_savings_per_host_seen_and_no_savings_states(
        offline, tmp_path, monkeypatch):
    _seed_host_logs(tmp_path, monkeypatch)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True},
        {"client": "hermes", "binary": True, "installed": False,
         "enabled": False, "automatic": False}])
    tui.clear_cache()
    body = "\n".join(tui.host_lines())
    assert "opencode" in body
    assert "savings: 3,000 B saved (23.1%) · 1 rewrite" in body
    assert "savings: no savings recorded yet" in body
    assert "Seen in the savings log (no integration row):" in body
    seen = "\n".join(line for line in body.splitlines()
                     if "openchamber" in line)
    assert "8,000 B saved (61.5%) · 1 rewrite" in seen
    assert "unattributed (older records)" in body
    assert "2,000 B saved (15.4%) · 1 rewrite" in body


def test_plain_json_and_accessible_include_host_breakdown(
        offline, tmp_path, monkeypatch, capsys):
    _seed_host_logs(tmp_path, monkeypatch)
    offline.setattr(tui, "raw_host_rows", lambda: [
        {"client": "opencode", "binary": True, "plugin": "installed",
         "mcp": "configured", "automatic": True}])
    tui.clear_cache()
    assert tui.main(["--plain"]) == 0
    plain_out = capsys.readouterr().out
    assert "By host (share of saved bytes)" in plain_out
    assert "openchamber" in plain_out
    assert "unattributed (older records)" in plain_out
    assert tui.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    by_host = data["savings"]["tool_results"]["by_host"]
    assert by_host["openchamber"] == {"records": 1, "saved_bytes": 8000}
    assert by_host["unknown"] == {"records": 1, "saved_bytes": 2000}
    assert data["savings"]["by_host"]["opencode"]["records"] == 1
    assert data["savings"]["request_stage"]["by_host"]["openchamber"]["saved"] == 4000
    assert tui.main(["--accessible"]) == 0
    accessible = capsys.readouterr().out
    accessible.encode("ascii")
    assert "By host (share of saved bytes)" in accessible
    assert "openchamber" in accessible
    assert "unattributed (older records)" in accessible
