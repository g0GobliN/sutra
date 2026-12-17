"""Differential tests for the optional Rust port of ``language.py``.

The extension is built from ``rust/language-rs`` (see its README). Nothing wires
it into ``language.py`` yet, so these tests load it by path, compare every entry
point against the Python reference, and skip when the extension is absent — a
plain source checkout and an installed wheel must both keep running.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CRATE = ROOT / "rust" / "language-rs"
_PACKAGE = "_sutra_language_rs"


def _load_rust_language():
    init = CRATE / "python" / "language_rs" / "__init__.py"
    if not init.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = module
    try:
        spec.loader.exec_module(module)
    except ImportError:  # pragma: no cover - extension not built for this Python
        sys.modules.pop(_PACKAGE, None)
        return None
    return module


RUST = _load_rust_language()
language = importlib.import_module("sutra_plugin.language")

pytestmark = pytest.mark.skipif(
    RUST is None, reason="rust/language-rs extension not built"
)

FUNCTIONS = ("compress_line", "compress_text", "compress_tool_description")


def _call(module, name: str, text: str):
    try:
        return ("ok", getattr(module, name)(text))
    except Exception as exc:  # noqa: BLE001 - the type and text are the comparison
        return ("error", type(exc).__name__, str(exc))


def assert_same(name: str, text: str) -> None:
    expected = _call(language, name, text)
    actual = _call(RUST, name, text)
    assert actual == expected, (name, repr(text[:300]), expected, actual)


def corpus_payloads() -> list[str]:
    """Every string constant in ``tests/test_language.py``."""
    payloads: list[str] = []
    tree = ast.parse((ROOT / "tests" / "test_language.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            payloads.append(node.value)
    return payloads


EDGE_CASES = [
    "",
    " ",
    "\t",
    "\n",
    "\r\n",
    "\x1c",
    "\x1f",
    "\u2028",
    "\x0b",
    "[sutra:abc] kept",
    "  [sutra:abc] kept  ",
    "```\nIn order to x\n```",
    "~~~\nprior to now\n~~~",
    "```py\nx = 1\n```\ntrailing prose in order to work",
    "Please note that this is important.",
    "also note that in order to work you must",
    "pls remember that prior to now it was so",
    "Note: this is a note that works",
    "This is so, which means that it works.",
    "This is so, which means it works.",
    "this is so, and that means it works",
    "this is so, which is why it works",
    "In order to make use of it, prior to now.",
    "The the duplicate word appears here.",
    "The THE duplicate case-insensitively here.",
    "word-word word-word stays",
    "It is long enough to count as a sentence, yes. It is long enough to count as a sentence, yes.",
    "Short one. Short one.",
    "In order to go, in order to go, in order to go.",
    "\u0130n order to break the map",
    "ba\u017fically the fold",
    "BASICALLY IT IS FINE",
    "\u212aindly",
    "\u0131n order to",
    "In order to",
    "in order to",
    "  in order to  ",
    "please",
    "actually",
    "kindly",
    "the fact that due to the fact that",
    "due to the fact that despite the fact that",
    "In the process of it should be noted that",
    "a number of a majority of a large number of",
    "x" * 70000,
    ("In order to work, prior to now. " * 3000)[:65000],
    "line\n" * 20000,
    'code "in order to" stays',
    "if x == 1: prior to now",
    "`in order to` stays",
    "${in order to}",
    "{{in order to}}",
    "-> in order to",
    "a::b in order to",
    "semi; in order to",
    "\ttabbed in order to",
    "no\u00a0break in order to",
    "日本語 in order to 中文",
    "🎉 please 🎉",
]


FRAGMENTS = [
    "",
    " ",
    "  ",
    "in order to",
    "In order to",
    "prior to",
    "due to the fact that",
    "basically",
    "please",
    "actually",
    "the fact that",
    ", which means that",
    ", which means",
    ", and that means",
    ", which is why",
    "note that",
    "note that ",
    "that",
    "the the",
    "word word",
    "THE THE",
    "sentence.",
    "sentence!",
    "sentence?",
    "A" * 40,
    "x",
    "```",
    "~~~",
    "[sutra:1]",
    '"quoted"',
    "=",
    "{",
    "}",
    "\t",
    "\x1c",
    "\u2028",
    "İ",
    "ſ",
    "K",
    "ı",
    "日本語",
    "🎉",
    "period.",
]


def generated_payloads(count: int = 400) -> list[str]:
    rng = random.Random(20261204)
    joins = ["\n", "\n\n", "\r\n", " ", "\x1c", "\u2028"]
    payloads: list[str] = []
    for _ in range(count):
        parts = [rng.choice(FRAGMENTS) for _ in range(rng.randint(0, 8))]
        payload = ""
        for index, part in enumerate(parts):
            payload += part
            if index + 1 < len(parts):
                payload += rng.choice(joins)
        payloads.append(payload)
    return payloads


def recorded_payloads() -> list[tuple[str, str]]:
    cases = CRATE / "cases.jsonl"
    if not cases.is_file():
        return []
    rows: list[tuple[str, str]] = []
    for line in cases.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        case = json.loads(line)
        args = case.get("args") or []
        if case.get("fn") in FUNCTIONS and len(args) == 1 and isinstance(args[0], str):
            rows.append((case["fn"], args[0]))
    return rows


def test_extension_matches_python_over_corpus() -> None:
    payloads = corpus_payloads()
    assert payloads
    for text in payloads:
        for name in FUNCTIONS:
            assert_same(name, text)


def test_extension_matches_python_on_edge_cases() -> None:
    for text in EDGE_CASES:
        for name in FUNCTIONS:
            assert_same(name, text)


def test_extension_matches_python_on_generated_payloads() -> None:
    for text in generated_payloads():
        for name in FUNCTIONS:
            assert_same(name, text)


def test_extension_replays_every_recorded_case() -> None:
    rows = recorded_payloads()
    assert len(rows) >= 300
    for name, text in rows:
        assert_same(name, text)


def test_extension_matches_python_on_phrase_map() -> None:
    assert RUST.phrases() == language.phrases()
    assert isinstance(RUST.phrases(), tuple)


def test_known_python_keyerror_is_reproduced() -> None:
    ## `İ`.lower() is two code points, so the reference's phrase index misses.
    with pytest.raises(KeyError):
        language.compress_line("İn order to break the map")
    with pytest.raises(KeyError):
        RUST.compress_line("İn order to break the map")
