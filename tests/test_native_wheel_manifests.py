"""The single distribution builds four `_native` abi3 PyO3 extensions.

One platform wheel carries four separate extension modules (`core_rs`,
`engine_rs`, `language_rs`, `parsers_rs`) rather than linking four `PyInit_*`
symbols into one `.so`. These tests pin the three things that must agree in the
pyproject/setuptools-rust configuration and crate layout:

1. `[[tool.setuptools-rust.ext-modules]]` targets `<package>._native` and maps
   to an existing crate manifest and Python package directory;
2. that package's `__init__.py` imports `_native` from the same directory;
3. the crate's `#[pymodule]` is named `_native` and the crate remains a cdylib.

A mismatch would otherwise produce a wheel whose module cannot be imported.
"""

import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CRATES = ("core-rs", "engine-rs", "language-rs", "parsers-rs")
PACKAGES = ("core_rs", "engine_rs", "language_rs", "parsers_rs")


def _ext_modules() -> list[dict]:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["tool"]["setuptools-rust"]["ext-modules"]


@pytest.mark.parametrize("crate,package", list(zip(CRATES, PACKAGES)))
def test_each_crate_maps_to_a_package_initializer(crate, package):
    entries = {entry["target"]: entry for entry in _ext_modules()}
    entry = entries.get(f"{package}._native")
    assert entry is not None, f"no pyproject target {package}._native"
    assert entry["path"] == f"rust/{crate}/Cargo.toml"
    assert entry["binding"] == "PyO3"
    features = set(entry["features"])
    assert {"pyo3/extension-module", "pyo3/abi3-py39"} <= features

    directory = REPO_ROOT / "rust" / crate / "python" / package
    assert directory.is_dir(), f"{crate}: no python/{package}/ beside the crate"
    init = directory / "__init__.py"
    assert init.is_file(), f"{crate}: no python/{package}/__init__.py"
    assert "from . import _native" in init.read_text(encoding="utf-8"), (
        f"{crate}: python/{package}/__init__.py does not import _native")


@pytest.mark.parametrize("crate", CRATES)
def test_the_crate_declares_a_pymodule_called_native(crate):
    lib = (REPO_ROOT / "rust" / crate / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "#[pymodule]" in lib, f"{crate}: no #[pymodule]"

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
        f"{crate}: the pymodule registers as {registered!r}, expected `_native`")


@pytest.mark.parametrize("crate", CRATES)
def test_the_crate_is_still_a_cdylib(crate):
    text = (REPO_ROOT / "rust" / crate / "Cargo.toml").read_text(encoding="utf-8")
    assert '"cdylib"' in text, f"{crate}: crate-type no longer includes cdylib"


def test_abi3_wheel_configuration_is_pinned():
    cfg = (REPO_ROOT / "setup.cfg").read_text(encoding="utf-8")
    assert "py_limited_api = cp39" in cfg
