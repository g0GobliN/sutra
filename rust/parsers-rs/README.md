# parsers-rs

Rust line scanner behind `parsers.find` in the Python package. It replaces the
pure-Python detector loop, which re-ran `_strip_ansi` once per parser and
`_word_in` nine times per call over the whole payload.

`find(text) -> list[tuple[str, str]]` returns at most one `(parser_name, flag)`
pair, in the same registration order as `ParserRegistry.find`.
`word_in(text, word) -> bool` matches the ASCII `[A-Za-z0-9_]` word-boundary
rule. `parser_order()` exposes the detector order the Python side checks before
trusting the extension.

## Build

The extension is required: `sutra-agent` bundles it in its platform wheel, and
a source checkout builds it with `scripts/build_rust_extensions.sh` (a Rust
toolchain is required). The Python package raises a clear `RuntimeError` at
import when the compiled extension is missing; it does not silently run a
second detector implementation.

Tests: `python3 -m pytest tests/test_parsers_rust.py -q` from the repository root.
