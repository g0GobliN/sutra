# parsers-rs

Rust line scanner behind `parsers.find` in the Python package. It replaces the
pure-Python detector loop, which re-ran `_strip_ansi` once per parser and
`_word_in` nine times per call over the whole payload.

`find(text) -> list[tuple[str, str]]` returns at most one `(parser_name, flag)`
pair, in the same registration order as `ParserRegistry.find`.
`word_in(text, word) -> bool` matches `parsers._word_in`, including the ASCII
`[A-Za-z0-9_]` word-boundary rule. `parser_order()` exposes the detector order the
Python side checks before trusting the extension.

## Build

Requires Python 3.9+ headers handled by PyO3 abi3, and a Rust toolchain:

```sh
cargo build --release
mkdir -p python/parsers_rs
cp target/release/lib_native.so python/parsers_rs/_native.abi3.so   # macOS: lib_native.dylib
```

The extension is optional. `parsers.py` loads `python/parsers_rs/` through
`importlib` when it exists and keeps the Python detectors otherwise, so a wheel or
a checkout without the built library still works. `SUTRA_RUST_FIND=0` forces the
Python path, which is how the differential tests A/B the two implementations.

Tests: `python3 -m pytest tests/test_parsers_rust.py -q` from the repository root
(skipped when the extension is not built).
