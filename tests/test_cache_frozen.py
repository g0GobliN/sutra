"""Frozen-prefix replay across a synthetic multi-turn conversation."""

from __future__ import annotations

import copy
import json

from conftest import load_plugin, plugin_module

load_plugin()
hybrid = plugin_module("hybrid")
config = plugin_module("config")
prompt = plugin_module("prompt")
store_module = plugin_module("store")
cache_state = plugin_module("cache_state")

MODEL = "m"
PROVIDER = "opencode-go"


def _verbose_system() -> str:
    return "\n".join([
        "You are a careful coding assistant in a local repository.",
        "Inspect before editing. Preserve behavior and never guess paths.",
        *[f"- Note that you should inspect component_{i:02d} carefully in order "
          f"to confirm its behavior at this point in time without guessing."
          for i in range(36)],
    ])


def _verbose_assistant(tag: str, count: int = 40) -> str:
    return "\n".join(
        f"Note that step {i} of the {tag} review was completed in order to "
        f"verify check_{tag}_{i} at this point in time."
        for i in range(count)
    )


def _tool_body(tag: str, index: int) -> str:
    lines = [f"$ pytest -q tests/{tag}_{index}_test.py --collect-only"]
    for i in range(50):
        lines.append(
            f"tests/{tag}_{index}_test.py::case_{i:02d} "
            f"src/{tag}/module_{i:02d}.py:{i}: collected")
    lines.append("50 tests collected in 0.42s")
    return "\n".join(lines)


def _tools():
    return [{
        "type": "function",
        "function": {
            "name": "bash",
            "description": (
                "Note that this tool runs one bounded shell command in order "
                "to inspect the repository. It is worth noting that long "
                "commands are not appropriate here."),
            "parameters": {"type": "object", "required": ["command"]},
        },
    }]


def _exchange(tag: str, index: int):
    call_id = f"call_{tag}_{index}"
    return [
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": "bash",
                         "arguments": json.dumps({"command": f"pytest -q tests/{tag}_{index}"})},
        }]},
        {"role": "tool", "tool_call_id": call_id,
         "content": _tool_body(tag, index)},
    ]


_PROMPTS = [
    "From the first log, how many tests were collected? Reply exactly: N=50",
    "From the next log, how many tests were collected? Reply exactly: N=50",
    "From the following log, how many tests were collected? Reply exactly: N=50",
    "From the last log, how many tests were collected? Reply exactly: N=50",
]


def _base_messages():
    return [
        {"role": "assistant", "content": _verbose_assistant("initial_plan")},
        {"role": "user", "content": "Continue the repository review."},
        *_exchange("t0", 0),
        {"role": "assistant", "content": "I reviewed the first result."},
        {"role": "user", "content": "Continue with the next check."},
        *_exchange("t0", 1),
        {"role": "assistant", "content": "ready"},
        {"role": "tool", "tool_call_id": "call_seed", "content": _tool_body("t1", 0)},
        {"role": "user", "content": "The next result is t1_0 from earlier."},
    ]


def _raw_request(turn: int) -> dict:
    messages = copy.deepcopy(_base_messages())
    for index in range(turn + 1):
        messages.append({"role": "user", "content": _PROMPTS[index]})
        if index < turn:
            messages.append({"role": "assistant",
                             "content": f"ANSWER={50}"})
            messages.append({"role": "user",
                             "content": f"Next inspect t{index + 1}; keep src/t1/module_00.py in mind."})
            messages.extend(_exchange(f"t{index + 1}", 0))
            messages.append({"role": "assistant", "content": "working"})
            messages.extend(_exchange(f"t{index + 1}", 1))
    return {
        "model": MODEL,
        "system": _verbose_system(),
        "tools": _tools(),
        "messages": messages,
        "max_tokens": 120,
    }


def _configure(monkeypatch, tmp_path, mode="balanced"):
    monkeypatch.setenv("SUTRA_ENABLED", "1")
    monkeypatch.setenv("SUTRA_MODE", mode)
    monkeypatch.setenv("SUTRA_PROMPT", "1")
    monkeypatch.setenv("SUTRA_PROMPT_KEEP_LAST", "4")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", "0")
    monkeypatch.setenv("SUTRA_PROMPT_STORE_HOST", "1")
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    return config.resolve()


def _collect_strings(obj, out: set[str]) -> None:
    if isinstance(obj, str):
        out.add(obj)
    elif isinstance(obj, list):
        for item in obj:
            _collect_strings(item, out)
    elif isinstance(obj, dict):
        for value in obj.values():
            _collect_strings(value, out)


def _marker_ids(request) -> list[str]:
    text = json.dumps(request, ensure_ascii=False)
    import re

    return sorted(set(re.findall(r'id=\\?"(su_[0-9a-f]{32})\\?"', text)))


def _common_prefix_tokens(previous: dict | None, current: dict) -> int:
    if previous is None:
        return 0
    if previous.get("system") != current.get("system"):
        return 0
    if previous.get("tools") != current.get("tools"):
        return 0
    previous_messages = previous.get("messages")
    current_messages = current.get("messages")
    if not isinstance(previous_messages, list) or not isinstance(current_messages, list):
        return 0
    count = 0
    for before, after in zip(previous_messages, current_messages):
        if before != after:
            break
        count += 1
    if count == 0:
        return 0
    shared = {"model": current.get("model"),
              "messages": previous_messages[:count]}
    if "system" in current:
        shared["system"] = current["system"]
    if "tools" in current:
        shared["tools"] = current["tools"]
    return hybrid.request_tokens(shared)


def _run_arm(tmp_path, monkeypatch, *, frozen: bool, mode="balanced"):
    cfg = _configure(monkeypatch, tmp_path, mode)
    handle = store_module.Store(store_module.StoreConfig(
        directory=str(tmp_path / ("store-frozen" if frozen else "store-plain"))))
    retain = prompt.host_retainer(store=handle, session_id="s1")
    ledger = cache_state.CacheLedger(ttl_seconds=3_600) if frozen else None
    originals: set[str] = set()
    for turn in range(4):
        _collect_strings(_raw_request(turn), originals)
    previous = None
    rows = []
    outputs = []
    for turn in range(4):
        raw = _raw_request(turn)
        state = (ledger.request_state(PROVIDER, MODEL, "s1", raw)
                 if ledger is not None else None)
        decision = hybrid.optimize_request(
            raw, cfg=cfg, retain=retain,
            cached_prefix_tokens=state.cached_prefix_tokens if state else 0,
            cache_state=state)
        outbound = (decision.request if decision.changed
                    and isinstance(decision.request, dict)
                    else copy.deepcopy(raw))
        if ledger is not None:
            ledger.record_sent(PROVIDER, MODEL, "s1", raw, outbound,
                               replayed=bool(state and state.matched))
        total = hybrid.request_tokens(outbound)
        cached = min(total, _common_prefix_tokens(previous, outbound))
        usage = {
            "prompt_tokens": total,
            "completion_tokens": 40,
            "prompt_tokens_details": {"cached_tokens": cached},
        }
        if ledger is not None:
            ledger.observe_usage(PROVIDER, MODEL, "s1", usage)
        markers = _marker_ids(outbound)
        recovery_ok = True
        for marker_id in markers:
            entry = handle.get(marker_id)
            if getattr(entry, "status", "") != "ok":
                recovery_ok = False
                break
            text = handle.read_bytes(entry.entry).decode("utf-8", "replace")
            if text not in originals:
                recovery_ok = False
                break
        cost = hybrid.weighted_cost(
            input_tokens=total, output_tokens=40,
            cached_input_tokens=cached)
        rows.append({
            "turn": turn,
            "changed": decision.changed,
            "tokens": total,
            "cached": cached,
            "cost": cost,
            "recovery_ok": recovery_ok,
            "markers": len(markers),
        })
        outputs.append(copy.deepcopy(outbound))
        previous = outbound
    return rows, outputs, ledger


def test_frozen_replay_keeps_prefix_byte_identical_and_lowers_simulated_cost(
        tmp_path, monkeypatch):
    frozen_rows, frozen_out, ledger = _run_arm(
        tmp_path, monkeypatch, frozen=True)
    plain_rows, plain_out, _ = _run_arm(
        tmp_path, monkeypatch, frozen=False)

    assert frozen_rows[0]["changed"] and frozen_rows[0]["markers"] > 0
    assert all(row["recovery_ok"] for row in frozen_rows)
    # T2+ replay the previous outbound prefix byte-for-byte, even though some
    # of those messages have aged out of keep_last.
    for index in range(1, 4):
        previous = frozen_out[index - 1]
        current = frozen_out[index]
        assert current["system"] == previous["system"]
        assert current["tools"] == previous["tools"]
        count = len(previous["messages"])
        assert current["messages"][:count] == previous["messages"]
        assert frozen_rows[index]["cached"] > 0
        assert ledger.get(PROVIDER, MODEL, "s1").frozen is not None

    # The unfrozen arm rewrites aging messages and loses the provider prefix.
    assert plain_rows[1]["cached"] < frozen_rows[1]["cached"]
    assert sum(row["cost"] for row in frozen_rows) < \
        sum(row["cost"] for row in plain_rows)
    assert all(row["recovery_ok"] for row in plain_rows)


def test_later_citation_does_not_mutate_frozen_preview(tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, "balanced")
    handle = store_module.Store(store_module.StoreConfig(
        directory=str(tmp_path / "store-cite")))
    retain = prompt.host_retainer(store=handle, session_id="s-cite")
    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    outputs = []
    for turn in range(3):
        raw = _raw_request(turn)
        if turn == 2:
            new_citation = "Please cite src/t1/module_00.py in your answer."
            raw["messages"][-1]["content"] += " " + new_citation
        state = ledger.request_state(PROVIDER, MODEL, "s-cite", raw)
        decision = hybrid.optimize_request(
            raw, cfg=cfg, retain=retain,
            cached_prefix_tokens=state.cached_prefix_tokens,
            cache_state=state)
        outbound = (decision.request if decision.changed
                    and isinstance(decision.request, dict) else raw)
        ledger.record_sent(PROVIDER, MODEL, "s-cite", raw, outbound,
                           replayed=bool(state.matched))
        ledger.observe_usage(PROVIDER, MODEL, "s-cite", {
            "prompt_tokens": hybrid.request_tokens(outbound),
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 0 if turn == 0 else 500},
        })
        outputs.append(copy.deepcopy(outbound))
    for index in range(1, len(outputs)):
        previous = outputs[index - 1]
        current = outputs[index]
        assert current["messages"][:len(previous["messages"])] == \
            previous["messages"]
    # Idempotence: replaying the same raw request through the same frozen state
    # yields the identical outbound bytes and marker set.
    raw_last = _raw_request(2)
    raw_last["messages"][-1]["content"] += \
        " Please cite src/t1/module_00.py in your answer."
    again_state = ledger.request_state(PROVIDER, MODEL, "s-cite", raw_last)
    again = hybrid.optimize_request(
        raw_last, cfg=cfg, retain=retain,
        cached_prefix_tokens=again_state.cached_prefix_tokens,
        cache_state=again_state)
    assert again.changed and again.request == outputs[-1]


def test_cold_miss_and_ttl_expiry_refresh_once_then_freeze(tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, "balanced")
    handle = store_module.Store(store_module.StoreConfig(
        directory=str(tmp_path / "store-miss")))
    retain = prompt.host_retainer(store=handle, session_id="s-miss")
    now = [100.0]
    ledger = cache_state.CacheLedger(ttl_seconds=100, clock=lambda: now[0])
    raw0, raw1, raw2, raw3 = (_raw_request(i) for i in range(4))

    # T1: full pass, freeze epoch 1; cached=0 on first send keeps the snapshot.
    d0 = hybrid.optimize_request(
        raw0, cfg=cfg, retain=retain,
        cache_state=ledger.request_state(PROVIDER, MODEL, "s-miss", raw0))
    out0 = d0.request if d0.changed else raw0
    ledger.record_sent(PROVIDER, MODEL, "s-miss", raw0, out0)
    ledger.observe_usage(PROVIDER, MODEL, "s-miss", {
        "prompt_tokens": 100, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 0}})
    assert ledger.get(PROVIDER, MODEL, "s-miss").epoch == 1
    assert ledger.get(PROVIDER, MODEL, "s-miss").frozen is not None

    # T2: replay frozen prefix and report a cold miss (cached=0 on a matching
    # prefix) -> snapshot invalidated for one full pass on T3.
    state1 = ledger.request_state(PROVIDER, MODEL, "s-miss", raw1)
    assert state1.matched is True
    d1 = hybrid.optimize_request(
        raw1, cfg=cfg, retain=retain, cache_state=state1)
    out1 = d1.request if d1.changed else raw1
    assert out1["messages"][:len(out0["messages"])] == out0["messages"]
    ledger.record_sent(PROVIDER, MODEL, "s-miss", raw1, out1, replayed=True)
    ledger.observe_usage(PROVIDER, MODEL, "s-miss", {
        "prompt_tokens": 120, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 0}})
    assert ledger.get(PROVIDER, MODEL, "s-miss").frozen is None
    assert ledger.request_state(PROVIDER, MODEL, "s-miss", raw2).matched is False

    # T3: one full pass, freeze epoch 2, then a positive hit confirms warm.
    state2 = ledger.request_state(PROVIDER, MODEL, "s-miss", raw2)
    d2 = hybrid.optimize_request(
        raw2, cfg=cfg, retain=retain, cache_state=state2)
    out2 = d2.request if d2.changed else raw2
    ledger.record_sent(PROVIDER, MODEL, "s-miss", raw2, out2)
    assert ledger.get(PROVIDER, MODEL, "s-miss").epoch == 2
    ledger.observe_usage(PROVIDER, MODEL, "s-miss", {
        "prompt_tokens": 160, "completion_tokens": 5,
        "prompt_tokens_details": {"cached_tokens": 100}})
    assert ledger.get(PROVIDER, MODEL, "s-miss").warm is True

    # T4: replay the new epoch's prefix.
    state3 = ledger.request_state(PROVIDER, MODEL, "s-miss", raw3)
    assert state3.matched is True and state3.epoch == 2
    d3 = hybrid.optimize_request(
        raw3, cfg=cfg, retain=retain, cache_state=state3)
    out3 = d3.request if d3.changed else raw3
    assert out3["messages"][:len(out2["messages"])] == out2["messages"]

    # TTL expiry drops the frozen snapshot and the next send starts a new epoch.
    now[0] += 101
    expired = ledger.request_state(PROVIDER, MODEL, "s-miss", raw3)
    assert expired.matched is False and expired.frozen_prefix is None
    d4 = hybrid.optimize_request(
        raw3, cfg=cfg, retain=retain, cache_state=expired)
    out4 = d4.request if d4.changed else raw3
    ledger.record_sent(PROVIDER, MODEL, "s-miss", raw3, out4)
    assert ledger.get(PROVIDER, MODEL, "s-miss").epoch == 3


def test_malformed_state_falls_back_and_session_isolation_holds(
        tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, "balanced")
    handle = store_module.Store(store_module.StoreConfig(
        directory=str(tmp_path / "store-malformed")))
    retain = prompt.host_retainer(store=handle, session_id="s-mal")
    raw = _raw_request(0)
    cold = hybrid.optimize_request(raw, cfg=cfg, retain=retain)
    assert cold.changed
    bad_state = {"frozen_prefix": {
        "shape": "messages",
        "raw_message_count": 4,
        "raw_prefix_hash": "wrong",
        "prefix_fields": {"system": "mutated"},
        "message_prefix": [{"role": "user", "content": "evil"}],
    }, "cached_prefix_tokens": 500}
    fallback = hybrid.optimize_request(
        raw, cfg=cfg, retain=retain, cache_state=bad_state)
    assert fallback.changed
    assert fallback.request == cold.request
    weird = hybrid.optimize_request(
        raw, cfg=cfg, retain=retain,
        cache_state={"frozen_prefix": "not-a-snapshot", "warm": True})
    assert weird.changed and weird.request == cold.request
    assert hybrid.optimize_request(
        raw, cfg=cfg, retain=retain, frozen_state={}).changed

    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    ledger.record_sent(PROVIDER, MODEL, "s-a", _raw_request(0), _raw_request(0))
    ledger.record_sent(PROVIDER, MODEL, "s-b", _raw_request(0), _raw_request(0))
    ledger.observe_usage(PROVIDER, MODEL, "s-a", {
        "prompt_tokens": 100, "completion_tokens": 2,
        "prompt_tokens_details": {"cached_tokens": 0}})
    # A cold miss on session s-a must not invalidate s-b.
    ledger.record_sent(PROVIDER, MODEL, "s-a", _raw_request(1),
                       _raw_request(1), replayed=True)
    ledger.observe_usage(PROVIDER, MODEL, "s-a", {
        "prompt_tokens": 100, "completion_tokens": 2,
        "prompt_tokens_details": {"cached_tokens": 0}})
    assert ledger.get(PROVIDER, MODEL, "s-a").frozen is None
    assert ledger.get(PROVIDER, MODEL, "s-b").frozen is not None
    assert ledger.request_state(PROVIDER, MODEL, "s-b", _raw_request(1)).matched


def test_cache_config_disables_freeze_and_scope_change_refreshes(
        tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_CACHE_TTL_SECONDS", "0")
    cfg = config.resolve()
    assert cfg.cache_ttl_seconds == 0
    ledger = cache_state.CacheLedger(ttl_seconds=cfg.cache_ttl_seconds)
    raw = _raw_request(0)
    ledger.record_sent(PROVIDER, MODEL, "s-cfg", raw, raw)
    assert ledger.get(PROVIDER, MODEL, "s-cfg") is None
    assert ledger.request_state(PROVIDER, MODEL, "s-cfg", raw).matched is False

    monkeypatch.setenv("SUTRA_CACHE_TTL_SECONDS", "3600")
    monkeypatch.setenv("SUTRA_CACHE_MAX_ENTRIES", "7")
    monkeypatch.setenv("SUTRA_CACHE_MAX_BYTES", "65536")
    cfg = config.resolve()
    assert cfg.cache_ttl_seconds == 3600
    assert cfg.cache_max_entries == 7 and cfg.cache_max_bytes == 65536
    scope_balanced = cache_state.config_signature(cfg)
    ledger = cache_state.CacheLedger(
        ttl_seconds=cfg.cache_ttl_seconds,
        max_entries=cfg.cache_max_entries,
        max_bytes=cfg.cache_max_bytes)
    ledger.record_sent(PROVIDER, MODEL, "s-cfg", raw, raw,
                       scope=scope_balanced)
    assert ledger.request_state(
        PROVIDER, MODEL, "s-cfg", raw, scope=scope_balanced).matched is True
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    scope_aggressive = cache_state.config_signature(config.resolve())
    assert scope_aggressive != scope_balanced
    assert ledger.request_state(
        PROVIDER, MODEL, "s-cfg", raw, scope=scope_aggressive).matched is False
    ledger.record_sent(PROVIDER, MODEL, "s-cfg", raw, raw,
                       scope=scope_aggressive)
    assert ledger.get(PROVIDER, MODEL, "s-cfg").epoch == 2


def test_hermes_middleware_and_usage_hook_drive_frozen_replay(
        tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, "balanced")
    sutra = plugin_module("__init__")
    raw0, raw1 = _raw_request(0), _raw_request(1)
    first = sutra.request_middleware(request=raw0, session_id="sess-h")
    assert isinstance(first, dict) and first["request"] is not None
    sent0 = first["request"]
    sutra.api_usage(
        session_id="sess-h", model=MODEL, provider=PROVIDER,
        usage={"prompt_tokens": 100, "completion_tokens": 10,
               "prompt_tokens_details": {"cached_tokens": 0}})
    second = sutra.request_middleware(request=raw1, session_id="sess-h")
    assert isinstance(second, dict) and second["request"] is not None
    sent1 = second["request"]
    assert sent1["system"] == sent0["system"]
    assert sent1["tools"] == sent0["tools"]
    assert sent1["messages"][:len(sent0["messages"])] == sent0["messages"]
    sutra.api_usage(
        session_id="sess-h", model=MODEL, provider=PROVIDER,
        usage={"prompt_tokens": 180, "completion_tokens": 10,
               "prompt_tokens_details": {"cached_tokens": 120}})
    ledger = cache_state.default_ledger(
        ttl_seconds=cfg.cache_ttl_seconds,
        max_entries=cfg.cache_max_entries,
        max_bytes=cfg.cache_max_bytes)
    namespace = cache_state.ledger_namespace(
        host="hermes", profile=config.hermes_home(), store=cfg.store_dir)
    entry = ledger.get(PROVIDER, MODEL, "sess-h", namespace=namespace)
    assert entry is not None and entry.warm is True and entry.cached_tokens == 120

    # No session id: current behaviour, no cache ledger row and no rewrite.
    ledger.clear()
    plain = sutra.request_middleware(request=raw0)
    assert isinstance(plain, dict) or plain is None
    assert len(ledger) == 0


def test_hermes_profile_namespace_isolates_same_session(tmp_path, monkeypatch):
    sutra = plugin_module("__init__")
    cache_state.reset_default_ledger()
    raw0, raw1 = _raw_request(0), _raw_request(1)

    p1 = tmp_path / "profile1"
    monkeypatch.setenv("HERMES_HOME", str(p1 / "hermes"))
    cfg1 = _configure(monkeypatch, p1)
    ns1 = cache_state.ledger_namespace(
        host="hermes", profile=config.hermes_home(), store=cfg1.store_dir)
    first = sutra.request_middleware(request=copy.deepcopy(raw0),
                                     session_id="same-session")
    assert isinstance(first, dict) and first["request"] is not None
    out0 = first["request"]

    p2 = tmp_path / "profile2"
    monkeypatch.setenv("HERMES_HOME", str(p2 / "hermes"))
    cfg2 = _configure(monkeypatch, p2)
    ns2 = cache_state.ledger_namespace(
        host="hermes", profile=config.hermes_home(), store=cfg2.store_dir)
    assert ns1 != ns2
    second = sutra.request_middleware(request=copy.deepcopy(raw1),
                                      session_id="same-session")
    assert isinstance(second, dict) and second["request"] is not None

    ledger = cache_state.default_ledger(
        ttl_seconds=cfg2.cache_ttl_seconds,
        max_entries=cfg2.cache_max_entries,
        max_bytes=cfg2.cache_max_bytes)
    entry1 = ledger.get(PROVIDER, MODEL, "same-session", namespace=ns1)
    entry2 = ledger.get(PROVIDER, MODEL, "same-session", namespace=ns2)
    assert entry1 is not None and entry2 is not None
    assert entry1 is not entry2
    # Profile 2 did not rewrite profile 1's frozen row.
    assert entry1.last_raw_count == len(raw0["messages"])
    assert entry2.last_raw_count == len(raw1["messages"])
    assert ledger.get(PROVIDER, MODEL, "same-session", namespace="") is None
    assert out0 is not None


def test_frozen_replay_applies_floor_to_suffix_only(tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, "balanced")
    handle = store_module.Store(store_module.StoreConfig(
        directory=str(tmp_path / "store-floor")))
    retain = prompt.host_retainer(store=handle, session_id="s-floor")
    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    raw0 = _raw_request(0)
    base = hybrid.optimize_request(raw0, cfg=cfg, retain=retain)
    assert base.changed and base.request is not None
    out0 = base.request
    ledger.record_sent(PROVIDER, MODEL, "s-floor", raw0, out0)

    raw1 = copy.deepcopy(raw0)
    suffix = _exchange("t-floor", 0)
    for index in range(4):
        suffix.extend([
            {"role": "user", "content": f"continue {index}"},
            {"role": "assistant", "content": "ok"},
        ])
    suffix.append({"role": "assistant", "content": "done"})
    raw1["messages"] = copy.deepcopy(raw0["messages"]) + suffix
    state = ledger.request_state(PROVIDER, MODEL, "s-floor", raw1)
    assert state.matched is True and state.frozen_prefix is not None

    # The 100% floor gates only the appended suffix; the warm frozen prefix is
    # replayed unchanged and the request is still accepted.
    strict = hybrid.optimize_request(
        raw1, cfg=cfg, retain=retain, cache_state=state,
        min_saving_percent=100)
    assert strict.changed and strict.request is not None
    assert any(layer.get("layer") == "frozen_prefix"
               for layer in strict.layers)
    assert strict.request["messages"][:len(out0["messages"])] == out0["messages"]
    assert (strict.request["messages"][len(out0["messages"]):]
            == raw1["messages"][len(raw0["messages"]):])
    assert not [layer for layer in strict.layers
                if layer.get("layer") != "frozen_prefix" and layer.get("applied")]

    # With the floor lifted the suffix is optimized too.
    open_floor = hybrid.optimize_request(
        raw1, cfg=cfg, retain=retain, cache_state=state,
        min_saving_percent=0)
    assert open_floor.changed and open_floor.request is not None
    assert (open_floor.request["messages"][:len(out0["messages"])]
            == out0["messages"])
    assert (open_floor.request["messages"][len(out0["messages"]):]
            != raw1["messages"][len(raw0["messages"]):])
