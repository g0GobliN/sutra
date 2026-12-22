"""Multi-field JSON documents over the cap are compressed within their share.

A document with several medium string fields pays for a marker per rewritten
field, so each field's threshold must be evaluated against its per-field share
rather than the whole-document cap. Active modes use a four-byte-per-character
worst-case bound; off mode is a full disable and returns the document unchanged.
Documents whose ideal rewrite could not fit the cap skip the field pass without
walking every field through the text compressor.
"""

import json
import re
import time

import pytest

PROSE = "the deployment failed because the database was unreachable. "


def fixture_payloads():
    return {
        "ascii-8x4k": json.dumps({f"f{i}": "a" * 4096 for i in range(8)}),
        "prose-10x4k": json.dumps(
            {f"f{i}": (PROSE * 80)[:4096] for i in range(10)}),
        "ascii-10x3.5k": json.dumps({f"f{i}": "b" * 3584 for i in range(10)}),
    }


FIXTURES = fixture_payloads()


def compress(sutra, payload, *, max_bytes=24_576, ref=None, cfg=None):
    return sutra.engine.compress(
        payload,
        max_bytes=max_bytes,
        head_bytes=12_288,
        tail_bytes=6_144,
        ref=ref,
        cfg=cfg,
    )


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_multi_field_documents_compress_in_balanced(sutra, name):
    payload = FIXTURES[name]
    ref = sutra.engine.Ref("su_" + "c" * 32, 168)

    out, stats = compress(sutra, payload, ref=ref)

    original_bytes = len(payload.encode("utf-8"))
    compressed_bytes = len(out.encode("utf-8"))
    assert stats["rule"] == "json-fields"
    assert stats["changed"] is True
    assert compressed_bytes <= 24_576
    assert (original_bytes - compressed_bytes) / original_bytes >= 0.40

    before = json.loads(payload)
    after = json.loads(out)
    assert isinstance(before, dict) and isinstance(after, dict)
    assert type(after) is type(before)
    assert set(after) == set(before)
    assert all("[sutra:" in after[key] for key in before)
    assert all(f'field="/{key}"' in after[key] for key in before)
    assert ref.id in out
    assert stats["omitted_bytes"] == original_bytes - compressed_bytes


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_off_mode_returns_json_inputs_unchanged(sutra, name, monkeypatch):
    monkeypatch.setenv("SUTRA_MODE", "off")
    cfg = sutra.config.resolve()
    assert cfg.mode == "off"
    assert cfg.enabled is False
    payload = FIXTURES[name]
    ref = sutra.engine.Ref("su_" + "d" * 32, 168)

    out, stats = compress(sutra, payload, ref=ref, cfg=cfg)

    assert out == payload
    assert stats["rule"] == "disabled"
    assert stats["changed"] is False
    assert stats["omitted_bytes"] == 0


def test_field_pointer_and_full_recovery_are_exact(sutra):
    original = {f"f{i}": (PROSE * 80)[:4096] for i in range(10)}
    payload = json.dumps(original)

    out = sutra.compress_result(payload)
    assert out != payload
    parsed = json.loads(out)
    assert isinstance(parsed, dict)
    assert set(parsed) == set(original)
    ident = re.search(r"id=(su_[0-9a-f]{32})", out).group(1)

    for key, text in original.items():
        response = json.loads(sutra.recovery.handle_tool_call({
            "id": ident,
            "field": f"/{key}",
            "mode": "full",
            "max_bytes": 65_536,
        }))
        assert response["status"] == "ok"
        assert response["field"] == f"/{key}"
        assert response["content"] == text

    full = json.loads(sutra.recovery.handle_tool_call({
        "id": ident,
        "mode": "full",
        "max_bytes": 65_536,
    }))
    assert full["status"] == "ok"
    assert full["content"] == payload
    assert full["sha256_verified"] is True


def test_many_short_fields_skip_field_walk_quickly(sutra, monkeypatch):
    payload = json.dumps({f"f{i}": "a" * 400 for i in range(300)})
    calls = []
    real = sutra.engine._compress_json_values

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(sutra.engine, "_compress_json_values", counting)
    started = time.perf_counter()
    out, stats = sutra.engine.compress(payload, max_bytes=24_576)
    elapsed = time.perf_counter() - started

    assert out == payload
    assert stats["rule"] == "json-kept"
    assert stats["changed"] is False
    assert calls == []
    assert elapsed < 0.5


def test_a_single_huge_field_is_unaffected(sutra):
    payload = json.dumps({"body": "z" * 40_000, "id": 7, "ok": True})
    ref = sutra.engine.Ref("su_" + "e" * 32, 168)

    out, stats = compress(sutra, payload, ref=ref)

    assert stats["rule"] == "json-fields"
    assert stats["changed"] is True
    parsed = json.loads(out)
    assert isinstance(parsed, dict)
    assert set(parsed) == {"body", "id", "ok"}
    assert parsed["id"] == 7
    assert parsed["ok"] is True
    assert 'field="/body"' in parsed["body"]
    assert ref.id in out
    assert len(out.encode("utf-8")) <= 24_576
    assert stats["omitted_bytes"] > 0
