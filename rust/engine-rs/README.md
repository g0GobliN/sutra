# engine-rs

Optional PyO3 extension behind `engine._looks_like_patch`.

`looks_like_patch(text)` returns `True` when a payload is a diff and therefore
must stay byte-identical. It matches the Python implementation exactly:

- `diff --git `, `--- a/`, `+++ b/` or `@@ ` at the start of any line;
- a Hermes `N|` line-number prefix is stripped once and the test repeated;
- the first two non-blank lines are `--- …` and `+++ …`;
- a non-unified `diff` change command with both `< ` and `> ` rows.

Build with `scripts/build_rust_extensions.sh`; the module is loaded from
`rust/engine-rs/python/engine_rs` in a source checkout and skipped when absent.
`SUTRA_RUST_PATCH=0` forces the Python path for A/B comparison.
