"""A failure line quoted from an elided middle says when it was cut short.

``_salient_middle`` lifts lines that differ from their neighbours out of the
elided middle. It bounds each quote at ``_SALIENT_LINE_BYTES`` so one enormous
line cannot spend the head, and the bound used to be a plain slice: a 450-byte
failure line arrived ending mid-content with nothing to say bytes were missing.
"""

from __future__ import annotations

from conftest import plugin_module

engine = plugin_module("engine")

TRACEBACK_HEAD = "Traceback (most recent call last):\n"


def _long_frame() -> tuple[str, str]:
    """A traceback whose single rare frame is longer than the per-line bound."""
    frames = [f'  File "m{i}.py", line {i}, in h{i}' for i in range(600)]
    long = '  File "' + "p" * 200 + '", line 300, in ' + "q" * 250
    assert len(long) > engine._SALIENT_LINE_BYTES
    frames[300] = long
    return TRACEBACK_HEAD + "\n".join(frames) + "\nValueError: boom\n", long


def _unique_failure_in_a_log() -> str:
    """A plain log with one failure line that no neighbour shares a shape with."""
    lines = [f"2026-10-23T09:00:00Z INFO worker {i} tick ok" for i in range(4000)]
    lines[2000] = "ERROR short line kept whole: parity check failed"
    return "\n".join(lines) + "\n"


# --- the mark itself -------------------------------------------------------

def test_the_cut_mark_is_the_documented_wire_text():
    """An agent reads this string, so its exact value is pinned, not derived.

    The prompt preview writes the same words from its own module, and the Rust
    elision mirrors them again. Pinning the literal means changing one side
    without the others fails a test instead of showing an agent two different
    marks for the same fact.
    """
    assert engine.CUT_MARK == " [sutra: line cut]"


def test_a_line_over_the_bound_ends_with_the_mark_at_the_exact_bound():
    body = "ERROR " + "x" * 450
    out = engine._salient_middle(body, limit=1_024)
    assert out.endswith(engine.CUT_MARK), out[-40:]
    assert len(out) == engine._SALIENT_LINE_BYTES + len(engine.CUT_MARK)


def test_a_line_under_the_bound_is_unchanged():
    body = "ERROR " + "x" * 100
    out = engine._salient_middle(body, limit=1_024)
    assert out == body
    assert engine.CUT_MARK not in out


def test_the_mark_carries_no_recoverable_id():
    """It is a statement that the line continues, not a restore pointer."""
    assert "id=" not in engine.CUT_MARK
    assert engine.CUT_MARK.startswith(" [sutra: ")


# --- end to end through the engine seam ------------------------------------

def test_a_long_frame_from_the_elided_middle_is_marked(sutra):
    """The visible quote is the line's real prefix plus a mark, never a silent stop."""
    text, long = _long_frame()
    out, stats = sutra.compress(text, max_bytes=20_000)

    assert stats["rule"] == "traceback"
    marked = [line for line in out.splitlines() if line.endswith(engine.CUT_MARK)]
    assert len(marked) == 1, [line[-40:] for line in marked]
    assert marked[0].startswith(long[:engine._SALIENT_LINE_BYTES])
    assert len(marked[0]) == engine._SALIENT_LINE_BYTES + len(engine.CUT_MARK)


def test_a_short_frame_from_the_elided_middle_is_not_marked(sutra):
    """A line that fits is quoted whole; the mark would be a false alarm."""
    text, _ = _long_frame()
    short = '  File "handle_3890.py", line 300, in handle_3890'
    text = text.replace(
        '  File "' + "p" * 200 + '", line 300, in ' + "q" * 250, short)
    out, stats = sutra.compress(text, max_bytes=20_000)

    assert stats["rule"] == "traceback"
    assert short in out
    assert engine.CUT_MARK not in out


def test_a_marked_line_is_paid_for_out_of_the_head_budget():
    """The mark is charged, so a line that only fits unmarked is dropped."""
    body = "ERROR " + "x" * 450
    cost = engine._SALIENT_LINE_BYTES + len(engine.CUT_MARK) + 1

    assert engine._salient_middle(body, limit=cost).endswith(engine.CUT_MARK)
    assert engine._salient_middle(body, limit=cost - 1) == ""


def test_a_marked_line_stays_inside_the_rewrite_budget(sutra):
    text, _ = _long_frame()
    out, stats = sutra.compress(text, max_bytes=20_000)

    assert engine.CUT_MARK in out
    assert len(out.encode("utf-8")) <= 20_000


def test_text_the_original_already_marked_is_not_marked_twice(sutra):
    """A mark that arrived in the payload is content, not a reason to add another."""
    text = _unique_failure_in_a_log().replace(
        "ERROR short line kept whole: parity check failed",
        "ERROR short line kept whole: parity check failed" + engine.CUT_MARK)
    out, stats = sutra.compress(text, max_bytes=20_000)

    assert stats["changed"] is True
    assert out.count(engine.CUT_MARK) == 1


def test_a_cut_that_already_ends_with_the_mark_does_not_gain_a_second():
    line = "ERROR " + "x" * 500 + engine.CUT_MARK
    out = engine._cut_line(line)

    assert out.endswith(engine.CUT_MARK)
    assert out.count(engine.CUT_MARK) == 1
    assert len(out) == engine._SALIENT_LINE_BYTES + len(engine.CUT_MARK)


def test_content_already_ending_at_the_bound_is_not_marked_twice():
    """A fragment that already ends with the mark is content, not a second cut."""
    prefix = "ERROR "
    pad = engine._SALIENT_LINE_BYTES - len(prefix) - len(engine.CUT_MARK)
    fragment = prefix + "x" * pad + engine.CUT_MARK
    out = engine._cut_line(fragment + "y" * 100)

    assert out == fragment
    assert out.count(engine.CUT_MARK) == 1


# --- the mark cannot move a line into or out of the rare set ----------------

def test_the_shape_key_ignores_the_mark():
    line = "ERROR " + "x" * 450
    head = line[:engine._SALIENT_LINE_BYTES]
    assert engine._shape(engine._cut_line(line)) == engine._shape(head)


def test_rarity_is_judged_on_the_bounded_fragment_not_the_marked_line():
    """The key is the fragment the cut keeps, which the mark sits after.

    ``_shape`` strips before reading 160 characters, so a line indented deeper
    than 400 spaces has a different key whole than bounded. The engine must keep
    judging the bounded fragment it always judged; shaping the marked line would
    let the mark itself become the key when the fragment is all whitespace.
    """
    one = " " * 400 + "ERROR boom"
    head = one[:engine._SALIENT_LINE_BYTES]

    assert engine._shape(head) == ""
    assert engine._shape(one) == "ERROR boom"
    assert engine._shape(engine._cut_line(one)) != engine._shape(head)


def test_lines_that_differ_only_past_the_bound_are_not_rare():
    """Two lines the old bounded key counted as one shape must stay not rare."""
    one = " " * 400 + "ERROR one"
    two = " " * 400 + "ERROR two"

    assert engine._shape(one) != engine._shape(two)
    assert engine._salient_middle(one + "\n" + two, limit=2_048) == ""


def test_a_shape_shared_by_two_lines_stays_rare_for_neither():
    one = "ERROR " + "x" * 450 + " request 1"
    two = "ERROR " + "x" * 450 + " request 2"

    assert engine._salient_middle(one + "\n" + two, limit=2_048) == ""
