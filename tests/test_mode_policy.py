"""One mode policy table controls every feature level, measurably.

``mode_policy.MODE_POLICIES`` supplies the optimizer, request stage, adaptive
cap, policy level and enhanced-parser gate per mode; ``config.PROMPT_CAPS_BY_MODE``
is the compatibility view of the request caps. An explicit ``SUTRA_PROMPT_*``
variable still wins. The request-stage tests run the same conversation through
the middleware under each mode and compare the bytes that were left, so a mode
switch is a measurement rather than a label.
"""

from __future__ import annotations

import json
import re

import dataclasses

import pytest

import sutra_plugin

from conftest import plugin_module

config = sutra_plugin._config
prompt = sutra_plugin._prompt
mode_policy = plugin_module("mode_policy")
_RESOLVE = config.resolve          # the real resolver, kept out of the patch
MODES = ("balanced", "aggressive", "beast")


def _resolve_with(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return _RESOLVE()


@pytest.mark.parametrize("mode", MODES)
def test_each_mode_supplies_its_own_caps(monkeypatch, mode):
    caps = config.PROMPT_CAPS_BY_MODE[mode]
    cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode)
    assert cfg.prompt_max_messages == caps["max_messages"]
    assert cfg.prompt_min_request_bytes == caps["min_request_bytes"]
    assert cfg.prompt_min_message_bytes == caps["min_message_bytes"]
    assert cfg.prompt_keep_last == caps["keep_last"]
    assert cfg.prompt_preview is caps["preview"]
    assert cfg.prompt_preview_head == caps["preview_head"]
    assert cfg.prompt_preview_tail == caps["preview_tail"]


def test_off_keeps_the_balanced_caps(monkeypatch):
    caps = config.PROMPT_CAPS_BY_MODE["balanced"]
    cfg = _resolve_with(monkeypatch, SUTRA_MODE="off")
    assert cfg.prompt_max_messages == caps["max_messages"]
    assert cfg.prompt_min_request_bytes == caps["min_request_bytes"]
    assert cfg.prompt_keep_last == caps["keep_last"]


def test_an_explicit_variable_still_wins(monkeypatch):
    cfg = _resolve_with(monkeypatch, SUTRA_MODE="beast",
                        SUTRA_PROMPT_MAX_MESSAGES="3",
                        SUTRA_PROMPT_PREVIEW="1",
                        SUTRA_PROMPT_MIN_REQUEST_BYTES="4096",
                        SUTRA_PROMPT_KEEP_LAST="2",
                        SUTRA_PROMPT_PREVIEW_HEAD="777",
                        SUTRA_PROMPT_PREVIEW_TAIL="333")
    assert cfg.prompt_max_messages == 3
    assert cfg.prompt_preview is True
    assert cfg.prompt_min_request_bytes == 4_096
    assert cfg.prompt_keep_last == 2
    assert cfg.prompt_preview_head == 777
    assert cfg.prompt_preview_tail == 333


def test_the_request_cap_ladder_is_monotonic():
    balanced, aggressive, beast = (
        config.PROMPT_CAPS_BY_MODE[mode] for mode in MODES)
    assert (balanced["keep_last"], aggressive["keep_last"],
            beast["keep_last"]) == (4, 3, 2)
    assert (balanced["min_message_bytes"], aggressive["min_message_bytes"],
            beast["min_message_bytes"]) == (8_192, 1_024, 512)
    assert (balanced["min_request_bytes"], aggressive["min_request_bytes"],
            beast["min_request_bytes"]) == (65_536, 8_192, 4_096)
    assert (balanced["max_messages"], aggressive["max_messages"],
            beast["max_messages"]) == (8, 32, 64)
    assert balanced["preview_head"] > aggressive["preview_head"] > beast["preview_head"]
    assert balanced["preview_tail"] > aggressive["preview_tail"] > beast["preview_tail"]
    assert beast["min_message_bytes"] >= 512


def test_mode_result_preview_defaults_tighten_with_mode_and_explicit_wins(monkeypatch):
    expected = {
        "off": (12_288, 6_144),
        "balanced": (6_144, 3_072),
        "aggressive": (4_096, 2_048),
        "beast": (3_072, 1_536),
    }
    for mode, (head, tail) in expected.items():
        cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode)
        assert (cfg.head_bytes, cfg.tail_bytes) == (head, tail), mode
        assert (cfg.mode_policy.head_bytes, cfg.mode_policy.tail_bytes) == \
            (head, tail), mode
    explicit = _resolve_with(
        monkeypatch, SUTRA_MODE="beast",
        SUTRA_HEAD_BYTES="9000", SUTRA_TAIL_BYTES="100")
    assert (explicit.head_bytes, explicit.tail_bytes) == (9_000, 100)
    assert (explicit.mode_policy.head_bytes,
            explicit.mode_policy.tail_bytes) == (9_000, 100)
    monkeypatch.delenv("SUTRA_HEAD_BYTES", raising=False)
    monkeypatch.delenv("SUTRA_TAIL_BYTES", raising=False)


def _conversation(results: int = 40, size: int = 12_288) -> dict:
    """One request with many distinct, recoverable old results and a short tail."""
    messages = []
    for index in range(results):
        marker = f'[sutra: partial · tool=shell · id="old{index:04d}"]'
        filler = "output line\n" * (size // 12)
        messages.append({"role": "tool", "tool_call_id": f"c{index}",
                         "content": marker + "\n" + filler})
        messages.append({"role": "assistant", "content": f"read result {index}"})
    for index in range(3):
        messages.append({"role": "user", "content": f"question {index}"})
        messages.append({"role": "assistant", "content": f"answer {index}"})
    return {"model": "m", "messages": messages}


def _size(request: dict) -> int:
    return len(json.dumps(request["messages"], ensure_ascii=False).encode())


def _sent(monkeypatch, mode: str, request: dict) -> dict:
    # The zero floor isolates the cap ladder from balanced's cache-cost floor;
    # the default floor is exercised in its own test below.
    cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode, SUTRA_PROMPT="1",
                        SUTRA_PROMPT_MIN_SAVING_PERCENT="0",
                        SUTRA_PROMPT_STORE_HOST="0")
    monkeypatch.setattr(sutra_plugin._config, "resolve", lambda: cfg)
    result = sutra_plugin.request_middleware(request=request, session_id="s1")
    assert result is not None, mode
    return result["request"]


def _touched(sent: dict) -> list[str]:
    """The contents of old tool results the policy rewrote."""
    return [message["content"] for message in sent["messages"]
            if message.get("role") == "tool"
            and sutra_plugin._prompt.NOTICE_PREFIX in message["content"]]


def test_deeper_modes_remove_more_bytes_from_the_same_request(monkeypatch):
    saved = {}
    for mode in MODES:
        request = _conversation()
        before = _size(request)
        sent = _sent(monkeypatch, mode, request)
        saved[mode] = before - _size(sent)

    assert 0 < saved["balanced"] < saved["aggressive"] < saved["beast"]


def test_each_mode_spends_its_own_message_budget(monkeypatch):
    for mode in MODES:
        caps = config.PROMPT_CAPS_BY_MODE[mode]
        sent = _sent(monkeypatch, mode,
                     _conversation(results=caps["max_messages"]))
        assert len(_touched(sent)) == caps["max_messages"]


def test_the_deeper_caps_trim_smaller_results_monotonically(monkeypatch):
    saved = {}
    for mode in MODES:
        request = _conversation(results=40, size=1_500)
        before = _size(request)
        cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode, SUTRA_PROMPT="1",
                            SUTRA_PROMPT_MIN_SAVING_PERCENT="0",
                            SUTRA_PROMPT_STORE_HOST="0", SUTRA_POLICY="off")
        monkeypatch.setattr(sutra_plugin._config, "resolve", lambda: cfg)
        result = sutra_plugin.request_middleware(
            request=request, session_id="s1")
        sent = request if result is None else result["request"]
        saved[mode] = before - _size(sent)

    assert saved["balanced"] == 0
    assert 0 == saved["balanced"] < saved["aggressive"] < saved["beast"]


def test_a_deeper_mode_rewrite_restores_every_removed_byte(tmp_path, monkeypatch):
    """A host-produced result trimmed in beast mode is retained and byte-exact."""
    messages = []
    originals = {}
    for index in range(8):
        content = (f"tool result {index}\n"
                   + "result line that the model has already read\n" * 40)
        originals[index] = content
        messages.append({"role": "tool", "tool_call_id": f"c{index}",
                         "content": content})
        messages.append({"role": "assistant", "content": f"read {index}"})
    for index in range(3):
        messages.append({"role": "user", "content": f"question {index}"})
        messages.append({"role": "assistant", "content": f"answer {index}"})

    cfg = _resolve_with(
        monkeypatch, SUTRA_MODE="beast", SUTRA_PROMPT="1",
        SUTRA_PROMPT_STORE_HOST="1",
        SUTRA_STORE_DIR=str(tmp_path / "store"),
        SUTRA_STATS_FILE=str(tmp_path / "stats.jsonl"))
    monkeypatch.setattr(sutra_plugin._config, "resolve", lambda: cfg)
    result = sutra_plugin.request_middleware(
        request={"model": "m", "messages": messages}, session_id="s1")
    assert result is not None
    sent = result["request"]["messages"]
    touched = [message for message in sent if message.get("role") == "tool"
               and prompt.NOTICE_PREFIX in message["content"]]
    assert len(touched) > 0

    store_module = plugin_module("store")
    recovery = plugin_module("recovery")
    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    for message in touched:
        ids = re.findall(r'id="(su_[0-9a-f]{32})"', message["content"])
        assert ids, message["content"][:200]
        restored = json.loads(recovery.restore(
            {"id": ids[0], "mode": "full"}, store=handle, session_id="s1"))
        assert restored["status"] == "ok"
        assert restored["content"] in originals.values()
        original = restored["content"]
        assert handle.read_bytes(handle.get(ids[0]).entry) == original.encode()


def test_every_mode_keeps_a_preview_and_beast_keeps_a_smaller_one(monkeypatch):
    balanced = _touched(_sent(monkeypatch, "balanced", _conversation()))
    beast = _touched(_sent(monkeypatch, "beast", _conversation()))

    assert balanced and beast
    for text in beast:
        assert re.search(r'id="old\d{4}"', text), "the id must survive"
        # 384 + 192 bytes of preview plus the notice and the marker.
        assert len(text.encode()) < 1_200
    assert min(len(text.encode()) for text in balanced) > \
        max(len(text.encode()) for text in beast)


def test_the_preview_budget_is_mode_specific_and_matches_the_module():
    caps = config.PROMPT_CAPS_BY_MODE
    assert caps["beast"]["preview"] is True
    assert caps["beast"]["preview_head"] < caps["balanced"]["preview_head"]
    assert (caps["balanced"]["preview_head"], caps["balanced"]["preview_tail"]) == \
        (prompt.HEAD_BYTES, prompt.TAIL_BYTES)
    for mode in MODES:
        assert caps[mode]["preview_head"] >= 0 and caps[mode]["preview_tail"] >= 0


def test_the_savings_floor_follows_the_mode_and_environment(monkeypatch):
    assert _resolve_with(monkeypatch).prompt_min_saving_percent == 25
    assert _resolve_with(
        monkeypatch, SUTRA_MODE="balanced").prompt_min_saving_percent == 25
    assert _resolve_with(
        monkeypatch, SUTRA_MODE="aggressive").prompt_min_saving_percent == 10
    assert _resolve_with(
        monkeypatch, SUTRA_MODE="beast").prompt_min_saving_percent == 0
    assert _resolve_with(
        monkeypatch, SUTRA_MODE="balanced",
        SUTRA_PROMPT_MIN_SAVING_PERCENT="40",
    ).prompt_min_saving_percent == 40
    monkeypatch.delenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", raising=False)
    assert _resolve_with(
        monkeypatch, SUTRA_MODE="balancing",  # invalid: falls through
    ).prompt_min_saving_percent == 25


def test_balanced_default_floor_refuses_a_small_win_and_override_accepts(monkeypatch):
    request = _conversation()
    cfg = _resolve_with(monkeypatch, SUTRA_MODE="balanced",
                        SUTRA_PROMPT_STORE_HOST="0", SUTRA_POLICY="off")
    monkeypatch.setattr(sutra_plugin._config, "resolve", lambda: cfg)
    assert sutra_plugin.request_middleware(request=request, session_id="s1") is None

    override = _resolve_with(monkeypatch, SUTRA_MODE="balanced",
                             SUTRA_PROMPT_MIN_SAVING_PERCENT="0",
                             SUTRA_PROMPT_STORE_HOST="0", SUTRA_POLICY="off")
    monkeypatch.setattr(sutra_plugin._config, "resolve", lambda: override)
    result = sutra_plugin.request_middleware(request=request, session_id="s1")
    assert result is not None
    assert _size(result["request"]) < _size(request)

    aggressive = _resolve_with(monkeypatch, SUTRA_MODE="aggressive",
                               SUTRA_PROMPT_STORE_HOST="0", SUTRA_POLICY="off")
    monkeypatch.setattr(sutra_plugin._config, "resolve", lambda: aggressive)
    assert sutra_plugin.request_middleware(
        request=_conversation(), session_id="s1") is not None


def test_mode_policy_table_is_complete_immutable_and_monotonic():
    policies = {mode: mode_policy.MODE_POLICIES[mode]
                for mode in ("off", "balanced", "aggressive", "beast")}
    off = policies["off"]
    assert off.passes == 0 and off.plans == () and off.request.enabled is False
    assert off.adaptive_result_cap is None
    assert off.policy_level == "off"
    assert off.enhanced_parsers is False

    balanced, aggressive, beast = (
        policies["balanced"], policies["aggressive"], policies["beast"])
    assert balanced.request.enabled is True
    assert balanced.policy_level == "balanced"
    assert balanced.enhanced_parsers is True
    assert (balanced.request.min_saving_percent,
            aggressive.request.min_saving_percent,
            beast.request.min_saving_percent) == (25, 10, 0)
    assert balanced.request.keep_last > aggressive.request.keep_last > \
        beast.request.keep_last
    assert balanced.request.min_message_bytes > \
        aggressive.request.min_message_bytes > beast.request.min_message_bytes
    assert balanced.request.min_request_bytes > \
        aggressive.request.min_request_bytes > beast.request.min_request_bytes
    assert balanced.request.max_messages < aggressive.request.max_messages < \
        beast.request.max_messages
    assert balanced.request.preview_head > aggressive.request.preview_head > \
        beast.request.preview_head
    assert balanced.request.preview_tail > aggressive.request.preview_tail > \
        beast.request.preview_tail
    assert balanced.passes < aggressive.passes < beast.passes
    assert balanced.combine is False and aggressive.combine is True
    assert aggressive.triple is False and beast.triple is True
    assert balanced.reuse == "safe"
    assert aggressive.reuse == beast.reuse == "revalidate"
    assert balanced.adaptive_result_cap == 4_096
    assert aggressive.adaptive_result_cap == beast.adaptive_result_cap == 2_048
    assert balanced.policy_level == "balanced"
    assert aggressive.policy_level == beast.policy_level == "aggressive"
    assert balanced.enhanced_parsers is aggressive.enhanced_parsers is \
        beast.enhanced_parsers is True
    with pytest.raises(dataclasses.FrozenInstanceError):
        balanced.passes = 99  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        balanced.request.enabled = False  # type: ignore[misc]


def test_balanced_default_enables_the_complete_engine(monkeypatch):
    cfg = _resolve_with(monkeypatch)
    assert cfg.mode == "balanced"
    assert cfg.mode_source == "default"
    assert cfg.prompt_enabled is True
    assert cfg.policy_mode == "balanced"
    assert cfg.mode_policy.policy_level == "balanced"
    assert cfg.mode_policy.request.enabled is True
    assert cfg.mode_policy.enhanced_parsers is True
    assert cfg.mode_policy.adaptive_result_cap == 4_096
    assert cfg.adaptive_result_cap == 4_096
    assert cfg.enhanced_parsers is True
    assert config.mode_policy() == cfg.mode_policy


@pytest.mark.parametrize("mode,policy_level,adaptive,parsers", [
    ("off", "off", None, False),
    ("balanced", "balanced", 4_096, True),
    ("aggressive", "aggressive", 2_048, True),
    ("beast", "aggressive", 2_048, True),
])
def test_config_derives_policy_adaptive_and_parsers_from_mode(
        monkeypatch, mode, policy_level, adaptive, parsers):
    cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode)
    assert cfg.policy_mode == policy_level
    assert cfg.mode_policy.policy_level == policy_level
    assert cfg.mode_policy.adaptive_result_cap == adaptive
    assert cfg.adaptive_result_cap == adaptive
    assert cfg.mode_policy.enhanced_parsers is parsers
    assert cfg.enhanced_parsers is parsers
    assert config.mode_policy() == cfg.mode_policy


def test_request_stage_is_mode_enabled_and_explicit_off_still_wins(monkeypatch):
    for mode in ("balanced", "aggressive", "beast"):
        monkeypatch.delenv("SUTRA_PROMPT", raising=False)
        cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode)
        assert cfg.prompt_enabled is True
        cfg = _resolve_with(monkeypatch, SUTRA_MODE=mode, SUTRA_PROMPT="0")
        assert cfg.prompt_enabled is False
    monkeypatch.delenv("SUTRA_PROMPT", raising=False)
    off = _resolve_with(monkeypatch, SUTRA_MODE="off")
    assert off.prompt_enabled is False
    # SUTRA_MODE=off always disables the stage, even with an explicit request.
    off = _resolve_with(monkeypatch, SUTRA_MODE="off", SUTRA_PROMPT="1")
    assert off.prompt_enabled is False
    assert off.mode_policy.request.enabled is False
    # Disabling the plugin disables everything together.
    disabled = _resolve_with(monkeypatch, SUTRA_ENABLED="0",
                             SUTRA_PROMPT="1", SUTRA_POLICY="aggressive")
    assert disabled.mode == "off"
    assert disabled.prompt_enabled is False
    assert disabled.policy_mode == "off"
    assert disabled.enhanced_parsers is False


def test_legacy_search_keeps_old_compression_and_request_behavior(monkeypatch):
    monkeypatch.delenv("SUTRA_MODE", raising=False)
    cfg = _resolve_with(monkeypatch, SUTRA_SEARCH="balanced")
    assert (cfg.mode, cfg.mode_source) == ("balanced", "legacy")
    policy = plugin_module("orchestrator").policy_for(cfg)
    assert policy.mode == "legacy:balanced"
    assert policy.passes == 1 and policy.plans == ("format",)
    assert policy.reuse == "off" and policy.language is False
    # The request stage keeps its historical opt-in default and zero floor.
    assert cfg.prompt_enabled is False
    assert cfg.prompt_min_saving_percent == 0
    explicit = _resolve_with(monkeypatch, SUTRA_SEARCH="balanced",
                             SUTRA_PROMPT="1")
    assert explicit.prompt_enabled is True
    assert explicit.prompt_min_saving_percent == 0
    assert explicit.prompt_keep_last == 6
    assert explicit.head_bytes == 6_144 and explicit.tail_bytes == 3_072
    assert explicit.policy_mode == "balanced"
    assert explicit.adaptive_result_cap is None

    monkeypatch.delenv("SUTRA_PROMPT", raising=False)
    aggressive = _resolve_with(monkeypatch, SUTRA_SEARCH="aggressive")
    assert aggressive.prompt_enabled is False
    assert aggressive.mode_policy.adaptive_result_cap == 2_048
    assert plugin_module("orchestrator").policy_for(aggressive).mode == \
        "legacy:aggressive"

    off = _resolve_with(monkeypatch, SUTRA_SEARCH="off")
    assert (off.mode, off.mode_source) == ("off", "legacy")
    assert off.prompt_enabled is False and off.policy_mode == "off"
    assert off.enhanced_parsers is False


def test_explicit_mode_gives_legacy_installations_the_new_defaults(monkeypatch):
    cfg = _resolve_with(monkeypatch, SUTRA_SEARCH="safe", SUTRA_MODE="beast")
    assert (cfg.mode, cfg.mode_source) == ("beast", "explicit")
    assert cfg.prompt_enabled is True
    assert cfg.prompt_min_saving_percent == 0
    assert cfg.enhanced_parsers is True


def test_config_show_json_exposes_mode_features(monkeypatch, capsys):
    monkeypatch.setenv("SUTRA_MODE", "aggressive")
    cli = plugin_module("cli")
    assert cli.main(["config", "show", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "aggressive"
    for key in ("enabled", "max_bytes", "policy_mode", "reuse",
                "prompt_enabled", "prompt_min_saving_percent", "mode_source"):
        assert key in payload
    features = payload["mode_features"]
    assert features["mode"] == "aggressive"
    assert features["passes"] == 4
    assert features["request"]["min_saving_percent"] == 10
    assert features["adaptive_result_cap"] == 2_048
    assert features["policy_level"] == "aggressive"
    assert features["enhanced_parsers"] is True


def test_hybrid_profiles_include_tool_history_and_mode_thresholds():
    profiles = {mode: mode_policy.MODE_POLICIES[mode].hybrid
                for mode in ("off", "balanced", "aggressive", "beast")}
    assert profiles["off"].enabled is False
    assert profiles["off"].extra_tool_max_messages == 0
    assert profiles["off"].extra_tool_min_bytes == 0
    assert profiles["off"].strip_schema_annotations is False
    assert profiles["off"].top_description_cap == 0
    assert profiles["off"].nested_description_cap == 0
    assert profiles["off"].instruction_preview is False
    assert profiles["off"].instruction_preview_head == 0
    assert profiles["off"].instruction_preview_tail == 0
    assert profiles["off"].instruction_preview_directives is False
    for mode in MODES:
        profile = profiles[mode]
        assert "tool_history" in profile.layers
        assert len(profile.layers) == len(set(profile.layers))
        assert profile.max_rounds >= len(profile.layers)
        assert profile.as_dict()["extra_tool_max_messages"] == \
            profile.extra_tool_max_messages
    balanced, aggressive, beast = (profiles[m] for m in MODES)
    assert (balanced.history_min_bytes, aggressive.history_min_bytes,
            beast.history_min_bytes) == (64, 64, 64)
    assert (balanced.preview_head, aggressive.preview_head,
            beast.preview_head) == (48, 32, 24)
    assert (balanced.preview_tail, aggressive.preview_tail,
            beast.preview_tail) == (24, 16, 12)
    assert (balanced.max_history_messages, aggressive.max_history_messages,
            beast.max_history_messages) == (128, 128, 128)
    assert (balanced.extra_tool_min_bytes, aggressive.extra_tool_min_bytes,
            beast.extra_tool_min_bytes) == (64, 64, 64)
    assert (balanced.extra_tool_max_messages,
            aggressive.extra_tool_max_messages,
            beast.extra_tool_max_messages) == (256, 256, 256)
    assert (balanced.extra_tool_preview_head,
            aggressive.extra_tool_preview_head,
            beast.extra_tool_preview_head) == (32, 24, 16)
    assert (balanced.extra_tool_preview_tail,
            aggressive.extra_tool_preview_tail,
            beast.extra_tool_preview_tail) == (16, 12, 8)
    assert (balanced.cited_max_lines, aggressive.cited_max_lines,
            beast.cited_max_lines) == (24, 24, 32)
    assert (balanced.fence_keep_bytes, aggressive.fence_keep_bytes,
            beast.fence_keep_bytes) == (1024, 768, 512)
    assert (balanced.instruction_preview_head,
            aggressive.instruction_preview_head,
            beast.instruction_preview_head) == (384, 384, 96)
    assert (balanced.instruction_preview_tail,
            aggressive.instruction_preview_tail,
            beast.instruction_preview_tail) == (64, 64, 48)
    assert (balanced.instruction_preview_directives,
            aggressive.instruction_preview_directives,
            beast.instruction_preview_directives) == (True, True, False)
    assert (balanced.instruction_preview_directive_bytes,
            aggressive.instruction_preview_directive_bytes,
            beast.instruction_preview_directive_bytes) == (192, 192, 0)
    assert (balanced.instruction_preview_fence_bytes,
            aggressive.instruction_preview_fence_bytes,
            beast.instruction_preview_fence_bytes) == (256, 256, 256)
    assert (balanced.top_description_cap, aggressive.top_description_cap,
            beast.top_description_cap) == (16, 16, 16)
    assert (balanced.nested_description_cap,
            aggressive.nested_description_cap,
            beast.nested_description_cap) == (8, 8, 8)
    for mode in ("balanced", "aggressive", "beast"):
        assert profiles[mode].strip_schema_annotations is True
        assert profiles[mode].instruction_preview is True
        payload = profiles[mode].as_dict()
        assert payload["strip_schema_annotations"] is True
        assert payload["top_description_cap"] == profiles[mode].top_description_cap
        assert payload["nested_description_cap"] == \
            profiles[mode].nested_description_cap
        assert payload["cited_max_lines"] == profiles[mode].cited_max_lines
        assert payload["fence_keep_bytes"] == profiles[mode].fence_keep_bytes
        assert payload["instruction_preview"] is True
        assert payload["instruction_preview_head"] == \
            profiles[mode].instruction_preview_head
        assert payload["instruction_preview_tail"] == \
            profiles[mode].instruction_preview_tail
        assert payload["instruction_preview_directives"] == \
            profiles[mode].instruction_preview_directives
        assert payload["instruction_preview_directive_bytes"] == \
            profiles[mode].instruction_preview_directive_bytes
        assert payload["instruction_preview_fence_bytes"] == \
            profiles[mode].instruction_preview_fence_bytes
