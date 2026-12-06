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
    home = str(Path.home())
    # A path under the home directory is the only way to exercise the
    # redaction branch; a tmp_path store would pass even if it did nothing.
    monkeypatch.setenv("SUTRA_STORE_DIR", str(Path.home() / "sutra-test-store"))
    monkeypatch.setenv("SUTRA_STATS_FILE", str(tmp_path / "stats.jsonl"))
    code, payload = _run(cli, capsys, "paths")
    assert code == 0
    for value in payload.values():
        if isinstance(value, str) and value.startswith(home):
            raise AssertionError(f"a home path leaked: {value}")
    assert payload["store_dir"].startswith("~")
    # Every configured path is reported, so a missing one cannot hide.
    assert set(payload) == {"store_dir", "stats_path", "replay_path", "ledger_path"}


def test_an_unknown_topic_is_refused(cli, capsys):
    # argparse owns the exit code for a bad choice, as it does for every other
    # subcommand; the point is that it refuses and lists what it accepts.
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["explain", "nothing"])
    assert exit_info.value.code == 2
    assert "architecture" in capsys.readouterr().err
