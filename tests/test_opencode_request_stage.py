"""The request stage as OpenCode needs it: one batch of results, JSON in and out.

OpenCode 1.19.6 exposes ``experimental.chat.messages.transform``, which hands a
plugin the assembled conversation before the provider sees it. Results do not
arrive as one request body there; they sit in ``part.state.output``. The plugin
therefore sends the large result strings to ``sutra shorten-results`` in a
single subprocess call and writes back only the strings it gets.

These tests pin that contract at the command seam: same policy, same store,
same marker, and a text that changes only when its original was stored.
"""

from __future__ import annotations

import io
import json
import os
import re

from conftest import ROOT, plugin_module

cli = plugin_module("cli")
metrics = plugin_module("metrics")
store_module = plugin_module("store")

NOTICE = "[sutra: request copy"
ID = re.compile(r'id="(su_[0-9a-f]{32})"')
TRACEBACK = (
    'Traceback (most recent call last):\n'
    '  File "src/app/main.py", line 7, in run\n'
    '    raise RuntimeError("boom")\n'
    'RuntimeError: boom\n'
)


def body(size: int = 40_000) -> str:
    return TRACEBACK * (size // len(TRACEBACK))


def call(monkeypatch, capsys, payload, **options):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["shorten-results", *options.pop("argv", ())]) == 0
    return json.loads(capsys.readouterr().out)


def environment(monkeypatch, tmp_path, **values):
    settings = {
        "SUTRA_PROMPT": "1",
        "SUTRA_MODE": "balanced",
        "SUTRA_PROMPT_PREVIEW": "1",
        # Existing single-batch cases pin the text policy; the request policy
        # tests below pass explicit floors instead.
        "SUTRA_PROMPT_KEEP_LAST": "0",
        "SUTRA_PROMPT_MIN_REQUEST_BYTES": "0",
        "SUTRA_PROMPT_MIN_SAVING_PERCENT": "0",
        "SUTRA_STORE_DIR": str(tmp_path / "originals"),
        "SUTRA_STATS_FILE": str(tmp_path / "stats.jsonl"),
    }
    settings.update({key: str(value) for key, value in values.items()})
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    return store_module.Store(store_module.StoreConfig(directory=settings["SUTRA_STORE_DIR"]))


def test_a_large_result_is_shortened_and_restorable(monkeypatch, capsys, tmp_path):
    handle = environment(monkeypatch, tmp_path)
    original = body()

    report = call(monkeypatch, capsys, {"texts": [original], "session_id": "s1"})

    assert report["changed"] == 1
    shortened = report["texts"][0]
    assert NOTICE in shortened
    assert len(shortened) < len(original)
    ids = ID.findall(shortened)
    assert len(ids) == 1
    assert handle.read_bytes(handle.get(ids[0]).entry) == original.encode()


def test_a_small_result_comes_back_unchanged(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path)

    report = call(monkeypatch, capsys, {"texts": ["a short result"]})

    assert report == {"texts": ["a short result"], "changed": 0}


def test_off_returns_the_same_texts(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_MODE="off")

    report = call(monkeypatch, capsys, {"texts": [body()]})

    assert report["changed"] == 0
    assert report["texts"][0] == body()


def test_a_refused_retention_leaves_the_text_alone(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_STORE_MAX_ENTRY_BYTES=1024)

    report = call(monkeypatch, capsys, {"texts": [body()]})

    assert report["changed"] == 0
    assert report["texts"][0] == body()


def test_the_batch_is_mapped_by_position(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path)
    long_text = body()

    report = call(monkeypatch, capsys, {"texts": ["small", long_text, 5]})

    assert report["changed"] == 1
    assert len(report["texts"]) == 3
    assert report["texts"][0] == "small"
    assert NOTICE in report["texts"][1]
    assert report["texts"][2] == 5


def test_the_plugin_declares_the_request_hook():
    source = (ROOT / "opencode_plugin.js").read_text(encoding="utf-8")

    assert '"experimental.chat.messages.transform"' in source
    assert '"tool.execute.after"' in source
    assert "shorten-results" in source
    # The hook must touch the result string and nothing else in the part.
    assert "targets[index].set(next)" in source
    assert "messages: descriptors" in source


def test_an_unreadable_payload_is_an_error(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))

    assert cli.main(["shorten-results"]) == 1
    assert "cannot read the request" in capsys.readouterr().err.lower()


def test_the_rendered_plugin_gives_the_prompt_stage_its_own_floor():
    """The tool stage shrinks a result below its own floor, so the prompt stage
    cannot share that floor: it would never see a result large enough."""
    source = (ROOT / "opencode_plugin.js").read_text(encoding="utf-8")
    assert "SUTRA_PROMPT_MAX_BYTES" in source
    assert source.count("promptThresholdBytes()") == 3
    assert "<= promptThresholdBytes()) continue" in source
    assert "return thresholdBytes()" not in source.split("function promptThresholdBytes()", 1)[1].split("}", 1)[0]
    assert re.search(r"<= thresholdBytes\(\)\) (return|continue)", source)



def marked(size: int, recovery_id: str) -> str:
    marker = (f'[sutra: partial · 9,000 bytes elided (output) · '
              f'retrieve: sutra_restore(id="{recovery_id}", mode="bytes")]')
    filler = "line of tool output that the model has already read\n" * 64
    text = f"{marker}\n{filler}"
    while len(text) < size:
        text += filler
    return text


def payload_for(texts, messages, **env):
    return {"texts": texts, "messages": messages, "session_id": "s1"}


def test_keep_last_never_rewrites_recent_messages(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_KEEP_LAST=2,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512)
    old = body()
    recent = body()
    report = call(monkeypatch, capsys, payload_for(
        [old, recent],
        [
            {"role": "assistant", "items": [{"type": "result", "index": 0}]},
            {"role": "assistant", "items": [{"type": "text", "text": "working"}]},
            {"role": "assistant", "items": [{"type": "result", "index": 1}]},
            {"role": "user", "items": [{"type": "text", "text": "continue"}]},
        ],
    ))
    assert report["changed"] == 1
    assert NOTICE in report["texts"][0]
    assert report["texts"][1] == recent


def test_min_request_bytes_floor_leaves_the_batch_alone(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_MIN_REQUEST_BYTES=10**9,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512)
    original = body()
    report = call(monkeypatch, capsys, payload_for(
        [original],
        [{"role": "assistant", "items": [{"type": "result", "index": 0}]},
         {"role": "user", "items": [{"type": "text", "text": "recent"}]}],
    ))
    assert report["changed"] == 0
    assert report["texts"][0] == original


def test_min_saving_percent_refuses_a_small_win(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_KEEP_LAST=1,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512,
                SUTRA_PROMPT_MIN_SAVING_PERCENT=25)
    original = body()
    huge_context = "context without markers " * 20_000
    payload = payload_for(
        [original],
        [{"role": "assistant", "items": [{"type": "result", "index": 0}]},
         {"role": "user", "items": [{"type": "text", "text": huge_context}]}],
    )
    refused = call(monkeypatch, capsys, payload)
    assert refused["changed"] == 0
    assert refused["texts"][0] == original

    monkeypatch.setenv("SUTRA_PROMPT_MIN_SAVING_PERCENT", "1")
    accepted = call(monkeypatch, capsys, payload)
    assert accepted["changed"] == 1
    assert NOTICE in accepted["texts"][0]


def test_a_result_a_later_message_cites_is_protected(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_KEEP_LAST=1,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512)
    cited = marked(20_000, "aaaa1111")
    uncited = marked(20_000, "bbbb2222")
    report = call(monkeypatch, capsys, payload_for(
        [cited, uncited],
        [
            {"role": "assistant", "items": [{"type": "result", "index": 0}]},
            {"role": "assistant", "items": [{"type": "result", "index": 1}]},
            {"role": "assistant", "items": [
                {"type": "text", "text": "The earlier read of id=aaaa1111 is still relevant."}]},
            {"role": "user", "items": [{"type": "text", "text": "continue"}]},
        ],
    ))
    assert report["changed"] == 1
    assert report["texts"][0] == cited, "a cited result is mandatory"
    assert NOTICE in report["texts"][1]
    assert 'id="bbbb2222"' in report["texts"][1]


def test_duplicate_results_collapse_onto_the_first_copy(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_KEEP_LAST=1,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512)
    original = body()
    report = call(monkeypatch, capsys, payload_for(
        [original, original],
        [
            {"role": "assistant", "items": [{"type": "result", "index": 0}]},
            {"role": "assistant", "items": [{"type": "result", "index": 1}]},
            {"role": "user", "items": [{"type": "text", "text": "continue"}]},
        ],
    ))
    assert report["changed"] == 2
    first, repeated = report["texts"]
    assert NOTICE in first
    first_id = ID.findall(first)[0]
    assert "repeated result" in repeated
    assert first_id in repeated
    assert len(repeated) < 1024


def test_prompt_env_zero_disables_an_active_mode(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT="0",
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512)
    original = body()
    report = call(monkeypatch, capsys, payload_for(
        [original],
        [{"role": "assistant", "items": [{"type": "result", "index": 0}]},
         {"role": "user", "items": [{"type": "text", "text": "continue"}]}],
    ))
    assert report["changed"] == 0
    assert report["texts"][0] == original


def test_helper_matches_prompt_prepare_on_an_equivalent_conversation(monkeypatch, capsys, tmp_path):
    prompt = plugin_module("prompt")
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_KEEP_LAST=2,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512,
                SUTRA_PROMPT_MIN_SAVING_PERCENT=0)
    first = marked(20_000, "aaaa1111")
    second = marked(20_000, "bbbb2222")
    descriptors = [
        {"role": "assistant", "items": [
            {"type": "text", "text": "Reading the output."},
            {"type": "result", "index": 0},
        ]},
        {"role": "assistant", "items": [
            {"type": "text", "text": "Reading id=aaaa1111 once more."},
            {"type": "result", "index": 1},
        ]},
        {"role": "assistant", "items": [{"type": "text", "text": "step"}]},
        {"role": "user", "items": [{"type": "text", "text": "continue"}]},
    ]
    texts = [first, second]
    report = call(monkeypatch, capsys, payload_for(texts, descriptors))

    synthetic = {"messages": []}
    for message in descriptors:
        for item in message["items"]:
            if item["type"] == "text":
                synthetic["messages"].append({
                    "role": message["role"], "content": item["text"]})
            else:
                synthetic["messages"].append({
                    "role": "tool", "content": texts[item["index"]]})
    decision = prompt.prepare(
        synthetic,
        keep_last=2,
        min_message_bytes=512,
        min_request_bytes=0,
        max_messages=8,
        head_bytes=1536,
        tail_bytes=768,
        min_saving_percent=0,
    )
    assert decision.changed
    expected = [item["content"] for item in decision.request["messages"]
                if item.get("role") == "tool"]
    assert report["texts"] == expected
    assert report["changed"] == sum(1 for before, after in zip(texts, expected)
                                    if before != after)



def test_min_message_bytes_floor_leaves_a_small_result_alone(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_MIN_MESSAGE_BYTES=20_000)
    small = TRACEBACK * 80
    assert len(small) < 20_000
    report = call(monkeypatch, capsys, payload_for(
        [small],
        [{"role": "assistant", "items": [{"type": "result", "index": 0}]},
         {"role": "user", "items": [{"type": "text", "text": "continue"}]}],
    ))
    assert report["changed"] == 0
    assert report["texts"][0] == small


def test_a_result_a_later_message_names_by_a_distinctive_token_is_protected(
        monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path, SUTRA_PROMPT_KEEP_LAST=1,
                SUTRA_PROMPT_MIN_MESSAGE_BYTES=512)
    protected = marked(20_000, "aaaa1111") + "\nsrc/deep/module.py:1: evidence"
    unprotected = marked(20_000, "bbbb2222")
    report = call(monkeypatch, capsys, payload_for(
        [protected, unprotected],
        [
            {"role": "assistant", "items": [{"type": "result", "index": 0}]},
            {"role": "assistant", "items": [{"type": "result", "index": 1}]},
            {"role": "assistant", "items": [
                {"type": "text", "text": "see src/deep/module.py for the cause"}]},
            {"role": "user", "items": [{"type": "text", "text": "continue"}]},
        ],
    ))
    assert report["changed"] == 1
    assert report["texts"][0] == protected, "a later message depends on this token"
    assert NOTICE in report["texts"][1]


def test_a_rewrite_is_recorded_in_the_request_log(monkeypatch, capsys, tmp_path):
    stats = tmp_path / "custom-stats.jsonl"
    environment(monkeypatch, tmp_path, SUTRA_MODE="aggressive",
                SUTRA_STATS_FILE=str(stats))
    before = metrics.snapshot()["prompt"]
    original = body()

    report = call(
        monkeypatch, capsys,
        {"texts": [original], "session_id": "payload-session"},
        argv=["--session", "cli-session"],
    )

    assert report["changed"] == 1
    assert NOTICE in report["texts"][0]
    log_path = metrics.request_log_path(str(stats))
    assert log_path == str(tmp_path / "custom-stats-request.jsonl")
    with open(log_path, encoding="utf-8") as handle:
        records = [json.loads(line) for line in handle if line.strip()]
    assert len(records) == 1
    record = records[0]
    assert record["mode"] == "aggressive"
    assert record["session"] == "cli-session"
    assert record["before"] > record["after"] > 0
    assert record["saved"] == record["before"] - record["after"]

    after = metrics.snapshot()["prompt"]
    mode_before = before["by_mode"].get(
        "aggressive", {"requests": 0, "rewritten": 0, "saved_bytes": 0})
    mode_after = after["by_mode"]["aggressive"]
    assert after["requests"] - before["requests"] == 1
    assert after["rewritten"] - before["rewritten"] == 1
    assert after["unchanged"] == before["unchanged"]
    assert after["saved_bytes"] - before["saved_bytes"] == record["saved"]
    assert mode_after["requests"] - mode_before["requests"] == 1
    assert mode_after["rewritten"] - mode_before["rewritten"] == 1
    assert mode_after["saved_bytes"] - mode_before["saved_bytes"] == record["saved"]


def test_a_noop_request_counts_but_writes_no_log_row(monkeypatch, capsys, tmp_path):
    stats = tmp_path / "custom-stats.jsonl"
    environment(monkeypatch, tmp_path, SUTRA_STATS_FILE=str(stats))
    before = metrics.snapshot()["prompt"]

    report = call(monkeypatch, capsys, {"texts": ["a short result"], "session_id": "s1"})

    assert report == {"texts": ["a short result"], "changed": 0}
    after = metrics.snapshot()["prompt"]
    assert after["requests"] - before["requests"] == 1
    assert after["unchanged"] - before["unchanged"] == 1
    assert after["rewritten"] == before["rewritten"]
    assert after["saved_bytes"] == before["saved_bytes"]
    assert not os.path.exists(metrics.request_log_path(str(stats)))


def test_a_refused_retention_counts_but_writes_no_log_row(
        monkeypatch, capsys, tmp_path):
    stats = tmp_path / "custom-stats.jsonl"
    environment(monkeypatch, tmp_path, SUTRA_STATS_FILE=str(stats),
                SUTRA_STORE_MAX_ENTRY_BYTES=1024)
    before = metrics.snapshot()["prompt"]

    report = call(monkeypatch, capsys, {"texts": [body()], "session_id": "s1"})

    assert report == {"texts": [body()], "changed": 0}
    after = metrics.snapshot()["prompt"]
    assert after["requests"] - before["requests"] == 1
    assert after["unchanged"] - before["unchanged"] == 1
    assert after["rewritten"] == before["rewritten"]
    assert not os.path.exists(metrics.request_log_path(str(stats)))


def test_the_stdout_contract_stays_texts_and_changed(monkeypatch, capsys, tmp_path):
    environment(monkeypatch, tmp_path)
    original = body()
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"texts": [original], "session_id": "s1"})))

    assert cli.main(["shorten-results"]) == 0
    raw = capsys.readouterr().out
    decoded = json.loads(raw)
    assert set(decoded) == {"texts", "changed"}
    assert decoded["changed"] == 1
    assert NOTICE in decoded["texts"][0]
    assert raw == json.dumps({"texts": decoded["texts"], "changed": 1}) + "\n"


def test_a_log_write_failure_does_not_break_the_response(
        monkeypatch, capsys, tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    environment(monkeypatch, tmp_path, SUTRA_STATS_FILE=str(blocker / "stats.jsonl"))
    before = metrics.snapshot()["prompt"]

    report = call(monkeypatch, capsys, {"texts": [body()], "session_id": "s1"})

    assert report["changed"] == 1
    assert NOTICE in report["texts"][0]
    after = metrics.snapshot()["prompt"]
    assert after["requests"] - before["requests"] == 1
    assert after["rewritten"] - before["rewritten"] == 1
