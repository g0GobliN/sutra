"""The package imports lazily, and every public name still resolves.

A host spawns this package as a subprocess per tool call, so import time is on the
critical path of the product: measured on a 1,400-line payload, `sutra.cli
compress` cost 421 ms end to end while the compression itself cost ~20 ms. This
file pins both halves of the fix — the engine is not built at import, and nothing
that used to import has stopped working.
"""

import importlib
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

HEAVY = (
    "sutra.engine",
    "sutra.orchestrator",
    "sutra.optimize",
    "sutra.parsers",
    "sutra.store",
    "sutra.replay",
    "sutra.recovery",
)


def test_importing_the_package_does_not_build_the_engine():
    """`import sutra` must cost the config, not the whole engine graph.

    Run in a subprocess: this test file's own imports would otherwise have
    already loaded the modules it is asserting are absent.
    """
    probe = (
        "import sys, sutra\n"
        f"heavy = [m for m in {HEAVY!r} if m in sys.modules]\n"
        "print(','.join(heavy))\n"
    )
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, timeout=120, cwd=REPO_ROOT,
                            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    assert result.returncode == 0, result.stderr
    loaded = [name for name in result.stdout.strip().split(",") if name]
    assert loaded == [], f"import sutra pulled in {loaded}"


def test_every_public_name_resolves(sutra):
    """The lazy table must cover exactly what the package advertises."""
    missing = [name for name in sutra.__all__ if not hasattr(sutra, name)]
    assert missing == [], f"public names do not resolve: {missing}"


def test_the_backward_compatible_alias_resolves(sutra):
    # `compress_result` predates the seam extraction and is still exported; it is
    # an alias of `core.process_result`, so a rename there would break it silently.
    assert sutra.compress_result is sutra.core.process_result


def test_a_name_resolves_through_attribute_access_and_from_import(sutra):
    # Attribute access goes through __getattr__.
    assert callable(sutra.process_result)
    assert callable(sutra.compress)

    # `from sutra import X` also works — that is the form every host and adapter
    # uses, and it is the one a lazy table is most likely to break.
    from sutra import process_result as imported

    assert imported is sutra.process_result


def test_a_lazy_name_is_cached_after_the_first_read(sutra):
    # Identity alone proves nothing: a re-import hands back the same function
    # object. Nor does patching `sutra.__getattr__` prove anything — that sets a
    # module global, and a cached name never consults the module hook at all.
    # What does prove it: the name is in the module dict, and a second read does
    # not go through `importlib.import_module`.
    first = sutra.compress
    assert "compress" in vars(sutra), "the resolved name was not cached in the module"

    calls = []
    real_import = importlib.import_module

    def counting_import(name, *args, **kwargs):
        calls.append(name)
        return real_import(name, *args, **kwargs)

    with mock.patch.object(importlib, "import_module", counting_import):
        assert sutra.compress is first
    assert calls == [], f"the second read re-imported {calls}"


def test_an_unknown_attribute_still_raises(sutra):
    with pytest.raises(AttributeError):
        sutra.this_name_does_not_exist


def test_the_engine_runs_end_to_end_after_a_lazy_import(sutra):
    """Laziness must not break the path that actually compresses."""
    payload = {"output": "\n".join(f"row {i} " + "x" * 200 for i in range(2000))}
    out = sutra.compress_result(payload)
    assert out["output"] != payload["output"]
    assert "sutra:" in out["output"]


def test_the_middleware_path_resolves_its_names(sutra):
    """The one bare-name lookup this change had to fix.

    A module-level ``__getattr__`` answers attribute access, not a global looked up
    inside a function body, so `tool_execution` calling `process_result(...)`
    directly silently used nothing. This is the regression test for that class.
    """
    calls = []

    def next_call(args):
        calls.append(args)
        return {"output": "\n".join(f"line {i} " + "y" * 50 for i in range(600))}

    original = next_call({"cmd": "x"})   # what the tool would have returned
    out = sutra.tool_execution(next_call=next_call, tool_name="terminal",
                               args={"cmd": "x"})
    assert calls == [{"cmd": "x"}, {"cmd": "x"}]
    assert "sutra:" in out["output"]
    # Not merely a marker in a payload that already had one: the result changed.
    assert out["output"] != original["output"]
    assert len(out["output"]) < len(original["output"])


# Every name the package bound at module scope before this change, read from
# `origin/main:__init__.py` with ast. `__all__` is a subset: it does not list the
# private aliases or every submodule, and a caller can use any of them.
PRE_CHANGE_NAMES = (
    "Classification", "NO_COMPRESS_TOOLS", "Outcome", "Ref",
    "_DEFAULT_MAX_BYTES", "_config", "_prompt", "_store",
    "classify", "collapse_repeats", "compress", "config_from_env",
    "metrics", "outcome_json", "policy", "process_result", "process_text",
    "recovery", "replay", "restore", "should_bypass", "strip_ansi",
)


@pytest.mark.parametrize("name", PRE_CHANGE_NAMES)
def test_every_name_the_package_bound_before_this_change_still_resolves(sutra, name):
    """The surface a caller could already use, not just what `__all__` advertises."""
    assert hasattr(sutra, name), f"{name} was bound before this change and is gone"


SUBMODULES = (
    "core", "engine", "store", "prompt", "replay", "recovery", "cost",
    "optimize", "orchestrator", "mode_policy", "parsers", "reuse", "scoring",
    "preserve", "failure", "policy", "metrics", "config",
)


@pytest.mark.parametrize("name", SUBMODULES)
def test_every_advertised_submodule_resolves(sutra, name):
    """The exact set of submodules reachable as attributes, pinned.

    The review asked for this: a name silently dropping out of the lazy table is
    an AttributeError for some caller, and nothing else would catch it.
    """
    module = getattr(sutra, name)
    assert module.__name__.endswith(name)


def test_importing_the_package_does_not_import_cryptography():
    """The encryption dependency stays lazy until the store actually needs it."""
    probe = (
        "import sys, sutra\n"
        "print('cryptography' in sys.modules)\n"
    )
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, timeout=120, cwd=REPO_ROOT,
                            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


@pytest.mark.parametrize("name", ["sutra", "sutra.config", "sutra.core", "sutra.engine"])
def test_each_module_is_importable_on_its_own(name):
    """Importing a submodule must not depend on the package having built it first."""
    probe = f"import {name}; print('ok')"
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, timeout=120, cwd=REPO_ROOT,
                            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_local_compression_without_reporting_dependencies(tmp_path):
    """Minimal Python hosts can compress even without optional reporting support."""
    probe = """
import importlib.util, sys
sys.modules['sqlite3'] = None
sys.modules['urllib.request'] = None
# Pin this checkout even if a different sutra wheel is installed.
spec = importlib.util.spec_from_file_location("sutra", "__init__.py")
sutra = importlib.util.module_from_spec(spec)
sys.modules["sutra"] = sutra
spec.loader.exec_module(sutra)
from sutra import impact
impact.start()
assert not impact.is_active()
result = sutra.process_text(''.join(f'row {i} ' + 'x'*200 + '\\n' for i in range(1000)))
assert result.changed and result.id
assert not impact._path().exists()
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SUTRA_")}
    env.update(PYTHONPATH=str(REPO_ROOT), HERMES_HOME=str(tmp_path),
               SUTRA_IMPACT_DIR=str(tmp_path), SUTRA_IMPACT="1")
    result = subprocess.run([sys.executable, "-c", probe], env=env, cwd=REPO_ROOT,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
