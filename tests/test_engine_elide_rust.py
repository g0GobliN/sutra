"""Golden coverage for the single Rust elision implementation."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

engine = importlib.import_module("sutra_plugin.engine")
ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads(
    (ROOT / "tests" / "fixtures" / "golden_elide.json").read_text(encoding="utf-8")
)["cases"]
REFS = {row["ref"]: row for row in GOLDEN if row["name"] == "plain-log"}
REF_BY_NAME = {
    "no-ref": None,
    "ref": engine.Ref(id="su_" + "a" * 32, ttl_hours=24),
    "no-ttl": engine.Ref(id="su_" + "b" * 32, ttl_hours=0),
    "field": engine.Ref(id="su_" + "c" * 32, field="items[3].body"),
    "field-and-ttl": engine.Ref(
        id="su_" + "d" * 32, field="items[3].body", ttl_hours=6),
}


def test_golden_fixture_is_present() -> None:
    assert len(GOLDEN) >= 15


def test_extension_matches_golden_plan() -> None:
    for row in GOLDEN:
        ref = REF_BY_NAME[row["ref"]]
        got = engine._RUST_ELIDE.elide_middle(
            row["text"], row["head"], row["tail"], "large output",
            ref.id if ref else None, ref.field if ref else None,
            ref.ttl_hours if ref else 0,
            widen_failures=True, traceback=bool(row["traceback"]))
        assert got == (row["out"], row["omitted"], row["deduped"]), (
            row["name"], row["ref"])
        if row["traceback"]:
            wrapped = engine._elide_middle(
                row["text"], row["head"], row["tail"], "large output", ref,
                pattern=engine._TRACEBACK_LINE_RE)
            assert wrapped == got
        elif ref is None or row["name"] in ("plain-log",):
            wrapped = engine._elide_middle(
                row["text"], row["head"], row["tail"], "large output", ref)
            assert wrapped == got


def test_the_loader_leaves_no_module_behind() -> None:
    assert engine._RUST_ELIDE is not None
    assert "_sutra_core_rs" not in sys.modules
