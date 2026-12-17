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


def test_fenced_code_indentation_and_content_stay_byte_identical():
    fenced = (
        "```python\n"
        "def  compute( value ):\n"
        "    return   value  + 1\n"
        "```"
    )
    text = (
        "Note that this line can shrink in order to confirm behavior.\n"
        f"{fenced}\n"
        "This trailing line can also shrink in order to confirm behavior."
    )
    out = prose.compact_text(text)
    assert fenced in out
    assert len(out) < len(text)


def test_inline_code_multiple_spaces_stay_unchanged():
    line = "Run `echo   a    b` and `git   status` verbatim."
    assert prose.compact_text(line) == line


def test_marker_line_double_space_stays_unchanged():
    line = '[sutra: partial  ·  120 bytes elided  ·  id="old0001"]'
    assert prose.compact_text(line) == line


def test_quoted_code_line_stays_unchanged():
    lines = [
        '>     indented   code  in order to prove   spacing',
        '    "quoted   code   in order to prove spacing"',
    ]
    for line in lines:
        assert prose.compact_text(line) == line


def test_consecutive_duplicate_protected_lines_are_preserved():
    text = (
        "```\n"
        "    value = 1\n"
        "    value = 1\n"
        "```\n"
        "[sutra: keep   this]\n"
        "[sutra: keep   this]"
    )
    assert prose.compact_text(text) == text


def test_consecutive_duplicate_unprotected_prose_lines_are_deduped():
    line = "Note that this line can shrink in order to confirm behavior."
    out = prose.compact_text("\n".join([line, line]))
    assert len(out.splitlines()) == 1
    separated = prose.compact_text("\n".join([line, line, "", line]))
    assert len([item for item in separated.splitlines() if item.strip()]) == 2


def test_hybrid_instructions_layer_preserves_fenced_system_whitespace(monkeypatch):
    hybrid = plugin_module("hybrid")
    config = plugin_module("config")
    monkeypatch.setenv("SUTRA_MODE", "beast")
    monkeypatch.setenv("SUTRA_ENABLED", "1")
    monkeypatch.setenv("SUTRA_PROMPT", "1")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", "0")
    fenced = "```\nkeep   this  spacing\n    indented   line\n```"
    prose_lines = "\n".join(
        f"Note that you should inspect component_{i} in order to confirm behavior "
        f"at this point in time."
        for i in range(30)
    )
    system = prose_lines + "\n" + fenced + "\n" + prose_lines
    decision = hybrid.optimize_request(
        {"model": "m", "system": system,
         "messages": [{"role": "user", "content": "task"}]},
        cfg=config.resolve(), min_saving_percent=0)
    assert decision.changed
    assert fenced in decision.request["system"]
    assert decision.request["system"].split(fenced, 1)[0] != prose_lines


def test_hybrid_instructions_layer_compacts_nested_text_blocks(monkeypatch):
    hybrid = plugin_module("hybrid")
    config = plugin_module("config")
    monkeypatch.setenv("SUTRA_MODE", "beast")
    monkeypatch.setenv("SUTRA_ENABLED", "1")
    monkeypatch.setenv("SUTRA_PROMPT", "1")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", "0")
    verbose = _verbose_lines(20)
    image = {"type": "image", "source": {"type": "base64", "data": "AAAA"}}
    system = [
        {"type": "text", "text": verbose},
        image,
        {"type": "container", "content": [
            {"type": "text", "text": verbose},
            {"type": "text", "text": "```\nkeep   this  spacing\n```"},
        ]},
    ]
    decision = hybrid.optimize_request(
        {"model": "m", "system": system,
         "messages": [{"role": "user", "content": "task"}]},
        cfg=config.resolve(), min_saving_percent=0)
    assert decision.changed and decision.request is not None
    out = decision.request["system"]
    assert out[0]["text"] != verbose and len(out[0]["text"]) < len(verbose)
    assert out[1] == image
    assert out[2]["type"] == "container"
    assert out[2]["content"][0]["text"] != verbose
    assert out[2]["content"][1]["text"] == "```\nkeep   this  spacing\n```"
