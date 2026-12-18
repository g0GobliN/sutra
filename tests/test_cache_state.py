"""In-memory provider-cache state: usage normalization, ledger bounds and safety."""

from __future__ import annotations

from conftest import plugin_module

cache_state = plugin_module("cache_state")


def _turn(turn: int = 1):
    messages = [
        {"role": "user", "content": "task 0"},
        {"role": "assistant", "content": "done"},
    ]
    for index in range(1, turn):
        messages.append({"role": "user", "content": f"task {index}"})
        messages.append({"role": "assistant", "content": "done"})
    return {
        "model": "m",
        "system": "instructions",
        "tools": [{"type": "function", "function": {"name": "read"}}],
        "messages": messages,
    }


def test_usage_shapes_normalize_to_one_bucket_set():
    openai = cache_state.normalize_usage({
        "prompt_tokens": 120,
        "completion_tokens": 8,
        "prompt_tokens_details": {"cached_tokens": 64},
    })
    assert openai.input_tokens == 120
    assert openai.output_tokens == 8
    assert openai.cached_input_tokens == 64
    assert openai.reported_cache is True

    deepseek = cache_state.normalize_usage({
        "prompt_tokens": 500,
        "completion_tokens": 20,
        "prompt_cache_hit_tokens": 300,
    })
    assert deepseek.input_tokens == 500
    assert deepseek.cached_input_tokens == 300
    assert deepseek.reported_cache is True

    anthropic = cache_state.normalize_usage({
        "input_tokens": 10,
        "output_tokens": 4,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 20,
    })
    assert anthropic.input_tokens == 130
    assert anthropic.cached_input_tokens == 100
    assert anthropic.cache_write_tokens == 20
    assert anthropic.reported_cache is True

    google = cache_state.normalize_usage({
        "usageMetadata": {
            "promptTokenCount": 200,
            "candidatesTokenCount": 12,
            "cachedContentTokenCount": 150,
        },
    })
    assert google.input_tokens == 200
    assert google.cached_input_tokens == 150

    # Full response wrapper and the proxy/metrics normalized names both work.
    wrapped = cache_state.normalize_usage({
        "message": {"usage": {
            "input_tokens": 50, "output_tokens": 2,
            "cache_read_tokens": 40,
        }},
    })
    assert wrapped.input_tokens == 50 and wrapped.cached_input_tokens == 40
    assert cache_state.normalize_usage(None) is None
    assert cache_state.normalize_usage({}) is None
    assert cache_state.normalize_usage({"usage": "bad"}) is None
    assert cache_state.normalize_usage({
        "prompt_tokens": True, "completion_tokens": -1,
    }) is None


def test_session_headers_allowlist_never_reads_auth_headers():
    class Headers:
        def __init__(self, values):
            self.values = values
            self.read = []

        def get(self, name):
            self.read.append(name.lower())
            return self.values.get(name)

    headers = Headers({
        "authorization": "Bearer secret",
        "x-api-key": "secret",
        "x-opencode-session": "sess-42",
    })
    assert cache_state.session_from_headers(headers) == "sess-42"
    assert "authorization" not in headers.read
    assert "x-api-key" not in headers.read
    assert cache_state.session_from_headers(Headers({})) == ""
    assert cache_state.session_from_headers(Headers({
        "x-session-id": "bad\nvalue",
    })) == ""


def test_request_state_matches_extended_raw_prefix_and_resets_on_mismatch():
    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    t1 = _turn(1)
    assert ledger.request_state("p", "m", "s1", t1).matched is False
    ledger.record_sent("p", "m", "s1", t1, t1)
    entry = ledger.get("p", "m", "s1")
    assert entry is not None and entry.frozen is not None and entry.epoch == 1

    t2 = _turn(2)
    state = ledger.request_state("p", "m", "s1", t2)
    assert state.matched is True
    assert state.frozen_prefix is not None
    assert cache_state.frozen_matches_request(t2, state) is True

    changed = _turn(2)
    changed["messages"][0]["content"] = "edited history"
    mismatch = ledger.request_state("p", "m", "s1", changed)
    assert mismatch.matched is False
    assert mismatch.frozen_prefix is None
    assert mismatch.cached_prefix_tokens == 0
    assert cache_state.frozen_matches_request(changed, state) is False

    # A different session or model is isolated.
    assert ledger.request_state("p", "m", "s2", t2).matched is False
    assert ledger.request_state("p", "other", "s1", t2).matched is False


def test_usage_observation_warms_and_cold_miss_refreshes_epoch():
    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    t1, t2, t3 = _turn(1), _turn(2), _turn(3)
    ledger.record_sent("p", "m", "s1", t1, t1)
    assert ledger.get("p", "m", "s1").epoch == 1
    # First send has no prior prefix to hit; a zero cached count keeps the
    # freshly frozen snapshot for the next request.
    ledger.observe_usage("p", "m", "s1", {
        "prompt_tokens": 100, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 0},
    })
    assert ledger.get("p", "m", "s1").frozen is not None

    state = ledger.request_state("p", "m", "s1", t2)
    assert state.matched is True
    ledger.record_sent("p", "m", "s1", t2, t2, replayed=True)
    # A replayed prefix coming back with zero cached tokens is a cold miss:
    # drop the frozen snapshot so the next request gets one full pass.
    ledger.observe_usage("p", "m", "s1", {
        "prompt_tokens": 120, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 0},
    })
    entry = ledger.get("p", "m", "s1")
    assert entry.frozen is None and entry.warm is False
    assert ledger.request_state("p", "m", "s1", t3).matched is False
    ledger.record_sent("p", "m", "s1", t3, t3)
    assert ledger.get("p", "m", "s1").epoch == 2

    # A positive hit confirms warm state and keeps the snapshot.
    ledger.observe_usage("p", "m", "s1", {
        "prompt_tokens": 120, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 90},
    })
    entry = ledger.get("p", "m", "s1")
    assert entry.warm is True and entry.cached_tokens == 90
    assert entry.frozen is not None


def test_ttl_expiry_bounds_and_malformed_state_fail_open():
    now = [100.0]
    ledger = cache_state.CacheLedger(ttl_seconds=10, max_entries=2,
                                     clock=lambda: now[0])
    t1 = _turn(1)
    ledger.record_sent("p", "m", "s1", t1, t1)
    ledger.record_sent("p", "m", "s2", t1, t1)
    ledger.record_sent("p", "m", "s3", t1, t1)
    assert len(ledger) == 2
    assert ledger.get("p", "m", "s1") is None
    assert ledger.get("p", "m", "s3") is not None
    now[0] = 111.0
    expired = ledger.request_state("p", "m", "s3", t1)
    assert expired.matched is False and expired.frozen_prefix is None
    ledger.record_sent("p", "m", "s3", t1, t1)
    assert ledger.get("p", "m", "s3").epoch == 2

    now[0] = 122.0
    assert ledger.stats()["entries"] == 0
    assert ledger.stats()["bytes"] == 0
    assert len(ledger) == 0
    ledger.record_sent("p", "m", "s3", t1, t1)
    assert ledger.stats()["entries"] == 1
    assert ledger.get("p", "m", "s3").epoch == 1

    tiny = cache_state.CacheLedger(ttl_seconds=60, max_entries=2,
                                   max_bytes=16)
    tiny.record_sent("p", "m", "big", t1, t1)
    assert tiny.get("p", "m", "big").frozen is None

    assert cache_state.coerce_request_state({"frozen_prefix": {
        "shape": "messages", "raw_message_count": "bad"}}) is None
    assert cache_state.frozen_matches_request(t1, None) is False
    malformed = cache_state.CacheLedger()
    assert malformed.request_state("p", "m", "s", "not a request").matched is False
    assert cache_state.session_from_headers(None) == ""


def test_ledger_bytes_accounting_across_invalidate_ttl_and_cold_miss():
    now = [100.0]
    ledger = cache_state.CacheLedger(ttl_seconds=10, clock=lambda: now[0])
    t1 = _turn(1)
    ledger.record_sent("p", "m", "s1", t1, t1)
    entry = ledger.get("p", "m", "s1")
    assert entry is not None and entry.frozen is not None
    snapshot = entry.frozen.snapshot_bytes()
    assert snapshot > 0
    assert ledger.stats()["bytes"] == snapshot

    assert ledger.invalidate("p", "m", "s1") is True
    assert ledger.stats()["bytes"] == 0
    assert ledger.get("p", "m", "s1").frozen is None

    ledger.record_sent("p", "m", "s1", t1, t1)
    assert ledger.stats()["bytes"] == snapshot
    now[0] += 11
    assert ledger.request_state("p", "m", "s1", t1).matched is False
    assert ledger.stats()["bytes"] == 0

    now[0] = 100.0
    ledger.record_sent("p", "m", "s1", t1, t1)
    ledger.record_sent("p", "m", "s1", t1, t1, replayed=True)
    assert ledger.stats()["bytes"] == snapshot
    ledger.observe_usage("p", "m", "s1", {
        "prompt_tokens": 120, "completion_tokens": 2,
        "prompt_tokens_details": {"cached_tokens": 0}})
    assert ledger.get("p", "m", "s1").frozen is None
    assert ledger.stats()["bytes"] == 0

    ledger.record_sent("p", "m", "s1", t1, t1)
    assert ledger.stats()["bytes"] == snapshot
    ledger.configure(ttl_seconds=0)
    assert ledger.stats()["bytes"] == 0


def test_expired_row_purge_never_subtracts_live_entry_bytes():
    now = [100.0]
    ledger = cache_state.CacheLedger(ttl_seconds=10, clock=lambda: now[0])
    t1, t2 = _turn(1), _turn(2)
    ledger.record_sent("p", "m", "s-old", t1, t1)
    old_bytes = ledger.get("p", "m", "s-old").frozen.snapshot_bytes()
    now[0] = 105.0
    ledger.record_sent("p", "m", "s-live", t2, t2)
    live_bytes = ledger.get("p", "m", "s-live").frozen.snapshot_bytes()
    assert ledger.stats()["bytes"] == old_bytes + live_bytes
    now[0] = 111.0
    # Clearing through get() and then purging through stats() must count the
    # old row once, never twice against the still-live row.
    assert ledger.get("p", "m", "s-old").frozen is None
    assert ledger.stats() == {
        "entries": 1, "bytes": live_bytes, "ttl_seconds": 10,
        "max_entries": ledger.max_entries, "max_bytes": ledger.max_bytes,
    }
    assert ledger.get("p", "m", "s-live").frozen is not None


def test_ledger_namespace_isolation_and_raw_prefix_content_gate():
    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    t1, t2 = _turn(1), _turn(2)
    ns_a = cache_state.ledger_namespace(
        host="hermes", profile="/home/a", store="/store/a")
    ns_b = cache_state.ledger_namespace(
        host="hermes", profile="/home/b", store="/store/a")
    ns_proxy = cache_state.ledger_namespace(
        host="proxy", profile="/home/a", store="/store/a",
        upstream="https://api.example")
    assert len({ns_a, ns_b, ns_proxy}) == 3

    ledger.record_sent("p", "m", "s1", t1, t1, namespace=ns_a)
    assert ledger.request_state(
        "p", "m", "s1", t2, namespace=ns_a).matched is True
    for other in (ns_b, ns_proxy, ""):
        state = ledger.request_state("p", "m", "s1", t2, namespace=other)
        assert state.matched is False
        assert state.frozen_prefix is None
        assert state.cached_prefix_tokens == 0
        assert ledger.get("p", "m", "s1", namespace=other) is None
        assert ledger.invalidate("p", "m", "s1", namespace=other) is False

    # Reusing another session's header value with different content cannot
    # replay the frozen prefix: the raw-prefix hash is the content gate.
    changed = _turn(2)
    changed["system"] = "attacker controlled system prompt"
    spoof = ledger.request_state("p", "m", "s1", changed, namespace=ns_a)
    assert spoof.matched is False and spoof.frozen_prefix is None

    ledger.observe_usage("p", "m", "s1", {
        "prompt_tokens": 120, "completion_tokens": 2,
        "prompt_tokens_details": {"cached_tokens": 90}},
        namespace=ns_b)
    assert ledger.get("p", "m", "s1", namespace=ns_b).warm is True
    assert ledger.get("p", "m", "s1", namespace=ns_a).warm is False
