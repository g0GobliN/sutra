"""Build backend for the single-distribution sutra-agent wheel.

Delegates to setuptools.build_meta so setuptools-rust can build the four PyO3
extensions into the one platform wheel. Building from source requires cargo;
prebuilt wheels install without Rust.
"""
from __future__ import annotations

import os
import shutil

from setuptools import build_meta as _setuptools


def _require_cargo() -> None:
    if os.environ.get("CARGO") or shutil.which("cargo"):
        return
    raise RuntimeError(
        "building sutra-agent from source requires a Rust toolchain (cargo). "
        "Install Rust with rustup, or install a prebuilt platform wheel."
    )


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    _require_cargo()
    return _setuptools.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    _require_cargo()
    return _setuptools.build_editable(wheel_directory, config_settings, metadata_directory)


def __getattr__(name):
    return getattr(_setuptools, name)
