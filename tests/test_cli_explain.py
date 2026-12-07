"""``sutra explain`` names the core, the pipeline and the paths in use.

The point of the command is to answer "which build is running, what will it do
to my result, and where does the recovery go" without reading the source, so
these tests check the answers rather than the formatting.
"""

from __future__ import annotations

import json
from importlib import util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def cli():
    spec = util.spec_from_file_location(
        "sutra_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import sys

    sys.modules["sutra_plugin"] = module
    import importlib

    return importlib.import_module("sutra_plugin.cli")


def _run(cli, capsys, *argv: str) -> tuple[int, dict]:
    code = cli.main(["explain", *argv, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def _run_command(cli, capsys, *argv: str) -> tuple[int, dict]:
    """Run another subcommand with --json, so the test reads numbers not prose."""
    code = cli.main([*argv, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_architecture_names_the_engine_and_the_bindings(cli, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    code, payload = _run(cli, capsys, "architecture")
    assert code == 0
    assert payload["version"]
    engines = {row["name"]: row for row in payload["engines"]}
    # The Rust crates are optional, so the report says which one is loaded
    # rather than claiming a build that may not be there.
    assert set(engines) == {"scanner", "wording", "patch", "elision"}
    for row in engines.values():
        assert isinstance(row["native"], bool)
        assert row["crate"].startswith("rust/")
    assert payload["python"]["module"]


def test_pipeline_lists_the_stages_in_the_order_they_run(cli, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("SUTRA_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    code, payload = _run(cli, capsys, "pipeline")
    assert code == 0
    stages = [stage["stage"] for stage in payload["stages"]]
    assert stages[0] == "classify"
    assert "elide" in stages
    assert stages[-1] == "render"
    assert payload["mode"] in {"off", "balanced", "aggressive", "beast"}
    assert [row["name"] for row in payload["search"]]


def test_paths_redact_the_home_directory(cli, capsys, tmp_path, monkeypatch):
    # A fake home keeps the test out of the real one while still exercising the
    # redaction branch: a tmp_path store outside $HOME would prove nothing.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / "sutra-test-store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    code, payload = _run(cli, capsys, "paths")
    assert code == 0
    for value in payload.values():
        if isinstance(value, str) and value.startswith(str(home)):
            raise AssertionError(f"a home path leaked: {value}")
    # The store directory is re-derived from the platform default, so the
    # assertion is that the home prefix became `~` on every platform, not that
    # the suffix is what the test set.
    assert payload["store_dir"].startswith("~")
    assert "sutra" in payload["store_dir"]
    # Every configured path is reported, so a missing one cannot hide.
    assert set(payload) == {"store_dir", "stats_path", "replay_path", "ledger_path"}


def test_an_unknown_topic_is_refused(cli, capsys):
    # argparse owns the exit code for a bad choice, as it does for every other
    # subcommand; the point is that it refuses and lists what it accepts.
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["explain", "nothing"])
    assert exit_info.value.code == 2
    assert "architecture" in capsys.readouterr().err


def test_integrations_list_redacts_paths(cli, capsys, monkeypatch):
    monkeypatch.setenv("HOME", "/home/somebody")
    code, payload = _run_command(cli, capsys, "integrations", "list")
    assert code == 0
    names = [row["client"] for row in payload["integrations"]]
    assert "hermes" in names and "dsh" in names
    for row in payload["integrations"]:
        assert isinstance(row["evidence"], list)
        for item in row["evidence"]:
            assert "/home/somebody" not in item
    assert set(payload["integrations"][0]) == {"client", "kind", "automatic", "evidence"}


def test_config_show_redacts_paths(cli, capsys, tmp_path, monkeypatch):
    # A store under the home directory is the only value that proves redaction
    # ran; a tmp_path store would be reported verbatim and prove nothing.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(home / "sutra-test-store"))
    code, payload = _run_command(cli, capsys, "config", "show")
    assert code == 0
    assert payload["mode"] in {"off", "balanced", "aggressive", "beast"}
    assert payload["store_dir"].startswith("~")
    assert "sutra" in payload["store_dir"]


def test_logs_report_sizes_and_never_output(cli, capsys, tmp_path):
    log = tmp_path / "stats.jsonl"
    log.write_text(
        json.dumps({"at": "2026-12-06T10:00:00+0900", "tool": "bash",
                    "rule": "head-tail", "original_bytes": 4096,
                    "compressed_bytes": 1024, "id": "su_" + "a" * 32}) + "\n"
        + "not json\n", encoding="utf-8")
    code, payload = _run_command(cli, capsys, "logs", "--file", str(log))
    assert code == 0
    assert payload["unreadable"] == 1
    record = payload["records"][0]
    assert record["rule"] == "head-tail"
    assert record["original_bytes"] == 4096
    # The log holds sizes and ids, never the tool output itself.
    assert "text" not in record and "output" not in record


def test_logs_report_a_missing_file(cli, capsys, tmp_path):
    code, payload = _run_command(cli, capsys, "logs", "--file",
                                 str(tmp_path / "absent.jsonl"))
    assert code == 1
    assert "cannot read" in payload["error"]


def test_benchmark_reports_and_writes_nothing(cli, capsys, tmp_path, monkeypatch):
    log = tmp_path / "stats.jsonl"
    monkeypatch.setenv("SUTRA_STATS_FILE", str(log))
    code, payload = _run_command(cli, capsys, "benchmark", "--lines", "400",
                                 "--runs", "2")
    assert code == 0
    row = payload["payload"]
    assert row["lines"] == 400
    assert row["original_bytes"] > 0
    assert row["compressed_bytes"] <= row["original_bytes"]
    assert row["p50_ms"] > 0
    assert payload["config"]["mode"] in {"off", "balanced", "aggressive", "beast"}
    # A benchmark must not add rows to the operator's savings log.
    assert not log.exists()


def test_config_show_redacts_and_answers_json_on_a_failure(cli, capsys, monkeypatch):
    def broken():
        raise RuntimeError("no configuration here")

    from importlib import import_module

    monkeypatch.setattr(import_module("sutra_plugin.config"), "resolve", broken)
    code, payload = _run_command(cli, capsys, "config", "show")
    assert code == 1
    assert "no configuration here" in payload["error"]


def test_integrations_never_list_a_client_twice(cli, capsys):
    code, payload = _run_command(cli, capsys, "integrations", "list")
    assert code == 0
    names = [row["client"] for row in payload["integrations"]]
    assert len(names) == len(set(names))
    assert payload["detected"] <= payload["supported"]


def test_a_symlinked_home_is_still_redacted(cli, capsys, tmp_path, monkeypatch):
    real = tmp_path / "real-home"
    link = tmp_path / "link-home"
    real.mkdir()
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.setenv("SUTRA_STORE_DIR", str(real / "work" / ".." / "store"))
    code, payload = _run_command(cli, capsys, "explain", "paths")
    assert code == 0
    for value in payload.values():
        assert str(real) not in str(value)
