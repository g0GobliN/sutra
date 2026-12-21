"""Differential tests for the native plain-text plan (`core_rs.compress_plain`).

The native helper may only return a plan it can prove identical to
`engine.compress`; anything else must come back as `None` and be decided by
Python. These tests pin both halves of that contract on generated payloads:
when the helper answers, the bytes and the rule must match the engine exactly.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

engine = importlib.import_module("sutra_plugin.engine")
config = importlib.import_module("sutra_plugin.config")

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "rust" / "core-rs" / "python" / "core_rs" / "__init__.py"


def _load_native():
    if not INIT.is_file():
        return None
    artifacts = tuple(INIT.parent.glob("_native*.so")) + tuple(
        INIT.parent.glob("_native*.pyd")
    )
    if not artifacts:
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_sutra_core_rs_test", INIT, submodule_search_locations=[str(INIT.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


NATIVE = _load_native()
pytestmark = pytest.mark.skipif(NATIVE is None, reason="core_rs is not built")

CFG = config.resolve()
REF = engine.Ref(id="su_" + "a" * 32, ttl_hours=0)


@pytest.fixture(autouse=True)
def independent_reference(monkeypatch):
    # Never compare the native implementation with itself.
    monkeypatch.setattr(engine, "_RUST_ELIDE", None)


def _plan(text: str):
    """Ask the native helper, with the classification the engine itself uses."""
    work = engine.strip_ansi(text)
    kind = engine._classify_work(work).kind
    parser = engine.PARSER_REGISTRY.find(text)
    claims = parser is not None
    max_bytes = CFG.max_bytes
    adaptive = CFG.adaptive_result_cap
    if (kind == engine.KIND_TEXT and adaptive is not None
            and adaptive < max_bytes):
        adaptive_parser = (parser is not None
                           and engine._is_test_log_parser(parser))
        if adaptive_parser or engine._looks_like_test_or_log(work):
            max_bytes = adaptive
    return NATIVE.compress_plain(
        text,
        max_bytes,
        CFG.head_bytes,
        CFG.tail_bytes,
        REF.id,
        REF.field,
        REF.ttl_hours,
        kind == engine.KIND_PATCH,
        claims,
    )


def _assert_matches(text: str) -> None:
    out, stats = engine.compress(text, ref=REF, cfg=CFG)
    plan = _plan(text)
    if plan is None:
        return
    native_text, native_rule, native_omitted, native_deduped = plan
    assert native_text == out, f"bytes differ for {len(text)}-byte payload"
    assert native_rule == stats.rule, f"rule {native_rule!r} != {stats.rule!r}"
    assert native_omitted == stats.omitted_bytes
    assert native_deduped == ("dedupe" in stats.rule)


def _log(lines: int, prefix: str = "worker") -> str:
    return "".join(
        f"2026-01-01T00:00:00Z {prefix} {i % 7} line {i}\n" for i in range(lines)
    )


def test_a_plain_log_matches_the_engine():
    _assert_matches(_log(700))


def test_a_log_with_a_failure_line_in_the_middle_matches():
    body = _log(900)
    lines = body.splitlines(keepends=True)
    lines[450] = "ERROR could not reach the database\n"
    _assert_matches("".join(lines))


def test_a_log_with_timestamped_failure_lines_matches():
    body = _log(900)
    lines = body.splitlines(keepends=True)
    lines[450] = (
        "2026-12-18T09:41:07Z ERROR deploy incident=inc-1 "
        "upstream timeout after 30s\n"
    )
    lines[470] = (
        "2026-12-18T09:41:08Z CRITICAL deploy listener port=907 "
        "bound by worker\n"
    )
    _assert_matches("".join(lines))


def test_a_log_with_repeated_lines_matches():
    body = "".join("same line\n" for _ in range(40)) + _log(800)
    _assert_matches(body)


def test_an_ansi_coloured_log_matches():
    body = "".join(f"\x1b[32mok\x1b[0m line {i}\n" for i in range(900))
    _assert_matches(body)


def test_a_unicode_log_matches():
    body = "".join(f"日本語のログ {i} — ok\n" for i in range(900))
    _assert_matches(body)


def test_prose_matches():
    body = (
        "The quick brown fox jumps over the lazy dog. "
        "Pack my box with five dozen liquor jugs.\n"
    ) * 900
    _assert_matches(body)


def test_a_small_payload_is_returned_unchanged():
    text = "short output\n"
    plan = _plan(text)
    assert plan is not None
    assert plan[0] == text
    assert plan[1] == "none"


def test_a_traceback_is_declined():
    text = "Traceback (most recent call last):\n" + "  frame at module.py line 12\n" * 1_500
    assert len(text) > CFG.max_bytes
    assert _plan(text) is None


def test_a_json_document_is_declined():
    text = '{"items": [' + ", ".join(['"value"'] * 3_000) + "]}"
    assert len(text) > CFG.max_bytes
    assert _plan(text) is None


def test_a_patch_is_kept_byte_for_byte():
    text = "".join(f"+line {i} some patch body\n" for i in range(1_200))
    text = "@@ -1,3 +1,3 @@\n" + text
    assert len(text) > CFG.max_bytes
    plan = _plan(text)
    assert plan is not None
    assert plan[0] == text
    assert plan[1] == "diff-kept"


def test_a_payload_with_exotic_breaks_is_declined():
    text = "row\x1cone and more text here\n" * 1_200
    assert len(text) > CFG.max_bytes
    assert _plan(text) is None


def test_a_crlf_payload_is_declined():
    text = "row with a longer body here\r\n" * 1_200
    assert len(text) > CFG.max_bytes
    assert _plan(text) is None


def test_a_small_crlf_payload_is_declined_too():
    # The break check runs before the size tests, so a payload the engine may
    # still format is not answered "unchanged" just because it fits the budget.
    text = "row with a longer body here\r\n" * 40
    assert len(text) < CFG.max_bytes
    assert _plan(text) is None


def test_a_claimed_parser_payload_is_declined():
    body = _log(700)
    assert (
        NATIVE.compress_plain(
            body, CFG.max_bytes, CFG.head_bytes, CFG.tail_bytes,
            REF.id, REF.field, REF.ttl_hours, False, True,
        )
        is None
    )


def test_generated_payloads_match_or_are_declined():
    """A wider sweep: every answer must match, every silence must be legal."""
    rng = __import__("random").Random(20261206)
    answered = 0
    for case in range(60):
        lines = rng.choice([300, 1500, 1900, 2200])
        parts = []
        for index in range(lines):
            roll = rng.random()
            if roll < 0.05:
                parts.append("WARNING something happened " + str(index) + "\n")
            elif roll < 0.08:
                parts.append("dup line\n")
            elif roll < 0.10:
                parts.append("\x1b[31mfailed\x1b[0m " + str(index) + "\n")
            else:
                parts.append(f"record {index} value {rng.randrange(10000)}\n")
        text = "".join(parts)
        plan = _plan(text)
        if plan is None:
            continue
        answered += 1
        out, stats = engine.compress(text, ref=REF, cfg=CFG)
        assert plan[0] == out, f"case {case}: bytes differ"
        assert plan[1] == stats.rule, f"case {case}: rule differs"
        assert plan[2] == stats.omitted_bytes, f"case {case}: omitted differs"
    assert answered > 30, "the sweep mostly declined; the native path would be idle"


@pytest.mark.parametrize("body", [
    _log(1500), "same line\n" * 3200, _log(1500, "\u65e5\u672c"),
    _log(1500).replace("\n", "\r\n"), _log(1500, "\x1b[31merror\x1b[0m"),
])
@pytest.mark.parametrize("ref", [None, REF])
def test_production_route_matches_python(monkeypatch, body, ref):
    expected = engine.compress(body, cfg=CFG, ref=ref)
    monkeypatch.setattr(engine, "_RUST_ELIDE", NATIVE)
    assert engine.compress(body, cfg=CFG, ref=ref) == expected


def test_plain_plan_dispatch_and_fallback(monkeypatch):
    from unittest.mock import Mock

    body = _log(1500)
    expected = engine.compress(body, cfg=CFG, ref=REF)
    binding = Mock(wraps=NATIVE)
    monkeypatch.setattr(engine, "_RUST_ELIDE", binding)
    assert engine.compress(body, cfg=CFG, ref=REF) == expected
    binding.compress_plain.assert_called_once()
    binding.elide_middle.assert_not_called()
    binding.compress_plain.side_effect = RuntimeError
    assert engine.compress(body, cfg=CFG, ref=REF) == expected
    binding.elide_middle.assert_called_once()
    binding.reset_mock()
    engine.compress(body, cfg=CFG, ref=REF, marker_reserve=100)
    binding.compress_plain.assert_not_called()


def test_oversized_window_matches_python(monkeypatch):
    body = _log(1500)
    options = dict(cfg=CFG, ref=REF, head_bytes=sys.maxsize, tail_bytes=sys.maxsize)
    expected = engine.compress(body, **options)
    monkeypatch.setattr(engine, "_RUST_ELIDE", NATIVE)
    assert engine.compress(body, **options) == expected


@pytest.mark.parametrize("ref", [None, REF])
@pytest.mark.parametrize("budget", [1200, 4096, 24576])
def test_traceback_frames_match_python(monkeypatch, ref, budget):
    frames = "".join(f'  File "loop.py", line {i}, in loop\n' for i in range(800))
    body = ("prefix\nTraceback (most recent call last):\n" + frames
            + 'ERROR do not quote\n  File "unique.py", line 99, in handler\n'
            + '    at unique (main.js:72)\n' + frames + "ValueError: final\n")
    opts = dict(cfg=CFG, max_bytes=budget, ref=ref)
    expected = engine.compress(body, **opts)
    assert NATIVE.compress_traceback(body, budget, CFG.head_bytes, CFG.tail_bytes) is not None
    monkeypatch.setattr(engine, "_RUST_ELIDE", NATIVE)
    assert engine.compress(body, **opts) == expected
    assert expected[0].endswith("ValueError: final\n")
    assert "ERROR do not quote" not in expected[0]
    if budget == 24576:
        assert "unique.py" in expected[0] and "main.js:72" in expected[0]


@pytest.mark.parametrize("diagnostic", [
    "src/parser.c:412:5: error: 'node' undeclared",
    r"C:\src\main.c:23: fatal error: missing header",
    "lib/module.cc:21: error: invalid conversion",
])
def test_progress_log_keeps_compiler_location(monkeypatch, diagnostic):
    lines = [f"[{i:05d}/04000] Compiling src/module_{i}.c" for i in range(4000)]
    lines[2000] = diagnostic
    lines[2001] = "note: error: unrelated prose"
    body = "\n".join(lines)
    expected, stats = engine.compress(body, cfg=CFG, ref=REF)
    assert diagnostic in expected and "unrelated prose" not in expected
    assert len(expected.encode()) <= CFG.max_bytes
    assert _plan(body) is not None
    monkeypatch.setattr(engine, "_RUST_ELIDE", NATIVE)
    assert engine.compress(body, cfg=CFG, ref=REF) == (expected, stats)
