"""Tests for the A/B runner's host seam: dispatch, DSH command building, the
profile-based arm mapping, and usage parsed from the harness' own session store.

Hermetic: no model, no ``dsh`` or ``hermes`` binary, no network, and every
fixture is written under ``tmp_path``. The usage fixture is a two-step
``assistant/message`` store compressed with ``zstandard`` when that module is
installed, otherwise with the ``zstd`` CLI (``/usr/bin/zstd`` on this box). When
neither is available the same parser is exercised on the uncompressed
``.jsonl`` the store reader also accepts, rather than skipping the summation.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import pathlib
import shutil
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
    assert set(run.HOSTS) == {"hermes", "dsh"}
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
        run.host_module("opencode")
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
    old = write_store(tmp_path, "session-old", assistant(1, 1, 0) + "\n")
    stale = time.time() - 600
    os.utime(old, (stale, stale))
    workspace = pathlib.Path("/tmp/work")
    build = args(dsh_home=str(tmp_path))
    assert dsh.session_id("", "", workspace, time.time(), build) is None
    write_store(tmp_path, "session-new", assistant(1, 1, 0) + "\n")
    found = dsh.session_id("", "", workspace, time.time() - 1, build)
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
    write_store(tmp_path, "session-only", assistant(1, 1, 0) + "\n",
                group="--some-other-cwd--")
    assert dsh.session_id("", "", workspace, time.time() - 1, build) == "session-only"
    write_store(tmp_path, "session-second", assistant(1, 1, 0) + "\n",
                group="--third-cwd--")
    assert dsh.session_id("", "", workspace, time.time() - 1, build) is None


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
