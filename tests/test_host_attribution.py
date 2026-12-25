"""Per-host attribution of durable savings records and adapter entry points."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from conftest import expose_package, plugin_module

ROOT = Path(__file__).resolve().parents[1]
metrics = plugin_module("metrics")
cli = plugin_module("cli")

BIG = "\n".join(
    [f"log line {i} filler for host attribution" for i in range(1000)]
    [:500] + ["CLUE: host-attribution-token"]
    + [f"log line {i} filler for host attribution" for i in range(500, 1000)]
) + "\n"


def _cfg(path, limit=10_000_000):
    return types.SimpleNamespace(stats_path=str(path), stats_max_bytes=limit)


def _stats_record(**overrides):
    stats = {
        "changed": True, "tool": "Bash", "rule": "traceback",
        "original_bytes": 1_000, "compressed_bytes": 100,
        "omitted_bytes": 0, "partial": False, "fail_open": False,
        "duration_ms": 1.0,
    }
    stats.update(overrides)
    return stats


def _lines(path):
    return [json.loads(line) for line in
            Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _env(tmp_path, **extra):
    env = dict(os.environ)
    for name in ("SUTRA_HOST", "SUTRA_MODE", "SUTRA_ENABLED", "SUTRA_STATS_FILE",
                 "SUTRA_STATS_MAX_BYTES", "SUTRA_STORE_DIR", "SUTRA_MODE_FILE"):
        env.pop(name, None)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home),
               HERMES_HOME=str(tmp_path / "hermes"),
               PYTHONPATH=str(ROOT),
               SUTRA_STATS_FILE=str(tmp_path / "stats.jsonl"),
               SUTRA_STORE_DIR=str(tmp_path / "store"))
    env.update(extra)
    return env


@pytest.mark.parametrize("raw,expected", [
    (None, "unknown"), ("", "unknown"), ("   ", "unknown"), ("!!!", "unknown"),
    ("Claude", "claude-code"), ("claude_code", "claude-code"),
    ("Claude-Code", "claude-code"), ("codex-cli", "codex"),
    ("Codex", "codex"), ("OpenCode", "opencode"),
    ("OpenChamber", "openchamber"), ("Hermes", "hermes"),
    ("OPENCLAW", "openclaw"), ("deepseek-harness", "dsh"), ("DSH", "dsh"),
    ("sutra-mcp", "mcp"), ("sutra-cli", "cli"), ("proxy", "proxy"),
    ("sdk", "sdk"), ("My Host!!", "my-host"), ("x" * 80, "x" * 32),
    ("x" * 32, "x" * 32),
])
def test_normalize_host_is_canonical_bounded_and_safe(raw, expected):
    assert metrics.normalize_host(raw) == expected


def test_host_scope_uses_a_context_and_honors_explicit_override(monkeypatch):
    monkeypatch.delenv("SUTRA_HOST", raising=False)
    with metrics.host_scope("hermes") as scoped:
        assert scoped is None
        assert "SUTRA_HOST" not in os.environ
        assert metrics.current_host() == "hermes"
    assert "SUTRA_HOST" not in os.environ
    assert metrics.current_host() == "unknown"

    monkeypatch.setenv("SUTRA_HOST", "proxy")
    with metrics.host_scope("hermes"):
        assert os.environ["SUTRA_HOST"] == "proxy"
        assert metrics.current_host() == "proxy"
    assert os.environ["SUTRA_HOST"] == "proxy"


def test_concurrent_host_scopes_attribute_records_by_thread(
        tmp_path, monkeypatch):
    monkeypatch.delenv("SUTRA_HOST", raising=False)
    barrier = threading.Barrier(2)
    errors = []
    paths = {"hermes": tmp_path / "hermes.jsonl",
             "codex": tmp_path / "codex.jsonl"}

    def worker(host):
        try:
            with metrics.host_scope(host):
                barrier.wait(timeout=5)
                metrics.record_compression(_stats_record(),
                                           _cfg(paths[host]))
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(host,))
               for host in paths]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    for host, path in paths.items():
        assert _lines(path)[-1]["host"] == host
    assert "SUTRA_HOST" not in os.environ
    assert metrics.current_host() == "unknown"


def test_record_compression_writes_host_and_old_records_group_unknown(
        tmp_path, monkeypatch):
    path = tmp_path / "stats.jsonl"
    monkeypatch.setenv("SUTRA_HOST", "OpenChamber")
    metrics.record_compression(
        _stats_record(original_bytes=1_000, compressed_bytes=100), _cfg(path))
    monkeypatch.setenv("SUTRA_HOST", "opencode")
    metrics.record_compression(
        _stats_record(rule="json", original_bytes=500, compressed_bytes=400),
        _cfg(path))
    monkeypatch.setenv("SUTRA_HOST", "Bad Host!!")
    metrics.record_compression(
        _stats_record(rule="elide", original_bytes=300, compressed_bytes=200),
        _cfg(path))
    # A record written before host attribution existed has no host key.
    legacy = {
        "at": "2026-12-03T00:00:00+0900", "tool": "Bash", "rule": "head-tail",
        "changed": True, "original_bytes": 400, "compressed_bytes": 100,
        "saved_bytes": 300, "omitted_bytes": 0, "partial": False,
        "stored": True, "id": "su_" + "a" * 32, "duration_ms": 1.0,
        "fail_open": False, "search_mode": "", "search_applied": "",
        "search_saved_bytes": 0,
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(legacy) + "\n")

    rows = _lines(path)
    assert [row["host"] for row in rows[:3]] == [
        "openchamber", "opencode", "bad-host"]
    assert "host" not in rows[3]

    report = metrics.read_savings_log(str(path))
    assert report["by_host"] == {
        "openchamber": {"records": 1, "saved_bytes": 900},
        "opencode": {"records": 1, "saved_bytes": 100},
        "bad-host": {"records": 1, "saved_bytes": 100},
        "unknown": {"records": 1, "saved_bytes": 300},
    }


def test_request_record_writes_host_and_old_records_group_unknown(
        tmp_path, monkeypatch):
    path = tmp_path / "stats.jsonl"
    decision = types.SimpleNamespace(
        changed=True, bytes_before=10_000, bytes_after=4_000)
    monkeypatch.setenv("SUTRA_HOST", "claude")
    metrics.record_request_rewrite(
        decision, mode="aggressive", session_id="s1", config=_cfg(path))
    request_path = Path(metrics.request_log_path(str(path)))
    assert _lines(request_path)[0]["host"] == "claude-code"
    with open(request_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "at": "2026-12-03T00:00:00Z", "mode": "balanced",
            "session": "old", "before": 5_000, "after": 3_000, "saved": 2_000,
        }) + "\n")

    report = metrics.read_request_log(str(path))
    assert report["by_host"] == {
        "claude-code": {"records": 1, "saved": 6_000},
        "unknown": {"records": 1, "saved": 2_000},
    }


def test_stats_cli_reports_by_host_text_and_json(
        tmp_path, monkeypatch, capsys):
    path = tmp_path / "stats.jsonl"
    monkeypatch.setenv("SUTRA_HOST", "codex")
    metrics.record_compression(
        _stats_record(original_bytes=1_000, compressed_bytes=100), _cfg(path))
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "at": "2026-12-03T00:00:00Z", "tool": "Bash", "rule": "elide",
            "changed": True, "original_bytes": 400, "compressed_bytes": 100,
            "saved_bytes": 300,
        }) + "\n")

    assert cli.main(["stats", "--file", str(path)]) == 0
    out = capsys.readouterr().out
    assert "by host:" in out
    assert "codex: 1 rewrite(s), 900 bytes saved" in out
    assert "unattributed (older records): 1 rewrite(s), 300 bytes saved" in out

    assert cli.main(["stats", "--file", str(path), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["by_host"]["codex"] == {"records": 1, "saved_bytes": 900}
    assert report["by_host"]["unknown"] == {"records": 1, "saved_bytes": 300}


def test_claude_code_hook_records_host_and_explicit_override(tmp_path):
    script = ROOT / "scripts" / "sutra-claude-code-hook.py"
    payload = json.dumps({"hook_event_name": "PostToolUse",
                          "session_id": "host-claude", "tool_name": "Bash",
                          "tool_response": BIG})
    env = _env(tmp_path)
    first = subprocess.run(
        [sys.executable, str(script)], input=payload, capture_output=True,
        text=True, timeout=60, cwd=str(ROOT), env=env)
    assert first.returncode == 0, first.stderr
    assert _lines(tmp_path / "stats.jsonl")[-1]["host"] == "claude-code"

    second = subprocess.run(
        [sys.executable, str(script)], input=payload, capture_output=True,
        text=True, timeout=60, cwd=str(ROOT),
        env=_env(tmp_path, SUTRA_HOST="opencode"))
    assert second.returncode == 0, second.stderr
    assert _lines(tmp_path / "stats.jsonl")[-1]["host"] == "opencode"


def test_codex_hook_records_host(tmp_path):
    script = ROOT / "scripts" / "sutra-codex-hook.py"
    payload = json.dumps({"hook_event_name": "PostToolUse",
                          "session_id": "host-codex", "tool_name": "Bash",
                          "tool_response": BIG})
    result = subprocess.run(
        [sys.executable, str(script)], input=payload, capture_output=True,
        text=True, timeout=60, cwd=str(ROOT), env=_env(tmp_path))
    assert result.returncode == 0, result.stderr
    assert _lines(tmp_path / "stats.jsonl")[-1]["host"] == "codex"


def test_mcp_server_records_host(tmp_path):
    script = ROOT / "scripts" / "sutra-mcp-server.py"
    messages = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "sutra_compress",
                               "arguments": {"output": BIG, "tool": "Bash"}}}),
    ]) + "\n"
    result = subprocess.run(
        [sys.executable, str(script)], input=messages, capture_output=True,
        text=True, timeout=60, cwd=str(ROOT), env=_env(tmp_path))
    assert result.returncode == 0, result.stderr
    assert _lines(tmp_path / "stats.jsonl")[-1]["host"] == "mcp"


def test_cli_adapter_and_process_result_record_cli_host(tmp_path):
    script = ROOT / "scripts" / "sutra-cli.py"
    result = subprocess.run(
        [sys.executable, str(script), "compress", "--tool", "Bash"],
        input=BIG, capture_output=True, text=True, timeout=60, cwd=str(ROOT),
        env=_env(tmp_path))
    assert result.returncode == 0, result.stderr
    assert _lines(tmp_path / "stats.jsonl")[-1]["host"] == "cli"

    stats2 = tmp_path / "stats2.jsonl"
    payload = json.dumps({"tool_name": "Bash", "session_id": "s",
                          "texts": [BIG]})
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = _env(tmp_path, SUTRA_STATS_FILE=str(stats2))
    env["PYTHONPATH"] = str(library)
    result = subprocess.run(
        [sys.executable, "-m", "sutra.cli", "process-result"], input=payload,
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env)
    assert result.returncode == 0, result.stderr
    assert _lines(stats2)[-1]["host"] == "cli"


def test_hermes_middleware_records_host_without_leaking(
        sutra, tmp_path, monkeypatch):
    stats = tmp_path / "stats.jsonl"
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    monkeypatch.delenv("SUTRA_HOST", raising=False)
    sutra.tool_execution(next_call=lambda args: BIG, tool_name="terminal",
                         args={}, session_id="hermes-host")
    assert _lines(stats)[-1]["host"] == "hermes"
    assert "SUTRA_HOST" not in os.environ

    monkeypatch.setenv("SUTRA_HOST", "proxy")
    sutra.tool_execution(next_call=lambda args: BIG, tool_name="terminal",
                         args={}, session_id="hermes-override")
    assert _lines(stats)[-1]["host"] == "proxy"
    assert os.environ["SUTRA_HOST"] == "proxy"


def test_in_process_process_result_restores_host_env(
        tmp_path, monkeypatch, capsys):
    stats = tmp_path / "stats.jsonl"
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    monkeypatch.delenv("SUTRA_HOST", raising=False)
    payload = json.dumps({"tool_name": "Bash", "session_id": "s",
                          "texts": [BIG]})
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    assert cli.main(["process-result"]) == 0
    assert _lines(stats)[-1]["host"] == "cli"
    assert "SUTRA_HOST" not in os.environ


def test_proxy_run_sets_and_restores_host(monkeypatch, capsys):
    proxy = plugin_module("proxy")
    seen = {}

    class FakeServer:
        server_address = ("127.0.0.1", 4318)

        def serve_forever(self):
            seen["host"] = metrics.current_host()
            raise KeyboardInterrupt

        def server_close(self):
            seen["closed"] = True

    monkeypatch.setattr(proxy, "make_server", lambda **kwargs: FakeServer())
    monkeypatch.delenv("SUTRA_HOST", raising=False)
    assert proxy.run([]) == 0
    assert seen == {"host": "proxy", "closed": True}
    assert "SUTRA_HOST" not in os.environ
    assert metrics.current_host() == "unknown"
