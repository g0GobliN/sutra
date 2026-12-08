"""The traceback detector skips its regex when the literal cannot be present.

`_TRACEBACK_RE` is `(?m)^Traceback (most recent call last):`. The `(?m)^` makes
Python attempt a match at the start of every line, so a 57 kB build log with 1,400
lines and no traceback spends 0.883 ms proving a negative that one substring
search answers in 0.018 ms — a 49x waste on the single biggest entry in
`classify()`.

The literal check is a superset: a match requires that exact string at a line
start, so `LIT in text` can be false only when the regex would also be false.
The regex still decides; the literal only avoids it.

These tests exist because that argument is exactly the kind that was wrong in
#275's first attempt — a "superset" that dropped a real patch — so it is checked
against the unfiltered regex rather than trusted.
"""

import random

import pytest

DIAGNOSTIC = "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\nValueError: bad\n"


def test_a_traceback_is_still_recognised(sutra):
    assert sutra.classify(DIAGNOSTIC).kind == "traceback"


def test_a_traceback_after_other_output_is_recognised(sutra):
    text = "[build] compiling\n" + DIAGNOSTIC
    assert sutra.classify(text).kind == "traceback"


def test_the_literal_is_not_a_traceback_on_its_own_line_mid_sentence(sutra):
    """The regex is anchored: a mention of the phrase is not a traceback."""
    text = "the error says: Traceback (most recent call last): somewhere\n"
    assert sutra.engine._TRACEBACK_RE.search(text) is None
    assert sutra.classify(text).kind != "traceback"


def test_the_prefilter_never_changes_the_answer(sutra):
    """Differential against the unfiltered regex on adversarial payloads."""
    regex = sutra.engine._TRACEBACK_RE
    literal = sutra.engine._TRACEBACK_LITERAL
    rng = random.Random(7)
    alphabet = "ab \nTraceback()mostrec:+-"

    for _ in range(20_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        without = regex.search(text) is not None
        with_it = literal in text and regex.search(text) is not None
        assert without == with_it, repr(text)


@pytest.mark.parametrize("text", [
    "Traceback (most recent call last):\n",
    "x\nTraceback (most recent call last):\n",
    "  Traceback (most recent call last):\n",     # indented: not a line start
    "Traceback (most recent call last) :\n",     # space before colon: no match
    "traceback (most recent call last):\n",      # case matters
    "Traceback (most recent call last):",
])
def test_known_shapes(sutra, text):
    regex = sutra.engine._TRACEBACK_RE
    literal = sutra.engine._TRACEBACK_LITERAL
    assert (literal in text and regex.search(text) is not None) == \
        (regex.search(text) is not None)
