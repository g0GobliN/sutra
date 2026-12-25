"""The automatic OpenCode adapter: generated plugin, safe install, real hook.

The plugin is JavaScript, so its protocol behaviour is exercised by a Node
script against the real Python CLI (no OpenCode process). OpenCode itself
loads the same generated file; the host-level proof lives in the optional
scripted-provider run documented in docs/guides/automatic-install.md.
"""

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

from conftest import expose_package

from conftest import plugin_module

opencode = plugin_module("opencode")
cli = plugin_module("cli")
installer = plugin_module("installer")
discovery = plugin_module("discovery")


@pytest.fixture()
def paths(tmp_path, monkeypatch):
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path, config


def test_render_embeds_json_paths_and_has_no_placeholders(tmp_path):
    home = tmp_path / "sutra home"
    text = opencode.render(python="/opt/sutra/bin/python", home=home)
    assert opencode.MARKER in text
    assert json.dumps("/opt/sutra/bin/python") in text
    assert json.dumps(str(home)) in text
    assert "__SUTRA_PYTHON__" not in text
    assert "__SUTRA_HOME__" not in text


def test_install_writes_a_private_plugin_and_is_idempotent(paths, capsys):
    root, config = paths
    path = opencode.plugin_path(config)
    assert opencode.install(python="/opt/python", home=root / "home",
                            config_path=config) == 0
    assert path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    else:
        assert path.is_file()
    assert opencode.MARKER in path.read_text(encoding="utf-8")
    assert opencode.configured(config) is True

    first = path.read_text(encoding="utf-8")
    assert opencode.install(python="/opt/python", home=root / "home",
                            config_path=config) == 0
    assert path.read_text(encoding="utf-8") == first
    assert "nothing to do" in capsys.readouterr().out


def test_reinstall_after_an_interpreter_change_backs_up_the_old_plugin(paths):
    root, config = paths
    path = opencode.plugin_path(config)
    assert opencode.install(python="/old/python", home=root / "home",
                            config_path=config) == 0
    assert opencode.install(python="/new/python", home=root / "home",
                            config_path=config) == 0
    assert json.dumps("/new/python") in path.read_text(encoding="utf-8")
    backups = list(path.parent.glob("sutra.js.bak-*"))
    assert len(backups) == 1
    assert json.dumps("/old/python") in backups[0].read_text(encoding="utf-8")


def test_a_foreign_plugin_is_refused_not_overwritten(paths, capsys):
    _, config = paths
    path = opencode.plugin_path(config)
    path.parent.mkdir(parents=True)
    path.write_text("// my own plugin\n", encoding="utf-8")
    assert opencode.install(python="/opt/python", home=path.parent / "home",
                            config_path=config) == 1
    assert path.read_text(encoding="utf-8") == "// my own plugin\n"
    assert "refusing" in capsys.readouterr().err


def test_uninstall_removes_only_a_generated_plugin(paths):
    root, config = paths
    path = opencode.plugin_path(config)
    assert opencode.install(python="/opt/python", home=root / "home",
                            config_path=config) == 0
    assert opencode.uninstall(config_path=config) == 0
    assert not path.exists()
    assert opencode.uninstall(config_path=config) == 0

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("// not ours\n", encoding="utf-8")
    assert opencode.uninstall(config_path=config) == 1
    assert path.exists()


def test_dry_run_writes_nothing(paths, capsys):
    _, config = paths
    path = opencode.plugin_path(config)
    assert opencode.install(dry_run=True, config_path=config) == 0
    assert not path.exists()
    assert "dry run" in capsys.readouterr().out


def test_dry_run_without_a_config_does_not_claim_an_install(paths, capsys):
    _, config = paths
    config.unlink()
    assert cli.main(["install", "--client", "opencode", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "dry run" in output
    assert "plugin is installed" not in output
    assert not opencode.plugin_path(config).exists()


def test_cli_install_without_a_config_still_installs_the_plugin(paths, capsys):
    root, config = paths
    config.unlink()  # no config file; the plugin does not need one
    assert cli.main(["install", "--client", "opencode"]) == 0
    assert opencode.plugin_path(config).is_file()
    output = capsys.readouterr().out
    assert "automatic plugin" in output
    assert "MCP recovery entry skipped" in output


def test_cli_status_reports_the_plugin_as_automatic(paths, capsys):
    root, config = paths
    assert cli.main(["install", "--client", "opencode"]) == 0
    capsys.readouterr()
    assert cli.main(["status", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    row = next(item for item in rows if item["client"] == "opencode")
    assert row["plugin"] == "installed"
    assert row["automatic"] is True


def test_status_succeeds_with_only_the_automatic_plugin(paths, capsys):
    """A plugin-only install is a working automatic integration, not a failure."""
    root, config = paths
    config.unlink()  # no OpenCode config means no MCP recovery entry
    assert cli.main(["install", "--client", "opencode"]) == 0
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert "plugin=installed" in output
    assert "automatic=yes" in output


def test_cli_reinstall_refreshes_an_old_sutra_mcp_entry_and_keeps_other_servers(
        paths, capsys):
    root, config = paths
    config.write_text(json.dumps({
        "theme": "dark",
        "mcp": {
            "mine": {"type": "local", "command": ["/bin/mine"]},
            "sutra": {
                "type": "local",
                "command": [sys.executable, "-m", "sutra.mcp"],
                "enabled": True,
            },
        },
    }, indent=2) + "\n", encoding="utf-8")
    assert cli.main(["install", "--client", "opencode"]) == 0
    document = json.loads(config.read_text(encoding="utf-8"))
    assert document["mcp"]["sutra"]["environment"] == {
        "SUTRA_RESTORE_UNSCOPED": "1"}
    assert document["mcp"]["mine"] == {"type": "local", "command": ["/bin/mine"]}
    assert opencode.plugin_path(config).is_file()
    capsys.readouterr()
    before = config.read_bytes()
    backup_count = len(list(config.parent.glob("opencode.json.bak-*")))
    assert cli.main(["install", "--client", "opencode"]) == 0
    assert config.read_bytes() == before
    assert len(list(config.parent.glob("opencode.json.bak-*"))) == backup_count
    assert "nothing to do" in capsys.readouterr().out


def test_generated_javascript_parses_as_a_module(paths):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    _, config = paths
    text = opencode.render(python=sys.executable, home=config.parent / "home")
    result = subprocess.run(
        [shutil.which("node"), "--input-type=module", "--check"],
        input=text, text=True, encoding="utf-8", capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_generated_plugin_matches_both_opencode_loader_contracts(paths, tmp_path):
    """The module shape must load in the legacy scanner and the v2 loader."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    plugin = tmp_path / "loader-plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable,
                                      home=tmp_path / "home"), encoding="utf-8")
    script = tmp_path / "loader.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const mod = await import({json.dumps(plugin.as_uri())})
const functions = Object.entries(mod).filter(([, value]) => typeof value === "function")
assert.deepEqual(functions.map(([name]) => name), ["Sutra"],
  "legacy loader treats every function export as a plugin")
assert.equal(mod.decodeStdout, undefined, "helpers must not be exported functions")
const input = {{
  client: {{}}, project: {{}}, worktree: "/tmp", directory: "/tmp",
  experimental_workspace: {{ register() {{}} }},
  serverUrl: new URL("http://127.0.0.1"), $: undefined,
}}
let legacyHooks
for (const [, factory] of functions) {{
  const hooks = await factory(input)
  assert.equal(typeof hooks["tool.execute.after"], "function")
  assert.equal(typeof hooks["experimental.chat.messages.transform"], "function")
  assert.equal(typeof hooks.tool.sutra_restore.execute, "function")
  legacyHooks = hooks
}}
assert.ok(legacyHooks)
const definition = mod.default
assert.ok(definition && definition.id === "sutra")
assert.equal(typeof definition.server, "function")
assert.equal(typeof definition.setup, "function")
const serverHooks = await definition.server(input)
assert.equal(typeof serverHooks["tool.execute.after"], "function")
assert.equal(typeof definition._probe.decodeStdout, "function")
const added = []
const toolHooks = []
const sessionHooks = []
const ctx = {{
  tool: {{
    transform: async (cb) => {{
      cb({{ add: (tool) => added.push(tool) }})
      return {{ dispose() {{}} }}
    }},
    hook: async (name, cb) => {{
      toolHooks.push([name, cb])
      return {{ dispose() {{}} }}
    }},
  }},
  session: {{
    hook: async (name, cb) => {{
      sessionHooks.push([name, cb])
      return {{ dispose() {{}} }}
    }},
  }},
}}
const returned = await definition.setup(ctx)
assert.ok(returned && returned.tool.sutra_restore)
assert.deepEqual(added.map((tool) => tool.name), ["sutra_restore"])
assert.equal(added[0].input.type, "object")
assert.equal(added[0].options.codemode, false,
  "v2 recovery tool must be directly callable, not Code Mode only")
assert.ok(toolHooks.some(([name]) => name === "execute.after"))
assert.ok(sessionHooks.some(([name]) => name === "context"))
console.log("opencode loaders ok")
""", encoding="utf-8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, cwd=str(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode loaders ok" in result.stdout


def test_v2_setup_hooks_handle_the_v2_event_and_message_shapes(paths, tmp_path):
    """V2 execute.after carries array content and context carries AI messages."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    home = tmp_path / "home"
    plugin = tmp_path / "v2-plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable, home=home),
                      encoding="utf-8")
    script = tmp_path / "v2-hooks.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const added = []
const toolHooks = {{}}
const sessionHooks = {{}}
const ctx = {{
  tool: {{
    transform: async (cb) => {{
      cb({{ add: (tool) => added.push(tool) }})
      return {{ dispose() {{}} }}
    }},
    hook: async (name, cb) => {{
      toolHooks[name] = cb
      return {{ dispose() {{}} }}
    }},
  }},
  session: {{
    hook: async (name, cb) => {{
      sessionHooks[name] = cb
      return {{ dispose() {{}} }}
    }},
  }},
}}
await plugin.default.setup(ctx)
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
lines[1500] = "CLUE: opencode-v2-tool-token-4R"
const big = lines.join("\\n")
const event = {{
  tool: "read", sessionID: "sess-v2", status: "completed",
  result: {{ content: [{{ type: "text", text: big }}] }},
}}
await toolHooks["execute.after"](event)
assert.match(event.result.content[0].text, /\\[sutra:/)
assert.ok(!event.result.content[0].text.includes("opencode-v2-tool-token-4R"))
const match = event.result.content[0].text.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(match, "marker must carry an id")
const restored = JSON.parse((await added[0].execute(
  {{ id: match[1], mode: "search", query: "opencode-v2-tool-token-4R", context: 1 }},
  {{ sessionID: "sess-v2" }})).content)
assert.equal(restored.status, "ok")
assert.ok(restored.content.includes("opencode-v2-tool-token-4R"))

const outputEvent = {{
  tool: "shell", sessionID: "sess-v2", status: "completed",
  result: {{ output: big }},
}}
await toolHooks["execute.after"](outputEvent)
assert.match(outputEvent.result.output, /\\[sutra:/)
assert.ok(!outputEvent.result.output.includes("opencode-v2-tool-token-4R"))
const outputMatch = outputEvent.result.output.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(outputMatch, "output marker must carry an id")

const oldText = "alpha result line of a read the model already saw\\n".repeat(600)
const oldContent = "beta result line of a read the model already saw\\n".repeat(600)
const messages = [
  {{ role: "assistant", content: [
    {{ type: "text", text: "reading the file" }},
    {{ type: "tool-result", id: "call_1", name: "read",
       result: {{ type: "text", value: oldText }} }},
  ] }},
  {{ role: "assistant", content: [
    {{ type: "tool-result", id: "call_2", name: "read",
       result: {{ type: "content", value: [{{ type: "text", text: oldContent }}] }} }},
  ] }},
  {{ role: "user", content: [{{ type: "text", text: "continue" }}] }},
]
await sessionHooks.context({{ sessionID: "sess-v2", messages }})
assert.ok(messages.some((m) => m.role === "system"
  && JSON.stringify(m).includes("SUTRA cost policy")))
const assistantMessages = messages.filter((m) => m.role === "assistant")
assert.equal(assistantMessages.length, 2)
assert.match(assistantMessages[0].content[1].result.value, /\\[sutra: request copy/)
assert.match(assistantMessages[1].content[0].result.value[0].text, /\\[sutra: request copy/)
console.log("opencode v2 hooks ok")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_MODE="balanced", SUTRA_PROMPT="1",
               SUTRA_PROMPT_KEEP_LAST="0",
               SUTRA_PROMPT_MIN_MESSAGE_BYTES="512",
               SUTRA_PROMPT_MIN_REQUEST_BYTES="0",
               SUTRA_PROMPT_MIN_SAVING_PERCENT="0",
               SUTRA_PROMPT_PREVIEW="1")
    env.pop("SUTRA_PROJECT_ROOT", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode v2 hooks ok" in result.stdout


def test_plugin_ignores_a_shadowing_sutra_package_in_process_cwd(paths, tmp_path):
    """A home/project ``sutra`` package must not shadow the installed CLI."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    home = tmp_path / "home"
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    plugin = plugin_dir / "shadow-plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable, home=home),
                      encoding="utf-8")
    shadow = tmp_path / "shadow"
    package = shadow / "sutra"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "raise RuntimeError('shadow sutra package must not be imported')\n",
        encoding="utf-8")
    (package / "cli.py").write_text(
        "raise SystemExit('shadow sutra.cli must not run')\n",
        encoding="utf-8")
    script = plugin_dir / "shadow-hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const added = []
const toolHooks = {{}}
const ctx = {{
  tool: {{
    transform: async (cb) => {{
      cb({{ add: (tool) => added.push(tool) }})
      return {{ dispose() {{}} }}
    }},
    hook: async (name, cb) => {{
      toolHooks[name] = cb
      return {{ dispose() {{}} }}
    }},
  }},
  session: {{ hook: async () => ({{ dispose() {{}} }}) }},
}}
await plugin.default.setup(ctx)
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
lines[1500] = "CLUE: opencode-shadow-token-2M"
const event = {{
  tool: "read", sessionID: "sess-shadow", status: "completed",
  result: {{ content: [{{ type: "text", text: lines.join("\\n") }}] }},
}}
await toolHooks["execute.after"](event)
assert.match(event.result.content[0].text, /\\[sutra:/)
assert.ok(!event.result.content[0].text.includes("opencode-shadow-token-2M"))
const match = event.result.content[0].text.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(match, "marker must carry an id")
const restored = JSON.parse((await added[0].execute(
  {{ id: match[1], mode: "search", query: "opencode-shadow-token-2M", context: 1 }},
  {{ sessionID: "sess-shadow" }})).content)
assert.equal(restored.status, "ok")
assert.ok(restored.content.includes("opencode-shadow-token-2M"))
console.log("opencode shadow cwd ok")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_STATS_FILE=str(tmp_path / "stats.jsonl"))
    env.pop("SUTRA_PROJECT_ROOT", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=90, cwd=str(shadow), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode shadow cwd ok" in result.stdout


def test_cli_probe_ignores_a_shadowing_sutra_package_in_cwd(tmp_path, monkeypatch):
    """Render/doctor probes must not import a local ``sutra`` package."""
    shadow = tmp_path / "shadow"
    package = shadow / "sutra"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "raise RuntimeError('shadow sutra package must not be imported')\n",
        encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    monkeypatch.setenv("PYTHONPATH", str(library))
    monkeypatch.setenv("SUTRA_MAX_BYTES", "4096")
    monkeypatch.chdir(shadow)
    limits = opencode._resolve_seam_limits(sys.executable, tmp_path / "home")
    assert limits["max_bytes"] == 4096


def test_plugin_hook_compresses_and_recovers_through_the_real_cli(paths, tmp_path):
    """Node loads the generated plugin; the plugin spawns the real CLI."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    plugin = tmp_path / "sutra-plugin.mjs"
    home = tmp_path / "home"
    assert opencode.install(python=sys.executable, home=home, config_path=config) == 0
    plugin.write_text(opencode.render(python=sys.executable, home=home), encoding="utf-8")

    script = tmp_path / "hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
lines[1500] = "CLUE: opencode-plugin-token-9K"
const output = {{ title: "bash", output: lines.join("\\n"), metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
assert.match(output.output, /\\[sutra:/)
assert.ok(!output.output.includes("opencode-plugin-token-9K"))
assert.equal(output.title, "bash")
assert.deepEqual(output.metadata, {{ exit: 0 }})
const match = output.output.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(match, "marker must carry an id")
const restored = JSON.parse(await hooks.tool.sutra_restore.execute(
  {{ id: match[1], mode: "search", query: "opencode-plugin-token-9K", context: 1 }}))
assert.equal(restored.status, "ok")
assert.ok(restored.content.includes("opencode-plugin-token-9K"))
const missing = JSON.parse(await hooks.tool.sutra_restore.execute({{ id: "su_" + "a".repeat(32) }}))
assert.equal(missing.status, "not_found")
console.log("opencode plugin ok")
""", encoding="utf-8")
    import os
    # The repository root *is* the ``sutra`` package, so a checkout whose
    # directory has another name needs the package exposed under its import
    # name. A real install provides that; the test builds the same shape.
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home))
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode plugin ok" in result.stdout


def test_render_embeds_install_time_limits_for_the_probe_fallback(
        tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    monkeypatch.setenv("SUTRA_MAX_BYTES", "4096")
    text = opencode.render(python=sys.executable, home=tmp_path / "home")
    line = next(line for line in text.splitlines()
                if line.startswith("const EMBEDDED_LIMITS = "))
    limits = json.loads(line.split("=", 1)[1].strip())
    assert limits["mode"] == "aggressive"
    assert limits["max_bytes"] == 4096
    assert limits["store_dir"]


def test_install_copies_the_built_native_binding_when_available(
        paths, tmp_path, monkeypatch):
    root, config = paths
    source = tmp_path / "build" / "sutra_node.node"
    source.parent.mkdir()
    source.write_bytes(b"built-native")
    monkeypatch.setattr(opencode, "_native_binding_source", lambda: source)
    path = opencode.plugin_path(config)

    assert opencode.install(python="/opt/python", home=root / "home",
                            config_path=config) == 0
    copied = path.parent / "sutra_node.node"
    assert copied.read_bytes() == b"built-native"
    assert opencode.install(dry_run=True, python="/opt/python",
                            home=root / "home", config_path=config) == 0
    assert copied.read_bytes() == b"built-native"
    assert opencode.uninstall(config_path=config) == 0
    assert not copied.exists()


def test_plugin_fails_open_through_the_tool_and_request_hooks_when_python_is_missing(
        paths, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    plugin = tmp_path / "broken-plugin.mjs"
    plugin.write_text(opencode.render(python=str(tmp_path / "no-such-python"),
                                      home=tmp_path / "home"), encoding="utf-8")
    script = tmp_path / "fail-open.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const big = "the deployment failed because the database was unreachable. ".repeat(1000)
const output = {{ title: "bash", output: big, metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
assert.equal(output.output, big, "a missing interpreter must leave the result alone")
assert.equal(output.title, "bash")
const state = {{ output: big }}
const messages = {{ messages: [{{ parts: [{{ type: "tool", state }}] }}] }}
await hooks["experimental.chat.messages.transform"]({{ sessionID: "s1" }}, messages)
assert.equal(state.output, big, "a missing interpreter must leave the request alone")
console.log("opencode fail-open ok")
""", encoding="utf-8")
    env = dict(os.environ)
    env.pop("SUTRA_PROJECT_ROOT", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=60, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode fail-open ok" in result.stdout


@pytest.mark.skipif(os.name != "posix", reason="the recording wrapper is a POSIX shell script")
def test_plugin_forwards_session_and_arguments_to_the_cli_fallback(paths, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    home = tmp_path / "home"
    record = tmp_path / "spawned.jsonl"
    recorder = tmp_path / "recorder.py"
    recorder.write_text(
        "import json, os, sys\n"
        "with open(os.environ['SUTRA_RECORD'], 'a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n",
        encoding="utf-8")
    wrapper = tmp_path / "record-python"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} \"$@\"\n",
        encoding="utf-8")
    wrapper.chmod(0o755)
    plugin = tmp_path / "record-plugin.mjs"
    plugin.write_text(opencode.render(python=str(wrapper), home=home),
                      encoding="utf-8")
    script = tmp_path / "record-hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
const output = {{ title: "bash", output: lines.join("\\n"), metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"](
  {{ tool: "read_file", sessionID: "sess-7", args: {{ path: "notes.txt" }} }}, output)
assert.match(output.output, /\\[sutra:/)
const restored = JSON.parse(await hooks.tool.sutra_restore.execute(
  {{ id: "su_" + "a".repeat(32), mode: "full", session_id: "model-supplied" }},
  {{ sessionID: "sess-7" }}))
assert.equal(restored.status, "not_found")
console.log("opencode record hook ok")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_RECORD=str(record))
    env.pop("SUTRA_PROJECT_ROOT", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode record hook ok" in result.stdout
    calls = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    compress = [argv for argv in calls if "compress" in argv]
    assert len(compress) == 1, calls
    argv = compress[0]
    assert argv[argv.index("--tool") + 1] == "read_file"
    assert argv[argv.index("--session-id") + 1] == "sess-7"
    assert json.loads(argv[argv.index("--arguments") + 1]) == {"path": "notes.txt"}
    restore = [argv for argv in calls if "restore" in argv]
    assert len(restore) == 1, calls
    argv = restore[0]
    assert argv[argv.index("--session-id") + 1] == "sess-7"
    assert "model-supplied" not in argv


@pytest.mark.parametrize("source", ["default", "env", "file"])
def test_plugin_honors_live_mode_after_render_without_reinstall(
        paths, tmp_path, source):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    home = tmp_path / "home"
    plugin = tmp_path / "mode-plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable, home=home),
                      encoding="utf-8")
    missing_mode = tmp_path / "missing-mode"
    mode_file = tmp_path / "mode"
    if source == "default":
        mode_file = missing_mode
    elif source == "env":
        mode_file.write_text("balanced\n", encoding="utf-8")
    else:
        mode_file.write_text("off\n", encoding="utf-8")
    prose = (
        "Note that this is due to the fact that it is cold. "
        "In order to make the change, you must first run the build. "
        "The build is slow and it takes a long time. "
    ) * 700
    script = tmp_path / "mode-hook.mjs"
    script.write_text(f"""
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const text = {json.dumps(prose)}
const output = {{ title: "bash", output: text, metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
process.stdout.write(JSON.stringify({{ output: output.output }}))
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_MODE_FILE=str(mode_file))
    env.pop("SUTRA_MODE", None)
    env.pop("SUTRA_PROJECT_ROOT", None)
    if source == "env":
        env["SUTRA_MODE"] = "off"
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    output = json.loads(result.stdout.strip().splitlines()[-1])["output"]
    if source == "default":
        assert output != prose
        assert "[sutra:" in output
    else:
        assert output == prose
        assert "[sutra:" not in output
        assert not list((home / "cache" / "sutra-store").glob("su_*"))

    cli_result = subprocess.run(
        [sys.executable, "-m", "sutra.cli", "compress", "--tool", "bash"],
        input=prose.encode("utf-8"), capture_output=True, timeout=60, env=env)
    assert cli_result.returncode == 0, cli_result.stderr
    expected = json.loads(cli_result.stdout)["output"]

    def normalize(value):
        return re.sub(r"su_[0-9a-f]{32}", "su_<id>", value)

    assert normalize(output) == normalize(expected), (
        f"{source}: plugin output diverged from the live CLI configuration")


def test_plugin_picks_up_a_mode_file_switch_without_restart(paths, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config = paths
    home = tmp_path / "home"
    mode_file = tmp_path / "mode"
    mode_file.write_text("balanced\n", encoding="utf-8")
    plugin = tmp_path / "switch-plugin.mjs"
    plugin.write_text(opencode.render(python=sys.executable, home=home),
                      encoding="utf-8")
    prose = (
        "Note that this is due to the fact that it is cold. "
        "In order to make the change, you must first run the build. "
        "The build is slow and it takes a long time. "
    ) * 700
    script = tmp_path / "switch-hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import fs from "node:fs"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const prose = {json.dumps(prose)}
const modeFile = {json.dumps(str(mode_file))}
const run = async () => {{
  const output = {{ title: "bash", output: prose, metadata: {{ exit: 0 }} }}
  await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
  return output.output
}}
const first = await run()
assert.notEqual(first, prose)
assert.match(first, /\\[sutra:/)
fs.writeFileSync(modeFile, "off\\n")
const second = await run()
assert.equal(second, prose)
assert.ok(!second.includes("[sutra:"))
fs.writeFileSync(modeFile, "balanced\\n")
const third = await run()
assert.notEqual(third, prose)
assert.match(third, /\\[sutra:/)
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_MODE_FILE=str(mode_file))
    env.pop("SUTRA_MODE", None)
    env.pop("SUTRA_PROJECT_ROOT", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr


def test_plugin_hook_allows_a_slow_but_successful_compression(paths, tmp_path):
    """Regression: a 2.5 s hook bound killed the CLI on a large result and
    silently failed open, leaving the payload uncompressed."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    if os.name != "posix":
        pytest.skip("the slow wrapper is a POSIX shell script")
    _, config = paths
    home = tmp_path / "home"
    wrapper = tmp_path / "slow-python"
    wrapper.write_text(
        "#!/bin/sh\nsleep 3\nexec " + shlex.quote(sys.executable) + ' "$@"\n',
        encoding="utf-8")
    wrapper.chmod(0o755)
    plugin = tmp_path / "slow-plugin.mjs"
    plugin.write_text(opencode.render(python=str(wrapper), home=home), encoding="utf-8")

    script = tmp_path / "slow-hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
lines[1500] = "CLUE: opencode-slow-token-7Q"
const output = {{ title: "bash", output: lines.join("\\n"), metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
assert.match(output.output, /\\[sutra:/)
assert.ok(!output.output.includes("opencode-slow-token-7Q"))
console.log("opencode slow hook ok")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home))
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=30, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode slow hook ok" in result.stdout


def test_plugin_spoken_text_is_opt_in_and_default_shape_is_result_only(
        paths, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    if os.name != "posix":
        pytest.skip("the fake interpreter wrapper is a POSIX shell script")
    _, config = paths
    home = tmp_path / "home"
    record = tmp_path / "record.jsonl"
    recorder = tmp_path / "record.py"
    recorder.write_text(
        "import json, os, sys\n"
        "raw = sys.stdin.read()\n"
        "payload = json.loads(raw) if raw.strip() else {}\n"
        "with open(os.environ['SUTRA_RECORD'], 'a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps({'argv': sys.argv[1:], 'payload': payload}) + '\\n')\n"
        "out = {'texts': payload.get('texts', []), 'changed': 0}\n"
        "if 'spoken_texts' in payload:\n"
        "    out['spoken_texts'] = ['spoken-short' if isinstance(x, str) else x for x in payload['spoken_texts']]\n"
        "    out['changed'] = len(payload['spoken_texts'])\n"
        "print(json.dumps(out))\n",
        encoding="utf-8")
    wrapper = tmp_path / "fake-python"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} \"$@\"\n",
        encoding="utf-8")
    wrapper.chmod(0o755)
    plugin = tmp_path / "spoken-plugin.mjs"
    plugin.write_text(opencode.render(python=str(wrapper), home=home),
                      encoding="utf-8")
    script = tmp_path / "spoken.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ readFileSync }} from "node:fs"
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const assistantText = "Note that old assistant text can shrink in order to confirm behavior."
const bigTool = "T".repeat(200)
const makeMessages = () => [
  {{ info: {{ role: "assistant" }}, parts: [{{ type: "text", text: assistantText }}] }},
  {{ info: {{ role: "assistant" }}, parts: [{{ type: "tool", state: {{ output: bigTool }} }}] }},
]
const recordPath = process.env.SUTRA_RECORD
const readRecords = () => {{
  try {{
    return readFileSync(recordPath, "utf8").trim().split("\\n")
      .filter(Boolean).map((line) => JSON.parse(line))
  }} catch {{ return [] }}
}}
delete process.env.SUTRA_OPENCODE_SPOKEN_TEXT
const shortenRecords = () => readRecords().filter((record) =>
  record.argv.includes("shorten-results"))
const defaultMessages = makeMessages()
await hooks["experimental.chat.messages.transform"](
  {{ sessionID: "s1" }}, {{ messages: defaultMessages }})
const defaultRecords = shortenRecords()
assert.equal(defaultRecords.length, 1)
const defaultPayload = defaultRecords[0].payload
assert.ok(!("spoken_texts" in defaultPayload))
assert.ok(defaultPayload.messages.every((message) =>
  message.items.filter((item) => item.type === "text")
    .every((item) => !("index" in item))))
assert.equal(defaultMessages[0].parts[0].text, assistantText)
process.env.SUTRA_OPENCODE_SPOKEN_TEXT = "1"
const enabledMessages = makeMessages()
await hooks["experimental.chat.messages.transform"](
  {{ sessionID: "s1" }}, {{ messages: enabledMessages }})
const enabledRecords = shortenRecords()
assert.equal(enabledRecords.length, 2)
const enabledPayload = enabledRecords[1].payload
assert.deepEqual(enabledPayload.spoken_texts, [assistantText])
assert.equal(enabledMessages[0].parts[0].text, "spoken-short")
assert.equal(enabledMessages[1].parts[0].state.output, bigTool)
console.log("opencode spoken opt-in ok")
""", encoding="utf-8")
    env = dict(os.environ, SUTRA_RECORD=str(record))
    env.pop("SUTRA_OPENCODE_SPOKEN_TEXT", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            encoding="utf-8", timeout=60, cwd=str(tmp_path),
                            env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "opencode spoken opt-in ok" in result.stdout


def test_openchamber_install_preserves_config_and_shares_the_opencode_adapter(
        paths, capsys):
    root, config = paths
    config.write_text(
        '{\n'
        '  // keep this comment\n'
        '  "theme": "dark",\n'
        '  "plugins": ["opencode-mem@3.1.1"]\n'
        '}\n', encoding="utf-8")

    assert cli.main(["install", "--client", "openchamber"]) == 0
    plugin = opencode.plugin_path(config)
    assert plugin.is_file()
    assert opencode.MARKER in plugin.read_text(encoding="utf-8")
    assert installer.opencode_configured(config)
    installed = config.read_text(encoding="utf-8")
    assert "// keep this comment" in installed
    assert '"opencode-mem@3.1.1"' in installed
    assert '"sutra"' in installed
    capsys.readouterr()
    before = config.read_bytes()
    assert cli.main(["install", "--client", "openchamber"]) == 0
    assert config.read_bytes() == before
    assert "nothing to do" in capsys.readouterr().out

    evidence = root / "openchamber" / "preferences.json"
    evidence.parent.mkdir()
    evidence.write_text("{}\n", encoding="utf-8")
    assert opencode.openchamber_evidence() == str(evidence)
    assert "openchamber" in installer.detect_clients()
    rows = discovery.detect(["openchamber"])
    assert rows[0]["installed"] is True
    assert rows[0]["tier"] == "automatic"

    assert cli.main(["uninstall", "--client", "openchamber"]) == 0
    assert not plugin.exists()
    assert not installer.opencode_configured(config)
    after = config.read_text(encoding="utf-8")
    assert "// keep this comment" in after
    assert '"opencode-mem@3.1.1"' in after
    assert "sutra" not in after


def test_cli_explicit_missing_config_fails_before_writing_the_plugin(
        tmp_path, capsys):
    config = tmp_path / "cfg" / "opencode.json"
    code = cli.main(["install", "--client", "opencode", "--config", str(config)])
    assert code == 1
    captured = capsys.readouterr()
    assert "does not exist" in captured.err
    assert "installed the OpenCode plugin" not in captured.out
    assert not config.parent.exists()


def test_cli_malformed_config_fails_before_writing_the_plugin(
        tmp_path, monkeypatch, capsys):
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    original = '{"mcp": {\n'
    config.write_text(original, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    code = cli.main(["install", "--client", "opencode"])

    assert code == 1
    assert config.read_text(encoding="utf-8") == original
    plugin = tmp_path / "opencode" / "plugins" / "sutra.js"
    assert not plugin.exists()
    captured = capsys.readouterr()
    assert "installed the OpenCode plugin" not in captured.out
    assert "JSONC" in captured.err
    assert "permissions" not in captured.err
    assert "read-only" not in captured.err


def test_config_write_failure_rolls_back_a_fresh_opencode_plugin(
        tmp_path, monkeypatch, capsys):
    import sutra_plugin.installer as installer_module
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(installer_module, "_write",
                        lambda *args, **kwargs: (_ for _ in ()).throw(
                            PermissionError("denied")))

    assert cli.main(["install", "--client", "opencode"]) == 1
    assert config.read_text(encoding="utf-8") == '{"theme": "dark"}\n'
    plugin = tmp_path / "opencode" / "plugins" / "sutra.js"
    assert not plugin.exists()


@pytest.mark.skipif(os.name != "posix", reason="the recording wrapper is a POSIX shell script")
def test_generated_plugin_passes_host_env_for_opencode_openchamber_and_override(
        tmp_path):
    """The spawn env attributes OpenCode vs OpenChamber, and SUTRA_HOST wins."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    home = tmp_path / "home"
    record = tmp_path / "hosts.jsonl"
    recorder = tmp_path / "recorder.py"
    recorder.write_text(
        "import json, os, sys\n"
        "with open(os.environ['SUTRA_HOST_RECORD'], 'a', encoding='utf-8') as handle:\n"
        "    handle.write(json.dumps({"
        "'host': os.environ.get('SUTRA_HOST'), 'argv': sys.argv[1:]}) + '\\n')\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n",
        encoding="utf-8")
    wrapper = tmp_path / "record-python"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} \"$@\"\n",
        encoding="utf-8")
    wrapper.chmod(0o755)
    plugin = tmp_path / "host-plugin.mjs"
    plugin.write_text(opencode.render(python=str(wrapper), home=home),
                      encoding="utf-8")
    prose = (
        "Note that this is due to the fact that it is cold. "
        "In order to make the change, you must first run the build. "
        "The build is slow and it takes a long time. "
    ) * 700
    script = tmp_path / "host-hook.mjs"
    script.write_text(f"""
const plugin = await import({json.dumps(plugin.as_uri())})
const hooks = await plugin.Sutra({{}})
const output = {{ title: "bash", output: {json.dumps(prose)}, metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
if (!output.output.includes("[sutra:")) process.exit(2)
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    base = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
                SUTRA_HOST_RECORD=str(record))
    for key in list(base):
        if key.startswith("OPENCHAMBER_") or key in ("SUTRA_HOST", "SUTRA_PROJECT_ROOT"):
            base.pop(key)
    cases = [
        ({}, "opencode"),
        ({"OPENCHAMBER_HOST": "desktop"}, "openchamber"),
        ({"OPENCHAMBER_HOST": "desktop", "SUTRA_HOST": "custom-host"}, "custom-host"),
    ]
    for extra, expected in cases:
        env = dict(base, **extra)
        result = subprocess.run([node, str(script)], capture_output=True,
                                text=True, encoding="utf-8", timeout=90,
                                cwd=str(tmp_path), env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        rows = [json.loads(line) for line in
                record.read_text(encoding="utf-8").splitlines()]
        compress = [row for row in rows if "compress" in row["argv"]]
        assert compress and compress[-1]["host"] == expected, (extra, rows)
        record.write_text("", encoding="utf-8")
