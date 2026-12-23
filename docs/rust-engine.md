# The Rust engine

Parts of SUTRA's hot path are implemented in Rust and called from Python through
a native extension. On that path the Python package remains the orchestrator: it
decides what to compress, stores the original, renders the recovery marker and
serves the CLI, MCP and host adapters, and only pure text work crosses the
boundary.

The Node binding is the exception. For the configurations it can reproduce
exactly it runs the whole result path in the host process — plan, marker and
store — so a Node host that enables it does not need a child process per result.
That path is described in [The Node binding](#the-node-binding).

This page explains what runs in Rust, how it is built, how to turn it off, and
what has actually been measured.

## What runs in Rust

| Crate | Covers | Python caller |
|---|---|---|
| `rust/parsers-rs` | `parsers.find` (the built-in detector set, a fast path for pipe-delimited logs without a table separator, and legacy-parser short-circuiting for table-shaped payloads) and `parsers._word_in` | `parsers.py` |
| `rust/core-rs` | `engine._elide_middle`, `compress_plain` and `compress_traceback` | `engine.py` |
| `rust/language-rs` | `language.compress_text`, `language.compress_tool_description` and the preserve-gated `prose.compact_text` / `prose.compact_tool_description` pass | `language.py`, `prose.py` |
| `rust/engine-rs` | `engine._looks_like_patch`, `engine._looks_like_test_or_log`, `format_strategy`, `preserved`, canonical JSON size/digest for `hybrid.py`, and `prompt._collapse_runs` | `engine.py`, `hybrid.py`, `prompt.py` |

The crates are small CDYLIBs. They are not a second engine: the
Python functions they replace stay in place as the fallback and as the reference
the differential tests compare against.

## Building it

```bash
./scripts/build_rust_extensions.sh
```

The script builds every `rust/*-rs` crate and copies the platform artifact into
`rust/<crate>/python/<package>/_native.abi3.so` (`.pyd` on Windows), where the
lazy loader looks for it. It needs a Rust toolchain; `rustup default stable` is
enough. CI runs it before the test suite on Linux, so the differential tests
exercise the native path there rather than skipping.

Nothing is installed into `site-packages` and no `.so` is committed: a checkout
without a toolchain simply runs the Python implementations.

## Turning it off

Each integration loads its extension lazily and falls back on any exception, so a
missing or broken build cannot take a host down. The switches are independent:

| Variable | Disables |
|---|---|
| `SUTRA_RUST_FIND=0` | the parser detector and table-shaped scanner short-circuit |
| `SUTRA_RUST_LANGUAGE=0` | the wording pass and native prose compaction |
| `SUTRA_RUST_PATCH=0` | engine-rs helpers: patch classification, log-shape check, canonical JSON size/digest, run collapse, preserved |
| `SUTRA_RUST_ELIDE=0` | the middle-elision plan |

They exist for diagnosis and for comparing paths in a benchmark, not as a
supported long-term configuration.

## What it costs and what it bought

Measured on the repository's fixtures, Python 3.13, one Linux x86-64 machine.
The `core.process_text` row uses the 49,532-byte payload from the benchmark
fixtures and the same machine for every row.

| Measurement | Before | After | Change |
|---|---:|---:|---:|
| `core.process_text` p50 | 165.84 ms | 37.44 ms | 4.4× faster |
| `engine.compress` p50, 49,589 B | 80.49 ms | 19.66 ms | 4.1× faster |
| `parsers.find` p50 | 56.17 ms | 2.26 ms | 24.8× faster |
| `engine._looks_like_patch` p50 | 2.69 ms | 0.54 ms | 5.0× faster |
| `engine.compress` p50, 37,989 B prose | 113.73 ms | 82.68 ms | 1.38× faster |
| `engine._elide_middle` p50, 700-line log | 4.585 ms | 0.261 ms | 17.5× faster |
| `engine.compress` p50, same log | 16.04 ms | 10.19 ms | 1.57× faster |

Two of those numbers come from changes that are not the port itself. The
`core.process_text` row includes a single-pass rewrite: it used to compress the
same text twice to learn the recovery id, and now derives the id from the content
instead. The `parsers.find` row includes replacing 26 separate regex passes over
the text with one line scanner. The Rust port is what makes those rewrites cheap;
quoting either number as "the Rust speedup" would be misleading.

The elision helper is narrower than the Python function on purpose: it declines
a traceback (whose middle can quote salient frames), a payload with repeated
neighbour lines, and any break other than LF, and the engine then keeps the
Python path. That refusal is the parity guarantee, not a gap.

What did not pay off is recorded too: porting the four `utf8` helpers with
`rust-anything` reached exact parity but ran 1.2× slower overall, because a PyO3
call costs more than those functions do. The crate was removed rather than wired
into the runtime.

## The Node binding

`rust/sutra-node` is a napi-rs module that re-exports the same scanner, patch
detector and wording passes, including the compression entry points, by path. It
also exposes `processResult`, which runs one result through the pipeline and
publishes it only after `sutra-store` has written the original, so the marker the
host receives already quotes a stored id. Build it with:

```bash
./scripts/build_node_binding.sh
```

`index.js` exposes both the camelCase names napi-rs generates and the snake_case
names the Python API uses. Three host adapters call the binding when it is
installed — OpenCode, OpenClaw, and DSH once `SUTRA_NODE_NATIVE=1` is set — and
each falls back to the Python CLI when it is absent, when the build is older than
the arity it expects, or when the configuration is one the binding declines. The
binding therefore removes the child process per result, not the Python package:
OpenCode and OpenClaw still read their limits from `config --json` once per
process.

The binding has an npm package shape at `rust/sutra-node/package.json`:
`@sutra/core`, version `0.1.0`, `main: index.js`, an `napi` block listing the
five build triples (`x86_64-unknown-linux-gnu`, `x86_64-apple-darwin`,
`aarch64-apple-darwin`, `x86_64-pc-windows-msvc`,
`aarch64-unknown-linux-gnu`) with `sutra_node.node` and `prebuilds/**` in
`files`, and optional per-triple dependency stubs exactly as `napi prepublish`
generates them. The shape is not published: nothing is pushed to npm yet.

Prebuilt binaries come from `.github/workflows/prebuild.yml`, which builds the
five triples on `v*` tags and on `workflow_dispatch` and uploads them as
workflow artifacts. `index.js` resolves the binary in order: a root
`sutra_node.node` (the from-source build), then
`prebuilds/<triple>/sutra_node.node` for the current platform (derived from
`process.platform`/`process.arch`), and throws naming both paths and
`scripts/build_node_binding.sh` when neither exists. The workflow never runs
`npm publish` or `napi publish` and needs no registry token; publishing is a
later, credentialed step.

### Process-result latency: in-process vs subprocess

`bench/native_latency.py` compares the three ways a host can process one tool
result over the eligibility line (`SUTRA_MAX_BYTES` = 24,576 B): Python
in-process (`sutra.core.process_text`), the napi binding via a persistent Node
worker (`sutra_node.processResult`), and the CLI subprocess
(`python -m sutra process-result`), which is what OpenCode, OpenClaw and DSH
pay without the native path. Each path writes the retained original to the
store; the first call is warmup and excluded. Run it after building the binding:

```bash
python3 bench/native_latency.py
python3 bench/native_latency.py --corpus large
```

Recorded measurements on one Linux x86-64 host (re-measure rather than treating
them as constants):

- **Fixtures corpus**: only one committed fixture is over the line (a 480 KB
  JSON API response), and the native path declines it by design because its
  field-level JSON planner does not cover that shape. Its decline check took a
  median 14.8 ms; Python in-process took 61.1 ms and the subprocess 240.0 ms
  median. Within one invocation the in-process path was 3.9×–4.2× faster than
  the subprocess; across invocations the band was roughly 2–4×, because
  interpreter startup and machine load dominate the subprocess side.
- **Synthetic large corpus** (`benchmarks/large/`, 8 payloads, 61–399 KB):
  native answered 5/8 payloads (single-field JSON, repetition log, source
  listing, pytest failure and ANSI output) and declined the compiler build log,
  the git diff (patch guard) and multi-field JSON. In-process took 0.9–68.9 ms
  against 181–247 ms for the subprocess; per-shape ratios ranged 3.6×–209×
  (the 209× case was a git diff Python leaves unchanged, so its in-process
  work is tiny), with the corpus aggregate around 16–19× across runs.

The honest reading is that the measured hot-path win is **in-process vs
subprocess** — avoiding interpreter startup — while the native path's
compression throughput only applies where it answers. The fixtures run has
n=1 over-line payload and the large corpus is synthetic, so both are
host-specific measurements of the acceptance and decline behavior as well as
speed. Declined payloads are reported as declines, never as zero milliseconds.

### Native-path compatibility rule

The binding answers only for the configuration it can reproduce exactly: `balanced`
mode (one deterministic elision + formatting + wording pass) with no token budget.
`host::configuration_is_reproducible` returns `false` for `off` (which skips the
search layer and would keep bytes the native path shrinks), `aggressive` (pair
combinations), `beast` (triple combinations), and whenever `max_tokens` is set
(the native path does not model a token budget). For `balanced` it
also resolves the lower adaptive result cap (4,096 bytes) that Python applies to
test/log-shaped payloads, so those shapes are answered natively with the same
capped result instead of falling back. Shapes it cannot classify — JSON/XML
reports, tabular documents and payloads whose Unicode classes need the Python
reference — still decline and use the Python seam.

When the binding cannot reproduce the configuration it declines and returns
`None`; the host adapter then runs the Python seam (`core.process_result`) and
the host still gets the right answer. Declining is always correct — a silently
different answer is not.

That refusal is the parity guarantee, not a gap: the native path never returns
a result that differs from the Python seam for the same config.

## Limits

- CI builds the extensions on Linux only. The macOS job is skipped on pull
  requests, and the Windows runners test the Python fallback, so the native path
  is verified on Linux x86-64 and unverified elsewhere.
- The Node binding has a package shape (`@sutra/core` at
  `rust/sutra-node/package.json`) and a tag/dispatch prebuild workflow
  (`.github/workflows/prebuild.yml`), but nothing is published: both bindings
  are still built from source by end users, and publishing `@sutra/core` to npm
  needs publishing credentials that are not yet available.
- The Node binding covers detection, patch classification, the wording passes,
  and — for reproducible configurations — storage, marker rendering and the
  publish-after-store guarantee. It still declines `off`, `aggressive`, `beast`
  and any token budget, so a host in those modes uses the Python seam. The saving
  is per result, not per process: OpenCode and OpenClaw read their limits through
  `config --json` once per process, and DSH registers the recovery server and
  probes `sutra doctor` when the bundle loads.
- Extensions are stateless. The scanner installs itself under a lock so two
  threads cannot race a rebuild into the same process; after replacing a `.so`
  on disk, restart the process.

## Packaging status

The `[native]` extra is declared in `pyproject.toml` as four plain published-
name pins (no `file://`, no absolute paths):

`sutra-agent-native-core>=0.1.0`, `sutra-agent-native-engine>=0.1.0`,
`sutra-agent-native-language>=0.1.0`, `sutra-agent-native-parsers>=0.1.0`

Those names are not on PyPI yet, so `pip install -e ".[native]"` does not
resolve here — that is the honest, pre-publication state, documented rather
than faked.

- `scripts/check_native_lockstep.py` fails when the extra pin, a crate's
  `rust/*-rs/pyproject.toml` version or a built native wheel's version
  disagree. It passes with the four crates at `0.1.0` while
  `sutra.__version__` is `0.1.2`: the native crates and `sutra-agent` are
  separate distributions, so the check records that difference as an
  intentional release-alignment note rather than requiring one shared number.
- `scripts/verify_dist.py` asserts the pure `sutra-agent` wheel ships **no**
  `_native` artifact, and that a native wheel ships exactly its own crate's
  `_native.abi3.so`. Proven on real wheels: `python -m build` for the pure
  wheel, maturin for `rust/core-rs`.
- The dependency audit (`.github/workflows/security.yml`) skips the `native`
  extra when building `audit-requirements.txt`: the `sutra-agent-native-*`
  distributions are not published yet, and `pip_audit --strict` treats an
  unresolvable requirement as a failure. Remove that exclusion when the native
  distributions are on PyPI.
- Local wheelhouse proof (Linux x86_64, CPython 3.13): maturin builds
  `sutra-agent-native-{core,engine,language,parsers}` as `cp39-abi3-manylinux_2_34_x86_64`
  wheels; installing `sutra-agent[native]` from that wheelhouse in a clean venv
  loads all four extensions automatically, while a pure `sutra-agent` wheel in a
  clean venv reports every extension absent and still runs the same Python path.
  The `[native]` extra names already match those wheels, so publishing the
  wheels to PyPI (or another index) is the remaining distribution step.
- `scripts/build_native_wheels.sh <outdir> <python>` builds and validates the
  whole wheelhouse locally (lockstep metadata plus pure/native wheel content
  checks). `.github/workflows/native-wheelhouse.yml` is a manual-dispatch draft
  matrix for Linux x86_64/aarch64, macOS x86_64/aarch64 and Windows x64 plus the
  five Node prebuild triples; it publishes nothing and is not triggered by
  pushes or tags.
- What still needs credentials: publishing `sutra-agent-native-*` to PyPI.
  Nothing is pushed to any registry in this change.
