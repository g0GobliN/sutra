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
