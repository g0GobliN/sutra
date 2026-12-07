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
import time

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


def test_rejecting_a_large_non_json_payload_is_not_a_character_scan(sutra):
    # The regression: a 57 kB build log cost ~6.5 ms because every character was
    # walked before json.loads was tried. The threshold is deliberately loose
    # (0.5 ms) so a slow CI machine cannot make this flaky, while still failing
    # by an order of magnitude if the walk comes back.
    payload = build_log()
    assert len(payload.encode()) > 50_000

    runs = 20
    start = time.perf_counter()
    for _ in range(runs):
        assert sutra.engine._parse_json_document(payload) is None
    per_call_ms = (time.perf_counter() - start) / runs * 1000

    assert per_call_ms < 0.5, (
        f"rejecting a {len(payload)}-byte non-JSON payload took "
        f"{per_call_ms:.3f} ms per call; the character walk is back")


def test_pathological_nesting_is_refused_before_the_parser_allocates(sutra):
    # A 100k-deep document used to be walked character by character and rejected
    # before parsing. With json.loads first, the shape must be refused before the
    # parser is asked to build 100k nested lists. Counting the leading run does
    # that in at most thirteen characters.
    deep = nest(100_000)

    runs = 20
    start = time.perf_counter()
    for _ in range(runs):
        assert sutra.engine._parse_json_document(deep) is None
    per_call_ms = (time.perf_counter() - start) / runs * 1000

    assert per_call_ms < 1.0, (
        f"rejecting a {len(deep)}-byte deeply nested payload took "
        f"{per_call_ms:.3f} ms per call; the parser is probably building it")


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
    assert sutra.engine._json_depth(value) <= 1
