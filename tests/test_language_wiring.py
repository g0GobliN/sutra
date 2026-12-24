"""The wording runtime is the required native implementation."""

from __future__ import annotations

import pytest


def test_compress_text_uses_the_loaded_native_port() -> None:
    import language

    assert language._RUST_LANGUAGE is not None
    assert language.compress_text("Note that this is verbose.") == "This is verbose."
    assert language.compress_line("Note that this is verbose.") == "This is verbose."


def test_type_and_size_contract_run_before_the_port(monkeypatch) -> None:
    import language

    class Refuses:
        def compress_text(self, text):  # pragma: no cover - must not run
            raise AssertionError("the port must not see this input")

        def compress_tool_description(self, text):  # pragma: no cover
            raise AssertionError("the port must not see this input")

    monkeypatch.setattr(language, "_RUST_LANGUAGE", Refuses())

    assert language.compress_text(123) == 123
    oversized = "x" * (language.MAX_BYTES + 1)
    assert language.compress_text(oversized) is oversized
    assert language.compress_tool_description(oversized) is oversized


def test_golden_wording_answers() -> None:
    import language

    cases = [
        ("Note that this is due to the fact that the cache was cold.",
         "This is because the cache was cold."),
        ("In order to reduce latency, we first warm the store.",
         "To reduce latency, we first warm the store."),
        ("The report, which means that nothing changed, was sent.",
         "The report, meaning nothing changed, was sent."),
        ("```\nNote that fenced prose stays.\n```",
         "```\nNote that fenced prose stays.\n```"),
        ("Keep in mind that `code` and ${placeholders} stay untouched.",
         "Keep in mind that `code` and ${placeholders} stay untouched."),
        ("A line with a tab\tinside stays.", "A line with a tab\tinside stays."),
    ]
    for text, expected in cases:
        assert language.compress_text(text) == expected, text


def test_a_native_wording_error_propagates_for_the_engine_to_fail_open() -> None:
    import language

    # The wording golden records in rust/language-rs/cases.jsonl pin KeyError
    # on the Unicode case-fold edge; engine.compress catches and keeps original.
    with pytest.raises(KeyError):
        language.compress_line("İn order to break the map")
