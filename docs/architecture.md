# SUTRA Architecture Documentation

## Overview

SUTRA (Less Output. More Signal.) is a deterministic cost-optimization middleware for AI coding agents. Its architecture centers on **recoverable tool-output compression** without model calls, preserving evidence while reducing context growth.

### Core Philosophy
- **Deterministic**: Same input always produces identical compression and markers
- **Recoverable**: Every elided byte can be retrieved when needed
- **Fail-open**: Any error leaves original results untouched
- **Host-agnostic**: Works across Hermes, Claude Code, OpenCode, OpenClaw, Codex CLI, DeepSeek Harness, CLI and MCP clients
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
failure, and fail open on malformed or non-report input. `off` skips them so
its output stays byte-identical to the earlier parser set.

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

### 3. Local Storage (`store.py`)

**Purpose**: Bounded retention of original tool outputs for recovery

#### Key Characteristics:
- **Permission protection**: Directory `0700`, files `0600`
- **Atomic writes**: Write to temp file then rename
- **Content-addressed IDs**: `su_[0-9a-f]{32}` format — `su_` plus the first 128 bits of the payload SHA-256; not a secret or capability token, validated against `^su_[0-9a-f]{32}$` before filesystem use
- **Bounded retention**: Configurable entry count, total size, TTL
- **O_NOFOLLOW safety**: Symlink attacks prevented at read time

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

**Purpose**: active-by-default mode-driven second stage that may only accept smaller, validated text; `off` disables the optimization plans while base compression and recovery remain active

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
  [ADR 0001](adr/0001-mode-policy-seam.md).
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

### 7. Configuration (`config.py`)

**Purpose**: Single-source configuration resolution with per-call defaults

#### Configuration Categories:
- **Compression settings**: `SUTRA_ENABLED`, `SUTRA_MAX_BYTES`, `SUTRA_HEAD_BYTES`, `SUTRA_TAIL_BYTES`
- **Storage settings**: `SUTRA_STORE`, `SUTRA_STORE_DIR`, `SUTRA_STORE_TTL_HOURS`, quotas
- **Recovery settings**: `SUTRA_RECOVERY_MAX_BYTES`, `SUTRA_RECOVERY_MAX_MATCHES`
- **Mode and policy settings**: `SUTRA_MODE`, `SUTRA_MODE_FILE`, `SUTRA_POLICY`, `SUTRA_PROMPT`, `SUTRA_REUSE`, `SUTRA_REUSE_MIN_BYTES`

#### Resolution Process:
1. Parse environment variables and resolve the mode and source (`SUTRA_MODE`, then mode file, legacy `SUTRA_SEARCH`, then `balanced`)
2. Select the immutable `ModePolicy` profile from `mode_policy.py`
3. Apply explicit advanced `SUTRA_*` overrides, validation and fallback defaults
4. Return a validated `Config` object, including `mode_features` in JSON output

### 8. Request Stage and Agent Policy (`prompt.py`, `policy.py`)

- **Request-stage trimming (`prompt.py`)**: older recoverable tool results in
  the outbound request are shortened to a head, tail and recovery marker
  against a recovery id; the newest messages and stored conversation are never
  touched. Active modes enable it through `ModePolicy.request`: `balanced`
  (default) requires a 25% savings floor, `aggressive` 10% and `beast` 0%;
  `off` disables it. `SUTRA_PROMPT=0` is an explicit override in active modes,
  and the legacy `SUTRA_SEARCH` path keeps its opt-in `SUTRA_PROMPT=1`
  behavior. Hermes uses `llm_request`; the OpenCode plugin uses
  `experimental.chat.messages.transform` (`sutra shorten-results`).
- **Agent policy (`policy.py`)**: a bounded guidance section is frozen into
  each new Hermes session through `register_system_prompt_section`. Its level
  follows `ModePolicy.policy_level` (`off`→empty and byte-identical prompt,
  `balanced`→balanced, `aggressive`/`beast`→aggressive); `SUTRA_POLICY` is an
  advanced override in active modes. The text never overrides host, task or
  repository instructions and preserves the safety floor. See
  [agent-policy.md](agent-policy.md).

### 9. Client Adapters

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
- **Configuration**: `sutra install --client opencode`
- **Verification**: OpenCode 1.19.5/1.19.6 scripted-provider host runs with a real Bash tool; real-model tool loop recorded; request-stage hook plugin-contract tested

#### Codex CLI:
- **Mechanism**: Trusted `PostToolUse` feedback hook (`continue: false`) + MCP recovery
- **Requirement**: One-time `/hooks` trust review
- **Verification**: Live host test with scripted provider and Bash tool call (0.166.0)
- **Configuration**: `sutra install --client codex`

#### OpenClaw:
- **Mechanism**: Generated CommonJS plugin with `before_tool_call` (`sutra pre-execute`), `after_tool_call` and `message_sending` (compatible native binding first, then `sutra compress`), plus a `sutra_restore` tool/MCP recovery
- **Configuration**: `sutra install --client openclaw`
- **Verification**: OpenClaw 0.1.0 scripted-provider host run; 2026.11.6 plugin loads but end-to-end trim is unproven

#### DeepSeek Harness:
- **Mechanism**: Host bundle on `tools/pre-execute` (`python -m sutra pre-execute`) and `tools/post-execute` (`python -m sutra process-result`, or the optional native binding), plus an `mcpManager` registration for `sutra_restore`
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
| Hermes Agent | Yes | Native `tool_execution` and `llm_request` middleware |
| Claude Code | Yes | `PostToolUse` hook verified; MCP recovery |
| OpenCode | Yes | Generated plugin (tool and mode-enabled request stage) |
| OpenClaw | Yes | Generated plugin (live trim on 2026.11.6 unverified) |
| Codex CLI | Yes | Trusted hook after one-time `/hooks` trust review |
| DeepSeek Harness | Yes | Host bundle once attached, loaded and restarted |
| MCP clients | No | Explicit `sutra_compress`/`sutra_restore`; no server-side interception |
| CLI | No | Subprocess filter |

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
| 12,000-line command output | 60.9 kB | 18.6 kB | 70.0% |
| JSON tool envelope | 85.9 kB | 19.2 kB | 77.7% |
| Test run, 2,000 cases | 99.8 kB | 18.6 kB | 81.4% |
| 3,000-frame traceback | 359.4 kB | 10.3 kB | 97.1% |
| 432 kB patch | 432.1 kB | 432.1 kB | 0.0% |
| 900-row SQL result | 46.6 kB | 18.5 kB | 60.1% |
| 8,000-line build log | 334.9 kB | 18.6 kB | 94.5% |
| 8,000-item JSON array | 206.9 kB | 206.9 kB | 0.0% |

**Total**: 1.63 MB → 742.7 kB (54.3%)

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
- **Store encryption**: None (tool output can contain secrets)
- **Permission protection**: Directory `0700`, files `0600`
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

- [SUTRA README](../README.md): Product overview and installation
- [Configuration docs](../docs/configuration.md): Complete configuration reference
- [Recovery docs](../docs/recovery.md): Detailed recovery protocol
- [Integrations docs](../docs/integrations.md): Client-specific integration details
- [Benchmark docs](../docs/benchmark.md): Methodology and results
- [Contract docs](../docs/contract.md): Correctness guarantees and tests
- [ADR 0001: One ModePolicy seam](adr/0001-mode-policy-seam.md): Why one table owns every mode-controlled feature
- [ADR 0002: Python reference engine with optional Rust accelerators](adr/0002-python-reference-rust-accelerators.md): Why Python is canonical and native paths decline unsupported cases
- [Glossary](../GLOSSARY.md): Shared domain terms for modes, policy, recovery, adapters and the seam

This architecture document provides the foundation for understanding SUTRA's deterministic, recoverable tool-output compression system while maintaining the safety guarantees required for production AI coding assistance.