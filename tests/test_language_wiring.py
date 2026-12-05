"""The language seam prefers the Rust port and falls back without changing text."""

from __future__ import annotations

import pytest

import language


def test_compress_text_prefers_the_rust_port(monkeypatch) -> None:
    calls: list[str] = []

    class Fake:
        def compress_text(self, text: str) -> str:
            calls.append(text)
            return "rust"

    monkeypatch.setattr(language, "_RUST_LANGUAGE", Fake())

    assert language.compress_text("Note that this is verbose.") == "rust"
    assert calls == ["Note that this is verbose."]


def test_compress_text_falls_back_when_the_port_raises(monkeypatch) -> None:
    class Fake:
        def compress_text(self, text: str) -> str:
            raise RuntimeError("boom")

    monkeypatch.setattr(language, "_RUST_LANGUAGE", Fake())

    assert language.compress_text("Note that this is verbose.") == \
        language._compress_text_python("Note that this is verbose.")


def test_the_switch_forces_the_python_path(monkeypatch) -> None:
    monkeypatch.setenv("SUTRA_RUST_LANGUAGE", "0")

    assert language._load_rust_language() is None


def test_the_port_and_the_python_path_agree_on_prose() -> None:
    if language._RUST_LANGUAGE is None:  # pragma: no cover - no extension built
        pytest.skip("rust/language-rs is not built, so there is nothing to compare")
    samples = [
        "Note that this is due to the fact that the cache was cold.",
        "In order to reduce latency, we first warm the store.",
        "The report, which means that nothing changed, was sent.",
        "```\nNote that fenced prose stays.\n```",
        "Keep in mind that `code` and ${placeholders} stay untouched.",
        "A line with a tab\tinside stays.",
    ]
    for sample in samples:
        assert language.compress_text(sample) == \
            language._compress_text_python(sample), sample
        assert language.compress_tool_description(sample) == \
            language._compress_tool_description_python(sample), sample


def test_the_published_contract_is_checked_before_the_port(monkeypatch) -> None:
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
