"""Deterministic prose compaction keeps protected spans and code intact."""

from __future__ import annotations

from conftest import load_plugin, plugin_module

load_plugin()
prose = plugin_module("prose")


def _verbose_lines(n: int = 12) -> str:
    verbs = ["inspect", "verify", "update", "review", "measure", "document",
             "compare", "collect", "validate", "render", "parse", "check"]
    return "\n".join(
        f"Note that you should {verb} module_{i} in order to confirm behavior "
        f"at this point in time."
        for i, verb in enumerate(verbs[:n], 1)
    )


def test_compact_text_shortens_unique_verbose_prose():
    text = _verbose_lines()
    out = prose.compact_text(text)
    assert len(out) < len(text)
    assert "in order to" not in out.lower()
    assert "at this point in time" not in out.lower()
    assert "module_12" in out


def test_compact_text_preserves_negations_numbers_paths_and_urls():
    text = (
        "Please do not delete /etc/hosts or https://example.com/x after 3 retries.\n"
        "Note that the worker must never drop the marker."
    )
    out = prose.compact_text(text)
    assert "not" in out and "never" in out
    assert "/etc/hosts" in out and "https://example.com/x" in out
    assert "3" in out


def test_code_fences_inline_code_and_markers_are_untouched():
    fence = "```\nplease keep in order to test\n```"
    text = f"Note that this line can shrink.\n{fence}\nUse `please note that` verbatim.\n[sutra: keep]"
    out = prose.compact_text(text)
    assert fence in out
    assert "`please note that`" in out
    assert "[sutra: keep]" in out
    assert "line can shrink" in out


def test_template_and_code_like_lines_are_untouched():
    lines = [
        "Please ${value} in order to compile",
        'cmd = "please run in order to fix"',
        "path; value",
    ]
    for line in lines:
        assert prose.compact_text(line) == line


def test_no_change_is_byte_identical():
    text = "Run the build twice."
    assert prose.compact_text(text) == text


def test_preserve_rejection_returns_original():
    # Removing a repeated sentence would drop the protected negation count.
    text = "Never drop this line. Never drop this line."
    assert prose.compact_text(text) == text


def test_tool_description_compacts_unique_prose():
    text = (
        "Note that this tool reads one file in order to inspect its contents. "
        "It is worth noting that the path must be exact. "
        "Please return the parsed structure without guessing."
    )
    out = prose.compact_tool_description(text)
    assert len(out) < len(text)
    assert "in order to" not in out.lower()


def test_deterministic():
    text = _verbose_lines()
    assert prose.compact_text(text) == prose.compact_text(text)
    assert prose.terse_line("Note that x in order to y.") == (
        prose.terse_line("Note that x in order to y."))
