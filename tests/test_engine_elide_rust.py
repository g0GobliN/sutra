"""The compiled elision helper must reproduce the Python plan byte for byte."""

from __future__ import annotations

import importlib

import pytest

engine = importlib.import_module("sutra_plugin.engine")


pytestmark = pytest.mark.skipif(
    engine._RUST_ELIDE is None,
    reason="the core_rs extension is not built in this checkout",
)

REF = engine.Ref(id="su_" + "a" * 32, ttl_hours=24)


def _log(lines: int = 700) -> str:
    return "\n".join(f"line {index:04d} some log text here" for index in range(lines))


CASES = {
    "plain-log": (_log(), 2_000, 2_000),
    "coloured-log": ("\n".join(f"\x1b[31mline {i:04d}\x1b[0m text" for i in range(700)),
                     2_000, 2_000),
    "unicode": ("\n".join(f"行 {i} 日本語テキスト" for i in range(700)), 1_500, 1_500),
    "no-reference": (_log(300), 1_000, 1_000),
}


@pytest.mark.parametrize("name", sorted(CASES))
@pytest.mark.parametrize("reference", [pytest.param(REF, id="ref"),
                                       pytest.param(None, id="no-ref")])
def test_the_extension_matches_the_python_plan(name: str, reference: engine.Ref | None) -> None:
    text, head, tail = CASES[name]
    got = engine._RUST_ELIDE.elide_middle(
        text, head, tail, "large output",
        reference.id if reference else None,
        reference.field if reference else None,
        reference.ttl_hours if reference else 0,
    )
    assert got is not None, "the plain case must be handled by the extension"
    expected = engine._elide_middle_python(text, head, tail, "large output", reference)
    assert (got[0], got[1], got[2]) == expected


@pytest.mark.parametrize("name,text", [
    ("crlf", "\r\n".join(f"line {i}" for i in range(700))),
    ("repeated-neighbours", "\n".join(["same"] * 400 + [f"l{i}" for i in range(100)])),
    ("failure-line-in-middle",
     "\n".join(f"row {i}" for i in range(300)) + "\nERROR: it broke\n"
     + "\n".join(f"tail {i}" for i in range(300))),
])
def test_the_extension_declines_what_it_cannot_reproduce(name: str, text: str) -> None:
    assert engine._RUST_ELIDE.elide_middle(
        text, 1_000, 1_000, "large output", REF.id, None, 24) is None


def test_a_run_of_three_is_refused_and_two_is_kept() -> None:
    """The Python collapse fires at the third identical line, not the second."""
    def kept_head(run: int) -> str:
        lines = ["same"] * run
        lines += [f"row {i}" for i in range(300)]
        lines += [f"tail {i}" for i in range(300)]
        return "\n".join(lines)

    two, three = kept_head(2), kept_head(3)
    assert engine._RUST_ELIDE.elide_middle(
        two, 1_000, 1_000, "large output", REF.id, None, 24) is not None
    assert engine._RUST_ELIDE.elide_middle(
        three, 1_000, 1_000, "large output", REF.id, None, 24) is None


@pytest.mark.parametrize("reference", [
    pytest.param(engine.Ref(id="su_" + "b" * 32, ttl_hours=0), id="no-ttl"),
    pytest.param(engine.Ref(id="su_" + "c" * 32, field="items[3].body"), id="field"),
    pytest.param(engine.Ref(id="su_" + "d" * 32, field="items[3].body", ttl_hours=6),
                 id="field-and-ttl"),
])
def test_the_marker_matches_every_reference_shape(reference: engine.Ref) -> None:
    text = _log(700)
    got = engine._RUST_ELIDE.elide_middle(
        text, 2_000, 2_000, "large output", reference.id, reference.field,
        reference.ttl_hours)
    assert got is not None
    assert got == engine._elide_middle_python(text, 2_000, 2_000, "large output",
                                              reference)


def test_the_loader_leaves_no_module_behind() -> None:
    """A stale `_sutra_core_rs` would shadow a rebuilt extension."""
    import sys

    assert engine._RUST_ELIDE is not None
    assert "_sutra_core_rs" not in sys.modules


@pytest.mark.parametrize("name", sorted(CASES))
def test_compress_is_byte_identical_with_and_without_the_extension(
        name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    text, _head, _tail = CASES[name]
    monkeypatch.setattr(engine, "_RUST_ELIDE", engine._load_rust_elide())
    with_extension = engine.compress(text, ref=REF)
    monkeypatch.setattr(engine, "_RUST_ELIDE", None)
    without_extension = engine.compress(text, ref=REF)
    assert with_extension == without_extension
