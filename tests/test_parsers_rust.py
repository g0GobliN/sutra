"""Differential tests for the optional Rust scanner behind ``parsers.find``.

The extension is built from ``rust/parsers-rs`` (see its README) and imported
by ``parsers._load_rust_scanner``; these tests skip when it is absent so a
plain source checkout and an installed wheel still run the suite.
"""

from __future__ import annotations

import ast
import importlib
import random
from pathlib import Path

import pytest

parsers = importlib.import_module("sutra_plugin.parsers")

SCANNER = parsers._RUST_SCANNER
pytestmark = pytest.mark.skipif(
    SCANNER is None, reason="rust/parsers-rs extension not built"
)

REGISTRY = parsers.PARSER_REGISTRY
ROOT = Path(__file__).resolve().parent.parent


def python_name(text: str) -> str | None:
    """Detection result of the pure-Python loop (the reference)."""
    found = REGISTRY._find_python(text)
    return found.name if found is not None else None


def rust_name(text: str) -> str | None:
    matches = SCANNER.find(text)
    assert len(matches) <= 1
    return matches[0][0] if matches else None


def assert_same(text: str) -> None:
    assert rust_name(text) == python_name(text), repr(text[:200])


def corpus_payloads() -> list[str]:
    """Every string payload in the parser tests plus any fixture files."""
    payloads: list[str] = []
    tree = ast.parse((ROOT / "tests" / "test_parsers.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            payloads.append(node.value)
    fixtures = ROOT / "tests" / "fixtures"
    if fixtures.is_dir():
        for path in sorted(fixtures.rglob("*")):
            if path.is_file() and path.stat().st_size <= 2_000_000:
                payloads.append(path.read_text(encoding="utf-8", errors="replace"))
    return payloads


FAMILY_PAYLOADS = {
    "tsc": "src/a.ts(3,5): error TS2322: Type 'string' is not assignable.\n",
    "jest": "PASS src/a.test.ts\n  ● fails\nTest Suites: 1 failed\nTests:       2 failed\n",
    "vitest": " × suite > case\nTest Files  1 failed (1)\nTests  2 failed (2)\n",
    "pytest": "============ test session starts ============\n"
    "FAILED tests/test_a.py::test_x - AssertionError\n"
    "FAILURES\nshort test summary info\n",
    "cargo-test": "running 2 tests\ntest a ... ok\ntest b ... FAILED\n"
    "test result: FAILED. 1 passed; 1 failed\nfailures:\n",
    "go-test": "--- FAIL: TestX (0.00s)\nFAIL\tpkg\t0.1s\nok  \tpkg2\t0.2s\n",
    "mypy": "a.py:3: error: bad type\nnote: see docs\nFound 1 error in 1 file\n",
    "cargo-check": "error[E0308]: mismatched types\n --> src/main.rs:3:5\n"
    "error: could not compile `x`\n",
    "go-compiler": "./main.go:3:5: undefined: x\n",
    "python-traceback": 'Traceback (most recent call last):\n  File "a.py", line 1\n'
    "ValueError: boom\n",
    "eslint": "./src/a.ts\n  2 problems (1 error, 1 warning)\n  no-unused-vars\n",
    "npm": "npm ERR! code E404\n",
    "pnpm": "::::::::::::\nerror 404\nECONNREFUSED\n",
    "yarn": "yarn install v1.22.19\nerror Error: boom\n[1/4] Resolving\n",
    "docker": "#1 [internal] load build definition\nERROR: failed to solve\n",
    "node-stack-trace": "TypeError: x is not a function\n    at Object.<anonymous> (/a.js:1:1)\n",
    "ansible": 'host1 | SUCCESS => {"changed": true}\n',
    "helm": "NAME\tCHART\tVERSION\nmy\tnginx\t1.2.3\n",
    "argocd": "NAME\tSYNCPOLICY\tSTATUS\napp\tdefault\tSynced\n",
    "flux": "NAME\tAGE\tREADY\nsrc\t2d\tTrue\n",
    "talosctl": "NODE\tROLE\tSTATUS\nn1\tcontrolplane\tReady\n",
    "cilium": "NAME\tCONTROLLER\tSTATUS\nc\tx\tOk\n",
    "istioctl": "NAME\tMESH\tSTATUS\np\tdefault\tOk\n",
    "velero": "NAME\tEXPIRES\tSTATUS\nb\t30d\tCompleted\n",
    "operator-sdk": "NAME\tCOMMIT\tSTATUS\nm\tabc\tOk\n",
    "kubebuilder": "NAME\tVERSION\tSTATUS\np\tv1\tOk\n",
}


def _control_bytes() -> list[str]:
    """Whitespace and ANSI sequences that detection and stripping touch."""
    return [
        "",
        " ",
        "\t",
        "\n",
        "\r",
        "\r\n",
        "\x1b[31m",
        "\x1b[0m",
        "\x1b[1;32m",
    ]


def _tool_markers() -> list[str]:
    """One distinctive fragment per registered parser family."""
    return [
        "error TS1",
        "error TS０１",
        "PASS",
        "FAIL",
        "●",
        "×",
        "Test Suites:",
        "Tests:",
        "Tests ",
        "test session starts",
        "PASSED",
        "FAILED",
        "FAILURES",
        "short test summary info",
        "test result:",
        "running ",
        "failures:",
        "--- FAIL:",
        "--- PASS:",
        "ok  ",
        "FAIL\t",
        ": error:",
        "error:",
        "note:",
        "Found 2 errors",
        "error[E1]",
        "--> a.rs:1:2",
        "./x.go:1:2:",
        "Traceback (most recent call last):",
        "problems",
        "no-",
        "./a.ts",
        "npm ERR!",
        "::::::::::",
        "error ",
        "ECONNREFUSED",
        "yarn install v",
        "error Error:",
        "[1/4]",
    ]


def _text_samples() -> list[str]:
    """Structural, Unicode and boundary cases the predicates must agree on."""
    return [
        "#1 [1/2]",
        "ERROR:",
        "failed to solve",
        "TypeError:",
        "    at ",
        "at ",
        " | ",
        " => ",
        "key: value",
        "key=value",
        "\t|\t",
        "|",
        "日本語",
        "é",
        "🎉",
        "Σ",
        "A_1",
        "-x",
        "--",
        "chart",
        "age",
        "role",
        "controller",
        "mesh",
        "expires",
        "commit",
        "version",
        "syncpolicy",
        "ansible",
        "storage",
        "x" * 40,
        "{}",
        '"a": 1',
        "{",
        "}",
        "[",
        "]",
        "a" * 200,
    ]


def _fragments() -> list[str]:
    return _control_bytes() + _tool_markers() + _text_samples()


def generated_payloads(count: int = 600) -> list[str]:
    rng = random.Random(20261203)
    frags = _fragments()
    payloads: list[str] = []
    for _ in range(count):
        lines = []
        for _ in range(rng.randint(0, 12)):
            parts = [rng.choice(frags) for _ in range(rng.randint(0, 4))]
            lines.append("".join(parts))
        joins = ["\n", "\r", "\r\n", "\n\n", "\x1c", "\u2028"]
        text = ""
        for i, line in enumerate(lines):
            text += line
            if i + 1 < len(lines):
                text += rng.choice(joins)
        payloads.append(text)
    return payloads


def test_extension_matches_python_over_corpus() -> None:
    payloads = corpus_payloads()
    assert payloads
    for text in payloads:
        assert_same(text)


def test_extension_matches_python_per_family() -> None:
    for family, text in FAMILY_PAYLOADS.items():
        assert python_name(text) == family, family
        assert_same(text)


def test_extension_matches_python_edge_cases() -> None:
    one_megabyte = ("line of output %d\n" % 42) * 44_000
    ansi = "\x1b[1m\x1b[32mPASS\x1b[0m src/a.test.ts\n● ok\n"
    cases = [
        "",
        " ",
        "\n",
        "\r",
        "\r\n",
        "\x1c",
        "\u2028",
        "no newline at end",
        ansi,
        "line1\rline2\rline3",
        "line1\r\nline2\r\nline3",
        "\x1b[2J\x1b[Hscreen cleared",
        "🎉 error TS1 pass",
        "日本語 ● × ● test",
        "ΣΟΦΟΣ tests",
        "a\tb\n1\t2",
        "chart\tversion\nx\t1.2.3",
        "storage\tage\nx\ty",
        "a--b",
        "--a--",
        '{"a": 1, "b": [2, 3]}',
        "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b",
        "Traceback (most recent call last):\nValueError: x\n",
        one_megabyte,
    ]
    for text in cases:
        assert_same(text)


def test_extension_matches_python_on_generated_payloads() -> None:
    for text in generated_payloads():
        assert_same(text)


def test_word_in_matches_python_boundaries() -> None:
    words = [
        "age",
        "chart",
        "role",
        "commit",
        "version",
        "mesh",
        "no",
        "",
        "-",
        "a",
        "é",
        "🎉",
        "a-b",
        "..",
    ]
    texts = [
        "",
        "age",
        "storage age",
        "xage",
        "agex",
        "age-x",
        "_age",
        "age_1",
        "AGE age",
        "é age é",
        "日本 age 語",
        "a--b",
        "--a--",
        "-----",
        "chart\tversion",
        "\x1cage\x1c",
        "🎉age🎉",
        "a\nage\nb",
        "no-unused no- no-1 noun",
        "x" * 1000 + " age " + "y" * 1000,
    ]
    for word in words:
        for text in texts:
            assert SCANNER.word_in(text, word) == parsers._word_in(text, word), (
                word,
                text,
            )


def test_word_in_generated_pairs() -> None:
    rng = random.Random(4242)
    alphabet = "ab-_. é1\t🎉Σ"
    for _ in range(600):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        word = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 4)))
        assert SCANNER.word_in(text, word) == parsers._word_in(text, word), (word, text)


def test_find_uses_extension_and_fails_open(monkeypatch) -> None:
    text = FAMILY_PAYLOADS["pytest"]
    expected = python_name(text)

    def explode(self, value):  # pragma: no cover - proves the fast path ran
        raise AssertionError("pure-Python path must not run")

    monkeypatch.setattr(type(REGISTRY), "_find_python", explode)
    assert REGISTRY.find(text).name == expected
    monkeypatch.undo()

    def broken(value):
        raise RuntimeError("simulated native failure")

    monkeypatch.setattr(SCANNER, "find", broken)
    assert REGISTRY.find(text) is None


def test_registry_falls_back_when_order_drifts(monkeypatch) -> None:
    text = FAMILY_PAYLOADS["jest"]
    expected = python_name(text)
    monkeypatch.setattr(REGISTRY, "_rust_ok", False)
    assert REGISTRY.find(text).name == expected


def test_extension_reports_detection_order() -> None:
    assert tuple(SCANNER.parser_order()) == tuple(p.name for p in REGISTRY)


def test_scanner_order_matches_the_registry():
    """The Rust dispatch order is the Python registration order, exactly.

    A drift here would silently disable the fast path (`_freeze` compares the
    snapshot) or, worse, pick a different parser for an ambiguous payload.
    """
    assert SCANNER.parser_order() == [p.name for p in REGISTRY._parsers]


def test_word_boundary_table_agrees_beyond_ascii() -> None:
    """The generated ``\\w`` table must not drift from Python's on a sampled range.

    ``chars.rs`` pins the Unicode database of the Python that generated it, so
    a Python upgrade could widen ``\\w`` and leave the Rust scanner deciding
    boundaries differently. Sampling code points across the BMP keeps a drift
    from slipping through while staying cheap.
    """
    for code_point in range(0x80, 0x2000, 37):
        char = chr(code_point)
        text = f"x{char}y z"
        for word in ("x", "y", "z"):
            assert SCANNER.word_in(text, word) == parsers._word_in(text, word), (
                hex(code_point),
                word,
            )


@pytest.mark.parametrize("parser,diagnostic", [
    (parsers.TscParser(), "a.ts: error TS123: duplicate"),
    (parsers.GoCompilerParser(), "./main.go:3:22: unused"),
])
def test_compiler_selection_matches_python(monkeypatch, parser, diagnostic):
    select = getattr(SCANNER, "compiler_lines", None)
    if select is None:
        pytest.skip("older scanner")
    line = "\x1b[31m" + diagnostic + " 名\x1b[0m\r\n"
    text = "header\n" + line * 90 + "\nnoise\n" + diagnostic
    kept = line * 90 + diagnostic
    assert select(parser.name, text) == kept
    for size in (1, 64, 256, 8192):
        limits = parsers.Limits(size, 128, 64)
        actual = parser.compress(text, limits)
        expected = parser._emit([kept], text, limits)
        assert actual.text == expected.text
        assert actual.omitted_bytes == expected.omitted_bytes
