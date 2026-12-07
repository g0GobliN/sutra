"""The Rust patch detector stays exact after its literal prefilter.

`looks_like_patch` now checks six literal markers and a leading `< ` before it
runs the anchored regex. Measured 1.037 ms -> 0.041 ms on a 57 kB build log (25x),
because the common payload has no patch marker at all and the literals turn that
into a memchr scan instead of a line-by-line regex pass.

The filter is exact by an argument, not by sampling: `diff_re` is anchored with
`(?m)^`, so every match begins at a line start and must contain one of its
alternatives' literals. But an argument is only as good as its counter-examples,
and the first version of this filter was wrong — it missed `2c2\n< old\n---\n>
new`, a change-command diff that contains no `diff --git`/`+++`/`@@` marker at
all. These tests exist because that case was found by running, not by reading.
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


def test_the_prefilter_is_not_a_decider(sutra):
    """A literal must never answer on its own: the change command is required."""
    detector = rust_detector(sutra.engine)
    # Contains `--- ` (a head literal) but `--- ` alone is not a patch.
    assert detector.looks_like_patch("--- see the notes\n") is False


def test_the_prefilter_admits_every_row_position_the_check_accepts(sutra):
    """The prefilter must be a superset of the change-command path.

    Python's `(?m)^` matches only at the start of the string or after `\n`, so a
    `< ` row can only be reached from those positions — but the filter's `\r< `
    case is deliberate slack, not a guess. This enumerates separators rather than
    assuming: if a row position the check accepts were dropped by the filter, a
    real patch would be classified as text.
    """
    detector = rust_detector(sutra.engine)
    # The separators Python's `(?m)^` actually honours, plus the ones that must
    # *not* be treated as line starts. Bare CR, VT and FF are in the list so the
    # test proves the filter does not invent a row position for them.
    separators = ["\n", "\r\n", "\r", "\x0b", "\x0c", " ", "\n\n"]

    checked = 0
    for first in separators:
        for second in separators:
            for third in separators:
                text = f"2c2{first}< old{second}---{third}> new"
                checked += 1
                assert detector.looks_like_patch(text) == \
                    sutra.engine._looks_like_patch_python(text), repr(text)
    assert checked == len(separators) ** 3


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
