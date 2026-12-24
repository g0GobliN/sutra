"""Uniform agent-policy transport: parity, idempotence and the off switch."""

from __future__ import annotations

import http.client
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from conftest import expose_package, plugin_module, ROOT

policy = plugin_module("policy")
config = plugin_module("config")
hybrid = plugin_module("hybrid")
proxy = plugin_module("proxy")
opencode = plugin_module("opencode")
openclaw = plugin_module("openclaw")
claude_code = plugin_module("claude_code")
codex = plugin_module("codex")
MCP = ROOT / "scripts" / "sutra-mcp-server.py"
CLAUDE_HOOK = ROOT / "scripts" / "sutra-claude-code-hook.py"
CODEX_HOOK = ROOT / "scripts" / "sutra-codex-hook.py"
GENERIC_CLI = ROOT / "scripts" / "sutra-cli.py"


def _set_active(monkeypatch, *, mode="balanced", policy_override=None,
                variant=None):
    monkeypatch.delenv("SUTRA_POLICY_UNIFORM", raising=False)
    monkeypatch.setenv("SUTRA_MODE", mode)
    if policy_override is None:
        monkeypatch.delenv("SUTRA_POLICY", raising=False)
    else:
        monkeypatch.setenv("SUTRA_POLICY", policy_override)
    if variant is None:
        monkeypatch.delenv("SUTRA_POLICY_VARIANT", raising=False)
    else:
        monkeypatch.setenv("SUTRA_POLICY_VARIANT", variant)


def _child_env(tmp_path, **overrides):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("SUTRA_")}
    env["SUTRA_MODE_FILE"] = str(tmp_path / "missing-mode")
    env["HOME"] = str(tmp_path / "home")
    env["HERMES_HOME"] = str(tmp_path / "home" / "hermes")
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


@pytest.fixture()
def library(tmp_path):
    exposed = expose_package(tmp_path / "lib" / "sutra")
    return exposed.parent


def _node_run(script_text, env, cwd):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = Path(cwd) / "scenario.mjs"
    script.write_text(script_text, encoding="utf-8")
    return subprocess.run([node, str(script)], capture_output=True, text=True,
                          timeout=60, cwd=str(cwd), env=env)


def test_uniform_carrier_defaults_on_and_follows_mode_mapping(monkeypatch):
    monkeypatch.delenv("SUTRA_POLICY_UNIFORM", raising=False)
    monkeypatch.delenv("SUTRA_POLICY_VARIANT", raising=False)
    monkeypatch.delenv("SUTRA_POLICY", raising=False)
    monkeypatch.setenv("SUTRA_MODE", "balanced")
    assert config.resolve().policy_uniform is True
    assert policy.uniform_enabled() is True
    balanced = policy.section()
    assert balanced == policy.LEAN_BALANCED_TEXT
    assert policy.carrier_text() == balanced

    for mode, expected_mode in (("aggressive", "aggressive"),
                                ("beast", "aggressive")):
        _set_active(monkeypatch, mode=mode)
        assert policy.carrier_text().startswith(
            f"SUTRA cost policy (mode: {expected_mode})")
    # Compact defaults beast to the aggressive tiny text.
    assert policy.carrier_text() == policy.TINY_AGGRESSIVE_TEXT
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "tiny")
    assert policy.carrier_text() == policy.TINY_AGGRESSIVE_TEXT
    monkeypatch.delenv("SUTRA_POLICY_VARIANT", raising=False)

    _set_active(monkeypatch, mode="balanced", policy_override="aggressive")
    assert policy.carrier_text().startswith(
        "SUTRA cost policy (mode: aggressive)")
    assert policy.carrier_text() == policy.TINY_AGGRESSIVE_TEXT
    _set_active(monkeypatch, mode="balanced", policy_override="off")
    assert policy.uniform_enabled() is False
    assert policy.carrier_text() == ""

    _set_active(monkeypatch, mode="off")
    assert policy.uniform_enabled() is False
    assert policy.carrier_text() == ""
    monkeypatch.setenv("SUTRA_MODE", "balanced")
    monkeypatch.setenv("SUTRA_ENABLED", "0")
    assert config.resolve().policy_uniform is False
    assert policy.carrier_text() == ""
    # The removed experiment flag is ignored: the carrier stays active.
    monkeypatch.delenv("SUTRA_ENABLED", raising=False)
    monkeypatch.setenv("SUTRA_POLICY_UNIFORM", "0")
    assert policy.uniform_enabled() is True
    assert policy.carrier_text() == policy.LEAN_BALANCED_TEXT


def test_policy_variants_default_to_compact_and_are_bounded(monkeypatch):
    monkeypatch.setenv("SUTRA_MODE", "balanced")
    monkeypatch.delenv("SUTRA_POLICY_VARIANT", raising=False)
    monkeypatch.delenv("SUTRA_POLICY_UNIFORM", raising=False)
    # The compact default is active without any extra switch.
    assert policy.variant() == "compact"
    assert policy.section() == policy.LEAN_BALANCED_TEXT
    _set_active(monkeypatch, mode="balanced")
    assert policy.variant() == "compact"
    assert policy.section() == policy.LEAN_BALANCED_TEXT
    _set_active(monkeypatch, mode="aggressive")
    assert policy.section() == policy.TINY_AGGRESSIVE_TEXT
    # Beast uses the aggressive tiny text under compact, including the
    # aggressive policy level that beast maps to.
    _set_active(monkeypatch, mode="beast")
    assert policy.variant() == "compact"
    assert policy.section() == policy.TINY_AGGRESSIVE_TEXT
    # A recognized SUTRA_POLICY override selects its text via compact too.
    _set_active(monkeypatch, mode="beast", policy_override="balanced")
    assert policy.section() == policy.LEAN_BALANCED_TEXT
    _set_active(monkeypatch, mode="beast")
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "standard")
    assert policy.section().startswith("SUTRA cost policy (mode: aggressive)\nManaged by SUTRA")
    assert policy.variant() == "standard"
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "tiny")
    assert policy.section() == policy.TINY_AGGRESSIVE_TEXT
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "standard")
    _set_active(monkeypatch, mode="balanced", variant="standard")
    assert policy.section().startswith("SUTRA cost policy (mode: balanced)\nManaged by SUTRA")
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "lean")
    _set_active(monkeypatch, mode="balanced", variant="lean")
    assert policy.section() == policy.LEAN_BALANCED_TEXT
    assert policy.variant() == "lean"
    _set_active(monkeypatch, mode="aggressive", variant="lean")
    assert policy.section() == policy.LEAN_AGGRESSIVE_TEXT
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "tiny")
    _set_active(monkeypatch, mode="balanced", variant="tiny")
    assert policy.section() == policy.TINY_BALANCED_TEXT
    _set_active(monkeypatch, mode="aggressive", variant="tiny")
    assert policy.section() == policy.TINY_AGGRESSIVE_TEXT
    monkeypatch.setenv("SUTRA_POLICY_VARIANT", "bogus")
    _set_active(monkeypatch, mode="balanced", variant="bogus")
    assert policy.variant() == "compact"
    assert policy.section() == policy.LEAN_BALANCED_TEXT
    for name in ("LEAN_BALANCED_TEXT", "LEAN_AGGRESSIVE_TEXT",
                 "TINY_BALANCED_TEXT", "TINY_AGGRESSIVE_TEXT"):
        text = getattr(policy, name)
        assert len(text) < len(policy._BALANCED_TEXT)
        assert "Always preserve correctness" in text
    assert policy.COMPACT_BALANCED_TEXT is policy.LEAN_BALANCED_TEXT
    assert policy.COMPACT_AGGRESSIVE_TEXT is policy.TINY_AGGRESSIVE_TEXT
    _set_active(monkeypatch, mode="off")
    assert policy.section() == ""


def test_request_injection_is_once_and_provider_shaped(monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    chat = {"model": "m", "messages": [
        {"role": "system", "content": "base"},
        {"role": "user", "content": "hi"},
    ]}
    injected = policy.inject_request(chat, provider="openai")
    assert injected is not None
    assert injected["messages"][0]["content"] == "base\n\n" + expected
    assert "SUTRA cost policy" in injected["messages"][0]["content"]
    assert injected["messages"][0]["content"].count("SUTRA cost policy") == 1
    assert policy.inject_request(injected, provider="openai") is None
    assert chat["messages"][0]["content"] == "base"  # input untouched

    anthropic = {"model": "m", "max_tokens": 10,
                 "messages": [{"role": "user", "content": "hi"}]}
    anthropic_out = policy.inject_request(anthropic, provider="anthropic")
    assert anthropic_out is not None
    assert anthropic_out["system"] == expected
    assert [m["role"] for m in anthropic_out["messages"]] == ["user"]
    assert policy.inject_request(anthropic_out, provider="anthropic") is None

    responses = {"model": "m", "instructions": "base", "input": []}
    responses_out = policy.inject_request(responses, provider="openai")
    assert responses_out is not None
    assert responses_out["instructions"] == "base\n\n" + expected

    monkeypatch.setenv("SUTRA_MODE", "off")
    off_cfg = config.resolve()
    assert policy.inject_request(chat, off_cfg) is None


class _HermesCtx:
    def __init__(self, *, supports_sections=True):
        self.sections = []
        self.middleware = []
        self.tools = []
        self._supports = supports_sections

    def register_middleware(self, kind, callback):
        self.middleware.append((kind, callback))

    def register_tool(self, **kwargs):
        self.tools.append(kwargs)

    def __getattr__(self, name):
        if name == "register_system_prompt_section" and not self._supports:
            raise AttributeError(name)
        if name == "register_system_prompt_section":
            def register(section_id, content, *, position="after_memory",
                         max_chars=4_000):
                if any(item[0] == section_id for item in self.sections):
                    raise ValueError("duplicate section")
                self.sections.append((section_id, content, position, max_chars))
            return register
        raise AttributeError(name)


def test_hermes_section_and_fallback_give_the_same_text_once(sutra, monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    ctx = _HermesCtx()
    sutra.register(ctx)
    assert [item[0] for item in ctx.sections] == [policy.SECTION_ID]
    assert ctx.sections[0][1]({}) == expected
    callback = dict(ctx.middleware)["llm_request"]
    request = {"model": "m", "messages": [
        {"role": "system", "content": "base"},
        {"role": "user", "content": "hi"},
    ]}
    # The host-frozen section is the carrier; middleware must not add a copy.
    assert callback(request=request, session_id="h1") is None

    fallback = _HermesCtx(supports_sections=False)
    sutra.register(fallback)
    assert fallback.sections == []
    callback = dict(fallback.middleware)["llm_request"]
    result = callback(request=request, session_id="h2")
    assert result is not None and result["source"] == "sutra"
    content = result["request"]["messages"][0]["content"]
    assert content == "base\n\n" + expected
    assert content.count("SUTRA cost policy") == 1
    assert callback(request=result["request"], session_id="h2") is None

    off_ctx = _HermesCtx(supports_sections=False)
    _set_active(monkeypatch, mode="off")
    sutra.register(off_ctx)
    off_callback = dict(off_ctx.middleware)["llm_request"]
    assert off_callback(request=request, session_id="h3") is None


def test_claude_session_start_hook_and_installer_carry_policy(monkeypatch,
                                                               tmp_path):
    _set_active(monkeypatch)
    expected = policy.section()
    payload = json.dumps({"hook_event_name": "SessionStart",
                          "session_id": "claude-1", "source": "startup"})
    env = _child_env(tmp_path, SUTRA_MODE="balanced",
                     PYTHONPATH=str(tmp_path))
    result = subprocess.run([sys.executable, str(CLAUDE_HOOK)],
                            input=payload, capture_output=True, text=True,
                            cwd=str(ROOT), env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert response["hookSpecificOutput"]["additionalContext"] == expected

    off_env = _child_env(tmp_path, SUTRA_MODE="off")
    off = subprocess.run([sys.executable, str(CLAUDE_HOOK)],
                         input=payload, capture_output=True, text=True,
                         cwd=str(ROOT), env=off_env, timeout=60)
    assert json.loads(off.stdout) == {}

    policy_off_env = _child_env(tmp_path, SUTRA_MODE="balanced",
                                SUTRA_POLICY="off")
    policy_off = subprocess.run([sys.executable, str(CLAUDE_HOOK)],
                                input=payload, capture_output=True, text=True,
                                cwd=str(ROOT), env=policy_off_env, timeout=60)
    assert json.loads(policy_off.stdout) == {}

    document = {}
    command, args = "/venv/python", ["-m", "sutra.hook"]
    assert claude_code.add_hook(document, command, args) is True
    assert "SessionStart" in document["hooks"]
    assert "PostToolUse" in document["hooks"]
    assert claude_code.add_hook(document, command, args) is False
    assert claude_code.remove_sutra_hooks(document) is True
    assert document == {}


def test_codex_session_start_hook_and_installer_carry_policy(monkeypatch,
                                                              tmp_path):
    _set_active(monkeypatch)
    expected = policy.section()
    payload = json.dumps({"hook_event_name": "SessionStart",
                          "session_id": "codex-1", "source": "startup"})
    env = _child_env(tmp_path, SUTRA_MODE="balanced")
    result = subprocess.run([sys.executable, str(CODEX_HOOK)],
                            input=payload, capture_output=True, text=True,
                            cwd=str(ROOT), env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert response["hookSpecificOutput"]["additionalContext"] == expected

    off_env = _child_env(tmp_path, SUTRA_MODE="off")
    off = subprocess.run([sys.executable, str(CODEX_HOOK)],
                         input=payload, capture_output=True, text=True,
                         cwd=str(ROOT), env=off_env, timeout=60)
    assert json.loads(off.stdout) == {}

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    assert codex._install_hook("/venv/python", dry_run=False)[0] == 0
    document = json.loads(codex.hooks_path().read_text(encoding="utf-8"))
    assert any("sutra-codex-hook.py" in handler["command"]
               for group in document["hooks"]["PostToolUse"]
               for handler in group["hooks"])
    assert any("sutra-codex-hook.py" in handler["command"]
               for group in document["hooks"]["SessionStart"]
               for handler in group["hooks"])
    assert codex._remove_hook(dry_run=False)[0] == 0
    assert not codex.hooks_path().exists()


def test_proxy_appends_identical_policy_once_for_both_shapes(monkeypatch):
    _set_active(monkeypatch)
    cfg = config.resolve()
    expected = policy.section()
    retain = lambda *_args, **_kwargs: None  # noqa: E731 - tiny test double

    anthropic = json.dumps({
        "model": "claude-test", "max_tokens": 32,
        "messages": [{"role": "user", "content": "hi"}],
    }).encode()
    new_body, reason = proxy.rewrite_body(
        anthropic, cfg, retain, provider="anthropic")
    assert reason is not None
    parsed = json.loads(new_body)
    assert parsed["system"] == expected
    again, reason_again = proxy.rewrite_body(
        new_body, cfg, retain, provider="anthropic")
    assert again == new_body and reason_again is None

    chat = json.dumps({
        "model": "gpt-test",
        "messages": [{"role": "system", "content": "base"},
                     {"role": "user", "content": "hi"}],
    }).encode()
    new_chat, reason = proxy.rewrite_body(
        chat, cfg, retain, provider="openai")
    assert reason is not None
    parsed_chat = json.loads(new_chat)
    assert parsed_chat["messages"][0]["content"] == "base\n\n" + expected
    assert parsed_chat["messages"][0]["content"].count("SUTRA cost policy") == 1

    _set_active(monkeypatch, mode="off")
    off_cfg = config.resolve()
    kept, reason = proxy.rewrite_body(
        anthropic, off_cfg, retain, provider="anthropic")
    assert kept == anthropic and reason is None


def test_proxy_loopback_delivers_the_policy_once(monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    seen: list[bytes] = []

    class Upstream(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            seen.append(self.rfile.read(length))
            payload = b'{"id":"msg_1","type":"message"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    cfg = config.resolve()
    server = proxy.make_server(
        host="127.0.0.1", port=0,
        upstream=f"http://127.0.0.1:{upstream.server_address[1]}", cfg=cfg)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        body = json.dumps({
            "model": "claude-test", "max_tokens": 32,
            "messages": [{"role": "user", "content": "hi"}],
        }).encode()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("POST", "/v1/messages", body=body,
                           headers={"Content-Type": "application/json",
                                    "x-api-key": "test"})
        response = connection.getresponse()
        response.read()
        connection.close()
        assert response.status == 200
        sent = json.loads(seen[-1])
        assert sent["system"] == expected
        assert sent["system"].count("SUTRA cost policy") == 1

        second = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        second.request("POST", "/v1/messages",
                       body=json.dumps(sent).encode(),
                       headers={"Content-Type": "application/json",
                                "x-api-key": "test"})
        second.getresponse().read()
        second.close()
        sent_again = json.loads(seen[-1])
        assert sent_again["system"] == expected
        assert str(sent_again).count("SUTRA cost policy") == 1
    finally:
        server.shutdown()
        server.server_close()
        upstream.shutdown()
        upstream.server_close()


def test_cli_and_mcp_policy_visibility(monkeypatch, tmp_path, sutra):
    _set_active(monkeypatch)
    expected = policy.section()
    env = _child_env(tmp_path, SUTRA_MODE="balanced")
    cli = subprocess.run([sys.executable, "-m", "sutra.cli", "policy", "--json"],
                         capture_output=True, text=True, cwd=str(ROOT),
                         env=env, timeout=60)
    assert cli.returncode == 0, cli.stderr
    info = json.loads(cli.stdout)
    assert info["mode"] == "balanced" and info["uniform"] is True
    assert info["text"] == expected and info["inject"] == expected

    generic = subprocess.run([sys.executable, str(GENERIC_CLI), "policy"],
                             capture_output=True, text=True, cwd=str(ROOT),
                             env=env, timeout=60)
    assert generic.returncode == 0, generic.stderr
    generic_info = json.loads(generic.stdout)
    assert generic_info["inject"] == expected
    assert generic_info["text"] == expected

    off_env = _child_env(tmp_path, SUTRA_MODE="off")
    off = subprocess.run([sys.executable, "-m", "sutra.cli", "policy", "--json"],
                         capture_output=True, text=True, cwd=str(ROOT),
                         env=off_env, timeout=60)
    assert json.loads(off.stdout)["inject"] == ""

    from test_mcp_adapter import McpSession, tool_text
    session = McpSession(env=env)
    try:
        session.request("initialize", request_id=1)
        tools = session.request("tools/list", request_id=2)["result"]["tools"]
        names = [tool["name"] for tool in tools]
        assert "sutra_policy" in names
        visible = tool_text(session.call_tool("sutra_policy", {}))
        assert visible["text"] == expected
        assert visible["mode"] == "balanced"
    finally:
        assert session.close() == 0

    policy_off_env = _child_env(tmp_path, SUTRA_MODE="balanced",
                                SUTRA_POLICY="off")
    session = McpSession(env=policy_off_env)
    try:
        session.request("initialize", request_id=1)
        tools = session.request("tools/list", request_id=2)["result"]["tools"]
        assert [tool["name"] for tool in tools] == [
            "sutra_compress", "sutra_restore"]
    finally:
        assert session.close() == 0


def test_opencode_system_transform_and_v2_context_deliver_once(
        library, tmp_path, monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    plugin = tmp_path / "plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable,
                                      home=tmp_path / "home"), encoding="utf-8")
    env = _child_env(
        tmp_path, SUTRA_MODE="balanced",
        PYTHONPATH=str(library), EXPECTED=expected)
    body = f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const expected = process.env.EXPECTED
// V1 system transform: the host freezes plugin sections into system[].
const hooks = await plugin.default.server()
const output = {{ system: ["base"] }}
await hooks["experimental.chat.system.transform"]({{ sessionID: "s1" }}, output)
assert.deepEqual(output.system, ["base", expected])
await hooks["experimental.chat.system.transform"]({{ sessionID: "s1" }}, output)
assert.equal(output.system.filter((part) => part.includes("SUTRA cost policy")).length, 1)
// V2 context hook: messages carry no system entry, so a system message is added.
const sessionHooks = {{}}
const ctx = {{
  tool: {{ transform: async () => ({{ dispose() {{}} }}),
           hook: async () => ({{ dispose() {{}} }}) }},
  session: {{ hook: async (name, cb) => {{ sessionHooks[name] = cb; return {{ dispose() {{}} }} }} }},
}}
await plugin.default.setup(ctx)
const messages = [{{ role: "user", content: [{{ type: "text", text: "hi" }}] }}]
await sessionHooks.context({{ sessionID: "s2", messages }})
assert.equal(messages[0].role, "system")
assert.deepEqual(messages[0].content, [{{ type: "text", text: expected }}])
await sessionHooks.context({{ sessionID: "s2", messages }})
assert.equal(messages.filter((m) => JSON.stringify(m).includes("SUTRA cost policy")).length, 1)
// Appending to an existing system message also keeps one copy.
const messages2 = [{{ role: "system", content: "base" }}, {{ role: "user", content: "hi" }}]
await sessionHooks.context({{ sessionID: "s3", messages: messages2 }})
assert.equal(messages2[0].content, "base\\n\\n" + expected)
process.stdout.write("opencode uniform ok")
"""
    result = _node_run(body, env, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode uniform ok" in result.stdout

    gate_off = _child_env(
        tmp_path, SUTRA_MODE="balanced", SUTRA_POLICY="off",
        PYTHONPATH=str(library), EXPECTED=expected)
    body_off = f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.default.server()
const output = {{ system: ["base"] }}
await hooks["experimental.chat.system.transform"]({{ sessionID: "s1" }}, output)
assert.deepEqual(output.system, ["base"])
const sessionHooks = {{}}
const ctx = {{
  tool: {{ transform: async () => ({{ dispose() {{}} }}),
           hook: async () => ({{ dispose() {{}} }}) }},
  session: {{ hook: async (name, cb) => {{ sessionHooks[name] = cb; return {{ dispose() {{}} }} }} }},
}}
await plugin.default.setup(ctx)
const messages = [{{ role: "user", content: "hi" }}]
await sessionHooks.context({{ sessionID: "s2", messages }})
assert.deepEqual(messages, [{{ role: "user", content: "hi" }}])
process.stdout.write("opencode off ok")
"""
    off = _node_run(body_off, gate_off, tmp_path)
    assert off.returncode == 0, off.stdout + off.stderr
    assert "opencode off ok" in off.stdout


def test_opencode_v1_setup_called_with_v1_context_keeps_system_policy(
        library, tmp_path, monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    plugin = tmp_path / "plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable,
                                      home=tmp_path / "home"), encoding="utf-8")
    env = _child_env(
        tmp_path, SUTRA_MODE="balanced",
        PYTHONPATH=str(library), EXPECTED=expected)
    body = f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const expected = process.env.EXPECTED
// OpenCode 1.19.6 calls setup() with its V1 context while also using server().
const v1ctx = {{
  options: {{}}, agent: [], aisdk: {{}}, catalog: [], command: {{}},
  integration: [], plugin: [], reference: {{}}, skill: [],
}}
const setupHooks = await plugin.default.setup(v1ctx)
const hooks = await plugin.default.server()
for (const sessionID of ["ses_main", "ses_main", "ses_main"]) {{
  const output = {{ system: ["base"] }}
  await hooks["experimental.chat.system.transform"]({{ sessionID }}, output)
  assert.equal(output.system.filter((part) => part.includes("SUTRA cost policy")).length, 1)
  assert.equal(output.system[1], expected)
}}
const setupOutput = {{ system: ["base"] }}
await setupHooks["experimental.chat.system.transform"]({{ sessionID: "ses_main" }}, setupOutput)
assert.equal(setupOutput.system.filter((part) => part.includes("SUTRA cost policy")).length, 1)
assert.equal(setupOutput.system[1], expected)
process.stdout.write("opencode v1 setup ok")
"""
    result = _node_run(body, env, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode v1 setup ok" in result.stdout


def test_openclaw_before_prompt_build_and_manifest_carry_policy(
        library, tmp_path, monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    plugin = tmp_path / "sutra-openclaw.js"
    plugin.write_text(openclaw.render(python=sys.executable,
                                      home=tmp_path / "home"), encoding="utf-8")
    manifest = json.loads(openclaw.render_manifest())
    assert manifest["contracts"]["conversationAccess"] == ["read"]

    env = _child_env(
        tmp_path, SUTRA_MODE="balanced",
        PYTHONPATH=str(library), EXPECTED=expected, SUTRA_PLUGIN=str(plugin))
    script = """
import { createRequire } from "node:module"
const require = createRequire(import.meta.url)
const assert = require("node:assert/strict")
const plugin = require(process.env.SUTRA_PLUGIN)
const hooks = {}
const api = {
  on: (name, handler) => { hooks[name] = handler },
  registerTool: () => {},
  registerAgentToolResultMiddleware: () => {},
}
plugin.register({ api, logger: { info() {}, warn() {} } })
Promise.resolve(hooks["before_prompt_build"](
  { systemPrompt: "base", messages: [] }, { sessionKey: "s1" }
)).then(async (first) => {
  assert.deepEqual(first, { appendSystemContext: process.env.EXPECTED })
  const second = await hooks["before_prompt_build"](
    { systemPrompt: "base\\n\\n" + process.env.EXPECTED }, { sessionKey: "s1" }
  )
  assert.equal(second, undefined)
  process.stdout.write("openclaw uniform ok")
}).catch((error) => { console.error(error); process.exit(1) })
"""
    result = _node_run(script, env, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "openclaw uniform ok" in result.stdout

    off_env = _child_env(
        tmp_path, SUTRA_MODE="balanced", SUTRA_POLICY="off",
        PYTHONPATH=str(library), EXPECTED=expected, SUTRA_PLUGIN=str(plugin))
    off_script = """
import { createRequire } from "node:module"
const require = createRequire(import.meta.url)
const assert = require("node:assert/strict")
const plugin = require(process.env.SUTRA_PLUGIN)
const hooks = {}
const api = { on: (name, handler) => { hooks[name] = handler },
              registerTool: () => {}, registerAgentToolResultMiddleware: () => {} }
plugin.register({ api, logger: { info() {}, warn() {} } })
Promise.resolve(hooks["before_prompt_build"](
  { systemPrompt: "base", messages: [] }, { sessionKey: "s1" }
)).then((result) => {
  assert.equal(result, undefined)
  process.stdout.write("openclaw off ok")
}).catch((error) => { console.error(error); process.exit(1) })
"""
    off = _node_run(off_script, off_env, tmp_path)
    assert off.returncode == 0, off.stdout + off.stderr
    assert "openclaw off ok" in off.stdout


def test_dsh_system_prompt_section_carries_policy_once(library, tmp_path,
                                                       monkeypatch):
    _set_active(monkeypatch)
    expected = policy.section()
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    (bundle_dir / "package.json").write_text(
        json.dumps({"type": "module"}), encoding="utf-8")
    shutil.copy(ROOT / "dsh_host_index.js", bundle_dir / "index.js")
    env = _child_env(
        tmp_path, SUTRA_MODE="balanced",
        PYTHONPATH=str(library), SUTRA_BUNDLE=str(bundle_dir / "index.js"),
        EXPECTED=expected, DSH_TEST_HOME=str(tmp_path / "dsh-home"))
    script = """
import assert from "node:assert/strict"
import { pathToFileURL } from "node:url"
const { apply } = await import(pathToFileURL(process.env.SUTRA_BUNDLE).href)
const handlers = {}
let section = null
const mcpManager = { register() {} }
const systemPrompt = {
  section: (definition) => { section = definition; return () => {} },
}
const context = {
  on: (name, handler) => { handlers[name] = handler },
  get: (name) => (name === "systemPrompt" ? systemPrompt : mcpManager),
  logger: { info() {}, warn() {} },
}
apply(context, {
  python: process.env.SUTRA_PYTHON,
  pythonPath: process.env.PYTHONPATH,
  home: process.env.DSH_TEST_HOME,
  native: false,
  minTextBytes: 8,
})
assert.ok(section, "expected a system prompt section")
assert.equal(section.name, "sutra:cost-policy")
assert.equal(section.interpolate, false)
assert.equal(section.text({}), process.env.EXPECTED)
assert.equal(section.text({}), process.env.EXPECTED)
process.stdout.write("dsh uniform ok")
"""
    env["SUTRA_PYTHON"] = sys.executable
    result = _node_run(script, env, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "dsh uniform ok" in result.stdout

    off_env = dict(env, SUTRA_MODE="off")
    off_script = """
import assert from "node:assert/strict"
import { pathToFileURL } from "node:url"
const { apply } = await import(pathToFileURL(process.env.SUTRA_BUNDLE).href)
let section = null
const context = {
  on: () => {},
  get: (name) => (name === "systemPrompt"
    ? { section: (definition) => { section = definition; return () => {} } }
    : { register() {} }),
  logger: { info() {}, warn() {} },
}
apply(context, {
  python: process.env.SUTRA_PYTHON,
  pythonPath: process.env.PYTHONPATH,
  home: process.env.DSH_TEST_HOME,
  native: false,
  minTextBytes: 8,
})
assert.equal(section, null)
process.stdout.write("dsh off ok")
"""
    off = _node_run(off_script, off_env, tmp_path)
    assert off.returncode == 0, off.stdout + off.stderr
    assert "dsh off ok" in off.stdout


def test_hybrid_keeps_the_policy_block_byte_identical(monkeypatch, tmp_path):
    _set_active(monkeypatch)
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", "0")
    cfg = config.resolve()
    expected = policy.section()
    store_module = plugin_module("store")
    prompt_module = plugin_module("prompt")
    store = store_module.Store(store_module.StoreConfig(
        directory=str(tmp_path / "store")))
    retain = prompt_module.host_retainer(store=store, session_id="s1")
    system = "\n".join(
        f"System instruction line {i} with enough padding to preview."
        for i in range(80)) + "\n\n" + expected
    request = {
        "model": "m",
        "max_tokens": 100,
        "system": system,
        "messages": [{"role": "user", "content": "hi"}],
    }
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain)
    assert decision.changed is True
    outbound_system = decision.request["system"]
    assert expected in outbound_system
    assert outbound_system.count("SUTRA cost policy") == 1
    assert outbound_system.endswith(expected)
