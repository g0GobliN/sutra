"""Adversarial fail-open tests for the native binding consumers.

Each consumer drives its real hook in Node with a stub ``sutra_node.node``
on its load path, so these tests need no compiled binding. They pin the rule
that a native reply can only replace a tool result when it reports a real
change with non-empty text: an empty ``text`` with ``changed: true`` must not
erase the host's output, and an explicit ``changed: false`` decline must leave
the original text alone (or fall back to the Python seam where that is the
consumer's decline contract). They also pin the worker bridge: a stalled,
throwing or unavailable native path is abandoned within the timeout and the
hook completes through the Python fallback without throwing, and a later call
after a timeout starts a fresh worker and succeeds.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import expose_package

REPO_ROOT = Path(__file__).resolve().parent.parent
BINDING = REPO_ROOT / "rust" / "sutra-node" / "sutra_node.node"
PLUGIN_KINDS = ["openclaw", "opencode", "dsh"]

LONG = "The deployment failed because the database was unreachable. " * 600

STUB_TEMPLATE = """\
const MODE = process.env.SUTRA_STUB_MODE || "empty-changed"
function processResult(text) {
  switch (MODE) {
    case "empty-changed":
      return { text: "", changed: true, id: "su_stub" }
    case "empty-unchanged":
      return { text: "", changed: false, id: "su_stub" }
    case "changed":
      return { text: String(text).slice(0, 80), changed: true, id: "su_stub" }
    case "hang":
      for (;;) {}
    case "hang-on-marker":
      if (String(text).includes("SUTRA_HANG_NOW")) for (;;) {}
      return { text: String(text).slice(0, 80), changed: true, id: "su_stub" }
    default:
      throw new Error("unknown stub mode: " + MODE)
  }
}
const ARITY = Number(process.env.SUTRA_STUB_ARITY || "21")
module.exports = { processResult, processResultArity: () => ARITY }
"""

RUNNER = r"""
import diagnostics from "node:diagnostics_channel"
import { createRequire } from "node:module"
import { pathToFileURL } from "node:url"
import { readFileSync } from "node:fs"

const require = createRequire(import.meta.url)
const kind = process.env.KIND
const files = (process.env.INPUT_FILES || process.env.INPUT_FILE).split(",")
const texts = files.map((file) => readFileSync(file, "utf8"))
const spawns = []
diagnostics.channel("child_process").subscribe(({ process: child }) => {
  try { spawns.push([...(child.spawnargs || [])]) } catch {}
})

function say(value) {
  process.stdout.write(JSON.stringify(value) + "\n")
}

;(async () => {
  let run
  if (kind === "openclaw") {
    const plugin = require(process.env.PLUGIN_PATH)
    const handlers = {}
    plugin.register({
      api: { on: (name, fn) => { handlers[name] = fn } },
      logger: { error() {}, warn() {}, log() {} },
    })
    run = async (text) => {
      const event = { result: text, toolName: "bash" }
      await handlers["after_tool_call"](event, { sessionId: "sess" })
      return event.result
    }
  } else if (kind === "opencode") {
    const plugin = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
    const hooks = await plugin.Sutra()
    run = async (text) => {
      const output = { output: text }
      await hooks["tool.execute.after"]({ tool: "bash", sessionID: "sess" }, output)
      return output.output
    }
  } else {
    const { apply } = await import(pathToFileURL(process.env.PLUGIN_PATH).href)
    const handlers = {}
    const context = {
      on: (event, handler) => { handlers[event] = handler },
      get: () => ({ register() {} }),
      logger: { info() {}, warn() {} },
    }
    apply(context, {
      python: process.env.SUTRA_PYTHON,
      pythonPath: process.env.SUTRA_PYTHONPATH,
      home: process.env.SUTRA_HOME,
      native: true,
      minTextBytes: 8,
      timeoutMs: 10000,
    })
    run = async (text) => {
      const exec = { name: "terminal", arguments: {}, agent: { session: { id: "sess" } } }
      const kept = { kind: "accept", content: [{ type: "text", text }] }
      const answer = await handlers["tools/post-execute"](
        exec, { content: [{ type: "text", text }] }, async () => kept)
      return answer.content[0].text
    }
  }
  const results = []
  for (const text of texts) {
    const started = Date.now()
    const output = await run(text)
    results.push({ output, changed: output !== text, elapsedMs: Date.now() - started })
  }
  say({
    output: results[0].output,
    changed: results[0].changed,
    results,
    spawns,
  })
})().catch((error) => {
  process.stderr.write(String(error?.stack || error))
  process.exit(1)
})
"""


def _write_stub(plugin_dir: Path) -> None:
    stub = plugin_dir / "sutra_node.node"
    stub.mkdir(parents=True, exist_ok=True)
    (stub / "package.json").write_text(
        json.dumps({"main": "index.js", "type": "commonjs"}), encoding="utf-8")
    (stub / "index.js").write_text(STUB_TEMPLATE, encoding="utf-8")


def _library(tmp_path: Path) -> Path:
    exposed = tmp_path / "lib" / "sutra"
    if not exposed.exists():
        expose_package(exposed)
    return exposed.parent


def _render_plugin(tmp_path: Path, kind: str, library: Path, home: Path,
                   *, real_binding: bool = False) -> Path:
    from sutra import openclaw, opencode

    plugin_dir = tmp_path / f"plugin-{kind}"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    if kind == "openclaw":
        text = openclaw.render(python=sys.executable, home=str(home),
                               pythonpath=str(library))
        path = plugin_dir / "plugin.js"
    elif kind == "opencode":
        text = opencode.render(python=sys.executable, home=str(home))
        path = plugin_dir / "plugin.mjs"
    else:
        text = (REPO_ROOT / "dsh_host_index.js").read_text(encoding="utf-8")
        path = plugin_dir / "index.js"
        (plugin_dir / "package.json").write_text(
            json.dumps({"type": "module"}), encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    if real_binding:
        shutil.copy2(BINDING, plugin_dir / "sutra_node.node")
    else:
        _write_stub(plugin_dir)
    return path


def _run_hook(tmp_path: Path, kind: str, mode: str, *, text: str = LONG,
              python: str | None = None, texts: list[str] | None = None,
              extra_env: dict[str, str] | None = None,
              timeout: float = 90, real_binding: bool = False):
    if real_binding and not BINDING.exists():
        pytest.skip("the napi binding is not built in this checkout")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    library = _library(tmp_path)
    home = tmp_path / f"home-{kind}"
    home.mkdir(parents=True, exist_ok=True)
    plugin = _render_plugin(tmp_path, kind, library, home,
                            real_binding=real_binding)
    runner = tmp_path / "runner.mjs"
    runner.write_text(RUNNER, encoding="utf-8")
    input_files = []
    for index, value in enumerate(texts if texts is not None else [text]):
        input_file = tmp_path / f"input-{index}.txt"
        input_file.write_text(value, encoding="utf-8")
        input_files.append(str(input_file))
    env = {
        **os.environ,
        "KIND": kind,
        "PLUGIN_PATH": str(plugin),
        "INPUT_FILES": ",".join(input_files),
        "SUTRA_STUB_MODE": mode,
        "PYTHONPATH": str(library),
        "SUTRA_PYTHON": python or sys.executable,
        "SUTRA_PYTHONPATH": str(library),
        "SUTRA_HOME": str(home),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    if extra_env:
        env.update(extra_env)
    finished = subprocess.run(
        [node, str(runner)], capture_output=True, timeout=timeout,
        cwd=str(tmp_path), env=env,
    )
    stdout = finished.stdout.decode("utf-8")
    stderr = finished.stderr.decode("utf-8")
    assert finished.returncode == 0, stdout + stderr
    return json.loads(stdout.strip().splitlines()[-1])


def _engine_output(tmp_path: Path, kind: str, text: str) -> str:
    library = _library(tmp_path)
    home = tmp_path / f"home-{kind}"
    env = {
        **os.environ,
        "PYTHONPATH": str(library),
        "HERMES_HOME": str(home),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    if kind == "dsh":
        env["SUTRA_STORE_DIR"] = str(home / "store")
    finished = subprocess.run(
        [sys.executable, "-m", "sutra.cli", "compress", "--tool", "bash",
         "--session-id", "sess"],
        input=text.encode("utf-8"), capture_output=True, timeout=60, env=env,
    )
    assert finished.returncode == 0, finished.stderr.decode("utf-8")
    return json.loads(finished.stdout.decode("utf-8"))["output"]


def _compression_spawns(report: dict) -> list[list[str]]:
    return [
        args for args in report.get("spawns", [])
        if any("compress" in arg or "process-result" in arg for arg in args)
    ]


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_stub_binding_answers_the_native_path(tmp_path, kind):
    report = _run_hook(tmp_path, kind, "changed")
    assert report["changed"] is True
    assert report["output"] == LONG[:80]
    assert _compression_spawns(report) == [], "native success must not spawn Python"


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_old_arity_binding_falls_back_to_python_encrypted_store(tmp_path, kind):
    report = _run_hook(tmp_path, kind, "changed",
                       extra_env={"SUTRA_STUB_ARITY": "20"})
    assert report["changed"] is True
    assert report["output"] == _engine_output(tmp_path, kind, LONG)
    stored = list(tmp_path.rglob("su_*.txt"))
    assert stored, "the Python fallback must retain the original"
    assert all(LONG.encode() not in path.read_bytes() for path in stored)


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_empty_text_with_changed_true_falls_back_and_never_erases(tmp_path, kind):
    report = _run_hook(tmp_path, kind, "empty-changed")
    assert report["output"] != "", f"{kind}: empty rewrite erased the tool output"
    assert report["changed"] is True
    assert report["output"] == _engine_output(tmp_path, kind, LONG)


@pytest.mark.parametrize("kind", ["openclaw", "opencode"])
def test_empty_text_with_changed_false_keeps_original_untouched(tmp_path, kind):
    report = _run_hook(tmp_path, kind, "empty-unchanged")
    assert report["changed"] is False
    assert report["output"] == LONG


def test_dsh_empty_text_with_changed_false_falls_back_safely(tmp_path):
    report = _run_hook(tmp_path, "dsh", "empty-unchanged")
    assert report["output"] != ""
    assert report["output"] == _engine_output(tmp_path, "dsh", LONG)


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_real_native_binding_answers_without_python_compress(tmp_path, kind):
    report = _run_hook(tmp_path, kind, "changed", real_binding=True)
    assert report["changed"] is True
    assert report["output"] == _engine_output(tmp_path, kind, LONG)
    assert _compression_spawns(report) == []


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_hanging_native_call_times_out_and_falls_back(tmp_path, kind):
    started = time.monotonic()
    report = _run_hook(tmp_path, kind, "hang", timeout=20)
    elapsed = time.monotonic() - started
    # The hook itself is bounded by NATIVE_TIMEOUT_MS plus the Python fallback;
    # plugin startup (the DSH readiness probe) is measured separately.
    assert report["results"][0]["elapsedMs"] < 4500, (
        f"{kind}: hook blocked for {report['results'][0]['elapsedMs']}ms "
        "on a stalled binding"
    )
    assert elapsed < 15.0
    assert report["output"] == _engine_output(tmp_path, kind, LONG)


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_timeout_cleanup_allows_a_subsequent_native_call(tmp_path, kind):
    report = _run_hook(
        tmp_path, kind, "hang-on-marker",
        texts=["SUTRA_HANG_NOW\n" + LONG, LONG], timeout=20,
    )
    assert report["results"][0]["output"] != "SUTRA_HANG_NOW\n" + LONG
    assert report["results"][1]["changed"] is True
    assert report["results"][1]["output"] == LONG[:80]


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_worker_call_error_falls_back_to_python(tmp_path, kind):
    report = _run_hook(tmp_path, kind, "throws")
    assert report["output"] == _engine_output(tmp_path, kind, LONG)
    assert report["changed"] is True


PRELOAD_NO_WORKERS = """\
const Module = require("node:module")
const load = Module._load
Module._load = function (request, parent, isMain) {
  if (request === "node:worker_threads" || request === "worker_threads") {
    throw new Error("worker_threads disabled for test")
  }
  return load.apply(this, arguments)
}
"""


@pytest.mark.parametrize("kind", PLUGIN_KINDS)
def test_missing_worker_threads_falls_back_to_python(tmp_path, kind):
    preload = tmp_path / "no-worker-threads.cjs"
    preload.write_text(PRELOAD_NO_WORKERS, encoding="utf-8")
    previous = os.environ.get("NODE_OPTIONS", "").strip()
    options = f"{previous} --require {preload}".strip()
    report = _run_hook(tmp_path, kind, "changed",
                       extra_env={"NODE_OPTIONS": options})
    assert report["changed"] is True
    assert report["output"] == _engine_output(tmp_path, kind, LONG)
