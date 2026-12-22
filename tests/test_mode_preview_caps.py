"""Mode-specific result preview budgets shrink plain text safely."""

from __future__ import annotations

import json

from conftest import load_plugin, plugin_module

load_plugin()
config = plugin_module("config")
core = plugin_module("core")
recovery = plugin_module("recovery")
store_module = plugin_module("store")


def _configure(monkeypatch, tmp_path, mode: str) -> config.Config:
    monkeypatch.setenv("SUTRA_MODE", mode)
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    monkeypatch.setenv("SUTRA_TELEMETRY", "0")
    monkeypatch.setenv("SUTRA_REPLAY", "0")
    return config.resolve()


def _plain_text() -> str:
    return "\n".join(
        f"Paragraph {index:04d} carries a distinct phrase about item {index * 37}."
        for index in range(700)
    )


def test_plain_text_preview_tightens_by_mode_and_restores_exact(
        tmp_path, monkeypatch):
    payload = _plain_text()
    assert len(payload.encode("utf-8")) > 24_576
    off_cfg = _configure(monkeypatch, tmp_path / "off", "off")
    assert off_cfg.enabled is False
    off_outcome = core.process_text(
        payload, cfg=off_cfg, tool_name="read_file", session_id="preview-off")
    assert off_outcome.output == payload
    assert off_outcome.changed is False
    assert off_outcome.marker is False
    assert off_outcome.id is None
    assert not (tmp_path / "off" / "store").exists()
    assert not (tmp_path / "off" / "stats.jsonl").exists()

    sizes = {}
    for mode in ("balanced", "aggressive", "beast"):
        cfg = _configure(monkeypatch, tmp_path / mode, mode)
        session_id = f"preview-{mode}"
        outcome = core.process_text(
            payload, cfg=cfg, tool_name="read_file", session_id=session_id)
        assert outcome.changed
        assert outcome.id and outcome.id in outcome.output
        out_bytes = len(outcome.output.encode("utf-8"))
        assert out_bytes < len(payload.encode("utf-8"))
        assert out_bytes <= cfg.head_bytes + cfg.tail_bytes + 1_024
        sizes[mode] = out_bytes
        handle = store_module.Store(
            store_module.StoreConfig.from_config(cfg))
        restored = recovery.restore(
            {"id": outcome.id, "mode": "full", "max_bytes": 65_536},
            store=handle, session_id=session_id)
        parsed = json.loads(restored) if isinstance(restored, str) else restored
        assert parsed["status"] == "ok"
        assert parsed["content"] == payload
    assert sizes["balanced"] > sizes["aggressive"] > sizes["beast"]


def test_protected_diff_and_json_survive_mode_preview_budgets(
        tmp_path, monkeypatch):
    diff = (
        "diff --git a/src/job.ts b/src/job.ts\n"
        "--- a/src/job.ts\n"
        "+++ b/src/job.ts\n"
        "@@ -12,7 +12,7 @@\n"
        + "+const retries = backoff.next(3)\n"
        "-const retries = 0\n" * 900
    )
    document = [{"id": index, "value": f"value-{index}"} for index in range(900)]
    json_text = json.dumps(document)
    assert len(diff.encode("utf-8")) > 24_576
    assert len(json_text.encode("utf-8")) > 24_576
    for mode in ("balanced", "aggressive", "beast"):
        cfg = _configure(monkeypatch, tmp_path / mode, mode)
        diff_out = core.process_text(
            diff, cfg=cfg, tool_name="bash", session_id=f"diff-{mode}")
        assert diff_out.output == diff
        assert diff_out.changed is False
        json_out = core.process_text(
            json_text, cfg=cfg, tool_name="read_file",
            session_id=f"json-{mode}")
        assert json.loads(json_out.output) == document
