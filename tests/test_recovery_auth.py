"""Session-bound recovery authorization.

A content-addressed id is not a capability token: restoring an entry is bound
to the session ids recorded on the entry, and cross-session reads are denied
before any scope bytes are opened. An explicit local escape exists for an
operator who has no session context (`--unscoped` / SUTRA_RESTORE_UNSCOPED=1).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import plugin_module
from test_cli_adapter import run_cli

ROOT = Path(__file__).resolve().parents[1]
ID_RE = re.compile(r"id=(su_[0-9a-f]{32})")

SECRET = "SECRET-RECOVERY-AUTH-TOKEN-8Q"


def big():
    lines = [f"build line {i} nominal" for i in range(3000)]
    lines[1500] = f"CLUE: {SECRET}"
    return "\n".join(lines)


def make_store(sutra, tmp_path, **overrides):
    cfg = sutra.store.StoreConfig(directory=str(tmp_path / "store"), **overrides)
    return sutra.store.Store(cfg)


@pytest.fixture()
def owned_store(sutra, tmp_path):
    store = make_store(sutra, tmp_path)
    payload = "owned payload with " + SECRET + "\n" + "x" * 200
    entry = store.put(payload, tool_name="bash", session_id="session-a")
    assert entry is not None
    return store, entry, payload


def test_same_session_restore_is_allowed(sutra, owned_store):
    store, entry, payload = owned_store
    response = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full", "max_bytes": 65_536},
        store=store, session_id="session-a"))
    assert response["status"] == "ok"
    assert response["content"] == payload
    assert "content_note" in response


def test_other_session_and_copied_id_are_denied_without_content(sutra, owned_store):
    store, entry, _payload = owned_store
    response = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full", "max_bytes": 65_536},
        store=store, session_id="session-b"))
    assert response["status"] == "denied"
    assert response["id"] == entry.id
    assert "content_note" in response
    assert "note" in response
    # No content, size or offset fields leak on refusal.
    for key in ("content", "original_bytes", "payload_bytes", "document_bytes",
                "returned_bytes", "range", "next", "error"):
        assert key not in response, (key, response)
    assert SECRET not in json.dumps(response)
    assert "session-a" not in json.dumps(response)
    assert "session-b" not in json.dumps(response)


def test_reused_content_addressed_entry_is_restorable_by_writer_and_caller(
        sutra, tmp_path):
    store = make_store(sutra, tmp_path)
    payload = "shared content-addressed payload\n" * 20
    first = store.put(payload, tool_name="host-a", session_id="session-a")
    assert first is not None
    second = store.put(payload, tool_name="host-b", session_id="session-b",
                       entry_id=first.id)
    assert second is not None and second.id == first.id
    assert second.owners == ("session-a", "session-b")

    lookup = store.get(first.id)
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.owners == ("session-a", "session-b")
    # The writer's metadata provenance is unchanged; the caller trail is added.
    meta = json.loads(Path(first.meta_path).read_text(encoding="utf-8"))
    assert meta["session_id"] == "session-a"
    assert [c["session_id"] for c in meta["callers"]] == ["session-a", "session-b"]

    for session in ("session-a", "session-b"):
        restored = json.loads(sutra.recovery.restore(
            {"id": first.id, "mode": "full"}, store=store, session_id=session))
        assert restored["status"] == "ok", session
        assert restored["content"] == payload
    denied = json.loads(sutra.recovery.restore(
        {"id": first.id, "mode": "full"}, store=store, session_id="session-c"))
    assert denied["status"] == "denied"
    assert "content" not in denied


def test_unowned_entry_rule(sutra, tmp_path):
    store = make_store(sutra, tmp_path)
    payload = "written without a session"
    entry = store.put(payload)
    assert entry is not None
    lookup = store.get(entry.id)
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.owners == ()

    # Local unscoped callers keep existing unowned flows working.
    allowed = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store))
    assert allowed["status"] == "ok"
    assert allowed["content"] == payload

    # A caller with a session cannot claim an unowned entry, even unscoped.
    for kwargs in ({"session_id": "session-a"},
                   {"session_id": "session-a", "unscoped": True}):
        denied = json.loads(sutra.recovery.restore(
            {"id": entry.id, "mode": "full"}, store=store, **kwargs))
        assert denied["status"] == "denied"
        assert "content" not in denied


def test_owned_entry_denied_without_session_and_escape_hatch_is_explicit(
        sutra, owned_store, monkeypatch):
    store, entry, payload = owned_store

    denied = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store))
    assert denied["status"] == "denied"
    assert "SUTRA_RESTORE_UNSCOPED" in denied["note"]
    assert "content" not in denied

    via_library = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store, unscoped=True))
    assert via_library["status"] == "ok"
    assert via_library["content"] == payload

    monkeypatch.setenv("SUTRA_RESTORE_UNSCOPED", "1")
    via_env = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store))
    assert via_env["status"] == "ok"
    assert via_env["content"] == payload

    monkeypatch.setenv("SUTRA_RESTORE_UNSCOPED", "0")
    assert json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store))["status"] == "denied"

    # The escape never bypasses a supplied session that does not match.
    monkeypatch.setenv("SUTRA_RESTORE_UNSCOPED", "1")
    for session in ("session-b", "session-a"):
        response = json.loads(sutra.recovery.restore(
            {"id": entry.id, "mode": "full"}, store=store,
            session_id=session, unscoped=True))
        if session == "session-a":
            assert response["status"] == "ok"
        else:
            assert response["status"] == "denied"


def test_session_and_unscoped_in_tool_arguments_are_ignored(sutra, owned_store):
    store, entry, _payload = owned_store
    payload = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full", "session_id": "session-a",
         "unscoped": True}, store=store))
    assert payload["status"] == "denied"
    assert "content" not in payload


def test_denial_is_counted_and_telemetry_is_safe(sutra, owned_store, monkeypatch):
    store, entry, _payload = owned_store
    telemetry = plugin_module("telemetry")
    seen = []

    class FakeTelemetry:
        def record_recovery(self, status):
            seen.append(status)

    monkeypatch.setattr(telemetry, "get_telemetry", lambda *_a, **_k: FakeTelemetry())
    before = sutra.metrics_snapshot(store=store)
    response = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store, session_id="session-b"))
    assert response["status"] == "denied"
    after = sutra.metrics_snapshot(store=store)
    assert after["restores"].get("denied", 0) - before["restores"].get("denied", 0) == 1
    assert after["restores"]["total"] - before["restores"]["total"] == 1
    assert seen == ["denied"]

    class ExplodingTelemetry:
        def record_recovery(self, status):
            raise RuntimeError("telemetry down")

    monkeypatch.setattr(telemetry, "get_telemetry",
                        lambda *_a, **_k: ExplodingTelemetry())
    still = json.loads(sutra.recovery.restore(
        {"id": entry.id, "mode": "full"}, store=store, session_id="session-b"))
    assert still["status"] == "denied"


def test_hermes_handler_uses_host_session_kwarg_not_args(
        sutra, owned_store, monkeypatch):
    store, entry, payload = owned_store
    monkeypatch.setenv("SUTRA_STORE_DIR", store.dir)
    args = {"id": entry.id, "mode": "full"}
    assert json.loads(sutra.recovery.handle_tool_call(args))["status"] == "denied"
    ok = json.loads(sutra.recovery.handle_tool_call(args, session_id="session-a"))
    assert ok["status"] == "ok"
    assert ok["content"] == payload
    assert json.loads(sutra.recovery.handle_tool_call(
        args, session_id="session-b"))["status"] == "denied"
    # A model-supplied argument is never the session context.
    assert json.loads(sutra.recovery.handle_tool_call(
        {"id": entry.id, "mode": "full", "session_id": "session-a"}))["status"] == "denied"


def test_entry_owners_are_backward_compatible_with_writer_only_metadata(
        sutra, tmp_path):
    store = make_store(sutra, tmp_path)
    entry = store.put("writer only", tool_name="host", session_id="s1")
    assert entry is not None
    meta = json.loads(Path(entry.meta_path).read_text(encoding="utf-8"))
    assert "callers" not in meta
    assert store.get(entry.id).entry.owners == ("s1",)


def test_cli_restore_session_id_and_unscoped_escape(tmp_path):
    home = tmp_path / "home"
    env = dict(os.environ, HERMES_HOME=str(home), PYTHONPATH=str(ROOT))
    compressed = run_cli(
        ["compress", "--tool", "bash", "--session-id", "session-a"],
        stdin_text=big(), env=env)
    assert compressed.returncode == 0, compressed.stderr
    body = json.loads(compressed.stdout)
    assert body["id"]

    def restore(*extra, env_extra=None):
        run_env = dict(env)
        if env_extra:
            run_env.update(env_extra)
        result = run_cli(
            ["restore", "--id", body["id"], "--mode", "search",
             "--query", SECRET, "--context", "1", *extra], env=run_env)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    denied = restore()
    assert denied["status"] == "denied"
    assert SECRET not in json.dumps(denied)
    assert "content" not in denied

    same = restore("--session-id", "session-a")
    assert same["status"] == "ok"
    assert SECRET in same["content"]

    other = restore("--session-id", "session-b")
    assert other["status"] == "denied"
    assert "content" not in other

    escaped = restore("--unscoped")
    assert escaped["status"] == "ok"
    assert SECRET in escaped["content"]

    via_env = restore(env_extra={"SUTRA_RESTORE_UNSCOPED": "1"})
    assert via_env["status"] == "ok"
    assert SECRET in via_env["content"]

    # Unscoped never overrides a wrong explicit session.
    mismatch = restore("--session-id", "session-b", "--unscoped")
    assert mismatch["status"] == "denied"


def test_cli_unowned_entry_stays_restorable_without_session(tmp_path):
    home = tmp_path / "home"
    env = dict(os.environ, HERMES_HOME=str(home), PYTHONPATH=str(ROOT))
    compressed = run_cli(["compress", "--tool", "bash"], stdin_text=big(), env=env)
    body = json.loads(compressed.stdout)
    assert body["id"]

    ok = run_cli(["restore", "--id", body["id"]], env=env)
    assert json.loads(ok.stdout)["status"] == "ok"
    denied = run_cli(["restore", "--id", body["id"], "--session-id", "s1"], env=env)
    assert json.loads(denied.stdout)["status"] == "denied"


def _mcp_call_restore(server_env, arguments):
    from test_mcp_adapter import McpSession, tool_text

    session = McpSession(env=server_env)
    try:
        session.request("initialize", request_id=1)
        return tool_text(session.call_tool("sutra_restore", arguments))
    finally:
        assert session.close() == 0


def test_mcp_boundary_denies_owned_entry_unless_operator_opted_in(
        sutra, tmp_path, monkeypatch):
    home = tmp_path / "mcp-home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    store = plugin_module("store").store_from_env()
    payload = "mcp owned " + SECRET + "\n" + "y" * 200
    entry = store.put(payload, tool_name="bash", session_id="session-a")
    assert entry is not None
    env = dict(os.environ, HERMES_HOME=str(home))
    env.pop("SUTRA_RESTORE_UNSCOPED", None)

    denied = _mcp_call_restore(env, {"id": entry.id, "mode": "full"})
    assert denied["status"] == "denied"
    assert "content" not in denied

    # Model-supplied session_id and unscoped flags are ignored.
    spoofed = _mcp_call_restore(
        env, {"id": entry.id, "mode": "full", "session_id": "session-a"})
    assert spoofed["status"] == "denied"
    spoofed_unscoped = _mcp_call_restore(
        env, {"id": entry.id, "mode": "full", "unscoped": True})
    assert spoofed_unscoped["status"] == "denied"

    opted_in = dict(env, SUTRA_RESTORE_UNSCOPED="1")
    allowed = _mcp_call_restore(opted_in, {"id": entry.id, "mode": "full"})
    assert allowed["status"] == "ok"
    assert allowed["content"] == payload


def test_mcp_schema_exposes_no_session_argument():
    schema = plugin_module("recovery").TOOL_SCHEMA["parameters"]
    assert "session_id" not in schema["properties"]
    assert "unscoped" not in schema["properties"]
    assert schema.get("additionalProperties") is False


@pytest.mark.parametrize("which", ["claude", "codex"])
def test_claude_and_codex_hooks_store_the_host_session_owner(
        sutra, which, tmp_path):
    home = tmp_path / "hook-home"
    store_dir = tmp_path / "hook-store"
    env = dict(os.environ, HERMES_HOME=str(home), SUTRA_STORE_DIR=str(store_dir))
    text = big()
    if which == "claude":
        script = ROOT / "scripts" / "sutra-claude-code-hook.py"
        event = {"hook_event_name": "PostToolUse", "session_id": "hook-session",
                 "tool_name": "Bash", "tool_response": text}
    else:
        script = ROOT / "scripts" / "sutra-codex-hook.py"
        event = {"hook_event_name": "PostToolUse", "session_id": "hook-session",
                 "tool_name": "Bash", "tool_response": text}
    result = subprocess.run(
        [sys.executable, str(script)], input=json.dumps(event),
        capture_output=True, text=True, timeout=60, cwd=str(ROOT), env=env)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    output = (response.get("hookSpecificOutput", {}).get("updatedToolOutput")
              or response.get("stopReason"))
    assert isinstance(output, str) and "[sutra:" in output
    match = ID_RE.search(output)
    assert match, output[:500]

    store = plugin_module("store").Store(
        plugin_module("store").StoreConfig(directory=str(store_dir)))
    lookup = store.get(match.group(1))
    assert lookup.status == "ok" and lookup.entry is not None
    assert lookup.entry.owners == ("hook-session",)
    allowed = json.loads(sutra.recovery.restore(
        {"id": match.group(1), "mode": "search", "query": SECRET, "context": 1},
        store=store, session_id="hook-session"))
    assert allowed["status"] == "ok"
    denied = json.loads(sutra.recovery.restore(
        {"id": match.group(1), "mode": "search", "query": SECRET, "context": 1},
        store=store, session_id="other-session"))
    assert denied["status"] == "denied"
