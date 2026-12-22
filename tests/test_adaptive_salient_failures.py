"""Adaptive result caps keep every distinct failure line in a long log."""

from __future__ import annotations

import copy
import json
import re

import pytest

from conftest import plugin_module

config = plugin_module("config")
core = plugin_module("core")
engine = plugin_module("engine")
hybrid = plugin_module("hybrid")
prompt = plugin_module("prompt")
recovery = plugin_module("recovery")
store_module = plugin_module("store")
cache_state = plugin_module("cache_state")

MODES = ("balanced", "aggressive", "beast")
ALL_MODES = ("off", *MODES)
PROVIDER = "opencode-go"
MODEL = "m"
DEPLOY_ERROR = (
    "ERROR 2026-12-17T09:41:07Z releases/deploy-token.txt: issued "
    "deployment token orion-7 for shard=3 (release verification mismatch)"
)
DEPLOY_CRITICAL = (
    "CRITICAL 2026-12-17T09:41:08Z net/listener_t3.conf: deployment "
    "port 907 bound by listener on shard=3 (listener check failed)"
)
MARKER_ID = re.compile(r'id=\\?"(su_[0-9a-f]{32})\\?"')


def _deploy_log() -> str:
    lines = ["$ tail -n 4000 var/log/deploy/release-2026-12-17.log"]
    for index in range(560):
        level = "INFO"
        if index == 290:
            lines.append(DEPLOY_ERROR)
        if index == 305:
            lines.append(DEPLOY_CRITICAL)
        lines.append(
            f"2026-12-17T09:{index // 60:02d}:{index % 60:02d}Z {level} "
            f"deploy step={index:04d} shard={index % 6} state=healthy "
            f"checksum={index * 7919 % 100000:05d}"
        )
    lines.append(
        "2026-12-17T10:05:00Z INFO deploy summary: release complete, "
        "3 shards checked, 0 pending"
    )
    return "\n".join(lines)


def _filler_log(tag: str) -> str:
    lines = [f"$ tail -n 4000 var/log/{tag}/release-2026-12-17.log"]
    for index in range(560):
        lines.append(
            f"2026-12-17T09:{index // 60:02d}:{index % 60:02d}Z INFO {tag} "
            f"step={index:04d} shard={index % 6} state=healthy "
            f"checksum={index * 7919 % 100000:05d}"
        )
    return "\n".join(lines)


def _verbose_system() -> str:
    lines = [
        "You are a careful coding assistant in a local repository.",
        "Inspect before editing. Preserve behavior and never guess paths.",
    ]
    lines.extend(
        f"- Note that you should inspect component_{index:04d} carefully "
        "in order to confirm its behavior at this point in time without guessing."
        for index in range(340)
    )
    return "\n".join(lines)


def _configure(monkeypatch, tmp_path, mode: str) -> config.Config:
    monkeypatch.setenv("SUTRA_ENABLED", "1")
    monkeypatch.setenv("SUTRA_MODE", mode)
    monkeypatch.setenv("SUTRA_STORE", "1")
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_TELEMETRY", "0")
    monkeypatch.setenv("SUTRA_REPLAY", "0")
    return config.resolve()


def _restore(handle, marker_id: str, session_id: str) -> dict:
    raw = recovery.restore(
        {"id": marker_id, "mode": "full", "max_bytes": 65_536},
        store=handle, session_id=session_id,
    )
    return json.loads(raw) if isinstance(raw, str) else raw


@pytest.mark.parametrize("mode", MODES)
def test_long_log_keeps_every_distinct_failure_line_and_restores_exact(
        mode, tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, mode)
    session_id = f"salient-{mode}"
    payload = _deploy_log()
    assert len(payload.encode("utf-8")) > 40_000

    outcome = core.process_text(
        payload, cfg=cfg, tool_name="bash", session_id=session_id)
    assert outcome.changed
    assert outcome.id and outcome.id in outcome.output
    assert DEPLOY_ERROR in outcome.output
    assert DEPLOY_CRITICAL in outcome.output
    if mode in ("aggressive", "beast"):
        assert len(outcome.output.encode("utf-8")) <= \
            config.ADAPTIVE_RESULT_CAPS_BY_MODE[mode]

    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = _restore(handle, outcome.id, session_id)
    assert restored["status"] == "ok"
    assert restored["content"] == payload
    entry = handle.get(outcome.id).entry
    assert handle.read_bytes(entry) == payload.encode("utf-8")


TIMESTAMPED_ERROR = (
    "2026-12-18T09:41:07Z ERROR deploy incident=inc-4821 "
    "upstream timeout after 30s"
)
TIMESTAMPED_CRITICAL = (
    "2026-12-18T09:41:08Z CRITICAL deploy listener port=907 bound "
    "by worker shard=3 (listener check failed)"
)


def _timestamped_deploy_log() -> str:
    lines = ["$ tail -n 4000 var/log/deploy/release-2026-12-18.log"]
    for index in range(700):
        if index == 290:
            lines.append(TIMESTAMPED_ERROR)
        if index == 305:
            lines.append(TIMESTAMPED_CRITICAL)
        lines.append(
            f"2026-12-18T09:{index // 60:02d}:{index % 60:02d}Z INFO deploy "
            f"step={index:04d} shard={index % 6} state=healthy "
            f"checksum={index * 7919 % 100000:05d}"
        )
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("mode", ALL_MODES)
def test_timestamped_deploy_failures_survive_and_restore_exact(
        mode, tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, mode)
    session_id = f"timestamped-{mode}"
    payload = _timestamped_deploy_log()
    assert len(payload.encode("utf-8")) > 49_000

    outcome = core.process_text(
        payload, cfg=cfg, tool_name="bash", session_id=session_id)
    if mode == "off":
        assert outcome.output == payload
        assert outcome.changed is False
        assert outcome.marker is False
        assert outcome.id is None
        assert not (tmp_path / "store").exists()
        assert not (tmp_path / "stats.jsonl").exists()
        return

    assert outcome.changed
    assert outcome.id and outcome.id in outcome.output
    assert TIMESTAMPED_ERROR in outcome.output
    assert TIMESTAMPED_CRITICAL in outcome.output
    if mode in ("aggressive", "beast"):
        assert len(outcome.output.encode("utf-8")) <= \
            config.ADAPTIVE_RESULT_CAPS_BY_MODE[mode]

    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = _restore(handle, outcome.id, session_id)
    assert restored["status"] == "ok"
    assert restored["content"] == payload


def test_fallback_salience_keeps_a_middle_go_failure_line():
    body = "\n".join(f"noise line {index}" for index in range(400))
    failure = "--- FAIL: TestParseDurationWindow (0.00s)"
    text = body + "\n" + failure + "\n" + body
    out = engine._salient_middle(text, limit=1_024)
    assert failure in out


def _go_test_long_log() -> str:
    lines = ["$ go test ./... -v"]
    for index in range(700):
        if index == 350:
            lines.extend([
                "=== RUN   TestParseDurationWindow",
                "--- FAIL: TestParseDurationWindow (0.00s)",
                "    window_test.go:42: got 3 slots, want 4",
                "    window_test.go:43: expected window length 4",
            ])
        lines.append(f"=== RUN   TestPass{index:04d}")
        lines.append(f"--- PASS: TestPass{index:04d} (0.00s)")
    lines.extend(["FAIL", "FAIL\texample.com/math\t0.12s"])
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("mode", MODES)
def test_go_test_log_uses_parser_keeps_failures_and_restores_exact(
        mode, tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, mode)
    session_id = f"go-{mode}"
    payload = _go_test_long_log()
    assert len(payload.encode("utf-8")) > 30_000

    outcome = core.process_text(
        payload, cfg=cfg, tool_name="bash", session_id=session_id)
    assert outcome.changed
    assert outcome.rule == "parser:go-test"
    assert "--- FAIL: TestParseDurationWindow" in outcome.output
    assert "got 3 slots, want 4" in outcome.output
    assert "expected window length 4" in outcome.output
    assert outcome.id and outcome.id in outcome.output
    if mode in ("aggressive", "beast"):
        assert len(outcome.output.encode("utf-8")) <= \
            config.ADAPTIVE_RESULT_CAPS_BY_MODE[mode]

    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    restored = _restore(handle, outcome.id, session_id)
    assert restored["status"] == "ok"
    assert restored["content"] == payload


def _run_tool_stage(cfg, session_id):
    raw_outputs = {
        "deploy": _deploy_log(),
        "f1": _filler_log("worker"),
        "f2": _filler_log("queue"),
        "f3": _filler_log("sched"),
        "f4": _filler_log("cache"),
    }
    tool_ids = {}
    compressed = {}
    for tag, raw in raw_outputs.items():
        outcome = core.process_text(
            raw, cfg=cfg, tool_name="bash", session_id=session_id)
        assert outcome.changed and outcome.id
        tool_ids[tag] = outcome.id
        compressed[tag] = outcome.output
    assert DEPLOY_ERROR in compressed["deploy"]
    assert DEPLOY_CRITICAL in compressed["deploy"]
    return raw_outputs, tool_ids, compressed


def _pipeline_request(compressed):
    messages = [
        {"role": "tool", "tool_call_id": "call_f1", "content": compressed["f1"]},
        {"role": "tool", "tool_call_id": "call_f2", "content": compressed["f2"]},
        {"role": "tool", "tool_call_id": "call_f3", "content": compressed["f3"]},
        {"role": "tool", "tool_call_id": "call_f4", "content": compressed["f4"]},
        {"role": "tool", "tool_call_id": "call_deploy",
         "content": compressed["deploy"]},
        {"role": "assistant", "content": "Deploy log reviewed."},
        {"role": "user", "content": (
            "From the deployment log evidence for releases/deploy-token.txt "
            "and net/listener_t3.conf, what is the token and bound port? "
            "Reply exactly: TOKEN=<value> PORT=<n>"
        )},
        {"role": "assistant", "content": "TOKEN=orion-7 PORT=907"},
        {"role": "user", "content": "Continue with the next check."},
        {"role": "assistant", "content": "Ready."},
    ]
    return {"model": MODEL, "system": _verbose_system(), "messages": messages}


def _optimize_turn(ledger, scope, cfg, retain, session_id, raw):
    state = ledger.request_state(
        PROVIDER, MODEL, session_id, raw, scope=scope)
    decision = hybrid.optimize_request(
        raw, cfg=cfg, retain=retain,
        min_saving_percent=cfg.prompt_min_saving_percent,
        cached_prefix_tokens=state.cached_prefix_tokens if state else 0,
        cache_state=state)
    assert decision.changed and decision.request is not None
    return state, decision


def _assert_markers_recoverable(handle, outbound, session_id, tool_ids,
                                raw_outputs):
    text = json.dumps(outbound)
    assert DEPLOY_ERROR in text
    assert DEPLOY_CRITICAL in text
    for marker_id in tool_ids.values():
        assert marker_id in text
    ids = set(MARKER_ID.findall(text))
    assert set(tool_ids.values()) <= ids
    for marker_id in sorted(ids):
        entry = handle.get(marker_id)
        assert entry.status == "ok"
        restored = _restore(handle, marker_id, session_id)
        assert restored["status"] == "ok"
        assert restored["content"] == \
            handle.read_bytes(entry.entry).decode("utf-8", "replace")
    for tag, marker_id in tool_ids.items():
        restored = _restore(handle, marker_id, session_id)
        assert restored["content"] == raw_outputs[tag]


def test_pipeline_combined_preview_header_restores_small_result(
        tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_PROMPT_MIN_REQUEST_BYTES", "0")
    monkeypatch.setenv("SUTRA_PROMPT_MIN_MESSAGE_BYTES", "64")
    monkeypatch.setenv("SUTRA_PROMPT_KEEP_LAST", "1")
    cfg = _configure(monkeypatch, tmp_path, "balanced")
    session_id = "pipeline-combined"
    payload = "\n".join(
        f"build step {index:04d} state=healthy output line" for index in range(300))
    payload += "\nConfiguration key lives in src/runtime/config.py at max_workers."
    assert len(payload.encode("utf-8")) < 24_576
    outcome = core.process_text(
        payload, cfg=cfg, tool_name="bash", session_id=session_id)
    assert not outcome.changed, "tool stage leaves a sub-cap result alone"
    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    retain = prompt.host_retainer(store=handle, session_id=session_id)
    request = {"model": "m", "system": "Be careful.",
               "messages": [{
                   "role": "tool", "tool_call_id": "c1", "content": outcome.output,
               }, {
                   "role": "user",
                   "content": "Inspect src/runtime/config.py at max_workers now.",
               }]}
    decision = hybrid.optimize_request(request, cfg=cfg, retain=retain,
                                       min_saving_percent=0)
    assert decision.changed and decision.request is not None
    content = decision.request["messages"][0]["content"]
    first = content.splitlines()[0]
    assert first.startswith(prompt.NOTICE_PREFIX)
    assert 'id="' in first and "sutra_restore" in first
    assert "src/runtime/config.py" in content, "cited fact stays visible"
    ids = prompt._recovery_ids(content)
    assert len(ids) == 1
    entry_id = sorted(ids)[0]
    lookup = handle.get(entry_id)
    assert lookup.status == "ok"
    assert handle.read_bytes(lookup.entry) == payload.encode("utf-8")
    again = hybrid.optimize_request(
        decision.request, cfg=cfg, retain=retain, min_saving_percent=0)
    assert not again.changed


@pytest.mark.parametrize("mode", MODES)
def test_pipeline_keeps_cited_failure_facts_and_frozen_prefix(
        mode, tmp_path, monkeypatch):
    cfg = _configure(monkeypatch, tmp_path, mode)
    assert cfg.prompt_keep_last == {"balanced": 4, "aggressive": 3, "beast": 2}[mode]
    session_id = f"pipeline-{mode}"
    handle = store_module.Store(store_module.StoreConfig.from_config(cfg))
    retain = prompt.host_retainer(store=handle, session_id=session_id)
    raw_outputs, tool_ids, compressed = _run_tool_stage(cfg, session_id)
    raw1 = _pipeline_request(compressed)
    ledger = cache_state.CacheLedger(ttl_seconds=3_600)
    scope = cache_state.config_signature(cfg)

    state1, decision1 = _optimize_turn(
        ledger, scope, cfg, retain, session_id, raw1)
    outbound1 = decision1.request
    assert len(json.dumps(outbound1).encode()) < len(json.dumps(raw1).encode())
    ledger.record_sent(
        PROVIDER, MODEL, session_id, raw1, outbound1,
        replayed=bool(state1 and state1.matched), scope=scope)
    ledger.observe_usage(PROVIDER, MODEL, session_id, {
        "prompt_tokens": 1_000, "completion_tokens": 20,
        "prompt_tokens_details": {"cached_tokens": 0},
    })

    raw2 = copy.deepcopy(raw1)
    raw2["messages"].extend([
        {"role": "user",
         "content": "Reconfirm the token and port from the deployment evidence."},
        {"role": "assistant", "content": "Pending."},
    ])
    state2, decision2 = _optimize_turn(
        ledger, scope, cfg, retain, session_id, raw2)
    assert state2.matched is True
    outbound2 = decision2.request
    assert any(item.get("layer") == "frozen_prefix" and item.get("applied")
               for item in decision2.layers)
    assert outbound2["system"] == outbound1["system"]
    assert outbound2["messages"][:len(outbound1["messages"])] == \
        outbound1["messages"]

    for outbound in (outbound1, outbound2):
        _assert_markers_recoverable(
            handle, outbound, session_id, tool_ids, raw_outputs)
