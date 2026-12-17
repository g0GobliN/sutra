"""Shared test setup: isolated Hermes home, and a loader for the plugin package.

The repository root *is* the plugin (``plugin.yaml`` + ``__init__.py``), so the
package is loaded by path with a package spec: that is what lets ``__init__``
import ``.engine``, ``.store`` and ``.recovery`` exactly as Hermes loads it.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_MODULE_NAME = "sutra_plugin"

_SUTRA_ENV = (
    "SUTRA_ENABLED",
    "SUTRA_MAX_BYTES",
    "SUTRA_HEAD_BYTES",
    "SUTRA_TAIL_BYTES",
    "SUTRA_MAX_TOKENS",
    "SUTRA_TOKENIZER",
    "SUTRA_JSON_ITEMS",
    "SUTRA_STATS_FILE",
    "SUTRA_STATS_MAX_BYTES",
    "SUTRA_STORE",
    "SUTRA_STORE_DIR",
    "SUTRA_STORE_TTL_HOURS",
    "SUTRA_STORE_MAX_BYTES",
    "SUTRA_STORE_MAX_ENTRY_BYTES",
    "SUTRA_STORE_MAX_ENTRIES",
    "SUTRA_RECOVERY_MAX_BYTES",
    "SUTRA_RECOVERY_MAX_MATCHES",
    "SUTRA_RESTORE_UNSCOPED",
    "SUTRA_POLICY",
    "SUTRA_REUSE",
    "SUTRA_REUSE_MIN_BYTES",
    "SUTRA_MODE",
    "SUTRA_IMPACT", "SUTRA_IMPACT_DIR", "SUTRA_IMPACT_HOSTS",
    "SUTRA_MODE_FILE",
    "SUTRA_SEARCH",
    "SUTRA_SEARCH_PASSES",
    "SUTRA_SEARCH_BUDGET_MS",
    "SUTRA_LANGUAGE",
    "SUTRA_REPLAY",
    "SUTRA_REPLAY_FILE",
    "SUTRA_SEARCH_OVERHEAD",
    "SUTRA_PROMPT",
    "SUTRA_PROMPT_KEEP_LAST",
    "SUTRA_PROMPT_MIN_MESSAGE_BYTES",
    "SUTRA_PROMPT_MIN_REQUEST_BYTES",
    "SUTRA_PROMPT_MIN_SAVING_PERCENT",
    "SUTRA_PROMPT_MAX_MESSAGES",
    "SUTRA_PROMPT_STORE_HOST",
    "SUTRA_PROMPT_PREVIEW",
    "SUTRA_REPLAY_TTL_SECONDS",
    "SUTRA_REPLAY_MAX_ENTRIES",
    "SUTRA_REPLAY_MAX_RESULT_BYTES",
    "SUTRA_CACHE_TTL_SECONDS",
    "SUTRA_CACHE_MAX_ENTRIES",
    "SUTRA_CACHE_MAX_BYTES",
)


def load_plugin():
    """Import the plugin as a package, once per interpreter."""
    if _MODULE_NAME in sys.modules:
        return sys.modules[_MODULE_NAME]
    spec = importlib.util.spec_from_file_location(
        _MODULE_NAME, ROOT / "__init__.py",
        submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def plugin_module(name: str):
    """A submodule of the plugin package, imported the way the package imports it."""
    return importlib.import_module(f"{load_plugin().__name__}.{name}")


def expose_package(destination: Path) -> Path:
    """Make the checkout importable as ``sutra`` at ``destination``.

    The repository root *is* the package, so hosts that run a separate
    interpreter need it on ``PYTHONPATH`` under the import name. A symlink is
    the cheapest way to do that, but Windows without Developer Mode or an
    elevated shell cannot create one (``WinError 1314``). Fall back to a
    filtered copy so these tests still run there instead of erroring at setup.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        destination.symlink_to(ROOT, target_is_directory=True)
        return destination
    except (OSError, NotImplementedError):
        shutil.copytree(
            ROOT, destination,
            ignore=shutil.ignore_patterns(
                ".git", ".venv", "venv", "__pycache__", "build", "dist",
                ".pytest_cache", ".ruff_cache"),
        )
        return destination


def symlink_supported() -> bool:
    """True when this account can create symlinks."""
    global _SYMLINK_SUPPORTED
    if _SYMLINK_SUPPORTED is None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            link = Path(tmp) / "link"
            try:
                link.symlink_to(target, target_is_directory=True)
                _SYMLINK_SUPPORTED = link.is_symlink()
            except (OSError, NotImplementedError):
                _SYMLINK_SUPPORTED = False
    return _SYMLINK_SUPPORTED


_SYMLINK_SUPPORTED: bool | None = None


def _alias_root_package_for_pytest() -> None:
    """Make the repository root's package importable under the name pytest derives.

    pytest >= 9 imports every ancestor package's ``__init__.py`` when setting
    up a test, and derives that import's module name from the directory names
    on disk. The repository root *is* the plugin package (the Hermes loader
    requires it), so a checkout whose directory name is not a valid module
    name — GitHub tarballs and zip archives extract to ``sutra-main`` — fails
    that import and errors every test in the suite. Registering the
    already-loaded plugin under the derived name makes the import resolve to
    the real module instead. In identifier-named checkouts this registers a
    harmless alias.
    """
    parts = []
    current = ROOT
    while (current / "__init__.py").is_file():
        parts.append(current.name)
        current = current.parent
    if not parts:
        return
    module = load_plugin()
    # Identifier-named checkouts: pytest resolves the root package to its
    # dotted directory name ("sutra"). Non-identifier checkouts: resolution
    # fails and pytest's fallback imports the file under the literal name
    # "__init__". Register both so either path finds the real module.
    sys.modules.setdefault(".".join(reversed(parts)), module)
    sys.modules.setdefault("__init__", module)
    # Tests import the package by its distribution name ("sutra"). The derived
    # name above is the checkout directory, which is not "sutra", so without
    # this alias those imports resolve to the editable install and the suite
    # silently exercises a different checkout. Rebind only when the module
    # currently registered is not this checkout.
    installed = sys.modules.get("sutra")
    if installed is None or not str(getattr(installed, "__file__", "")).startswith(str(ROOT)):
        sys.modules["sutra"] = module


_alias_root_package_for_pytest()


@pytest.fixture(scope="session")
def sutra():
    return load_plugin()


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never touch the developer's real ~/.hermes, and never inherit ambient tuning."""
    for name in _SUTRA_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SUTRA_MODE_FILE", str(tmp_path / "mode"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    try:
        plugin_module("cache_state").reset_default_ledger()
    except Exception:
        pass
    yield
    try:
        plugin_module("cache_state").reset_default_ledger()
    except Exception:
        pass


@pytest.fixture()
def requires_symlink():
    """Skip a test whose subject *is* symlink behaviour when the OS refuses."""
    if not symlink_supported():
        pytest.skip("symlinks are not available for this account")


@pytest.fixture()
def hermes_home(tmp_path):
    path = tmp_path / "hermes"
    path.mkdir(parents=True, exist_ok=True)
    return path


def pytest_report_header(config):
    return f"SUTRA plugin under test: {ROOT}"
