"""The DeepSeek Harness bundle, driven the way the harness drives it.

The Python seam is covered by `tests/test_calls.py`; what these tests prove is
the wiring in `dsh_host_index.js`: that the `tools/post-execute` stage replaces
the text the model would read and quotes a recovery id the store can answer,
that `tools/pre-execute` denies a repeat of the same read and lets every other
tool through to the host's own decision, and that an interpreter the plugin
cannot start leaves both stages untouched. The bundle is loaded from a package
directory shaped like the one `dsh.py` installs, so the module type and the
import form are the host's, not the repository's.
"""

import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

from conftest import expose_package, plugin_module

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed")


CLUE = "CLUE: dsh-plugin-token-4A"


ID_RE = re.compile(r"su_[0-9a-f]{32}")


def _normalized(value: str) -> str:
    return ID_RE.sub("su_<id>", value)


def store_from_home(home):
    from sutra import store as store_module
    import os
    previous = os.environ.get("SUTRA_STORE_DIR")
    os.environ["SUTRA_STORE_DIR"] = str(Path(home) / "store")
    try:
        cfg = store_module.StoreConfig.from_env()
    finally:
        if previous is None:
            os.environ.pop("SUTRA_STORE_DIR", None)
        else:
            os.environ["SUTRA_STORE_DIR"] = previous
    return store_module.Store(cfg)


def _prose_payload() -> str:
    return (
        "Note that this is due to the fact that it is cold. "
        "In order to make the change, you must first run the build. "
        "The build is slow and it takes a long time. "
    ) * 700


def _rewrite_prose(tmp_path, text, *, mode=None, env_extra=None):
    root = Path(tempfile.mkdtemp(prefix="dsh-run-", dir=tmp_path))
    home = root / "home"
    body = (
        "const exec = { name: 'read_file', arguments: { path: 'notes.txt' },"
        " agent: { session: { id: 'mode-session' } } }\n"
        f"const text = {json.dumps(text)}\n"
        "const decision = { kind: 'accept' }\n"
        "const kept = { ...decision, content: [{ type: 'text', text }] }\n"
        "const answer = await handlers['tools/post-execute'](\n"
        "  exec, { content: [{ type: 'text', text }] }, async () => kept)\n"
        "const out = answer.content[0].text\n"
        "const match = out.match(/id=(su_[0-9a-f]{32})/)\n"
        "say({ changed: out !== text, marker: out.includes('[sutra:'), out,\n"
        "  id: match ? match[1] : '' })\n"
    )
    finished = _run(root, home, body, mode=mode, env_extra=env_extra)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    store = home / "store"
    report["store_entries"] = (
        len(list(store.glob("su_*.txt"))) if store.exists() else 0)
    return report


def _payload() -> str:
    """A JSON-lines result big enough for the engine to compress.

    The engine leaves a result alone when trimming cannot pay for the marker,
    so the size matters: at this length it rewrites the text and stores the
    original under a recovery id.
    """
    rows = [
        {"id": index, "name": f"item-{index}", "status": "ok",
         "note": "the same padding every row carries"}
        for index in range(1200)
    ]
    rows[600]["note"] = CLUE
    return "\n".join(json.dumps(row) for row in rows)


def _source_bundle() -> str:
    """The repository's bundle, with a message that says what is missing."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    bundle = os.path.join(root, "dsh_host_index.js")
    if not os.path.isfile(bundle):
        pytest.fail(f"the harness bundle is missing: {bundle}")
    return bundle


def _library(tmp_path):
    """The directory a child interpreter needs on PYTHONPATH to import sutra."""
    exposed = tmp_path / "lib" / "sutra"
    if not exposed.exists():
        exposed = expose_package(exposed)
    return exposed.parent


def _bundle(tmp_path):
    """A package directory shaped like the installed bundle."""
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "package.json").write_text(json.dumps({"type": "module"}),
                                      encoding="utf-8")
    shutil.copy(_source_bundle(), root / "index.js")
    return root


def _run(tmp_path, home, body, *, python=None, native=False, mode="balanced",
         env_extra=None, omit_home=False):
    """Load the bundle under a stub host and run one scenario in it."""
    node = shutil.which("node")
    bundle = _bundle(tmp_path)
    if native:
        binding = Path(_source_bundle()).parent / "rust" / "sutra-node" / "sutra_node.node"
        if not binding.is_file():
            pytest.skip("requires the compiled Node binding")
        shutil.copyfile(binding, bundle / binding.name)
    library = _library(tmp_path)
    script = tmp_path / "scenario.mjs"
    mode_line = f"  mode: {json.dumps(mode)},\n" if mode is not None else ""
    home_line = "" if omit_home else f"  home: {json.dumps(str(home))},\n"
    script.write_text(
        "import { pathToFileURL } from 'node:url'\n"
        "const { apply } = await import(pathToFileURL(process.env.SUTRA_BUNDLE).href)\n"
        "\n"
        "function say(value) { return process.stdout.write(JSON.stringify(value) + '\\n') }\n"
        "const handlers = {}\n"
        "const mcpRegistrations = []\n"
        "const context = {\n"
        "  on: (event, handler) => { handlers[event] = handler },\n"
        "  get: () => ({ register: (name, options) => { mcpRegistrations.push({ name, options }) } }),\n"
        "  logger: { info: () => {}, warn: () => {} },\n"
        "}\n"
        "apply(context, {\n"
        f"  python: {json.dumps(python or sys.executable)},\n"
        f"  pythonPath: {json.dumps(str(library))},\n"
        + home_line
        + mode_line +
        f"  native: {json.dumps(native)},\n"
        "  minTextBytes: 8,\n"
        "})\n"
        "for (const name of ['tools/post-execute', 'tools/pre-execute']) {\n"
        "  if (typeof handlers[name] !== 'function') {\n"
        "    process.stderr.write('the bundle did not register ' + name"
        " + '; it registered ' + Object.keys(handlers).join(', '))\n"
        "    process.exit(3)\n"
        "  }\n"
        "}\n"
        "\n"
        + body,
        encoding="utf-8")
    env = dict(os.environ)
    for name in ("SUTRA_MODE", "SUTRA_MODE_FILE", "SUTRA_SEARCH", "DSH_HOME"):
        env.pop(name, None)
    env.update(PYTHONPATH=str(library),
               SUTRA_BUNDLE=str(bundle / "index.js"),
               SUTRA_STORE_DIR=str(home / "store"))
    if env_extra:
        for name, value in env_extra.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
    return subprocess.run([node, str(script)], capture_output=True, text=True,
                          timeout=180, cwd=str(tmp_path), env=env)


def test_the_result_stage_replaces_the_text_and_the_store_keeps_the_original(
        tmp_path, monkeypatch):
    home = tmp_path / "home"
    source = tmp_path / "rows.jsonl"
    payload = _payload()
    source.write_text(payload, encoding="utf-8")
    body = (
        "const exec = { name: 'read_file', arguments: { path: "
        f"{json.dumps(str(source))}" + " }, agent: { session: { id: 's1' } } }\n"
        f"const text = {json.dumps(payload)}\n"
        "const decision = { kind: 'accept' }\n"
        "const kept = { ...decision, content: [{ type: 'text', text }] }\n"
        "const answer = await handlers['tools/post-execute'](\n"
        "  exec, { content: [{ type: 'text', text }] }, async () => kept)\n"
        "const rewritten = answer.content[0].text\n"
        "const match = rewritten.match(/id=(su_[0-9a-f]{32})/)\n"
        "say({\n"
        "  kind: answer.kind,\n"
        "  changed: rewritten !== text,\n"
        "  marker: rewritten.includes('[sutra:'),\n"
        "  id: match ? match[1] : '',\n"
        "})\n"
    )
    finished = _run(tmp_path, home, body)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])

    assert report["kind"] == "accept", "the stage keeps the host's decision"
    assert report["changed"] is True, "the text the model reads must be smaller"
    assert report["marker"] is True
    assert report["id"], "the marker must quote a recovery id"

    # The store is the authority on recovery: the CLI pages its answer for a
    # model's window, the stored bytes are whole.
    # The plugin points its children at <home>/store (dsh_host_index.js:47),
    # which is what this lookup reads.
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / "store"))
    store = plugin_module("store")
    keeper = store.store_from_env()
    found = keeper.get(report["id"])
    assert found.status == "ok", f"the id the marker quotes must resolve: {found.status}"
    assert found.entry is not None
    recovered = keeper.read_bytes(found.entry).decode("utf-8")
    assert recovered == payload, "recovery must be byte-identical to the original"
    assert CLUE in recovered, "no detail may be lost in the rewrite"

    asked = subprocess.run(
        [sys.executable, "-m", "sutra.cli", "restore", "--id", report["id"],
         "--session-id", "s1"],
        capture_output=True, text=True, timeout=60,
        env=dict(os.environ, PYTHONPATH=str(_library(tmp_path)),
                 SUTRA_STORE_DIR=str(home / "store")))
    assert asked.returncode == 0, asked.stderr
    assert json.loads(asked.stdout)["status"] == "ok", "the agent's own path works"


def test_bundle_opts_its_mcp_server_into_unscoped_recovery(tmp_path):
    """MCP stdio has no per-call session id; the bundle opts that process in."""
    home = tmp_path / "home"
    body = "say({ registrations: mcpRegistrations })\n"
    finished = _run(tmp_path, home, body)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    assert len(report["registrations"]) == 1
    registration = report["registrations"][0]
    assert registration["name"] == "sutra"
    assert registration["options"]["env"]["SUTRA_RESTORE_UNSCOPED"] == "1"


def test_the_seam_denies_a_repeated_read_and_lets_a_write_through(tmp_path):
    home = tmp_path / "home"
    source = tmp_path / "rows.jsonl"
    source.write_text(_payload(), encoding="utf-8")
    body = (
        "const exec = { name: 'read_file', arguments: { path: "
        f"{json.dumps(str(source))}" + " }, agent: { session: { id: 's1' } } }\n"
        "const decision = { kind: 'allow' }\n"
        "const downstream = async () => decision\n"
        "const result = { content: [{ type: 'text', text: "
        f"{json.dumps(_payload())}" + " }] }\n"
        "await handlers['tools/post-execute'](exec, result, async () => (\n"
        "  { kind: 'accept', content: result.content }))\n"
        "const repeat = await handlers['tools/pre-execute'](exec, downstream)\n"
        "const write = await handlers['tools/pre-execute'](\n"
        "  { ...exec, name: 'write_file' }, downstream)\n"
        "say({\n"
        "  repeat: repeat.kind,\n"
        "  reason: typeof repeat.reason === 'string' ? repeat.reason : '',\n"
        "  write: write.kind,\n"
        "})\n"
    )
    finished = _run(tmp_path, home, body)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])

    assert report["repeat"] == "deny", "a stored read must not run twice"
    assert "sutra_restore" in report["reason"]
    assert report["write"] == "allow", "a write must reach the host's decision"


def test_an_interpreter_that_cannot_start_leaves_both_stages_alone(tmp_path):
    home = tmp_path / "home"
    body = (
        "const exec = { name: 'read_file', arguments: { path: 'rows.jsonl' },"
        " agent: { session: { id: 's1' } } }\n"
        "const kept = { kind: 'accept', content: [{ type: 'text', text: 'x' }] }\n"
        "const after = await handlers['tools/post-execute'](\n"
        "  exec, { content: [{ type: 'text', text: 'x' }] }, async () => kept)\n"
        "const before = await handlers['tools/pre-execute'](\n"
        "  exec, async () => ({ kind: 'allow' }))\n"
        "say({ after: after.content[0].text,\n"
        "  before: before.kind })\n"
    )
    finished = _run(tmp_path, home, body, python=str(tmp_path / "no-python"))

    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    assert report["after"] == "x", "an unreachable seam must not edit the result"
    assert report["before"] == "allow", "an unreachable seam must not block a call"

@pytest.mark.parametrize("enabled", [True, False])
def test_native_dispatch_uses_the_profile_store_and_respects_storage_settings(
        tmp_path, monkeypatch, enabled):
    home = tmp_path / "isolated"
    monkeypatch.setenv("SUTRA_STORE", "1" if enabled else "0")
    body = """
import diagnostics from 'node:diagnostics_channel'
const children = []
diagnostics.channel('child_process').subscribe(({process}) => children.push(process))
const text = Array.from({length: 1000}, (_, i) => 'worker ' + i + ' emitted a sample line of output').join('\\n')
const exec = {name: 'terminal', arguments: {}, agent: {session: {id: 'local'}}}
const result = {content: [{type:'text', text}]}
const post = handlers['tools/post-execute']
const decision = await post(exec, result, async () => ({kind:'accept'}))
const id = decision.content?.[0]?.text?.match(/id=(su_[0-9a-f]{32})/)?.[1]
say({id, calls: children.map(child => child.spawnargs[3]), text})
"""
    finished = _run(tmp_path, home, body, native=True)
    assert finished.returncode == 0, finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    if enabled:
        assert report["calls"] == ["config"]
        data = home / "store" / (report["id"] + ".txt")
        assert report["text"].encode() not in data.read_bytes()
        from_store = store_from_home(home)
        found = from_store.get(report["id"])
        assert found.status == "ok" and found.entry is not None
        assert from_store.read_bytes(found.entry) == report["text"].encode()
    else:
        assert report["calls"] == ["config", "process-result"]
        assert "id" not in report
        assert not list((home / "store").glob("su_*.txt"))


def test_environment_and_mode_file_resolve_live_without_a_baked_mode(tmp_path):
    """The bundle carries no default mode; SUTRA_MODE and the mode file choose."""
    prose = _prose_payload()
    missing = tmp_path / "missing-mode"
    mode_file = tmp_path / "mode"
    mode_file.write_text("off\n", encoding="utf-8")

    env_off = _rewrite_prose(
        tmp_path, prose,
        env_extra={"SUTRA_MODE": "off", "SUTRA_MODE_FILE": str(missing)})
    file_off = _rewrite_prose(
        tmp_path, prose,
        env_extra={"SUTRA_MODE_FILE": str(mode_file)})
    default = _rewrite_prose(
        tmp_path, prose,
        env_extra={"SUTRA_MODE_FILE": str(missing)})

    assert default["changed"] is True
    assert default["marker"] is True
    assert default["id"]
    assert default["store_entries"] > 0
    for report in (env_off, file_off):
        assert report["changed"] is False
        assert report["marker"] is False
        assert report["id"] == ""
        assert report["out"] == prose
        assert report["store_entries"] == 0
    assert _normalized(env_off["out"]) == _normalized(file_off["out"]), (
        "the mode file must resolve to the same output as the equivalent env")
    assert len(env_off["out"]) > len(default["out"]) * 2, (
        "off mode must leave the full payload untouched")


def test_plugin_picks_up_a_mode_file_switch_without_restart(tmp_path):
    mode_file = tmp_path / "mode"
    mode_file.write_text("balanced\n", encoding="utf-8")
    prose = _prose_payload()
    home = tmp_path / "home"
    body = (
        "const fs = await import('node:fs')\n"
        f"const modeFile = {json.dumps(str(mode_file))}\n"
        f"const prose = {json.dumps(prose)}\n"
        "const run = async () => {\n"
        "  const exec = { name: 'read_file', arguments: { path: 'notes.txt' },"
        " agent: { session: { id: 'switch' } } }\n"
        "  const kept = { kind: 'accept', content: [{ type: 'text', text: prose }] }\n"
        "  const answer = await handlers['tools/post-execute'](\n"
        "    exec, { content: [{ type: 'text', text: prose }] }, async () => kept)\n"
        "  return answer.content[0].text\n"
        "}\n"
        "const first = await run()\n"
        "if (first === prose || !first.includes('[sutra:')) throw new Error('first')\n"
        "fs.writeFileSync(modeFile, 'off\\n')\n"
        "const second = await run()\n"
        "if (second !== prose) throw new Error('second')\n"
        "fs.writeFileSync(modeFile, 'balanced\\n')\n"
        "const third = await run()\n"
        "if (third === prose || !third.includes('[sutra:')) throw new Error('third')\n"
        "say({ ok: true })\n"
    )
    finished = _run(tmp_path, home, body, mode=None,
                    env_extra={"SUTRA_MODE_FILE": str(mode_file)})
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert json.loads(finished.stdout.strip().splitlines()[-1]) == {"ok": True}


def test_explicit_bundle_mode_wins_over_environment_and_mode_file(tmp_path):
    mode_file = tmp_path / "mode"
    mode_file.write_text("off\n", encoding="utf-8")
    explicit = _rewrite_prose(
        tmp_path, _prose_payload(), mode="balanced",
        env_extra={"SUTRA_MODE": "off", "SUTRA_MODE_FILE": str(mode_file)})
    assert explicit["changed"] is True
    assert explicit["marker"] is True
    assert len(explicit["out"]) < 5000, "the explicit balanced config must win"


def test_invalid_or_missing_mode_config_falls_back_safely(tmp_path):
    prose = _prose_payload()
    missing = tmp_path / "missing-mode"
    invalid_file = tmp_path / "invalid-mode"
    invalid_file.write_text("not-a-mode\n", encoding="utf-8")

    baseline = _rewrite_prose(
        tmp_path, prose, env_extra={"SUTRA_MODE_FILE": str(missing)})
    bad_file = _rewrite_prose(
        tmp_path, prose, env_extra={"SUTRA_MODE_FILE": str(invalid_file)})
    bad_config = _rewrite_prose(
        tmp_path, prose, mode="not-a-mode",
        env_extra={"SUTRA_MODE_FILE": str(missing)})

    for report in (baseline, bad_file, bad_config):
        assert report["changed"] is True, "the seam must keep optimizing"
        assert report["marker"] is True
        assert report["id"]
    expected = _normalized(baseline["out"])
    assert _normalized(bad_file["out"]) == expected
    assert _normalized(bad_config["out"]) == expected

def _home_scenario_body():
    return (
        "say({ registrations: mcpRegistrations })\n"
    )


def test_default_home_follows_dsh_home_and_keeps_store_and_stats_together(
        tmp_path):
    """A non-default DSH_HOME must place the store and stats where doctor reads."""
    real_home = tmp_path / "home"
    dsh_home = tmp_path / "custom-dsh"
    payload = _payload()
    body = (
        "const exec = { name: 'read_file', arguments: { path: 'rows.jsonl' },"
        " agent: { session: { id: 's-dsh-home' } } }\n"
        f"const text = {json.dumps(payload)}\n"
        "const kept = { kind: 'accept', content: [{ type: 'text', text }] }\n"
        "const answer = await handlers['tools/post-execute'](\n"
        "  exec, { content: [{ type: 'text', text }] }, async () => kept)\n"
        "const rewritten = answer.content[0].text\n"
        "const match = rewritten.match(/id=(su_[0-9a-f]{32})/)\n"
        "say({ registrations: mcpRegistrations, id: match ? match[1] : '' })\n"
    )
    finished = _run(tmp_path, tmp_path / "unused-home", body, omit_home=True,
                    env_extra={"HOME": str(real_home),
                               "USERPROFILE": str(real_home),
                               "DSH_HOME": str(dsh_home)})
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    assert report["id"]

    expected_home = dsh_home / "sutra"
    assert (expected_home / "store" / f"{report['id']}.txt").is_file()
    assert (expected_home / "stats.jsonl").is_file()
    assert not (real_home / ".dsh" / "sutra").exists()
    registration = report["registrations"][0]["options"]
    assert registration["env"]["SUTRA_STORE_DIR"] == str(expected_home / "store")
    assert registration["env"]["SUTRA_STATS_FILE"] == str(expected_home / "stats.jsonl")
    assert registration["env"]["SUTRA_HOST"] == "dsh"
    rows = [json.loads(line) for line in
            (expected_home / "stats.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert rows and rows[-1]["host"] == "dsh"
    keeper = store_from_home(expected_home)
    found = keeper.get(report["id"])
    assert found.status == "ok" and found.entry is not None
    assert keeper.read_bytes(found.entry).decode("utf-8") == payload


@pytest.mark.parametrize("dsh_home,expected", [
    ("~/custom-dsh/", "custom-dsh"),
    ("", ".dsh"),
    (None, ".dsh"),
])
def test_default_home_expands_tilde_trailing_slash_and_falls_back(
        tmp_path, dsh_home, expected):
    home = tmp_path / "home"
    finished = _run(tmp_path, tmp_path / "unused-home", _home_scenario_body(),
                    omit_home=True,
                    env_extra={"HOME": str(home), "USERPROFILE": str(home),
                               "DSH_HOME": dsh_home})
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    base = home / expected / "sutra"
    env = report["registrations"][0]["options"]["env"]
    assert env["SUTRA_STORE_DIR"] == str(base / "store")
    assert env["SUTRA_STATS_FILE"] == str(base / "stats.jsonl")


def test_explicit_bundle_home_wins_over_dsh_home(tmp_path):
    explicit = tmp_path / "explicit"
    finished = _run(tmp_path, explicit, _home_scenario_body(),
                    env_extra={"HOME": str(tmp_path / "home"),
                               "USERPROFILE": str(tmp_path / "home"),
                               "DSH_HOME": str(tmp_path / "other-dsh")})
    assert finished.returncode == 0, finished.stdout + finished.stderr
    report = json.loads(finished.stdout.strip().splitlines()[-1])
    env = report["registrations"][0]["options"]["env"]
    assert env["SUTRA_STORE_DIR"] == str(explicit / "store")
    assert env["SUTRA_STATS_FILE"] == str(explicit / "stats.jsonl")

