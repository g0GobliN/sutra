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
    # The parsed value is the authority: `_json_depth` measures it there.
    deep = nest(13)
    assert sutra.engine._json_depth(json.loads(deep)) == 13
    assert sutra.engine._parse_json_document(deep) is None


def test_deep_nesting_still_routes_to_the_text_path(sutra):
    out, stats = sutra.engine.compress(nest(100_000))
    assert stats["rule"] in {"head-tail", "head-tail+dedupe"}


def test_a_large_deep_payload_is_refused_for_every_shape(sutra, monkeypatch):
    # Work done *by the parser* on a large deep payload is what the scan avoids.
    # Cover the three shapes, not only a leading run of openers.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for a large deep payload")

    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    threshold = sutra.engine._DEEP_SCAN_BYTES

    shapes = [
        nest(600_000),
        '{"a":' * 300_000 + "1" + "}" * 300_000,
        "[1," * 400_000 + "0" + "]" * 400_000,
    ]
    for payload in shapes:
        assert len(payload.encode()) > threshold, payload[:12]
        assert sutra.engine._parse_json_document(payload) is None, payload[:12]


def test_the_exact_stage_matches_a_reference_state_machine(sutra):
    # The exact stage must agree with a plain string/escape walk on adversarial
    # input. A regex version disagreed on three of 200,000 random strings over
    # this alphabet (unterminated strings desynchronised it), which is why the
    # state machine is used.
    import random

    rng = random.Random(4242)
    alphabet = '[]{} "\\abn ,:1'
    for _ in range(5_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 30)))
        assert sutra.engine._deep_exactly(text) == _reference_deep(text), text


def _reference_deep(text, limit=12):
    depth = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "[" or char == "{":
            depth += 1
            if depth > limit:
                return True
        elif depth and (char == "]" or char == "}"):
            depth -= 1
    return False


def test_a_bracket_inside_a_string_is_not_nesting(sutra):
    # Brackets in a string literal are content. The exact scan must say so, and
    # the document must still be parsed and returned.
    payload = '{"k":"' + "[" * 40 + '"}'
    assert sutra.engine._deep_exactly(payload) is False
    assert sutra.engine._parse_json_document(payload) == {"k": "[" * 40}


def test_a_shallow_document_is_not_refused_by_the_scan(sutra):
    assert sutra.engine._deep_exactly(build_log()) is False
    assert sutra.engine._deep_exactly("plain prose") is False


def test_a_large_legitimate_array_is_not_refused(sutra):
    wide = "[" + ",".join(str(i) for i in range(20_000)) + "]"
    parsed = sutra.engine._parse_json_document(wide)
    assert parsed is not None and len(parsed) == 20_000


def test_a_large_deep_payload_is_refused_without_parsing(sutra, monkeypatch):
    # Above _DEEP_SCAN_BYTES the scan runs first, so the parser never builds the
    # tree. Below it the parse is cheaper than the scan and the parser answers.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for a large deep payload")

    big = nest(600_000)   # 1.2 MB, above the scan threshold
    assert len(big.encode()) > sutra.engine._DEEP_SCAN_BYTES
    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(big) is None


def test_depth_hidden_behind_string_brackets_is_still_refused(sutra):
    # Every level contains a `]` inside a string. The parsed value is 13 deep and
    # `_json_depth` refuses it, which is why the post-parse check is
    # unconditional: the pre-parse scan is not the authority.
    def build(depth):
        inner = "1"
        for _ in range(depth):
            inner = '{"k":"]","n":' + inner + "}"
        return inner

    thirteen = build(13)
    assert sutra.engine._json_depth(json.loads(thirteen)) == 13
    assert sutra.engine._parse_json_document(thirteen) is None

    twelve = build(12)
    assert sutra.engine._parse_json_document(twelve) is not None


def test_spread_nesting_is_refused(sutra):
    # Openers separated by string content, which the state machine still counts
    # as structure.
    spread = '{"a":"x","b":' * 13 + "1" + "}" * 13
    assert sutra.engine._json_depth(json.loads(spread)) == 13
    assert sutra.engine._parse_json_document(spread) is None

    legal = '{"a":"x","b":' * 12 + "1" + "}" * 12
    assert sutra.engine._parse_json_document(legal) is not None


def test_a_document_at_the_cap_is_not_caught_by_the_leading_run_guard(sutra):
    # Exactly 12 leading openers is legal and must reach the parser.
    assert sutra.engine._parse_json_document(nest(12)) is not None


def test_a_payload_that_fails_late_is_still_rejected(sutra):
    # The C parser scans to the syntax error, so "too fast to matter" only holds
    # for early failures. A long valid prefix with trailing garbage must still be
    # rejected, not accepted or truncated.
    payload = '{"a": [' + ",".join(str(i) for i in range(5_000)) + "]}x"
    assert sutra.engine._parse_json_document(payload) is None

    ok = '{"a": [' + ",".join(str(i) for i in range(5_000)) + "]}"
    assert sutra.engine._parse_json_document(ok) is not None


def test_a_wide_array_is_cheap_to_depth_check(sutra):
    # Depth of a wide array is 1 regardless of width: `_json_depth` descends but
    # never accumulates, so the answer is the same for 10 elements and 20,000.
    assert sutra.engine._json_depth(list(range(10))) == 1
    assert sutra.engine._json_depth(list(range(20_000))) == 1
    # And nesting, not width, is what raises it.
    assert sutra.engine._json_depth([[[[1]]]]) == 4


def test_the_fast_path_does_not_change_which_documents_are_treated_as_json(sutra):
    accepted = ['{"a": 1}', "[1, 2, 3]", '  {"a": {"b": [true, null]}}  ']
    for text in accepted:
        assert sutra.engine._parse_json_document(text) is not None, text

    refused = ['[not json]', '{"a": 1', '{a: 1}', '[1, 2,] trailing', nest(13)]
    for text in refused:
        assert sutra.engine._parse_json_document(text) is None, text


@pytest.mark.parametrize("value", ["text", 5, None, 3.5, True])
def test_depth_of_non_containers_is_not_reported_as_deep(sutra, value):
    # A scalar root reports 0: there is no container to nest.
    assert sutra.engine._json_depth(value) == 0


@pytest.mark.parametrize("value", [{"a": 1}, [1, 2]])
def test_a_container_root_reports_depth_one(sutra, value):
    # The root container counts as level 1, which is the convention the cap uses.
    assert sutra.engine._json_depth(value) == 1


@pytest.mark.parametrize("text", ["5", '"text"', "null", "true", " 5 "])
def test_a_bare_scalar_is_not_a_document(sutra, text):
    # Only an object or an array is a document; a scalar is left to the text path.
    assert sutra.engine._parse_json_document(text) is None
