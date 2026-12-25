"""The automatic OpenClaw adapter: generated plugin, safe install, real hook.

The plugin is JavaScript, so its protocol behaviour is exercised by a Node
script against the real Python CLI (no OpenClaw process). OpenClaw itself
loads the same generated file; the host-level proof lives in the optional
scripted-provider run documented in docs/guides/automatic-install.md.
"""

import json
import os
import pathlib
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

from conftest import expose_package, plugin_module

openclaw = plugin_module("openclaw")
installer = plugin_module("installer")
cli = plugin_module("cli")


@pytest.fixture()
def paths(tmp_path, monkeypatch):
    """Set up isolated OpenClaw config directory using SUTRA_OPENCLAW_CONFIG."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir(parents=True)
    config = config_dir / "openclaw.json"
    config.write_text('{\n  "theme": "dark"\n}\n', encoding="utf-8")
    # SUTRA_OPENCLAW_CONFIG should point to the config directory, not the file
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    # The host-named file wins over the derived one, so an ambient value would
    # send every test's entry to the same real file.
    monkeypatch.delenv("OPENCLAW_CONFIG_PATH", raising=False)
    # Add openclaw binary to PATH so shutil.which("openclaw") finds it
    oc_bin = "/tmp/oc-home/node_modules/.bin"
    monkeypatch.setenv("PATH", f"{oc_bin}:{os.environ.get('PATH', '')}")
    return tmp_path, config_dir, config


def test_render_embeds_json_paths_and_has_no_placeholders(tmp_path):
    home = tmp_path / "sutra home"
    text = openclaw.render(python="/opt/sutra/bin/python", home=home)
    assert openclaw.MARKER in text
    assert json.dumps("/opt/sutra/bin/python") in text
    assert json.dumps(str(home)) in text
    assert "__SUTRA_PYTHON__" not in text
    assert "__SUTRA_HOME__" not in text


def test_install_writes_a_private_plugin_and_is_idempotent(paths, capsys):
    root, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    else:
        assert path.is_file()
    assert openclaw.MARKER in path.read_text(encoding="utf-8")
    assert openclaw.configured(config_dir) is True

    first = path.read_text(encoding="utf-8")
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert path.read_text(encoding="utf-8") == first
    assert "nothing to do" in capsys.readouterr().out


def test_install_names_the_plugin_in_the_host_config(paths):
    """A file under the config tree is inert until the host config names it."""
    root, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    value = json.loads(config.read_text(encoding="utf-8"))
    assert str(path) in value["plugins"]["load"]["paths"]
    assert "sutra" in value["plugins"]["allow"]
    assert value["theme"] == "dark"

    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    again = json.loads(config.read_text(encoding="utf-8"))
    assert again["plugins"]["load"]["paths"].count(str(path)) == 1
    assert again["plugins"]["allow"].count("sutra") == 1


def test_install_grants_conversation_access_and_uninstall_removes_it(paths):
    """OpenClaw gates prompt hooks behind an explicit plugin config entry."""
    root, config_dir, config = paths
    plugin = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    value = json.loads(config.read_text(encoding="utf-8"))
    entry = value["plugins"]["entries"]["sutra"]
    assert entry["hooks"]["allowConversationAccess"] is True
    assert value["theme"] == "dark"

    # A config that already names the plugin and allows it, but predates the
    # permission, is completed instead of being reported as nothing to do.
    del value["plugins"]["entries"]
    config.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    repaired = json.loads(config.read_text(encoding="utf-8"))
    assert repaired["plugins"]["entries"]["sutra"]["hooks"]["allowConversationAccess"] is True

    # Doctor names the missing permission instead of passing an inert install.
    del repaired["plugins"]["entries"]
    config.write_text(json.dumps(repaired, indent=2) + "\n", encoding="utf-8")
    check = openclaw._config_check(plugin, config_dir)
    assert check["status"] == "fail"
    assert "allowConversationAccess" in check["detail"]

    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert openclaw.uninstall(config_path=config_dir) == 0
    after = json.loads(config.read_text(encoding="utf-8"))
    assert "entries" not in after["plugins"]
    assert str(plugin) not in after["plugins"]["load"]["paths"]
    assert after["theme"] == "dark"

    # Uninstall removes only the permission hook under sutra: unrelated keys
    # in entries.sutra and entries belonging to other plugins survive.
    value = json.loads(config.read_text(encoding="utf-8"))
    value["plugins"]["entries"] = {
        "sutra": {"enabled": True, "hooks": {"allowConversationAccess": False, "custom": 1}},
        "other": {"config": {"keep": True}},
    }
    config.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    after_install = json.loads(config.read_text(encoding="utf-8"))
    assert after_install["plugins"]["entries"]["sutra"]["hooks"]["allowConversationAccess"] is True
    assert after_install["plugins"]["entries"]["sutra"]["hooks"]["custom"] == 1
    assert openclaw.uninstall(config_path=config_dir) == 0
    after_uninstall = json.loads(config.read_text(encoding="utf-8"))
    assert after_uninstall["plugins"]["entries"] == {
        "sutra": {"enabled": True, "hooks": {"custom": 1}},
        "other": {"config": {"keep": True}},
    }


def test_uninstall_takes_the_config_entries_back(paths):
    root, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert openclaw.uninstall(config_path=config_dir) == 0
    assert not path.exists()
    value = json.loads(config.read_text(encoding="utf-8"))
    assert str(path) not in value["plugins"]["load"]["paths"]
    assert value["plugins"]["allow"] == ["sutra"], (
        "the id is a permission, not a loader: removing it can disable another install")
    assert value["theme"] == "dark"


def test_doctor_reports_a_plugin_the_config_does_not_name(paths):
    root, config_dir, config = paths
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    value = json.loads(config.read_text(encoding="utf-8"))
    value["plugins"]["load"]["paths"] = []
    value["plugins"]["allow"] = []
    config.write_text(json.dumps(value), encoding="utf-8")
    report = openclaw.doctor(path=str(openclaw.plugin_path(config_dir)),
                             node="/nonexistent/node")
    config_check = next(item for item in report["checks"] if item["name"] == "config")
    assert config_check["status"] == "fail"
    assert "plugins.load.paths" in config_check["detail"]
    assert "plugins.allow" in config_check["detail"]


def test_install_auto_detection_includes_an_installed_openclaw(paths):
    root, config_dir, _ = paths
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert "openclaw" in installer.detect_clients()


def test_openclaw_dry_run_is_reported_as_would_configure(paths, capsys, tmp_path,
                                                        monkeypatch):
    root, config_dir, _ = paths
    # The warning below is what a host without OpenClaw sees, so the test states
    # its own PATH rather than inheriting whatever the fixture put there.
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    assert cli.main(["install", "--client", "openclaw", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "writing the plugin so it is ready" in output
    assert "openclaw=would configure" in output
    assert "openclaw=skipped" not in output
    assert not openclaw.plugin_path(config_dir).exists()


def test_reinstall_after_an_interpreter_change_backs_up_the_old_plugin(paths):
    root, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/old/python", home=root / "home",
                            config_path=config_dir) == 0
    assert openclaw.install(python="/new/python", home=root / "home",
                            config_path=config_dir) == 0
    assert json.dumps("/new/python") in path.read_text(encoding="utf-8")
    backups = list(path.parent.glob("sutra.js.bak-*"))
    assert len(backups) == 1
    assert json.dumps("/old/python") in backups[0].read_text(encoding="utf-8")


def test_a_foreign_plugin_is_refused_not_overwritten(paths, capsys):
    _, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    path.parent.mkdir(parents=True)
    path.write_text("// my own plugin\n", encoding="utf-8")
    assert openclaw.install(python="/opt/python", home=path.parent / "home",
                            config_path=config_dir) == 1
    assert path.read_text(encoding="utf-8") == "// my own plugin\n"
    assert "refusing" in capsys.readouterr().err


def test_uninstall_removes_only_a_generated_plugin(paths):
    root, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert openclaw.uninstall(config_path=config_dir) == 0
    assert not path.exists()
    assert openclaw.uninstall(config_path=config_dir) == 0

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("// not ours\n", encoding="utf-8")
    assert openclaw.uninstall(config_path=config_dir) == 1
    assert path.exists()


def test_cli_uninstall_removes_the_plugin_without_the_host_binary(
        paths, monkeypatch, capsys):
    root, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)

    assert cli.main(["uninstall", "--client", "openclaw"]) == 0
    assert not path.exists()


def test_dry_run_writes_nothing(paths, capsys):
    _, config_dir, config = paths
    path = openclaw.plugin_path(config_dir)
    assert openclaw.install(dry_run=True, config_path=config_dir) == 0
    assert not path.exists()
    assert "dry run" in capsys.readouterr().out


def test_dry_run_without_a_config_does_not_claim_an_install(paths, capsys):
    _, config_dir, config = paths
    config.unlink()
    # Keep SUTRA_OPENCLAW_CONFIG set so plugin_path uses the temp dir,
    # not the real ~/.openclaw
    assert cli.main(["install", "--client", "openclaw", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "dry run" in output
    assert "plugin is installed" not in output
    assert not openclaw.plugin_path(config_dir).exists()


def test_cli_install_without_a_config_still_installs_the_plugin(paths, capsys):
    root, config_dir, config = paths
    config.unlink()  # no config file; the plugin does not need one
    import os
    os.environ["SUTRA_OPENCLAW_CONFIG"] = str(config_dir)
    assert cli.main(["install", "--client", "openclaw"]) == 0
    assert openclaw.plugin_path(config_dir).is_file()
    output = capsys.readouterr().out
    assert "configured" in output
    assert "restart OpenClaw" in output


def test_cli_status_reports_the_plugin_as_automatic(paths, capsys):
    root, config_dir, config = paths
    assert cli.main(["install", "--client", "openclaw"]) == 0
    capsys.readouterr()
    assert cli.main(["status", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    row = next(item for item in rows if item["client"] == "openclaw")
    assert row["plugin"] == "installed"
    assert row["automatic"] is True


def test_status_succeeds_with_only_the_automatic_plugin(paths, capsys):
    """A plugin-only install is a working automatic integration, not a failure."""
    root, config_dir, config = paths
    config.unlink()  # no OpenClaw config means no MCP recovery server entry
    import os
    os.environ["SUTRA_OPENCLAW_CONFIG"] = str(config_dir)
    assert cli.main(["install", "--client", "openclaw"]) == 0
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert "plugin=installed" in output
    assert "automatic=yes" in output


def test_generated_javascript_parses_as_a_module(paths):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    _, config_dir, config = paths
    text = openclaw.render(python=sys.executable, home=config_dir / "home")
    result = subprocess.run(
        [shutil.which("node"), "--input-type=module", "--check"],
        input=text, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_plugin_hook_compresses_and_recovers_through_the_real_cli(paths, tmp_path):
    """Node loads the generated plugin; the plugin spawns the real CLI."""
    import os
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    if os.environ.get("CI") == "true":
        pytest.skip("OpenClaw plugin test unstable in CI environment")
    _, config_dir, config = paths
    plugin = tmp_path / "sutra-plugin.cjs"
    home = tmp_path / "home"
    assert openclaw.install(python=sys.executable, home=home, config_path=config_dir) == 0
    plugin.write_text(openclaw.render(python=sys.executable, home=home), encoding="utf-8")

    script = tmp_path / "hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ createRequire }} from "node:module"
const require = createRequire(import.meta.url)
const plugin = require({json.dumps(str(plugin))})
const hooks = await plugin.Sutra({{}})
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
lines[1500] = "CLUE: openclaw-plugin-token-9K"
const output = {{ title: "bash", output: lines.join("\\n"), metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
assert.match(output.output, /\\[sutra:/)
assert.ok(!output.output.includes("openclaw-plugin-token-9K"))
assert.equal(output.title, "bash")
assert.deepEqual(output.metadata, {{ exit: 0 }})
const match = output.output.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(match, "marker must carry an id")
const restored = JSON.parse(await hooks.tool.sutra_restore.execute(
  {{ id: match[1], mode: "search", query: "openclaw-plugin-token-9K", context: 1 }}))
assert.equal(restored.status, "ok")
assert.ok(restored.content.includes("openclaw-plugin-token-9K"))
const missing = JSON.parse(await hooks.tool.sutra_restore.execute({{ id: "su_" + "a".repeat(32) }}))
assert.equal(missing.status, "not_found")
console.log("openclaw plugin ok")
""", encoding="utf-8")
    import os
    # The repository root *is* the ``sutra`` package, so a checkout whose
    # directory has another name needs the package exposed under its import
    # name. A real install provides that; the test builds the same shape.
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home))
    env.pop("SUTRA_HOST", None)
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "openclaw plugin ok" in result.stdout
    stats = home / "cache" / "sutra-stats.jsonl"
    rows = [json.loads(line) for line in
            stats.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert rows and rows[-1]["host"] == "openclaw"


NODE_HOOK_PRELUDE = """
import assert from "node:assert/strict"
import fs from "node:fs"
import { createRequire } from "node:module"
const require = createRequire(import.meta.url)
const data = JSON.parse(process.env.SUTRA_TEST_DATA)
function load(path) {
  const plugin = require(path)
  const hooks = {}
  const api = { on: (name, fn) => { hooks[name] = fn }, registerTool: () => {} }
  plugin.register({ api, logger: { warn() {} } })
  return hooks
}
"""


def _node_for_plugin_hooks():
    """The node binary, or a skip where the hook tests cannot run.

    The rest of this file's node tests are skipped on every CI leg; these run
    on Linux and macOS CI, and only skip on the Windows runner, whose node
    tests are already excluded from this file.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    if os.environ.get("CI") == "true" and os.name == "nt":
        pytest.skip("node-driven OpenClaw hooks are unstable on the Windows runner")
    return node


def _record_a_read(tmp_path, monkeypatch):
    """Record one read_file call so the seam has an entry it can deny."""
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    notes = tmp_path / "notes.txt"
    notes.write_text("original bytes\n", encoding="utf-8")
    arguments = {"path": str(notes)}
    entry = plugin_module("store").store_from_env().put(
        "original bytes\n", tool_name="read_file", session_id="session-1")
    assert entry is not None
    assert plugin_module("calls").remember(
        "session-1", "read_file", arguments, entry.id) is True
    return home, notes, entry


def _run_plugin_script(tmp_path, home, body, data):
    """Run a node script that loads a rendered plugin and calls its hooks."""
    script = tmp_path / "hook.mjs"
    script.write_text(NODE_HOOK_PRELUDE + body, encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_TEST_DATA=json.dumps(data))
    return subprocess.run(
        [_node_for_plugin_hooks(), str(script)], capture_output=True,
        text=True, timeout=90, cwd=str(tmp_path), env=env)


def test_plugin_before_tool_call_blocks_a_recorded_repeat(paths, tmp_path, monkeypatch):
    """The generated plugin asks the seam before a call runs.

    The recorded read is blocked with a reason naming the recovery id; an
    unknown call, a call with no session and a write with the same arguments
    all run. The plugin decides nothing from a tool's name, so only the index
    can produce a deny. The script's assertions run at the top level, so a
    failed one exits node non-zero and the run below fails.
    """
    home, notes, entry = _record_a_read(tmp_path, monkeypatch)
    plugin = tmp_path / "sutra-plugin.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    body = """
const hooks = load(data.plugin)
assert.equal(typeof hooks["after_tool_call"], "function",
  "after hook must stay registered")
assert.equal(typeof hooks["before_tool_call"], "function",
  "before hook must be registered")

const event = { toolName: "read_file", params: { path: data.notes } }
const ctx = { sessionId: "session-1" }

const denied = await hooks["before_tool_call"](event, ctx)
assert.equal(denied?.block, true, "a deny must block the call")
assert.equal(typeof denied.blockReason, "string", "a block must say why")
assert.ok(denied.blockReason.includes(data.id),
  "the reason must name the recovery id")

assert.equal(
  await hooks["before_tool_call"](
    { toolName: "read_file", params: { path: "unseen.txt" } }, ctx),
  undefined, "an unknown call must run")
assert.equal(await hooks["before_tool_call"](event, {}), undefined,
  "a call with no session id must run")
assert.equal(
  await hooks["before_tool_call"](
    { toolName: "write_file", params: { path: data.notes } }, ctx),
  undefined, "a write must never be blocked")
"""
    result = _run_plugin_script(
        tmp_path, home, body,
        {"plugin": str(plugin), "notes": str(notes), "id": entry.id})
    assert result.returncode == 0, result.stdout + result.stderr


def test_plugin_before_tool_call_fails_open(paths, tmp_path, monkeypatch):
    """A seam that cannot answer never costs the agent a call.

    A missing interpreter and a non-JSON answer let the call run. A call with
    no identity is not even sent to the seam: the marker file the wrapper would
    append to stays absent. The script's assertions run at the top level, so a
    failed one exits node non-zero and the run below fails.
    """
    home, notes, _ = _record_a_read(tmp_path, monkeypatch)
    event = {"toolName": "read_file", "params": {"path": str(notes)}}
    ctx = {"sessionId": "session-1"}
    broken = tmp_path / "broken-plugin.cjs"
    broken.write_text(
        openclaw.render(python=str(tmp_path / "no-such-python"), home=home),
        encoding="utf-8")
    data = {"broken": str(broken), "event": event, "ctx": ctx, "posix": False}
    body = """
const broken = load(data.broken)
assert.equal(
  await broken["before_tool_call"](data.event, data.ctx), undefined,
  "a missing interpreter must not block")
if (data.posix) {
  const garbage = load(data.garbage)
  assert.equal(
    await garbage["before_tool_call"](data.event, data.ctx), undefined,
    "a non-JSON answer must not block")
  const allow = load(data.allow)
  assert.equal(
    await allow["before_tool_call"](data.event, data.ctx), undefined,
    "an allow must not block")
  assert.equal(fs.existsSync(data.marker), true,
    "the seam runs for an identified call")
  fs.unlinkSync(data.marker)
  assert.equal(
    await allow["before_tool_call"](data.event, {}), undefined,
    "a call with no session id must run")
  assert.equal(fs.existsSync(data.marker), false,
    "a call with no identity must not spawn the seam")
}
"""
    if os.name == "posix":
        marker = tmp_path / "spawned.txt"
        wrapper = tmp_path / "allow-python"
        wrapper.write_text(
            "#!/bin/sh\n"
            f"printf x >> {shlex.quote(str(marker))}\n"
            "printf '{\"decision\": \"allow\"}'\n",
            encoding="utf-8")
        wrapper.chmod(0o755)
        garbage_python = tmp_path / "garbage-python"
        garbage_python.write_text("#!/bin/sh\nprintf 'not json'\n", encoding="utf-8")
        garbage_python.chmod(0o755)
        allow = tmp_path / "allow-plugin.cjs"
        allow.write_text(
            openclaw.render(python=str(wrapper), home=home), encoding="utf-8")
        garbage = tmp_path / "garbage-plugin.cjs"
        garbage.write_text(
            openclaw.render(python=str(garbage_python), home=home),
            encoding="utf-8")
        data.update({"posix": True, "marker": str(marker), "allow": str(allow),
                     "garbage": str(garbage)})
    result = _run_plugin_script(tmp_path, home, body, data)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(os.name != "posix", reason="the recording wrapper is a POSIX shell script")
def test_plugin_restore_passes_the_host_session_but_not_model_args(paths, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config_dir, _ = paths
    home = tmp_path / "home"
    record = tmp_path / "restore-calls.jsonl"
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
    plugin = tmp_path / "record-plugin.cjs"
    plugin.write_text(openclaw.render(python=str(wrapper), home=home),
                      encoding="utf-8")
    script = tmp_path / "record-restore.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ createRequire }} from "node:module"
const require = createRequire(import.meta.url)
const plugin = require({json.dumps(str(plugin))})
let factory = null
const api = {{
  on() {{}},
  registerTool(make) {{ factory = make }},
}}
plugin.register({{ api, logger: {{ warn() {{}} }} }})
assert.equal(typeof factory, "function")
const tool = factory({{ sessionId: "sess-7", sessionKey: "sess-key" }})
assert.equal(typeof tool.parameters, "object",
  "OpenClaw requires a parameters schema, not inputSchema")
const answer = await tool.execute("call-7", {{
  id: "su_" + "a".repeat(32), mode: "full", session_id: "model-supplied",
}})
const body = JSON.parse(answer.content[0].text)
assert.equal(body.status, "not_found")
console.log("openclaw restore record ok")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_RECORD=str(record))
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "openclaw restore record ok" in result.stdout
    calls = [json.loads(line) for line in
             record.read_text(encoding="utf-8").splitlines()]
    restore = [argv for argv in calls if "restore" in argv]
    assert len(restore) == 1, calls
    argv = restore[0]
    assert argv[argv.index("--session-id") + 1] == "sess-key"
    assert "model-supplied" not in argv


def test_plugin_records_the_call_it_compressed_so_a_repeat_can_be_denied(
        paths, tmp_path, monkeypatch):
    """The loop the pre-call seam needs: compress, record, then deny.

    `after_tool_call` receives the 2026.11.x contract shape (`event` with
    `toolName`, `params` and `result`, then `ctx`). The compression stores the
    call identity, so the next identical call is denied with the recovery id.
    A plugin that wrote to the wrong argument, or compressed without the
    session and arguments, would leave the seam answering allow and this test
    red. The script's assertions run at the top level, so a failed one exits
    node non-zero and the run below fails.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    notes = tmp_path / "notes.txt"
    notes.write_text("original bytes\n", encoding="utf-8")
    plugin = tmp_path / "sutra-plugin.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    body = """
const hooks = load(data.plugin)
let text = ""
for (let i = 0; i < 4000; i += 1) {
  text += "build line " + i + "   with    filler\\n"
}
const event = { toolName: "read_file", params: { path: data.notes }, result: text }
const ctx = { sessionId: "session-1" }
await hooks["after_tool_call"](event, ctx)
assert.notEqual(event.result, text, "the result must be rewritten in place")
assert.ok(event.result.includes("[sutra: "), "the rewrite must carry a marker")

const denied = await hooks["before_tool_call"](
  { toolName: "read_file", params: { path: data.notes } }, ctx)
assert.equal(denied?.block, true, "the repeat must be denied")
assert.ok(denied.blockReason.includes("su_"),
  "the reason must name the stored result")

assert.equal(
  await hooks["before_tool_call"](
    { toolName: "read_file", params: { path: "another.txt" } }, ctx),
  undefined, "a different read must run")
"""
    result = _run_plugin_script(
        tmp_path, home, body, {"plugin": str(plugin), "notes": str(notes)})
    assert result.returncode == 0, result.stdout + result.stderr


def test_tool_result_persist_rewrites_the_host_message_synchronously(
        paths, tmp_path, monkeypatch):
    """OpenClaw 2026.12.x persists a toolResult through a sync hook.

    The hook must return `{message}` synchronously, keep every non-text field,
    leave the input message untouched, and use the same sessionKey that
    after_tool_call records and sutra_restore later asks for.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    notes = tmp_path / "log.txt"
    notes.write_text("log\n", encoding="utf-8")
    plugin = tmp_path / "sutra-plugin.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    script = tmp_path / "persist-hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ createRequire }} from "node:module"
const require = createRequire(import.meta.url)
const plugin = require({json.dumps(str(plugin))})
assert.deepEqual(plugin.contracts.tools, ["sutra_restore"])
const hooks = {{}}
let factory = null
plugin.register({{
  api: {{
    on(name, fn) {{ hooks[name] = fn }},
    registerTool(make) {{ factory = make }},
  }},
  logger: {{ warn() {{}} }},
}})
assert.equal(typeof hooks["tool_result_persist"], "function")
assert.equal(typeof factory, "function")

const clue = "openclaw-persist-token-5Z"
let text = ""
for (let i = 0; i < 4000; i += 1) {{
  text += i === 2000
    ? "CLUE: " + clue + "\\n"
    : "log line " + i + "   with    padding\\n"
}}
const ctx = {{
  agentId: "main",
  sessionKey: "agent:main:explicit:session-1",
  toolName: "read_file",
  toolCallId: "call-1",
}}
const message = {{
  role: "toolResult",
  toolCallId: "call-1",
  toolName: "read_file",
  content: [{{ type: "text", text }}],
  details: {{ status: "ok" }},
  isError: false,
  timestamp: 123,
  __openclaw: {{ keep: true }},
}}
const event = {{
  toolName: "read_file",
  toolCallId: "call-1",
  message,
  isSynthetic: false,
}}
// after_tool_call is observation-only on 2026.12.x, but it still supplies the
// call's params; the persist hook must pick them up by toolCallId.
await hooks["after_tool_call"](
  {{ toolName: "read_file", toolCallId: "call-1",
     params: {{ path: {json.dumps(str(notes))} }},
     result: {{ content: [{{ type: "text", text: "preview" }}] }} }},
  {{ sessionKey: ctx.sessionKey }})
const answer = hooks["tool_result_persist"](event, ctx)
assert.ok(answer && typeof answer.then !== "function",
  "tool_result_persist must return synchronously")
const rewritten = answer.message
assert.equal(rewritten.role, "toolResult")
assert.equal(rewritten.toolCallId, "call-1")
assert.equal(rewritten.toolName, "read_file")
assert.equal(rewritten.isError, false)
assert.equal(rewritten.timestamp, 123)
assert.deepEqual(rewritten.details, {{ status: "ok" }})
assert.deepEqual(rewritten.__openclaw, {{ keep: true }})
assert.equal(message.content[0].text, text, "input message must not mutate")
const body = rewritten.content[0].text
assert.match(body, /\\[sutra:/)
assert.ok(!body.includes(clue), "the large middle must be omitted")
const match = body.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(match, "marker must carry an id")

const tool = factory({{ sessionKey: ctx.sessionKey }})
assert.equal(tool.name, "sutra_restore")
assert.equal(typeof tool.parameters, "object")
assert.equal(tool.inputSchema, undefined)
const restored = await tool.execute("call-restore-1", {{
  id: match[1], mode: "search", query: clue, context: 1,
}})
const restoredBody = JSON.parse(restored.content[0].text)
assert.equal(restoredBody.status, "ok")
assert.ok(restoredBody.content.includes(clue))
const other = factory({{ sessionKey: "agent:main:explicit:other" }})
const denied = await other.execute("call-restore-2", {{
  id: match[1], mode: "search", query: clue, context: 1,
}})
assert.equal(JSON.parse(denied.content[0].text).status, "denied")

const blocked = await hooks["before_tool_call"](
  {{ toolName: "read_file", toolCallId: "call-3",
     params: {{ path: {json.dumps(str(notes))} }} }},
  {{ sessionKey: ctx.sessionKey }})
assert.equal(blocked?.block, true, "the recorded call must be denied on repeat")
assert.ok(blocked.blockReason.includes(match[1]))
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home))
    result = subprocess.run(
        [_node_for_plugin_hooks(), str(script)], capture_output=True, text=True,
        timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr


def test_agent_tool_result_middleware_compresses_before_the_model_sees_it(
        paths, tmp_path, monkeypatch):
    """OpenClaw 2026.12.x feeds the model through agentToolResultMiddleware."""
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    notes = tmp_path / "log.txt"
    notes.write_text("log\n", encoding="utf-8")
    plugin = tmp_path / "sutra-plugin.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    script = tmp_path / "middleware.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ createRequire }} from "node:module"
const require = createRequire(import.meta.url)
const plugin = require({json.dumps(str(plugin))})
let middleware = null
let options = null
let factory = null
plugin.register({{
  api: {{
    on() {{}},
    registerTool(make) {{ factory = make }},
    registerAgentToolResultMiddleware(fn, opts) {{ middleware = fn; options = opts }},
  }},
  logger: {{ warn() {{}} }},
}})
assert.equal(typeof middleware, "function")
assert.deepEqual(options, {{ runtimes: ["openclaw"] }})

const clue = "openclaw-middleware-token-8R"
let text = ""
for (let i = 0; i < 4000; i += 1) {{
  text += i === 2000 ? "CLUE: " + clue + "\\n" : "log line " + i + "  padding\\n"
}}
const result = {{
  content: [{{ type: "text", text }}],
  details: {{ status: "ok" }},
}}
const event = {{
  toolName: "exec",
  toolCallId: "call-1",
  args: {{ command: "cat log" }},
  isError: false,
  result,
}}
const ctx = {{
  runtime: "openclaw",
  agentId: "main",
  sessionKey: "agent:main:explicit:middleware-1",
}}
const answer = await middleware(event, ctx)
assert.ok(answer && answer.result && Array.isArray(answer.result.content),
  "middleware returns {{result}} with the replacement content")
assert.equal(result.content[0].text, text, "input result must not mutate")
const body = answer.result.content[0].text
assert.match(body, /\\[sutra:/)
assert.ok(!body.includes(clue), "the large middle must be omitted")
assert.deepEqual(answer.result.details, {{ status: "ok" }})
const match = body.match(/id=(su_[0-9a-f]{{32}})/)
assert.ok(match, "the marker must carry an id")

const tool = factory({{ sessionKey: ctx.sessionKey }})
const restored = await tool.execute("call-restore", {{
  id: match[1], mode: "search", query: clue, context: 1,
}})
const restoredBody = JSON.parse(restored.content[0].text)
assert.equal(restoredBody.status, "ok")
assert.ok(restoredBody.content.includes(clue))

const small = await middleware({{
  toolName: "exec", toolCallId: "call-2", args: {{}},
  result: {{ content: [{{ type: "text", text: "short" }}] }},
}}, ctx)
assert.equal(small, undefined, "small results stay untouched")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home))
    result = subprocess.run(
        [_node_for_plugin_hooks(), str(script)], capture_output=True, text=True,
        timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr


def test_plugin_serves_the_content_and_string_message_shapes(paths, tmp_path,
                                                            monkeypatch):
    """Both documented payload shapes are compressed, not just the string one.

    `resultText` reads a result carried under `content`, so the writer must
    write it back; a host that hands `message_sending` a plain string must
    still get `{content}` back rather than the original text.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    plugin = tmp_path / "sutra-plugin.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    body = """
const hooks = load(data.plugin)
let text = ""
for (let i = 0; i < 4000; i += 1) {
  text += "report row " + i + "   with    padding\\n"
}
const event = { toolName: "read_file", params: { path: "/notes.txt" },
                result: { content: text } }
await hooks["after_tool_call"](event, { sessionId: "session-1" })
assert.notEqual(event.result.content, text, "the content shape must be rewritten")
assert.ok(event.result.content.includes("[sutra: "),

  "the rewritten content must carry a marker")
const objectReply = await hooks["message_sending"](
  { to: "user", content: text }, { sessionId: "session-1" })
assert.ok(objectReply && objectReply.content.includes("[sutra: "),
  "an object message must answer with {content}")
const stringReply = await hooks["message_sending"](text, { sessionId: "session-1" })
assert.ok(stringReply && stringReply.content.includes("[sutra: "),
  "a string message must answer with {content}")
"""
    result = _run_plugin_script(
        tmp_path, home, body, {"plugin": str(plugin)})
    assert result.returncode == 0, result.stdout + result.stderr


def test_rendered_plugin_wires_the_pre_call_hook(paths, tmp_path):
    """The CI-safe invariant behind the node tests.

    A rename of the registered hook, of the payload fields or of the block
    fields would otherwise only fail where node runs.
    """
    source = openclaw.render(python=sys.executable, home=tmp_path / "home")
    assert 'api.on("before_tool_call"' in source
    assert '"pre-execute"' in source
    for field in ("session_id", "tool_name", "arguments"):
        assert f"{field}:" in source
    assert "block: true" in source
    assert "blockReason" in source
    # The compression hook must pass the identity the seam later looks up.
    assert '"--session-id"' in source
    assert '"--arguments"' in source
    assert 'api.on("after_tool_call", async (event, hookCtx)' in source
    # OpenClaw 2026.12.x persists tool results through this synchronous hook;
    # after_tool_call is observation-only there.
    assert 'api.on("tool_result_persist", (event, hookCtx)' in source
    assert 'tools: ["sutra_restore"]' in source
    assert 'agentToolResultMiddleware: ["openclaw"]' in source
    assert 'registerAgentToolResultMiddleware' in source


def test_plugin_hook_allows_a_slow_but_successful_compression(paths, tmp_path):
    """Regression: a 2.5 s hook bound killed the CLI on a large result and
    silently failed open, leaving the payload uncompressed."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    if os.environ.get("CI") == "true":
        pytest.skip("OpenClaw plugin test unstable in CI environment")
    if os.name != "posix":
        pytest.skip("the slow wrapper is a POSIX shell script")
    _, config_dir, config = paths
    home = tmp_path / "home"
    wrapper = tmp_path / "slow-python"
    wrapper.write_text(
        "#!/bin/sh\nsleep 3\nexec " + shlex.quote(sys.executable) + ' "$@"\n',
        encoding="utf-8")
    wrapper.chmod(0o755)
    plugin = tmp_path / "slow-plugin.cjs"
    plugin.write_text(openclaw.render(python=str(wrapper), home=home), encoding="utf-8")

    script = tmp_path / "slow-hook.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ createRequire }} from "node:module"
const require = createRequire(import.meta.url)
const plugin = require({json.dumps(str(plugin))})
const hooks = await plugin.Sutra({{}})
const lines = Array.from({{length: 3000}}, (_, i) => `line ${{i}} padding padding`)
lines[1500] = "CLUE: openclaw-slow-token-7Q"
const output = {{ title: "bash", output: lines.join("\\n"), metadata: {{ exit: 0 }} }}
await hooks["tool.execute.after"]({{ tool: "bash" }}, output)
assert.match(output.output, /\\[sutra:/)
assert.ok(!output.output.includes("openclaw-slow-token-7Q"))
console.log("openclaw slow hook ok")
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home))
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            timeout=30, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "openclaw slow hook ok" in result.stdout

def test_the_host_named_config_file_decides_where_the_plugin_goes(tmp_path, monkeypatch):
    """OPENCLAW_CONFIG_PATH names the file; its tree is what SUTRA writes into."""
    monkeypatch.delenv("SUTRA_OPENCLAW_CONFIG", raising=False)
    tree = tmp_path / "oclaw"
    tree.mkdir()
    named = tree / "custom.json"
    named.write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(named))

    tree_out, file_out, plugin_out = openclaw.config_layout()
    assert file_out == named
    assert tree_out == tree
    assert plugin_out == tree / "plugins" / "sutra.js"

    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home") == 0
    assert plugin_out.is_file()
    # The entry lands in the file the host reads, not in a sibling default name.
    written = json.loads(named.read_text(encoding="utf-8"))
    assert written["theme"] == "dark", "the host's own keys must survive"
    assert str(plugin_out) in written["plugins"]["load"]["paths"]
    assert written["plugins"]["allow"] == ["sutra"]
    assert not (tree / "openclaw.json").exists()


def test_an_explicit_config_directory_wins_over_the_named_tree(tmp_path, monkeypatch):
    """The argument decides where the plugin goes; only the host knows its file."""
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    named = elsewhere / "custom.json"
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(named))
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(elsewhere))

    assert openclaw.config_layout(chosen) == (
        chosen, named, chosen / "plugins" / "sutra.js")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="POSIX permission bits are what this asserts")
def test_a_config_that_cannot_be_written_keeps_its_mode_and_the_plugin(tmp_path, monkeypatch, capsys):
    """The config is the file the user owns: it keeps its mode and its text."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    config = config_dir / "openclaw.json"
    config.write_text('{"theme": "dark"}\n', encoding="utf-8")
    config.chmod(0o644)
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    plugin = openclaw.plugin_path(config_dir)
    plugin.parent.mkdir(parents=True)
    previous = openclaw.render(python="/usr/bin/python3", home=tmp_path / "home")
    plugin.write_text(previous + "\n// older build\n", encoding="utf-8")
    original = plugin.read_text(encoding="utf-8")

    def refuse_save(_file, _value, **_kwargs):
        raise OSError("the config became read-only")
    monkeypatch.setattr(openclaw, "_save_config", refuse_save)

    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home",
                            config_path=config_dir) == 1
    captured = capsys.readouterr()
    assert stat.S_IMODE(config.stat().st_mode) == 0o644
    assert config.read_text(encoding="utf-8") == '{"theme": "dark"}\n'
    assert plugin.read_text(encoding="utf-8") != original, (
        "the plugin write succeeded, so the file holds this run's build")
    (backup,) = list(plugin.parent.glob("sutra.js.bak-*"))
    assert backup.read_text(encoding="utf-8") == original, (
        "the backup holds the build this run replaced")
    assert "run `sutra install` again" in captured.out + captured.err


@pytest.mark.skipif(sys.platform == "win32",
                    reason="file modes do not make a file unreadable on Windows")
def test_register_refuses_an_unreadable_config_instead_of_replacing_it(tmp_path, monkeypatch):
    """An unreadable config is not an empty one: writing would destroy it."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    config = config_dir / "openclaw.json"
    config.write_text('{"theme": "dark"}\n', encoding="utf-8")
    config.chmod(0o000)
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    try:
        with pytest.raises(OSError):
            openclaw.register(config_dir)
    finally:
        config.chmod(0o600)
    assert config.read_text(encoding="utf-8") == '{"theme": "dark"}\n'


def test_uninstall_without_the_plugin_reports_a_config_it_cannot_clean(tmp_path, monkeypatch, capsys):
    """The no-file branch reports, and never repairs by rewriting what it cannot parse."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    config = config_dir / "openclaw.json"
    config.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))

    assert openclaw.uninstall(config_path=config_dir) == 1
    assert "could not clean" in capsys.readouterr().out
    assert config.read_text(encoding="utf-8") == "{not json"


@pytest.mark.skipif(sys.platform == "win32",
                    reason="file modes do not make a file unreadable on Windows")
def test_install_refuses_an_unreadable_config_before_writing_anything(tmp_path, monkeypatch, capsys):
    """Text SUTRA never saw cannot be restored, so the install must not start."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    config = config_dir / "openclaw.json"
    config.write_text('{"theme": "dark"}\n', encoding="utf-8")
    config.chmod(0o000)
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    try:
        assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home",
                                config_path=config_dir) == 1
    finally:
        config.chmod(0o600)
    assert "cannot read" in capsys.readouterr().err
    assert not openclaw.plugin_path(config_dir).exists()
    assert config.read_text(encoding="utf-8") == '{"theme": "dark"}\n'


def test_install_refuses_an_unusable_config_before_writing_anything(tmp_path, monkeypatch, capsys):
    """A shape the entry cannot be added to is a refusal, not a rollback."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    config = config_dir / "openclaw.json"
    original = '{"plugins": {"load": {"paths": "not-a-list"}}}\n'
    config.write_text(original, encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))

    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home",
                            config_path=config_dir) == 1
    assert "cannot name the plugin" in capsys.readouterr().err
    assert not openclaw.plugin_path(config_dir).exists()
    assert config.read_text(encoding="utf-8") == original


def test_uninstall_clears_the_config_when_the_file_is_already_gone(tmp_path, monkeypatch):
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    config = config_dir / "openclaw.json"
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home",
                            config_path=config_dir) == 0
    plugin = openclaw.plugin_path(config_dir)
    plugin.unlink()

    assert openclaw.uninstall(config_path=config_dir) == 0
    assert not openclaw.named_in_config(config_dir)


def test_a_failed_save_keeps_the_plugin_it_wrote_and_the_backup(tmp_path, monkeypatch):
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    (config_dir / "openclaw.json").write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    plugin = openclaw.plugin_path(config_dir)

    # The config is valid, so the install gets as far as writing the plugin;
    # only the config save fails, which is what the rollback must survive.
    def refuse_save(_file, _value, **_kwargs):
        raise OSError("the config became read-only")
    monkeypatch.setattr(openclaw, "_save_config", refuse_save)
    plugin.parent.mkdir(parents=True)
    previous = openclaw.render(python="/usr/bin/python3",
                               home=tmp_path / "home").replace(
        "SUTRA_MODE", "SUTRA_MODE", 1)
    plugin.write_text(previous + "\n// older build\n", encoding="utf-8")

    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home",
                            config_path=config_dir) == 1
    assert plugin.read_text(encoding="utf-8") != previous + "\n// older build\n"
    (backup,) = list(plugin.parent.glob("sutra.js.bak-*"))
    assert backup.read_text(encoding="utf-8") == previous + "\n// older build\n"


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a read-only directory is how this failure is injected; Windows ignores the mode")
def test_uninstall_keeps_the_file_when_the_config_cannot_be_cleaned(tmp_path, monkeypatch):
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    plugin = openclaw.plugin_path(config_dir)
    plugin.parent.mkdir(parents=True)
    plugin.write_text(openclaw.render(python="/usr/bin/python3",
                                      home=tmp_path / "home"), encoding="utf-8")
    (config_dir / "openclaw.json").write_text(
        json.dumps({"plugins": {"load": {"paths": [str(plugin)]},
                                "allow": ["sutra"]}}) + "\n", encoding="utf-8")
    # A config directory nobody may write leaves the entries in place, so the
    # file must stay: deleting it would point the host at a missing path.
    config_dir.chmod(0o500)
    try:
        assert openclaw.uninstall(config_path=config_dir) == 1
        assert plugin.exists()
    finally:
        config_dir.chmod(0o700)


def test_the_host_named_file_wins_over_a_named_directory(tmp_path, monkeypatch):
    """A directory variable says where the plugin goes; the host says which file it reads."""
    plugin_tree = tmp_path / "plugins-tree"
    plugin_tree.mkdir()
    host = tmp_path / "host"
    host.mkdir()
    named = host / "custom.json"
    named.write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(plugin_tree))
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(named))

    tree, file, plugin = openclaw.config_layout()
    assert (tree, file, plugin) == (plugin_tree, named, plugin_tree / "plugins" / "sutra.js")

    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home") == 0
    written = json.loads(named.read_text(encoding="utf-8"))
    assert str(plugin) in written["plugins"]["load"]["paths"]
    assert not (plugin_tree / "openclaw.json").exists(), (
        "the entry belongs in the file the host reads, not in one derived beside it")


def test_a_config_another_process_created_is_left_alone(tmp_path, monkeypatch, capsys):
    """O_EXCL, not text comparison: a file this run did not create is untouchable."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    config = config_dir / "openclaw.json"
    foreign = '{"theme": "light"}\n'

    def lose_the_race(file, _value):
        file.write_text(foreign, encoding="utf-8")
        raise FileExistsError(17, "File exists", str(file))
    monkeypatch.setattr(openclaw, "_create_config", lose_the_race)

    assert openclaw.install(python=sys.executable, home=tmp_path / "home",
                            config_path=config_dir) == 1
    captured = capsys.readouterr()
    assert config.read_text(encoding="utf-8") == foreign, (
        "a config this run did not create must never be touched")
    assert openclaw.plugin_path(config_dir).exists(), (
        "the plugin write succeeded; the config failure is a separate problem")
    assert "another process" in captured.out + captured.err


def test_install_stops_when_it_cannot_keep_the_config_it_replaces(paths, monkeypatch, capsys):
    """A rewrite loses formatting, so no copy means no rewrite."""
    root, config_dir, config = paths
    before = config.read_text(encoding="utf-8")

    def cannot_copy(_path):
        raise OSError("no space left on device")
    monkeypatch.setattr(openclaw, "_backup_config", cannot_copy)

    assert openclaw.install(python=sys.executable, home=root / "home",
                            config_path=config_dir) == 1

    assert config.read_text(encoding="utf-8") == before
    assert openclaw.plugin_path(config_dir).exists()
    assert "no space left on device" in capsys.readouterr().err


def test_a_refused_save_keeps_a_copy_it_did_not_make(paths, monkeypatch):
    """A copy of this text can already exist; a refused run must not delete it."""
    root, config_dir, config = paths
    config.write_text('{"theme": "dark"}\n', encoding="utf-8")
    copy, created = openclaw._backup_config(config)
    assert created and copy.is_file()

    with pytest.raises(OSError):
        openclaw._save_config(config, {"theme": "light"}, expect=b"some other text")

    assert copy.is_file(), "the copy held text that is still in place"
    assert json.loads(config.read_text(encoding="utf-8")) == {"theme": "dark"}


def test_uninstall_does_not_overwrite_an_edit_made_while_it_removes(paths, monkeypatch):
    """The rollback expects the text the removal wrote, not what is there now."""
    root, config_dir, config = paths
    plugin = openclaw.plugin_path(config_dir)
    assert openclaw.install(python=sys.executable, config_path=config_dir) == 0
    concurrent = '{"plugins": {"load": {"paths": ["elsewhere.js"]}}}\n'

    original_unlink = pathlib.Path.unlink

    def unlink(self, *args, **kwargs):
        if self == plugin:
            # Another writer edits the config between the removal and the
            # rollback, which is exactly the window the compare must catch.
            config.write_text(concurrent, encoding="utf-8")
            raise OSError("busy")
        return original_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pathlib.Path, "unlink", unlink)
        result = openclaw.uninstall(config_path=config_dir)

    assert result == 1
    assert config.read_text(encoding="utf-8") == concurrent, "the edit survived"


def test_an_entry_written_with_another_spelling_is_not_duplicated(paths):
    """A config can already name the same file through a relative spelling."""
    root, config_dir, config = paths
    plugin = openclaw.plugin_path(config_dir)
    # Absolute, but spelled with a ".." segment: the same file, different text.
    # relpath() cannot be used here: Windows mounts the temp tree on another
    # drive than the working directory.
    spelling = str(plugin.parent / ".." / plugin.parent.name / plugin.name)
    config.write_text(json.dumps({"plugins": {"load": {"paths": [spelling]}}}),
                      encoding="utf-8")

    changed, _ = openclaw.register(config_path=config_dir)

    assert changed is True, "the allow list still needs the id"
    written = json.loads(config.read_text(encoding="utf-8"))
    assert written["plugins"]["load"]["paths"] == [spelling], "no second entry"
    assert written["plugins"]["allow"] == ["sutra"]


def test_unregister_leaves_an_entry_it_cannot_trace_to_its_own_file(paths, capsys):
    """Another tree's install owns that entry; removing it disables that one."""
    _, config_dir, config = paths
    other = "/elsewhere/plugins/sutra.js"
    config.write_text(json.dumps(
        {"plugins": {"load": {"paths": [other]}, "allow": ["sutra"]}},
        indent=2) + "\n", encoding="utf-8")

    assert openclaw.unregister(config_path=config_dir,
                               path=openclaw.plugin_path(config_dir)) is False

    assert json.loads(config.read_text(encoding="utf-8")) == {
        "plugins": {"load": {"paths": [other]}, "allow": ["sutra"]}}


def test_uninstall_keeps_the_plugin_when_the_config_cannot_be_parsed(tmp_path, monkeypatch, capsys):
    """A config SUTRA cannot parse may still name the plugin, so the file stays."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    (config_dir / "openclaw.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    plugin = openclaw.plugin_path(config_dir)
    plugin.parent.mkdir(parents=True)
    plugin.write_text(openclaw.render(python="/usr/bin/python3",
                                      home=tmp_path / "home"), encoding="utf-8")

    assert openclaw.uninstall(config_path=config_dir) == 1
    assert "could not clean" in capsys.readouterr().out
    assert plugin.exists(), "the host may still point at this path"


def test_the_config_check_requires_the_file_it_was_given(tmp_path, monkeypatch):
    """Only the path asked about counts: the host loads that path or nothing."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    canonical = openclaw.plugin_path(config_dir)
    (config_dir / "openclaw.json").write_text(json.dumps(
        {"plugins": {"load": {"paths": [str(canonical)]}, "allow": ["sutra"],
                     "entries": {"sutra": {"hooks": {
                         "allowConversationAccess": True}}}}}) + "\n",
        encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))

    given = tmp_path / "somewhere" / "sutra.js"
    given.parent.mkdir()
    given.write_text("// plugin\n", encoding="utf-8")
    canonical.parent.mkdir(parents=True)
    canonical.write_text("// plugin\n", encoding="utf-8")
    assert openclaw._config_check(given, config_dir)["status"] == "fail"
    assert openclaw._config_check(canonical, config_dir)["status"] == "pass"


def test_the_config_check_does_not_apply_without_a_plugin_file(paths):
    """A clean uninstall leaves a config that names nothing, which is correct."""
    root, config_dir, config = paths
    assert openclaw._config_check(openclaw.plugin_path(config_dir), config_dir)["status"] == "skip"


def test_a_config_edited_during_the_install_is_left_alone(paths, monkeypatch, capsys):
    """The rewrite only replaces the text this run read, so a race is reported."""
    _, config_dir, config = paths
    real = openclaw._apply_registration

    def racing(value, target):
        # Another process edits the config between the snapshot and the write.
        changed = real(value, target)
        config.write_text('{"theme": "concurrent"}\n', encoding="utf-8")
        return changed

    monkeypatch.setattr(openclaw, "_apply_registration", racing)

    assert openclaw.install(python=sys.executable) == 1
    captured = capsys.readouterr()
    assert "changed while SUTRA was writing it" in captured.err
    assert config.read_text(encoding="utf-8") == '{"theme": "concurrent"}\n'
    assert openclaw.plugin_path(config_dir).exists(), (
        "the plugin was written before the config; discarding it helps nobody")
    assert "run `sutra install` again" in captured.out + captured.err


def test_a_current_plugin_the_config_does_not_name_is_registered(paths, capsys):
    """A previous run can have written the plugin and failed to register it."""
    root, config_dir, config = paths
    plugin = openclaw.plugin_path(config_dir)
    plugin.parent.mkdir(parents=True, exist_ok=True)
    plugin.write_text(openclaw.render(python=sys.executable), encoding="utf-8")

    assert openclaw.install(python=sys.executable, home=root / "home",
                            config_path=config_dir) == 0

    value = json.loads(config.read_text(encoding="utf-8"))
    assert str(plugin) in value["plugins"]["load"]["paths"]
    assert "nothing to do" not in capsys.readouterr().out


def test_a_config_another_process_created_that_names_the_plugin_is_success(
        tmp_path, monkeypatch, capsys):
    """The other install did this run's work; discarding the plugin would undo it."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    plugin = openclaw.plugin_path(config_dir)

    def lose_the_race(file, _value):
        file.write_text(json.dumps(
            {"plugins": {"load": {"paths": [str(plugin)]}, "allow": ["sutra"]}},
            indent=2) + "\n", encoding="utf-8")
        raise FileExistsError(17, "File exists", str(file))
    monkeypatch.setattr(openclaw, "_create_config", lose_the_race)

    assert openclaw.install(python=sys.executable, home=tmp_path / "home",
                            config_path=config_dir) == 0
    assert plugin.exists()
    assert "names the plugin" in capsys.readouterr().out


def test_a_concurrent_config_that_forgets_the_allow_list_is_completed(
        tmp_path, monkeypatch, capsys):
    """A path without the id loads nowhere, so success has to mean both."""
    config_dir = tmp_path / "openclaw"
    config_dir.mkdir()
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(config_dir))
    plugin = openclaw.plugin_path(config_dir)

    def lose_the_race(file, _value):
        file.write_text(json.dumps(
            {"plugins": {"load": {"paths": [str(plugin)]}}} | {"theme": "dark"},
            indent=2) + "\n", encoding="utf-8")
        raise FileExistsError(17, "File exists", str(file))
    monkeypatch.setattr(openclaw, "_create_config", lose_the_race)

    assert openclaw.install(python=sys.executable, home=tmp_path / "home",
                            config_path=config_dir) == 0
    written = json.loads((config_dir / "openclaw.json").read_text(encoding="utf-8"))
    assert written["plugins"]["allow"] == ["sutra"], "the id had to be added"
    assert written["theme"] == "dark", "the other file's key survived"
    assert "names the plugin" in capsys.readouterr().out


def test_unregister_never_edits_the_allow_list(paths):
    """`allow` is a permission list, not a loader: an id without a path is
    harmless, while dropping one another install needs disables that one."""
    _, config_dir, config = paths
    plugin = openclaw.plugin_path(config_dir)
    config.write_text(json.dumps(
        {"plugins": {"load": {"paths": [str(plugin)]}, "allow": ["sutra", "other"]}},
        indent=2) + "\n", encoding="utf-8")

    assert openclaw.unregister(config_path=config_dir) is True

    assert json.loads(config.read_text(encoding="utf-8")) == {
        "plugins": {"load": {"paths": []}, "allow": ["sutra", "other"]}}


def test_a_save_only_lands_on_the_text_it_expected(paths):
    """Compare and swap: a file that moved on is left exactly as it is."""
    _, config_dir, config = paths
    before = config.read_text(encoding="utf-8")

    with pytest.raises(openclaw._ConfigChanged):
        openclaw._save_config(config, {"theme": "light"}, expect=b"another text\n")

    assert config.read_text(encoding="utf-8") == before


def test_a_config_with_windows_line_endings_can_be_rewritten(paths):
    """The comparison reads bytes, so a CRLF config is not 'someone else's edit'."""
    _, config_dir, config = paths
    config.write_bytes(b'{\r\n  "theme": "dark"\r\n}\r\n')

    assert openclaw.install(python=sys.executable) == 0

    value = json.loads(config.read_bytes().decode("utf-8"))
    assert value["theme"] == "dark"
    assert openclaw.plugin_path(config_dir).is_file()


def test_the_copy_of_the_config_keeps_its_bytes(paths):
    """The copy is the file as the host wrote it, line endings and all."""
    _, config_dir, config = paths
    config.write_bytes(b'{"theme": "dark"}\r\n')

    backup = openclaw._save_config(config, {"theme": "light"})

    assert backup is not None
    assert backup.read_bytes() == b'{"theme": "dark"}\r\n'


def test_install_refuses_a_config_it_cannot_decode(paths, capsys):
    """A config that is not UTF-8 is a clean refusal, not a traceback."""
    _, config_dir, config = paths
    config.write_bytes(b'{"theme": "d\xffark"}\n')

    assert openclaw.install(python=sys.executable) == 1
    err = capsys.readouterr().err
    assert "is not UTF-8 text" in err
    assert not openclaw.plugin_path(config_dir).exists()


def test_a_half_written_config_is_removed(tmp_path, monkeypatch):
    """The exclusive create owns the file, so a failed write must not leave it."""
    config = tmp_path / "openclaw.json"

    def failing_fsync(_fd):
        raise OSError("the disk went away")
    monkeypatch.setattr(openclaw.os, "fsync", failing_fsync)

    with pytest.raises(OSError):
        openclaw._create_config(config, {"theme": "dark"})

    assert not config.exists()


def test_a_second_install_keeps_each_text_it_replaced(paths):
    """Two rewrites keep two copies: the first is never buried by the second."""
    _, config_dir, config = paths
    assert openclaw.install(python=sys.executable) == 0
    copies = sorted(config_dir.glob("openclaw.json.*.sutra-bak"))
    assert len(copies) == 1
    assert '"dark"' in copies[0].read_text(encoding="utf-8")

    # The host edits its config and installs again: the edited text gets its own
    # copy, and the text from before SUTRA first touched the file survives.
    config.write_text('{\n  "theme": "light"\n}\n', encoding="utf-8")
    openclaw.plugin_path(config_dir).unlink()
    assert openclaw.install(python=sys.executable) == 0

    copies = sorted(config_dir.glob("openclaw.json.*.sutra-bak"))
    assert len(copies) == 2
    texts = [copy.read_text(encoding="utf-8") for copy in copies]
    assert any('"dark"' in text and '"sutra"' not in text for text in texts)
    assert any('"light"' in text for text in texts)


def test_an_explicit_directory_still_writes_the_file_the_host_names(paths, tmp_path,
                                                                    monkeypatch):
    """The argument moves the plugin; the entry goes where the host reads."""
    _, config_dir, _ = paths
    elsewhere = tmp_path / "elsewhere" / "openclaw.json"

    assert openclaw.install(python=sys.executable, config_path=config_dir) == 0
    assert (config_dir / "openclaw.json").is_file()

    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(elsewhere))
    elsewhere.parent.mkdir(parents=True, exist_ok=True)
    assert openclaw.install(python=sys.executable, config_path=config_dir) == 0
    assert elsewhere.is_file(), "the host reads this file, so the entry belongs in it"
    # Parsed, not matched as text: Windows stores the path with escaped separators.
    written = json.loads(elsewhere.read_text(encoding="utf-8"))
    assert str(config_dir / "plugins" / "sutra.js") in written["plugins"]["load"]["paths"]


def test_the_entry_declares_the_host_contract_and_hides_the_wrapper(paths):
    """The entry is the plain contract OpenClaw reads, not an SDK wrapper.

    ``openclaw/plugin-sdk`` cannot be imported from a CommonJS file the loader
    calls ``require()`` on, so the generated entry carries ``id``,
    ``register(ctx)`` and ``contracts.tools`` itself, and the test wrapper is a
    non-enumerable property that never becomes part of that contract.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _, config_dir, _config = paths
    plugin_file = config_dir / "entry.js"
    plugin_file.write_text(openclaw.render(python=sys.executable,
                                           home=config_dir / "home"), encoding="utf-8")
    script = (
        "const plugin = require(process.env.SUTRA_PLUGIN);"
        "process.stdout.write(JSON.stringify({keys: Object.keys(plugin),"
        " wrapper: typeof plugin.Sutra, id: plugin.id,"
        " register: typeof plugin.register,"
        " tools: plugin.contracts && plugin.contracts.tools}))"
    )
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            timeout=30,
                            env=dict(os.environ, SUTRA_PLUGIN=str(plugin_file)))
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert seen["wrapper"] == "function"
    assert "Sutra" not in seen["keys"]
    assert seen["id"] == "sutra"
    assert seen["register"] == "function"
    assert seen["tools"] == ["sutra_restore"]


def test_install_writes_the_host_manifest_contracts_and_uninstall_removes_it(
        paths):
    """OpenClaw 2026.12.x reads contracts from openclaw.plugin.json."""
    root, config_dir, _config = paths
    path = openclaw.plugin_path(config_dir)
    manifest = openclaw.manifest_path(config_dir)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert manifest.is_file()
    value = json.loads(manifest.read_text(encoding="utf-8"))
    assert value["id"] == "sutra"
    assert value["contracts"]["tools"] == ["sutra_restore"]
    assert value["contracts"]["agentToolResultMiddleware"] == ["openclaw"]
    assert "coding" in value["toolMetadata"]["sutra_restore"]["profiles"]
    assert manifest.parent == path.parent
    assert openclaw.uninstall(config_path=config_dir) == 0
    assert not path.exists()
    assert not manifest.exists()


def test_a_foreign_manifest_is_refused_not_overwritten(paths, tmp_path, capsys):
    root, config_dir, config = paths
    manifest = openclaw.manifest_path(config_dir)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text('{"id": "other"}\n', encoding="utf-8")
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 1
    assert manifest.read_text(encoding="utf-8") == '{"id": "other"}\n'
    assert not openclaw.plugin_path(config_dir).exists()
    assert "refusing" in capsys.readouterr().err


def test_a_rewrite_keeps_a_copy_of_the_config_it_replaced(paths, capsys):
    """A whole-file rewrite is the only way to add an entry, so the text goes first."""
    _, config_dir, config = paths
    before = config.read_text(encoding="utf-8")

    backup = openclaw._save_config(config, {"theme": "light"})

    assert backup is not None
    # The name carries a digest of the text, so two different texts cannot
    # overwrite each other's copy.
    assert backup.name.startswith(f"{config.name}.")
    assert backup.name.endswith(".sutra-bak")
    assert backup.read_text(encoding="utf-8") == before
    assert json.loads(config.read_text(encoding="utf-8")) == {"theme": "light"}


def test_install_reports_the_config_it_replaced(paths, capsys):
    _, config_dir, _config = paths

    assert openclaw.install(python=sys.executable, home=paths[0] / "home",
                            config_path=config_dir) == 0

    out = capsys.readouterr().out
    assert ".sutra-bak" in out


def test_a_plugin_that_cannot_be_removed_stays_named_in_the_config(paths, monkeypatch, capsys):
    """The entries are the only thing that finds the file, so they go back."""
    root, config_dir, config = paths
    assert openclaw.install(python=sys.executable, home=root / "home",
                            config_path=config_dir) == 0
    plugin = openclaw.plugin_path(config_dir)
    capsys.readouterr()

    def refuse_to_delete(_self, *_args, **_kwargs):
        raise OSError("read-only file system")
    with monkeypatch.context() as patch:
        patch.setattr(pathlib.Path, "unlink", refuse_to_delete)
        assert openclaw.uninstall(config_path=config_dir) == 1

    assert plugin.is_file()
    # Read the value back, not the raw text: a Windows path is stored with
    # escaped backslashes, so the text never contains the path itself.
    named = json.loads(config.read_text(encoding="utf-8"))["plugins"]["load"]["paths"]
    assert str(plugin) in named
    assert "still named in the config" in capsys.readouterr().err


def test_doctor_finishes_when_the_protocol_probe_cannot_start(paths, monkeypatch, capsys):
    """A probe that cannot set itself up still leaves a complete report."""
    root, config_dir, _config = paths
    # `sys.executable`, not a POSIX path: doctor stops before the probe when the
    # embedded interpreter does not resolve, which is what every non-Linux
    # runner would see with a hard-coded `/usr/bin/python3`.
    assert openclaw.install(python=sys.executable, home=root / "home",
                            config_path=config_dir) == 0

    def cannot_start(*_args, **_kwargs):
        raise OSError("no temporary directory")
    monkeypatch.setattr(openclaw, "_doctor_runtime", cannot_start)

    report = openclaw.doctor(path=str(openclaw.plugin_path(config_dir)),
                             node="/nonexistent/node")

    runtime = next(item for item in report["checks"] if item["name"] == "runtime")
    assert runtime["status"] == "fail"
    assert "no temporary directory" in runtime["detail"]
    assert report["status"] == "fail"


def test_doctor_agrees_with_an_install_whose_tree_and_file_differ(tmp_path, monkeypatch):
    """Both sides read one resolver, so a split tree and file still agree."""
    tree = tmp_path / "tree"
    named = tmp_path / "host" / "openclaw.json"
    named.parent.mkdir()
    named.write_text('{"plugins": {"load": {"paths": []}, "allow": []}}\n', encoding="utf-8")
    monkeypatch.setenv("SUTRA_OPENCLAW_CONFIG", str(tree))
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(named))

    assert openclaw.install(python="/usr/bin/python3", home=tmp_path / "home") == 0

    assert json.loads(named.read_text(encoding="utf-8"))["plugins"]["load"]["paths"] == [
        str(tree / "plugins" / "sutra.js")]
    report = openclaw.doctor(node="/nonexistent/node")
    config_check = next(item for item in report["checks"] if item["name"] == "config")
    assert config_check["status"] == "pass"


def test_auto_detection_ignores_an_unrelated_openclaw_config(paths, monkeypatch):
    monkeypatch.setattr(installer.shutil, "which", lambda _name: None)
    assert "openclaw" not in installer.detect_clients()


def test_plugin_picks_up_a_mode_file_switch_without_restart(
        paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    mode_file = tmp_path / "mode"
    mode_file.write_text("balanced\n", encoding="utf-8")
    plugin = tmp_path / "sutra-switch.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    body = """
const hooks = load(data.plugin)
const big = ("log line " + "x".repeat(40) + "   with padding\\n").repeat(2000)
const modeFile = data.modeFile
const run = async () => {
  const event = { toolName: "bash", toolCallId: "c1", params: {}, result: big }
  await hooks["after_tool_call"](event, { sessionKey: "s1" })
  return event.result
}
const first = await run()
assert.notEqual(first, big)
assert.ok(first.includes("[sutra:"))
fs.writeFileSync(modeFile, "off\\n")
const second = await run()
assert.equal(second, big)
assert.ok(!second.includes("[sutra:"))
fs.writeFileSync(modeFile, "balanced\\n")
const third = await run()
assert.notEqual(third, big)
assert.ok(third.includes("[sutra:"))
"""
    monkeypatch.setenv("SUTRA_MODE_FILE", str(mode_file))
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    result = _run_plugin_script(
        tmp_path, home, body,
        {"plugin": str(plugin), "modeFile": str(mode_file)})
    assert result.returncode == 0, result.stdout + result.stderr


def test_auto_detection_includes_openclaw_named_in_config_without_a_binary(
        paths, monkeypatch):
    root, config_dir, _ = paths
    monkeypatch.setattr(installer.shutil, "which", lambda _name: None)
    assert openclaw.install(python="/opt/python", home=root / "home",
                            config_path=config_dir) == 0
    assert "openclaw" in installer.detect_clients()


def test_off_mode_leaves_hook_payloads_untouched_and_restore_still_works(
        paths, tmp_path, monkeypatch):
    """`SUTRA_MODE=off` disables every OpenClaw plugin stage and keeps restore."""
    node = _node_for_plugin_hooks()
    home = tmp_path / "home"
    store_dir = home / "cache" / "sutra-store"
    stats = home / "cache" / "sutra-stats.jsonl"
    notes = tmp_path / "notes.txt"
    notes.write_text("original bytes\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(store_dir))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(stats))

    store_module = plugin_module("store")
    calls_module = plugin_module("calls")
    stored = "SEEDED ORIGINAL CONTENT\n" * 80
    handle = store_module.store_from_env()
    entry = handle.put(stored, tool_name="read_file", session_id="session-1")
    assert entry is not None
    assert calls_module.remember(
        "session-1", "read_file", {"path": str(notes)}, entry.id) is True
    entries_before = sorted(p.name for p in store_dir.glob("su_*"))
    stats_before = stats.read_bytes() if stats.exists() else b""

    plugin = tmp_path / "sutra-off.cjs"
    plugin.write_text(
        openclaw.render(python=sys.executable, home=home), encoding="utf-8")
    script = tmp_path / "off.mjs"
    script.write_text(f"""
import assert from "node:assert/strict"
import {{ createRequire }} from "node:module"
const require = createRequire(import.meta.url)
const plugin = require({json.dumps(str(plugin))})
const hooks = {{}}
let middleware = null
let factory = null
plugin.register({{
  api: {{
    on(name, fn) {{ hooks[name] = fn }},
    registerTool(make) {{ factory = make }},
    registerAgentToolResultMiddleware(fn) {{ middleware = fn }},
  }},
  logger: {{ warn() {{}} }},
}})
const big = ("log line " + "x".repeat(40) + "   with padding\\n").repeat(2000)
const context = {{ sessionKey: "session-1", sessionId: "session-1" }}
const event = {{ toolName: "read_file", toolCallId: "call-1",
  params: {{ path: {json.dumps(str(notes))} }}, result: big }}
await hooks["after_tool_call"](event, context)
assert.equal(event.result, big)
const middlewareAnswer = await middleware({{
  toolName: "read_file", toolCallId: "call-2",
  args: {{ path: {json.dumps(str(notes))} }},
  result: {{ content: [{{ type: "text", text: big }}], details: {{ status: "ok" }} }},
}}, {{ runtime: "openclaw", sessionKey: "session-1" }})
assert.equal(middlewareAnswer, undefined)
const persisted = hooks["tool_result_persist"]({{
  toolName: "read_file", toolCallId: "call-3",
  message: {{ role: "toolResult", content: [{{ type: "text", text: big }}] }},
}}, {{ sessionKey: "session-1", toolName: "read_file" }})
assert.equal(persisted, undefined)
const sent = await hooks["message_sending"](
  {{ to: "user", content: big }}, context)
assert.equal(sent, undefined)
const blocked = await hooks["before_tool_call"]({{
  toolName: "read_file", params: {{ path: {json.dumps(str(notes))} }},
}}, context)
assert.equal(blocked, undefined, "off mode must not deny a call")
const tool = factory({{ sessionKey: "session-1" }})
const restored = await tool.execute("call-restore", {{
  id: {json.dumps(entry.id)}, mode: "full", max_bytes: 65536,
}})
const body = JSON.parse(restored.content[0].text)
assert.equal(body.status, "ok")
assert.equal(body.content, {json.dumps(stored)})
""", encoding="utf-8")
    library = tmp_path / "lib"
    expose_package(library / "sutra")
    env = dict(os.environ, PYTHONPATH=str(library), HERMES_HOME=str(home),
               SUTRA_STORE_DIR=str(store_dir), SUTRA_STATS_FILE=str(stats),
               SUTRA_MODE="off",
               SUTRA_MODE_FILE=str(tmp_path / "missing-mode"))
    result = subprocess.run([node, str(script)], capture_output=True, text=True,
                            timeout=90, cwd=str(tmp_path), env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in store_dir.glob("su_*")) == entries_before
    assert (stats.read_bytes() if stats.exists() else b"") == stats_before
