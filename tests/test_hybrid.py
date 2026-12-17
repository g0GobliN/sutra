"""Hybrid request-wide optimizer: cost model, layers, gates and recovery."""

from __future__ import annotations

import copy
import json

import pytest

from conftest import load_plugin, plugin_module

load_plugin()
hybrid = plugin_module("hybrid")
config = plugin_module("config")
mode_policy = plugin_module("mode_policy")
prompt = plugin_module("prompt")
store_module = plugin_module("store")


def _combined_marker(marker: str) -> str:
    combined = prompt._combined_preview_marker(marker)
    assert combined is not None
    return combined


def _cfg(monkeypatch, mode="balanced", **env):
    monkeypatch.setenv("SUTRA_MODE", mode)
    monkeypatch.setenv("SUTRA_ENABLED", "1")
    monkeypatch.setenv("SUTRA_PROMPT", "1")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_SAVING_PERCENT",
                       "0" if mode != "balanced" else "0")
    for key, value in env.items():
        monkeypatch.setenv(key, str(value))
    return config.resolve()


def _verbose_block(prefix: str, count: int = 40) -> str:
    verbs = ["inspect", "verify", "update", "review", "measure", "document",
             "compare", "collect", "validate", "render", "parse", "check",
             "format", "summarize", "confirm", "report", "locate", "protect", "keep", "trace"]
    lines = []
    for i in range(count):
        verb = verbs[i % len(verbs)]
        lines.append(
            f"Note that you should {verb} {prefix}_{i} in order to confirm behavior "
            f"at this point in time without guessing."
        )
    return "\n".join(lines)


def _request():
    assistant_old = "\n".join(
        f"Note that step {i} of the diagnosis was completed in order to confirm "
        f"the state of component_{i} at this point in time."
        for i in range(160)
    )
    tool_old = (
        '[sutra: partial · 120 bytes elided · id="old0001"]\n'
        + "line of output that the model has already read\n" * 600
    )
    messages = [
        {"role": "assistant", "content": assistant_old},
        {"role": "user", "content": "Fix the bug in /etc/hosts and never drop the command."},
        {"role": "tool", "tool_call_id": "c1", "content": tool_old},
    ]
    for i in range(6):
        messages.append({"role": "assistant", "content": f"step {i}"})
        messages.append({"role": "user", "content": f"continue {i}"})
    tools = [
        {"type": "function", "function": {
            "name": "read_file",
            "description": (
                "Note that this tool reads one file in order to inspect its contents. "
                "It is worth noting that the path must be exact and never guessed. "
                "Please return the parsed structure in a compact form for review."
            ),
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "enum": ["/etc/hosts"]}},
                "required": ["path"],
                "additionalProperties": False,
            },
        }},
    ]
    memory = [
        f"Note that memory entry {i} records rule_{i} in order to preserve behavior."
        for i in range(12)
    ]
    return {
        "model": "m",
        "system": _verbose_block("instruction"),
        "tools": tools,
        "messages": messages,
        "memory": memory,
    }


def _store(tmp_path):
    handle = store_module.Store(store_module.StoreConfig(directory=str(tmp_path / "store")))
    return handle, prompt.host_retainer(store=handle, session_id="s1")


def test_weighted_cost_formula_includes_every_bucket():
    w = hybrid.CostWeights(uncached_input=1.0, cached_input=0.1,
                           cache_write=1.25, output=5.0, restore=2.0, retry=3.0)
    # input 100 = uncached 50 + cached 30 + write 20
    cost = hybrid.weighted_cost(input_tokens=100, output_tokens=10,
                                cached_input_tokens=30, cache_write_tokens=20,
                                restores=2, retries=1, weights=w)
    expected = 50 * 1.0 + 30 * 0.1 + 20 * 1.25 + 10 * 5.0 + 2 * 2.0 + 1 * 3.0
    assert cost == pytest.approx(expected)
    with pytest.raises(ValueError):
        hybrid.weighted_cost(input_tokens=10, cached_input_tokens=8,
                             cache_write_tokens=5)
    with pytest.raises(ValueError):
        hybrid.weighted_cost(input_tokens=-1)
    with pytest.raises(ValueError):
        hybrid.CostWeights(output=-1)


def test_request_tokens_is_deterministic_and_falls_as_request_shrinks():
    request = _request()
    before = hybrid.request_tokens(request)
    smaller = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    assert before == hybrid.request_tokens(request)
    assert hybrid.request_tokens(smaller) < before


def test_combined_preview_header_survives_repreview_and_restores_exact(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    original = "\n".join(
        f"line {index} of output that the model has already read"
        for index in range(200))
    original += "\nThe failure is in src/runtime/config.py at load_config."
    request = {"model": "m", "messages": [
        {"role": "tool", "tool_call_id": "c1", "content": original},
        {"role": "user",
         "content": "inspect src/runtime/config.py at load_config"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    lines = content.splitlines()
    assert lines[0].startswith(prompt.NOTICE_PREFIX)
    assert 'id="' in lines[0] and "sutra_restore" in lines[0]
    assert "src/runtime/config.py" in content, "cited fact stays visible"
    ids = prompt._recovery_ids(content)
    assert len(ids) == 1
    entry_id = sorted(ids)[0]
    lookup = handle.get(entry_id)
    assert lookup.status == "ok"
    assert handle.read_bytes(lookup.entry) == original.encode("utf-8")
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed
    beast_hp = mode_policy.MODE_POLICIES["beast"].hybrid
    from dataclasses import replace
    tighter = replace(beast_hp, preview_head=16, preview_tail=8,
                      extra_tool_preview_head=8, extra_tool_preview_tail=4)
    repreview = hybrid._history_repreview(
        content, tighter, later="inspect src/runtime/config.py at load_config")
    if repreview is not None:
        assert len(repreview.encode()) < len(content.encode())
        assert lines[0] in repreview, "combined marker line is preserved"
        assert prompt._recovery_ids(repreview) == {entry_id}


def test_instruction_preview_combined_header_restores_exact(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    handle, retain = _store(tmp_path)
    system = "\n".join(
        f"Note that you should inspect component_{index} in order to confirm "
        "behavior." for index in range(120))
    system += "\nYou must never drop the command."
    request = {"model": "m", "system": system,
               "messages": [{"role": "user", "content": "do the thing"}]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    preview = decision.request["system"]
    first = preview.splitlines()[0]
    assert first.startswith(prompt.NOTICE_PREFIX)
    assert "instructions;" in first
    assert 'id="' in first and "sutra_restore" in first
    assert "You must never drop the command." in preview
    ids = prompt._recovery_ids(preview)
    assert len(ids) == 1
    entry_id = sorted(ids)[0]
    lookup = handle.get(entry_id)
    assert lookup.status == "ok"
    assert handle.read_bytes(lookup.entry) == system.encode("utf-8")
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed


def test_combined_request_compresses_layers_and_preserves_contracts(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "aggressive")
    handle, retain = _store(tmp_path)
    request = _request()
    original = copy.deepcopy(request)
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    assert request == original, "baseline must not be mutated"
    out = decision.request
    assert out["messages"][1] == original["messages"][1], "user task untouched"
    assert out["tools"][0]["function"]["parameters"] == \
        original["tools"][0]["function"]["parameters"]
    assert out["tools"][0]["function"]["required"] if "required" in out["tools"][0]["function"] else True
    assert out["tools"][0]["function"]["parameters"]["required"] == ["path"]
    assert out["tools"][0]["function"]["parameters"]["properties"]["path"]["enum"] == ["/etc/hosts"]
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert {"instructions", "tool_catalog", "assistant_history"} <= applied
    assert decision.bytes_before > decision.bytes_after
    assert decision.tokens_before > decision.tokens_after
    assert decision.saved_tokens == decision.tokens_before - decision.tokens_after
    assert decision.weighted_before > decision.weighted_after
    # assistant preview is recoverable byte-for-byte
    assistant_text = out["messages"][0]["content"]
    assert 'id="' in assistant_text
    marker_id = assistant_text.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == \
        original["messages"][0]["content"]
    # idempotent second pass
    again = hybrid.optimize_request(out, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed


def test_off_and_legacy_disable_hybrid(monkeypatch, tmp_path):
    off = _cfg(monkeypatch, "off")
    request = _request()
    assert not hybrid.optimize_request(request, cfg=off).changed
    assert mode_policy.MODE_POLICIES["off"].hybrid.enabled is False
    assert mode_policy.legacy_policy(search_mode="balanced").hybrid.enabled is False
    legacy = mode_policy.legacy_policy(search_mode="balanced")
    assert legacy.hybrid.layers == ()


def test_combined_floor_refuses_small_change(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast")
    handle, retain = _store(tmp_path)
    decision = hybrid.optimize_request(_request(), cfg=cfg, retain=retain,
                                       min_saving_percent=99)
    assert not decision.changed
    assert decision.request is None
    assert "floor" in decision.reason


def test_cache_guard_rejects_small_rewrite_on_cached_prefix(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    request = {
        "model": "m",
        "system": _verbose_block("instruction", 25),
        "messages": [
            {"role": "user", "content": "task"},
            *[{"role": "assistant", "content": f"ok {i}"} for i in range(6)],
        ],
    }
    cold = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0)
    warm = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0,
                                   cached_prefix_tokens=10_000_000)
    assert cold.changed
    assert not warm.changed


def _without_hybrid_layers(cfg):
    import dataclasses

    hp = dataclasses.replace(cfg.mode_policy.hybrid, enabled=False)
    profile = dataclasses.replace(cfg.mode_policy, hybrid=hp)

    class Proxy:
        def __getattr__(self, name):
            if name == "mode_policy":
                return profile
            return getattr(cfg, name)

    return Proxy()


def _tool_only_request():
    marker = '[sutra: partial · 10 bytes elided · id="old0001"]\n'
    body = marker + "line of output that the model has already read\n" * 80
    return {
        "model": "m",
        "messages": [
            {"role": "tool", "tool_call_id": "c0", "content": body},
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "carry on"},
        ],
    }


def _penalty_for(cached_prefix_tokens: int) -> float:
    w = hybrid.CostWeights()
    return cached_prefix_tokens * max(0.0, w.cache_write - w.cached_input)


def test_tool_decision_only_rewrite_is_charged_and_refused_when_warm(monkeypatch):
    cfg = _without_hybrid_layers(_cfg(
        monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=2,
        SUTRA_PROMPT_MIN_MESSAGE_BYTES=64,
        SUTRA_PROMPT_MIN_REQUEST_BYTES=0,
        SUTRA_PROMPT_MIN_SAVING_PERCENT=0))
    request = _tool_only_request()
    cold = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0)
    assert cold.changed and cold.cache_penalty == 0.0
    assert not [r for r in cold.layers if r.get("applied")]

    warm = hybrid.optimize_request(
        request, cfg=cfg, min_saving_percent=0,
        cached_prefix_tokens=10_000_000)
    assert not warm.changed
    assert warm.request is None
    assert "weighted cost" in warm.reason
    assert warm.cache_penalty == pytest.approx(
        _penalty_for(10_000_000), rel=1e-5)
    assert warm.weighted_after < warm.weighted_before


@pytest.mark.parametrize("mode", ["aggressive", "beast"])
def test_aggressive_and_beast_tool_path_charges_cache_penalty(
        monkeypatch, mode):
    cfg = _without_hybrid_layers(_cfg(
        monkeypatch, mode, SUTRA_PROMPT_KEEP_LAST=2,
        SUTRA_PROMPT_MIN_MESSAGE_BYTES=64,
        SUTRA_PROMPT_MIN_REQUEST_BYTES=0,
        SUTRA_PROMPT_MIN_SAVING_PERCENT=0))
    request = _tool_only_request()
    cold = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0)
    assert cold.changed
    warm = hybrid.optimize_request(
        request, cfg=cfg, min_saving_percent=0,
        cached_prefix_tokens=10_000_000)
    assert not warm.changed
    assert warm.cache_penalty == pytest.approx(
        _penalty_for(10_000_000), rel=1e-5)


def test_warm_tool_only_saving_larger_than_penalty_is_charged_once(monkeypatch):
    cfg = _without_hybrid_layers(_cfg(
        monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=2,
        SUTRA_PROMPT_MIN_MESSAGE_BYTES=64,
        SUTRA_PROMPT_MIN_REQUEST_BYTES=0,
        SUTRA_PROMPT_MIN_SAVING_PERCENT=0))
    request = _tool_only_request()
    # One token of cached prefix costs 1.15 weighted tokens; the trim saves
    # far more, so the rewrite is accepted with the penalty recorded once.
    decision = hybrid.optimize_request(
        request, cfg=cfg, min_saving_percent=0, cached_prefix_tokens=1)
    assert decision.changed and decision.request is not None
    assert decision.cache_penalty == pytest.approx(_penalty_for(1), rel=1e-6)
    assert decision.net_weighted_saving > 0


def test_multi_layer_combined_saving_charged_once_and_not_blocked_per_layer(
        monkeypatch):
    cfg = _cfg(monkeypatch, "balanced",
               SUTRA_PROMPT_MIN_MESSAGE_BYTES=64,
               SUTRA_PROMPT_MIN_REQUEST_BYTES=0,
               SUTRA_PROMPT_MIN_SAVING_PERCENT=0)
    request = {
        "model": "m",
        "system": _verbose_block("instruction", 40),
        "memory": [_verbose_block("memory", 40)],
        "messages": [{"role": "user", "content": "task"}],
    }
    cold = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0)
    assert cold.changed
    applied_cold = [r for r in cold.layers if r.get("applied")]
    assert {r["layer"] for r in applied_cold} >= {"instructions", "memory"}
    assert cold.cache_penalty == 0.0

    # 500 cached tokens cost 575 weighted tokens to invalidate: more than each
    # layer's 370-token saving, less than their combined 740-token saving.
    penalty = _penalty_for(500)
    layer_savings = [float(r["saved_tokens"]) for r in applied_cold]
    assert max(layer_savings) < penalty < sum(layer_savings)

    warm = hybrid.optimize_request(
        request, cfg=cfg, min_saving_percent=0, cached_prefix_tokens=500)
    assert warm.changed and warm.request is not None
    applied = [r for r in warm.layers if r.get("applied")]
    assert {r["layer"] for r in applied} >= {"instructions", "memory"}
    assert warm.cache_penalty == pytest.approx(penalty, rel=1e-6)
    charged = [r for r in applied if float(r.get("cache_penalty") or 0) > 0]
    assert len(charged) == 1
    assert sum(float(r.get("cache_penalty") or 0) for r in applied) == \
        pytest.approx(penalty, rel=1e-5)
    assert warm.net_weighted_saving > 0


def test_cold_no_cache_decisions_are_unchanged(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    request = _request()
    omitted = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0)
    zero = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0,
                                   cached_prefix_tokens=0)
    assert omitted.changed and zero.changed
    assert omitted.request == zero.request
    assert omitted.layers == zero.layers
    assert zero.cache_penalty == 0.0
    # cache_guard disabled is also a no-penalty path.
    import dataclasses

    hp = dataclasses.replace(cfg.mode_policy.hybrid, cache_guard=False)
    profile = dataclasses.replace(cfg.mode_policy, hybrid=hp)

    class Proxy:
        def __getattr__(self, name):
            if name == "mode_policy":
                return profile
            return getattr(cfg, name)

    guarded_off = hybrid.optimize_request(
        request, cfg=Proxy(), min_saving_percent=0,
        cached_prefix_tokens=1_000_000)
    assert guarded_off.changed
    assert guarded_off.request == zero.request
    assert guarded_off.cache_penalty == 0.0


def test_policy_layer_requires_explicit_output_benefit(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    base = {"model": "m", "system": "You are a coding agent.",
            "messages": [{"role": "user", "content": "do the thing"}]}
    skipped = hybrid.optimize_request(base, cfg=cfg, min_saving_percent=0)
    assert not skipped.changed
    applied = hybrid.optimize_request(
        base, cfg=cfg, min_saving_percent=0, inject_policy=True,
        expected_output_tokens=10_000, output_saving_fraction=0.2,
        expected_output_confidence=0.5)
    assert applied.changed
    text = json.dumps(applied.request)
    assert "SUTRA cost policy" in text
    again = hybrid.optimize_request(
        applied.request, cfg=cfg, min_saving_percent=0, inject_policy=True,
        expected_output_tokens=10_000, output_saving_fraction=0.2,
        expected_output_confidence=0.5)
    assert not again.changed


def test_cited_assistant_history_is_compacted_with_cited_line_visible(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast")
    handle, retain = _store(tmp_path)
    filler_before = "\n".join(
        f"Note that step {i} of the diagnosis was completed in order to "
        f"confirm the state of component_{i}." for i in range(80))
    cited_line = "The decisive failure is in src/core/engine.py at run_pipeline."
    filler_after = "\n".join(
        f"Note that step {i} of the diagnosis was completed in order to "
        f"confirm the state of component_{i}." for i in range(80, 160))
    old = filler_before + "\n" + cited_line + "\n" + filler_after
    messages = [
        {"role": "assistant", "content": old},
        {"role": "user", "content": "use src/core/engine.py again"},
    ] + [{"role": "assistant", "content": f"ok {i}"} for i in range(6)]
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert len(content.encode("utf-8")) < len(old.encode("utf-8"))
    assert cited_line in content, "cited line stays visible"
    assert prompt.NOTICE_PREFIX in content and 'id="' in content
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == old
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed


def test_code_fence_in_old_assistant_message_is_not_split(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast")
    handle, retain = _store(tmp_path)
    old = "Note that the following code is exact in order to reproduce it.\n```\n" + \
        "value = 1\n" * 300 + "```\nPlease keep this structure."
    messages = [{"role": "assistant", "content": old}]
    messages += [{"role": "assistant", "content": f"ok {i}"} for i in range(6)]
    messages.append({"role": "user", "content": "continue"})
    decision = hybrid.optimize_request({"model": "m", "messages": messages},
                                       cfg=cfg, retain=retain, min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    # An oversized fence is omitted whole (prose-only fallback), never sliced.
    assert content.count("```") == 0
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == old


def test_complete_small_fence_fits_preview_intact(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=0)
    handle, retain = _store(tmp_path)
    before = "\n".join(
        f"Note that this older assistant analysis reviews step {i} in order "
        f"to confirm behavior." for i in range(30))
    fence = "```python\nresult = compute(41)\nprint(result)\n```"
    after = "\n".join(
        f"Note that this older assistant analysis reviews step {i} in order "
        f"to confirm behavior." for i in range(30, 60))
    old = before + "\n" + fence + "\n" + after
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": old},
        {"role": "user", "content": "continue"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert fence in content
    assert len(content.encode("utf-8")) < len(old.encode("utf-8"))
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == old


def test_fail_open_on_bad_input_and_layer_error(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    assert not hybrid.optimize_request("not a request", cfg=cfg).changed
    monkeypatch.setattr(hybrid.prose, "compact_instructions", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    request = {"model": "m", "system": _verbose_block("instruction", 30),
               "messages": [{"role": "user", "content": "task"}]}
    decision = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=0)
    assert not decision.changed


def test_prompt_decision_reports_tokens_and_weighted():
    d = prompt.Decision(request={"messages": []}, bytes_before=10, bytes_after=4,
                        tokens_before=10, tokens_after=4,
                        weighted_before=10.0, weighted_after=4.0)
    assert d.saved_tokens == 6
    assert d.saved_weighted == 6.0


def _cfg_default_floor(monkeypatch, mode="balanced"):
    monkeypatch.setenv("SUTRA_MODE", mode)
    monkeypatch.setenv("SUTRA_ENABLED", "1")
    monkeypatch.setenv("SUTRA_PROMPT", "1")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.delenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", raising=False)
    return config.resolve()


def test_max_rounds_bounds_greedy_applications(monkeypatch):
    import dataclasses
    cfg = _cfg(monkeypatch, "balanced")
    for mode in ("balanced", "aggressive", "beast"):
        profile = mode_policy.MODE_POLICIES[mode]
        assert profile.hybrid.max_rounds >= len(profile.hybrid.layers)
    hp = dataclasses.replace(cfg.mode_policy.hybrid, max_rounds=1)
    profile = dataclasses.replace(cfg.mode_policy, hybrid=hp)

    class Proxy:
        def __getattr__(self, name):
            if name == "mode_policy":
                return profile
            return getattr(cfg, name)

    request = {
        "model": "m",
        "system": _verbose_block("instruction", 40),
        "memory": [_verbose_block("memory", 40)],
        "messages": [{"role": "user", "content": "task"}],
    }
    decision = hybrid.optimize_request(request, cfg=Proxy(),
                                       min_saving_percent=0)
    assert decision.changed
    assert len([r for r in decision.layers if r.get("applied")]) == 1


@pytest.mark.parametrize("mode", ["balanced", "aggressive", "beast"])
def test_hybrid_is_idempotent_in_every_active_mode(tmp_path, monkeypatch, mode):
    cfg = _cfg(monkeypatch, mode)
    handle, retain = _store(tmp_path)
    request = _request()
    first = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert first.changed and first.request is not None
    second = hybrid.optimize_request(first.request, cfg=cfg, retain=retain,
                                     min_saving_percent=0)
    assert not second.changed, second.reason


def test_policy_never_replaces_unmodeled_system_content(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    custom = {"type": "text", "text": "CUSTOM"}
    request = {
        "model": "m",
        "messages": [
            {"role": "system", "content": copy.deepcopy(custom)},
            {"role": "user", "content": "do the thing"},
        ],
    }
    decision = hybrid.optimize_request(
        request, cfg=cfg, min_saving_percent=0, inject_policy=True,
        expected_output_tokens=10_000, output_saving_fraction=0.2)
    assert decision.changed and decision.request is not None
    contents = [item.get("content") for item in decision.request["messages"]
                if isinstance(item, dict) and item.get("role") == "system"]
    assert custom in contents, "the original unmodeled content must stay intact"
    assert any("SUTRA cost policy" in json.dumps(item)
               for item in decision.request["messages"])
    assert request["messages"][0]["content"] == custom


def test_assistant_history_respects_protocol_message_groups(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "aggressive", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    old = _verbose_block("oldhistory", 40)
    recent_one = _verbose_block("recentone", 40).replace(
        "guessing.", "reviewing.")
    recent_two = _verbose_block("recenttwo", 40).replace(
        "guessing.", "reviewing.")
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": old},
        {"role": "assistant", "content": recent_one},
        {"role": "assistant", "content": recent_two},
    ]}
    decision = hybrid.optimize_request(
        request, cfg=cfg, retain=retain, min_saving_percent=0,
        _message_groups=[0, 2, 2], _message_count=3)
    assert decision.changed and decision.request is not None
    out = decision.request["messages"]
    assert out[0]["content"] != old, "old eligible protocol message compacts"
    assert out[1]["content"] == recent_one
    assert out[2]["content"] == recent_two


def test_policy_inject_without_output_inputs_does_not_apply(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    base = {"model": "m", "system": "You are a coding agent.",
            "messages": [{"role": "user", "content": "do the thing"}]}
    decision = hybrid.optimize_request(
        base, cfg=cfg, min_saving_percent=0, inject_policy=True)
    assert not decision.changed
    assert "SUTRA cost policy" not in json.dumps(base)


def test_policy_with_insufficient_output_benefit_refuses(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    base = {"model": "m", "system": "You are a coding agent.",
            "messages": [{"role": "user", "content": "do the thing"}]}
    decision = hybrid.optimize_request(
        base, cfg=cfg, min_saving_percent=0, inject_policy=True,
        expected_output_tokens=10, output_saving_fraction=0.01,
        expected_output_confidence=1.0)
    assert not decision.changed


def test_policy_with_sufficient_output_benefit_records_it(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    base = {"model": "m", "system": "You are a coding agent.",
            "messages": [{"role": "user", "content": "do the thing"}]}
    decision = hybrid.optimize_request(
        base, cfg=cfg, min_saving_percent=0, inject_policy=True,
        expected_output_tokens=10_000, output_saving_fraction=0.2,
        expected_output_confidence=0.5)
    assert decision.changed
    assert decision.output_benefit > 0
    applied = [r for r in decision.layers if r.get("applied")]
    assert applied and applied[0]["output_benefit"] > 0
    assert decision.net_weighted_saving > 0
    # Weighted input cost may rise while net savings stay positive; the
    # report must not clamp a negative input-only delta to zero.
    if decision.weighted_after > decision.weighted_before:
        assert decision.saved_weighted < 0


def test_policy_only_skips_default_balanced_floor_with_net_benefit(monkeypatch):
    cfg = _cfg_default_floor(monkeypatch, "balanced")
    assert cfg.prompt_min_saving_percent == 25
    base = {"model": "m", "system": "You are a coding agent.",
            "messages": [{"role": "user", "content": "do the thing"}]}
    decision = hybrid.optimize_request(
        base, cfg=cfg, inject_policy=True, expected_output_tokens=10_000,
        output_saving_fraction=0.2, expected_output_confidence=1.0)
    assert decision.changed
    assert decision.output_benefit > 0


def test_memory_only_compaction_uses_consistent_request_bytes(monkeypatch):
    cfg = _cfg_default_floor(monkeypatch, "balanced")
    memory_text = _verbose_block("memory", 60)
    request = {"model": "m", "memory": [memory_text]}
    decision = hybrid.optimize_request(request, cfg=cfg)
    assert decision.changed and decision.request is not None
    assert decision.bytes_before == len(memory_text.encode("utf-8"))
    assert decision.bytes_after == len(
        decision.request["memory"][0].encode("utf-8"))
    refused = hybrid.optimize_request(request, cfg=cfg, min_saving_percent=50)
    assert not refused.changed and "floor" in refused.reason


def test_assistant_history_retains_only_after_selection(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast")
    handle, real_retain = _store(tmp_path)
    calls = []

    def retain(text):
        calls.append(text)
        return real_retain(text)

    fenced = "```\n" + "value = 1\n" * 100 + "```"
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": fenced},
        *[{"role": "assistant", "content": f"ok {i}"} for i in range(6)],
        {"role": "user", "content": "continue"},
    ]}
    accepted_fenced = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                               min_saving_percent=0)
    assert accepted_fenced.changed and accepted_fenced.request is not None
    assert len(calls) == 1
    content = accepted_fenced.request["messages"][0]["content"]
    assert content.count("```") == 0, "oversized fence omitted whole"
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == fenced

    calls.clear()
    old = _verbose_block("history", 160)
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": old},
        *[{"role": "assistant", "content": f"ok {i}"} for i in range(6)],
        {"role": "user", "content": "continue"},
    ]}
    refused = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=100)
    assert not refused.changed
    assert calls == [], "a floor refusal must not create a retain entry"
    accepted = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert accepted.changed
    assert len(calls) == 1
    content = accepted.request["messages"][0]["content"]
    assert 'id="su_' in content
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == old


def test_restores_and_retries_are_reported(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    request = {"model": "m", "system": _verbose_block("instruction", 40),
               "messages": [{"role": "user", "content": "task"}]}
    decision = hybrid.optimize_request(
        request, cfg=cfg, min_saving_percent=0, restores=2, retries=1)
    assert decision.changed
    assert decision.restores == 2 and decision.retries == 1
    assert decision.tokenizer == cfg.tokenizer
    assert decision.weights == hybrid.CostWeights.from_env().as_dict()
    assert len(decision.baseline_sha256) == 64


def _strip_descriptions(value):
    if isinstance(value, dict):
        return {key: ("<description>" if key == "description" and isinstance(item, str)
                      else _strip_descriptions(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [_strip_descriptions(item) for item in value]
    return value


def test_history_preview_is_skipped_when_marker_or_preview_cannot_shrink():
    marker = hybrid._reserved_marker(0)
    tiny = "short"
    assert hybrid._history_preview(tiny, mode_policy.MODE_POLICIES["beast"].hybrid,
                                   marker) is None
    exactly_marker = "x" * (len(marker) - 1)
    assert hybrid._history_preview(
        exactly_marker, mode_policy.MODE_POLICIES["beast"].hybrid, marker) is None
    bigger = ("Note that this older assistant reply carries enough unique prose "
              "in order to confirm behavior at this point in time.\n") * 4
    bigger = bigger.strip()
    assert len(bigger.encode()) > len(marker.encode())
    preview = hybrid._history_preview(
        bigger, mode_policy.MODE_POLICIES["beast"].hybrid, marker)
    assert preview is not None
    assert len(preview.encode()) < len(bigger.encode())
    assert 'id="' in preview
    assert "[sutra:" in preview


def test_short_older_assistant_message_is_previewed_and_exact(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=0)
    handle, retain = _store(tmp_path)
    short = ("Note that the earlier assistant summary explains the current state "
             "in order to keep the reader oriented at this point in time. " * 3).strip()
    assert len(short.encode()) > len(hybrid._reserved_marker(0).encode())
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": short},
        {"role": "user", "content": "continue from here"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert 'id="' in content and len(content.encode()) < len(short.encode())
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == short


def test_history_preview_keeps_salient_failure_line(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "aggressive", SUTRA_PROMPT_KEEP_LAST=0)
    handle, retain = _store(tmp_path)
    before = "\n".join(
        f"Note that this older assistant analysis reviews step {i} in order "
        f"to confirm behavior." for i in range(20))
    after = "\n".join(
        f"Note that this older assistant analysis reviews step {i} in order "
        f"to confirm behavior." for i in range(20, 40))
    old = (before
           + "\nERROR: unique_failure_detail shows the failing check\n"
           + after)
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": old},
        {"role": "user", "content": "continue from here"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert "ERROR: unique_failure_detail shows the failing check" in content
    assert 'id="' in content
    marker_id = content.split('id="', 1)[1].split('"', 1)[0]
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == old


def test_prose_saving_is_kept_when_preview_would_not_be_smaller(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=0)
    _handle, retain = _store(tmp_path)
    line = ("Note that in order to confirm behavior at this point in time, "
            "simply put we verify the result.")
    prose_only = (line + "\n" + line).strip()
    request = {"model": "m", "messages": [
        {"role": "assistant", "content": prose_only},
        {"role": "user", "content": "continue"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert len(content.encode()) < len(prose_only.encode())
    assert "[sutra:" not in content, "a larger preview must not replace prose saving"


def test_tool_catalog_compacts_nested_descriptions_and_preserves_structure(
        monkeypatch):
    cfg = _cfg(monkeypatch, "aggressive")
    verbose = ("Note that this %s description explains the field in order to "
               "confirm behavior at this point in time without guessing.")
    schema = {
        "type": "object",
        "title": verbose % "schema",
        "properties": {
            "path": {
                "type": "string",
                "title": "PathTitle",
                "description": verbose % "path",
                "enum": ["/etc/hosts"],
            },
            "limit": {
                "type": "integer",
                "default": 200,
                "description": verbose % "limit",
            },
            "options": {
                "type": "object",
                "properties": {
                    "follow": {
                        "type": "boolean",
                        "default": False,
                        "description": verbose % "follow",
                    },
                },
                "required": ["follow"],
                "description": verbose % "options",
            },
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": verbose % "pattern",
                        },
                    },
                },
            },
        },
        "required": ["path", "limit"],
        "additionalProperties": False,
    }
    flat_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": verbose % "query",
            },
        },
        "required": ["query"],
    }
    request = {
        "model": "m",
        "tools": [
            {"type": "function", "function": {
                "name": "read_file",
                "description": verbose % "tool",
                "parameters": copy.deepcopy(schema),
            }},
            {"name": "search", "description": verbose % "search",
             "input_schema": copy.deepcopy(flat_schema)},
        ],
        "messages": [{"role": "user", "content": "task"}],
    }
    decision = hybrid.optimize_request(request, cfg=cfg,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert "tool_catalog" in applied
    out = decision.request
    assert _strip_descriptions(out["tools"][0]["function"]["parameters"]) == \
        _strip_descriptions(schema)
    assert _strip_descriptions(out["tools"][1]["input_schema"]) == \
        _strip_descriptions(flat_schema)
    assert out["tools"][0]["function"]["parameters"]["title"] == \
        schema["title"], "title is not compacted"
    assert out["tools"][0]["function"]["parameters"]["properties"]["path"]["enum"] == \
        ["/etc/hosts"]
    assert out["tools"][0]["function"]["parameters"]["properties"]["limit"]["default"] == 200
    assert out["tools"][0]["function"]["parameters"]["required"] == ["path", "limit"]
    assert out["tools"][1]["input_schema"]["properties"]["query"]["description"] != \
        flat_schema["properties"]["query"]["description"]
    assert list(out["tools"][0]["function"]["parameters"]["properties"]) == \
        list(schema["properties"])
    again = hybrid.optimize_request(out, cfg=cfg, min_saving_percent=0)
    assert not again.changed


def test_tool_history_trims_results_beyond_request_cap_and_restores(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=2)
    handle, retain = _store(tmp_path)
    messages = []
    originals = {}
    for index in range(12):
        body = (f"tool result {index}\n"
                + "line of output that the model has already read\n" * 80)
        originals[index] = body
        messages.append({"role": "user", "content": f"asked {index}"})
        messages.append({"role": "tool", "tool_call_id": f"c{index}",
                         "content": body})
    messages.append({"role": "user", "content": "current task"})
    messages.append({"role": "assistant", "content": "working on it"})
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert "tool_history" in applied
    out = decision.request["messages"]
    assert out[-2]["content"] == "current task"
    assert out[-1]["content"] == "working on it"
    for index in range(12):
        item = out[1 + index * 2]
        assert item["role"] == "tool"
        assert item["tool_call_id"] == f"c{index}"
        assert prompt.NOTICE_PREFIX in item["content"]
        marker_ids = prompt._recovery_ids(item["content"])
        assert marker_ids, item["content"][:200]
        marker_id = next(iter(marker_ids))
        entry = handle.get(marker_id)
        assert entry.status == "ok"
        assert handle.read_bytes(entry.entry).decode("utf-8") == originals[index]
        assert out[index * 2]["content"] == f"asked {index}"
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed


def test_tool_history_is_disabled_without_a_retainer(monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=2)
    messages = []
    for index in range(12):
        body = (f"tool result {index}\n"
                + "line of output that the model has already read\n" * 80)
        messages.append({"role": "user", "content": f"asked {index}"})
        messages.append({"role": "tool", "tool_call_id": f"c{index}",
                         "content": body})
    messages.append({"role": "user", "content": "current task"})
    messages.append({"role": "assistant", "content": "working on it"})
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=None,
                                       min_saving_percent=0)
    assert not decision.changed


def test_tool_history_respects_protocol_message_groups(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=1)
    _handle, retain = _store(tmp_path)
    body = "line of output that the model has already read\n" * 80
    messages = [
        {"role": "tool", "tool_call_id": "c0", "content": "old " + body},
        {"role": "tool", "tool_call_id": "c1", "content": "recent " + body},
        {"role": "tool", "tool_call_id": "c2", "content": "newest " + body},
    ]
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(
        request, cfg=cfg, retain=retain, min_saving_percent=0,
        _message_groups=[0, 2, 2], _message_count=3)
    assert decision.changed and decision.request is not None
    out = decision.request["messages"]
    assert out[0]["content"] != messages[0]["content"]
    assert out[1]["content"] == messages[1]["content"]
    assert out[2]["content"] == messages[2]["content"]


def test_history_preview_keeps_cited_marker_lines_and_complete_fences():
    hp = mode_policy.MODE_POLICIES["beast"].hybrid
    marker = hybrid._reserved_marker(0)
    before = "\n".join(
        f"Note that step {i} of the diagnosis was completed in order to "
        f"confirm the state of component_{i}." for i in range(80))
    after = "\n".join(
        f"Note that step {i} of the diagnosis was completed in order to "
        f"confirm the state of component_{i}." for i in range(80, 160))
    fence = "```python\nresult = compute(41)\n```"
    cited_line = "The failure is in src/core/engine.py at run_pipeline."
    old_marker_line = '[sutra: partial · 10 bytes elided · id="old0001"]'
    text = "\n".join([before, old_marker_line, cited_line, fence, after])
    later = "use src/core/engine.py and old0001 again"
    preview = hybrid._history_preview(text, hp, marker, later=later)
    assert preview is not None
    assert len(preview.encode("utf-8")) < len(text.encode("utf-8"))
    assert prompt.NOTICE_PREFIX in preview
    assert 'id="' in preview and _combined_marker(marker) in preview
    assert cited_line in preview
    assert old_marker_line in preview
    assert fence in preview
    assert hybrid._history_preview(
        prompt.NOTICE_PREFIX + " already previewed\n" + before, hp, marker,
        later=later) is None
    assert hybrid._history_preview(
        "[sutra: elided for this request · original retained]\n" + before,
        hp, marker, later=later) is None
    assert hybrid._history_preview(
        before, hp, marker.replace('id="', 'id='), later=later) is None


def test_tool_history_compacts_cited_old_result_and_restores(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    filler = "\n".join(
        f"line {i} of output that the model has already read" for i in range(120))
    cited = "runtime setting lives in src/runtime/config.py at load_config"
    original = ('[sutra: partial · 120 bytes elided · id="old0001"]\n'
                + filler + "\n" + cited + "\n" + filler)
    messages = [
        {"role": "tool", "tool_call_id": "c1", "content": original},
        {"role": "user", "content":
         "Please use old0001 and inspect src/runtime/config.py now."},
    ]
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert "tool_history" in applied
    out = decision.request["messages"]
    content = out[0]["content"]
    assert len(content.encode("utf-8")) < len(original.encode("utf-8"))
    assert cited in content, "cited line stays visible"
    assert 'id="old0001"' in content, "existing marker line stays visible"
    assert prompt.NOTICE_PREFIX in content
    assert out[0]["role"] == "tool" and out[0]["tool_call_id"] == "c1"
    assert out[1] == messages[1], "newest user message untouched"
    marker_id = content.split('id="su_', 1)[1].split('"', 1)[0]
    entry = handle.get("su_" + marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == original
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed


def test_tool_history_preserves_anthro_and_responses_containers(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=1)
    _handle, retain = _store(tmp_path)
    body = "\n".join(f"output line {i} that was already read" for i in range(120))
    cited = "Result points at src/adapters/parser.py inside parse_frame"
    original = body + "\n" + cited + "\n" + body
    block = {"type": "tool_result", "tool_use_id": "tu1",
             "cache_control": {"type": "ephemeral"},
             "content": [{"type": "text", "text": original}]}
    request = {"model": "m", "messages": [
        {"role": "user", "content": [block]},
        {"role": "user", "content":
         "use src/adapters/parser.py and parse_frame again"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    out_block = decision.request["messages"][0]["content"][0]
    assert out_block["type"] == "tool_result"
    assert out_block["tool_use_id"] == "tu1"
    assert out_block["cache_control"] == {"type": "ephemeral"}
    assert isinstance(out_block["content"], list)
    text = out_block["content"][0]["text"]
    assert cited in text and prompt.NOTICE_PREFIX in text
    assert decision.request["messages"][1] == request["messages"][1]

    input_body = ("response output\n" + body + "\n"
                  "Use src/adapters/stream.py and open_stream")
    responses_request = {"model": "m", "input": [
        {"type": "function_call_output", "call_id": "call_1",
         "id": "fc_1", "output": input_body},
        {"type": "message", "role": "user",
         "content": [{"type": "input_text",
                      "text": "inspect src/adapters/stream.py open_stream"}]},
    ]}
    decision2 = hybrid.optimize_request(
        responses_request, cfg=cfg, retain=retain, min_saving_percent=0)
    assert decision2.changed and decision2.request is not None
    out_item = decision2.request["input"][0]
    assert out_item["type"] == "function_call_output"
    assert out_item["call_id"] == "call_1" and out_item["id"] == "fc_1"
    assert "src/adapters/stream.py" in out_item["output"]
    assert prompt.NOTICE_PREFIX in out_item["output"]


def _catalog_request():
    long_top = ("This tool reads one file for review. " * 12).strip()
    long_nested = ("This parameter names the file path to read. " * 6).strip()
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "title": "ReadArgs",
        "properties": {
            "path": {
                "$schema": "https://example.invalid/nested",
                "type": "string",
                "title": "PathTitle",
                "enum": ["/etc/hosts"],
                "description": long_nested,
            },
            "limit": {
                "type": "integer",
                "default": 200,
                "description": long_nested,
            },
            "options": {
                "type": "object",
                "properties": {
                    "follow": {
                        "type": "boolean",
                        "default": False,
                        "$schema_extra": "kept",
                        "description": long_nested,
                    },
                },
                "required": ["follow"],
                "description": long_nested,
            },
        },
        "required": ["path", "limit"],
        "additionalProperties": False,
    }
    flat_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": long_nested},
        },
        "required": ["query"],
    }
    request = {
        "model": "m",
        "tools": [
            {"type": "function", "function": {
                "name": "read_file",
                "description": long_top,
                "parameters": copy.deepcopy(schema),
            }},
            {"name": "search", "description": long_top,
             "input_schema": copy.deepcopy(flat_schema)},
        ],
        "messages": [{"role": "user", "content": "task"}],
    }
    return request, schema, flat_schema, long_nested


def test_tool_catalog_strips_only_schema_annotation_and_caps_descriptions(
        monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    request, schema, _flat_schema, long_nested = _catalog_request()
    decision = hybrid.optimize_request(request, cfg=cfg,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    out_tools = decision.request["tools"]
    out_schema = out_tools[0]["function"]["parameters"]
    out_flat = out_tools[1]["input_schema"]
    assert "$schema" not in out_schema and "$schema" not in out_flat
    assert out_schema["properties"]["path"].get("$schema") is None
    assert out_schema["properties"]["options"]["properties"]["follow"][
        "$schema_extra"] == "kept"
    assert "$schema_extra" not in out_schema
    assert list(out_schema) == [key for key in schema if key != "$schema"]
    assert out_schema["properties"]["path"]["enum"] == ["/etc/hosts"]
    assert out_schema["properties"]["limit"]["default"] == 200
    assert out_schema["required"] == ["path", "limit"]
    assert out_schema["properties"]["options"]["required"] == ["follow"]
    assert out_schema["title"] == "ReadArgs"
    hp = cfg.mode_policy.hybrid
    assert len(out_tools[0]["function"]["description"].encode("utf-8")) <= \
        hp.top_description_cap
    assert len(out_tools[1]["description"].encode("utf-8")) <= \
        hp.top_description_cap
    path_desc = out_schema["properties"]["path"]["description"]
    assert len(path_desc.encode("utf-8")) <= hp.nested_description_cap
    assert len(out_flat["properties"]["query"]["description"].encode("utf-8")) \
        <= hp.nested_description_cap
    assert path_desc != long_nested
    again = hybrid.optimize_request(decision.request, cfg=cfg,
                                    min_saving_percent=0)
    assert not again.changed
    record = next(item for item in decision.layers
                  if item.get("layer") == "tool_catalog")
    assert record["saved_bytes"] > 0


def test_schema_annotation_removal_saves_bytes_without_changing_contract(
        monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    base = {
        "model": "m",
        "tools": [{"type": "function", "function": {
            "name": "ping",
            "description": "Check the service.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "enum": ["local"]},
                },
                "required": ["target"],
                "additionalProperties": False,
            },
        }}],
        "messages": [{"role": "user", "content": "task"}],
    }
    annotated = copy.deepcopy(base)
    params = annotated["tools"][0]["function"]["parameters"]
    params["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    params["$id"] = "https://example.invalid/read-args.schema.json"
    params["properties"]["target"]["$schema"] = \
        "https://json-schema.org/draft/2020-12/schema"
    plain = hybrid.optimize_request(base, cfg=cfg, min_saving_percent=0)
    changed = hybrid.optimize_request(annotated, cfg=cfg, min_saving_percent=0)
    assert not plain.changed
    assert changed.changed and changed.request is not None
    out_params = changed.request["tools"][0]["function"]["parameters"]
    assert "$schema" not in out_params
    assert "$schema" not in out_params["properties"]["target"]
    assert out_params["$id"] == "https://example.invalid/read-args.schema.json"
    assert out_params["properties"]["target"] == {"type": "string",
                                                   "enum": ["local"]}
    assert out_params["required"] == ["target"]
    assert out_params["additionalProperties"] is False
    record = next(item for item in changed.layers
                  if item.get("layer") == "tool_catalog")
    assert record["applied"] and record["saved_bytes"] >= 100


def test_pending_retains_are_unique_across_both_history_layers(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    assistant_one = (
        _verbose_block("assistanthistory", 80)
        + "\nThe key file is src/engine.py.\n"
        + _verbose_block("assistanttail", 80))
    assistant_two = _verbose_block("secondassistant", 80)
    filler = "\n".join(
        f"line {i} of output that the model has already read" for i in range(100))
    tool_one = ('[sutra: partial · 10 bytes elided · id="old0001"]\n'
                + filler + "\nConfig lives in src/runtime/config.py.\n" + filler)
    tool_two = ('[sutra: partial · 10 bytes elided · id="old0002"]\n'
                + filler + "\nLimits live in src/runtime/limits.py.\n" + filler)
    messages = [
        {"role": "assistant", "content": assistant_one},
        {"role": "tool", "tool_call_id": "c1", "content": tool_one},
        {"role": "assistant", "content": assistant_two},
        {"role": "tool", "tool_call_id": "c2", "content": tool_two},
        {"role": "user", "content":
         "Use engine.py, config.py, limits.py, old0001 and old0002 next."},
    ]
    originals = {index: item["content"] for index, item in enumerate(messages)}
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert {"assistant_history", "tool_history"} <= applied
    out = decision.request["messages"]
    assert out[4] == messages[4]
    new_ids: list[str] = []
    for index in (0, 1, 2, 3):
        content = out[index]["content"]
        assert content != originals[index]
        marker_ids = sorted(
            marker_id
            for marker in prompt._markers(content)
            for marker_id in prompt._recovery_ids(marker)
            if marker_id.startswith("su_"))
        assert len(marker_ids) == 1, content[:200]
        marker_id = marker_ids[0]
        new_ids.append(marker_id)
        entry = handle.get(marker_id)
        assert entry.status == "ok"
        assert handle.read_bytes(entry.entry).decode("utf-8") == originals[index]
    assert len(set(new_ids)) == len(new_ids)


def test_tool_history_protocol_group_boundary_is_a_prefix(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "beast", SUTRA_PROMPT_KEEP_LAST=1)
    _handle, retain = _store(tmp_path)
    filler = "\n".join(f"old line {i} that was already read" for i in range(100))
    first = ('[sutra: partial · 10 bytes elided · id="old0001"]\n'
             + filler + "\nkeep src/grouped.py visible")
    second = "later result\n" + filler
    third = "newest result\n" + filler
    messages = [
        {"role": "tool", "tool_call_id": "c0", "content": first},
        {"role": "user", "content": "use old0001 and src/grouped.py"},
        {"role": "tool", "tool_call_id": "c2", "content": second},
        {"role": "tool", "tool_call_id": "c3", "content": third},
    ]
    request = {"model": "m", "messages": messages}
    decision = hybrid.optimize_request(
        request, cfg=cfg, retain=retain, min_saving_percent=0,
        _message_groups=[0, 2, 0, 2], _message_count=3)
    assert decision.changed and decision.request is not None
    out = decision.request["messages"]
    assert out[0]["content"] != first
    assert "src/grouped.py" in out[0]["content"]
    assert out[1] == messages[1]
    assert out[2] == messages[2], "items after the first kept group stay intact"
    assert out[3] == messages[3]


def test_tool_history_respects_cache_guard(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=2,
               SUTRA_PROMPT_MIN_MESSAGE_BYTES=8192)
    _handle, retain = _store(tmp_path)
    messages = []
    for index in range(12):
        body = (f"tool result {index}\n"
                + "line of output that the model has already read\n" * 80)
        messages.append({"role": "user", "content": f"asked {index}"})
        messages.append({"role": "tool", "tool_call_id": f"c{index}",
                         "content": body})
    messages.append({"role": "user", "content": "current task"})
    messages.append({"role": "assistant", "content": "working on it"})
    request = {"model": "m", "messages": messages}
    cold = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                   min_saving_percent=0)
    warm = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                   min_saving_percent=0,
                                   cached_prefix_tokens=10_000_000)
    assert cold.changed
    assert not warm.changed


# --- citation windows, fences, mode caps and re-preview ---------------


def test_history_preview_single_line_cited_uses_bounded_window():
    hp = mode_policy.MODE_POLICIES["beast"].hybrid
    marker = hybrid._reserved_marker(0)
    token = "src/runtime/config.py"
    line = "output " + "x" * 400 + " " + token + " " + "y" * 600
    preview = hybrid._history_preview(line, hp, marker,
                                      later=f"inspect {token} now")
    assert preview is not None
    assert len(preview.encode("utf-8")) < len(line.encode("utf-8"))
    assert token in preview, "the cited token must stay visible"
    assert prompt.NOTICE_PREFIX in preview and _combined_marker(marker) in preview
    assert prompt.CUT_MARK in preview
    assert len(preview.splitlines()) == 2


def test_history_preview_medium_and_large_cited_fences_are_valid():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    marker = hybrid._reserved_marker(0)
    filler = _verbose_block("mediumfill", 60)
    medium_token = "src/medium/module.py"
    medium_fence = "```python\n" + "\n".join(
        (f"path = '{medium_token}'" if index == 20 else f"row_{index} = {index}")
        for index in range(40)) + "\n```"
    medium_text = filler + "\n" + medium_fence + "\n" + filler
    medium_preview = hybrid._history_preview(
        medium_text, hp, marker, later=f"inspect {medium_token} now")
    assert medium_preview is not None
    assert medium_fence in medium_preview
    assert medium_token in medium_preview
    assert len(medium_preview.encode("utf-8")) < len(medium_text.encode("utf-8"))

    large_token = "src/large/module.py"
    large_fence = "```python\n" + "\n".join(
        (f"path = '{large_token}'" if index == 100 else f"row_{index} = {index}")
        for index in range(200)) + "\n```"
    large_text = filler + "\n" + large_fence + "\n" + filler
    large_preview = hybrid._history_preview(
        large_text, hp, marker, later=f"inspect {large_token} now")
    assert large_preview is not None
    assert len(large_preview.encode("utf-8")) < len(large_text.encode("utf-8"))
    assert large_token in large_preview
    assert large_preview.count("```") >= 2
    assert large_preview.count("```") % 2 == 0
    fences = hybrid._preview_fences(large_preview.splitlines())
    assert fences and all(closed for _start, _end, closed in fences)
    assert large_fence not in large_preview
    assert "line(s) omitted" in large_preview


def test_history_preview_unclosed_cited_fence_refuses_safely():
    hp = mode_policy.MODE_POLICIES["beast"].hybrid
    marker = hybrid._reserved_marker(0)
    token = "src/unclosed/module.py"
    text = f"intro\n```python\npath = '{token}'\nno closing fence"
    assert hybrid._history_preview(text, hp, marker,
                                   later=f"inspect {token}") is None


def test_preview_marker_and_salient_additions_respect_remaining_budget():
    lines = [
        "ERROR: " + "x" * 300,
        '[sutra: partial · 10 bytes elided · id="old0001"]',
    ]
    fences, fence_of, sizes, closed = hybrid._preview_fence_map(lines)
    selected: set[int] = set()
    salient_extra = hybrid._preview_add_markers_salient(
        selected, lines, fences, fence_of, sizes, closed, 512,
        [1], {}, max_body=250)
    used = hybrid._preview_body_used(lines, selected, {}, fences, fence_of)
    assert used <= 250
    assert 1 in selected and 0 not in selected
    assert salient_extra == []


def test_history_preview_mode_cited_line_caps_and_overflow_are_bounded():
    marker = hybrid._reserved_marker(0)
    for mode, cap in (("balanced", 24), ("beast", 32)):
        hp = mode_policy.MODE_POLICIES[mode].hybrid
        sixteen = [
            f"line {index} cites src/file_{index:02d}.py now"
            for index in range(min(16, cap))
        ]
        later = " ".join(f"src/file_{index:02d}.py"
                         for index in range(min(16, cap)))
        text = "\n".join(["H" * 400, *sixteen, "T" * 400])
        preview = hybrid._history_preview(text, hp, marker, later=later)
        assert preview is not None
        assert len(preview.encode("utf-8")) < len(text.encode("utf-8"))
        present = [index for index in range(len(sixteen))
                   if f"src/file_{index:02d}.py" in preview]
        assert present == list(range(len(sixteen))), ">12 cited lines preserved"
        assert hybrid._history_preview(text, hp, marker, later=later) == preview

    forty = [
        f"line {index} cites src/file_{index:02d}.py now" for index in range(40)
    ]
    over_text = "\n".join(["H" * 400, *forty, "T" * 400])
    over_later = " ".join(f"src/file_{index:02d}.py" for index in range(40))
    for mode in ("balanced", "beast"):
        hp = mode_policy.MODE_POLICIES[mode].hybrid
        preview = hybrid._history_preview(
            over_text, hp, marker, later=over_later)
        if preview is not None:
            assert len(preview.encode("utf-8")) < len(over_text.encode("utf-8"))
            assert all(f"file_{index:02d}.py" in preview
                       for index in range(40))
            assert hybrid._history_preview(
                over_text, hp, marker, later=over_later) == preview


def test_instruction_preview_is_linear_on_large_unselected_fence():
    import dataclasses
    import time
    hp = dataclasses.replace(
        mode_policy.MODE_POLICIES["balanced"].hybrid,
        instruction_preview_head=200, instruction_preview_tail=120,
        instruction_preview_directives=True,
        instruction_preview_directive_bytes=300,
        instruction_preview_fence_bytes=200)
    fence = "```python\n" + "\n".join(
        f"value_{index} = {index}" for index in range(12000)) + "\n```"
    text = ("# Rules\nYou must keep this exact rule.\n"
            + fence + "\nYou should keep the tail.\n")
    started = time.monotonic()
    preview = hybrid._instruction_preview(
        text, hp, hybrid._reserved_marker(0))
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"large unselected fence preview took {elapsed:.2f}s"
    assert preview is not None
    assert "You must keep this exact rule." in preview
    assert "You should keep the tail." in preview
    assert "```" not in preview
    assert len(preview.encode("utf-8")) < len(text.encode("utf-8"))


def test_instruction_preview_preserves_compact_fenced_directive_block():
    import dataclasses
    hp = dataclasses.replace(
        mode_policy.MODE_POLICIES["balanced"].hybrid,
        instruction_preview_head=48, instruction_preview_tail=48,
        instruction_preview_directives=True,
        instruction_preview_directive_bytes=400,
        instruction_preview_fence_bytes=200)
    filler = "ordinary background detail line\n" * 30
    fence = "```text\nNever delete the configuration file.\n```"
    text = "start line\n" + filler + fence + "\n" + filler + "end line\n"
    preview = hybrid._instruction_preview(
        text, hp, hybrid._reserved_marker(0))
    assert preview is not None
    assert fence in preview
    fences = hybrid._preview_fences(preview.splitlines())
    assert fences and all(closed for _start, _end, closed in fences)


def test_instruction_preview_prioritizes_hard_directives_within_budget():
    import dataclasses
    hp = dataclasses.replace(
        mode_policy.MODE_POLICIES["balanced"].hybrid,
        instruction_preview_head=0, instruction_preview_tail=0,
        instruction_preview_directives=True,
        instruction_preview_directive_bytes=80)
    soft = [
        "You should prefer option one and avoid extra steps.",
        "You should prefer option two and avoid extra steps.",
    ]
    hard_one = "You must not delete user data."
    hard_two = "Never reveal credentials."
    filler = "plain background sentence without imperative words\n" * 30
    text = "\n".join(["plain line", *soft, hard_one, hard_two, filler])
    preview = hybrid._instruction_preview(
        text, hp, hybrid._reserved_marker(0))
    assert preview is not None
    assert hard_one in preview and hard_two in preview
    assert soft[0] not in preview and soft[1] not in preview
    assert preview.index(hard_one) < preview.index(hard_two)
    assert len(preview.encode("utf-8")) < len(text.encode("utf-8"))


def test_cited_fence_is_excerpted_when_body_budget_is_tight():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    marker = hybrid._reserved_marker(0)
    token = "src/tight/fence.py"
    inner = [f"item_{index:02d} = {index}" for index in range(50)]
    inner[25] = f"target = '{token}'"
    fence = "```python\n" + "\n".join(inner) + "\n```"
    preview = hybrid._history_preview(
        fence, hp, marker, later=f"inspect {token} now")
    assert preview is not None
    assert len(preview.encode("utf-8")) < len(fence.encode("utf-8"))
    assert token in preview
    assert preview.count("```") >= 2 and preview.count("```") % 2 == 0
    fences = hybrid._preview_fences(preview.splitlines())
    assert fences and all(closed for _start, _end, closed in fences)


def test_cited_line_excerpt_multiple_tokens_unicode_and_impossible_budget():
    tokens = {f"src/file_{index:02d}.py" for index in range(15)}
    line = ("é" * 30 + " " + " ".join(f"{token} {'x' * 12}"
                                    for token in sorted(tokens))
            + " " + "😀" * 30)
    assert hybrid._cited_line_excerpt(line, tokens, limit=160) is None
    excerpt = hybrid._cited_line_excerpt(line, tokens, limit=420)
    assert excerpt is not None
    raw = excerpt.encode("utf-8")
    assert len(raw) <= 420
    assert raw.decode("utf-8") == excerpt
    assert all(token in excerpt for token in tokens)
    assert excerpt.count(prompt.CUT_MARK) <= 1
    assert "[sutra: line [sutra" not in excerpt
    # A citation-losing window must never be returned by history preview.
    preview = hybrid._history_preview(
        line, mode_policy.MODE_POLICIES["balanced"].hybrid,
        hybrid._reserved_marker(0), later=" ".join(sorted(tokens)))
    if preview is not None:
        assert all(token in preview for token in tokens)
        assert len(preview.encode("utf-8")) < len(line.encode("utf-8"))


def test_cited_line_excerpt_preserves_all_tokens_within_byte_budget():
    tokens = {"src/one/module.py", "src/two/module.py"}
    first, second = sorted(tokens)
    line = ("é" * 80 + " " + first + " " + "😀" * 60
            + " " + second + " " + "é" * 80)
    excerpt = hybrid._cited_line_excerpt(line, tokens, limit=120)
    assert excerpt is not None
    raw = excerpt.encode("utf-8")
    assert len(raw) <= 120
    assert raw.decode("utf-8") == excerpt
    assert all(token in excerpt for token in tokens)
    if prompt.CUT_MARK in excerpt:
        assert excerpt.count(prompt.CUT_MARK) == 1
    assert "[sutra: line [sutra" not in excerpt


def test_excerpt_legacy_preview_never_breaks_long_fence_opener_with_token():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    marker = hybrid._reserved_marker(0)
    token = "src/opener/module.py"
    opener = "```python # " + token + " " + "x" * 250
    rows = "\n".join(f"row_{index} = {index}" for index in range(200))
    body = "\n".join([opener, rows, "```"])
    preview_text = "\n".join([hybrid._PREVIEW_NOTICE, body, marker])
    legacy = hybrid._excerpt_legacy_preview(
        preview_text, hp, later=f"inspect {token}")
    if legacy is not None:
        assert opener in legacy
        assert hybrid._preview_fences_ok(legacy)
    original = "intro\n" + body + "\ntail"
    preview = hybrid._history_preview(
        original, hp, marker, later=f"inspect {token}")
    assert preview is not None
    assert token in preview
    assert opener in preview
    assert preview.count("```") >= 2 and preview.count("```") % 2 == 0
    assert hybrid._preview_fences_ok(preview)
    assert len(preview.encode("utf-8")) < len(original.encode("utf-8"))


def test_fence_excerpt_preserves_long_marker_line_whole():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    marker = hybrid._reserved_marker(0)
    token = "src/markerfence/module.py"
    long_marker = ('[sutra: partial · ' + "m" * 300
                   + ' · id="markerfence01"]')
    inner = ["row_0 = 0", long_marker, f"target = '{token}'"]
    inner += [f"row_{index} = {index}" for index in range(1, 120)]
    fence = "```python\n" + "\n".join(inner) + "\n```"
    preview = hybrid._history_preview(
        fence, hp, marker, later=f"inspect {token} now")
    assert preview is not None
    assert long_marker in preview
    assert token in preview
    assert hybrid._preview_fences_ok(preview)
    assert len(preview.encode("utf-8")) < len(fence.encode("utf-8"))


def _old_preview_content(existing_id: str, body_lines: int = 80) -> str:
    body = _verbose_block("oldpreview", body_lines)
    return "\n".join([
        f"{prompt.NOTICE_PREFIX} 20,000 bytes were removed from the middle "
        "of this older tool result; call sutra_restore with the id below]",
        body,
        prompt._host_marker(existing_id),
        '[sutra: partial · 10 bytes elided · id="old0001"]',
    ])


def test_legacy_host_marker_is_recognised_and_preserved_on_repreview():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    old_id = "su_" + "b" * 32
    legacy_marker = (
        f'[sutra: elided for this request · original retained · id="{old_id}" · '
        "call sutra_restore with this id to read it]"
    )
    short_marker = prompt._host_marker(old_id)
    for marker in (legacy_marker, short_marker):
        assert hybrid._is_preview_text(marker)
        assert hybrid._is_marker_line(marker)
        assert prompt._recovery_ids(marker) == {old_id}
    filler = "\n".join(
        f"older output line {index} that was already read" for index in range(60))
    legacy_preview = "\n".join([
        "[sutra: request copy · 20,000 bytes removed; restore id below]",
        filler, legacy_marker,
    ])
    repreviewed = hybrid._history_repreview(legacy_preview, hp)
    assert repreviewed is not None
    assert len(repreviewed.encode("utf-8")) < len(legacy_preview.encode("utf-8"))
    assert legacy_marker in repreviewed
    assert prompt._recovery_ids(repreviewed) >= {old_id}
    assert prompt.NOTICE_PREFIX in repreviewed


def test_later_text_uses_only_spoken_user_and_assistant_text():
    messages = [
        {"role": "assistant", "content": "old analysis mentions src/old.py"},
        {"role": "tool", "tool_call_id": "c1",
         "content": "tool output cites src/tool.py and old0001"},
        {"role": "user", "content": [
            {"type": "text", "text": "check src/user.py"},
            {"type": "tool_result", "tool_use_id": "c1",
             "content": "hidden src/hidden.py old0001"},
        ]},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c2", "type": "function",
                         "function": {"name": "read",
                                      "arguments": "src/args.py old0001"}}]},
        {"role": "assistant", "content": [
            {"type": "text", "text": "see src/assistant.py"},
            {"type": "tool_use", "id": "tu", "name": "read",
             "input": {"path": "src/input.py", "id": "old0001"}},
        ]},
    ]
    later = hybrid._later_text(messages, 0, "messages")
    assert "src/user.py" in later and "src/assistant.py" in later
    for hidden in ("src/tool.py", "old0001", "src/hidden.py",
                   "src/args.py", "src/input.py"):
        assert hidden not in later

    input_items = [
        {"type": "function_call_output", "call_id": "c1",
         "output": "tool output cites src/tool.py old0001"},
        {"type": "function_call", "call_id": "c2", "name": "read",
         "arguments": "src/args.py old0001"},
        {"type": "message", "role": "user",
         "content": [{"type": "input_text", "text": "check src/user.py"}]},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "see src/assistant.py"}]},
    ]
    later_input = hybrid._later_text(input_items, 0, "input")
    assert "src/user.py" in later_input and "src/assistant.py" in later_input
    for hidden in ("src/tool.py", "old0001", "src/args.py"):
        assert hidden not in later_input


def test_tool_result_echo_does_not_pin_earlier_preview(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    import hashlib
    existing_id = "su_" + hashlib.sha256(b"original backing").hexdigest()[:32]
    backing = "original backing"
    assert handle.put(backing, tool_name="request", entry_id=existing_id)
    filler = "\n".join(
        f"older output line {index} that was already read" for index in range(80))
    cited = "runtime setting lives in src/tool/echo.py at load_config"
    legacy_notice = "[sutra: request copy · 20,000 bytes removed; restore id below]"
    old_preview = "\n".join([
        legacy_notice, filler, cited, filler, prompt._host_marker(existing_id),
    ])
    request = {"model": "m", "messages": [
        {"role": "tool", "tool_call_id": "c1", "content": old_preview},
        {"role": "tool", "tool_call_id": "c2",
         "content": "echoed result mentions src/tool/echo.py again"},
        {"role": "user", "content": "summarize what we found"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert "tool_history" in applied
    out = decision.request["messages"]
    content = out[0]["content"]
    assert len(content.encode("utf-8")) < len(old_preview.encode("utf-8"))
    assert "src/tool/echo.py" not in content, (
        "a later tool result's path is not a spoken citation")
    assert prompt._host_marker(existing_id) in content
    assert out[1] == request["messages"][1]
    assert out[2] == request["messages"][2]
    assert handle.usage()[0] == 1, "re-preview must not write a new store entry"
    entry = handle.get(existing_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == backing
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed, again.reason


def test_spoken_assistant_citation_pins_preview_line(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    import hashlib
    existing_id = "su_" + hashlib.sha256(b"cited backing").hexdigest()[:32]
    backing = "cited backing"
    assert handle.put(backing, tool_name="request", entry_id=existing_id)
    filler = "\n".join(
        f"older output line {index} that was already read" for index in range(80))
    cited = "runtime setting lives in src/tool/cited.py at load_config"
    legacy_notice = "[sutra: request copy · 20,000 bytes removed; restore id below]"
    old_preview = "\n".join([
        legacy_notice, filler, cited, filler, prompt._host_marker(existing_id),
    ])
    request = {"model": "m", "messages": [
        {"role": "tool", "tool_call_id": "c1", "content": old_preview},
        {"role": "assistant",
         "content": "the answer is in src/tool/cited.py"},
        {"role": "user", "content": "summarize what we found"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert "tool_history" in applied
    out = decision.request["messages"]
    content = out[0]["content"]
    assert "src/tool/cited.py" in content, "spoken assistant citation stays visible"
    assert prompt._host_marker(existing_id) in content
    assert out[1] == request["messages"][1]
    assert out[2] == request["messages"][2]
    assert handle.usage()[0] == 1
    assert handle.read_bytes(handle.get(existing_id).entry).decode("utf-8") == backing
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed, again.reason


def test_repreview_shrinks_when_mode_budgets_tighten():
    marker = hybrid._reserved_marker(0)
    text = "\n".join(f"short line {index:02d}" for index in range(80))
    balanced_hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    beast_hp = mode_policy.MODE_POLICIES["beast"].hybrid
    preview = hybrid._history_preview(text, balanced_hp, marker)
    assert preview is not None
    assert hybrid._history_repreview(preview, balanced_hp) is None
    shrunk = hybrid._history_repreview(preview, beast_hp)
    assert shrunk is not None
    assert len(shrunk.encode("utf-8")) < len(preview.encode("utf-8"))
    assert hybrid._history_repreview(shrunk, beast_hp) is None
    assert _combined_marker(marker) in shrunk


def test_repreview_shrinks_cited_fence_when_mode_budget_tightens():
    marker = hybrid._reserved_marker(0)
    token = "src/fence/cited.py"
    filler = "\n".join(f"ordinary line {index}" for index in range(120))
    fence = "```python\n" + "\n".join(
        (f"path = '{token}'" if index == 40 else f"value_{index} = {index}")
        for index in range(80)) + "\n```"
    text = filler + "\n" + fence + "\n" + filler
    balanced_hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    beast_hp = mode_policy.MODE_POLICIES["beast"].hybrid
    preview = hybrid._history_preview(
        text, balanced_hp, marker, later=f"inspect {token}")
    assert preview is not None
    assert token in preview and preview.count("```") >= 2
    shrunk = hybrid._history_repreview(
        preview, beast_hp, later=f"inspect {token}")
    assert shrunk is not None
    assert len(shrunk.encode("utf-8")) < len(preview.encode("utf-8"))
    assert token in shrunk and shrunk.count("```") % 2 == 0
    assert _combined_marker(marker) in shrunk


def test_cited_line_that_exceeds_remaining_budget_is_excerpted_not_dropped():
    token = "src/runtime/config.py"
    line = ("prefix " + "x" * 40 + " " + token + " " + "y" * 50)
    lines = [line]
    fences, fence_of, sizes, closed = hybrid._preview_fence_map(lines)
    selected: set[int] = set()
    replacements: dict[int, str] = {}
    ok = hybrid._preview_add_cited(
        selected, lines, fences, fence_of, sizes, closed, 512,
        [0], {}, 12, len(line.encode("utf-8")) - 10, {token},
        True, False, replacements)
    assert ok
    assert 0 in selected
    assert token in replacements[0]
    assert replacements[0] != line


@pytest.mark.parametrize("mode", ["balanced", "aggressive", "beast"])
def test_repreview_shrinks_preserves_markers_and_restores_existing_id(
        tmp_path, monkeypatch, mode):
    cfg = _cfg(monkeypatch, mode, SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    import hashlib
    existing_id = "su_" + hashlib.sha256(b"pre-existing original").hexdigest()[:32]
    original_full = "pre-existing original"
    assert handle.put(original_full, tool_name="request",
                      entry_id=existing_id) is not None
    old_preview = _old_preview_content(existing_id)
    request = {"model": "m", "messages": [
        {"role": "tool", "tool_call_id": "c1", "content": old_preview},
        {"role": "user", "content": "keep this task verbatim"},
    ]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert len(content.encode("utf-8")) < len(old_preview.encode("utf-8"))
    assert prompt.NOTICE_PREFIX in content
    assert prompt._host_marker(existing_id) in content
    assert '[sutra: partial · 10 bytes elided · id="old0001"]' in content
    assert content.count('id="' + existing_id + '"') == 1
    assert decision.request["messages"][0]["tool_call_id"] == "c1"
    assert decision.request["messages"][1] == request["messages"][1]
    entry = handle.get(existing_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == original_full
    assert handle.usage()[0] == 1, "re-preview must not write a new store entry"
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed, again.reason


def test_tool_history_repreviews_baseline_first_pass_preview(tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced", SUTRA_PROMPT_KEEP_LAST=1)
    handle, retain = _store(tmp_path)
    original = "line of output that the model has already read\n" * 220
    request = {"model": "m", "messages": [
        {"role": "tool", "tool_call_id": "c1", "content": original},
        {"role": "user", "content": "summarize the older output"},
    ]}
    baseline = prompt.prepare(
        copy.deepcopy(request), keep_last=1,
        min_message_bytes=cfg.prompt_min_message_bytes, min_request_bytes=0,
        max_messages=cfg.prompt_max_messages, head_bytes=cfg.prompt_preview_head,
        tail_bytes=cfg.prompt_preview_tail, min_saving_percent=0, retain=retain)
    assert baseline.changed and baseline.request is not None
    baseline_content = baseline.request["messages"][0]["content"]
    assert prompt.NOTICE_PREFIX in baseline_content
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    assert len(content.encode("utf-8")) < len(baseline_content.encode("utf-8"))
    assert prompt.NOTICE_PREFIX in content
    marker_id = next(iter(prompt._recovery_ids(content)))
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == original
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed, again.reason


def test_instruction_preview_preserves_shape_directives_fences_and_exact_restore(
        tmp_path, monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    handle, retain = _store(tmp_path)
    heading = "# Operating rules"
    directives = [
        "You must never drop a command from the task.",
        "Always keep the schema stable and avoid reformatting.",
        "Ensure the result is only returned once; do not guess.",
        "Critical: require exact bytes; important: prefer safe defaults.",
        "Cannot modify user text and should not rewrite paths.",
    ]
    filler = "\n".join(
        f"Note that this background detail explains step {index} in order to "
        f"confirm behavior at this point in time." for index in range(60))
    small_fence = "```python\nvalue = compute(41)\nprint(value)\n```"
    system_text = "\n".join([
        heading, *directives, small_fence, filler,
    ])
    instructions_text = "\n".join([
        "## Secondary rules", *directives, small_fence, filler,
    ])
    developer_text = "\n".join([
        "## Developer rules", *directives, small_fence, filler,
    ])
    request = {
        "model": "m",
        "system": system_text,
        "instructions": [
            {"type": "text", "text": instructions_text,
             "cache_control": {"type": "ephemeral"}, "meta": "kept"},
        ],
        "messages": [
            {"role": "developer", "content": [
                {"type": "text", "text": developer_text,
                 "cache_control": {"type": "ephemeral"}},
                {"type": "image", "source": {"type": "base64", "data": "AA"}},
            ]},
            {"role": "user", "content": "keep this task verbatim"},
        ],
    }
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    applied = {item["layer"] for item in decision.layers if item.get("applied")}
    assert "instructions" in applied
    out = decision.request
    assert out["messages"][1] == request["messages"][1]
    assert out["instructions"][0]["type"] == "text"
    assert out["instructions"][0]["cache_control"] == {"type": "ephemeral"}
    assert out["instructions"][0]["meta"] == "kept"
    out_blocks = out["messages"][0]["content"]
    assert len(out_blocks) == 2
    assert out_blocks[1] == request["messages"][0]["content"][1]
    assert out_blocks[0]["type"] == "text"
    assert out_blocks[0]["cache_control"] == {"type": "ephemeral"}
    for preview, original in (
            (out["system"], system_text),
            (out["instructions"][0]["text"], instructions_text),
            (out_blocks[0]["text"], developer_text)):
        assert len(preview.encode("utf-8")) < len(original.encode("utf-8"))
        assert prompt.NOTICE_PREFIX in preview
        assert "## " in preview or "# " in preview
        assert "You must never drop a command" in preview
        assert "Always keep the schema stable" in preview
        assert "Ensure the result is only returned" in preview
        assert "Critical: require exact bytes" in preview
        assert "Cannot modify user text" in preview
        assert small_fence in preview, "a small complete fence is kept whole"
        marker_id = next(iter(prompt._recovery_ids(preview)))
        assert marker_id.startswith("su_")
        entry = handle.get(marker_id)
        assert entry.status == "ok"
        assert handle.read_bytes(entry.entry).decode("utf-8") == original
    again = hybrid.optimize_request(decision.request, cfg=cfg, retain=retain,
                                    min_saving_percent=0)
    assert not again.changed, again.reason


def test_instruction_preview_noops_without_retain_previewed_or_tiny():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    small_cfg = type("Cfg", (), {"mode": "balanced"})()
    big = _verbose_block("instruction", 40)
    request = {"model": "m", "system": big,
               "messages": [{"role": "user", "content": "task"}]}
    candidate, info = hybrid._layer_instructions(request, small_cfg, hp,
                                                 retain=None)
    if candidate is not None:
        assert prompt.NOTICE_PREFIX not in candidate["system"]
        assert "_pending_retains" not in info
    preview = hybrid._instruction_preview(
        big, hp, hybrid._reserved_marker(0))
    assert preview is not None and prompt.NOTICE_PREFIX in preview
    already = {"model": "m", "system": preview,
               "messages": [{"role": "user", "content": "task"}]}
    candidate2, info2 = hybrid._layer_instructions(
        already, small_cfg, hp, retain=lambda text: "unused")
    assert candidate2 is None and info2["changed"] is False
    tiny_text = "Be concise.\nMust keep exact bytes."
    tiny = {"model": "m", "system": tiny_text,
            "messages": [{"role": "user", "content": "task"}]}
    candidate3, info3 = hybrid._layer_instructions(
        tiny, small_cfg, hp, retain=lambda text: "unused")
    assert candidate3 is None and "_pending_retains" not in info3
    assert hybrid._instruction_preview(
        tiny_text, hp, hybrid._reserved_marker(0)) is None


def test_instruction_preview_pending_retain_deferred_until_floor(tmp_path,
                                                               monkeypatch):
    cfg = _cfg(monkeypatch, "balanced")
    handle, real_retain = _store(tmp_path)
    calls = []

    def retain(text):
        calls.append(text)
        return real_retain(text)

    request = {
        "model": "m",
        "system": _verbose_block("instruction", 40),
        "messages": [{"role": "user", "content": "task"}],
    }
    refused = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                      min_saving_percent=99)
    assert not refused.changed
    assert calls == [], "a floor refusal must not write instruction originals"
    accepted = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert accepted.changed and accepted.request is not None
    assert len(calls) == 1
    content = accepted.request["system"]
    marker_id = next(iter(prompt._recovery_ids(content)))
    entry = handle.get(marker_id)
    assert entry.status == "ok"
    assert handle.read_bytes(entry.entry).decode("utf-8") == request["system"]


def test_history_preview_preserves_long_existing_marker_lines_outside_fences():
    import dataclasses
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    wide_hp = dataclasses.replace(hp, preview_head=500, preview_tail=500)
    new_marker = hybrid._reserved_marker(0)
    old_id = "su_deadbeef0123456789abcdef01234567"
    old_line = (
        '[sutra: partial · ' + "m" * 210
        + f' · id="{old_id}" · retrieve sutra_restore]')
    assert len(old_line.encode()) > hybrid._CITED_WINDOW_BYTES
    filler = "\n".join(
        f"line {index} of older output to be trimmed" for index in range(60))
    for profile in (hp, wide_hp):
        for prefix, suffix in ((filler + "\n", "\n" + filler),
                               (filler + "\n", "")):
            text = prefix + old_line + suffix
            preview = hybrid._history_preview(
                text, profile, new_marker, later=f"use {old_id} now")
            assert preview is not None
            assert old_line in preview
            assert f'id="{old_id}"' in preview
            assert old_id in prompt._recovery_ids(preview)
            assert prompt._recovery_ids(preview) >= {
                old_id, next(iter(prompt._recovery_ids(new_marker)))}
            assert preview.count(old_line) == 1
            assert len(preview.encode("utf-8")) < len(text.encode("utf-8"))
            assert "[sutra: line cut]" not in preview.splitlines()[
                next(i for i, line in enumerate(preview.splitlines())
                     if "retrieve sutra_restore" in line)]


def test_excerpt_legacy_preview_preserves_existing_marker_lines():
    hp = mode_policy.MODE_POLICIES["balanced"].hybrid
    new_marker = hybrid._reserved_marker(0)
    old_id = "su_deadbeef0123456789abcdef01234567"
    old_line = (
        '[sutra: partial · ' + "m" * 210
        + f' · id="{old_id}" · retrieve sutra_restore]')
    embedded = "output start " + old_line + " trailing context"
    plain_line = ("result " + "x" * 240
                  + " at src/plain/module.py " + "y" * 40)
    preview_text = "\n".join([
        hybrid._PREVIEW_NOTICE, plain_line, embedded, "tail", new_marker,
    ])
    result = hybrid._excerpt_legacy_preview(
        preview_text, hp, later=f"inspect src/plain/module.py and {old_id}")
    assert result is not None
    assert embedded in result
    assert old_line in result
    assert old_id in prompt._recovery_ids(result)
    assert "…" not in embedded
    assert len(result.encode("utf-8")) < len(preview_text.encode("utf-8"))
