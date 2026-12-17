"""The seam a host calls when it owns the result but not the conversation.

A host that invokes a plugin per tool result (DeepSeek Harness does) has no
request to rewrite: the payload is the whole unit of work. These tests pin the
command a host shells out to, its JSON contract, and its refusals.
"""

import io
import json
import re
import sys

ID_RE = re.compile(r"id=(su_[0-9a-f]{32})")


def big():
    lines = [f"build line {i} nominal" for i in range(3000)]
    lines[1500] = "CLUE: hook-token-5K"
    return "\n".join(lines)


def run(payload, monkeypatch, argv=()):
    from sutra import cli

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    code = cli.main(["process-result", *argv])
    text = out.getvalue()
    return code, (json.loads(text) if text.strip() else None)


def test_a_tool_result_is_rewritten_and_marked(sutra, monkeypatch):
    code, report = run({"tool_name": "read_file", "texts": [big()]}, monkeypatch)

    assert code == 0
    assert report["changed"] is True
    output = report["texts"][0]
    assert "[sutra:" in output
    assert "CLUE: hook-token-5K" not in output
    match = ID_RE.search(output)
    assert match, output[:400]

    restored = json.loads(sutra.restore(
        {"id": match.group(1), "mode": "search", "query": "hook-token-5K"}))
    assert restored["status"] == "ok"
    assert "hook-token-5K" in restored["content"]


def test_non_text_entries_pass_through(monkeypatch):
    code, report = run({"tool_name": "read_file", "texts": [None, 4]}, monkeypatch)

    assert code == 0
    assert report == {"texts": [None, 4], "changed": False}


def test_an_evidence_tool_and_a_small_result_are_untouched(sutra, monkeypatch):
    code, report = run(
        {"tool_name": "sutra_restore", "texts": [big()]}, monkeypatch)
    assert code == 0
    assert report == {"texts": [big()], "changed": False}

    code, report = run({"tool_name": "read_file", "texts": ["tiny"]}, monkeypatch)
    assert code == 0
    assert report == {"texts": ["tiny"], "changed": False}


def test_a_payload_without_texts_is_refused(monkeypatch):
    code, _ = run({"tool_name": "read_file"}, monkeypatch)

    assert code == 1


def test_explain_names_the_rule_and_why_a_result_was_kept(sutra, monkeypatch):
    code, report = run({"tool_name": "read_file", "texts": ["short", big()]},
                       monkeypatch, argv=("--explain",))

    assert code == 0
    first, second = report["decisions"]
    assert first["changed"] is False
    assert first["rule"] == "none"
    assert first["reason"] == "no rule rewrote this result"
    assert (first["original_bytes"], first["compressed_bytes"]) == (5, 5)
    assert first["saved_bytes"] == 0 and first["id"] is None
    assert second["changed"] is True
    assert second["rule"] not in {"", "none", "diff-kept"}
    assert second["saved_bytes"] > 0
    assert second["id"].startswith("su_")
    assert isinstance(second["duration_ms"], float)
    assert second["duration_ms"] > 0


def test_explain_says_a_diff_was_preserved(sutra, monkeypatch):
    # Over the balanced payload limit, so the classifier runs and refuses it.
    diff = ("--- a/x.py\n+++ b/x.py\n"
            + "".join(f"-old line {i}\n+new line {i}\n" for i in range(20000)))
    assert len(diff) > 256 * 1024
    code, report = run({"tool_name": "bash", "texts": [diff]}, monkeypatch,
                       argv=("--explain",))

    assert code == 0
    assert report["texts"][0] == diff
    decision = report["decisions"][0]
    assert decision["rule"] == "diff-kept"
    assert "diff" in decision["reason"]
    assert decision["saved_bytes"] == 0


def test_explain_says_a_bypassed_tool_result_was_left_alone(sutra, monkeypatch):
    code, report = run({"tool_name": "sutra_restore", "texts": [big()]},
                       monkeypatch, argv=("--explain",))

    decision = report["decisions"][0]
    assert decision["changed"] is False
    assert decision["rule"] == "bypassed"
    assert "sutra_restore" in decision["reason"]


def test_explain_marks_a_non_text_entry(sutra, monkeypatch):
    code, report = run({"tool_name": "read_file", "texts": [None]}, monkeypatch,
                       argv=("--explain",))

    assert report["decisions"] == [{
        "changed": False,
        "rule": "not-text",
        "reason": "the entry is not a string",
        "original_bytes": 0,
        "compressed_bytes": 0,
        "saved_bytes": 0,
        "id": None,
        "duration_ms": 0.0,
    }]


def test_the_report_carries_no_decisions_unless_asked(sutra, monkeypatch):
    code, report = run({"tool_name": "read_file", "texts": [big()]}, monkeypatch)

    assert set(report) == {"texts", "changed"}
