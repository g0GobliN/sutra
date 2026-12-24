# Comparative analysis: Caveman and Ponytail

This report compares SUTRA with two other open-source approaches to reducing
the cost of coding-agent context: **Caveman** and **Ponytail**. It is based on
their source trees and published measurements, not only their READMEs.

- **Caveman** — <https://github.com/JuliusBrussee/caveman>, commit
  `c5fea1e0b4f1a619f1c92f0ca5faa78d746bff97`, release `v5.1.0`. Licensed under
  the Apache License 2.0 from version 3.0.0 onward (`LICENSE`, `LICENSING.md`,
  `NOTICE`); pre-3.0.0 MIT portions remain available under the retained
  `LICENSE-MIT`. The "Caveman" name and logo are trademarks, and Apache-2.0
  grants no trademark rights (`TRADEMARKS.md`). Third-party notices cover the
  embedded `trim2` model, fonts, browser libraries and Go dependencies.
- **Ponytail** — <https://github.com/DietrichGebert/ponytail>, commit
  `c01848810e995f356b91dfcf5d1d24fa8c5dda67`, release `v5.4.0`. Licensed under
  the MIT License (`LICENSE`, Copyright (c) 2026 DietrichGebert).
- **SUTRA** — <https://github.com/g0GobliN/sutra>, Apache License 2.0.

Any idea adopted from this comparison is a clean-room reimplementation against
SUTRA's own contract, marker grammar and naming. No upstream source code was
copied into SUTRA.
License and notice terms were verified for both projects before evaluating
reuse; any future direct code reuse from Caveman would need to carry its
Apache-2.0 `LICENSE`/`NOTICE` attribution and avoid implying trademark
endorsement, so independent implementation is the preferred path.

## Summary

The three projects intervene at different layers:

| Layer | SUTRA | Caveman | Ponytail |
|---|---|---|---|
| Tool results sent back to the model | Deterministic compression with recoverable originals and protected-span validation | Format-specific compressors with exact recovery store (CCR), plus an optional query-aware line selector | None; no tool-result interception, request rewrite or runtime call skip |
| Outbound request and prompt | Request-wide hybrid optimizer in active modes: recoverable tool-result trimming, recoverable instruction previews or preserve-gated prose fallback, tool-catalog `$schema` stripping and description caps, recoverable history previews (including re-preview and bounded citation/fence excerpts), cache-penalty guard, combined savings floor and conditional policy guidance (Hermes, proxy, CLI, OpenCode opt-in spoken text); bounded mode policy guidance (balanced by default) | Proxy zones, prefix-cache awareness, tool-catalog shrinking, provider levers | Prompt/skill injected into the model's instructions; levels and host-native hooks |
| What the model chooses to write | Not its primary control; bounded guidance only | Response-style skill and agent instructions | Core focus: "lazy senior developer" minimal-change rules |
| Repeated work | Pre-dispatch read-only reuse with file-freshness stamps; exact-duplicate markers | Cross-turn deltas, gateway deduplication, canonical tool order, tool deferral | Prompt guidance and repository map; no runtime skip |
| Safety mechanism | Deterministic span validation, format invariants, fail-open, bounded store, session ownership | Safety classes S0–S4, fail-closed recovery requirement, classifier rails, fail-open | Explicit never-cut prompt floor, validated by benchmark controls |
| Evaluation | Deterministic byte/token/recovery fixtures, paired A/B protocols, host proofs | Evals with fail-closed graders, retention probes, 32-task benchmark with negative rows | 39-task real-agent suite with hidden checks, instrument selftests and paired statistics |

The projects are complementary rather than substitutes. SUTRA does not call a
model to compress or summarize. Caveman and Ponytail operate at the request,
engine, proxy or prompt layers where SUTRA's scope is deterministic middleware
and host lifecycle adapters.

## Detailed comparison

### Architecture

- **SUTRA** is a Python 3.11+ stdlib-first middleware package (`engine.py`,
  `store.py`, `recovery.py`, `core.py`, `prompt.py`, `hybrid.py`, `prose.py`)
  with a shared seam and thin host adapters: Hermes middleware, Claude Code and
  Codex hooks, OpenCode, OpenClaw and DeepSeek Harness plugins, CLI, MCP server
  and an opt-in forwarding proxy.
  Optional Rust extensions accelerate hot paths and the Node binding can answer
  the default balanced configuration in process, declining anything it cannot
  reproduce exactly to the Python seam. All automatic hosts receive the same
  engine answer and mode behavior; host differences are lifecycle-stage
  availability (`docs/integrations/integrations.md`, `docs/reference/capability-matrix.md`).
- **Caveman** is a multi-language monorepo: a Go engine with format
  compressors and `trim2`, a Go proxy with provider adapters, TypeScript CLI and
  SDK packages, Python SDK/middleware, MCP and skill scripts. Its four stable
  operations are Compress, Retrieve, Detect and Stats, plus Simulate
  (`docs/technical/architecture.md`).
- **Ponytail** is primarily a portable prompt/skill package: one short
  canonical `skills/ponytail/SKILL.md`, a smaller `AGENTS.md` copy, thin hooks
  and adapters for 20+ hosts, plus optional review, debt-ledger, scoreboard and
  task-to-PR skills. It runs no daemon and has no runtime dependencies
  (`docs/agent-portability.md`, `package.json`). SUTRA runs no daemon and has
  one runtime dependency, PyCA `cryptography`, for AES-256-GCM payload
  encryption (the Rust native path uses RustCrypto `aes-gcm`).

### Algorithms

- **SUTRA** classifies payloads conservatively (empty, patch, JSON, traceback,
  text) and runs deterministic format rules: parser summaries for 30
  tool-output formats including recoverable tabular and structured test-report
  parsers, head/tail elision, repeat collapse, ANSI cleanup, JSON field
  shrinking/compaction, traceback tail retention and patch protection. Active
  modes evaluate ordered formatting and prose-wording candidates under
  SPC/SROF/SEOF/SACE/SMESP scoring; every candidate must pass
  `preserve.preservation_ok` (`docs/architecture/optimization-model.md`). A request-wide
  hybrid controller (`hybrid.py`) adds deterministic preserve-gated prose
  compaction (`prose.py`), recursive `$schema` annotation stripping and
  description caps, recoverable older-history previews, and a cache-aware
  weighted greedy selection over the whole request
  (`docs/architecture/hybrid-optimizer-design.md`). Context selection uses deterministic
  value scoring, exact knapsack or greedy closure and SimHash/MinHash
  near-duplicate detection (`context.py`).
- **Caveman** has 16 registered compressors for JSON, log, test reports, code,
  diff, search results, text, HTML, tabular, config, tool schema, TOON, a11y
  tree, repetition and terminal output (`engine/compressors/*`). It combines
  verified omission invariant summaries, deterministic BM25 query relevance,
  recursive JSON selection and strict table/report parsers. Its `trim2`
  component is a separate embedded gradient-boosted line selector with Viterbi
  selection and code-edit rails (`engine/trim2/*`, `docs/technical/trim-2.md`).
- **Ponytail** is intentionally not an algorithm engine. Its core is a decision
  ladder for the model (does it need to exist; use existing code; use stdlib or
  platform; use an installed dependency; one readable line; otherwise minimum
  code), with caller grepping and a safety floor (`skills/ponytail/SKILL.md`).
  Its codebase map is a deterministic regex scan of top-level definitions by
  folder (`hooks/ponytail-map.js`).

### Optimization targets

- **SUTRA** targets oversized tool output, repeated identical results,
  repeated read-only calls where a host has a pre-dispatch boundary, and the
  whole outbound request in active modes: older recoverable tool results and
  history, instructions and memory prose, tool-catalog `$schema` annotations
  and descriptions, and conditional policy guidance. It does not alter
  responses, token budgets, model choice or provider policy.
- **Caveman** targets tool results, tool catalogs, history compaction,
  provider request headers/thinking settings, code-mode tool execution, browser
  snapshots and vision transport, in addition to response style through its
  skill (`proxy/internal/gateway/*`, `mcp/codemode/*`, `engine/pixel/*`,
  `skills/caveman/SKILL.md`).
- **Ponytail** targets the volume and complexity of code the model writes and
  the searches it performs while deciding what to write. It does not reduce
  tool-output bytes or request history.

### Context and prompt handling

- **SUTRA** keeps tool-result request-stage changes recoverable and extends
  active modes with a request-wide hybrid controller where the host exposes the
  request (Hermes `llm_request`, proxy rewrite, `sutra optimize-request`, and
  OpenCode's opt-in spoken-text extension). Tool-result trimming, history
  previews and retained instruction previews require a restorable id; prose
  fallback of instructions, memory and tool descriptions is preserve-gated and
  deterministic; tool-catalog `$schema` annotations are stripped and
  descriptions capped while schema structure and other keys stay unchanged.
  The newest messages, user task, cited results and results referred to by
  distinctive tokens are protected,
  `off` stays byte-identical, and the combined request must clear the mode
  savings floor and weighted-cost objective (`prompt.py`, `hybrid.py`,
  `prose.py`, `docs/reference/contract.md`). The mode policy also provides one bounded
  static section through the host section API: `off` resolves to `off` (no
  section), `balanced` to `balanced` (enabled by default), and
  `aggressive`/`beast` to `aggressive`; `SUTRA_POLICY` remains an advanced
  explicit override. The hybrid controller can add conditional policy guidance
  only when explicit output benefit pays for its added input/cache cost. Prompt
  cost is measured separately (`policy.py`, `config.py`,
  `docs/reference/agent-policy.md`, `docs/integrations/integrations.md`). The live behavioural effect
  on a model is still unmeasured.
- **Caveman** splits requests into immutable head, frozen history and live
  turn zones; it splices only changed spans, memoizes replacements, observes
  prefix-cache busts, canonicalizes tool order and can defer MCP tools
  (`proxy/internal/gateway/pipeline.go`, `proxy.go`, `prefix_monitor.go`,
  `providers/toolzone.go`, `providers/anthropic/defer_mcp.go`). Its
  query extractor builds per-turn BM25 context from the latest human ask plus
  nearby assistant/tool intent and hashes the query into cache scope
  (`proxy/internal/gateway/compression_query.go`).
- **Ponytail** injects its ruleset at session start or per turn depending on
  the host, freezes it where the host supports session sections, scrubs the
  level table and examples to match the active level, and re-injects into
  subagents (`hooks/ponytail-instructions.js`, `hooks/ponytail-activate.js`,
  `hooks/ponytail-subagent.js`). Its prompt costs roughly 0.8k tokens by simple
  estimate and can be charged every turn on per-turn hosts.

### Tool-output handling

- **SUTRA** rejects unsafe generic transforms: patches are byte-identical,
  JSON must remain JSON with the same top-level type and keys (except
  recognized pytest/Jest JSON reports that are summarized as text with all
  failures preserved), output must shrink and pass protected-span checks. The
  original is stored before any lossy rewrite and markers quote exact byte/line
  offsets (`docs/reference/contract.md`). Recoverable tabular (CSV/TSV/Markdown/SQL-style
  rows) and structured test-report (JUnit XML, pytest JSON, Jest JSON) parsers
  are implemented on `main` and run only in active modes so `off` stays
  byte-identical (`parsers.py`, `tests/test_tabular_and_report_parsers.py`).
- **Caveman** detects and compresses many formats in place, strips host
  wrappers (`<file>`, system reminders, read line gutters) so detection sees
  real content, and restores wrappers around the transformed middle
  (`engine/detect.go`, `engine/filewrap.go`). Its JSON array compressor inserts
  marker objects, and its code compressor can elide function bodies after a
  reparse check; its table/HTML/test-report compressors handle formats SUTRA
  originally left to head/tail.
- **Ponytail** does not touch tool output at all.

### Tool-call avoidance

- **SUTRA** has bounded, deterministic pre-dispatch reuse for read-only calls:
  `replay.py` serves a stored result only for inspection-shaped tools naming a
  regular file whose size/mtime/hash stamp still matches, in the same session
  and TTL; `calls.py` records call identity and dependency stamps; mandatory
  checks, writes, commands, directories and network calls are never skipped
  (`docs/architecture/redundancy.md`). Hermes can return a stored value from middleware;
  OpenClaw and DeepSeek Harness can deny a repeat through their pre-call hooks
  with a restore id. Post-call hosts compress results instead.
- **Caveman** reduces work through tool-catalog shrinking, MCP tool deferral,
  gateway deduplication and cross-turn deltas, and its code-mode surface can
  cache scripts. It does not substitute a stored result for an arbitrary
  repeated host tool call in the same way SUTRA's pre-execute seam does.
- **Ponytail** reduces searching indirectly through its codebase map and
  reuse-first instructions; it has no deterministic skip. Its source analysis
  notes that map injection is not present in all its own adapters, and its
  benchmark evidence for reuse remained unproven on small repositories
  (`benchmarks/results/2026-06-22-issue-245-217-comprehension.md`).

### Memory and repository intelligence

- **SUTRA** has deterministic context scoring, dependency closures, near
  duplicate detection, persistent call/replay metadata and a bounded repository
  map exposed as `sutra map` (`context.py`, `repomap.py`). The repository map
  hardens `repomap.py` against hostile paths and symlinks and constrains names
  per folder while keeping deterministic output.
- **Caveman** keeps a durable SQLite content-addressed store with typed objects
  and retrieval, plus browser, memory-compression skill and code-mode surfaces.
  Its memory compression is skill-driven rather than part of the deterministic
  engine (`engine/ccr/store_sqlite.go`, `skills/caveman-compress`, `mcp/codemode`).
- **Ponytail** injects a compact repository map (2,000-character default,
  shared folders first, sanitized names/paths, symlink refusal, bounded scan
  time, fail-open) on hook paths that support it. Its security tests plant
  newline/instruction injection and outside symlinks and assert none leak
  (`hooks/ponytail-map.js`, `tests/map.test.js`, `tests/activation-map.test.js`).

### Recovery

- **SUTRA** retains originals in an atomic, permission-protected bounded store
  encrypted at rest with AES-256-GCM and a per-store sibling keyring, with TTL,
  quotas, SHA-256 verification and session ownership; `sutra_restore`
  returns explicit statuses and supports `bytes`, `lines`, literal `search`,
  `full` and JSON-pointer `field` scopes with response caps. Search is
  deliberately literal; semantic retrieval is deferred with revisit criteria
  (`docs/reference/recovery.md`, `docs/architecture/semantic-retrieval.md`).
- **Caveman** stores originals under content-addressed `ccr_` handles in
  SQLite or an in-memory/WASM variant, requires a durable recovery write before
  emitting lossy bytes, has budget refusal without evicting handles, and adds
  optional query-targeted section retrieval that ranks whole units and marks
  non-adjacent gaps (`engine/ccr/*`, `engine/retrieve_query.go`,
  `docs/technical/context-recovery.md`). It also injects a retrieval tool into
  supported provider request grammars.
- **Ponytail** has no byte-level recovery store or restore tool; it relies on
  the host conversation and repository state.

### Safety

- **SUTRA** guarantees fail-open behavior: parse, storage, marker or validator
  failure returns the original unchanged, never a marker that cannot restore.
  Patches never change; protected spans (code fences, inline code, URLs,
  paths, commands, negations, security/error terms, identifiers; numbers by
  count) must survive every candidate; JSON re-parses; restore is session-bound
  with an explicit opt-out; storage is bounded and encrypted at rest with
  a per-store key file whose custody limits (same-user access, full-home copy,
  plaintext metadata, legacy backups) are documented (`docs/reference/contract.md`,
  `SECURITY.md`).
- **Caveman** defines safety classes S0–S4 with unknown classes failing closed;
  lossy S4 output requires a recovery store entry before publication; parse
  failure or larger output falls back to original bytes; code edits require a
  reparse check; HTML/tabular/template failures fail open. Its store handle is
  an identifier, not authentication or encryption (`engine/safety/safety.go`,
  `engine/engine.go`, `docs/technical/context-recovery.md`).
- **Ponytail**'s safety mechanism is prompt-level: validation at trust
  boundaries, data-loss error handling, security, accessibility, hardware
  calibration and explicitly requested work must never be cut
  (`skills/ponytail/SKILL.md`). Its benchmark records that a bare minimalism
  prompt dropped a path-traversal guard in one of four runs while the explicit
  safety-floor wording kept it (`benchmarks/results/2026-06-18-agentic.md`).
  SUTRA's safeguards are deterministic and do not depend on model compliance.

### Token economics

- **SUTRA** reports payload bytes and separate `o200k_base` tokenizer counts,
  distinguishes deterministic measurements from live/provider evidence, counts
  recovery calls, and observes provider-reported usage without controlling
  provider cache flags. Its README reports provider-reported prompt-token
  reductions on one 38 KB log task per host (`opencode-go/deepseek-v4.1-flash`):
  16.8% for OpenCode's Python core, 16.6% for its native path, 29.4% for Hermes
  and 17.9% for DeepSeek Harness; the table is a single-task observation, not a
  billing forecast (`README.md`, `docs/development/benchmark.md`, `docs/reference/accounting.md`,
  `docs/reference/cache.md`).
- **Caveman** labels `inferred` token estimates, benchmark counterfactuals,
  provider-reported and hosted verified numbers separately, and reports a
  32-task benchmark with negative rows (legal and finance tasks increased
  tokens from recovery calls) and a fail-closed control (`docs/technical/product-model.md`,
  `benchmarks/trim2-bench/README.md`). Those figures are Caveman-reported and
  are not production billing guarantees.
- **Ponytail** reports a 39-task Claude Code agentic run with −45% output
  tokens and −26% cost versus no skill, with its own caveats: on OpenAI
  reasoning models the always-on ruleset made runs more expensive because
  input and reasoning tokens outweighed saved code; a small open-weight model showed
  no stable code-size gain; one benchmark configuration disables shell
  execution and measures code delivered rather than debug/review loops
  (`benchmarks/results/2026-10-07-agentic.md`,
  `benchmarks/results/2026-06-17-cost-verification.md`,
  `benchmarks/results/2026-06-15-llama3.2-local.md`,
  `benchmarks/agentic/README.md`).

### Runtime support

- **SUTRA** runs on Python 3.11+ with a stdlib runtime, required native Rust
  extensions bundled in its platform wheel, and a Node binding that declines to
  the Python seam. Shipped integration
  surfaces are six automatic host adapters (Hermes, Claude Code, OpenCode,
  OpenClaw, Codex CLI, DeepSeek Harness), plus explicit MCP and CLI, and an
  opt-in loopback proxy. Windows has functional suite coverage but live-host
  probes remain Linux-only (`README.md`, `docs/integrations/integrations.md`,
  `docs/integrations/host-validation.md`).
- **Caveman** needs Go 1.26 for its engine/proxy binaries, Node/TypeScript for
  CLI/SDKs and hooks, Python 3.11+ for its stdlib SDK/middleware, and optional
  browser/grammar/wasm components. Its installer covers 30+ agents
  (`go.mod`, `packages/*`, `engine/*`).
- **Ponytail** uses Node built-ins for hooks/plugins, Python stdlib for its
  Hermes plugin and agentic benchmark, shell/PowerShell statusline scripts and
  TypeScript for the Claude Code board. It supports 20+ hosts through hooks,
  plugins, skills, commands or copied rule files, with host-specific lifecycle
  limits documented in `docs/agent-portability.md` and `INSTALL.md`.

### Integration architecture

- **SUTRA** adapters only translate host events and never re-implement
  compression, eligibility, safety, retention or recovery. Every automatic host
  calls the same core directly, through a hook process, or through the CLI/MCP
  seam; native acceleration is verified by parity tests and declines anything
  it cannot reproduce exactly. Host-specific differences are lifecycle stages:
  Hermes has pre-dispatch replay and request trimming; OpenCode has result and
  request hooks; OpenClaw has pre-call, post-call and message-sending hooks;
  DeepSeek Harness has pre-execute and post-execute waterfall stages; Claude
  Code and Codex are post-call hooks with MCP recovery; MCP and CLI are
  explicit/manual; the proxy is a separate opt-in request boundary
  (`docs/integrations/integrations.md`, `docs/reference/capability-matrix.md`).
- **Caveman** integrates as a proxy/gateway, SDKs, CLI, MCP server,
  wasm, editor extensions and agent hooks/skills. Its proxy owns request
  rewriting and recovery-tool injection; hooks and skills handle session mode
  and response style (`docs/technical/architecture.md`,
  `docs/technical/proxy-and-providers.md`).
- **Ponytail** integrates by injecting the same ruleset through host hooks or
  copied instruction files; adapters are deliberately thin and point at shared
  `skills/` and `hooks/`. It does not install a proxy or intercept tool
  results (`docs/agent-portability.md`).

### Performance

- **SUTRA**'s deterministic eight-fixture benchmark records 57.9% payload-byte
  reduction and 59.1% `o200k_base` token reduction in the fixture measurement, with stage-separated
  timing, load policy, heap and RSS reported separately, and a request-stage
  replay on recorded and stored conversations; a separate deterministic whole-request
  hybrid-stack benchmark reports bytes, tokens, per-layer deltas and exact
  marker recovery (`docs/development/benchmark.md`, `docs/integrations/integrations.md`,
  `bench/hybrid_stack.py`, `docs/architecture/hybrid-optimizer-design.md`).
- **Caveman** reports its engine proxy/MCP benchmark results with per-task rows,
  recovery counts and cache-bust controls; its `trim2` model adds compute and
  asset weight that SUTRA does not carry (`benchmarks/trim2-bench/README.md`).
- **Ponytail** reports −41% time and −22% turns in its 39-task suite, but those
  results are model- and task-dependent and its prompt reinjection and map
  injection add recurring input tokens (`benchmarks/results/2026-10-07-agentic.md`).

### Benchmark quality

- **SUTRA** uses deterministic generated fixtures through the real middleware,
  store and recovery path, verifies artifacts on regeneration, reports bytes
  separately from tokenizer counts, states explicit non-claims, and defines
  paired A/B protocols with cache-buster/usage-source separation and bootstrap
  intervals (`docs/development/benchmark.md`, `docs/development/ab-benchmark.md`,
  `docs/development/eval-harness.md`).
- **Caveman** has fail-closed eval graders, retention probes that label clues
  retained/recoverable/lost, optional model-in-loop quality gates and a
  benchmark that includes negative rows and a fail-closed control. Its
  published figures remain run- and workload-dependent
  (`engine/evals/*`, `benchmarks/trim2-bench/README.md`,
  `evals/README.md`).
- **Ponytail** is unusually strong on agentic evaluation: fresh workspaces,
  hidden checks, deterministic correctness/safety gates, instrument selftests
  with good/bad references before spending API budget, rubric-checked LLM
  judges, mutation checks for whether agent-written tests catch bugs, paired sign tests
  and bootstrap intervals, and deterministic rescoring of kept workspaces
  (`benchmarks/agentic/*`, `benchmarks/results/2026-10-07-agentic.md`). Its
  main limits are one-model dominance, model-dependent cost effects and a
  no-shell configuration that leaves debug/tool-loop cost unmeasured.

### Task-completion evidence

- **SUTRA** reports live host evidence separately from deterministic fixtures:
  Hermes and DeepSeek Harness tool-stage measurements, scripted-provider
  OpenCode and Claude Code host proofs, a Codex host proof, and a README live
  provider-token table covering one large-result task per host. It does not turn
  payload byte savings into a task-success claim (`docs/integrations/integrations.md`,
  `docs/integrations/host-validation.md`).
- **Caveman** reports a 32/32 live benchmark result and token/cost changes with
  explicit counterfactual boundaries, plus negative-task rows and a
  fail-closed control. Those are single-trial per-task counterfactual results,
  not production billing measurements (`benchmarks/trim2-bench/README.md`).
- **Ponytail** reports 96.7% hidden checks passed versus 95.6% without the
  skill, with much of the gain concentrated on tasks where an over-build trap
  exists and a wash on irreducible work (`benchmarks/results/2026-10-07-agentic.md`).

### Maintainability

- **SUTRA** keeps one deterministic core and thin adapters, generates the
  capability matrix from one shared data structure, enforces contracts with
  named tests, has one runtime Python dependency (PyCA `cryptography` for
  at-rest store encryption) and documents limits next to claims
  (`scripts/gen_capability_matrix.py`, `docs/reference/contract.md`).
- **Caveman** has a large multi-language monorepo with thousands of Go tests
  plus Node/Python suites and parity/golden gates; capability breadth is high
  but so is the surface area to maintain (`~417` Go `_test.go` files and
  `~2,347` Go test functions in the inspected tree).
- **Ponytail** is small and easy to review: one canonical skill text, a compact
  fallback copy, thin host adapters, a source-drift check that byte-compares
  host rule copies and asserts invariants, and a test suite with no runtime
  dependencies (`scripts/check-rule-copies.js`, `tests/*.test.js`). Its main
  maintenance risk is prompt drift and per-host injection differences.

## Adopt / adapt / retain / reject decisions

Costs are rough engineering estimates with tests; benefits must be measured,
not assumed. Every candidate must keep `off` and existing modes
byte-identical, fail open, emit no marker without a verified retained original,
and stay deterministic and in-process.

| Idea | Source reference | SUTRA equivalent / difference | Expected benefit | Risks | Implementation cost | Measurable criterion | Decision |
|---|---|---|---|---|---|---|---|
| Recoverable tabular compressor (CSV/TSV/Markdown/SQL-style rows) | Caveman `engine/compressors/tabular.go`, `tabular.go` detection/selection | Implemented on `main` (`parsers.py`): strict consistent-row detection, header/extrema/anomaly rows, same-format marker row, byte/line recovery; active modes only. Caveman also uses BM25 query selection and omission invariants | Higher savings on SQL/CSV exports while preserving header and anomalies | Format drift for code consumers; delimiter/quoting/newline errors; misrouting prose | Done | Already covered by `tests/test_tabular_and_report_parsers.py`: header/format preservation, restorable middle clue, non-table unchanged, `off` byte-identical | **Adopt — implemented** |
| Structured test-report parsers (JUnit XML, pytest JSON, Jest JSON) | Caveman `engine/compressors/testreport.go`, detection ordering in `engine/detect.go` | Implemented on `main` (`parsers.py`): summary counts plus every failure name/message/stack with recovery marker; malformed/non-report/zero-test fails open; active modes only. SUTRA also keeps existing text test parsers | Better compression and consistent failure preservation for XML/JSON test artifacts | Dropping a failure; XML entity/nesting errors; JSON shape regression | Done | Already covered by `tests/test_tabular_and_report_parsers.py`: counts match source, every failure preserved, non-reports unchanged, `off` byte-identical, idempotent | **Adopt — implemented** |
| Mode-derived operational policy guidance and safety floor | Ponytail `skills/ponytail/SKILL.md`, `hooks/ponytail-instructions.js`; SUTRA `docs/reference/agent-policy.md` | Implemented on `main` (`policy.py`, `config.py`): guidance follows `SUTRA_MODE` (`off`→`off`; `balanced`→`balanced`; `aggressive`/`beast`→`aggressive`), so the installed `balanced` default enables balanced guidance; `SUTRA_POLICY` is an advanced override in active modes. Adds existing-code reuse, caller/root-cause, scope and trust-boundary/data-loss/accessibility safeguards. No mandatory workflow, response footer or model loop | Fewer duplicated helpers and wrong-symptom fixes if model follows guidance; explicit never-cut floor | Prompt tokens charged every turn; model-dependent effect; policy could conflict with host/repo rules | Done on `main`; live behavioural effect unmeasured | Policy tests and deterministic prompt-contract eval tasks assert off/empty, bounded length, reuse/root-cause/safety wording; live paired eval only if a behavioural claim is needed | **Adapt — implemented and enabled by default in `balanced`; live behavioural effect unmeasured** |
| Hardened repository map | Ponytail `hooks/ponytail-map.js`, `tests/map.test.js`, `tests/activation-map.test.js`; SUTRA `repomap.py` | Hardened map on `main` adds path/identifier sanitization, control-character and symlink refusal, per-folder bounds and fail-open behavior while keeping `sutra map` deterministic. No prompt injection is added by this report | Prevents prompt injection or outside-repo leakage if map output is ever shown to a model; tighter map | Changes output on hostile/odd filenames; symlink edge cases; path-filtering bugs | Done on `main` | Hostile-name/newline/symlink tests leak no text or outside identifiers; normal map tests unchanged; budget/determinism tests pass | **Adopt — implemented; prompt injection remains optional** |
| Tool-catalog annotation stripping and constraint-preserving description compaction | Caveman `engine/compressors/toolschema_annotations.go`, `toolschema.go`, `proxy/internal/gateway/toolschema_strip.go`, `shrink/shrink.go` | SUTRA's hybrid `tool_catalog` layer (`hybrid.py`, active modes) strips `$schema` keys recursively from `parameters`/`input_schema`, then applies preserve-gated prose compaction and mode-specific caps to top-level and nested `description` strings only; names, `title`, types, `required`, `enum`, `default`, `$id`, property order and other keys stay unchanged. The proxy still re-encodes whole request JSON rather than splicing byte spans | Reduces repeated schema boilerplate and verbose descriptions at request head | Dropping `enum`/`required`/`default`/`const` or user keys; description changes affect tool selection; malformed JSON | Done for annotation stripping and description caps (schema/selection tests cover it); byte-span splicing remains optional | Tests require schema structure, enums, defaults, required fields and key order unchanged, `$schema_extra`/`$id`/`title` kept, descriptions capped, `off` byte-identical and idempotent; byte-span splicing needs bytes outside spans exact and `cache_control` preservation | **Adapt — annotation stripping and description caps implemented in active modes; byte-span splice still optional** |
| Verified omission invariant summaries in markers | Caveman `engine/compressors/invariants.go`; use in `log.go`, `tabular.go`, `json.go` | SUTRA markers report counts and exact recovery ranges (`engine.py`, `parsers.py`) but no constant/enum/range/coverage summaries | Answers aggregate/state/range questions from marker, reducing restore calls | False aggregate claim; secret-like field leakage; marker overhead outweighing savings | Low–medium | Independent checker verifies every added fact on fixtures; secret-named fields excluded; marker capped; zero change when no structured fields; clue retention not worse; `off` unchanged | **Adapt — high safety, low cost** |
| Query-aware BM25 selection with chronological query scope | Caveman `engine/compressors/relevance.go`, `proxy/internal/gateway/compression_query.go`, `engine/trim2/*` | SUTRA's request ranking uses context values and identifier overlap (`context.py`, `prompt.py`) but block compression is query-agnostic and recovery search is literal | Keeps query-relevant middle rows/lines visible without restoration; especially tables/logs/mixed JSON | Query changes cut unless scoped/memoized; vague/exhaustive query over-cuts; extra compute; synonym misses | Medium–high | Planted-clue fixtures show higher visible-clue rate at equal byte cap; output deterministic per `(bytes, query digest)`; stale cuts never reused; vague/exhaustive queries unchanged; `off` identical | **Adapt — opt-in flag/mode first** |
| HTML article/data-page structural compressor | Caveman `engine/compressors/html.go`, `html_structural.go` | SUTRA has no dedicated HTML handling; HTML text falls to head/tail, parsers do not detect HTML | Large savings on fetched pages/browser/doc outputs while keeping headings/links/tables | Dropping task-relevant visible text; editing template/source HTML; malformed markup | Medium–high; stdlib `html.parser` | Fixtures show ≥40% bytes saved on article/data pages, visible headings/links/numbers/key rows retained or recoverable, template/source HTML byte-identical, deterministic, `off` unchanged | **Adapt — opt-in after tabular** |
| Byte-span request splicing, replacement memoization and prefix monitoring | Caveman `providers/toolzone.go`, `providers/jsonsplice`, `proxy/internal/gateway/prefix_monitor.go` | SUTRA proxy re-encodes whole JSON body (`proxy.py`), despite retaining a request memo (`prompt.py`); the hybrid controller charges a cache-invalidation penalty when cached-prefix state is supplied, but it has no byte-span splice or prefix monitor | Prevents self-inflicted prompt-cache busts; preserves exact bytes outside rewritten results; supports more provider shapes safely | Span parser security risk (escapes, duplicate keys, depth, malformed JSON); must fail open | Medium–high | Bytes outside rewritten spans identical; second identical request byte-identical; zero transformer-caused prefix changes on recorded traces; malformed JSON forwarded unchanged; `off` unchanged | **Adapt — incremental, safest next proxy work** |
| Cache-economics-aware aged compaction gate | Caveman `proxy/internal/gateway/epoch.go`, provider TTL/pricing logic | SUTRA request trimming has size floors and `min_saving_percent`, and the hybrid controller has a relative cache-weight penalty/guard when the caller supplies cached-prefix tokens, but there is no provider TTL/write-break-even table or frozen epoch (`prompt.py`, `hybrid.py`, `docs/reference/cache.md`) | Lower provider cost in long conversations by avoiding repeated cache writes for small savings | Pricing/TTL tables drift; per-conversation state; wrong trigger can raise cost | Medium–high; injected clock/prices | Recorded multi-turn traces show lower cost-weighted input, zero uncounted cache busts, deterministic with injected clock/prices, legacy output unchanged when pricing unknown | **Adapt — opt-in with recorded-trace tests** |
| Query-targeted ranked section retrieval | Caveman `engine/retrieve_query.go`, retrieval tool in `gateway/retrieve_tool.go` | SUTRA `recovery.py` has literal bounded search only; ranked/semantic retrieval is deferred (`docs/architecture/semantic-retrieval.md`) | Fewer bytes per restore call; whole units in original order with explicit non-adjacent gap markers | Approximate hits; wrong attribution if gaps/offsets omitted; fragmenting units | Low–medium; deterministic, no dependency | Whole units only; exact offsets and gap markers; no-match returns full original; literal/bytes/lines/full outputs byte-identical; median recovery bytes lower | **Adapt — opt-in lexical mode only, never replace exact modes** |
| Non-code cross-turn shingle delta | Caveman `proxy/internal/gateway/delta.go` | SUTRA has exact whole-result reuse (`reuse.py`) and request duplicate collapse (`prompt.py`) but no partial line-run delta across distinct outputs | Captures repeated runs across similar logs/greps that exact reuse misses | Breaking code/edit anchors; stale source references; replacing text without recovery pointer | Medium | Synthetic repeated-run fixtures shrink only when source is active; code/diff unchanged; pointer quotes existing restore id; incremental recovery calls not higher; `off` unchanged | **Adapt — non-code results only** |
| Config and search-result compressors | Caveman `engine/compressors/config.go`, `searchresult.go` | SUTRA has no dedicated config/search-result parser; terminal ANSI stripping exists in `engine.py` | Better savings on YAML/TOML/INI dumps and grep/rg output; lossless path grouping | Misclassifying Markdown/prose; YAML block scalars/parse failure | Low–medium | YAML output still parses; top-level keys retained; Markdown unchanged; search grouping round-trips lines; savings exceed head-tail; `off` unchanged | **Adopt later — lower priority** |
| Canonical tool order and MCP tool deferral | Caveman `providers/toolzone.go`, `providers/anthropic/defer_mcp.go` | Absent in SUTRA proxy | Avoids cache busts from MCP reconnect order; deferring large MCP tool sets cuts head context | Tool order may alter model behavior; deferral is provider/model-specific; multiple cache breakpoints must bail | Medium | Shuffled-catalog pairs serialize identically after opt-in; `cache_control` preserved on last tool; tool names unchanged; `off` byte-identical | **Adapt canonical order opt-in; defer MCP later** |
| Safety-class registry, capability manifest and simulate dry-run | Caveman `engine/safety/safety.go`, `engine/compressors/compressor.go`, `engine/engine.go` (`Simulate`) | SUTRA encodes safety in tests/contract and per-path checks; no explicit per-transform safety class or capability manifest/simulate API | Prevents future transforms bypassing recovery/safety rules; enables deterministic external planning | Metadata upkeep; manifest drift | Low | New transform cannot register without declared safety/recovery rule; manifest deterministic; simulate never writes store; existing outputs unchanged | **Adapt — architectural hardening** |
| JSON array element elision | Caveman `engine/compressors/json.go` | SUTRA rejected generic array preview after consumer breakage (`docs/reference/json-array-preview.md`); `engine.py` keeps array shape | Large savings on large arrays | Changes length, element types and key sets; breaks validators/indexers; recovery only helps a reader that can act | Medium if built | Violates current SUTRA contract unless consumer declares schema or explicit model-only mode | **Reject default; revisit only with consumer-declared schema** |
| TOON lossless JSON re-encoding | Caveman `engine/compressors/toon_encode.go`, `toon_decode.go`, `json_strategy.go` | SUTRA has lossless JSON compaction only and promises JSON in → JSON out | Compact tabular JSON without dropping data when explicitly requested | Changes visible format; downstream parsers reject; model comprehension unproven for SUTRA hosts | Low–medium | Explicit CLI transform only: round-trip equals original value, bytes lower, model fixture fidelity passes; default/off untouched | **Reject as default; retain JSON contract; optional explicit CLI later** |
| Diff context elision | Caveman `engine/compressors/diff.go` | SUTRA returns patches/diffs byte-identical (`docs/reference/contract.md` §3) | Saves unchanged context tokens | Breaks patch fidelity and agent edit safety; contract change | Low if contract relaxed | Would require explicit contract change and edit-task eval; not met today | **Reject under current contract** |
| Code body elision and tree-sitter outline | Caveman `engine/compressors/code_cgo.go`, `code_nocgo.go` | SUTRA has no tree-sitter dependency and keeps code reads edit-safe | Large cut on long source reads | Breaks edit anchors; parser dependency/license/CGO complexity; language gaps | High | Not chosen unless edit-task fidelity evals pass; needs language parsers and edit-anchor tests | **Reject; retain edit-safe behavior** |
| Full learned `trim2` model port | Caveman `engine/trim2/*`, `docs/technical/trim-2.md` | SUTRA has deterministic heuristics/context scoring, no embedded ML model | Strong query-aware line savings on code/logs | 3.57 MB model asset, Go/runtime weight, drift, unproven on SUTRA corpus | High for full port; low for heuristic subset | Full port: parity/golden fixtures and quality/latency budgets; subset: clue retention no worse, query-refusal tests | **Reject full model port; adapt deterministic query refusal and code rails** |
| Provider behavioral levers and product surfaces | Caveman provider `clear_thinking`, effort/TTL levers, `mcp/codemode`, `browse`, `engine/pixel`, hosted routing | Outside SUTRA's deterministic middleware scope; changes model behavior or adds provider-specific state | Potential savings on those surfaces | Behavioral model changes, provider/model gating, extra dependencies, non-deterministic claims | High | Separate product decision with provider-specific billing evidence; no fit to current SUTRA contract | **Reject / out of scope** |
| Response-style skill, prompt terseness and always-on instructions | Caveman `skills/caveman/SKILL.md`; Ponytail `skills/ponytail/SKILL.md`, benchmark arms | SUTRA has bounded deterministic wording (`language.py`, `prose.py`) and bounded mode-derived policy guidance (enabled by default in `balanced` as a host session section, `SUTRA_POLICY` advanced override); the hybrid request layer can add the same static guidance only when explicit output benefit pays for it. There is no response-style skill or always-on per-turn prompt injection | Could reduce output tokens or code volume on some models | Input/reasoning token overhead; model/provider-dependent (OpenAI reasoning runs cost more); prompt can drop safety guards unless explicit; not deterministic | Low text, medium live validation | Only if paired live eval shows net lower tokens/cost with no correctness/safety regression and prompt cost reported separately | **Reject default prompt terseness; retain deterministic wording and cost-gated mode-derived policy guidance** |
| Hidden-check tasks, instrument selftests, completeness/mutation checks and paired statistics | Ponytail `benchmarks/agentic/*`, results `2026-10-07-agentic.md`; Caveman `engine/evals/*` | SUTRA has deterministic fixtures, replay, paired A/B protocols and host evidence, but fewer policy-behaviour tasks and no mutation/completeness scorers | Turns guidance changes into measurable decisions; catches stub/shallow "less code" wins | Eval effort; overfitting wording to fixtures; live spend only if run | Medium; deterministic scorers low cost | New deterministic task fixtures + scorers selftest good/bad without API; paired live run reports prompt cost separately and treatment does not regress completeness/safety | **Adapt — add focused fixtures/scorers; keep policy mode-controlled** |
| Host-portable frozen instruction distribution | Ponytail `hooks/ponytail-instructions.js`, `docs/agent-portability.md` | SUTRA policy text is one Python source but injected only where host exposes a frozen section API; no CLI export or per-host frozen wiring beyond Hermes | Makes mode-derived guidance available host-independently without duplicating wording | Per-turn injection cost; duplicate instructions with repo rules; host API differences | Low–medium | Export text equals policy section; `off` empty; adapter default output byte-identical; freeze per conversation rather than per turn | **Adapt — export single source; freeze per conversation; no per-turn injection** |
| Levels, slash commands, shortcut debt ledger, review/report skills and task-to-PR loops | Ponytail `SKILL.md` levels, `skills/ponytail-debt`, `skills/ponytail-review`, `skills/ponytail-audit`, `skills/ponytail-task-to-pr` | SUTRA already has compression modes; debt/review/PR workflows are outside middleware and some require GitHub/LLM-in-loop | Maintainability or review convenience in suitable hosts | Adds output tokens, workflow mandates, autonomy/GitHub side effects; conflicts with deterministic in-process middleware scope | Medium–high | Not part of runtime behavior; if ever built, separate opt-in workflow with its own tests | **Reject as SUTRA runtime; keep optional external practice** |

## What is already implemented and what remains optional

- **Recoverable tabular and structured test-report parsers** are implemented on
  `main` (`parsers.py`): CSV/TSV/Markdown/SQL-style tables plus JUnit XML,
  pytest JSON and Jest JSON reports, with bounded marker rows/summaries, exact
  byte/line recovery, active-mode-only gating so `off` stays byte-identical,
  and tests in `tests/test_tabular_and_report_parsers.py`.
- **Mode-derived policy guidance** with operational reuse, caller/root-cause,
  scope and safety-floor wording is implemented on `main` (`policy.py`,
  `config.py`, `docs/reference/agent-policy.md`): the level follows `SUTRA_MODE`
  (`off`→`off`, `balanced`→`balanced`, `aggressive`/`beast`→`aggressive`), so
  `balanced` enables guidance by default while `SUTRA_POLICY` remains an
  advanced override in active modes. Deterministic prompt-contract scorers and
  tests cover the wording; the live behavioural effect remains unmeasured. It
  remains bounded and does not add mandatory workflows, response footers or
  model loops.
- **Request-wide hybrid optimizer** is implemented in active modes (`hybrid.py`,
  `prose.py`, `mode_policy.py`, `docs/architecture/hybrid-optimizer-design.md`): recoverable
  tool-result trimming, recoverable instruction previews or preserve-gated
  instruction/memory prose fallback, tool-catalog `$schema` annotation stripping
  and description caps, recoverable older-history previews (with re-preview,
  citation-window and closed-fence excerpts), weighted cost with cache guard,
  combined savings floor, conditional policy guidance and host seams at Hermes,
  proxy, CLI and OpenCode's opt-in spoken-text extension. See `docs/reference/contract.md`
  and `docs/architecture/optimization-model.md` for the guarantees and decision model.
- **Hardened repository map** is implemented on `main`
  (`repomap.py`, `tests/test_repomap.py`): hostile path/identifier handling,
  symlink refusal, bounded output and deterministic results; the map remains
  CLI-exposed rather than injected into prompts.
- **Remaining optional/future work** is the non-implemented adopt/adapt rows
  above: byte-span proxy splicing and prefix observability, provider-TTL
  cache-economics gating, verified omission invariants, query-aware selection,
  HTML structural compression, ranked lexical retrieval, non-code shingle
  deltas, config/search compressors, canonical tool order, and a
  safety-class/capability manifest.
- **Explicitly rejected as defaults**: JSON array element elision, TOON
  re-encoding, diff context elision, tree-sitter code-body elision, a full
  learned selector model, provider behavioral levers/product surfaces, and
  default prompt terseness or always-on instruction sets.

## Compatibility constraints for future changes

SUTRA's contract stays the same: compression runs deterministically in-process
with the same output for the same input and configuration, fail-open on parse or
storage failure, and
existing modes including `off` remain byte-identical unless a user opts into a
new behavior. Elided tool results and history previews require a retained
original and an accurate marker; request-wide prose and description compaction
is preserve-gated wording reduction that must keep schema, role and container
contracts intact. Evaluation should keep using generated fixtures,
planted clues with visible-or-recoverable checks, `o200k_base` counts reported
separately from bytes, recovery calls counted in full, and provider/cache cost
claims backed by recorded usage rather than inferred ratios.

## Source references

- Caveman repository: <https://github.com/JuliusBrussee/caveman> at
  `c5fea1e0b4f1a619f1c92f0ca5faa78d746bff97` (`v5.1.0`): `LICENSE`,
  `LICENSING.md`, `LICENSE-MIT`, `NOTICE`, `TRADEMARKS.md`, `engine/*`,
  `proxy/internal/gateway/*`, `providers/*`, `shrink/shrink.go`, `skills/*`,
  `evals/*`, `benchmarks/trim2-bench/*`, `docs/technical/*`, `HONEST-NUMBERS.md`.
- Ponytail repository: <https://github.com/DietrichGebert/ponytail> at
  `c01848810e995f356b91dfcf5d1d24fa8c5dda67` (`v5.4.0`): `LICENSE`,
  `skills/*`, `hooks/*`, `.opencode/plugins/*`, `pi-extension/*`,
  `__init__.py`, `scripts/check-rule-copies.js`, `benchmarks/*`,
  `benchmarks/agentic/*`, `benchmarks/results/*`, `docs/agent-portability.md`,
  `tests/map.test.js`, `tests/activation-map.test.js`.
- SUTRA repository: <https://github.com/g0GobliN/sutra> (Apache-2.0):
  `engine.py`, `core.py`, `parsers.py`, `store.py`, `recovery.py`, `prompt.py`,
  `hybrid.py`, `prose.py`, `mode_policy.py`, `policy.py`, `repomap.py`,
  `reuse.py`, `replay.py`, `calls.py`, `redundancy.py`, `context.py`,
  `proxy.py`, `docs/reference/contract.md`, `docs/architecture/hybrid-optimizer-design.md`,
  `docs/development/benchmark.md`, `docs/development/ab-benchmark.md`, `docs/reference/json-array-preview.md`,
  `docs/architecture/semantic-retrieval.md`, `docs/reference/capability-matrix.md`,
  `docs/integrations/integrations.md`.
