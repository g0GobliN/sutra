# engine-rs

Required PyO3 extension for engine hot paths including `looks_like_patch`.

`looks_like_patch(text)` returns `True` when a payload is a diff and therefore
must stay byte-identical:

- `diff --git `, `--- a/`, `+++ b/` or `@@ ` at the start of any line;
- a Hermes `N|` line-number prefix is stripped once and the test repeated;
- the first two non-blank lines are `--- …` and `+++ …`;
- a non-unified `diff` change command with both `< ` and `> ` rows.

The extension is required: `sutra-agent` bundles it in its platform wheel, and
a source checkout builds it with `scripts/build_rust_extensions.sh` (a Rust
toolchain is required). A missing or broken extension fails clearly at import
instead of silently running a second implementation.
