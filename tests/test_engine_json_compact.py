"""A pretty-printed document over budget keeps its data and loses its layout.

The document path rewrites string *fields*. A document whose strings are all
short had nothing to rewrite and came back unchanged even when a third of its
bytes were indentation — `json-kept`, zero saved. Compacting is the one change
that needs no recovery map: the decoded value is identical, so nothing is
omitted and no id is quoted.
"""

import json



def document(records: int = 400) -> list:
    return [
        {
            "id": index,
            "status": "ok",
            "worker": f"w{index % 4}",
            "duration_ms": index * 3,
            "path": f"/app/src/module_{index % 7}.py",
        }
        for index in range(records)
    ]


def compress(sutra, payload, **kwargs):
    engine = sutra.engine
    return engine.compress(
        payload,
        max_bytes=kwargs.get("max_bytes", 24_576),
        head_bytes=kwargs.get("head_bytes", 12_288),
        tail_bytes=kwargs.get("tail_bytes", 6_144),
        ref=kwargs.get("ref"),
    )


def test_a_pretty_document_over_budget_is_compacted(sutra):
    payload = json.dumps(document(), indent=2)
    out, stats = compress(sutra, payload)

    assert stats["rule"] == "json-compact"
    assert stats["changed"] is True
    # The bytes that vanished are layout, not data.
    assert json.loads(out) == json.loads(payload)
    assert json.loads(out) == document()
    assert len(out.encode()) < len(payload.encode())


def test_compaction_omits_nothing_and_quotes_no_id(sutra):
    payload = json.dumps(document(), indent=2)
    out, stats = compress(sutra, payload)

    assert stats["omitted_bytes"] == 0
    assert stats["partial"] is False
    assert "sutra:" not in out
    assert "su_" not in out


def test_a_reference_is_never_spent_on_a_lossless_rewrite(sutra):
    # A caller that offered a recovery id would otherwise get an entry stored
    # for a rewrite that deleted nothing.
    payload = json.dumps(document(), indent=2)
    ref = sutra.engine.Ref("su_" + "a" * 32, 168)
    out, stats = compress(sutra, payload, ref=ref)

    assert stats["rule"] == "json-compact"
    assert ref.id not in out


def test_an_already_compact_document_is_left_alone(sutra):
    payload = json.dumps(document(), separators=(",", ":"))

    out, stats = compress(sutra, payload)

    assert out == payload
    assert stats["changed"] is False
    assert stats["rule"] == "json-kept"


def test_a_small_document_never_reaches_the_rewrite(sutra):
    payload = json.dumps({"a": 1}, indent=2)

    out, stats = compress(sutra, payload)

    assert out == payload
    assert stats["rule"] == "none"


def test_the_top_level_type_survives(sutra):
    records = document(200)
    payload = json.dumps({"a": records, "total": 200}, indent=4)

    out, stats = compress(sutra, payload)

    assert stats["rule"] == "json-compact"
    assert isinstance(json.loads(out), dict)
    assert json.loads(out) == json.loads(payload)


def test_non_finite_numbers_are_never_compacted(sutra):
    # Python writes and reads `Infinity`; every other JSON reader rejects it.
    # Compaction would hand back a document only Python can parse, so the
    # helper declines and the document takes whatever path it took before.
    payload = '{\n  "value": Infinity,\n  "padding": "short"\n}'
    document = sutra.engine._parse_json_document(payload)
    assert document is not None

    compacted, stats = sutra.engine._compact_json(document, payload, None, 24_576)

    assert compacted is None
    assert stats == {}


def test_a_document_that_cannot_be_measured_is_declined(sutra):
    # `json.dumps` writes a lone surrogate into its output happily, but this
    # module cannot measure that output, and neither can it measure the input.
    # Declining keeps the caller's original bytes; raising here would become the
    # argument of a `TypeError` no caller of the document path expects.
    payload = '{\n  "note": "bad \\ud800 text",\n  "padding": "short"\n}'
    document = sutra.engine._parse_json_document(payload)
    assert document is not None

    compacted, stats = sutra.engine._compact_json(document, payload, None, 24_576)

    assert compacted is None
    assert stats == {}


def test_a_compacted_document_may_still_exceed_the_budget(sutra):
    # Nothing in this document is omission-able: every string is short, so the
    # only available rewrite is to drop indentation. That rewrite is smaller but
    # still over the cap, and the engine says so instead of implying a fit.
    payload = json.dumps(document(400), indent=2)
    assert len(payload.encode()) > 24_576

    out, stats = compress(sutra, payload, max_bytes=24_576)

    assert stats["rule"] == "json-compact"
    assert len(out.encode()) > 24_576
    assert stats["over_budget"] is True
    assert len(out.encode()) < len(payload.encode())
    assert json.loads(out) == json.loads(payload)


def test_a_document_that_fits_after_compaction_is_not_flagged(sutra):
    # The same rewrite on a document small enough to fit: `over_budget` must be
    # False, or a caller cannot use the flag to tell the two cases apart.
    # 120 records are 14,614 bytes pretty-printed and 11,492 compact.
    payload = json.dumps(document(120), indent=2)
    assert len(payload.encode()) > 12_288

    out, stats = compress(sutra, payload, max_bytes=12_288)

    assert stats["rule"] == "json-compact"
    assert stats["over_budget"] is False
    assert len(out.encode()) <= 12_288
    assert json.loads(out) == json.loads(payload)


def test_a_long_field_still_takes_the_field_path(sutra):
    # A document with one field over the per-field budget is compressed by the
    # field path, which keeps the marker and the recovery id. Asserting the
    # specific rule matters: a looser `startswith("json-")` also passes when the
    # compact branch overwrites the field path's stats.
    payload = json.dumps({"body": "z" * 40_000}, indent=2)
    ref = sutra.engine.Ref("su_" + "b" * 32, 168)

    out, stats = compress(sutra, payload, ref=ref)

    assert stats["rule"] == "json-fields"
    assert stats["omitted_bytes"] > 0
    assert stats["partial"] is True
    assert stats["over_budget"] is False
    assert ref.id in out
    assert json.loads(out) is not None


def test_a_field_rewrite_over_budget_is_not_clobbered_by_compaction(sutra):
    # The field path can rewrite every field and still not fit: 96 prose fields
    # come to 28.6 kB against a 24,576-byte cap. Compacting afterwards would
    # re-render the *un-rewritten* document and report `json-compact` with
    # `omitted_bytes: 0` for work that did omit bytes. The smaller field rewrite
    # is returned instead, so the markers and the recovery ids survive.
    payload = json.dumps(
        {f"f{i}": "the deployment failed because the database was "
                 "unreachable. " * 160 for i in range(96)}, indent=2)
    ref = sutra.engine.Ref("su_" + "f" * 32, 168)

    out, stats = compress(sutra, payload, ref=ref, max_bytes=24_576)

    assert stats["rule"] == "json-fields"
    assert stats["omitted_bytes"] > 0
    assert stats["partial"] is True
    assert stats["over_budget"] is True
    assert "[sutra:" in out
    assert ref.id in out
    assert len(out.encode()) < len(payload.encode())
    assert json.loads(out) is not None


def test_a_document_the_field_path_cannot_touch_is_still_compacted(sutra):
    # The compaction fallback must survive the guard above: a short-string
    # document has nothing for the field path to rewrite, so it still compacts.
    payload = json.dumps(document(), indent=2)
    document_view = sutra.engine._parse_json_document(payload)
    assert sutra.engine._compress_json_values(document_view)[3] is False

    out, stats = compress(sutra, payload)

    assert stats["rule"] == "json-compact"
    assert "[sutra:" not in out
    assert json.loads(out) == json.loads(payload)


def test_end_to_end_a_pretty_document_reaches_the_model_compacted(sutra):
    payload = json.dumps(document(), indent=2)

    outcome = sutra.core.process_text(payload, tool_name="terminal")

    # Asserted unconditionally: guarded behind `if outcome.changed:` this test
    # passed vacuously if the end-to-end path stopped compacting at all.
    assert outcome.changed is True
    assert outcome.id is None
    assert json.loads(outcome.output) == json.loads(payload)
    assert len(outcome.output.encode()) < len(payload.encode())
