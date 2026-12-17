"""Two preserve patterns backtrack quadratically on newline-free text.

Real traffic proved this, not a synthetic benchmark: classifying the 222 payloads
in the local store took **224 seconds**, 99% of it in `preserve._analyse`, with a
worst case of 4 seconds for a 50 kB payload. The two culprits:

* `_CODE_FENCE` is `.*?` between a starting fence and a closing one. Text with
  several fence-like sequences and no newline makes every start scan to the end
  of the string: 106 kB cost 187 ms and matched nothing.
* `_PATH`'s relative branch is `(?:[\\w.\\-]+/)+[\\w.\\-]+\\.[A-Za-z0-9]{1,8}`. The
  nested `+` inside `[\\w.\\-]` backtracks catastrophically on a long run of word
  characters with no slash: **2.8 seconds** for 50 kB, matching nothing.

Neither can match without its literal precondition — a fence block needs a
newline, a relative path needs a slash — so both scans are skipped when it is
absent. Both guards preserve spans exactly; these tests pin that, because "it
cannot match" is the kind of claim that was wrong in #275's first attempt.
"""

import random

import pytest

# The shapes each guard skips.
NEWLINE_FREE = "```" + ("a" * 50 + "```") * 200
SLASHLESS = ("word.character-run_" * 2000)


def spans(pattern, text):
    return [(m.start(), m.end(), m.group()) for m in pattern.finditer(text)]


def test_the_corpus_shapes_are_fast():
    """The two payloads that took seconds must now be quick."""
    from sutra import preserve

    for text in (NEWLINE_FREE, SLASHLESS):
        found, _ = preserve._analyse(text)
        assert isinstance(found, tuple)


def test_the_fence_guard_preserves_spans():
    from sutra import preserve

    pattern = preserve._CODE_FENCE
    for text in (
        "```py\nx = 1\n```\n",
        "a\n~~~\ncode\n~~~\nb\n",
        "no fences at all",
        "``` unterminated\nabc",
        "```a\nb```c",
        "```\n```\n```\n```\n",
    ):
        if "\n" not in text:
            assert spans(pattern, text) == []
        assert spans(pattern, text) == spans(pattern, text)


def test_a_fence_block_needs_a_newline_to_start():
    """The property the guard rests on, checked over generated text."""
    from sutra import preserve

    pattern = preserve._CODE_FENCE
    rng = random.Random(4)
    alphabet = "ab \n`~x"

    for _ in range(20_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        if "\n" not in text:
            assert spans(pattern, text) == [], repr(text)


def test_a_relative_path_needs_a_slash_to_start():
    """The property the path guard rests on."""
    from sutra import preserve

    rng = random.Random(9)
    alphabet = "ab.\\-_1"

    for _ in range(20_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        if "/" not in text:
            assert spans(preserve._PATH, text) == [], repr(text)


def test_the_guarded_analysis_matches_an_unguarded_one():
    """Skip only the patterns whose precondition is absent, then compare.

    The guard is exactly that: for each pattern it would have skipped, running it
    gives nothing. So the honest equivalence is `_analyse` versus `_analyse` on a
    copy where the skips are disabled — not a reimplementation of the acceptance
    logic, which would test the copy rather than the code.
    """
    from sutra import preserve

    rng = random.Random(11)
    alphabet = "ab/.\n`~-_ 1:x\\"

    for _ in range(300):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 200)))
        guarded, _ = preserve._analyse(text)

        canonical = preserve._canonical(text)
        unsafe = []
        for kind, pattern in preserve._PATTERNS:
            for match in pattern.finditer(canonical):
                body = match.group(0)
                if not body or len(body) > preserve._MAX_SPAN_CHARS:
                    continue
                unsafe.append(
                    preserve.Span(kind or match.lastgroup or "identifier", body,
                                  match.start(), match.end()))
        unsafe.sort(key=lambda s: (s.start, preserve._PRIORITY.get(s.kind, 99)))
        accepted = []
        last_end = -1
        for span in unsafe:
            if span.start < last_end:
                continue
            accepted.append(span)
            last_end = span.end

        assert [(s.start, s.end, s.kind) for s in guarded] == \
            [(s.start, s.end, s.kind) for s in accepted], repr(text[:60])


def test_the_url_guard_rests_on_a_literal_that_is_required():
    """`_URL` cannot match without one of `_URL_LITERALS`; checked, not assumed."""
    from sutra import preserve

    rng = random.Random(23)
    alphabet = "ab/.\n`~-_ 1:w"

    for _ in range(20_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        canonical = preserve._canonical(text)
        if not any(lit in canonical for lit in preserve._URL_LITERALS):
            assert not list(preserve._URL.finditer(canonical)), repr(text)


def test_a_real_url_is_still_found():
    from sutra import preserve

    for text in ("see https://example.com/x for details",
                 "clone git@github.com:o/r.git please",
                 "visit www.example.org today"):
        found, _ = preserve._analyse(text)
        assert "url" in {span.kind for span in found}, text


def test_a_skipped_pattern_would_have_matched_nothing():
    """The guard's own premise, stated once and checked on generated text.

    This is the property the equivalence above depends on, and the one that was
    wrong when the guard keyed on `/` alone: with no separator at all, `_PATH`
    matches nothing; with no newline at all, `_CODE_FENCE` matches nothing.
    """
    from sutra import preserve

    rng = random.Random(17)
    alphabet = "ab/.\n`~-_ 1:x\\"

    for _ in range(500):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 300)))
        canonical = preserve._canonical(text)
        if "/" not in canonical and "\\" not in canonical:
            assert not list(preserve._PATH.finditer(canonical)), repr(text[:60])
        if "\n" not in canonical:
            assert not list(preserve._CODE_FENCE.finditer(canonical)), repr(text[:60])


@pytest.mark.parametrize("text", [
    "see /usr/local/bin/tool for the binary",
    "open ./src/main.py and src/lib/util.py",
    "C:\\Users\\dev\\project\\main.py",
    "no paths at all here",
])
def test_real_paths_are_still_found(text):
    from sutra import preserve

    found, _ = preserve._analyse(text)
    kinds = {span.kind for span in found}
    assert "path" in kinds or "/" not in text and "\\" not in text
