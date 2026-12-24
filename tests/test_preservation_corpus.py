"""The payloads an agent loses a task over, compressed in every mode.

`tests/test_invariants.py` generates shapes; this corpus is the real thing an
agent reads back: a failing pytest run, a traceback with the frame that points
at the bug, a ripgrep sweep, a build log with one error inside a thousand
identical lines, the same file read thirty times, a unified diff, a malformed
JSON document, and mixed-script text.

Each case asserts what the caller cannot lose: the file path and line number,
the error string, the exception line, the diff bytes, the JSON validity, the
identifiers. A mode that keeps fewer bytes but drops one of these has failed,
however good its ratio looks.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from conftest import plugin_module

config = plugin_module("config")
core = plugin_module("core")
engine = plugin_module("engine")
recovery = plugin_module("recovery")
store_module = plugin_module("store")

MODES = ("balanced", "aggressive", "beast")


def _pytest_failure() -> str:
    """A failing run where the useful part is two lines out of fifty."""
    lines = [
        "============================= test session starts ==============================",
        "platform linux -- Python 3.13.2, pytest-9.2.0",
        "rootdir: /home/user/project",
        "collected 41 items",
        "",
    ]
    for index in range(20):
        lines.append(f"tests/test_store.py::{index} PASSED                [  {index}%]")
    lines += [
        "",
        "=================================== FAILURES ===================================",
        "___________________________ test_restore_keeps_bytes ___________________________",
        "",
        "tmp_path = PosixPath('/tmp/pytest-of-user/pytest-42/test_restore0')",
        "",
        "    def test_restore_keeps_bytes(tmp_path):",
        "        original = b'\\x00\\x01 line with a nul'",
        "        stored = store.save(original)",
        ">       assert store.load(stored) == original",
        "E       AssertionError: b'\\x00\\x01 line with a nul' != b''",
        "E       assert b'' == b'\\x00\\x01 line with a nul'",
        "",
        "tests/test_store.py:41: AssertionError",
        "",
    ]
    for index in range(20):
        lines.append(f"tests/test_store.py::{index + 20} PASSED                [  {index + 50}%]")
    lines.append("===================== 1 failed, 40 passed in 12.34s =====================")
    return "\n".join(lines)


def _traceback() -> str:
    body = ["Traceback (most recent call last):"]
    for index in range(12):
        body.append(f'  File "/app/sutra/stage_{index}.py", line {100 + index}, in run')
        body.append("    value = handler(data)")
    body += [
        '  File "/app/sutra/core.py", line 241, in process_text',
        "    stats[\"duration_ms\"] = round((time.perf_counter() - started) * 1000, 2)",
        "ValueError: marker budget exceeded for ref su_7af9ac57a69806a31d71af722eadc5f6",
    ]
    return "\n".join(body)


def _search_results() -> str:
    lines = []
    for index in range(300):
        lines.append(
            f"src/sutra/engine.py:{300 + index}:    def rule_{index}(text, cfg):")
        lines.append(
            f"src/sutra/engine.py:{300 + index + 1}:        return text[: cfg.head_bytes]")
    return "\n".join(lines)


def _build_log() -> str:
    lines = []
    for index in range(400):
        lines.append(f"[INFO] Compiling 42 sources to target/classes ({index + 1}/400)")
    lines += [
        "[WARNING] unused import java.util.List",
        "[ERROR] /work/pom.xml:12: element <dependency> is malformed",
        "[ERROR] failed to read artifact descriptor for com.example:core:1.4.2",
        "BUILD FAILURE",
    ]
    for index in range(40):
        lines.append(f"[INFO] BUILD SUCCESS is not what happened ({index + 1}/40)")
    return "\n".join(lines)


def _repeated_read() -> str:
    block = "\n".join(
        f"    {line}: value = table[{line}]  # config key SUTRA_KEY_{line}"
        for line in range(40))
    return "\n".join(["File: src/sutra/config.py"] + [block] * 30)


def _diff() -> str:
    return "\n".join([
        "diff --git a/core.py b/core.py",
        "index 3ed0196..8333409 100644",
        "--- a/core.py",
        "+++ b/core.py",
        "@@ -238,6 +238,8 @@ def process_text(",
        "     stats[\"duration_ms\"] = round((time.perf_counter() - started) * 1000, 2)",
        "-    return outcome",
        "+    outcome.duration_ms = stats[\"duration_ms\"]",
        "+    return outcome",
        "",
    ])


def _malformed_json() -> str:
    return '{"ok": 1, "broken": [2, 3, "unterminated'


def _valid_json() -> str:
    return json.dumps({
        "items": [{"id": index, "path": f"/tmp/file_{index}.txt"} for index in range(200)],
        "truncated": False,
    })


def _unicode_mixed() -> str:
    body = ["設定ファイルの読み込みに失敗しました。"]
    body.append("エラー: パス /home/user/.config/sutra/config.json が存在しません")
    body.append("if 値 > 0 and 値 != 10: return 値  # コメント")
    body.append("✅ success · 🚀 deployed · 🔒 locked")
    for index in range(60):
        body.append(f"namespace::function_{index}(...) called with {index} args")
    return "\n".join(body)


CASES = (
    ("pytest-failure", _pytest_failure, (
        "tests/test_store.py:41: AssertionError",
        "test_restore_keeps_bytes",
        "assert store.load(stored) == original",
    )),
    ("traceback", _traceback, (
        'File "/app/sutra/core.py", line 241, in process_text',
        "ValueError: marker budget exceeded",
    )),
    ("search-results", _search_results, (
        "src/sutra/engine.py:300:",
        "src/sutra/engine.py:599:",
    )),
    ("build-log", _build_log, (
        "/work/pom.xml:12: element <dependency> is malformed",
        "BUILD FAILURE",
    )),
    ("repeated-read", _repeated_read, (
        "File: src/sutra/config.py",
        "SUTRA_KEY_39",
    )),
    ("unicode-mixed", _unicode_mixed, (
        "設定ファイルの読み込みに失敗しました。",
        "✅ success · 🚀 deployed · 🔒 locked",
        "/home/user/.config/sutra/config.json",
    )),
)


def _compress_mode(text: str, mode: str) -> str:
    monkey = pytest.MonkeyPatch()
    monkey.setenv("SUTRA_MODE", mode)
    try:
        cfg = config.resolve()
        # `resolve` parses the environment per call, so this assertion also
        # proves the parametrised mode reached the engine.
        assert cfg.mode == mode, f"mode {mode} did not reach the config"
        out, _ = engine.compress(text, cfg=cfg)
    finally:
        monkey.undo()
    return out


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name, build, required", CASES)
def test_the_useful_part_survives_every_mode(name, build, required, mode):
    text = build()
    out = _compress_mode(text, mode)
    assert len(out.encode("utf-8")) <= len(text.encode("utf-8")), (
        f"{name}/{mode}: compression grew the payload")
    for needle in required:
        assert needle in out, f"{name}/{mode}: lost {needle!r}"


@pytest.mark.parametrize("mode", MODES)
def test_a_diff_is_never_rewritten(mode):
    """`docs/reference/contract.md` guarantees `diff-kept` byte-identical in every mode.

    Equality, not "the hunks survived": a changed diff is a different patch.
    """
    text = _diff()
    assert _compress_mode(text, mode) == text


@pytest.mark.parametrize("mode", MODES)
def test_a_malformed_json_document_is_left_alone(mode):
    """`engine.compress` returns an unparseable document untouched, by contract.

    The docstring states it and `stats.rule` reports no rewrite; equality is the
    stronger form of the same promise.
    """
    text = _malformed_json()
    assert _compress_mode(text, mode) == text


@pytest.mark.parametrize("mode", MODES)
def test_a_json_document_over_the_budget_is_returned_untouched(mode):
    """`json-kept` is the documented behaviour: a tool result is its schema."""
    text = json.dumps({"items": [
        {"id": index, "body": "x" * 400} for index in range(300)]})
    budget = config.resolve().max_bytes
    assert len(text.encode("utf-8")) > budget
    out = _compress_mode(text, mode)
    assert out == text
    assert len(json.loads(out)["items"]) == 300


@pytest.mark.parametrize("mode", MODES)
def test_a_small_json_document_keeps_every_item(mode):
    text = _valid_json()
    out = _compress_mode(text, mode)
    parsed = json.loads(out)
    assert parsed["truncated"] is False
    assert len(parsed["items"]) == 200
    assert parsed["items"][0]["path"] == "/tmp/file_0.txt"


def _test_log() -> str:
    lines = [f"[INFO] worker {index} processed job {index} queue=ok"
             for index in range(220)]
    lines[120] = "[ERROR] job 120 failed: AssertionError: boom"
    return "\n".join(lines) + "\n"


def _pytest_output() -> str:
    lines = ["============================= test session starts ==============================",
             "collected 180 items"]
    lines += [f"tests/test_store.py::{index} PASSED   [ {index % 100:2d}%]"
              for index in range(180)]
    lines += [
        "=================================== FAILURES ===================================",
        "___________________________ test_restore_keeps_bytes ___________________________",
        "E       AssertionError: payload mismatch",
        "tests/test_store.py:41: AssertionError",
        "====================== 1 failed, 179 passed in 3.21s ==========================",
    ]
    return "\n".join(lines) + "\n"


def _long_test_log() -> str:
    lines = [f"[INFO] worker {index} processed job {index} queue=ok"
             for index in range(480)]
    lines[240] = "[ERROR] job 240 failed: AssertionError: boom"
    return "\n".join(lines) + "\n"


def _off_mode_log() -> str:
    lines = [f"[INFO] worker {index} processed job {index} queue=ok"
             for index in range(600)]
    lines[300] = "[ERROR] job failed: AssertionError: boom"
    return "\n".join(lines) + "\n"


def _off_mode_pytest() -> str:
    lines = [
        "============================= test session starts ==============================",
        "platform linux -- Python 3.13.2, pytest-9.2.0",
        "rootdir: /workspace, configfile: pytest.ini",
        "",
        "",
        "collected 919 items",
    ]
    lines += [f"tests/test_x.py::test_{index} PASSED [ {index % 100:2d}%]"
              for index in range(919)]
    lines += [
        "=================================== FAILURES ===================================",
        "___________________________ test_boom ___________________________",
        "",
        "captured stdout call",
        "noise line one",
        "",
        "E       AssertionError: boom",
        "tests/test_x.py:41: AssertionError",
        "===================== 1 failed, 918 passed in 3.21s =====================",
    ]
    return "\n".join(lines) + "\n"


def _cfg_for_mode(monkeypatch, mode: str, tmp_path=None) -> config.Config:
    monkeypatch.setenv("SUTRA_MODE", mode)
    if tmp_path is not None:
        monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
        monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    return config.resolve()


def test_off_mode_returns_the_historical_payloads_unchanged(monkeypatch, tmp_path):
    """`SUTRA_MODE=off` is a full disable: every byte is left untouched."""
    cfg = _cfg_for_mode(monkeypatch, "off", tmp_path)
    assert cfg.enabled is False
    log_payload = _off_mode_log()
    assert len(log_payload.encode()) == 26_776
    log_out, log_stats = engine.compress(log_payload, cfg=cfg)
    assert log_out == log_payload
    assert log_stats.changed is False
    assert log_stats.rule == "disabled"
    assert engine.MARKER_PREFIX not in log_out

    pytest_payload = _off_mode_pytest()
    assert len(pytest_payload.encode()) == 37_166
    pytest_out, pytest_stats = engine.compress(pytest_payload, cfg=cfg)
    assert pytest_out == pytest_payload
    assert pytest_stats.changed is False
    assert pytest_stats.rule == "disabled"
    assert "test_boom" in pytest_out
    outcome = core.process_text(pytest_payload, cfg=cfg, tool_name="bash",
                                session_id="off-corpus")
    assert outcome.output == pytest_payload
    assert outcome.changed is False and outcome.marker is False
    assert outcome.id is None
    assert not (tmp_path / "store").exists()
    assert not (tmp_path / "stats.jsonl").exists()


def test_legacy_search_off_keeps_the_historical_output(monkeypatch):
    """Explicit legacy `SUTRA_SEARCH=off` still only skips the search layer."""
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    monkeypatch.setenv("SUTRA_SEARCH", "off")
    cfg = config.resolve()
    assert cfg.enabled is True
    assert (cfg.mode, cfg.mode_source) == ("off", "legacy")
    log_payload = _off_mode_log()
    assert len(log_payload.encode()) == 26_776
    log_out, log_stats = engine.compress(log_payload, cfg=cfg)
    assert log_stats.rule == "head-tail"
    assert len(log_out.encode()) == 18_522
    assert hashlib.sha256(log_out.encode()).hexdigest() == (
        "2448ad658fe6797d31bcc205c572839e614981ce91e729387b14c7572294f906")
    assert "[ERROR] job failed" not in log_out
    assert engine._SALIENT_LABEL not in log_out

    pytest_payload = _off_mode_pytest()
    assert len(pytest_payload.encode()) == 37_166
    pytest_out, pytest_stats = engine.compress(pytest_payload, cfg=cfg)
    assert pytest_stats.rule == "parser:pytest"
    assert len(pytest_out.encode()) == 154
    assert hashlib.sha256(pytest_out.encode()).hexdigest() == (
        "bd5bae302ef4a696ddabbe99ee6f6d6c95dd316a7a01462378692655afc5c75d")
    assert "test_boom" not in pytest_out


@pytest.mark.parametrize("mode", MODES)
def test_optimization_modes_keep_widened_failure_lines_and_pytest_headers(
        mode, monkeypatch):
    cfg = _cfg_for_mode(monkeypatch, mode)
    log_out, _ = engine.compress(_off_mode_log(), cfg=cfg)
    assert "[ERROR] job failed: AssertionError: boom" in log_out
    assert engine.MARKER_PREFIX in log_out

    pytest_out, _ = engine.compress(_off_mode_pytest(), cfg=cfg)
    assert "___________________________ test_boom ___________________________" in pytest_out
    assert "AssertionError: boom" in pytest_out


@pytest.mark.parametrize("payload", [_test_log(), _long_test_log()],
                         ids=["log", "long-log"])
def test_the_result_cap_ladder_saves_more_as_the_mode_deepens(payload, monkeypatch):
    saved = {}
    for mode in ("off", *MODES):
        cfg = _cfg_for_mode(monkeypatch, mode)
        out, _ = engine.compress(
            payload, ref=engine.Ref("su_" + "a" * 32, 168), cfg=cfg)
        saved[mode] = len(payload.encode()) - len(out.encode())
        if mode in ("aggressive", "beast"):
            cap = config.ADAPTIVE_RESULT_CAPS_BY_MODE[mode]
            assert len(out.encode()) <= cap, (mode, len(out.encode()), cap)
            assert engine.MARKER_PREFIX in out

    assert saved["off"] == 0
    assert saved["off"] <= saved["balanced"] <= saved["aggressive"] <= saved["beast"]
    assert saved["balanced"] < saved["aggressive"]


def test_balanced_adaptive_cap_compresses_test_transcript_and_restores(
        tmp_path, monkeypatch):
    cfg = _cfg_for_mode(monkeypatch, "balanced", tmp_path)
    payload = _pytest_output()
    assert config.ADAPTIVE_RESULT_CAPS_BY_MODE["balanced"] < len(payload.encode())
    assert len(payload.encode()) < cfg.max_bytes
    outcome = core.process_text(payload, cfg=cfg, tool_name="bash",
                                session_id="balanced-adaptive")
    assert outcome.changed and outcome.id and outcome.id in outcome.output
    assert len(outcome.output.encode()) <= config.ADAPTIVE_RESULT_CAPS_BY_MODE["balanced"]
    assert "AssertionError: payload mismatch" in outcome.output
    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "full", "max_bytes": 65_536},
        store=handle, session_id="balanced-adaptive"))
    assert restored["status"] == "ok"
    assert restored["content"] == payload


def test_ordinary_prose_keeps_the_configured_threshold(monkeypatch):
    payload = "\n".join(
        f"paragraph {index}: the worker walks the tree and records its path"
        for index in range(60)
    ) + "\n"
    assert config.ADAPTIVE_RESULT_CAPS_BY_MODE["beast"] < len(payload.encode())
    assert len(payload.encode()) < config.resolve().max_bytes
    for mode in ("off", *MODES):
        cfg = _cfg_for_mode(monkeypatch, mode)
        out, stats = engine.compress(
            payload, ref=engine.Ref("su_" + "b" * 32, 168), cfg=cfg)
        assert engine.MARKER_PREFIX not in out
        assert stats.omitted_bytes == 0
        assert out == payload or stats.rule == "search"


@pytest.mark.parametrize("mode", ("aggressive", "beast"))
def test_json_and_diff_stay_untouched_under_the_adaptive_cap(mode, monkeypatch):
    cfg = _cfg_for_mode(monkeypatch, mode)
    payloads = [
        json.dumps({"items": [{"id": index, "body": "x" * 120}
                              for index in range(40)]}),
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n"
        + "".join(f"-old line {index}\n+new line {index}\n" for index in range(80)),
    ]
    for payload in payloads:
        assert config.ADAPTIVE_RESULT_CAPS_BY_MODE[mode] < len(payload.encode())
        assert len(payload.encode()) < cfg.max_bytes
        out, stats = engine.compress(payload, cfg=cfg)
        assert out == payload
        assert stats.changed is False


@pytest.mark.parametrize("mode", ("aggressive", "beast"))
def test_adaptive_rewrites_restore_byte_for_byte(mode, tmp_path, monkeypatch):
    cfg = _cfg_for_mode(monkeypatch, mode, tmp_path)
    payload = _test_log()
    outcome = core.process_text(payload, cfg=cfg, tool_name="bash",
                                session_id="adaptive")
    assert outcome.changed
    assert outcome.id and outcome.id in outcome.output
    assert len(outcome.output.encode()) <= config.ADAPTIVE_RESULT_CAPS_BY_MODE[mode]
    assert outcome.original_bytes == len(payload.encode("utf-8"))
    assert outcome.compressed_bytes == len(outcome.output.encode("utf-8"))
    assert outcome.saved_bytes == (
        outcome.original_bytes - outcome.compressed_bytes)
    assert "[ERROR] job 120 failed" in outcome.output

    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = json.loads(recovery.restore(
        {"id": outcome.id, "mode": "full", "max_bytes": 65_536}, store=handle,
        session_id="adaptive"))
    assert restored["status"] == "ok"
    assert restored["content"] == payload
    assert handle.read_bytes(handle.get(outcome.id).entry) == payload.encode()

    again, stats = engine.compress(outcome.output, cfg=cfg)
    assert again == outcome.output
    assert stats.changed is False


@pytest.mark.parametrize("mode", MODES)
def test_a_large_payload_names_what_it_elided(mode, tmp_path, monkeypatch):
    """The marker must say how much went and where the bytes can be fetched.

    The format is public: `docs/reference/recovery.md` writes it as a grammar,
    ``"[sutra: partial · " size " bytes elided (" reason ")" … "]"``, so a test
    that pins it is checking the documented contract, not an internal string.
    The engine half is asserted separately: `engine.compress` without a ref
    elides bytes and emits no marker, because only the caller that stored the
    original can promise a recovery id.
    """
    import re

    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_MODE", mode)
    text = _search_results()
    outcome = core.process_text(text, cfg=config.resolve())
    assert outcome.changed and outcome.id
    assert outcome.id in outcome.output
    marker = re.search(re.escape(engine.MARKER_PREFIX) + r"([\d,]+) bytes elided",
                       outcome.output)
    assert marker, outcome.output[:400]
    elided = int(marker.group(1).replace(",", ""))
    assert elided > 0
    raw, stats = engine.compress(text, cfg=config.resolve())
    assert stats.rule == "head-tail"
    assert len(raw.encode("utf-8")) < len(text.encode("utf-8"))
    assert len(outcome.output.encode("utf-8")) <= len(text.encode("utf-8"))
