"""Deterministic, opt-in wording compression for prose lines.

Three narrow passes, all of them strict rewrites that keep the sentence's
grammatical skeleton: a table of verbose phrases, a subordination compaction
(", which means that X" becomes ", meaning X") and a sentence-opener removal
("Note that X" becomes "X"). They never rewrite code, and the protected-span
validator still decides whether the result is acceptable. Everything is
deterministic, and a line is refused when it looks like code, contains a quote
or a template placeholder, or sits inside a fenced block.

Deliberately *not* implemented: paraphrasing, synonym selection, clause
reordering, dropping whole sentences. Those need a model and a semantic
guarantee this project does not have; claiming them from a word table would be
dishonest. Every candidate must still pass ``preserve.preservation_ok``
(negations, numbers, identifiers, commands, paths, URLs, error and security
terms) before the optimizer may apply it.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)

MAX_BYTES = 64 * 1024


def _load_rust_language():
    """Import the required compiled Rust port of this module.

    There is no Python wording implementation shipped: a source checkout needs
    ``scripts/build_rust_extensions.sh`` and a wheel needs its native
    dependency, otherwise the process fails clearly at import.
    """
    init = (
        Path(__file__).resolve().parent
        / "rust"
        / "language-rs"
        / "python"
        / "language_rs"
        / "__init__.py"
    )
    if not init.is_file() and __package__:
        from ._native_bindings import installed_init

        init = installed_init("language")
    if init is None or not init.is_file():
        raise RuntimeError(
            "sutra requires the compiled language-rs extension; install a "
            "supported native wheel or run scripts/build_rust_extensions.sh")
    if not list(init.parent.glob("_native*.so")) and not list(
        init.parent.glob("_native*.pyd")
    ):
        raise RuntimeError(
            "sutra requires the built language-rs extension; run "
            "scripts/build_rust_extensions.sh or install a native wheel")
    spec = importlib.util.spec_from_file_location(
        "_sutra_language_rs", init, submodule_search_locations=[str(init.parent)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise RuntimeError("cannot load the language-rs extension spec")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(spec.name, None)
        raise RuntimeError(
            "the language-rs extension failed to load; rebuild it or reinstall "
            "the native wheel"
        ) from exc
    return module


_RUST_LANGUAGE = _load_rust_language()


def compress_line(line: str) -> str:
    """Rewrite one prose line through the single Rust wording pass."""
    return _RUST_LANGUAGE.compress_line(line)


def compress_text(text: str) -> str:
    """Rewrite prose lines outside fenced blocks and marker lines."""
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BYTES:
        return text
    return _RUST_LANGUAGE.compress_text(text)


def compress_tool_description(text: str) -> str:
    """Compact one tool description while keeping it parseable text."""
    if not isinstance(text, str) or text == "" or len(text.encode("utf-8")) > MAX_BYTES:
        return text
    return _RUST_LANGUAGE.compress_tool_description(text)


def phrases() -> Iterable[tuple[str, str]]:
    """The replacement table, from the one Rust implementation."""
    return _RUST_LANGUAGE.phrases()
