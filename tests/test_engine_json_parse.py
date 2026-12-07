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
    # A 13-deep document is refused even though `_deep_by_bytes` may pre-flag it:
    # the parsed value is the authority, and `_json_depth` measures it there.
    deep = nest(13)
    assert sutra.engine._json_depth(json.loads(deep)) == 13
    assert sutra.engine._parse_json_document(deep) is None


def test_deep_nesting_still_routes_to_the_text_path(sutra):
    out, stats = sutra.engine.compress(nest(100_000))
    assert stats["rule"] in {"head-tail", "head-tail+dedupe"}


def test_pathological_nesting_is_refused_before_the_parser_runs(sutra, monkeypatch):
    # The review's concern is work done *by the parser* on a deep payload. The
    # two-stage guard must answer before `json.loads` is asked to build the tree,
    # for spread nesting and not only for a leading run of openers.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for a deep payload")

    monkeypatch.setattr(sutra.engine.json, "loads", explode)

    leading = nest(20_000)
    spread = '{"a":' * 20_000 + "1" + "}" * 20_000
    spread_list = "[1," * 20_000 + "0" + "]" * 20_000

    for payload in (leading, spread, spread_list):
        assert sutra.engine._parse_json_document(payload) is None, payload[:20]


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


def test_a_payload_cleared_by_the_exact_stage_still_reaches_the_parser(sutra, monkeypatch):
    # The guard must not be over-eager: stage 1 says "maybe" for brackets inside a
    # string, stage 2 clears it, and the document must still be parsed. This pins
    # the two-stage contract in the direction the deep-payload test cannot.
    calls = []
    real = sutra.engine.json.loads

    def counting(text, *args, **kwargs):
        calls.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(sutra.engine.json, "loads", counting)
    payload = '{"k":"' + "[" * 40 + '"}'
    assert sutra.engine._deep_by_bytes(payload) is True
    assert sutra.engine._deep_exactly(payload) is False
    assert sutra.engine._parse_json_document(payload) == {"k": "[" * 40}
    assert calls, "the parser was not reached for a document stage 2 cleared"


def test_the_guard_does_not_refuse_a_bracket_inside_a_string(sutra):
    # The cheap stage counts brackets blindly, so it says "maybe" here. The exact
    # stage must clear it: the brackets are string content, not nesting.
    payload = '{"k":"' + "[" * 40 + '"}'
    assert sutra.engine._deep_by_bytes(payload) is True
    assert sutra.engine._deep_exactly(payload) is False
    assert sutra.engine._parse_json_document(payload) == {"k": "[" * 40}


def test_a_shallow_document_never_reaches_the_exact_stage(sutra):
    # A False answer from the cheap stage is final: prose costs one filtered pass
    # and no tokenisation.
    assert sutra.engine._deep_by_bytes(build_log()) is False
    assert sutra.engine._deep_by_bytes("plain prose") is False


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


def test_a_leading_run_of_openers_is_refused_without_parsing(sutra, monkeypatch):
    # `[[[[...` is the canonical pathological shape. Thirteen consecutive openers
    # before any quote mean depth > 12 with certainty, so the parser is never
    # asked to build it.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for a leading-run payload")

    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(nest(100_000)) is None
    assert sutra.engine._parse_json_document(nest(13)) is None


def test_depth_hidden_from_the_byte_filter_is_still_refused(sutra):
    # The case round 11 named: every level also contains a `]` inside a string,
    # so the byte filter's counter cancels out and it reports False. The parsed
    # value is 13 deep, and `_json_depth` refuses it. This is why the post-parse
    # check is unconditional: the filter's False means "no obvious nesting in the
    # raw bytes", never "safe".
    def build(depth):
        inner = "1"
        for _ in range(depth):
            inner = '{"k":"]","n":' + inner + "}"
        return inner

    thirteen = build(13)
    assert sutra.engine._deep_by_bytes(thirteen) is False
    assert sutra.engine._json_depth(json.loads(thirteen)) == 13
    assert sutra.engine._parse_json_document(thirteen) is None

    twelve = build(12)
    assert sutra.engine._parse_json_document(twelve) is not None


def test_spread_nesting_is_refused(sutra):
    # Openers separated by string content. `_deep_by_bytes` still sees the braces
    # (it filters quotes out), so this is refused before the parser; the shape
    # that defeats the byte filter entirely is covered by
    # `test_depth_hidden_from_the_byte_filter_is_still_refused`.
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
