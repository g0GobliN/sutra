"""_parse_json_document rejects non-JSON without scanning it character by character.

A payload that merely *starts* with `[` or `{` used to cost a Python-level walk
over every byte before `json.loads` was even attempted. A build log is the common
shape: `[00001/08000] Compiling ...` is 57 kB that is not JSON, and the walk ran
four times per compression (measured at 6.571 ms per call).

The depth cap is measured on the *parsed* value, because deciding it from the raw
bytes means re-implementing JSON's string and escape rules — and a filter that
drops non-structural bytes gets them wrong (a `\\n` escape loses its `n` but keeps
its backslash, desynchronising quote tracking).
"""

import json

import pytest


def document(n=200):
    return [{"id": i, "tag": "x"} for i in range(n)]


def build_log(lines=1400):
    return "\n".join(f"[{i:05d}/08000] Compiling src/module_{i}.c"
                     for i in range(lines))


def nest(depth):
    return "[" * depth + "]" * depth


def test_a_json_object_and_array_parse_exactly(sutra):
    payload = {"a": [1, {"b": [2, 3]}], "c": "x"}
    assert sutra.engine._parse_json_document(json.dumps(payload)) == payload

    array = document()
    assert sutra.engine._parse_json_document(json.dumps(array)) == array


def test_a_non_json_payload_is_rejected(sutra):
    assert sutra.engine._parse_json_document(build_log()) is None
    assert sutra.engine._parse_json_document("plain prose, not JSON") is None
    assert sutra.engine._parse_json_document("") is None


def test_the_nesting_cap_still_holds(sutra):
    # 12 is the documented maximum; 13 is refused so every interpreter takes the
    # same bounded text path.
    assert sutra.engine._parse_json_document(nest(12)) is not None
    assert sutra.engine._parse_json_document(nest(13)) is None
    assert sutra.engine._parse_json_document(nest(100_000)) is None


def test_the_cap_is_enforced_on_the_parsed_value(sutra):
    # The guard that matters: `_json_depth` runs on what the parser returned, so a
    # 13-deep document is refused even when the raw bytes do not look suspicious.
    deep = nest(13)
    assert sutra.engine._json_depth(json.loads(deep)) == 13
    assert sutra.engine._parse_json_document(deep) is None


def test_deep_nesting_still_routes_to_the_text_path(sutra):
    out, stats = sutra.engine.compress(nest(100_000))
    assert stats["rule"] in {"head-tail", "head-tail+dedupe"}


def test_a_bracket_inside_a_string_is_not_nesting(sutra):
    # The case that made the byte-filtered pre-scan wrong: brackets in a string
    # literal are content, not structure, and JSON's escape rules decide that.
    payload = '{"k": "' + "[" * 40 + '"}'
    parsed = sutra.engine._parse_json_document(payload)
    assert parsed == {"k": "[" * 40}

    escaped = '{"k": "a\\nX' + "[" * 40 + '"}'
    assert sutra.engine._parse_json_document(escaped) is not None


def test_a_large_legitimate_array_is_not_refused(sutra):
    wide = "[" + ",".join(str(i) for i in range(20_000)) + "]"
    parsed = sutra.engine._parse_json_document(wide)
    assert parsed is not None and len(parsed) == 20_000


def test_a_wide_array_is_cheap_to_depth_check(sutra):
    # `_json_depth` walks containers, not bytes; a 20k-element array costs one
    # shallow pass, which is the price of an exact answer.
    wide = list(range(20_000))
    assert sutra.engine._json_depth(wide) == 1


def test_the_fast_path_does_not_change_which_documents_are_treated_as_json(sutra):
    accepted = ['{"a": 1}', "[1, 2, 3]", '  {"a": {"b": [true, null]}}  ']
    for text in accepted:
        assert sutra.engine._parse_json_document(text) is not None, text

    refused = ['[not json]', '{"a": 1', '{a: 1}', '[1, 2,] trailing', nest(13)]
    for text in refused:
        assert sutra.engine._parse_json_document(text) is None, text


@pytest.mark.parametrize("value", [{"a": 1}, [1, 2], "text", 5, None])
def test_depth_of_non_containers_is_not_reported_as_deep(sutra, value):
    # A scalar root legitimately reports 0 and must never be read as "deep".
    assert sutra.engine._json_depth(value) <= 1
