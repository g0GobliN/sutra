"""The Rust patch detector stays a superset of the Python reference.

`looks_like_patch` checks four literals (`diff --git `, `--- a/`, `+++ b/`,
`@@ `), a `--- `/`+++ ` pair, and a `< ` at byte zero or after an LF, before it
runs the anchored regexes. Measured 1.037 ms -> 0.041 ms on a 57 kB build log (25x): the
common payload has no marker at all, so the literals turn a line-by-line regex
pass into a memchr scan.

**The filter is a superset, not a decider.** It can admit a payload the checks
then reject — that direction is safe. It must never reject one the checks would
accept, and every test here is aimed at that direction only. `candidate_is_patch`
still decides; the filter only avoids the regex when the answer is certainly no.

The first version of this filter was wrong and a Rust unit test caught it: it
missed `2c2\n< old\n---\n> new` because a change-command diff contains none of
the regex markers. These tests exist because that case was found by running, not
by reading.
"""

import random
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Shapes that must be classified the same way by both implementations.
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
def test_both_implementations_agree_on_known_shapes(sutra, text, expected):
    detector = rust_detector(sutra.engine)
    assert detector.looks_like_patch(text) is expected
    assert sutra.engine._looks_like_patch_python(text) is expected


def test_the_two_implementations_agree_on_random_payloads(sutra):
    """Adversarial alphabet: line markers, diff punctuation, control characters."""
    detector = rust_detector(sutra.engine)
    rng = random.Random(11)
    alphabet = "ab \n-+@dfitg/.0123|<>c\r\t"

    # 50,000 keeps this file under a second on a CI runner while still covering
    # the alphabet broadly; the 200,000 figure in the PR body was measured by hand
    # against this same generator. The targeted change-command fuzz below is the
    # test that covers this PR's actual regression class.
    for _ in range(50_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 45)))
        assert detector.looks_like_patch(text) == \
            sutra.engine._looks_like_patch_python(text), repr(text)


def test_the_two_implementations_agree_on_change_command_blocks(sutra):
    """The regression class, fuzzed rather than hand-picked.

    A random byte alphabet almost never produces `NcN` + `< ` + `> `, which is
    exactly the shape the first prefilter dropped. This generator emits it
    directly, with CRLF variants, so the class is covered by fuzzing and not only
    by the two hand-written cases.
    """
    detector = rust_detector(sutra.engine)
    rng = random.Random(23)
    for _ in range(2_000):
        eol = rng.choice(["\n", "\r\n"])
        n = rng.randint(1, 40)
        command = rng.choice([
            f"{n}c{n}", f"{n}a{n + 1}", f"{n}d{n - 1}",
            f"{n},{n + 2}c{n},{n + 2}", "1,2d0",
        ])
        rows = []
        kind = rng.choice(["both", "lt", "gt", "none"])
        if kind in ("both", "lt"):
            rows.append(f"< old {n}")
        if kind == "both":
            rows.append("---")
        if kind in ("both", "gt"):
            rows.append(f"> new {n}")
        text = eol.join([command, *rows, ""])
        assert detector.looks_like_patch(text) == \
            sutra.engine._looks_like_patch_python(text), repr(text)


def test_a_change_command_diff_is_not_filtered_away(sutra):
    """The regression the literal prefilter introduced and this PR fixes.

    No `diff --git`, no `+++ b/`, no `@@` — a change-command block with `< ` and
    `> ` rows is a patch, and the filter has to let it through to the regex.
    """
    detector = rust_detector(sutra.engine)
    assert detector.looks_like_patch("2c2\n< old\n---\n> new\n") is True
    # And the same block at byte zero, where `\n< ` cannot match.
    assert detector.looks_like_patch("< old\n> new\n") is False
    assert sutra.engine._looks_like_patch_python("< old\n> new\n") is False


def test_both_head_literals_present_but_not_adjacent_is_still_admitted(sutra):
    """The head filter is a pair test, and this pins what that costs.

    `--- ` and `+++ ` anywhere is a superset of the two-line head check, so a
    markdown horizontal rule plus a `+++` elsewhere is admitted and pays for the
    regexes. The claim is only that correctness holds, not that the fast path is
    taken, so the test asserts the verdict, not the speed.
    """
    detector = rust_detector(sutra.engine)
    text = "# Title\n\n---\n\nprose\n\n+++ b/x\n"
    assert detector.looks_like_patch(text) == \
        sutra.engine._looks_like_patch_python(text)


def test_every_rust_test_attribute_is_followed_by_a_test():
    """A stacked #[test] silently stops the next function from running.

    `cargo test` reported 11 passing when only 9 were live: two consecutive
    `#[test]` attributes applied to one function and left the next one dead, and
    a missing attribute did the same. Neither is a compile error, so this reads
    the source and checks the shape.
    """
    source = (REPO_ROOT / "rust/sutra-core/src/patch.rs").read_text()
    lines = source.splitlines()

    stacked = [
        index + 1 for index, line in enumerate(lines[:-1])
        if line.strip() == "#[test]" and lines[index + 1].strip() == "#[test]"
    ]
    assert not stacked, f"stacked #[test] at lines {stacked}"

    # Every `fn ...()` inside the test modules must be preceded, eventually, by
    # `#[test]` — a helper is fine, but a fn named like a test is not.
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("fn ") or not stripped.endswith("() {"):
            continue
        if not stripped.startswith("fn the_") and not stripped.startswith("fn a_"):
            continue
        window = [entry.strip() for entry in lines[max(0, index - 4):index]]
        assert "#[test]" in window, f"{stripped} looks like a test with no #[test]"


def test_the_prefilter_is_not_a_decider(sutra):
    """A literal must never answer on its own: the change command is required."""
    detector = rust_detector(sutra.engine)
    # Contains `--- ` (a head literal) but `--- ` alone is not a patch.
    assert detector.looks_like_patch("--- see the notes\n") is False


def test_the_prefilter_admits_every_row_position_the_check_accepts(sutra):
    """The prefilter must be a superset of the change-command path.

    The reference matches rows with `^< ` under `re.MULTILINE`, which anchors only
    at the start of the string or after `\n`. So a row can only be reached from
    those two positions, and the filter admits exactly them. The other separators
    are in the list to prove the filter does *not* invent a row position for them:
    CR, VT and FF are line boundaries to `str.splitlines` but not to `(?m)^`.
    """
    detector = rust_detector(sutra.engine)
    # The separators Python's `(?m)^` actually honours, plus the ones that must
    # *not* be treated as line starts. Bare CR, VT and FF are in the list so the
    # test proves the filter does not invent a row position for them.
    separators = ["\n", "\r\n", "\r", "\x0b", "\x0c", " ", "\n\n"]

    checked = 0
    positives = 0
    for first in separators:
        for second in separators:
            for third in separators:
                text = f"2c2{first}< old{second}---{third}> new"
                checked += 1
                expected = sutra.engine._looks_like_patch_python(text)
                positives += 1 if expected else 0
                assert detector.looks_like_patch(text) == expected, repr(text)
    # Without this the test passes if both implementations regress together: the
    # loop only compares them. At least the LF-separated block is a real patch.
    assert positives >= 1, "no separator combination produced a patch to compare"
    # The aggregate check above would pass on the LF case alone, so the
    # non-anchoring separators are asserted negative explicitly.
    for sep in ("\r", "\x0b", "\x0c"):
        assert sutra.engine._looks_like_patch_python(
            f"2c2{sep}< old{sep}---{sep}> new") is False, sep
    assert sutra.engine._looks_like_patch_python("2c2\n< old\n---\n> new") is True


def test_the_reference_matches_rows_with_multiline_not_splitlines(sutra):
    """Why a bare CR is not a line start — asserted, not assumed.

    The change-command path reads rows with `_LT_RE`/`_GT_RE`, which are `^< `
    and `^> ` compiled with `re.MULTILINE`: those anchor at the start of the
    string and after `\n` only. `str.splitlines` appears exactly once in the
    reference, for the head check's first-two-lines extraction. So CR, VT and FF
    are line boundaries to `splitlines` but not to these row matches, and the
    prefilter must not admit them either.
    """
    import inspect
    import re

    engine = sutra.engine
    assert engine._LT_RE.flags & re.MULTILINE
    assert engine._GT_RE.flags & re.MULTILINE

    source = inspect.getsource(engine._looks_like_patch_python)
    assert source.count("splitlines") == 1, "splitlines moved into the row path"
    assert "_LT_RE.search" in source and "_GT_RE.search" in source

    # And the behaviour follows: a CR-separated block is not a patch in either.
    assert engine._looks_like_patch_python("2c2\r< old\r---\r> new") is False
    assert rust_detector(engine).looks_like_patch("2c2\r< old\r---\r> new") is False


def test_the_switch_selects_the_python_path(sutra):
    """`SUTRA_RUST_PATCH=0` still forces the reference implementation.

    The vacuous-pass risk is real: if the extension is not built, `_RUST_PATCH`
    is `None` whatever the flag says. So this asserts the detector is present
    *without* the flag first, then gone with it — one subprocess each.
    """
    import os as _os

    on = "import sutra.engine as e; print(e._RUST_PATCH is not None)"
    built = subprocess.run(
        [sys.executable, "-c", on], capture_output=True, text=True, timeout=120,
        cwd=REPO_ROOT,
        env={**_os.environ, "PYTHONPATH": str(REPO_ROOT), "SUTRA_RUST_PATCH": "1"})
    if built.stdout.strip() != "True":
        pytest.skip("the Rust patch detector is not built in this checkout")

    probe = (
        "import sutra.engine as e;"
        "print(e._RUST_PATCH is None, e._looks_like_patch('diff --git a/x b/x'),"
        " e._looks_like_patch('plain text'))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=120,
        cwd=REPO_ROOT,
        env={**_os.environ, "PYTHONPATH": str(REPO_ROOT),
             "SUTRA_RUST_PATCH": "0"})
    assert result.returncode == 0, result.stderr
    # The flag is off, and the public entry point still answers correctly
    # through the Python reference.
    assert result.stdout.strip() == "True True False", result.stdout
