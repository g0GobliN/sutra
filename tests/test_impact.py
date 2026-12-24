import json
import sqlite3
from datetime import timedelta
from queue import Queue

from sutra import impact, metrics


def test_impact_records_only_allowlisted_measurements(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    monkeypatch.setattr(impact, "_pending", Queue())
    metrics.record_provider_usage({"input_tokens": 42, "session_id": "private-session"})
    metrics.record_restore({"status": "ok", "data": "private-content"})
    samples = [impact._pending.get_nowait(), impact._pending.get_nowait()]
    impact._write(samples)
    assert impact.cli(["report", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["hours_with_data"] == 1
    assert report["counters"] == {
        "provider_samples": 1, "provider_reported": 1, "provider_input_tokens": 42,
        "restore_samples": 1, "restore_ok": 1,
    }


def test_impact_upload_is_opt_in_and_retries_immutable_batch(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    now = impact._now()
    with impact._database() as db:
        db.execute("INSERT INTO enrollment VALUES (1,?,?,?,?)",
                   ("http://127.0.0.1:8000", "deployment", "credential", now.isoformat()))
    impact._write([
        (now - timedelta(seconds=1), {"tool_samples": 40}),
        (now + timedelta(seconds=1), {"tool_samples": 2}),
    ])
    assert impact.report(7)["counters"] == {"tool_samples": 42}
    attempts = []

    def post(_origin, path, payload, _token):
        assert path == "/v1/metrics"
        attempts.append(payload)
        assert payload["counters"] == {"tool_samples": 2}
        return {} if len(attempts) == 1 else {"batch_id": payload["batch_id"]}

    monkeypatch.setattr(impact, "_post", post)
    for _ in range(3):
        impact._forward(False)
    assert len(attempts) == 2
    assert attempts[0] == attempts[1]


def test_impact_defaults_to_off_and_report_does_not_create_store(tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    monkeypatch.delenv("SUTRA_IMPACT", raising=False)
    impact.start()
    assert not impact.is_active()
    assert impact.report(7)["counters"] == {}
    assert not impact._path().exists()


def test_upgrade_and_sync_preserve_source_and_window(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    now = impact._now().replace(minute=5)
    monkeypatch.setattr(impact, "_now", lambda: now)
    old = sqlite3.connect(impact._path())
    with old:
        old.execute("""CREATE TABLE batches (id TEXT PRIMARY KEY, hour TEXT NOT NULL,
                     engine_version TEXT NOT NULL, counters TEXT NOT NULL, recipient TEXT,
                     sent INTEGER NOT NULL DEFAULT 0)""")
        old.execute("INSERT INTO batches VALUES (?,?,?,?,?,?)",
                    ("a", impact._hour(now), "1", '{"tool_samples":2}', None, 0))
    old.close()
    with impact._database() as db:
        db.execute("INSERT INTO enrollment VALUES (1,?,?,?,?)",
                   ("http://127.0.0.1:8000", "deployment", "token", now.isoformat()))
    impact._write([(now - timedelta(days=1), {"tool_samples": 99}),
                   (now, {"tool_samples": 3})], "codex")
    result = impact.report(1)
    assert result["counters"] == {"tool_samples": 5}
    assert result["hours_with_data"] == 1
    assert result["integrations"] == {"hermes": {"tool_samples": 2}, "codex": {"tool_samples": 3}}
    assert impact.cli(["preview"]) == 0
    assert json.loads(capsys.readouterr().out)["integration"] == "codex"
    sent = []

    def post(origin, path, payload, token):
        sent.append(payload)
        return {"batch_id": payload["batch_id"]}

    monkeypatch.setattr(impact, "_post", post)
    assert impact.cli(["sync"]) == 0
    assert [item["integration"] for item in sent] == ["codex"]


def test_adapter_opt_in_is_separate_and_short_processes_flush(tmp_path, monkeypatch):
    from test_claude_code_hook import run_hook as claude
    from test_codex_hook import big, run_hook as codex
    from test_mcp_adapter import McpSession

    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    monkeypatch.setenv("SUTRA_IMPACT", "1")
    event = {"hook_event_name": "PostToolUse", "tool_name": "Bash",
             "session_id": "session-only", "tool_response": big()}
    assert codex(event).returncode == 0
    assert not impact._path().exists()
    monkeypatch.setenv("SUTRA_IMPACT_HOSTS", "codex,claude-code,mcp")
    for hook in (codex, claude):
        assert hook(event).returncode == 0
    session = McpSession()
    try:
        session.request("initialize")
        session.call_tool("sutra_compress", {"output": big()})
    finally:
        assert session.close() == 0
    summary = impact.report(7)
    assert set(summary["integrations"]) == {"codex", "claude-code", "mcp"}
    assert summary["counters"]["tool_samples"] == 3
    assert "session-only" not in json.dumps(summary)


def test_report_separates_stages_hosts_and_direction(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SUTRA_IMPACT_DIR", str(tmp_path))
    now = impact._now()
    impact._write([(now, {"tool_before_bytes": 1000, "tool_after_bytes": 200,
                          "request_before_bytes": 0, "request_after_bytes": 42})], "hermes")
    impact._write([(now, {"tool_before_bytes": 100, "tool_after_bytes": 200})], "codex")
    assert impact.cli(["report"]) == 0
    output = capsys.readouterr().out
    assert "Tool output: 1,100 -> 400 bytes (700 saved, 63.6%)" in output
    assert "codex: 100 -> 200 bytes (100 added, 100.0%)" in output
    assert "hermes: 1,000 -> 200 bytes (800 saved, 80.0%)" in output
    assert "Model requests: 0 -> 42 bytes (42 added)" in output
    assert "Stages can overlap" in output
    assert impact.cli(["report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == impact.report(7)


def test_report_distinguishes_missing_and_unchanged():
    assert impact._stage_change({"tool_samples": 1}, "tool") == "no measured bytes"
    assert impact._stage_change({"tool_before_bytes": 0, "tool_after_bytes": 0},
                                "tool") == "0 -> 0 bytes (unchanged)"
