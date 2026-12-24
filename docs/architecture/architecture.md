# SUTRA Architecture Documentation

## Overview

SUTRA is a deterministic cost-optimization middleware for AI coding agents. Its architecture has two in-process optimization surfaces: **recoverable tool-output compression** on the result path, and a **request-wide hybrid optimizer** that evaluates the whole outbound request in active modes. Both preserve evidence and fail open; the agent policy layer delivers bounded execution guidance to each supported host.

![SUTRA architecture overview: an agent reaches the shared deterministic core through host adapters (Hermes, Claude Code, Codex CLI, OpenCode, DeepSeek Harness, OpenClaw, HTTP proxy, CLI and MCP), which hands the model a compact request or result with a recovery marker; omitted bytes stay in the encrypted SUTRA store for sutra_restore](../assets/architecture.png)

### Core Philosophy
- **Deterministic**: Same input always produces identical compression, decisions and markers
- **Recoverable**: Tool-result elision and history previews keep an original retrievable by id; prose compaction is preserve-gated and carries a marker only when a retained preview is used
- **Preserve-gated**: Every rewrite keeps protected spans, schema contracts, role boundaries and container shapes
- **Fail-open**: Any error leaves the original result or request untouched
- **Host-agnostic**: Works across Hermes, Claude Code, OpenCode, OpenClaw, Codex CLI, DeepSeek Harness, CLI and MCP clients, with request-wide layers wherever the host exposes the outbound request
- **Agent-agnostic**: Same core for all AI platforms

## System Components

### 1. SUTRA Core Engine (`engine.py`)

**Purpose**: Classification and deterministic compression of tool outputs

#### Compression Kinds:
- **empty**: Zero-byte or whitespace-only results
- **patch**: Git diff output (never rewritten)
- **json**: JSON documents with field name compression
- **traceback**: Python/Node.js stack traces with error-end preservation
- **text**: Plain text with head/tail truncation and repeat collapse

#### Key Features:
- **Head/tail elision**: Configurable byte limits for beginning/end preservation
- **Repeat collapse**: Identical consecutive lines replaced with counters
- **JSON field compression**: Non-critical string fields can be replaced with markers
- **Diff protection**: Git patches remain byte-identical
- **Traceback safety**: Error information preserved at end of stack traces
- **Fail-open everywhere**: Parser errors return original content

#### Enhanced parsers (`parsers.py`)
In active modes, `ModePolicy.enhanced_parsers` enables the newer recoverable
tabular parsers (CSV/TSV/Markdown/SQL-style rows) and structured test-report
parsers (JUnit XML, pytest JSON, Jest JSON) on every host. They emit bounded
marker rows or summaries with exact byte/line recovery, preserve every
failure, and fail open on malformed or non-report input. `off` is a full
disable and returns the input unchanged; legacy `SUTRA_SEARCH=off` skips these
parsers so its output stays byte-identical to the earlier parser set.

### 2. Host Adapter Seam (`core.py`)

**Purpose**: Unified interface between SUTRA core and host-specific adapters

#### Key Functions:
- **`process_result(result, tool_name)`**: Process raw tool execution results
- **`process_text(text, tool_name)`**: Process already-extracted text
- **`restore(request)`**: Execute recovery protocol per `sutra_restore`
- **`outcome_json(outcome)`**: Serialize compression results to JSON

#### Evidence Tool Bypass:
SUTRA recognizes its own tool calls (`sutra_restore`, `sutra_compress`) and
avoids double-processing:
```python
if tool_name in ["sutra_restore", "sutra_compress"]:
    return outcome  # skip processing
```

### 3. Storage (`store.py`)

**Purpose**: Bounded retention of original tool outputs for recovery

#### Key Characteristics:
- **Permission protection**: On POSIX, directory `0700`, files `0600`; Windows relies on user-profile ACLs
- **Encryption at rest**: AES-256-GCM with a per-store sibling keyring (`sutra-store.key`, POSIX `0600`, override `SUTRA_STORE_KEY_FILE`); payloads are ciphertext, metadata stays plaintext
- **Atomic writes**: Write to temp file then rename
- **Opaque recovery IDs**: `su_[0-9a-f]{32}` format — `su_` plus 32 lowercase hex digits; engine ids are the first 128 bits of the payload SHA-256, while host-retainer ids from `Store.host_entry_id` are keyed with a per-store secret (truncated HMAC-SHA256) so they are stable on that install without exposing a raw content hash. Neither is a secret or capability token; all ids are validated against `^su_[0-9a-f]{32}$` before filesystem use
- **Bounded retention**: Configurable entry count, total size, TTL
- **O_NOFOLLOW safety**: Symlink attacks prevented at read time on POSIX (`lstat` checks on Windows)

#### Storage Limits (defaults):
- **Maximum entries**: 2,000 per profile
- **Entry size cap**: 32 MiB per original
- **Total store size**: 128 MiB
- **Retention window**: 7 days (168 hours)

### 4. Recovery Protocol (`recovery.py`)

**Purpose**: Retrieve elided evidence when agents need it

#### Supported Modes:
- **`bytes`**: Exact byte range from original
- **`lines`**: Line range from original
- **`search`**: Literal substring scan (at most 200 chars, 20 matches)
- **`full`**: Entire original when it fits in the response cap (8 KiB default)
- **`field`**: RFC 6901 JSON-pointer scope against the stored original

#### Response Statuses:
- **`ok`**: Successful recovery with content
- **`not_found`**: Entry missing or hash mismatch
- **`expired`**: Entry beyond TTL
- **`too_large`**: Requested range exceeds response cap
- **`unavailable`**: Storage system unavailable
- **`denied`**: Caller session does not own the entry (checked before scope bytes are read)
- **`error`**: Internal processing error

### 5. Exact-Duplicate Reuse (`reuse.py`)

**Purpose**: Replace identical tool results with markers in same session

#### Key Features:
- **Hash-based tracking**: SHA-256 of compressed result
- **Store verification**: Before marking, verify entry exists with matching hash
- **Bounded index**: 64 sessions × 128 digests per process
- **Exclusion rules**: Diffs, JSON, tracebacks never replaced

### 6. Optimization Layer (`orchestrator.py`, `optimize.py`, `preserve.py`, `language.py`, `failure.py`, `scoring.py`)

![SUTRA optimization flow: request anatomy and tool-result compression with an exact recovery marker; diffs stay byte-identical, JSON keeps its shape and tracebacks keep failure lines and stack tail](../assets/optimization-flow.png)

**Purpose**: active-by-default mode-driven second stage that may only accept smaller, validated text; `SUTRA_MODE=off` (or `SUTRA_ENABLED=0`) is a full disable, so no compression, markers, store writes, stats or request edits run; legacy `SUTRA_SEARCH=off` keeps base compression and skips only the optimization plans

#### Key Features:
- **One feature and mode owner**: `mode_policy.py` owns the immutable
  `ModePolicy` table for `off`/`balanced`/`aggressive`/`beast`, covering the
  optimizer search envelope, request-stage policy, adaptive result cap,
  agent-policy level and enhanced-parser gate. `config.py` resolves the
  environment once, selects the profile and applies explicit advanced
  `SUTRA_*` overrides; `orchestrator.py` consumes the optimizer portion and
  keeps `ModePolicy`/`MODE_POLICIES` as compatibility views. `balanced` is the
  installed default; candidates are ranked with `scoring.seof` and the final
  plan is selected with `scoring.sace_select`. See
  [ADR 0001](../adr/0001-mode-policy-seam.md).
- **Deterministic bounds**: the pass count and payload size cap stop the loop,
  not a wall clock; `SUTRA_SEARCH_BUDGET_MS` and the mode budget are recorded
  for compatibility and reporting but do not change which candidate wins
- **Protected spans**: every candidate must still contain the same code fences,
  inline code, URLs, paths, commands, negations, security and error terms,
  numbers and identifiers (`preserve.preservation_ok`); a candidate that loses
  one is rejected, never trimmed
- **Candidates**: line endings, unicode spaces, trailing spaces, blank runs, deep
  indentation, and optionally the wording pass in `language.py` (fixed phrase
  table, prose lines only, skipped above 64 KiB); `aggressive` adds ordered
  pairs and `beast` adds triples within the size cap
- **Scoped failure ledger**: hard failures are recorded per payload shape; after
  three in a row the strategy is skipped for that shape only, and a success
  resets the count. The original text is never mutated by a rejected candidate
- **Fail-open**: an exception inside a strategy or the validator is recorded and
  the loop keeps the last accepted text
- **Decision model**: `scoring.py` holds SROF (`net_benefit`), SEOF (`seof`),
  SACE (`sace_select`) and SMESP (`priority`) plus Pareto comparison; the loop
  uses SEOF for ranking and `bench/maximum.py` uses the Pareto front. See
  [optimization-model.md](optimization-model.md) for the formulas and their
  limits

### 7. Request-Wide Hybrid Optimizer (`hybrid.py`, `prose.py`)

**Purpose**: Active modes optimize the whole outbound provider request against
one immutable baseline rather than treating each surface independently.

- **Layers**: existing recoverable `tool_results` trimming (`prompt.prepare`)
  runs first; the greedy controller then evaluates `instructions`,
  `tool_catalog`, `assistant_history`, `tool_history`, `memory` and conditional
  `policy` layers in fixed order.
- **Preserve-gated prose (`prose.py`)**: deterministic terse-prose compaction
  reuses the wording table, protects code fences, inline code, markers, quotes
  and templates, and requires `preserve.preservation_ok`; it runs deterministically in-process. Memory entries use prose compaction only; instructions use a
  recoverable line-based preview when enabled and retained, otherwise prose
  compaction.
- **Tool catalog**: top-level and nested schema `description` strings are
  compacted and capped; `$schema` annotations are stripped recursively. Tool
  names, schema structure, `required`, `enum`, `default`, types, ordering and
  other keys stay unchanged, and these prose/annotation changes carry no
  recovery marker.
- **Recoverable history and instruction previews**: older assistant messages
  outside `keep_last` and retained instruction text may become recoverable
  previews with a marker and retained id; older tool results beyond the
  request-stage cap are handled by `tool_history` only when a retainer is
  callable. Cited long lines use bounded citation-window excerpts, cited lines
  are capped per mode, closed cited fences are kept whole up to the mode cap or
  excerpted with a valid close, unclosed cited fences refuse, and already
  previewed messages are re-previewed at current budgets preserving existing
  markers. Code fences are never split. Marker ids are written only after the
  layer is selected and the final floor accepts the request. Host-retainer ids
  are keyed per store; engine ids stay content-addressed.
- **Weighted cost and cache guard**: candidates are compared on relative token
  weights (`uncached_input`, `cached_input`, `cache_write`, `output`, `restore`,
  `retry`, configurable through `SUTRA_COST_WEIGHT_*`). A prefix-changing
  rewrite charges `cached_prefix_tokens * max(0, cache_write - cached_input)`
  when the caller supplies cached-prefix state. Weights are relative policy
  defaults, not provider prices; currency requires caller-supplied
  `cost.Pricing`.
- **Greedy controller**: `max_rounds` (6 in every active mode) bounds rounds;
  each layer applies at most once, so a second pass is idempotent. A layer is
  accepted only with positive net weighted saving, its layer thresholds and a
  strictly smaller request. The final request must clear the mode's
  `min_saving_percent` floor and beat the baseline weighted objective; policy-only
  injection may skip the byte floor when its explicit output benefit clears the
  objective.
- **Conditional policy**: the `policy` layer never duplicates a host-frozen
  section and inserts `"SUTRA cost policy"` guidance only when explicit output
  benefit makes it net-positive (or the caller opts in with expected-output
  inputs). It is idempotent and absent in `off`.
- **Fail-open**: invalid input, a layer exception, retention refusal, floor
  refusal or a non-improving result returns the original request unchanged.
  `off` and legacy `SUTRA_SEARCH` profiles keep hybrid disabled.
- **Profiles**: frozen `HybridPolicy` in `mode_policy.py` sets per-mode layer
  thresholds, history bounds, preview sizes, schema/description caps, cache
  guard and policy injection; `sutra config --json` / `sutra mode --json`
  expose it under `mode_features`.
- **Host seams**: Hermes `llm_request`, the HTTP proxy rewrite boundary, the
  `sutra optimize-request` CLI command, and OpenCode's opt-in
  `SUTRA_OPENCODE_SPOKEN_TEXT=1` spoken-text extension. Proxy failures or a
  non-shrinking serialization forward the original bytes.

### 8. Configuration (`config.py`)

**Purpose**: Single-source configuration resolution with per-call defaults

#### Configuration Categories:
- **Compression settings**: `SUTRA_ENABLED`, `SUTRA_MAX_BYTES`, `SUTRA_HEAD_BYTES`, `SUTRA_TAIL_BYTES`
- **Storage settings**: `SUTRA_STORE`, `SUTRA_STORE_DIR`, `SUTRA_STORE_KEY_FILE`, `SUTRA_STORE_TTL_HOURS`, quotas
- **Recovery settings**: `SUTRA_RECOVERY_MAX_BYTES`, `SUTRA_RECOVERY_MAX_MATCHES`
- **Mode and policy settings**: `SUTRA_MODE`, `SUTRA_MODE_FILE`, `SUTRA_POLICY`, `SUTRA_PROMPT`, `SUTRA_REUSE`, `SUTRA_REUSE_MIN_BYTES`

#### Resolution Process:
1. Parse environment variables and resolve the mode and source (`SUTRA_MODE`, then mode file, legacy `SUTRA_SEARCH`, then `balanced`); explicit `SUTRA_MODE=off` or a persisted off mode resolves `enabled: false` exactly like `SUTRA_ENABLED=0`
2. Select the immutable `ModePolicy` profile from `mode_policy.py`, including mode-default result head/tail preview budgets (`6144`/`3072` balanced, `4096`/`2048` aggressive, `3072`/`1536` beast; the `off` table values are inert because off performs no compression)
3. Apply explicit advanced `SUTRA_*` overrides, validation and fallback defaults
4. Return a validated `Config` object, including `mode_features` in JSON output

### 9. Request Stage and Agent Policy (`prompt.py`, `policy.py`)

- **Request-stage trimming (`prompt.py`)**: older recoverable tool results in
  the outbound request are shortened to a head, tail and recovery marker
  against a recovery id; the newest messages and stored conversation are never
  touched. `prompt.prepare` remains the tool-result stage used inside the
  hybrid controller and standalone callers. Active modes enable it through
  `ModePolicy.request`: `balanced` (default) requires a 25% savings floor,
  `aggressive` 10% and `beast` 0%; `off` disables it, and the default
  `keep_last` window is 4/3/2 messages in balanced/aggressive/beast. `SUTRA_PROMPT=0`
  is an explicit override in active modes, and the legacy `SUTRA_SEARCH` path
  keeps its opt-in `SUTRA_PROMPT=1` behavior and historical request caps. Hermes uses `llm_request` and the proxy
  its rewrite boundary; the OpenCode plugin uses
  `experimental.chat.messages.transform` (`sutra shorten-results`), with the
  additive `spoken_texts` extension opt-in for hybrid spoken-text compaction.
- **Agent policy (`policy.py`)**: a bounded guidance section is frozen into
  each new Hermes session through `register_system_prompt_section`. Its level
  follows `ModePolicy.policy_level` (`off`→empty and byte-identical prompt,
  `balanced`→balanced, `aggressive`/`beast`→aggressive); `SUTRA_POLICY` is an
  advanced override in active modes. The text never overrides host, task or
  repository instructions and preserves the safety floor. The hybrid request
  controller can also add the same guidance conditionally at request seams when
  explicit output benefit makes it net-positive. See
  [agent-policy.md](../reference/agent-policy.md).

### 10. Client Adapters

**Purpose**: Translate host-specific tool execution to SUTRA core

#### Hermes Agent:
- **Integration**: Native `tool_execution` middleware
- **Mechanism**: Automatic replacement via Hermes plugin middleware
- **Verification**: CI, scripted-provider E2E (`scripts/e2e/run.sh`)
- **Configuration**: `sutra install --client hermes`

#### Claude Code:
- **Mechanism**: `PostToolUse` hook with `updatedToolOutput` replacement and MCP server for `sutra_restore`
- **Requirements**: Hook installation and a shared store with the MCP server
- **Verification**: Live host test with scripted provider (2.1.268)
- **Configuration**: `sutra install --client claude`

#### OpenCode:
- **Mechanism**: Generated plugin using `tool.execute.after`, `experimental.chat.messages.transform` for the mode-enabled request stage, and a `sutra_restore` tool; the compatible native binding answers the balanced default first, then the plugin falls back to `sutra compress`
- **Configuration**: `sutra install --client opencode` (or `--client openchamber` for OpenChamber)
- **Verification**: OpenCode 1.19.5/1.19.6 scripted-provider host runs with a real Bash tool; real-model tool loop recorded; OpenChamber 2.11.1 bundled OpenCode 2.6.6 host run (tool stage and V2 request stage) with exact restore; V1 request-stage hook plugin-contract tested

#### Codex CLI:
- **Mechanism**: Trusted `PostToolUse` feedback hook (`continue: false`) + MCP recovery
- **Requirement**: One-time `/hooks` trust review
- **Verification**: Live host test with scripted provider and Bash tool call (0.166.0)
- **Configuration**: `sutra install --client codex`

#### OpenClaw:
- **Mechanism**: Generated CommonJS plugin plus sibling `openclaw.plugin.json` manifest, with `agentToolResultMiddleware` (async pre-model tool-result transform), synchronous `tool_result_persist` fallback, `before_tool_call` (`sutra pre-execute`), `after_tool_call`, `message_sending` (compatible native binding first, then `sutra compress`), and a direct-only `sutra_restore` tool
- **Configuration**: `sutra install --client openclaw`
- **Verification**: Isolated OpenClaw 2026.12.4 scripted-provider run with real `exec` tool: 43,718 B → 3,250 B balanced, 1,202 B aggressive/beast; host `sutra_restore` and byte-identical MCP restore; earlier OpenClaw 0.1.0 run 48,436 B → 18,649 B

#### DeepSeek Harness:
- **Mechanism**: Host bundle on `tools/pre-execute` (`python -m sutra pre-execute`) and `tools/post-execute` (`python -m sutra process-result`, or the compiled Node binding when enabled), plus an `mcpManager` registration for `sutra_restore`
- **Configuration**: `sutra install --client dsh` (copies the bundle, attaches it to the profile and composes it inside the profile's agent preset)
- **Verification**: live harness tool-stage sessions and doctor stats (`stage=saved`)

#### MCP Server:
- **Protocol**: JSON-RPC 2.0, protocol `2024-11-05`
- **Purpose**: Explicit compression/restore for non-automatic clients; MCP registration alone does not intercept other tools
- **Implementation**: `mcp.py` / `scripts/sutra-mcp-server.py`

#### CLI Adapter:
- **Purpose**: Subprocess filter and explicit command surface for agents without native adapters
- **Implementation**: `cli.py` / `scripts/sutra-cli.py`
- **Commands**: `compress`, `restore`, `process-result`, `shorten-results`, `pre-execute`, `config`, `map`

## Integration Architecture

### Automatic vs Manual Integration

| Host | Automatic? | Reason |
|------|------------|--------|
| Hermes Agent | Yes | Native `tool_execution` and `llm_request` middleware; full-request hybrid layers |
| Claude Code | Yes | `PostToolUse` hook verified; MCP recovery; tool-result stage only (use proxy for request-wide layers) |
| OpenCode | Yes | Generated plugin (tool stage and request transform; opt-in spoken-text hybrid layers) |
| OpenClaw | Yes | Generated plugin plus manifest (live on 2026.12.4); tool-result stage only |
| Codex CLI | Yes | Trusted hook after one-time `/hooks` trust review; post-call stage only |
| DeepSeek Harness | Yes | Host bundle once attached, loaded and restarted; post-call stage only |
| HTTP proxy | Optional | Separate loopback boundary for full-request optimization when a host exposes no request hook |
| MCP clients | No | Explicit `sutra_compress`/`sutra_restore`; no server-side interception |
| CLI | No | Subprocess filter plus explicit `optimize-request` / `shorten-results` commands |

### Integration Flow

```text
host adapter                    tool execution                    SUTRA core
      │                           runs a tool                         (engine.py, store.py)
      ▼                           raw result                         ↓
   process_result()               │                     classify → rewrite
      │                           ▼                       ↓
   write back                      marker               store original
      │                           marker              id written to store
      ▼                           │                       │
   model sees                     model reads            recovery ready
   smaller result                 smaller result

outbound request (Hermes llm_request / proxy / optimize-request / OpenCode spoken_texts)
      │
      ▼
   baseline snapshot → prompt.prepare tool_results → greedy preserve-gated layers
   (instructions, tool_catalog, assistant_history, tool_history, memory, policy)
      │
      ▼
   weighted cost + cache guard + combined floor → new request or original unchanged
```

## Safety Guarantees

### Diff Protection
- Git patches remain byte-identical
- Multi-file diffs, binary indicators, renames all preserved
- Malformed diff-like content treated as text

### JSON Preservation
- JSON documents decoded and re-encoded
- Schema preserved (arrays stay arrays, keys stay keys)
- Duplicate keys collapse to last value
- Non-critical large string fields can be compressed with a field pointer
- Recognized pytest/Jest JSON test reports are summarized as text with counts and every failure preserved, with a recovery marker; malformed/non-report/zero-test JSON falls open

### Traceback Safety
- Exception type and context preserved
- Stack frames retained in full
- Error end never dropped

### Fail-Open Guarantees
- **Detection failure**: Return original
- **Parser exception**: Return original
- **Malformed input**: Return original
- **Unknown format**: Return original
- **Storage failure**: Return original unchanged with no marker and no id (`recovery-store-failed-kept`)
- **Recovery/marker failure**: Return original unchanged; a marker is never emitted without a retained original (`recovery-*-kept`)

### Request-Wide Optimization Guarantees
- **Immutable baseline**: the caller's request object is never mutated; every
  accepted layer runs on a new copy and a failed final check returns the
  original unchanged.
- **Preservation and schema contract**: prose and description rewrites pass
  `preserve.preservation_ok`; user messages, roles, container keys and non-text
  blocks stay intact; tool names, schema structure, `required`, `enum`,
  `default` and ordering stay unchanged when `$schema` is stripped or
  descriptions compacted.
- **Recoverability stays explicit**: assistant-history and tool-history
  previews use a marker and stored id only after retention succeeds and the
  request is accepted; without a retainer, `tool_history` does nothing. Prose
  compaction of instructions, tool descriptions and memory is preserve-gated
  wording reduction without a recovery marker.
- **Cost and cache guard**: no candidate is accepted without positive net
  weighted saving; a cached-prefix rewrite must pay back its supplied cache
  penalty; the combined request must clear the mode floor.
- **Off and errors**: `off` and legacy profiles disable the controller and
  leave requests byte-identical; any error fails open to the original request.

## Performance Characteristics

### Compression Cost
```
Input size  →  Core compress  →  Store write  →  Marker generation
0.1 KB      0.0 ms          0.0 ms        0.0 ms
10 KB       0.7 ms          0.3 ms        0.0 ms
100 KB      22.1 ms         1.3 ms        0.1 ms
1 MB        170.3 ms        8.8 ms        0.1 ms
5 MB        912.2 ms       49.6 ms        0.1 ms
```

### Storage Retention
- **Per entry**: up to 32 MiB
- **Total store**: 128 MiB
- **Entry lifetime**: 7 days (configurable)
- **Cleanup**: Automatic on access, periodic sweep

### Benchmark Results (Eight Deterministic Fixtures)

| Payload | Before | After | Saved |
|---------|--------|-------|-------|
| 12,000-line command output | 60.9 kB | 9.4 kB | 84.6% |
| JSON tool envelope | 85.9 kB | 19.2 kB | 77.7% |
| Test run, 2,000 cases | 99.8 kB | 3.2 kB | 96.8% |
| 3,000-frame traceback | 359.4 kB | 10.3 kB | 97.1% |
| 432 kB patch | 432.1 kB | 432.1 kB | 0.0% |
| 900-row SQL result | 46.6 kB | 469 B | 99.0% |
| 8,000-line build log | 334.9 kB | 3.2 kB | 99.0% |
| 8,000-item JSON array | 206.9 kB | 206.9 kB | 0.0% |

**Total**: 1.63 MB → 684.7 kB (57.9%)

These are tool-result fixture measurements. Whole-request hybrid measurements
are reproduced by `bench/hybrid_stack.py` and documented in
[hybrid-optimizer-design.md](hybrid-optimizer-design.md).

## Recovery Protocol

### Marker Format
```text
… [sutra: partial · 133,522 bytes elided (large output) · 
   original 151,920 B retained 168h · 
   retrieve: sutra_restore(id="su_3e72c41e…", mode="bytes", start=12259, end=145781)] …
```

### Information Provided
1. **Completeness**: Is this complete or partial?
2. **What missing**: How much was elided and why?
3. **Availability**: Is the original still retained?
4. **How to retrieve**: Exact `sutra_restore` call

A failure line quoted from an elided middle is bounded at 400 characters and,
when cut, ends with ` [sutra: line cut]`. The mark carries no id: it says the
quote continues and is not itself a recovery pointer.

### Recovery Modes
- **`bytes`**: Precise byte range
- **`lines`**: Line range
- **`search`**: Literal substring
- **`full`**: Entire content (if it fits)
- **`field`**: RFC 6901 JSON-pointer scope against the stored original

### Response Bounds
- **Maximum response**: 8 KiB default, 64 KiB hard limit
- **Maximum matches**: 5 lines default, 20 hard limit
- **Individual line cap**: Response cap per line (clipped if longer)

## State Management

### Session State
- **Exact-duplicate reuse index**: Per-process, resets on restart
- **Store state**: Persistent across sessions, profile-isolated
- **Session state**: No shared mutable state between agents

### State Cleanup
- **Storage TTL**: 7 days default, then cleaned on access
- **Index bounds**: 64 sessions × 128 digests
- **Manual cleanup**: `sutra uninstall` removes only SUTRA entries

## Deployment Considerations

### Multi-Profile Isolation
```bash
# Each profile gets its own store directory
$HERMES_HOME/cache/sutra-store/
SUTRA_STORE_DIR/$profile_name/
```

### Security Considerations
- **Store encryption**: AES-256-GCM payloads with a per-store sibling keyring file (`sutra-store.key`, 0600; Python PyCA `cryptography`, Rust `aes-gcm`). Protects a copied store without its key; same-user processes, metadata and a copy including the key are not protected. Legacy v1 plaintext migrates lazily; no secure-erase or compliance claim.
- **Permission protection**: On POSIX, directory `0700`, files `0600`
- **Filesystem protection**: Symlink attacks prevented

### Monitoring
- **Statistics logging**: JSONL file with compression metrics
- **Health checks**: `sutra doctor` validates installation
- **Status reporting**: `sutra status` shows current state

## Future Extensibility

### Parser Framework
SUTRA's parser framework allows extending compression to specific CLI output:
- **Test runners**: Jest, Vitest, Pytest, Cargo test, Go test, plus JUnit XML, pytest JSON and Jest JSON structured reports
- **Compilers**: TypeScript `tsc`, Mypy, Cargo check, Go compiler
- **Runtime errors**: Python traceback, Node.js stack traces
- **Linters**: ESLint
- **Build and DevOps tools**: npm, pnpm, Yarn, Docker, Ansible, Helm, ArgoCD, Flux, Talosctl, Cilium, Istioctl, Velero, OperatorSDK, Kubebuilder, plus CSV/TSV/Markdown/SQL-style tabular output

### Adaptive Budgets
- **Tokenizer selection**: cl100k_base, o200k_base options

### Live-Agent Evaluation
- **A/B testing framework**: `scripts/ab/run.py`
- **Paired experiments**: Control vs treatment
- **Comprehensive metrics**: Task completion, token usage, cost

## References

- [SUTRA README](../../README.md): Product overview and installation
- [Configuration docs](../reference/configuration.md): Complete configuration reference
- [Recovery docs](../reference/recovery.md): Detailed recovery protocol
- [Integrations docs](../integrations/integrations.md): Client-specific integration details
- [Benchmark docs](../development/benchmark.md): Methodology and results
- [Contract docs](../reference/contract.md): Correctness guarantees and tests
- [ADR 0001: One ModePolicy seam](../adr/0001-mode-policy-seam.md): Why one table owns every mode-controlled feature
- [ADR 0002: Python reference engine with optional Rust accelerators](../adr/0002-python-reference-rust-accelerators.md): Historical rationale; 0.1.4 makes the bundled Rust extensions required
- [ADR 0003: Hybrid request-wide cost optimizer](../adr/0003-hybrid-cost-optimizer.md): Why request-wide optimization is one cache-aware, preserving controller
- [Hybrid optimizer design](hybrid-optimizer-design.md): Layers, weighted cost, greedy control and host seams
- [Glossary](../../GLOSSARY.md): Shared domain terms for modes, policy, recovery, adapters and the seam

This architecture document describes SUTRA's deterministic, recoverable tool-output compression and request-wide hybrid optimization while maintaining the safety guarantees required for production AI coding assistance.