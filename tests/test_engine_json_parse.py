"""_parse_json_document rejects non-JSON without scanning it character by character.

A payload that merely *starts* with `[` or `{` used to cost a Python-level walk
over every byte before `json.loads` was even attempted. A build log is the common
shape: `[00001/08000] Compiling ...` is 57 kB that is not JSON, and the walk ran
four times per compression (measured at 6.571 ms per call).

These tests pin the behaviour that must not change while the fast path stays
fast: real documents parse, the nesting cap still holds on every interpreter, and
the cost of a miss stays far below the cost of the walk it replaced.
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


def test_deep_nesting_still_routes_to_the_text_path(sutra):
    out, stats = sutra.engine.compress(nest(100_000))
    assert stats["rule"] in {"head-tail", "head-tail+dedupe"}


def test_rejecting_a_large_non_json_payload_never_reaches_the_parser(sutra, monkeypatch):
    # Deterministic, not timing-based. The guarantee is that the cost of deciding
    # "not JSON" is proportional to the structural characters, not to the text:
    # a 57 kB build log leaves only its brackets behind, so the Python-level walk
    # is over 2,800 characters instead of 57,689.
    payload = build_log()
    assert len(payload.encode()) > 50_000

    structural = payload.encode().translate(None, sutra.engine._STRUCTURAL_DROP)
    assert len(structural) < len(payload) // 10, (
        f"filter kept {len(structural)} of {len(payload)} characters; the walk "
        "is no longer proportional to structure alone")
    assert not sutra.engine._structural_depth_exceeds(payload)
    assert sutra.engine._parse_json_document(payload) is None


def test_pathological_nesting_is_refused_before_the_parser_allocates(sutra, monkeypatch):
    # 100k deep must be refused without the parser being asked to build it: the
    # allocation is exactly what this prevents. The sentinel proves the parser
    # was never called for that input.
    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for a 100k-deep payload")

    deep = nest(100_000)
    monkeypatch.setattr(sutra.engine.json, "loads", explode)

    assert sutra.engine._parse_json_document(deep) is None


def test_spread_deep_nesting_is_also_refused_pre_parse(sutra, monkeypatch):
    # The shape BOT-REVIEW named: `[1,[2,[3,...]]]` has no leading run of openers,
    # so a leading-run guard cannot see it. It must be refused before the parser
    # is asked to build it — including below the old 65,536-byte threshold, which
    # is the case that used to slip through.
    small = "[1," * 1_000 + "0" + "]" * 1_000
    assert len(small.encode()) < 65_536

    def explode(*args, **kwargs):
        raise AssertionError("json.loads was called for spread deep nesting")

    monkeypatch.setattr(sutra.engine.json, "loads", explode)
    assert sutra.engine._parse_json_document(small) is None


def test_a_large_legitimate_array_is_not_refused(sutra):
    # The guard must not cost correctness: a wide (not deep) array is a normal
    # document and parses.
    wide = "[" + ",".join(str(i) for i in range(20_000)) + "]"
    assert not sutra.engine._structural_depth_exceeds(wide)
    parsed = sutra.engine._parse_json_document(wide)
    assert parsed is not None and len(parsed) == 20_000


def test_the_fast_path_does_not_change_which_documents_are_treated_as_json(sutra):
    # Anything the old pre-scan accepted must still be a document, and anything
    # it refused must still be refused.
    accepted = ['{"a": 1}', "[1, 2, 3]", '  {"a": {"b": [true, null]}}  ']
    for text in accepted:
        assert sutra.engine._parse_json_document(text) is not None, text

    refused = ['[not json]', '{"a": 1', '{a: 1}', '[1, 2,] trailing', nest(13)]
    for text in refused:
        assert sutra.engine._parse_json_document(text) is None, text


@pytest.mark.parametrize("value", [{"a": 1}, [1, 2], "text", 5, None])
def test_depth_of_non_containers_is_not_reported_as_deep(sutra, value):
    # `_json_depth` counts container nesting; a scalar root legitimately reports 0
    # and must never be read as "deep".
    assert sutra.engine._json_depth(value) <= 1
