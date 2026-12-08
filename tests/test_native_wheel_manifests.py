"""Each extension crate has a `pyproject.toml` that matches what it actually builds.

`goal7-audit/packaging.md` wanted one wheel for all four crates. That cannot work:
each crate is a `cdylib` exporting its own `PyInit_*`, and four of those linked
into one `.so` overwrite each other. Measured on the built aggregator, only
`PyInit__parsers_native` survived, so three of four submodules returned parsers'
functions.

The shipped shape is one wheel per crate, which needs no source change: every
crate already has a Python package beside it under `python/<module>/`, and
`abi3-py39` is already in its `pyo3` features.

These tests pin the three things that must agree for maturin to produce a working
wheel, because a mismatch is not a build error — maturin happily emits a wheel
whose module cannot be imported:

1. `[tool.maturin] module-name` names a package directory that exists;
2. that package's `__init__.py` imports `_native` from the same directory;
3. the crate's `#[pymodule]` is named `_native`, which is what `module-name`
   assumes the extension is called.

A test that only checked "the file exists" would pass on all three failures.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CRATES = ("core-rs", "engine-rs", "language-rs", "parsers-rs")


def manifest(crate: str) -> Path:
    return REPO_ROOT / "rust" / crate / "pyproject.toml"


def module_name(crate: str) -> str:
    """The `module-name` value, without inventing a TOML parser for one key."""
    text = manifest(crate).read_text(encoding="utf-8")
    match = re.search(r'^module-name\s*=\s*"([^"]+)"', text, re.M)
    assert match, f"{crate}: no module-name in pyproject.toml"
    return match.group(1)


@pytest.mark.parametrize("crate", CRATES)
def test_the_manifest_exists_with_the_abi3_tag(crate):
    text = manifest(crate).read_text(encoding="utf-8")
    assert 'python-source = "python"' in text
    # abi3-py39 is what makes one wheel serve 3.9 through 3.14; without it the
    # wheel is per-minor and the matrix multiplies by five.
    assert "abi3-py39" in text


@pytest.mark.parametrize("crate", CRATES)
def test_the_declared_module_is_a_package_that_exists(crate):
    name = module_name(crate)
    package, _, extension = name.partition(".")
    assert extension == "_native", f"{crate}: unexpected extension name {name!r}"

    directory = REPO_ROOT / "rust" / crate / "python" / package
    assert directory.is_dir(), f"{crate}: no python/{package}/ beside the crate"
    init = directory / "__init__.py"
    assert init.is_file(), f"{crate}: no python/{package}/__init__.py"
    assert "from . import _native" in init.read_text(encoding="utf-8"), (
        f"{crate}: python/{package}/__init__.py does not import _native")


@pytest.mark.parametrize("crate", CRATES)
def test_the_crate_declares_a_pymodule_called_native(crate):
    """`module-name = "<pkg>._native"` assumes the extension is `_native`.

    Only the attributes attached to `#[pymodule]` count: the crate also declares
    `#[pyo3(name = ...)]` on individual pyfunctions, and an unanchored search finds
    `_unpickled_error` first — which is a function inside the module, not its name.
    """
    lib = (REPO_ROOT / "rust" / crate / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "#[pymodule]" in lib, f"{crate}: no #[pymodule]"

    # Take the attribute block that ends at the `fn` following `#[pymodule]`.
    # Line-based rather than one regex: `(?:\s*\n\s*#\[[^\]]+\])*` backtracks
    # exponentially on a string of `#[:pymodule]` followed by many blank-line-
    # separated attribute lines. CodeQL flagged exactly that in the first version
    # of this test — the same class as the quadratic patterns fixed in preserve.py.
    lines = lib.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "#[pymodule]")
    attrs = []
    index = start + 1
    while index < len(lines):
        stripped = lines[index].strip()
        if stripped.startswith("#[") and stripped.endswith("]"):
            attrs.append(stripped)
            index += 1
            continue
        if stripped == "":
            index += 1
            continue
        break
    assert index < len(lines), f"{crate}: #[pymodule] is not followed by a fn"
    fn_match = re.match(r"(?:pub )?fn (\w+)", lines[index].strip())
    assert fn_match, f"{crate}: #[pymodule] is not followed by a fn"

    named = None
    for attribute in attrs:
        found = re.match(r'#\[pyo3\(name = "([^"]+)"\)\]', attribute)
        if found:
            named = found.group(1)
            break
    registered = named if named else fn_match.group(1)
    assert registered == "_native", (
        f"{crate}: the pymodule registers as {registered!r}, "
        "but module-name expects `_native`")


@pytest.mark.parametrize("crate", CRATES)
def test_the_crate_is_still_a_cdylib(crate):
    """A wheel needs cdylib; changing it to rlib-only breaks the build silently."""
    text = (REPO_ROOT / "rust" / crate / "Cargo.toml").read_text(encoding="utf-8")
    assert 'crate-type = ["cdylib"' in text or '"cdylib"' in text, (
        f"{crate}: crate-type no longer includes cdylib")
