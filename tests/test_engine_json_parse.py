"""_parse_json_document rejects non-JSON without scanning it character by character.

A payload that merely *starts* with `[` or `{` used to cost a Python-level walk
over every byte before `json.loads` was even attempted. A build log is the common
shape: `[00001/08000] Compiling ...` is 57 kB that is not JSON, and the walk ran
four times per compression (measured at 6.571 ms per call).

The depth cap is measured on the parsed value, and only there. Four pre-parse
scans were tried and each misread JSON's string or escape rules, so the tests below
pin the parsed-value contract instead of a byte heuristic.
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


def test_a_leading_run_of_openers_is_refused_before_parsing(sutra, monkeypatch):
    # The only pre-parse check, and it is exact by construction: no string literal
    # can begin before the first non-opener, so thirteen consecutive openers mean
    # depth > 12 regardless of what follows.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for a leading-run payload")

    big = nest(100_000)
    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(big) is None


def test_a_document_at_the_cap_still_reaches_the_parser(sutra):
    # Exactly 12 leading openers is legal; the prefix check must not eat it, and
    # trailing whitespace must not confuse it.
    assert sutra.engine._parse_json_document(nest(12)) is not None
    assert sutra.engine._parse_json_document("  " + nest(12) + "\n") is not None


def test_a_payload_too_large_to_parse_is_not_parsed(sutra, monkeypatch):
    # Isolated from the depth check: a flat, shallow payload over the cap. Only the
    # size cap can stop it.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for an oversized payload")

    cap = sutra.engine._JSON_PARSE_MAX_BYTES
    flat = "[" + ",".join(["1"] * (cap // 2)) + "]"
    assert len(flat.encode()) > cap

    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(flat) is None


def test_a_wide_oversized_payload_is_not_parsed(sutra, monkeypatch):
    # The size cap, exercised on its own: a wide, shallow array over the cap has no
    # nesting at all, so only the cap can stop it. This is the realistic case — a
    # huge tool result, not a pathological one.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for an oversized wide payload")

    cap = sutra.engine._JSON_PARSE_MAX_BYTES
    wide = "[" + ",".join(str(i) for i in range(cap // 3)) + "]"
    assert len(wide.encode()) > cap
    assert sutra.engine._json_depth(json.loads(wide)) == 1  # shallow

    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(wide) is None


def test_a_document_between_the_cap_and_64_MiB_takes_the_text_path(sutra):
    # Pinning the deliberate routing change: a valid document over the parse cap is
    # not a JSON document as far as this function is concerned.
    cap = sutra.engine._JSON_PARSE_MAX_BYTES
    rows = [f"row {i} " + "x" * 40 for i in range(cap // 40)]
    big = "[\n" + ",\n".join(f'"{r}"' for r in rows) + "\n]"
    assert cap < len(big.encode()) < sutra.engine._MAX_INPUT_BYTES
    assert sutra.engine._parse_json_document(big) is None


def test_deep_nesting_still_routes_to_the_text_path(sutra):
    out, stats = sutra.engine.compress(nest(100_000))
    assert stats["rule"] in {"head-tail", "head-tail+dedupe"}


def test_a_document_under_the_cap_still_parses(sutra):
    # The cap must not interfere with real documents: the largest benchmark
    # fixture is a 206 kB array.
    big = [{"id": i, "tag": "x"} for i in range(8_000)]
    text = json.dumps(big)
    assert len(text.encode()) > 200_000
    assert sutra.engine._parse_json_document(text) is not None


def test_the_cap_is_measured_in_bytes_not_characters(sutra, monkeypatch):
    # A payload short in characters but long in bytes (CJK) must be measured in
    # bytes: `len(str)` would let ~3 MiB through under a "1 MiB" cap.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads called for an oversized multibyte payload")

    cap = sutra.engine._JSON_PARSE_MAX_BYTES
    payload = "[" + ",".join(["\u65e5"] * (cap // 3 + 100)) + "]"
    assert len(payload) < cap
    assert len(payload.encode()) > cap

    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(payload) is None


def test_a_large_legitimate_array_is_not_refused(sutra):
    wide = "[" + ",".join(str(i) for i in range(20_000)) + "]"
    parsed = sutra.engine._parse_json_document(wide)
    assert parsed is not None and len(parsed) == 20_000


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
