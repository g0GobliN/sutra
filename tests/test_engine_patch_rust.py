"""Differential tests for the optional Rust patch detector.

The extension is built from ``rust/engine-rs`` (see its README) and imported
by ``engine._load_rust_patch_detector``; the tests skip when it is absent so a
plain source checkout and an installed wheel still run the suite.
"""

from __future__ import annotations

import ast
import importlib
import json
import random
from pathlib import Path

import pytest

engine = importlib.import_module("sutra_plugin.engine")

pytestmark = pytest.mark.skipif(
    engine._RUST_PATCH is None, reason="rust/engine-rs extension not built"
)

ROOT = Path(__file__).resolve().parent.parent

HANDCRAFTED = [
    "",
    "hello\nworld",
    "# heading\n\nbody\n",
    "diff --git a/x b/x\n+1\n",
    "--- a/x\n+++ b/x\n@@ -1 +1 @@\n",
    "--- x\n+++ y\n",
    "--- x\n\n+++ y\n",
    "1|--- a/x\n2|+++ b/x\n",
    # `\d` in Python is Unicode `Nd`; a mid-line prefix is not anchored.
    "\u0661|--- a/x\n\u0662|+++ b/x\n",
    "x 1|y\n--- a/x\n+++ b/x\n",
    "12|diff --git a/x b/x\n",
    "1|plain text\n2|more text\n",
    "2c2\n< old\n---\n> new\n",
    "2c2\n< old\n",
    "2c2\n> new\n",
    "< old\n> new\n",
    "2c2\n< old\n> new\n",
    "\u0663|--- a/x\n\u0663|+++ b/x\n",
    "\u0663|plain\n",
    "line\u0085--- a/x\u0085+++ b/x",
    "line\u2028--- a/x\u2029+++ b/x",
    "a\r\n--- a/x\r\n+++ b/x\r\n",
    "x\n--- a/x\n+++ b/x\n@@\n",
    "+1\n-1\n",
    "  @@ hunk\n",
    "--- a/x\n\n\n+++ b/x",
    "--- a/x\n+++ b/x\n   ",
    "\x0b--- a/x\x0c+++ b/x",
    "\x1c--- a/x\x1d+++ b/x",
]


def _string_constants() -> list[str]:
    """Every string literal in the engine test modules, as an extra corpus."""
    values: list[str] = []
    for path in sorted(ROOT.glob("tests/test_engine*.py")):
        if path.name == Path(__file__).name:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - defensive
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                values.append(node.value)
    return values


def _random_payloads(count: int) -> list[str]:
    rng = random.Random(0xC0DE)
    pieces = ["--- a/x", "+++ b/x", "@@ -1 +1 @@", "diff --git a/x b/x",
              "1|", "2|", "12c12", "< old", "> new", "", "text", "  ",
              "3,4c5", "a", "\r", "\u0663|"]
    return ["\n".join(rng.choice(pieces) for _ in range(rng.randint(1, 8)))
            for _ in range(count)]


CASES = HANDCRAFTED + _string_constants() + _random_payloads(500)
GOLDEN = {
    text: bool(expected)
    for text, expected in json.loads(
        (ROOT / "tests" / "fixtures" / "golden_patch.json").read_text(encoding="utf-8")
    )["cases"]
}


@pytest.mark.parametrize("text", CASES)
def test_patch_detection_matches_golden(text: str) -> None:
    assert engine._RUST_PATCH.looks_like_patch(text) is GOLDEN[text]


def test_engine_uses_the_extension() -> None:
    assert engine._RUST_PATCH is not None
    assert engine._looks_like_patch("--- a/x\n+++ b/x\n") is True
    assert engine._looks_like_patch("just prose") is False
