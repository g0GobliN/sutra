"""Tests for the A/B runner's host seam: dispatch, DSH command building, the
profile-based arm mapping, usage parsed from the harness' own session store, and
the OpenCode adapter (plugin-array arm, SQLite usage, part-level evidence).

Hermetic checks use deterministic fixtures, no ``dsh`` or ``hermes`` binary, and every
fixture is written under ``tmp_path``. The usage fixture is a two-step
``assistant/message`` store compressed with ``zstandard`` when that module is
installed, otherwise with the ``zstd`` CLI (``/usr/bin/zstd`` on this box). When
neither is available the same parser is exercised on the uncompressed
``.jsonl`` the store reader also accepts, rather than skipping the summation.
"""

from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "sutra_ab_hosts_run", ROOT / "scripts" / "ab" / "run.py")
run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run)

dsh = run.host_module("dsh")
hermes = run.host_module("hermes")

SEAM = ("state", "planned_state", "describe", "matches", "arm_commands",
        "command", "session_id", "usage", "tool_calls", "evidence",
        "USAGE_SOURCE", "session_store_hint", "unknown_hint", "mismatch_hint")

ZSTD = "/usr/bin/zstd" if os.path.exists("/usr/bin/zstd") else shutil.which("zstd")


def zstandard_module():
    try:
        import zstandard
    except ImportError:
        return None
    return zstandard


def write_store(root: pathlib.Path, session: str, text: str,
                group: str = "--tmp-work--") -> pathlib.Path:
    """One session store in the layout the harness writes, compressed if possible."""
    directory = root / "sessions" / group / session
    directory.mkdir(parents=True, exist_ok=True)
    plain = directory / "session.v4.jsonl"
    plain.write_text(text, encoding="utf-8")
    module = zstandard_module()
    if module is None and ZSTD is None:
        return plain
    packed = directory / "session.v4.jsonl.zstd"
    if module is not None:
        packed.write_bytes(module.ZstdCompressor().compress(plain.read_bytes()))
    else:
        subprocess.run([ZSTD, "-q", "-f", str(plain), "-o", str(packed)],
                       check=True)
    plain.unlink()
    return packed


def assistant(input_tokens: int, output_tokens: int, cache_read: int,
              model: str = "deepseek/deepseek-v4.1-flash") -> str:
    """One ``assistant/message`` event with per-step delta usage.

    The store's ``totalTokens`` is that step's three prompt buckets plus its
    output, as observed in a real store; the adapter derives prompt totals from
    the buckets instead of summing this field.
    """
    return json.dumps({"type": "assistant/message", "data": {
        "usage": {"inputTokens": input_tokens, "outputTokens": output_tokens,
                  "totalTokens": input_tokens + cache_read + output_tokens,
                  "cacheReadTokens": cache_read},
        "message": {"source": {"model": model}}}})


def args(**overrides) -> argparse.Namespace:
    base = {"host": "dsh", "arm": "on", "dsh_home": None,
            "dsh_profile_on": None, "dsh_profile_off": None}
    base.update(overrides)
    return argparse.Namespace(**base)


def write_profiles(root: pathlib.Path) -> None:
    """The two real arms: control loads no sutra bundle, treatment links it."""
    control = root / "profiles" / "sutra-control"
    control.mkdir(parents=True)
    (control / "package.json").write_text(json.dumps({
        "name": "dsh-profile-sutra-control",
        "dependencies": {},
        "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base",
                                        "@deepseek-ai/dsh-headless"]}},
    }), encoding="utf-8")
    verify = root / "profiles" / "sutra-verify"
    verify.mkdir(parents=True)
    (verify / "package.json").write_text(json.dumps({
        "name": "dsh-profile-sutra-verify",
        "dependencies": {"dsh-sutra-host": "link:/tmp/sutra-bundle"},
        "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base",
                                        "@deepseek-ai/dsh-headless",
                                        "dsh-sutra-host"]}},
    }), encoding="utf-8")


# --- the seam ---------------------------------------------------------------

def test_every_host_exposes_the_same_seam():
    assert set(run.HOSTS) == {"hermes", "dsh", "opencode"}
    for name in run.HOSTS:
        module = run.host_module(name)
        for attribute in SEAM:
            assert hasattr(module, attribute), (name, attribute)
        assert module.NAME in run.HOSTS
    # The runner treats this hook as optional (getattr), and only DSH has a
    # note to print: Hermes has no equivalent pre-flight caveat.
    assert callable(dsh.dry_run_note)


def test_an_unknown_host_aborts_before_any_session():
    with pytest.raises(SystemExit) as raised:
        run.host_module("no-such-host")
    assert "unknown host" in str(raised.value)


def test_dsh_builds_profile_then_headless_and_quotes_nothing_itself():
    build = dsh.command("say hi", pathlib.Path("/tmp/w"), args(), "on")
    assert build == ["dsh", "--profile", "sutra-verify", "headless", "say hi"]
    control = dsh.command("say hi", pathlib.Path("/tmp/w"), args(), "off")
    assert control == ["dsh", "--profile", "sutra-control", "headless", "say hi"]


def test_dsh_profile_names_can_be_overridden_per_run():
    build = dsh.command("t", pathlib.Path("/tmp/w"),
                        args(dsh_profile_on="mine"), "on")
    assert build[1:3] == ["--profile", "mine"]


# --- the arm is a profile ---------------------------------------------------

def test_dsh_arm_is_read_from_the_profile_manifest(tmp_path):
    write_profiles(tmp_path)
    build = args(dsh_home=str(tmp_path))

    state_on = dsh.state("on", build)
    assert state_on["profile"] == "sutra-verify"
    assert state_on["sutra_enabled"] is True
    assert state_on["link"] == "link:/tmp/sutra-bundle"
    assert dsh.matches(state_on, "on") is True
    assert dsh.matches(state_on, "off") is False
    assert "loads dsh-sutra-host=True" in dsh.describe(state_on)
    # state() and command() resolve the profile through the same function, so
    # the state describes the profile that would actually be launched.
    assert state_on["profile"] == dsh.command(
        "t", pathlib.Path("/tmp/w"), build, "on")[2]

    state_off = dsh.state("off", build)
    assert state_off["profile"] == "sutra-control"
    assert state_off["sutra_enabled"] is False
    assert dsh.matches(state_off, "off") is True
    assert dsh.matches(state_off, "on") is False
    assert dsh.planned_state("on", build) == state_on


def test_dsh_arm_reads_the_installed_bundle_list_without_a_dependency(tmp_path):
    profile = tmp_path / "profiles" / "bundles-only"
    profile.mkdir(parents=True)
    (profile / "package.json").write_text(json.dumps({
        "name": "bundles-only",
        "dependencies": {},
        "dsh": {"profile": {"bundles": ["dsh-sutra-host"]}},
    }), encoding="utf-8")
    state = dsh.state(
        "on", args(dsh_home=str(tmp_path), dsh_profile_on="bundles-only"))
    assert state["sutra_enabled"] is True
    assert dsh.matches(state, "on") is True


def test_dsh_arm_is_unknown_when_the_profile_is_missing(tmp_path):
    state = dsh.state("on", args(dsh_home=str(tmp_path)))
    assert state["sutra_enabled"] is None
    assert dsh.matches(state, "on") is None
    assert "ABORT: could not read the harness profile" in dsh.unknown_hint(state)
    assert "--dsh-profile-on" in dsh.unknown_hint(state)


# --- usage from the session store ------------------------------------------

def test_dsh_usage_sums_the_provider_deltas(tmp_path):
    path = write_store(
        tmp_path, "session-a",
        assistant(11_925, 6, 1_024) + "\n" + assistant(5_000, 40, 0) + "\n")
    if ZSTD or zstandard_module() is not None:
        assert path.name == "session.v4.jsonl.zstd"
    usage = dsh.usage("session-a", args(dsh_home=str(tmp_path)))
    assert usage is not None
    total = usage["total"]
    assert total["input_tokens"] == 16_925
    assert total["output_tokens"] == 46
    assert total["cache_read_tokens"] == 1_024
    assert total["total_prompt_tokens"] == 17_949
    assert total["api_call_count"] == 2
    assert total["model"] == "deepseek/deepseek-v4.1-flash"
    assert usage["source"] == "dsh-session-store"
    assert usage["rows"] == [total]


def test_dsh_usage_is_unreported_with_a_reason_never_a_zero(tmp_path):
    build = args(dsh_home=str(tmp_path))
    missing = dsh.usage("session-absent", build)
    assert missing is None
    assert "not found" in dsh.usage_reason("session-absent", build)
    # This is exactly how the runner derives the record field.
    assert ("reported" if missing else "unreported") == "unreported"

    assert dsh.usage(None, build) is None
    assert "no session id" in dsh.usage_reason(None, build)

    write_store(tmp_path, "session-no-usage",
                json.dumps({"type": "user/message"}) + "\n")
    assert dsh.usage("session-no-usage", build) is None
    assert "no assistant/message event" in dsh.usage_reason(
        "session-no-usage", build)


def test_dsh_store_reader_accepts_the_name_the_harness_writes(tmp_path):
    path = write_store(tmp_path, "session-b", assistant(1, 1, 0) + "\n")
    assert path.name in ("session.v4.jsonl.zstd", "session.v4.jsonl")
    assert dsh.session_path("session-b", args(dsh_home=str(tmp_path))) == path


def test_dsh_session_discovery_refuses_stores_from_before_the_launch(tmp_path):
    # Every timestamp is set explicitly instead of read from the clock. A store
    # written "one second after the launch" is ambiguous on a filesystem that
    # rounds modification times, so the launch sits a minute ahead of the old
    # store and the new one a minute ahead of the launch.
    stale = time.time() - 3_600
    launched = stale + 60
    old = write_store(tmp_path, "session-old", assistant(1, 1, 0) + "\n")
    # Both files if the store is compressed: discovery looks at every
    # session file, so touching only the plain one leaves the store fresh.
    for path in old.parent.glob("session.*.jsonl*"):
        os.utime(path, (stale, stale))
    workspace = pathlib.Path("/tmp/work")
    build = args(dsh_home=str(tmp_path))
    assert dsh.session_id("", "", workspace, launched, build) is None
    new = write_store(tmp_path, "session-new", assistant(1, 1, 0) + "\n")
    # Stamped after the launch on purpose: the discovery call in the assertion
    # below has to see exactly one store newer than it, or the assertion would
    # only be restating the stale-store case.
    fresh = launched + 60
    for path in new.parent.glob("session.*.jsonl*"):
        os.utime(path, (fresh, fresh))
    found = dsh.session_id("", "", workspace, launched, build)
    assert found == "session-new"


def test_dsh_group_encoding_matches_the_harness_naming():
    # The harness names a session group after the workspace path, with the
    # separators turned into hyphens and the token fenced by two of them.
    assert dsh._encoded(pathlib.PurePosixPath("/tmp/work")) == "--tmp-work--"


def test_dsh_encoding_keeps_a_hyphenated_path_predictable():
    # A literal dash is indistinguishable from a separator under the harness'
    # naming scheme, so the pin documents the name and the discovery fallback
    # covers the collision.
    assert dsh._encoded(pathlib.PurePosixPath("/tmp/ab-run-1")) == "--tmp-ab-run-1--"


def test_dsh_session_discovery_falls_back_to_a_unique_fresh_session(tmp_path):
    workspace = pathlib.Path("/tmp/ab-run-1")
    build = args(dsh_home=str(tmp_path))
    # Pin both mtimes instead of sleeping: a fast Windows clock can give the
    # second store the same tick as the launch cutoff, which made the first
    # store look stale and turned an ambiguous pair into a unique hit.
    now = time.time()
    first = write_store(tmp_path, "session-only", assistant(1, 1, 0) + "\n",
                        group="--some-other-cwd--")
    os.utime(first, (now - 10, now - 10))
    assert dsh.session_id("", "", workspace, now - 20, build) == "session-only"
    second = write_store(tmp_path, "session-second", assistant(1, 1, 0) + "\n",
                         group="--third-cwd--")
    os.utime(second, (now - 10, now - 10))
    assert dsh.session_id("", "", workspace, now - 20, build) is None


def test_dsh_session_discovery_prefers_the_workspace_group(tmp_path):
    workspace = tmp_path / "work"
    workspace.mkdir()
    build = args(dsh_home=str(tmp_path))
    other = write_store(tmp_path, "session-other", assistant(1, 1, 0) + "\n",
                        group="--some-other-cwd--")
    # The other cwd's store is newer; the workspace's own group still wins.
    now = time.time()
    os.utime(other, (now - 1, now - 1))
    mine = write_store(tmp_path, "session-mine", assistant(1, 1, 0) + "\n",
                       group=dsh._encoded(workspace))
    assert mine.is_file()
    assert dsh.session_id("", "", workspace, now - 10, build) == "session-mine"


def test_dsh_session_id_prefers_the_json_final_event(tmp_path):
    workspace = pathlib.Path("/tmp/work")
    stdout = '{"type":"final","sessionId":"session-json-id"}'
    assert dsh.session_id(stdout, "", workspace, time.time(),
                          args(dsh_home=str(tmp_path))) == "session-json-id"


# --- tool calls and marker evidence ---------------------------------------

def test_dsh_tool_calls_and_marker_evidence(tmp_path):
    events = [
        json.dumps({"type": "tool/call", "data": {"name": "bash"}}),
        json.dumps({"type": "tool/result", "data": {"message": {"content": [
            {"type": "text", "text": "plain output"}]}}}),
        json.dumps({"type": "tool/call", "data": {"name": "sutra_restore"}}),
        json.dumps({"type": "tool/result", "data": {"message": {"content": [
            {"type": "text", "text": "[sutra: partial id=abc] kept"}]}}}),
    ]
    write_store(tmp_path, "session-c", "\n".join(events) + "\n")
    build = args(dsh_home=str(tmp_path))
    assert dsh.tool_calls("session-c", build) == 2
    evidence = dsh.evidence("session-c", build)
    assert evidence == {"tool_results": 2, "tool_results_with_marker": 1,
                        "restore_calls": 1,
                        "marker_scan": "session-jsonl-text"}
    assert dsh.tool_calls("session-absent", build) is None
    assert dsh.evidence("session-absent", build) is None


# --- the runner's dry run ---------------------------------------------------

def test_dry_run_prints_the_plan_and_runs_no_session(tmp_path):
    out = tmp_path / "results"
    published = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--host", "dsh", "--arm", "on",
         "--dry-run", "--out", str(out), "--task", "v3-canary"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert published.returncode == 0, published.stderr
    printed = published.stdout
    assert "host=dsh" in printed and "arm=on" in printed
    assert "dry run, host state not probed" in printed
    assert "arm-check:" in printed
    assert "session store:" in printed
    assert "would run dsh --profile sutra-verify headless" in printed
    records = [json.loads(line) for line in
               (out / "results-v3-on-pass1.jsonl").read_text().splitlines()]
    assert len(records) == 1
    record = records[0]
    assert record["host"] == "dsh"
    assert record["usage"] is None and record["usage_status"] == "dry-run"
    assert record["plugin_state"]["profile"] == "sutra-verify"

    control_out = tmp_path / "control"
    control = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--host", "dsh", "--arm", "off",
         "--dry-run", "--out", str(control_out), "--task", "v3-canary"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert control.returncode == 0, control.stderr
    assert "would run dsh --profile sutra-control headless" in control.stdout


def test_hermes_dry_run_still_prints_its_own_plan(tmp_path):
    out = tmp_path / "hermes"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--host", "hermes", "--dry-run",
         "--out", str(out), "--task", "v3-canary"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr
    assert "host=hermes" in proc.stdout
    assert "would run hermes chat -q" in proc.stdout
    assert "session store:" in proc.stdout


def test_hermes_helpers_are_still_importable_from_the_runner():
    # The existing runner tests call these on the runner module; the move into
    # hosts/hermes.py must not break that surface.
    for name in ("plugin_state", "session_usage", "session_request_evidence",
                 "session_sutra_evidence", "session_tool_calls"):
        assert callable(getattr(run, name))
    assert run.SESSION_RE.pattern == r"(?:session_id|Session):\s+(\S+)"
    assert run.HOST_PROBE_TIMEOUT_S == 120.0


# --- OpenCode: the arm is a plugin entry, usage is an SQLite store ----------

opencode = run.host_module("opencode")


def oc_args(**overrides) -> argparse.Namespace:
    base = {"host": "opencode", "arm": "on",
            "opencode_config": None, "opencode_db": None,
            "opencode_model": None, "opencode_stats": None}
    base.update(overrides)
    return argparse.Namespace(**base)


def write_oc_config(root: pathlib.Path, plugins=None, comments: bool = False,
                    trailing_comma: bool = False) -> pathlib.Path:
    """An OpenCode config in the shape the CLI writes, optionally JSONC."""
    body = ['{']
    if comments:
        body.append('  // generated by the operator, not by this test')
        body.append('  /* the provider block must survive an arm change */')
    body.append('  "$schema": "https://opencode.ai/config.json",')
    body.append('  "provider": {"commandcode": {'
                '"npm": "@ai-sdk/openai-compatible", '
                '"models": {"deepseek/deepseek-v4.1-flash": {}}}},')
    if plugins is not None:
        rendered = json.dumps(plugins)
        body.append('  "plugin": ' + rendered + (',' if trailing_comma else ''))
    elif trailing_comma:
        body[-1] = body[-1].rstrip(',') if body[-1].rstrip().endswith(',') else body[-1]
    body.append('}')
    path = root / "opencode.jsonc"
    path.write_text("\n".join(body) + "\n", encoding="utf-8")
    return path


def write_oc_plugin(root: pathlib.Path, content: bytes = b"export default {}\n",
                    mode: int = 0o600) -> pathlib.Path:
    """The auto-discovered plugin file ``sutra install`` writes."""
    path = root / "plugins" / "sutra.js"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.chmod(path, mode)
    return path


def write_oc_db(root: pathlib.Path, sessions, messages=(), parts=()) -> pathlib.Path:
    """The OpenCode CLI v1 schema: session, message and part rows."""
    path = root / "opencode.db"
    path.unlink(missing_ok=True)
    db = sqlite3.connect(str(path))
    try:
        db.executescript("""
            CREATE TABLE session (
                id TEXT PRIMARY KEY, project_id TEXT, directory TEXT,
                title TEXT, version TEXT,
                time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);
            CREATE TABLE message (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL,
                data TEXT NOT NULL);
            CREATE TABLE part (
                id TEXT PRIMARY KEY, message_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL,
                data TEXT NOT NULL);
        """)
        for row in sessions:
            db.execute(
                "INSERT INTO session (id, directory, time_created, time_updated) "
                "VALUES (?, ?, ?, ?)", row)
        for row in messages:
            db.execute(
                "INSERT INTO message (id, session_id, time_created, "
                "time_updated, data) VALUES (?, ?, ?, ?, ?)", row)
        for row in parts:
            db.execute(
                "INSERT INTO part (id, message_id, session_id, time_created, "
                "time_updated, data) VALUES (?, ?, ?, ?, ?, ?)", row)
        db.commit()
    finally:
        db.close()
    return path


def oc_message(message_id: str, session_id: str, stamp: int, role: str,
               tokens=None, model: str = "deepseek/deepseek-v4.1-flash",
               cost: float = 0.0) -> tuple:
    payload = {"role": role}
    if tokens is not None:
        payload["tokens"] = tokens
    if model:
        payload["modelID"] = model
    payload["cost"] = cost
    return (message_id, session_id, stamp, stamp, json.dumps(payload))


def oc_part(part_id: str, session_id: str, stamp: int, payload: dict) -> tuple:
    return (part_id, "message-1", session_id, stamp, stamp, json.dumps(payload))


def oc_tokens(input_tokens: int, output_tokens: int, read: int = 0,
              write: int = 0, reasoning: int = 0) -> dict:
    return {"input": input_tokens, "output": output_tokens,
            "reasoning": reasoning,
            "cache": {"read": read, "write": write}}


def test_opencode_arm_is_the_auto_discovered_plugin_file(tmp_path):
    config = write_oc_config(tmp_path, plugins=[
        "file:///tmp/other.js", opencode.plugin_path(oc_args(
            opencode_config=str(tmp_path / "opencode.jsonc"))).as_uri()])
    legacy_only = opencode.planned_state("on", oc_args(opencode_config=str(config)))
    # Current OpenCode rejects a file path in the plugin array; only the
    # discovered plugins/sutra.js file enables SUTRA.
    assert legacy_only["config"] == str(config)
    assert legacy_only["sutra_enabled"] is False
    assert legacy_only["plugin"].endswith("/plugins/sutra.js")
    assert opencode.matches(legacy_only, "on") is False
    assert opencode.matches(legacy_only, "off") is True

    write_oc_plugin(tmp_path)
    state_on = opencode.planned_state("on", oc_args(opencode_config=str(config)))
    assert state_on["sutra_enabled"] is True
    assert opencode.matches(state_on, "on") is True
    assert opencode.matches(state_on, "off") is False
    assert "declares the sutra plugin=True" in opencode.describe(state_on)
    assert "legacy plugin array entry" in opencode.describe(state_on)

    (tmp_path / "control").mkdir()
    control = write_oc_config(tmp_path / "control", plugins=["file:///tmp/other.js"])
    state_off = opencode.planned_state("off", oc_args(opencode_config=str(control)))
    assert state_off["sutra_enabled"] is False
    assert opencode.matches(state_off, "off") is True
    assert opencode.matches(state_off, "on") is False
    assert opencode.state("on", oc_args(opencode_config=str(control))) == state_off


def test_opencode_arm_is_unknown_when_the_config_cannot_be_read(tmp_path):
    build = oc_args(opencode_config=str(tmp_path / "missing.jsonc"))
    state = opencode.planned_state("on", build)
    assert state["sutra_enabled"] is None
    assert opencode.matches(state, "on") is None
    assert "ABORT: could not read" in opencode.unknown_hint(state)
    assert "--opencode-config" in opencode.unknown_hint(state)

    malformed = tmp_path / "broken.jsonc"
    malformed.write_text('{"plugin": [', encoding="utf-8")
    assert opencode.planned_state(
        "on", oc_args(opencode_config=str(malformed)))["sutra_enabled"] is None

    wrong_type = tmp_path / "wrong-type.json"
    wrong_type.write_text('{"plugin": "file:///tmp/sutra.js"}', encoding="utf-8")
    assert opencode.planned_state(
        "on", oc_args(opencode_config=str(wrong_type)))["sutra_enabled"] is None


def test_opencode_config_without_a_plugin_key_is_the_off_arm(tmp_path):
    path = write_oc_config(tmp_path, plugins=None, trailing_comma=True)
    state = opencode.state("off", oc_args(opencode_config=str(path)))
    assert state["sutra_enabled"] is False
    assert opencode.matches(state, "off") is True


def test_opencode_set_arm_removes_legacy_entry_and_parks_only_the_plugin_file(tmp_path):
    path = write_oc_config(tmp_path, plugins=[
        "file:///tmp/other.js",
        opencode.plugin_path(oc_args(
            opencode_config=str(tmp_path / "opencode.jsonc"))).as_uri(),
    ], comments=True)
    data = b"plugin bytes\n"
    plugin = write_oc_plugin(tmp_path, data)
    build = oc_args(opencode_config=str(path))

    off = opencode.set_arm("off", build)
    after = path.read_text(encoding="utf-8")
    backup = opencode.disabled_plugin_path(build)
    assert off["sutra_enabled"] is False
    assert off["plugin"] is None
    assert not plugin.exists()
    assert backup.read_bytes() == data
    assert "// generated by the operator" in after
    assert "/* the provider block must survive an arm change */" in after
    assert '"commandcode"' in after
    assert "file:///tmp/other.js" in after
    assert json.loads(opencode._strip_jsonc(after))["plugin"] == ["file:///tmp/other.js"]

    # Idempotent: a second off keeps the parked file and config untouched.
    opencode.set_arm("off", build)
    assert backup.read_bytes() == data
    assert not plugin.exists()

    on = opencode.set_arm("on", build)
    assert on["sutra_enabled"] is True
    assert on["plugin"] is None
    assert plugin.read_bytes() == data
    assert not backup.exists()
    assert json.loads(opencode._strip_jsonc(
        path.read_text(encoding="utf-8")))["plugin"] == ["file:///tmp/other.js"]


def test_opencode_set_arm_on_requires_the_generated_plugin_file(tmp_path):
    path = write_oc_config(tmp_path, plugins=None, comments=True)
    build = oc_args(opencode_config=str(path))
    before = path.read_bytes()
    with pytest.raises(ValueError, match="sutra install --client opencode"):
        opencode.set_arm("on", build)
    assert path.read_bytes() == before
    assert not opencode.plugin_path(build).exists()
    assert not opencode.disabled_plugin_path(build).exists()


def test_opencode_set_arm_refuses_a_config_it_cannot_parse(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"plugin": 3}', encoding="utf-8")
    with pytest.raises(ValueError):
        opencode.set_arm("on", oc_args(opencode_config=str(path)))
    assert path.read_text(encoding="utf-8") == '{"plugin": 3}'
    with pytest.raises(ValueError):
        opencode.set_arm("on", oc_args(opencode_config=str(tmp_path / "nope.json")))


def test_opencode_command_names_the_usage_db_and_the_model(tmp_path):
    config = write_oc_config(tmp_path)
    build = oc_args(opencode_db=str(tmp_path / "oc.db"),
                    opencode_config=str(config))
    workspace = tmp_path / "w"
    command = opencode.command("say hi", workspace, build, "on")
    assert command == ["env", f"OPENCODE_DB={tmp_path / 'oc.db'}", "opencode",
                       "run", "--dir", str(workspace),
                       "-m", "commandcode/deepseek/deepseek-v4.1-flash",
                       "--print-logs", "say hi"]
    override = opencode.command("t", pathlib.Path("/tmp/w"),
                                oc_args(opencode_db="x", opencode_model="p/m"), "off")
    assert override[override.index("-m") + 1] == "p/m"
    assert "sutra" not in " ".join(command)
    # The session must run in the task workspace: OpenCode otherwise answers
    # from its own project directory and never sees the fixture file.
    assert command[command.index("--dir") + 1] == str(workspace)


def test_opencode_model_is_required_when_the_config_names_none(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text('{"provider": {"p": {"models": {}}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="--opencode-model"):
        opencode.command("t", pathlib.Path("/tmp/w"),
                         oc_args(opencode_config=str(path)), "off")
    with pytest.raises(ValueError, match="--opencode-model"):
        opencode.command("t", pathlib.Path("/tmp/w"),
                         oc_args(opencode_config=str(tmp_path / "nope.json")),
                         "off")


def test_opencode_stats_cross_check_names_the_absent_log(tmp_path):
    config = write_oc_config(tmp_path)
    db = write_oc_db(tmp_path, sessions=[("ses_one", "t", 1_000, 2_000)])
    evidence = opencode.evidence(
        "ses_one",
        oc_args(opencode_db=str(db), opencode_config=str(config),
                opencode_stats=str(tmp_path / "absent.jsonl")))
    assert evidence["stats_rows"] == 0
    assert str(tmp_path / "absent.jsonl") in evidence["stats_note"]


def test_opencode_set_arm_keeps_an_unrelated_sutra_named_plugin(tmp_path):
    path = write_oc_config(tmp_path, plugins=[
        "/other/project/plugins/sutra.js"], comments=True)
    write_oc_plugin(tmp_path)
    before = path.read_bytes()
    opencode.set_arm("on", oc_args(opencode_config=str(path)))
    assert path.read_bytes() == before
    opencode.set_arm("off", oc_args(opencode_config=str(path)))
    assert path.read_bytes() == before


def test_opencode_set_arm_keeps_a_commented_config_parsable(tmp_path):
    config = write_oc_config(tmp_path, plugins=[
        "file:///x/other.js",
        opencode.plugin_path(oc_args(
            opencode_config=str(tmp_path / "opencode.jsonc"))).as_uri(),
    ], comments=True, trailing_comma=True)
    write_oc_plugin(tmp_path)
    before = json.loads(opencode._strip_jsonc(config.read_text(encoding="utf-8")))
    opencode.set_arm("on", oc_args(opencode_config=str(config)))
    after = json.loads(opencode._strip_jsonc(config.read_text(encoding="utf-8")))
    assert before["provider"] == after["provider"]
    assert after["plugin"] == ["file:///x/other.js"]
    assert "// generated by the operator" in config.read_text(encoding="utf-8")


def test_opencode_auto_discovered_plugin_counts_as_the_on_arm(tmp_path):
    path = write_oc_config(tmp_path, plugins=None, comments=True)
    write_oc_plugin(tmp_path)
    build = oc_args(opencode_config=str(path))
    state = opencode.arm_state(build)
    assert state["sutra_enabled"] is True
    assert state["plugin"] is None
    assert state["plugin_file_present"] is True
    assert state["sources"] == ["auto"]
    assert opencode.matches(state, "on") is True
    assert opencode.matches(state, "off") is False
    assert str(opencode.plugin_path(build)) in opencode.describe(state)


def test_opencode_auto_discovery_does_not_guess_without_a_readable_config(tmp_path):
    write_oc_plugin(tmp_path)
    missing = oc_args(opencode_config=str(tmp_path / "missing.jsonc"))
    assert opencode.arm_state(missing)["sutra_enabled"] is None
    assert opencode.arm_state(missing)["plugin_file_present"] is True

    broken = tmp_path / "broken.jsonc"
    broken.write_text('{"plugin": [', encoding="utf-8")
    state = opencode.arm_state(oc_args(opencode_config=str(broken)))
    assert state["sutra_enabled"] is None
    assert state["plugin_file_present"] is True


def test_opencode_set_arm_off_moves_the_plugin_file_and_on_restores_it(tmp_path):
    path = write_oc_config(tmp_path, plugins=["file:///tmp/other.js"],
                           comments=True, trailing_comma=True)
    before = path.read_bytes()
    data = b"export default { id: 'sutra' }\n"
    plugin = write_oc_plugin(tmp_path, data, mode=0o700)
    build = oc_args(opencode_config=str(path))

    off = opencode.set_arm("off", build)
    backup = opencode.disabled_plugin_path(build)
    assert backup == tmp_path / "sutra.js.disabled"
    assert off["sutra_enabled"] is False
    assert off["plugin_file_present"] is False
    assert off["plugin_backup_present"] is True
    assert not plugin.exists()
    assert backup.read_bytes() == data
    if os.name != "nt":
        assert backup.stat().st_mode & 0o777 == 0o700
    assert path.read_bytes() == before  # no explicit SUTRA entry to rewrite

    again = opencode.set_arm("off", build)
    assert again["sutra_enabled"] is False
    assert backup.read_bytes() == data
    assert not plugin.exists()

    on = opencode.set_arm("on", build)
    assert on["sutra_enabled"] is True
    assert on["plugin_file_present"] is True
    assert on["plugin_backup_present"] is False
    assert plugin.read_bytes() == data
    if os.name != "nt":
        assert plugin.stat().st_mode & 0o777 == 0o700
    assert not backup.exists()
    assert path.read_bytes() == before

    again = opencode.set_arm("on", build)
    assert again["sutra_enabled"] is True
    assert plugin.read_bytes() == data
    assert not backup.exists()
    assert path.read_bytes() == before


def test_opencode_set_arm_off_disables_array_and_file_and_on_restores_the_file(tmp_path):
    config = tmp_path / "opencode.jsonc"
    build = oc_args(opencode_config=str(config))
    path = write_oc_config(tmp_path, plugins=[
        "file:///tmp/other.js", opencode.plugin_path(build).as_uri()])
    plugin = write_oc_plugin(tmp_path, b"plugin bytes\n")

    off = opencode.set_arm("off", build)
    assert off["sutra_enabled"] is False
    assert off["plugin"] is None
    assert not plugin.exists()
    assert json.loads(opencode._strip_jsonc(
        path.read_text(encoding="utf-8")))["plugin"] == ["file:///tmp/other.js"]

    on = opencode.set_arm("on", build)
    assert on["sutra_enabled"] is True
    assert on["plugin_file_present"] is True
    assert plugin.read_bytes() == b"plugin bytes\n"
    # Restored through auto-discovery, so no redundant array entry is added.
    assert json.loads(opencode._strip_jsonc(
        path.read_text(encoding="utf-8")))["plugin"] == ["file:///tmp/other.js"]


def test_opencode_set_arm_on_without_a_plugin_file_does_not_fabricate_one(tmp_path):
    path = write_oc_config(tmp_path, plugins=None)
    build = oc_args(opencode_config=str(path))
    with pytest.raises(ValueError, match="no generated plugin file"):
        opencode.set_arm("on", build)
    assert opencode.plugin_path(build).exists() is False
    assert opencode.disabled_plugin_path(build).exists() is False
    assert json.loads(opencode._strip_jsonc(path.read_text(encoding="utf-8"))) == {
        "$schema": "https://opencode.ai/config.json",
        "provider": {"commandcode": {
            "npm": "@ai-sdk/openai-compatible",
            "models": {"deepseek/deepseek-v4.1-flash": {}}}},
    }


def test_opencode_set_arm_refuses_conflicting_plugin_and_backup(tmp_path):
    path = write_oc_config(tmp_path, plugins=None, comments=True)
    build = oc_args(opencode_config=str(path))
    plugin = write_oc_plugin(tmp_path, b"active plugin\n")
    backup = opencode.disabled_plugin_path(build)
    backup.write_bytes(b"other backup\n")
    before = path.read_bytes()

    for arm in ("off", "on"):
        with pytest.raises(ValueError, match="both"):
            opencode.set_arm(arm, build)
        assert plugin.read_bytes() == b"active plugin\n"
        assert backup.read_bytes() == b"other backup\n"
        assert path.read_bytes() == before


def test_opencode_set_arm_tolerates_identical_plugin_and_backup_bytes(tmp_path):
    path = write_oc_config(tmp_path, plugins=None)
    build = oc_args(opencode_config=str(path))
    plugin = write_oc_plugin(tmp_path, b"same bytes\n")
    backup = opencode.disabled_plugin_path(build)
    backup.write_bytes(b"same bytes\n")

    on = opencode.set_arm("on", build)
    assert on["sutra_enabled"] is True
    assert on["plugin_backup_present"] is False
    assert plugin.read_bytes() == b"same bytes\n"
    assert not backup.exists()

    off = opencode.set_arm("off", build)
    assert off["sutra_enabled"] is False
    assert not plugin.exists()
    assert backup.read_bytes() == b"same bytes\n"

    on = opencode.set_arm("on", build)
    assert on["sutra_enabled"] is True
    assert plugin.read_bytes() == b"same bytes\n"
    assert not backup.exists()


def test_opencode_set_arm_restores_the_plugin_file_when_the_config_write_fails(
        tmp_path, monkeypatch):
    config = tmp_path / "opencode.jsonc"
    build = oc_args(opencode_config=str(config))
    path = write_oc_config(tmp_path, plugins=[
        "file:///tmp/other.js", opencode.plugin_path(build).as_uri()])
    plugin = write_oc_plugin(tmp_path, b"active plugin\n")
    backup = opencode.disabled_plugin_path(build)
    before = path.read_bytes()

    def fail_write(target, text):
        raise OSError("simulated config write failure")

    monkeypatch.setattr(opencode, "_write_config", fail_write)
    with pytest.raises(OSError, match="simulated config write failure"):
        opencode.set_arm("off", build)
    assert plugin.read_bytes() == b"active plugin\n"
    assert not backup.exists()
    assert path.read_bytes() == before


def test_opencode_set_arm_leaves_files_alone_when_the_config_is_malformed(tmp_path):
    path = tmp_path / "broken.jsonc"
    path.write_text('{"plugin": 3}', encoding="utf-8")
    build = oc_args(opencode_config=str(path))
    plugin = write_oc_plugin(tmp_path, b"active plugin\n")
    for arm in ("on", "off"):
        with pytest.raises(ValueError):
            opencode.set_arm(arm, build)
        assert plugin.read_bytes() == b"active plugin\n"
        assert not opencode.disabled_plugin_path(build).exists()
        assert path.read_text(encoding="utf-8") == '{"plugin": 3}'


def test_opencode_usage_sums_the_provider_deltas(tmp_path):
    messages = [
        oc_message("message-1", "ses_a", 1_000, "assistant",
                   oc_tokens(11_925, 6, read=1_024, write=128, reasoning=2),
                   cost=0.0012),
        oc_message("message-2", "ses_a", 2_000, "user", None, model=""),
        oc_message("message-3", "ses_a", 3_000, "assistant",
                   oc_tokens(5_000, 40), cost=0.0003),
    ]
    write_oc_db(tmp_path, [("ses_a", "/tmp/work", 1_000, 3_000)], messages)
    build = oc_args(opencode_db=str(tmp_path / "opencode.db"))
    usage = opencode.usage("ses_a", build)
    assert usage is not None
    total = usage["total"]
    assert total["model"] == "deepseek/deepseek-v4.1-flash"
    assert total["input_tokens"] == 16_925
    assert total["output_tokens"] == 46
    assert total["reasoning_tokens"] == 2
    assert total["cache_read_tokens"] == 1_024
    assert total["cache_write_tokens"] == 128
    assert total["total_prompt_tokens"] == 16_925 + 1_024 + 128
    assert total["api_call_count"] == 2
    assert total["estimated_cost_usd"] == pytest.approx(0.0015)
    assert total["actual_cost_usd"] is None
    assert usage["source"] == "opencode-session-store"
    assert usage["main_task"] == total
    assert len(usage["rows"]) == 2


def test_opencode_usage_is_unreported_with_a_reason_never_a_zero(tmp_path):
    build = oc_args(opencode_db=str(tmp_path / "absent.db"))
    assert opencode.usage("ses_a", build) is None
    assert "does not exist" in opencode.usage_reason("ses_a", build)
    assert opencode.usage(None, build) is None
    assert "no session id" in opencode.usage_reason(None, build)

    write_oc_db(tmp_path, [("ses_b", "/tmp/work", 1, 1)], [
        oc_message("message-1", "ses_b", 1, "user", None, model="")])
    build = oc_args(opencode_db=str(tmp_path / "opencode.db"))
    assert opencode.usage("ses_b", build) is None
    assert "no assistant message carried token counters" in opencode.usage_reason(
        "ses_b", build)
    assert opencode.usage("ses_missing", build) is None
    assert "no message rows" in opencode.usage_reason("ses_missing", build)


def test_opencode_session_id_reads_the_banner(tmp_path):
    build = oc_args(opencode_db=str(tmp_path / "oc.db"))
    assert opencode.session_id(
        "ok\nsession: ses_0ab12cd\n", "", pathlib.Path("/tmp/w"),
        time.time(), build) == "ses_0ab12cd"
    assert opencode.session_id(
        "", "logs\nSession: ses_stderr\n", pathlib.Path("/tmp/w"),
        time.time(), build) == "ses_stderr"


def test_opencode_session_id_falls_back_to_one_fresh_session(tmp_path):
    now = int(time.time() * 1000)
    workspace = tmp_path / "work"
    write_oc_db(tmp_path, [
        ("ses_old", str(workspace), now - 600_000, now - 600_000),
        ("ses_fresh", str(workspace), now, now)])
    build = oc_args(opencode_db=str(tmp_path / "opencode.db"))
    assert opencode.session_id("", "", workspace, time.time() - 1, build) == "ses_fresh"
    # Two candidates after the launch are ambiguous: never attribute one.
    write_oc_db(tmp_path, [
        ("ses_fresh", str(workspace), now, now),
        ("ses_other", str(workspace), now + 1, now + 1)])
    assert opencode.session_id("", "", workspace, time.time() - 1, build) is None
    # A session from before the launch is not this run.
    write_oc_db(tmp_path, [("ses_old", str(workspace), now - 600_000, now - 600_000)])
    assert opencode.session_id("", "", workspace, time.time(), build) is None


def test_opencode_tool_calls_and_marker_evidence(tmp_path):
    now = int(time.time() * 1000)
    parts = [
        oc_part("p1", "ses_c", now - 50_000, {"type": "tool", "tool": "read",
               "state": {"status": "completed", "output": "plain output"}}),
        oc_part("p2", "ses_c", now - 40_000, {"type": "tool", "tool": "bash",
               "state": {"status": "completed",
                         "output": "[sutra: partial id=abc] kept"}}),
        oc_part("p3", "ses_c", now - 30_000, {"type": "tool", "tool": "sutra_restore",
               "state": {"status": "completed",
                         "content": [{"type": "text", "text": "restored"}]}}),
        oc_part("p4", "ses_c", now - 20_000, {"type": "text", "text": "[sutra: noise]"}),
    ]
    messages = [oc_message("message-1", "ses_c", now - 60_000, "assistant",
                           oc_tokens(10, 2))]
    write_oc_db(tmp_path, [("ses_c", "/tmp/work", now - 60_000, now)], messages, parts)
    stats = tmp_path / "sutra-stats.jsonl"
    inside = datetime.datetime.fromtimestamp((now - 30_000) / 1000).astimezone()
    outside = inside - datetime.timedelta(hours=3)
    stats.write_text(
        json.dumps({"at": inside.isoformat(timespec="seconds"), "tool": "read",
                    "saved_bytes": 3_000}) + "\n" +
        json.dumps({"at": outside.isoformat(timespec="seconds"), "tool": "read",
                    "saved_bytes": 9_999}) + "\n" +
        "not json\n", encoding="utf-8")
    build = oc_args(opencode_db=str(tmp_path / "opencode.db"),
                    opencode_stats=str(stats))
    assert opencode.tool_calls("ses_c", build) == 3
    evidence = opencode.evidence("ses_c", build)
    assert evidence["tool_results"] == 3
    assert evidence["tool_results_with_marker"] == 1
    assert evidence["restore_calls"] == 1
    assert evidence["marker_scan"] == "opencode-part-output"
    assert evidence["stats_rows"] == 1
    assert evidence["stats_saved_bytes"] == 3_000
    assert evidence["stats_file"] == str(stats)
    assert opencode.tool_calls("ses_absent", build) is None
    assert opencode.evidence("ses_absent", build) is None
    assert opencode.tool_calls(None, build) is None


def test_opencode_dry_run_prints_the_plan_and_runs_no_session(tmp_path):
    config = write_oc_config(tmp_path, plugins=[])
    db = write_oc_db(tmp_path, [])
    out = tmp_path / "results"
    published = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--host", "opencode", "--arm", "on",
         "--opencode-config", str(config), "--opencode-db", str(db),
         "--dry-run", "--out", str(out), "--task", "v3-canary"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert published.returncode == 0, published.stderr
    printed = published.stdout
    assert "host=opencode" in printed and "arm=on" in printed
    assert "dry run, host state not probed" in printed
    assert "arm-check: opencode config" in printed
    assert "sutra plugin=False" in printed
    assert f"OPENCODE_DB={db}" in printed
    assert "opencode run --dir" in printed
    records = [json.loads(line) for line in
               (out / "results-v3-on-pass1.jsonl").read_text().splitlines()]
    assert len(records) == 1
    record = records[0]
    assert record["host"] == "opencode"
    assert record["plugin_state"]["sutra_enabled"] is False
    assert record["usage"] is None and record["usage_status"] == "dry-run"

    (tmp_path / "treatment").mkdir()
    treatment = write_oc_config(tmp_path / "treatment", plugins=[
        opencode.plugin_path(oc_args(
            opencode_config=str(tmp_path / "treatment" / "opencode.jsonc"))).as_uri()])
    write_oc_plugin(tmp_path / "treatment")
    treatment_out = tmp_path / "treatment-out"
    treated = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--host", "opencode", "--arm", "on",
         "--opencode-config", str(treatment), "--opencode-db", str(db),
         "--dry-run", "--out", str(treatment_out), "--task", "v3-canary"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert treated.returncode == 0, treated.stderr
    assert "sutra plugin=True" in treated.stdout


def test_opencode_live_run_aborts_before_any_session_on_a_mismatch(tmp_path):
    config = write_oc_config(tmp_path, plugins=[])
    out = tmp_path / "results"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ab" / "run.py"),
         "--protocol", "v3", "--host", "opencode", "--arm", "on",
         "--opencode-config", str(config),
         "--out", str(out), "--task", "v3-canary"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 2
    assert "ABORT" in proc.stdout
    assert "does not declare the sutra plugin as --arm" in proc.stdout
    assert not (out / "results-v3-on-pass1.jsonl").exists()
