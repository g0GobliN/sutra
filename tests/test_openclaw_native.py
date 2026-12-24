"""The OpenClaw plugin uses the compiled core when it is installed.

Spawning Python costs ~500 ms per tool result; the napi binding answers the same
payload in ~5 ms. The binding is optional and must never change behaviour, so
these tests pin both directions:

* with the binding present, the native path answers and the reply is mapped to
  the shape the callers read (`text` -> `output`);
* without it, the subprocess path answers exactly as before;
* a payload a parser recognises still goes to Python, because the per-document
  parser limits are not modelled in Rust.

A numeric build progress prefix does not identify a parser, but it is
test/log-shaped, so the balanced adaptive cap applies. The binding models that
cap and answers the payload natively; a parser-shaped payload still falls back
to the Python seam. Verify that the scanner recognizes the fallback fixture
before testing that delegation.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BINDING = REPO_ROOT / "rust" / "sutra-node" / "sutra_node.node"

NATIVE_PROBE = """
const assert = require("node:assert/strict")
const plugin = require(process.env.PLUGIN_PATH)
const probe = plugin._probe
assert.ok(probe, "the plugin must expose its internals for this probe")

const core = probe.loadNativeCore()
const expectCore = process.env.EXPECT_CORE === "1"
assert.equal(!!core, expectCore, `core loaded: ${!!core}, wanted ${expectCore}`)

if (!expectCore) {
  process.stdout.write(JSON.stringify({ core: false }))
  process.exit(0)
}

const long = "The deployment failed because the database was unreachable. ".repeat(600)
probe.readSeamLimits().then((limits) => {
  assert.ok(limits, "limits must resolve when the core is present")
  assert.equal(limits.storeDir, process.env.SUTRA_STORE_DIR,
               "the native path must use the same absolute store as Python")
  return probe.nativeCompress("bash", "native-probe", long)
}).then((reply) => {
  assert.ok(reply, "the native path must answer for prose")
  assert.equal(reply.changed, true)
  assert.equal(typeof reply.text, "string")
  // A bracketed numeric progress log is test/log-shaped; Python applies the
  // balanced adaptive cap to it, and the native binding models that cap, so
  // it answers with the same bounded rewrite instead of a subprocess round trip.
  const build = Array.from({ length: 1200 },
    (_, i) => `[${String(i).padStart(5, "0")}/08000] Compiling src/module_${i}.c`).join("\\n")
  return probe.nativeCompress("bash", "native-probe", build)
}).then((progress) => {
  assert.ok(progress, "adaptive progress logs must be answered natively")
  assert.equal(progress.changed, true)
  assert.equal(typeof progress.text, "string")
  assert.match(progress.text, /\\[sutra:/)
  const ansible = Array.from({ length: 1200 },
    (_, i) => "host-" + i + ' | SUCCESS => {"changed": false}').join("\\n")
  assert.ok(core.find(ansible).some(([name]) => name === "ansible"))
  return probe.nativeCompress("bash", "native-probe", ansible)
}).then((declined) => {
  assert.equal(declined, undefined,
               "a parser-shaped payload must fall back to the subprocess")
  process.stdout.write(JSON.stringify({ core: true }))
})
"""


@pytest.fixture
def plugin_dir(tmp_path, monkeypatch):
    """A rendered plugin, optionally with the binding beside it."""
    from sutra import openclaw

    home = tmp_path / "user-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / "store"))
    directory = tmp_path / "plugin"
    directory.mkdir()
    text = openclaw.render(
        python=os.environ.get("PYTHON", sys.executable),
        home=str(tmp_path / "home"),
        pythonpath=str(REPO_ROOT.parent),
    )
    (directory / "plugin.js").write_text(text, encoding="utf-8")
    return directory


def run_probe(directory: Path, expect_core: bool) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "-e", NATIVE_PROBE],
        capture_output=True, text=True, timeout=180,
        cwd=str(directory),
        env={**os.environ, "PLUGIN_PATH": str(directory / "plugin.js"),
             "EXPECT_CORE": "1" if expect_core else "0"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_native_path_answers_when_the_binding_is_present(plugin_dir):
    if not BINDING.exists():
        pytest.skip("the napi binding is not built in this checkout")
    shutil.copy2(BINDING, plugin_dir / "sutra_node.node")
    assert run_probe(plugin_dir, expect_core=True)["core"] is True


def test_the_subprocess_path_is_used_when_the_binding_is_absent(plugin_dir):
    assert run_probe(plugin_dir, expect_core=False)["core"] is False


def test_the_plugin_falls_back_to_the_seam_with_an_old_8arg_binding(plugin_dir):
    """An older 8-argument binding must not be called with the new settings
    block: it would silently drop them and run the old non-declining path.

    The plugin must detect the missing/short `processResultArity` and refuse
    to call `processResult`, falling back to the Python seam.
    """
    if not BINDING.exists():
        pytest.skip("the napi binding is not built in this checkout")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    # Copy the real binding into the plugin dir so loadNativeCore() finds it,
    # then delete processResultArity to simulate an old 8-argument build.
    shutil.copy2(BINDING, plugin_dir / "sutra_node.node")
    old_binding = """
const assert = require("node:assert/strict")
const plugin = require(process.env.PLUGIN_PATH)
const probe = plugin._probe
const core = probe.loadNativeCore()
assert.ok(core, "binding must load")
delete core.processResultArity
assert.equal(typeof core.processResultArity, "undefined",
             "old binding must not expose processResultArity")
;(async () => {
  const long = "The deployment failed because the database was unreachable. ".repeat(600)
  const reply = await probe.nativeCompress("bash", "native-probe", long)
  assert.equal(reply, undefined,
               "plugin must refuse to call an old 8-argument binding")
  process.stdout.write(JSON.stringify({ fallback: true }))
})()
"""
    result = subprocess.run(
        [node, "-e", old_binding],
        capture_output=True, text=True, timeout=180,
        cwd=str(plugin_dir),
        env={**os.environ, "PLUGIN_PATH": str(plugin_dir / "plugin.js")},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1])["fallback"] is True


OPENCODE_PROBE = """
import assert from "node:assert/strict"
import { Sutra } from "./plugin.mjs"

const hooks = await Sutra()
const prose = "The deployment failed because the database was unreachable. ".repeat(600)
const output = { output: prose, title: "bash", metadata: { exit: 0 } }
await hooks["tool.execute.after"]({ tool: "bash" }, output)
assert.notEqual(output.output, prose, "the payload must be rewritten")
assert.match(output.output, /\\[sutra:/)
assert.equal(output.title, "bash")
assert.equal(output.metadata.exit, 0)
process.stdout.write(JSON.stringify({ ok: true }))
"""


def test_the_opencode_plugin_rewrites_through_the_native_path(tmp_path):
    from sutra import opencode

    if not BINDING.exists():
        pytest.skip("the napi binding is not built in this checkout")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    directory = tmp_path / "oc"
    directory.mkdir()
    (directory / "plugin.mjs").write_text(
        opencode.render(python=os.environ.get("PYTHON", sys.executable),
                        home=str(tmp_path / "home")),
        encoding="utf-8",
    )
    shutil.copy2(BINDING, directory / "sutra_node.node")

    script = directory / "probe.mjs"
    script.write_text(OPENCODE_PROBE, encoding="utf-8")
    result = subprocess.run(
        [node, str(script)], capture_output=True, text=True, timeout=180,
        cwd=str(directory), env={**os.environ},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1])["ok"] is True


@pytest.mark.parametrize("enabled", [False, True])
def test_native_plugins_honor_store_consent_and_entry_size(plugin_dir, monkeypatch, enabled):
    from sutra import opencode

    if not BINDING.exists() or not shutil.which("node"):
        pytest.skip("requires the native Node binding")
    monkeypatch.setenv("SUTRA_STORE", "1" if enabled else "0")
    monkeypatch.setenv("SUTRA_STORE_MAX_ENTRY_BYTES", "1024")
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT.parent))
    # The plugin runs the binding in its worker thread, so instrument the
    # binding module itself: a wrapper records each processResult call to a
    # file shared across threads, then forwards to the real addon.
    real = plugin_dir / "real"
    real.mkdir()
    shutil.copy2(BINDING, real / "sutra_node.node")
    wrapper = plugin_dir / "sutra_node.node"
    wrapper.mkdir()
    (wrapper / "package.json").write_text(
        json.dumps({"main": "index.js", "type": "commonjs"}), encoding="utf-8")
    (wrapper / "index.js").write_text("""
const fs = require("node:fs")
const real = require("../real/sutra_node.node")
const run = real.processResult
function processResult(...args) {
  const counter = process.env.SUTRA_NATIVE_CALLS
  if (counter) fs.appendFileSync(counter, "1")
  return run(...args)
}
module.exports = Object.assign({}, real, { processResult })
""", encoding="utf-8")
    calls_file = plugin_dir / "calls.txt"
    (plugin_dir / "plugin.mjs").write_text(
        opencode.render(python=sys.executable, home=plugin_dir / "isolated"), encoding="utf-8",
    )
    script = """
import assert from "node:assert/strict"
import fs from "node:fs"
import { createRequire } from "node:module"
import { Sutra } from "./plugin.mjs"
const require = createRequire(import.meta.url)
const probe = require("./plugin.js")._probe
const text = Array.from({length:1200}, (_, i) => "worker line " + i + " sample output").join("\\n")
assert.equal(await probe.nativeCompress("bash", "", text), undefined)
const hooks = await Sutra()
const output = { output: text }
await hooks["tool.execute.after"]({ tool: "bash" }, output)
assert.doesNotMatch(output.output, /id=su_/)
const calls = fs.existsSync(process.env.SUTRA_NATIVE_CALLS)
  ? fs.readFileSync(process.env.SUTRA_NATIVE_CALLS, "utf8").length
  : 0
assert.equal(calls, process.env.SUTRA_STORE === "1" ? 2 : 0)
"""
    (plugin_dir / "limits.mjs").write_text(script, encoding="utf-8")
    result = subprocess.run(["node", "limits.mjs"], cwd=plugin_dir, capture_output=True,
                            text=True, timeout=180, check=False,
                            env={**os.environ, "SUTRA_NATIVE_CALLS": str(calls_file)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert not list(Path(os.environ["SUTRA_STORE_DIR"]).glob("su_*.txt"))
