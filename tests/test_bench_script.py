"""The benchmark script must stay runnable without building anything."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_help_exits_cleanly() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bench_rust_paths.py"), "--help"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "--runs" in result.stdout


def test_emit_reports_every_workload_in_the_requested_mode() -> None:
    """A run must say which switches it used and keep the row set stable."""
    import importlib.util
    import json
    import os

    spec = importlib.util.spec_from_file_location(
        "_bench_script", ROOT / "scripts" / "bench_rust_paths.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    env = dict(os.environ)
    for name in bench.SWITCHES:
        env[name] = "1"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bench_rust_paths.py"),
         "--emit", "native", "--runs", "1"],
        capture_output=True, text=True, timeout=600, env=env,
    )
    import pytest

    if result.returncode != 0:
        if "No module named" in result.stderr:
            pytest.skip(f"extension build unavailable here: {result.stderr.splitlines()[-1]}")
        raise AssertionError(result.stderr)
    report = json.loads(result.stdout)
    if not report["extensions"]["parser_scanner"]:
        pytest.skip("the parser scanner was not built in this environment")
    assert report["mode"] == "native"
    assert set(report["switches"].values()) == {"1"}
    names = {"engine.compress", "core.process_text", "language.compress_text",
             "parsers_rs.find"}
    for workload, data in report["workloads"].items():
        assert data["bytes"] > 0, workload
        rows = {row["name"]: row for row in data["rows"]}
        assert set(rows) == names, workload
        for row in rows.values():
            assert "p50_ms" in row and "best_ms" in row
        assert rows["parsers_rs.find"]["p50_ms"] is not None, workload
