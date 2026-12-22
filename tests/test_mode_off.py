"""`SUTRA_MODE=off` is a full disable across the shared seams.

The env switch and persisted `sutra mode off` must behave exactly like
`SUTRA_ENABLED=0`: input bytes unchanged, no marker, no store write, no stats
record and no request edit. Recovery, restore, mode and diagnostics keep
working, and previously stored entries still restore.
"""

from __future__ import annotations

import io
import json
import os
import sys

import pytest

from conftest import ROOT, plugin_module
from test_cli_adapter import SHARED_PAYLOAD, run_cli
from test_mcp_adapter import McpSession, PAYLOAD as MCP_PAYLOAD, tool_text

BIG = "".join(f"log line {index} with payload for mode-off\n"
              for index in range(4000))


def _off_env(tmp_path, **extra):
    env = dict(
        os.environ,
        PYTHONPATH=str(ROOT),
        HERMES_HOME=str(tmp_path / "hermes"),
        SUTRA_MODE="off",
        SUTRA_MODE_FILE=str(tmp_path / "missing-mode"),
        SUTRA_STORE_DIR=str(tmp_path / "store"),
        SUTRA_STATS_FILE=str(tmp_path / "stats.jsonl"),
    )
    env.update(extra)
    return env


@pytest.mark.parametrize("off_env", [
    {"SUTRA_MODE": "off"},
    {"SUTRA_ENABLED": "0"},
], ids=["mode-off", "enabled-0"])
def test_cli_compress_is_unchanged_and_restore_reads_a_stored_entry(
        tmp_path, off_env):
    store = tmp_path / "store"
    stats = tmp_path / "stats.jsonl"
    store_module = plugin_module("store")
    handle = store_module.Store(
        store_module.StoreConfig(directory=str(store)))
    entry = handle.put(SHARED_PAYLOAD)
    assert entry is not None
    entries_before = sorted(p.name for p in store.glob("su_*"))

    env = _off_env(
        tmp_path,
        HERMES_HOME=str(tmp_path / "hermes"),
        SUTRA_STORE_DIR=str(store),
        SUTRA_STATS_FILE=str(stats),
    )
    env.pop("SUTRA_MODE", None)
    env.pop("SUTRA_ENABLED", None)
    env.update(off_env)

    result = run_cli(["compress", "--tool", "bash"], SHARED_PAYLOAD, env=env)
    assert result.returncode == 0, result.stderr
    body = json.loads(result.stdout)
    assert body["changed"] is False
    assert body["marker"] is False
    assert body["id"] is None
    assert body["output"] == SHARED_PAYLOAD
    assert body["original_bytes"] == body["compressed_bytes"]
    assert "[sutra:" not in body["output"]
    assert sorted(p.name for p in store.glob("su_*")) == entries_before
    assert not stats.exists()

    restored = run_cli(
        ["restore", "--id", entry.id, "--mode", "full", "--max-bytes", "65536"],
        env=env)
    assert restored.returncode == 0, restored.stderr
    response = json.loads(restored.stdout)
    assert response["status"] == "ok"
    assert response["content"] == SHARED_PAYLOAD


def test_cli_process_result_and_pre_execute_leave_input_alone(
        tmp_path, monkeypatch, capsys):
    cli = plugin_module("cli")
    store_dir = tmp_path / "store"
    stats = tmp_path / "stats.jsonl"
    notes = tmp_path / "notes.txt"
    notes.write_text("original bytes\n", encoding="utf-8")
    monkeypatch.setenv("SUTRA_STORE_DIR", str(store_dir))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    monkeypatch.delenv("SUTRA_ENABLED", raising=False)
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "missing-mode"))

    store_module = plugin_module("store")
    calls_module = plugin_module("calls")
    entry = store_module.store_from_env().put("original bytes\n")
    assert entry is not None
    assert calls_module.remember(
        "session-1", "read_file", {"path": str(notes)}, entry.id) is True
    entries_before = sorted(p.name for p in store_dir.glob("su_*"))

    monkeypatch.setenv("SUTRA_MODE", "off")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"tool_name": "read_file", "texts": [BIG], "session_id": "s1"})))
    assert cli.main(["process-result", "--explain"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["changed"] is False
    assert report["texts"] == [BIG]
    decision = report["decisions"][0]
    assert decision["changed"] is False
    assert decision["rule"] == "disabled"
    assert "off" in decision["reason"]
    assert decision["id"] is None
    assert decision["saved_bytes"] == 0
    assert not stats.exists()
    assert sorted(p.name for p in store_dir.glob("su_*")) == entries_before

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "session_id": "session-1", "tool_name": "read_file",
        "arguments": {"path": str(notes)},
    })))
    assert cli.main(["pre-execute"]) == 0
    assert json.loads(capsys.readouterr().out) == {"decision": "allow"}


def test_mcp_compress_is_unchanged_and_stored_entries_still_restore(
        tmp_path, monkeypatch):
    store = tmp_path / "store"
    stats = tmp_path / "stats.jsonl"
    monkeypatch.setenv("SUTRA_STORE_DIR", str(store))
    store_module = plugin_module("store")
    entry = store_module.store_from_env().put(MCP_PAYLOAD)
    assert entry is not None
    entries_before = sorted(p.name for p in store.glob("su_*"))

    env = _off_env(tmp_path, SUTRA_STORE_DIR=str(store),
                   SUTRA_STATS_FILE=str(stats),
                   SUTRA_MODE_FILE=str(tmp_path / "missing-mode"))
    session = McpSession(env=env)
    try:
        session.request("initialize", request_id=1)
        compressed = tool_text(session.call_tool(
            "sutra_compress", {"tool": "bash", "output": MCP_PAYLOAD}))
        assert compressed["changed"] is False
        assert compressed["marker"] is False
        assert compressed["id"] is None
        assert compressed["output"] == MCP_PAYLOAD
        assert compressed["original_bytes"] == compressed["compressed_bytes"]
        assert "[sutra:" not in compressed["output"]
        assert sorted(p.name for p in store.glob("su_*")) == entries_before
        assert not stats.exists()

        restored = tool_text(session.call_tool(
            "sutra_restore",
            {"id": entry.id, "mode": "full", "max_bytes": 65536}))
        assert restored["status"] == "ok"
        assert restored["content"] == MCP_PAYLOAD
    finally:
        assert session.close() == 0


def test_mode_config_and_stats_keep_working_in_off_mode(
        tmp_path, monkeypatch, capsys):
    cli = plugin_module("cli")
    monkeypatch.setenv("SUTRA_MODE", "off")
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))

    assert cli.main(["mode", "--json"]) == 0
    mode = json.loads(capsys.readouterr().out)
    assert mode["mode"] == "off"
    assert mode["source"] == "explicit"
    assert mode["policy"]["passes"] == 0

    assert cli.main(["config", "show", "--json"]) == 0
    config = json.loads(capsys.readouterr().out)
    assert config["enabled"] is False
    assert config["mode"] == "off"
    assert config["mode_source"] == "explicit"
    assert config["prompt_enabled"] is False

    assert cli.main(["stats", "--json"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["records"] == 0
    assert not (tmp_path / "stats.jsonl").exists()


def test_hermes_provider_usage_hook_is_silent_while_off(sutra, monkeypatch):
    monkeypatch.setenv("SUTRA_MODE", "off")
    before = sutra.metrics_snapshot()["provider"]
    assert sutra.api_usage(usage={
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_tokens": 30,
        "cache_write_tokens": 10,
    }) is None
    assert sutra.metrics_snapshot()["provider"] == before


def test_hermes_middleware_and_request_stage_are_off_while_restore_works(
        sutra, tmp_path, monkeypatch):
    store = tmp_path / "store"
    stats = tmp_path / "stats.jsonl"
    request_stats = tmp_path / "stats-request.jsonl"
    mode_file = tmp_path / "mode"
    mode_file.write_text("off\n", encoding="utf-8")
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    monkeypatch.delenv("SUTRA_ENABLED", raising=False)
    monkeypatch.setenv("SUTRA_STORE_DIR", str(store))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))

    store_module = plugin_module("store")
    entry = store_module.store_from_env().put(BIG)
    assert entry is not None
    entries_before = sorted(p.name for p in store.glob("su_*"))

    result = {"output": BIG, "exit_code": 0}
    served = sutra.tool_execution(
        next_call=lambda args: result, tool_name="bash", args={},
        session_id="session-1")
    assert served is result
    assert served["output"] == BIG

    request = {
        "model": "m",
        "messages": [
            {"role": "tool", "tool_call_id": "c1",
             "content": '[sutra: partial · id="deadbeef"]\n' + BIG},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "next"},
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "continue"},
            {"role": "assistant", "content": "still"},
            {"role": "user", "content": "last"},
        ],
    }
    assert sutra.request_middleware(
        request=request, session_id="session-1") is None
    assert sutra.policy.mode() == "off"
    assert sutra.policy.section() == ""
    assert sorted(p.name for p in store.glob("su_*")) == entries_before
    assert not stats.exists()
    assert not request_stats.exists()

    restored = json.loads(sutra.restore(
        {"id": entry.id, "mode": "bytes", "start": 0, "end": 64}))
    assert restored["status"] == "ok"
    assert restored["content"] == BIG[:64]
    assert restored["returned_bytes"] == 64
