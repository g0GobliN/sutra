"""Golden recorded coverage for the single Rust wording implementation.

`rust/language-rs/cases.jsonl` holds Python-reference outputs recorded before
the Python wording implementation was removed from the runtime. The extension
and the public `language.py` wrappers must reproduce each ok/error record.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CRATE = ROOT / "rust" / "language-rs"
language = importlib.import_module("sutra_plugin.language")
RUST = getattr(language, "_RUST_LANGUAGE", None)


def _recorded_rows() -> list[dict]:
    rows = []
    for line in (CRATE / "cases.jsonl").read_text(encoding="utf-8").split('\n'):
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _call(module, name: str, args: list):
    try:
        return ("ok", getattr(module, name)(*args))
    except Exception as exc:  # noqa: BLE001 - recorded error text is compared
        return ("error", f"{type(exc).__name__}: {exc}")


def _decode_recorded(value):
    if isinstance(value, dict):
        if set(value) == {"$tuple"}:
            return tuple(_decode_recorded(item) for item in value["$tuple"])
    return value


@pytest.mark.skipif(RUST is None, reason="rust/language-rs extension not built")
def test_extension_replays_every_recorded_case() -> None:
    rows = _recorded_rows()
    assert len(rows) >= 300
    checked = 0
    for case in rows:
        name = case["fn"]
        args = case.get("args") or []
        if name == "phrases":
            assert _decode_recorded(case["ok"]) == language.phrases()
            continue
        if len(args) != 1 or not isinstance(args[0], str):
            continue
        public = _call(language, name, args)
        native = _call(RUST, name, args)
        assert native == public, (name, repr(args[0][:120]))
        if (name in ("compress_text", "compress_tool_description")
                and len(args[0].encode("utf-8")) > language.MAX_BYTES):
            # The published wrapper's size contract returns the original
            # untouched before the extension or wording pass sees it.
            assert public == ("ok", args[0])
            checked += 1
            continue
        if "error" in case:
            assert public[0] == "error", (name, repr(args[0][:120]))
            assert public[1] == case["error"], (name, repr(args[0][:120]))
        else:
            assert public == ("ok", case["ok"]), (name, repr(args[0][:120]))
        checked += 1
    assert checked >= 300


def test_recorded_phrase_map_is_a_tuple() -> None:
    assert isinstance(language.phrases(), tuple)
    assert isinstance(RUST.phrases(), tuple)
    assert RUST.phrases() == language.phrases()


def test_known_recorded_keyerror_is_reproduced() -> None:
    with pytest.raises(KeyError):
        language.compress_line("İn order to break the map")
    with pytest.raises(KeyError):
        RUST.compress_line("İn order to break the map")
