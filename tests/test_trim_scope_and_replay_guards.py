"""Two fail-closed guarantees the trimming pipeline owes its callers.

1. Trimming a request must never rewrite the words a human typed. An Anthropic
   user message can carry a ``tool_result`` block and ordinary text in the same
   content list; only the result is payload. The earlier code treated the whole
   message as a result, so a long user instruction that happened to contain a
   recovery marker could be elided along with the tool output.

2. A verification-shaped tool is never answered from a record. Results are
   reusable only when re-reading them could not change the verdict the call is
   supposed to earn; tests, linters and scanners exist to observe the current
   state, so replaying one silently falsifies the run.
"""

from __future__ import annotations

from conftest import plugin_module

prompt = plugin_module("prompt")

MARKER = ('[sutra: partial · 43,000 bytes elided (output) · '
          'retrieve: sutra_restore(id="deadbeef", mode="bytes")]')

USER_TEXT = (
    "Please keep this instruction verbatim: run the full suite twice, then\n"
    "compare the two summaries and never drop this paragraph.\n"
) * 400


def payload(size: int = 20_000) -> str:
    """A tool payload that carries a recovery marker and is worth trimming."""
    filler = "line of tool output that the model has already read\n" * 64
    text = f"{MARKER}\n{filler}"
    while len(text) < size:
        text += filler
    return text


def mixed_request() -> list[dict]:
    """One user message carrying both a tool result and the user's own words."""
    messages: list[dict] = [
        {"role": "system", "content": "You are a coding agent."},
        {"role": "user", "content": "Fix the failing test."},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "c1", "content": payload()},
            {"type": "text", "text": USER_TEXT},
        ]},
    ]
    for index in range(6):
        messages.append({"role": "assistant", "content": f"step {index}"})
    return messages


def test_user_text_beside_a_tool_result_is_never_rewritten():
    def retain(text: str) -> str:
        return MARKER.replace("deadbeef", "cafebabe")

    messages = mixed_request()
    decision = prompt.prepare({"messages": messages}, retain=retain)

    assert decision.changed, "the tool result is still recoverable and trimmed"
    blocks = decision.request["messages"][3]["content"]
    assert blocks[1] == {"type": "text", "text": USER_TEXT}
    assert blocks[0]["content"] != payload(), "the result itself was trimmed"


def test_a_tool_message_still_has_its_payload_trimmed():
    """The guard above must not cost the savings a dedicated tool message earns."""
    messages = mixed_request()
    messages[3] = {"role": "tool", "tool_call_id": "c1",
                   "content": [{"type": "text", "text": payload(200_000)}]}
    decision = prompt.prepare({"messages": messages})

    assert decision.changed
    trimmed = decision.request["messages"][3]["content"][0]["text"]
    assert "request copy" in trimmed
    assert len(trimmed.encode()) < 20_000


def test_a_list_shaped_responses_output_is_still_trimmed():
    """The user-text guard belongs to one shape: an ``input`` result is payload."""
    request = {
        "model": "m",
        "input": [
            {"type": "function_call_output", "call_id": "c1",
             "output": [{"type": "input_text", "text": payload(200_000)}]},
            {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "done"}]},
        ],
    }
    decision = prompt.prepare(request, keep_last=1, min_request_bytes=0,
                              min_message_bytes=0)

    assert decision.changed, "a list-shaped tool output is not user text"
    trimmed = decision.request["input"][0]["output"][0]["text"]
    assert "request copy" in trimmed
    assert len(trimmed.encode()) < 20_000


def test_a_read_tool_that_names_a_check_is_not_reusable():
    from sutra import calls

    assert calls.reusable("read_file") is True
    assert calls.reusable("read_lint") is False, "a linter observes current state"
    assert calls.reusable("grep_scan") is False
    assert calls.reusable("inspect_verify") is False
