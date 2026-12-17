"""The mode benchmark harness stays runnable with the package's lazy imports."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_modes_check_resolves_lazily_imported_submodules() -> None:
    """bench/modes.py must not assume submodules are already in sys.modules."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "bench" / "modes.py"), "--check"],
        capture_output=True, text=True, timeout=120, cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert ("fixtures ready; modes=off, balanced, aggressive, beast"
            in result.stdout)
