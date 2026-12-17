"""Request-wide hybrid integration at Hermes, proxy and CLI/OpenCode seams."""

from __future__ import annotations

import io
import json

from conftest import load_plugin, plugin_module

load_plugin()
cli = plugin_module("cli")
store_module = plugin_module("store")


def _env(monkeypatch, tmp_path, mode="aggressive", **extra):
    values = {
        "SUTRA_MODE": mode,
        "SUTRA_PROMPT": "1",
        "SUTRA_PROMPT_KEEP_LAST": "0",
        "SUTRA_PROMPT_MIN_REQUEST_BYTES": "0",
        "SUTRA_PROMPT_MIN_MESSAGE_BYTES": "64",
        "SUTRA_PROMPT_MIN_SAVING_PERCENT": "0",
        "SUTRA_PROMPT_STORE_HOST": "1",
        "SUTRA_STORE_DIR": str(tmp_path / "store"),
        "SUTRA_STATS_FILE": str(tmp_path / "stats.jsonl"),
    }
    values.update({k: str(v) for k, v in extra.items()})
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def _verbose(tag: str, count: int = 30) -> str:
    verbs = ["inspect", "verify", "update", "review", "measure", "document",
             "compare", "collect", "validate", "render"]
    return "\n".join(
        f"Note that you should {verbs[i % len(verbs)]} {tag}_{i} in order to "
        f"confirm behavior at this point in time."
        for i in range(count)
    )


def test_hermes_middleware_runs_the_hybrid_layer_on_a_full_request(
        tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    import sutra_plugin

    request = {
        "model": "m",
        "system": _verbose("instruction"),
        "messages": [
            {"role": "assistant", "content": _verbose("history", 140)},
            {"role": "user", "content": "keep this task verbatim"},
            *[{"role": "assistant", "content": f"ok {i}"} for i in range(8)],
        ],
    }
    result = sutra_plugin.request_middleware(request=request, session_id="s1")
    assert isinstance(result, dict)
    assert "trimmed" in result["reason"] or "hybrid" in result["reason"]
    sent = result["request"]
    assert len(sent["system"].encode()) < len(request["system"].encode())
    assert sent["messages"][1]["content"] == "keep this task verbatim"
    assert request["system"] == _verbose("instruction"), "caller request must not change"


def test_cli_optimize_request_round_trip(tmp_path, monkeypatch, capsys):
    _env(monkeypatch, tmp_path, mode="beast")
    request = {
        "model": "m",
        "system": _verbose("instruction"),
        "tools": [{"type": "function", "function": {
            "name": "read",
            "description": (
                "Note that this tool reads one file in order to inspect it. "
                "It is worth noting that the path must be exact."),
            "parameters": {"type": "object", "required": ["path"]},
        }}],
        "messages": [{"role": "user", "content": "task"}],
        "memory": [_verbose("memory", 2)],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert cli.main(["optimize-request", "--session", "s1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["changed"] is True
    assert report["saved_bytes"] > 0
    assert report["saved_tokens"] >= 0
    assert report["request"]["messages"][0]["content"] == "task"
    assert report["request"]["tools"][0]["function"]["parameters"] == \
        request["tools"][0]["function"]["parameters"]
    assert report["layers"]
    assert report["tokenizer"]
    assert report["weights"]
    assert len(report["baseline_sha256"]) == 64
    assert report["restores"] == 0 and report["retries"] == 0

    monkeypatch.setenv("SUTRA_MODE", "off")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert cli.main(["optimize-request"]) == 0
    off = json.loads(capsys.readouterr().out)
    assert off["changed"] is False
    assert off["request"] == request

    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert cli.main(["optimize-request"]) == 1


def test_shorten_results_spoken_texts_extension_compacts_old_assistant_text(
        tmp_path, monkeypatch, capsys):
    _env(monkeypatch, tmp_path, mode="aggressive")
    old_assistant = _verbose("assistant", 200)
    tool = ('[sutra: partial · 100 bytes elided · id="old0001"]\n'
            + "line of output that the model has already read\n" * 600)
    payload = {
        "texts": [tool],
        "spoken_texts": [old_assistant],
        "messages": [
            {"role": "assistant", "items": [
                {"type": "text", "text": old_assistant, "index": 0}]},
            {"role": "assistant", "items": [{"type": "result", "index": 0}]},
            {"role": "user", "items": [{"type": "text", "text": "go"}]},
        ],
        "session_id": "s1",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["shorten-results"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["changed"] >= 1
    assert len(report["spoken_texts"][0]) < len(old_assistant)
    assert len(report["texts"][0]) < len(tool)
    # old payload shape (no spoken_texts) still returns exactly the old keys
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"texts": ["short"]})))
    assert cli.main(["shorten-results"]) == 0
    assert json.loads(capsys.readouterr().out) == {"texts": ["short"], "changed": 0}


def test_hermes_middleware_tool_history_trims_beyond_request_cap(
        tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path, mode="aggressive")
    import sutra_plugin

    messages = []
    for index in range(40):
        messages.append({"role": "user", "content": f"asked {index}"})
        messages.append({
            "role": "tool", "tool_call_id": f"c{index}",
            "content": (f"result {index}\n"
                        + "output line that the model has already read\n" * 60),
        })
    messages.append({"role": "user", "content": "keep this task verbatim"})
    request = {"model": "m", "messages": messages}
    result = sutra_plugin.request_middleware(request=request, session_id="s1")
    assert isinstance(result, dict)
    sent = result["request"]["messages"]
    touched = [item for item in sent
               if item.get("role") == "tool"
               and "[sutra:" in item.get("content", "")]
    assert len(touched) == 40, "32 mode cap results plus 8 from tool_history"
    assert sent[-1]["content"] == "keep this task verbatim"
    assert request["messages"][1]["content"].startswith("result 0\n")
    assert all(item.get("tool_call_id") == f"c{index}"
               for index, item in enumerate(
                   [m for m in sent if m.get("role") == "tool"]))
