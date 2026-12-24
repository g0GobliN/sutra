"""Contract tests for the engine's single native plain-elision path."""

from __future__ import annotations

import importlib
import random
import sys
from pathlib import Path

import pytest

engine = importlib.import_module("sutra_plugin.engine")
config = importlib.import_module("sutra_plugin.config")

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "rust" / "core-rs" / "python" / "core_rs" / "__init__.py"


def _load_native():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_sutra_core_rs_test", INIT, submodule_search_locations=[str(INIT.parent)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    sys.modules.pop(spec.name, None)
    return module


NATIVE = _load_native()
CFG = config.resolve()
REF = engine.Ref(id="su_" + "a" * 32, ttl_hours=0)


def _plan(text: str):
    work = engine.strip_ansi(text)
    kind = engine._classify_work(work).kind
    parser = engine.PARSER_REGISTRY.find(text)
    max_bytes = CFG.max_bytes
    adaptive = CFG.adaptive_result_cap
    if (kind == engine.KIND_TEXT and adaptive is not None
            and adaptive < max_bytes):
        adaptive_parser = parser is not None and engine._is_test_log_parser(parser)
        if adaptive_parser or engine._looks_like_test_or_log(work):
            max_bytes = adaptive
    return NATIVE.compress_plain(
        text, max_bytes, CFG.head_bytes, CFG.tail_bytes,
        REF.id, REF.field, REF.ttl_hours,
        kind == engine.KIND_PATCH, parser is not None,
    )


def _assert_plan_agrees(text: str) -> None:
    out, stats = engine.compress(text, ref=REF, cfg=CFG)
    plan = _plan(text)
    assert plan is not None
    assert plan[0] == out
    assert plan[1] == stats.rule
    assert plan[2] == stats.omitted_bytes
    assert plan[3] == ("dedupe" in stats.rule)


def _log(lines: int, prefix: str = "worker") -> str:
    return "".join(
        f"2026-01-01T00:00:00Z {prefix} {i % 7} line {i}\n" for i in range(lines)
    )


def test_plain_log_compresses() -> None:
    _assert_plan_agrees(_log(700))


def test_failure_line_and_timestamped_logs_compress() -> None:
    body = _log(900)
    lines = body.splitlines(keepends=True)
    lines[450] = "ERROR could not reach the database\n"
    lines[470] = (
        "2026-12-18T09:41:07Z ERROR deploy incident=inc-1 "
        "upstream timeout after 30s\n")
    _assert_plan_agrees("".join(lines))


def test_repeated_lines_and_ansi_logs_compress() -> None:
    body = "".join("same line\n" for _ in range(40)) + _log(800)
    _assert_plan_agrees(body)
    coloured = "".join(f"\x1b[32mok\x1b[0m line {i}\n" for i in range(900))
    _assert_plan_agrees(coloured)


def test_unicode_and_prose_compress() -> None:
    _assert_plan_agrees("".join(f"日本語のログ {i} — ok\n" for i in range(900)))
    _assert_plan_agrees(("The quick brown fox jumps over the lazy dog. "
                         "Pack my box with five dozen liquor jugs.\n") * 900)


def test_small_payload_is_returned_unchanged() -> None:
    text = "short output\n"
    plan = _plan(text)
    assert plan is not None and plan[0] == text and plan[1] == "none"


def test_traceback_json_and_patch_plans_are_decided_elsewhere() -> None:
    traceback = ("Traceback (most recent call last):\n"
                 + "  frame at module.py line 12\n" * 1500)
    assert len(traceback) > CFG.max_bytes
    assert _plan(traceback) is None
    document = '{"items": [' + ", ".join(['"value"'] * 3000) + "]}"
    assert len(document) > CFG.max_bytes
    assert _plan(document) is None
    patch = "@@ -1,3 +1,3 @@\n" + "".join(
        f"+line {i} some patch body\n" for i in range(1200))
    plan = _plan(patch)
    assert plan is not None and plan[0] == patch and plan[1] == "diff-kept"


def test_crlf_and_exotic_breaks_are_elided() -> None:
    crlf = "row with a longer body here\r\n" * 1200
    assert len(crlf) > CFG.max_bytes
    plan = _plan(crlf)
    assert plan is not None and plan[0] != crlf
    out, stats = engine.compress(crlf, ref=REF, cfg=CFG)
    assert out != crlf and len(out.encode()) < len(crlf.encode())
    exotic = "row\x1cone and more text here\n" * 1200
    assert len(exotic) > CFG.max_bytes
    plan = _plan(exotic)
    assert plan is not None and plan[0] != exotic
    small = "row with a longer body here\r\n" * 40
    plan = _plan(small)
    assert plan is not None and plan[0] == small and plan[1] == "none"


def test_claimed_parser_payload_is_declined() -> None:
    body = _log(700)
    assert NATIVE.compress_plain(
        body, CFG.max_bytes, CFG.head_bytes, CFG.tail_bytes,
        REF.id, REF.field, REF.ttl_hours, False, True) is None


def test_generated_payloads_agree_with_engine() -> None:
    rng = random.Random(20261206)
    answered = 0
    for _ in range(40):
        lines = rng.choice([300, 1500, 1900, 2200])
        parts = []
        for index in range(lines):
            roll = rng.random()
            if roll < 0.05:
                parts.append(f"WARNING something happened {index}\n")
            elif roll < 0.08:
                parts.append("dup line\n")
            elif roll < 0.10:
                parts.append(f"\x1b[31mfailed\x1b[0m {index}\n")
            else:
                parts.append(f"record {index} value {rng.randrange(10000)}\n")
        plan = _plan("".join(parts))
        if plan is None:
            continue
        answered += 1
        _assert_plan_agrees("".join(parts))
    assert answered > 20


@pytest.mark.parametrize("body", [
    _log(1500), "same line\n" * 3200, _log(1500, "\u65e5\u672c"),
    _log(1500).replace("\n", "\r\n"), _log(1500, "\x1b[31merror\x1b[0m"),
])
@pytest.mark.parametrize("ref", [None, REF])
def test_production_route_reports_result(body: str, ref) -> None:
    out, stats = engine.compress(body, cfg=CFG, ref=ref)
    assert isinstance(out, str) and isinstance(stats.rule, str)
    if stats.changed:
        assert stats.compressed_bytes == len(out.encode("utf-8"))


def test_plain_plan_dispatch_uses_native_planner(monkeypatch) -> None:
    from unittest.mock import Mock

    body = _log(1500)
    binding = Mock(wraps=NATIVE)
    monkeypatch.setattr(engine, "_RUST_ELIDE", binding)
    expected = engine.compress(body, cfg=CFG, ref=REF)
    assert expected[0] != body
    binding.compress_plain.assert_called_once()


def test_oversized_window_scales_without_wrapping() -> None:
    body = _log(1500)
    options = dict(cfg=CFG, ref=REF, head_bytes=sys.maxsize, tail_bytes=sys.maxsize)
    out, stats = engine.compress(body, **options)
    assert len(out.encode("utf-8")) <= CFG.max_bytes
    assert stats.changed


@pytest.mark.parametrize("ref", [None, REF])
@pytest.mark.parametrize("budget", [1200, 4096, 24576])
def test_traceback_frames_keep_error_end(ref, budget: int) -> None:
    frames = "".join(f'  File "loop.py", line {i}, in loop\n' for i in range(800))
    body = ("prefix\nTraceback (most recent call last):\n" + frames
            + 'ERROR do not quote\n  File "unique.py", line 99, in handler\n'
            + '    at unique (main.js:72)\n' + frames + "ValueError: final\n")
    opts = dict(cfg=CFG, max_bytes=budget, ref=ref)
    expected, _ = engine.compress(body, **opts)
    assert NATIVE.compress_traceback(
        body, budget, CFG.head_bytes, CFG.tail_bytes) is not None
    assert engine.compress(body, **opts)[0] == expected
    assert expected.endswith("ValueError: final\n")
    assert "ERROR do not quote" not in expected
    if budget == 24576:
        assert "unique.py" in expected and "main.js:72" in expected


@pytest.mark.parametrize("diagnostic", [
    "src/parser.c:412:5: error: 'node' undeclared",
    r"C:\src\main.c:23: fatal error: missing header",
    "lib/module.cc:21: error: invalid conversion",
])
def test_progress_log_keeps_compiler_location(diagnostic: str) -> None:
    lines = [f"[{i:05d}/04000] Compiling src/module_{i}.c" for i in range(4000)]
    lines[2000] = diagnostic
    lines[2001] = "note: error: unrelated prose"
    body = "\n".join(lines)
    expected, _ = engine.compress(body, cfg=CFG, ref=REF)
    assert diagnostic in expected and "unrelated prose" not in expected
    assert len(expected.encode()) <= CFG.max_bytes
    assert _plan(body) is not None
