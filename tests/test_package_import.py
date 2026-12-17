"""The suite must import this checkout, never the installed copy.

Several modules import the package by its distribution name (``sutra``), which
resolves through the editable install to whichever checkout it was installed
from. A worktree would then test another tree and stay green while its own
changes break. ``tests/conftest.py`` pins the name to this checkout; this test
keeps that pin honest.
"""

from __future__ import annotations

from pathlib import Path

import sutra


def test_sutra_resolves_to_this_checkout() -> None:
    root = Path(__file__).resolve().parent.parent
    assert Path(sutra.__file__).resolve() == (root / "__init__.py").resolve()


def test_submodule_imports_come_from_this_checkout() -> None:
    from sutra import calls

    root = Path(__file__).resolve().parent.parent
    assert Path(calls.__file__).resolve() == (root / "calls.py").resolve()
