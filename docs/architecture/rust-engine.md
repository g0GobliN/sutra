# The Rust engine

Parts of SUTRA's hot path are implemented in Rust and called from Python through
required native extensions. SUTRA's Python package remains the orchestrator: it
decides what to compress, stores the original, renders the recovery marker and
serves the CLI, MCP and host adapters, and only pure text work crosses the
boundary. A missing or broken extension raises a clear error at import instead
of silently running a second Python implementation.

The Node binding is the exception. For the configurations it can reproduce
exactly it runs the whole result path in the host process — plan, marker and
store — so a Node host that enables it does not need a child process per result.
That path is described in [The Node binding](#the-node-binding).

This page explains what runs in Rust, how it is built, what the Python layer
still owns, and what has actually been measured.

## What runs in Rust

| Crate | Covers | Python caller |
|---|---|---|
| `rust/parsers-rs` | legacy parser detection and order, compiler line selection, and the generated word-boundary table | `parsers.py` |
| `rust/core-rs` | plain/traceback elision plans, `elide_middle`, `collapse_repeats`, `shape`, `cut_line`, `salient_middle` and the prompt preview `preview_salient` | `engine.py`, `prompt.py` |
| `rust/language-rs` | `compress_line`, `compress_text`, `compress_tool_description` and `phrases` | `language.py`; `prose.py` calls the wording pass and stays Python-owned |
| `rust/engine-rs` | patch and log-shape detection, formatting strategies, preservation fast acceptance, canonical JSON size/digest/text, and run collapse | `engine.py`, `optimize.py`, `preserve.py`, `hybrid.py`, `prompt.py` |

The crates are required CDYLIBs, not optional accelerators. There is no second
Python implementation of these hot paths in the runtime. Where a native helper
cannot prove its result (for example a preservation candidate with ambiguous
Unicode), the caller either fails closed by keeping the original or declines to
the Python-owned orchestrator path; it does not run a second algorithm. Python
still owns the structured parsers (tabular and test-report formats), JSON field
budgeting and marker rendering, prose compaction orchestration, preservation
diagnostics, and the request controller. Prompt preview selection is the single
Rust `preview_salient` helper.

## Building it

```bash
./scripts/build_rust_extensions.sh
```

The script builds every `rust/*-rs` crate and copies the platform artifact into
`rust/<crate>/python/<package>/_native.abi3.so` (`.pyd` on Windows), where the
loader looks for it in a source checkout. It needs a Rust toolchain;
`rustup default stable` is enough. CI runs it before the test suite on Linux.

Release platform wheels are built by `scripts/build_native_wheels.sh` with
`setuptools-rust`: one `sutra-agent` cp39-abi3 wheel for each supported
platform bundles the four compiled extension packages (`core_rs`, `engine_rs`,
`language_rs`, `parsers_rs`) directly. The matching sdist carries the Rust
workspace and requires a Rust toolchain only when building from source;
installing a prebuilt platform wheel needs no Rust.

No `.so` is committed to the source tree. A source checkout without a toolchain
fails clearly at import with the build command to run, rather than secretly
falling back to a different implementation.

## Runtime failure policy

Loaders fail at import when a required extension package or its compiled module
is missing or broken. After import, the product's fail-open contract still
applies at the call boundary: for example `engine.compress` returns the original
text and `language.compress_text` propagates an error to the engine that keeps
the original, and formatting strategies leave text unchanged on a native error.
That is returning the original, not shipping a second implementation of the
algorithm.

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

The elision helper now covers traceback frame quoting, repeated neighbours and
CRLF/exotic line breaks; the Python duplicate was removed after golden parity
tests matched the previous reference implementation.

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

The binding is distributed as the npm package `@goblin01/core`, declared in
`rust/sutra-node/package.json` at the release version (`0.1.5` currently):
`main: index.js`, an `napi` block listing the five build triples
(`x86_64-unknown-linux-gnu`, `x86_64-apple-darwin`, `aarch64-apple-darwin`,
`x86_64-pc-windows-msvc`, `aarch64-unknown-linux-gnu`), and `files` covering
`index.js` and `prebuilds/**`. The published tarball is one package carrying
`prebuilds/<triple>/sutra_node.node` for all five triples, so
`npm install @goblin01/core` needs no compiler and no optional per-platform
packages. A from-source root `sutra_node.node` stays local and is never packed.

Prebuilt binaries come from `.github/workflows/prebuild.yml`, which builds the
five triples on `v*` tags and on `workflow_dispatch` and uploads them as
workflow artifacts. `.github/workflows/npm-publish.yml` publishes
`@goblin01/core` when a GitHub Release is published, or on manual
`workflow_dispatch`: it checks out the tag, downloads the successful Prebuild
run for that tag commit, stages the five `prebuilds/<triple>/sutra_node.node`
files, sets the package version from the tag, verifies the npm tarball contains
every prebuild, and runs `npm publish` using the `NPM_TOKEN` repository secret.
Prebuild itself never runs `npm publish` or `napi publish` and needs no
registry token.

`index.js` resolves the binary in order: a root `sutra_node.node` (the
from-source build), then `prebuilds/<triple>/sutra_node.node` for the current
platform (derived from `process.platform`/`process.arch`), and throws naming
both paths and `scripts/build_node_binding.sh` when neither exists. The host
plugins look for `node_modules/@goblin01/core/prebuilds/<triple>/sutra_node.node`
beside the plugin and in its parent directory, with OpenCode also checking the
`SUTRA_PROJECT_ROOT` project's `node_modules`.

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
  requests, and Windows/macOS native wheels are unverified until the manual
  cross-platform wheelhouse workflow runs on those runners.
- The Node binding is published as `@goblin01/core` (package metadata in
  `rust/sutra-node/package.json`; prebuilds from `.github/workflows/prebuild.yml`,
  published by `.github/workflows/npm-publish.yml`). It covers detection, patch
  classification, the wording passes, and — for reproducible configurations —
  storage, marker rendering and the publish-after-store guarantee. It still
  declines `off`, `aggressive`, `beast` and any token budget, so a host in those
  modes uses the Python seam. The saving is per result, not per process:
  OpenCode and OpenClaw read their limits through `config --json` once per
  process, and DSH registers the recovery server and probes `sutra doctor` when
  the bundle loads.
- Extensions are stateless. The scanner installs itself under a lock so two
  threads cannot race a rebuild into the same process; after replacing a `.so`
  on disk, restart the process.

## Packaging status

There is one runtime distribution, `sutra-agent`, and no separate
`sutra-agent-native-*` PyPI projects. `pyproject.toml` requires only
`cryptography>=46`; its build system uses `setuptools-rust` with one
`[[tool.setuptools-rust.ext-modules]]` entry per crate, `setup.cfg` selects the
cp39 abi3 limited API, and `build_support/backend.py` fails with a clear error
when a source build cannot find `cargo`. A normal platform wheel installs
without a Rust toolchain.

- `scripts/check_native_lockstep.py` validates the single-distribution
  configuration: required dependencies, packages/package-dir mapping, the four
  Rust extension targets and crate cdylibs, `setup.cfg` abi3 pinning, and any
  built platform wheel in a directory (one name/version, four bundled
  `_native.abi3.so`/`_native.pyd` artifacts, no separate native requirements or
  pure `py3-none-any` fallback).
- `scripts/verify_dist.py` validates a built wheel and sdist: the wheel is a
  platform-specific cp39-abi3 `sutra-agent` wheel carrying the runtime package,
  adapter data and all four compiled extension packages, with only
  `cryptography>=46` as an unconditional requirement and no `native` extra; the
  sdist carries the Rust workspace, manifests and `build_support/backend.py`
  and no target/cache/compiled artifacts.
- `scripts/build_native_wheels.sh [outdir] [python]` builds the sdist and one
  platform wheel (Linux defaults to `manylinux_2_34_x86_64` or
  `manylinux_2_34_aarch64`; macOS/Windows use their native platform tag) and
  runs both validators. It requires `build` and `setuptools-rust` installed.
- `.github/workflows/native-wheelhouse.yml` is a manual-dispatch workflow for
  Linux x86_64/aarch64, macOS x86_64/aarch64 and Windows x64 platform wheels,
  with Python 3.11–3.14 smoke installs of the same cp39-abi3 wheel plus the
  five Node prebuild triples. It publishes nothing and uses no credentials.
- Publishing the Python package uses the existing `sutra-agent` PyPI trusted
  publisher (`release.yml`, protected `pypi`/`testpypi` environments); no new
  PyPI project or publisher entry is needed. The Node binding is published
  separately as `@goblin01/core` by `.github/workflows/npm-publish.yml` using the
  `NPM_TOKEN` repository secret and the five prebuild artifacts.
- Linux x86_64 proof (CPython 3.13): `scripts/build_native_wheels.sh`
  built `sutra_agent-0.1.4-cp39-abi3-manylinux_2_34_x86_64.whl` plus
  `sutra_agent-0.1.4.tar.gz`; a clean venv plain
  `pip install --no-index --find-links wheelhouse sutra-agent` installed only
  that one wheel (plus `cryptography` and its dependencies) and loaded all four
  extensions from site-packages. No pure `py3-none-any` wheel is built or
  shipped.
