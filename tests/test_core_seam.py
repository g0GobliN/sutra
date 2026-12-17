"""The host-agnostic seam: one outcome, one process path, one restore call.

These are seam-level tests. Host translation is proved separately by
``test_claude_code_hook.py`` (hook protocol) and the existing Hermes/CLI/MCP
tests.
"""

import json
import os
import re
import subprocess
import sys

ID_RE = re.compile(r"id=(su_[0-9a-f]{32})")


def big():
    lines = [f"build line {i} nominal" for i in range(3000)]
    lines[1500] = "CLUE: seam-token-3M"
    return "\n".join(lines)


def test_outcome_reports_the_shared_contract_fields(sutra):
    outcome = sutra.process_text(big(), tool_name="terminal")
    assert outcome.changed is True
    assert outcome.marker is True
    assert outcome.id and ID_RE.fullmatch(f"id={outcome.id}")
    assert outcome.original_bytes > outcome.compressed_bytes
    assert "CLUE: seam-token-3M" not in outcome.output

    restored = json.loads(sutra.restore(
        {"id": outcome.id, "mode": "search", "query": "seam-token-3M", "context": 1}))
    assert restored["status"] == "ok"
    assert "seam-token-3M" in restored["content"]


def test_outcome_json_is_the_cli_mcp_contract(sutra):
    outcome = sutra.process_text(big(), tool_name="terminal")
    payload = sutra.outcome_json(outcome)
    assert set(payload) == {
        "schema_version", "changed", "output", "marker", "id",
        "original_bytes", "compressed_bytes"}
    assert payload["output"] == outcome.output
    assert payload["id"] == outcome.id
    assert payload["changed"] is True and payload["marker"] is True


def test_the_payload_states_its_schema_version_first(sutra):
    """A consumer decides what it holds before it reads a single field."""
    payload = sutra.outcome_json(sutra.process_text(big(), tool_name="terminal"))
    assert next(iter(payload)) == "schema_version"
    assert payload["schema_version"] == sutra.core.OUTCOME_SCHEMA_VERSION


def test_process_text_never_raises_and_returns_the_original(sutra, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("compressor down")

    monkeypatch.setattr(sutra.engine, "_compress_impl", boom)
    text = big()
    outcome = sutra.process_text(text)
    assert outcome.changed is False
    assert outcome.output == text
    assert outcome.original_bytes == outcome.compressed_bytes


def test_unencodable_text_is_never_replaced(sutra):
    """A lone surrogate must not become ``?`` or raise through the seam.

    JSON clients can send ``\\ud800``. Encoding that with ``errors="replace"``
    invented a different character and, for a small string, a fallback byte
    count raised ``UnicodeEncodeError`` out of ``process_text``.
    """
    for text in ("small\ud800 output", "head\ud800" + "x" * 30_000):
        outcome = sutra.process_text(text)
        assert outcome.output == text
        assert outcome.changed is False
        assert outcome.marker is False
        assert outcome.id is None
        assert outcome.original_bytes == outcome.compressed_bytes == 0

        direct, stats = sutra.compress(text)
        assert direct == text
        assert stats["changed"] is False
        assert stats["rule"] == "invalid-utf8-kept"


def test_process_result_bypasses_evidence_tools_by_name_and_namespace(sutra):
    payload = {"output": big()}
    for name in ("sutra_restore", "mcp__sutra__sutra_restore", "sutra_compress"):
        assert sutra.process_result(payload, tool_name=name) is payload, name
        assert sutra.should_bypass(name) is True


def test_process_text_honours_disabled_and_evidence_bypass(sutra, monkeypatch):
    text = big()
    monkeypatch.setenv("SUTRA_ENABLED", "0")
    outcome = sutra.process_text(text, tool_name="Bash")
    assert outcome.changed is False and outcome.output == text
    monkeypatch.delenv("SUTRA_ENABLED")
    for name in ("sutra_restore", "mcp__sutra__sutra_restore", "sutra_compress"):
        outcome = sutra.process_text(text, tool_name=name)
        assert outcome.changed is False and outcome.output == text, name


def test_process_result_preserves_identity_when_nothing_changes(sutra):
    small = "tiny output"
    assert sutra.process_result(small, tool_name="Bash") == small
    payload = {"output": "small", "exit_code": 1}
    assert sutra.process_result(payload, tool_name="Bash") is payload
    weird = ["a", "b"]
    assert sutra.process_result(weird, tool_name="Bash") is weird


def test_process_result_keeps_the_dict_shape_and_compresses_only_text(sutra):
    payload = {"stdout": big(), "stderr": "", "exit_code": 1, "ok": True}
    out = sutra.process_result(payload, tool_name="Bash")
    assert isinstance(out, dict)
    assert out["exit_code"] == 1 and out["ok"] is True and out["stderr"] == ""
    assert "[sutra:" in out["stdout"]
    assert "CLUE: seam-token-3M" not in out["stdout"]


def test_process_result_reaches_a_nested_read_result(sutra):
    """A Claude Code Read result carries its text one level down."""
    payload = {"type": "text", "file": {
        "filePath": "/app/big.txt", "content": big(),
        "numLines": 3000, "startLine": 1, "totalLines": 3000}}
    out = sutra.process_result(payload, tool_name="Read")
    assert out is not payload
    assert sorted(out) == ["file", "type"] and out["type"] == "text"
    assert sorted(out["file"]) == [
        "content", "filePath", "numLines", "startLine", "totalLines"]
    assert out["file"]["filePath"] == "/app/big.txt"
    assert out["file"]["numLines"] == 3000 and out["file"]["totalLines"] == 3000
    assert "[sutra:" in out["file"]["content"]
    assert "CLUE: seam-token-3M" not in out["file"]["content"]
    assert payload["file"]["content"] == big()
    weird = {"weird": {"content": big()}}
    assert sutra.process_result(weird, tool_name="Read") == weird


def test_disabled_returns_the_same_object(sutra, monkeypatch):
    monkeypatch.setenv("SUTRA_ENABLED", "0")
    payload = {"output": big()}
    assert sutra.process_result(payload) is payload


def test_recovery_tool_is_never_recompressed_by_the_middleware(sutra):
    result = {"output": big()}
    assert sutra.tool_execution(
        next_call=lambda args: result, tool_name="sutra_restore", args={}) is result


def test_loader_is_shared_by_the_standalone_adapters():
    """The three transports must not carry three copies of the load path."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("sutra-cli.py", "sutra-mcp-server.py", "sutra-claude-code-hook.py"):
        source = open(os.path.join(root, "scripts", name), encoding="utf-8").read()
        assert "from _sutra import load_sutra" in source, name
        assert "importlib.util" not in source, name


def test_the_runner_handover_keeps_the_shared_loader_importable():
    """`sutra compress` reaches the script through runpy, not a direct run.

    Direct execution puts ``scripts/`` on ``sys.path``; ``runpy.run_path`` does
    not. The handover in ``runner.run_script`` is what keeps
    ``from _sutra import load_sutra`` working for the installed console
    commands, so run the real handover from a directory where only the package
    root is importable.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys\n"
        "sys.path.insert(0, '.')\n"  # the package root, never scripts/
        "import runner\n"
        "sys.exit(runner.run_script('sutra-cli.py', ['config'], missing='missing'))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=root,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["enabled"] is True


def test_compression_stats_is_typed_but_dict_like(sutra):
    out, stats = sutra.compress("small output")
    assert type(stats).__name__ == "CompressionStats"
    # the seam and telemetry both import from core; the same type
    assert sutra.engine.CompressionStats is sutra.core.CompressionStats
    assert stats["rule"] == "none"            # mapping reads still work
    assert stats["changed"] is False
    assert stats.get("rule") == "none"
    assert stats.get("absent", "fallback") == "fallback"
    assert "rule" in stats and "absent" not in stats
    assert dict(stats)["changed"] is False
    assert stats.as_dict()["original_bytes"] == len("small output".encode("utf-8"))


def test_core_exports_the_adaptive_budget_structures(sutra):
    assert sutra.core.Limits is sutra.engine.Limits
    limits = sutra.core.Limits(max_bytes=100, head_bytes=60, tail_bytes=40)
    assert (limits.max_bytes, limits.head_bytes, limits.tail_bytes) == (100, 60, 40)


def test_budget_contract_reports_exceeded_bytes_and_tokens(sutra):
    limits = sutra.core.Limits(max_bytes=100, head_bytes=60, tail_bytes=40)
    over = sutra.core.budget_contract(
        original_bytes=1000, compressed_bytes=150, limits=limits)
    assert over.satisfied is False
    assert over.exceeded_by == 50
    assert over.token_estimate is None and over.token_budget is None

    fits = sutra.core.budget_contract(
        original_bytes=1000, compressed_bytes=90, limits=limits)
    assert fits.satisfied is True
    assert fits.exceeded_by == 0

    tokens_over = sutra.core.budget_contract(
        original_bytes=100, compressed_bytes=50, limits=limits,
        token_estimate=50, token_budget=10)
    assert tokens_over.satisfied is False
    assert tokens_over.tokens_exceeded is True


def test_a_rewrite_must_shrink_the_bytes_the_host_would_bill(sutra):
    """The gate prices the marker already; a small net win is still a win."""
    grows = sutra.core._rewrite_grows_bytes
    assert grows(original=2_280, kept=2_400) is True   # larger than the input
    assert grows(original=2_280, kept=2_280) is True   # no change at all
    assert grows(original=2_280, kept=2_200) is False  # 80 bytes saved, kept


def test_a_lossy_rewrite_that_grows_the_bytes_is_refused(
        sutra, tmp_path, monkeypatch):
    """The gate is end to end: a marker that inflates the text is rejected."""
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path))
    body = "".join(f"line {index:04d} payload\n" for index in range(120))
    grown = body + "x" * 500 + ' [sutra: partial · 999 bytes elided · id="su_x"]\n'
    stats = {"changed": True, "original_bytes": len(body.encode("utf-8")),
             "omitted_bytes": 999, "partial": True}
    monkeypatch.setattr(sutra.core.engine, "compress",
                        lambda text, **kwargs: (grown, dict(stats)))
    seen = []
    real = sutra.core._rewrite_grows_bytes

    def spy(original, kept):
        seen.append((original, kept))
        return real(original, kept)

    monkeypatch.setattr(sutra.core, "_rewrite_grows_bytes", spy)
    outcome = sutra.core.process_text(body, tool_name="bash", session_id="probe")
    assert seen == [(len(body.encode("utf-8")), len(grown.encode("utf-8")))]
    assert outcome.changed is False
    assert outcome.output == body
    assert outcome.compressed_bytes == outcome.original_bytes


def test_a_rewrite_that_beats_its_marker_is_kept(sutra, tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path))
    monkeypatch.setenv("SUTRA_MAX_BYTES", "1200")
    text = "".join(f"line {index:04d} payload\n" for index in range(120))
    outcome = sutra.core.process_text(text, tool_name="bash", session_id="probe")
    assert outcome.changed is True
    assert "[sutra:" in outcome.output
    assert outcome.compressed_bytes < outcome.original_bytes


def test_every_kept_rule_has_a_sentence(sutra):
    from sutra import core

    kept = {
        "none", "too-large-kept", "diff-kept", "json-kept", "empty-kept",
        "budget-too-small", "invalid-utf8-kept", "failed-open",
        "recovery-unavailable-kept", "recovery-over-limit-kept",
        "recovery-store-failed-kept", "recovery-marker-cost-kept",
        "recovery-marker-failed-kept",
    }
    missing = sorted(rule for rule in kept if not core._KEPT_REASONS.get(rule))
    assert missing == []
    # One spelling for the failure path, matching the rule the code emits.
    assert "failed-open" in core._KEPT_REASONS
    assert "fail-open" not in core._KEPT_REASONS


def test_a_repeat_reports_reuse_and_the_measured_saving(sutra):
    from sutra import core

    text = "\n".join(f"build line {i} nominal" for i in range(3000))
    first = core.process_text(text, tool_name="bash", session_id="repeat")
    second = core.process_text(text, tool_name="bash", session_id="repeat")

    assert first.changed and first.rule != "reuse"
    assert second.rule == "reuse"
    assert second.saved_bytes == second.original_bytes - second.compressed_bytes
    assert second.saved_bytes > 0
    assert second.duration_ms > 0


def test_a_text_without_a_utf8_representation_names_the_rule(sutra):
    from sutra import core

    outcome = core.process_text("\ud800", tool_name="bash")

    assert outcome.changed is False
    assert outcome.rule == "invalid-utf8-kept"
    assert "UTF-8" in outcome.reason
