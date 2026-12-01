"""An elided middle keeps the one line that says what failed (#201).

A run whose failure is a single FAILED/ERROR line in the middle used to lose
exactly that line: the visible tail was an unbroken run of PASSED lines plus a
generic marker, so the model had to re-read or re-run the command.
"""

from __future__ import annotations

from conftest import plugin_module

engine = plugin_module("engine")
config = plugin_module("config")

_NOISE_LINE = "PASSED tests/test_suite.py::test_{index} ok\n"


def _noise(count: int) -> str:
    return "".join(_NOISE_LINE.format(index=index) for index in range(count))


def test_the_failing_line_survives_when_the_tail_shows_no_failure():
    text = _noise(3000) + "FAILED tests/test_app.py::test_login - AssertionError: 401 != 200\n" + _noise(3000)

    out, stats = engine.compress(text, cfg=config.resolve())

    assert stats.changed
    assert "FAILED tests/test_app.py::test_login" in out


def test_a_head_that_mentions_an_error_does_not_suppress_the_failing_line():
    text = (
        "ERROR SUMMARY: collected 6000 items, failures below\n"
        + _noise(3000)
        + "FAILED tests/test_app.py::test_login - AssertionError: 401 != 200\n"
        + _noise(3000)
    )

    out, stats = engine.compress(text, cfg=config.resolve())

    assert stats.changed
    assert "FAILED tests/test_app.py::test_login" in out


def test_a_failure_already_visible_in_the_tail_is_not_quoted_again():
    text = (
        _noise(3000)
        + "ERROR worker-7 lost its database connection, exiting\n"
        + _noise(200)
        + "FAILED tests/test_app.py::test_z - boom\n"
    )

    out, stats = engine.compress(text, cfg=config.resolve())

    assert stats.changed
    assert "FAILED tests/test_app.py::test_z" in out
    assert "worker-7" not in out, "the tail already shows a failure; the middle one stays elided"


def test_failure_lines_that_all_share_one_shape_stay_elided():
    failures = "".join(
        f"FAILED tests/test_app.py::test_{index} - boom\n" for index in range(400))
    text = _noise(3000) + failures + _noise(3000)

    out, stats = engine.compress(text, cfg=config.resolve())

    assert stats.changed
    assert "FAILED tests/test_app.py::test_200 - boom" not in out, \
        "a failure shape that occurs many times is not the one line to quote"


def test_benign_error_words_in_tail_do_not_suppress_middle_failure():
    from sutra import engine
    assert not engine._FAILURE_LINE_RE.search("PASSED tests/test_x.py::test_error_handling\nlog level: ERROR\nERROR_RATE=0\nno errors")
    assert engine._FAILURE_LINE_RE.search("ok\nFAILED tests/test_x.py::test_a - assert 1 == 2")
    assert engine._FAILURE_LINE_RE.search("E   AssertionError: boom")


def test_prose_with_error_words_in_middle_is_not_a_failure_line():
    from sutra import engine
    assert not engine._FAILURE_LINE_RE.search("retrying after error\ncritical section entered")
