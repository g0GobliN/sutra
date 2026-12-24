"""Known-answer coverage for the single Rust patch detector.

The legacy Python detector was removed from the runtime; these golden answers
were recorded from it before removal. The prefilter tests also pin that the
Rust implementation stays a decision superset, never a false negative.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN = {
    text: bool(expected)
    for text, expected in json.loads(
        (REPO_ROOT / "tests" / "fixtures" / "golden_patch.json").read_text(encoding="utf-8")
    )["cases"]
}

SHAPES = [
    ("diff --git a/x b/x", True),
    ("--- a/x\n+++ b/x", True),
    ("@@ -1 +1 @@", True),
    ("2c2\n< old\n> new", True),
    ("1,2c1,2\n< a\n---\n> b", True),
    ("1|--- a/x\n2|+++ b/x", True),
    ("< old\n> new", False),
    ("# heading\n\nbody\n", False),
    ("  diff --git x", False),
    ("--- a\x1f+++ b", False),
    ("", False),
]


def rust_detector(engine_module):
    detector = engine_module._RUST_PATCH
    if detector is None:
        pytest.skip("the Rust patch detector is not built in this checkout")
    return detector


@pytest.mark.parametrize("text,expected", SHAPES)
def test_detector_agrees_with_golden_shapes(sutra, text, expected):
    assert rust_detector(sutra.engine).looks_like_patch(text) is expected
    assert GOLDEN[text] is expected
    assert sutra.engine._looks_like_patch(text) is expected


def test_change_command_block_is_a_patch(sutra):
    detector = rust_detector(sutra.engine)
    assert detector.looks_like_patch("2c2\n< old\n---\n> new\n") is True
    assert detector.looks_like_patch("< old\n> new\n") is False


def test_detector_matches_golden_on_random_and_separator_cases(sutra):
    detector = rust_detector(sutra.engine)
    checked = 0
    for text, expected in GOLDEN.items():
        if "\r" in text or "\n" in text or "diff" in text or "---" in text or "+++" in text:
            assert detector.looks_like_patch(text) is expected, repr(text)
            checked += 1
    assert checked > 100


def test_head_literals_not_adjacent_is_not_a_patch(sutra):
    detector = rust_detector(sutra.engine)
    text = "# Title\n\n---\n\nprose\n\n+++ b/x\n"
    assert detector.looks_like_patch(text) is GOLDEN[text]
    assert detector.looks_like_patch("--- see the notes\n") is False


def test_every_rust_test_attribute_is_followed_by_a_test():
    source = (REPO_ROOT / "rust" / "sutra-core" / "src" / "patch.rs").read_text()
    lines = source.splitlines()
    stacked = [index + 1 for index, line in enumerate(lines[:-1])
               if line.strip() == "#[test]" and lines[index + 1].strip() == "#[test]"]
    assert not stacked, f"stacked #[test] at lines {stacked}"
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("fn ") or not stripped.endswith("() {"):
            continue
        if not stripped.startswith("fn the_") and not stripped.startswith("fn a_"):
            continue
        window = [entry.strip() for entry in lines[max(0, index - 4):index]]
        assert "#[test]" in window, f"{stripped} looks like a test with no #[test]"
