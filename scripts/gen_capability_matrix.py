"""Generate docs/reference/capability-matrix.md and docs/reference/capability-matrix.json from one
shared data structure, so the two renderings can never diverge.

Run: python3 scripts/gen_capability_matrix.py   (from the repo root)
"""

from __future__ import annotations

import json

SURFACES = [
    ("engine", "engine (core.process_result)"),
    ("cli", "CLI (scripts/sutra-cli.py)"),
    ("mcp", "MCP (scripts/sutra-mcp-server.py)"),
    ("hermes", "Hermes (__init__.py)"),
    ("claude_code", "Claude Code hook (scripts/sutra-claude-code-hook.py)"),
    ("openclaw", "OpenClaw plugin (openclaw_plugin.js)"),
    ("opencode", "OpenCode plugin (opencode_plugin.js)"),
    ("codex", "Codex hook (scripts/sutra-codex-hook.py)"),
    ("dsh", "DeepSeek Harness (dsh_host_index.js)"),
    ("napi", "napi (rust/sutra-node)"),
]
SURFACE_KEYS = [k for k, _ in SURFACES]
SURFACE_LABELS = {k: v for k, v in SURFACES}

RUNTIME_ROUTES = [
    "`partial` is a process-boundary distinction for the automatic host integrations, "
    "not a reduced feature set. The six automatic hosts — Hermes, Claude Code, OpenCode, "
    "OpenClaw, Codex CLI and DeepSeek Harness — all route tool results to the same "
    "deterministic Python engine and receive the same engine answer and mode behavior.",
    "",
    "Hermes, Claude Code and Codex call the seam in their own Python process. OpenCode, "
    "OpenClaw and DeepSeek Harness delegate through the CLI seam (`sutra compress`, "
    "`python -m sutra process-result`, `python -m sutra pre-execute`), and their Node "
    "adapters may try the optional native binding first. That binding answers "
    "only the balanced default configuration byte-for-byte and declines anything it "
    "cannot reproduce exactly (other modes, token budgets, parser-claimed payloads, "
    "unsupported shapes), so the host falls back to the Python seam and gets the same "
    "answer. Their `partial` cells therefore mean \"same engine, different process "
    "boundary\", not missing compression or mode behavior.",
    "",
    "What differs by host is lifecycle-stage availability: pre-dispatch reuse, request-stage "
    "trimming, post-call compression, message sending and recovery-tool registration "
    "(`docs/integrations/integrations.md`). `missing` for a host capability means the host exposes no "
    "boundary for it. The `napi` surface is the one case where `partial` also names a "
    "genuine native subset: its fast path reproduces the balanced default and declines the "
    "rest to Python; those cells show what the accelerator handles itself.",
]

# status: full | partial | missing | unverified
CAPABILITIES = [
    {
        "id": "mode-off",
        "name": "mode off",
        "group": "Modes",
        "what_full": "Full disable identical to SUTRA_ENABLED=0: no compression, marker, store write, stats record or request edit; restore, stats, doctor, mode and setup keep working and previous entries still restore. Legacy SUTRA_SEARCH=off keeps base compression and skips only search.",
        "surfaces": {
            "engine": ("full",
                       "config.py:resolve sets enabled=False when SUTRA_MODE=off or the persisted mode file is off; engine.py:compress returns the input with rule disabled and core.process_text/process_result take the disabled path before reuse, store or stats",
                       "config.py:_resolve_mode keeps legacy SUTRA_SEARCH=off as mode off/source legacy with enabled true"),
            "cli": ("full",
                    "scripts/sutra-cli.py:90 cmd_compress -> sutra.core.process_text which resolves mode per call; off returns {changed:false, output:input, marker:false, id:null}; process-result/shorten-results/optimize-request/pre-execute are gated the same way",
                    "CLI has no mode flag of its own; it inherits the resolved config"),
            "mcp": ("full",
                    "scripts/sutra-mcp-server.py:97 sutra_compress -> sutra.core.process_text; off returns the input unchanged; sutra_restore keeps reading existing entries",
                    "same seam as CLI"),
            "hermes": ("full",
                       "__init__.py tool_execution -> sutra.core.process_result returns the input object; request_middleware returns None; policy returns an empty section; replay.store_for returns None",
                       "SUTRA_MODE read per call via config.resolve()"),
            "claude_code": ("full",
                            "scripts/sutra-claude-code-hook.py checks sutra.configuration().enabled and returns {}; core.process_result is also disabled",
                            "hook inherits resolved mode"),
            "openclaw": ("partial",
                         "openclaw_plugin.js reads `sutra config --json` once per process and skips the native binding, pre-execute, after_tool_call, agentToolResultMiddleware, tool_result_persist and message_sending when enabled is false; restore still runs",
                         "same engine answer as every host; the plugin gates its stages on the resolved config"),
            "opencode": ("partial",
                         "opencode_plugin.js reads `sutra config --json` once per process and skips tool.execute.after and messages.transform/`sutra shorten-results` when enabled is false; restore still runs",
                         "same engine answer as every host; the plugin gates its stages on the resolved config"),
            "codex": ("full",
                      "scripts/sutra-codex-hook.py checks sutra.configuration().enabled and returns {}; core.process_text is also disabled",
                      "hook inherits resolved mode"),
            "dsh": ("partial",
                    "post-execute and pre-execute read `config --json` once per process and skip the native binding and Python seams when enabled is false; the Python seam itself also returns the input unchanged",
                    "delegates to the CLI seam (dsh_host_index.js `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-node/src/lib.rs:77 process_result takes mode, policy_mode, search_mode, search_passes, search_budget_ms, search_overhead, json_items, reuse, max_tokens and quota settings; pipeline.rs configuration_is_reproducible accepts only the balanced default and declines any other mode or a max_tokens budget; the plugins skip the native path when config enabled is false",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead — mode behavior is preserved through the fallback"),
        },
    },
    {
        "id": "mode-balanced",
        "name": "mode balanced",
        "group": "Modes",
        "what_full": "Formatting + wording, two passes, single candidates only; reuse limited to SAFE_TO_REUSE; default installed mode.",
        "surfaces": {
            "engine": ("full",
                       "mode_policy.py:270 balanced passes=2 plans=(format,wording) reuse=safe; engine.py:1650 compress -> _compress_impl:1345 runs the search when policy.passes>0",
                       "default mode when nothing is set (mode_policy.py:28 DEFAULT_MODE=balanced; config.py:105 re-exports it)"),
            "cli": ("full", "same seam; mode resolved per call (config.py:564)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam; balanced search runs for text payloads", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no mode logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no mode logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the host receives the engine's balanced-mode answer byte for byte",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/pipeline.rs process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "balanced with default settings answers byte-identically (tests/test_native_parity_modes.py::test_default_fast_path_answers_natively); any other setting declines to the seam"),
        },
    },
    {
        "id": "mode-aggressive",
        "name": "mode aggressive",
        "group": "Modes",
        "what_full": "Formatting + wording, four passes, ordered pair combinations; reuse allows SAFE_TO_REUSE or REQUIRES_REVALIDATION.",
        "surfaces": {
            "engine": ("full",
                       "mode_policy.py:275 aggressive passes=4 combine=True plans=(format,wording,format+wording) reuse=revalidate; engine.py:1650 compress -> _compress_impl:1345 runs search",
                       ""),
            "cli": ("full", "same seam (config.py:564)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no mode logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no mode logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485); the engine seam applies aggressive mode (mode_policy.py:275) via _compress_impl (engine.py:1345), so the host receives the engine's answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/pipeline.rs process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead"),
        },
    },
    {
        "id": "mode-beast",
        "name": "mode beast",
        "group": "Modes",
        "what_full": "Eight passes, pair and triple combinations, whole deterministic candidate space within the size cap; reuse allows revalidate.",
        "surfaces": {
            "engine": ("full",
                       "mode_policy.py:281 beast passes=8 combine=True triple=True plans=(format,wording,format+wording) reuse=revalidate; engine.py:1650 compress -> _compress_impl:1345 runs search",
                       ""),
            "cli": ("full", "same seam (config.py:564)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no mode logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no mode logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485); the engine seam applies beast mode (mode_policy.py:281), so the host receives the engine's answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/pipeline.rs process_text reproduces balanced-mode elision+formatting+wording byte for byte and declines any other mode or a max_tokens budget",
                     "answers balanced mode exactly; declines off/aggressive/beast so the Python seam answers instead"),
        },
    },
    {
        "id": "wording",
        "name": "wording (prose compression)",
        "group": "Strategies / formulas",
        "what_full": "Deterministic prose compression (verbose-phrase table, subordination compaction, line-opening reminder removal), SPC-validated, runs in balanced/aggressive/beast.",
        "surfaces": {
            "engine": ("full",
                       "orchestrator.py:_wording_strategy wraps language.compress_text; engine.py:1225 _apply_search runs orchestrator.optimize_text which includes wording in balanced+; preserve.preservation_ok gates every candidate (preserve.py:268)",
                       ""),
            "cli": ("full", "same seam; wording runs when mode active and payload is prose (engine.py:1650 compress)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam search", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce); wording only when mode active", "no wording logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no wording logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), which runs the engine's full search including wording (orchestrator.py:179 _wording_strategy, registered at :218); the host receives the engine's wording answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-node/src/lib.rs:46 compress_text exposes port::compress_text (wording) as an napi function",
                     "napi exposes the pass but does not mode-gate or combine it; called explicitly by the host"),
        },
    },
    {
        "id": "ponytail",
        "name": "ponytail (pre-call reuse decision)",
        "group": "Strategies / formulas",
        "what_full": "Before a tool call executes, the host asks whether an identical call already produced a stored result; a deny quotes a recovery id the agent can restore instead of re-running. Requires a host pre-dispatch frame.",
        "surfaces": {
            "engine": ("missing",
                       "core.py:358 process_text compresses results; it never skips a call. Ponytail is decided by orchestrator.py:563 decide_execution (redundancy.py:224 classify) and executed only where a host has a pre-dispatch frame.",
                       "no pre-dispatch frame in the engine"),
            "cli": ("missing", "scripts/sutra-cli.py is a subprocess filter; no pre-call hook exists", "a shell pipeline cannot see a call before it runs"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore; no pre-call classification", "MCP servers see only requests addressed to them (integrations.md)"),
            "hermes": ("full",
                       "__init__.py:195 tool_execution calls replay.store.lookup BEFORE next_call (replay.py:259) and returns the stored value on a hit; orchestrator.py:563 decide_execution / redundancy.py:224 classify gate SAFE_TO_REUSE/REQUIRES_REVALIDATION",
                       "Hermes tool_execution is the only shipped pre-dispatch frame (integrations.md)"),
            "claude_code": ("missing",
                            "PostToolUse is post-call only; integrations.md: \"a post-call stage cannot prevent anything\"",
                            "Claude Code has no pre-call hook"),
            "openclaw": ("partial",
                         "openclaw_plugin.js:848 before_tool_call runs `pre-execute` and blockFor can deny an exact recorded read repeat (openclaw_plugin.js:670)",
                         "only exact recorded read repeats are blocked; not the full redundancy classification; the recorded 2026.12.4 trim run exercised the middleware and sutra_restore, not before_tool_call"),
            "opencode": ("missing",
                         "opencode_plugin.js has tool.execute.after only (post-call); OpenCode pre-call hook not exercised (integrations.md)",
                         "OpenCode exposes no pre-dispatch boundary SUTRA can use"),
            "codex": ("missing", "Codex PostToolUse is post-call only; cannot skip a call that already ran", "no pre-call hook"),
            "dsh": ("partial",
                    "dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1663 _pre_execute) and returns {kind:\"deny\"} quoting the recovery id (dsh_host_index.js:258-280)",
                    "host runs pre-execute waterfall in JS; delegates classification to `python -m sutra pre-execute`"),
            "napi": ("missing", "rust/sutra-node exposes no pre-execute or classification napi function", "napi is per-text-block compression only"),
        },
    },
    {
        "id": "spc",
        "name": "SPC — preservation constraint",
        "group": "Strategies / formulas",
        "what_full": "Every candidate is checked with preserve.preservation_ok against the start-of-run text; protected spans (code, URLs, paths, commands, negations, security, errors, identifiers; numbers by count) must survive.",
        "surfaces": {
            "engine": ("full",
                       "preserve.py:268 preservation_ok called on every candidate (optimize.py:_evaluate, orchestrator.py:_decide); engine.py:1293 JSON re-parse guard keeps the format invariant",
                       "SPC is the exact half of the constraint; confidence floor via scoring.seof quality (scoring.py:143)"),
            "cli": ("full", "same seam; search candidates validated before applied (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam; request_middleware preserves recovery ids (__init__.py:229)", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam validation", ""),
            "openclaw": ("partial", "delegates validation to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not re-validate spans itself"),
            "opencode": ("partial", "delegates validation to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not re-validate spans itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam validation", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam runs preserve.preservation_ok (preserve.py:268) on every candidate and the host receives the SPC-checked answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/preserve.rs ports preserve.preservation_ok; pipeline.rs refine checks preserve::preserved(planned, candidate) == Some(true) for formatting and wording candidates; ambiguous Unicode returns None and the path declines to Python",
                     "native candidate validation is SPC-checked; the remaining partial is accelerator coverage because unsupported/ambiguous inputs fall back to the Python seam"),
        },
    },
    {
        "id": "srof",
        "name": "SROF — net benefit",
        "group": "Strategies / formulas",
        "what_full": "A plan is applied only when measured byte saving minus overhead is positive; overhead is nominal (fixed) or measured (share of budget), both dimensionless ratios.",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:138 net_benefit; orchestrator.py:385 search_overhead and :475 benefit = net_benefit(fraction, overhead); plan rejected when benefit<=0",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no SROF logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no SROF logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam applies SROF (scoring.py:138) and rejects any plan without positive net benefit",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no SROF", "size-only decision"),
        },
    },
    {
        "id": "seof",
        "name": "SEOF — efficiency score",
        "group": "Strategies / formulas",
        "what_full": "Candidates ranked by Q·ΔC/(1+O+R); used for candidate ranking in the search loop (fixed nominal overhead, so ranking is host-load independent).",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:143 seof; optimize.py:266 _seof ranks candidates; optimize.py:319 _search_chains picks best by -_seof then name",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no SEOF logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no SEOF logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam applies SEOF (scoring.py:143)",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no SEOF", "size-only decision"),
        },
    },
    {
        "id": "sace",
        "name": "SACE — strategy selection",
        "group": "Strategies / formulas",
        "what_full": "Cheapest admissible candidate selected under quality floor (min_quality=1.0) and risk ceiling (max_risk=0.0); ties break on name for determinism.",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:167 sace_select; orchestrator.py:401 _decide calls sace_select and records the chosen plan",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no SACE logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no SACE logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam applies SACE (scoring.py:167) to pick the cheapest admissible candidate",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no SACE", "size-only decision"),
        },
    },
    {
        "id": "smESP",
        "name": "SMESP — maximum-effort search ordering",
        "group": "Strategies / formulas",
        "what_full": "Plans are ordered by priority = applicable·expected savings·reuse value / (1+search overhead) before evaluation; budget (passes), not probability, stops the loop.",
        "surfaces": {
            "engine": ("full",
                       "scoring.py:157 priority; orchestrator.py:322 _ordered_plans sorts by priority with deterministic name tie-break",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no SMESP logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no SMESP logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam applies SMESP (scoring.py:157) to order plans",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no SMESP", "size-only decision"),
        },
    },
    {
        "id": "combined-search",
        "name": "combined strategy search (pairs / triples)",
        "group": "Strategies / formulas",
        "what_full": "When no single strategy is accepted, ordered pairs are tried (beast also tries triples), capped by payload size not clock (PAIR_MAX_BYTES 256 KiB, TRIPLE_MAX_BYTES 64 KiB).",
        "surfaces": {
            "engine": ("full",
                       "optimize.py:319 _search_chains enumerates pairs/triples; optimize.py:37 PAIR_MAX_BYTES=256KiB, :39 TRIPLE_MAX_BYTES=64KiB; mode_policy.py:261-286 MODE_POLICIES sets combine/triple by mode",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no combination logic in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no combination logic in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam runs combined pair/triple search (optimize.py:602 _search_chains)",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text applies one formatting pass and one wording pass; no pairs/triples", "no combination search in napi"),
        },
    },
    {
        "id": "classification",
        "name": "payload classification (empty / patch / json / traceback / text)",
        "group": "Detection / classification",
        "what_full": "classify() names the payload kind conservatively (unknown text is \"text\"); kind routes the correct compression rule (diff-kept, json-kept, traceback elision, head/tail).",
        "surfaces": {
            "engine": ("full",
                       "engine.py:400 classify; engine.py:39-42 KIND_EMPTY/KIND_PATCH/KIND_JSON/KIND_TRACEBACK/KIND_TEXT; engine.py:1071 _compress_impl branches on cls.kind",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not classify"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not classify"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam classifies (engine.py:404 classify) and routes each kind to its rule",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial", "rust/sutra-node/src/lib.rs:10 find and :21 parser_order expose parser detection; lib.rs:40 looks_like_patch exposes patch detection", "no full empty/json/traceback/text classification napi function"),
        },
    },
    {
        "id": "parsers",
        "name": "parser detection (30 parsers)",
        "group": "Detection / classification",
        "what_full": "PARSER_REGISTRY detects 30 structured parsers (Ansible, Helm, ArgoCD, Flux, Talosctl, Cilium, Istioctl, Velero, Kubebuilder, OperatorSdk, tsc, jest, vitest, pytest, cargo-test, go-test, mypy, cargo-check, go-compiler, Python traceback, Node stack trace, ESLint, npm, pnpm, yarn, docker-build, JUnit XML, pytest JSON, Jest JSON, tabular CSV/TSV/Markdown/SQL rows); parser output is compressed structure-aware, and the four newer parsers are active-mode only so off stays byte-identical.",
        "surfaces": {
            "engine": ("full",
                       "parsers.py PARSER_REGISTRY (30 registered, verified); engine.py _compress_impl calls PARSER_REGISTRY.find(text, mode_active=...) for TEXT payloads and find_json_report(text) before JSON handling; parser.compress",
                       "parser registry frozen after registration; off is a full disable and legacy SUTRA_SEARCH=off skips the four active-mode-only parsers"),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not detect parsers"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not detect parsers"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam runs the 30 parsers (parsers.py PARSER_REGISTRY, engine.py Parser.compress)",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial", "rust/sutra-node/src/lib.rs:10 find and :21 parser_order wrap the Rust scanner (parsers-rs) and are exposed as napi functions", "detection exposed, but process_text bails parser-matched payloads to Python rather than compressing them natively"),
        },
    },
    {
        "id": "ansi",
        "name": "ANSI cleanup",
        "group": "Detection / classification",
        "what_full": "ANSI escape sequences stripped before classification/elision (engine.strip_ansi); applied to kept head and tail in _elide_middle.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:199 strip_ansi; engine.py:1071 work = strip_ansi(text) in _compress_impl; engine.py:817 clean_head_text/clean_tail stripped in _elide_middle_python",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not strip ANSI itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not strip ANSI itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam strips ANSI (engine.py:200 strip_ansi) before classification/elision; the host receives the engine's ANSI-cleaned answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("full",
                     "tests/test_node_binding.py::test_native_answers_ansi_byte_identically: an ANSI payload over budget is stripped, deduped and head/tail elided natively, byte-identical to the Python seam's output, with the same recovery id and retained original",
                     "native answers ANSI exactly: escapes stripped before elision, byte-identical to the seam"),
        },
    },
    {
        "id": "dedupe",
        "name": "repetition collapse (dedupe)",
        "group": "Detection / classification",
        "what_full": "Runs of identical consecutive lines collapsed (keeping 2), with a recoverable marker quoting the omitted line range (engine.collapse_repeats).",
        "surfaces": {
            "engine": ("full",
                       "engine.py:578 collapse_repeats; engine.py:817/827 collapse_repeats applied to kept head and tail in _elide_middle_python; rules \"dedupe\" and \"head-tail+dedupe\" (engine.py:1160-1165)",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not dedupe itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not dedupe itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam collapses repeats (engine.py:582 collapse_repeats) with a recoverable marker; the host receives the engine's deduped answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("full",
                     "tests/test_node_binding.py::test_native_answers_dedupe_byte_identically: many exactly repeated lines over budget are collapsed natively (keeping 2, with a line-range marker), byte-identical to the Python seam's output, with the same recovery id and retained original",
                     "native answers dedupe exactly: repeats collapsed with a recoverable marker, byte-identical to the seam"),
        },
    },
    {
        "id": "head-tail",
        "name": "head/tail elision",
        "group": "Detection / classification",
        "what_full": "Oversized results kept as head + marker + tail, marker quotes a recovery id; head/tail clamped to fit max_bytes including the marker; salient failure lines quoted from the elided middle for tracebacks.",
        "surfaces": {
            "engine": ("full",
                       "engine.py _compress_impl uses the shared Rust plan when eligible, with _limits, _traceback_limits, _elide_middle and _marker_line as fallback",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam; markers quoted so Hermes Tool Search can restore", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not elide itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not elide itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam performs head/tail elision (engine.py:1345 _compress_impl) and quotes a recovery id; the host receives the engine's answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/pipeline.rs process_text runs compress_plain which performs head/tail elision and retains the original under a content-addressed id (pipeline.rs recovery_id, sutra_store::retain)",
                     "unsupported documents, traces and parser payloads use Python"),
        },
    },
    {
        "id": "json",
        "name": "JSON (json-kept / json-fields / json-compact)",
        "group": "Detection / classification",
        "what_full": "JSON documents are compressed structure-aware: json-fields compresses large string fields with a quoted field pointer; json-compact drops pretty-print whitespace; json-kept keeps the document byte-identical when no safe rewrite fits; output always re-parses.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:1084-1129 JSON branch in _compress_impl: json-fields (rule set at engine.py:1106), json-compact (_compact_json at engine.py:830), json-kept (engine.py:1127); final guard engine.py:1293 reverts if output no longer parses",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not handle JSON itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not handle JSON itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam handles JSON (engine.py:1084-1129); the host receives the engine's JSON answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/json_fields.rs compress_json_document parses a JSON object with exactly one qualifying large string field and no floats, scopes the marker to that field and re-checks that the output parses",
                     "other JSON shapes (list roots, multiple fields, floats, compaction) decline to the Python seam; no document is byte-sliced"),
        },
    },
    {
        "id": "traceback",
        "name": "traceback handling",
        "group": "Detection / classification",
        "what_full": "Tracebacks detected and elided head/tail with a minimum 1 KiB error tail kept; salient differing lines from the elided middle quoted; recovery by byte range or line range.",
        "surfaces": {
            "engine": ("full",
                       "engine.py _compress_impl selects core_rs.compress_traceback with _traceback_limits and _TRACEBACK_LINE_RE as fallback",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not special-case tracebacks"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not special-case tracebacks"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam handles tracebacks (engine.py:1345 _compress_impl); the host receives the engine's traceback answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial", "rust/sutra-core/src/plain.rs compress_traceback keeps the exception tail and quotes unique frames", "declines ANSI, unsupported line breaks and further search rewrites"),
        },
    },
    {
        "id": "diff-protection",
        "name": "diff protection",
        "group": "Safety / recovery",
        "what_full": "Patch/diff payloads are returned byte-identical (rule diff-kept); line-number-prefixed Hermes diffs still protected; the optimizer never touches patches.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:409 classify returns KIND_PATCH; engine.py:1074-1075 diff-kept; engine.py:252 _looks_like_patch plus Rust engine-rs patch detector (engine.py:233 _load_rust_patch_detector)",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam; Hermes read_file N| prefixes handled by _LINE_NUMBER_PREFIX_RE (engine.py:264)", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not detect diffs itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not detect diffs itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam protects diffs (engine.py:1081-1082 diff-kept); the host receives the diff byte-identical",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("full", "rust/sutra-core/src/pipeline.rs:417 process_text returns None for any patch at :419, before the JSON path, the parser scan and elision; rust/sutra-node/src/lib.rs:40 exposes looks_like_patch", "tests/test_node_binding.py::test_native_declines_a_git_diff_keeps_it_byte_identical proves a git diff is declined natively and kept byte-identical by the Python seam (rule diff-kept); this is the processResult → process_text path, unlike the dsh row, which covers the Python-bound compress_plain export (rust/core-rs/src/lib.rs) with no such guard and is not what napi calls"),
        },
    },
    {
        "id": "patch-detect",
        "name": "patch detection",
        "group": "Safety / recovery",
        "what_full": "_looks_like_patch detects git/unified/plain diffs (diff --git, --- / +++, @@ hunks, change commands with < and > rows); the Rust engine-rs detector is used when built, Python reference otherwise.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:252 _looks_like_patch; engine.py:233 _load_rust_patch_detector loads rust/engine-rs; engine.py:264 _looks_like_patch_python reference",
                       ""),
            "cli": ("full", "same seam (engine.py:1650)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not detect patches itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not detect patches itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam runs `_looks_like_patch` (engine.py:256 _looks_like_patch) and protects detected patches",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("full", "rust/sutra-node/src/lib.rs:40 looks_like_patch napi function wraps sutra-core patch.rs; used by pipeline.rs search_layer", "detection function exposed and used"),
        },
    },
    {
        "id": "preservation",
        "name": "protected-content preservation (preserve.preservation_ok)",
        "group": "Safety / recovery",
        "what_full": "protected_spans/counts extract code fences, inline code, URLs, paths, commands, negations, security terms, errors, identifiers; candidate must preserve all strict spans and not reduce number count (preserve.py).",
        "surfaces": {
            "engine": ("full",
                       "preserve.py:268 preservation_ok; preserve.py:23 STRICT_KINDS / PROTECTED_KINDS; preserve.py:41 _analyse; called per candidate (optimize.py:_evaluate)",
                       ""),
            "cli": ("full", "same seam (engine.py:1650 -> orchestrator search)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "plugin does not run preservation_ok itself"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "plugin does not run preservation_ok itself"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam runs preserve.preservation_ok (preserve.py:268) on every candidate; the host receives the SPC-checked answer",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no preservation_ok port; only marker/id/size guards", "no protected-span validation in napi"),
        },
    },
    {
        "id": "validation",
        "name": "validation (format invariant + fail-open)",
        "group": "Safety / recovery",
        "what_full": "A JSON input must remain JSON after any rewrite (engine.py final guard); every engine failure returns the original (fail-open); never raises into the host.",
        "surfaces": {
            "engine": ("full",
                       "engine.py:1293 final JSON re-parse guard reverts to original; engine.py:1650 compress try/except returns original on failure; core.py:358 process_text try/except fail-open",
                       ""),
            "cli": ("full", "scripts/sutra-cli.py:110 process_text fail-open; exit 1 only on internal failure/unreadable input (scripts/sutra-cli.py:83 _read_input)", ""),
            "mcp": ("full", "scripts/sutra-mcp-server.py:97 process_text inside handle; JSON-RPC errors returned as envelopes, never crashes (scripts/sutra-mcp-server.py:102-152)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution try/except fail-open; request_middleware try/except returns None (__init__.py:229)", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 process_result wrapped in try/except; _noop returns {} on any failure (scripts/sutra-claude-code-hook.py:119-154)", ""),
            "openclaw": ("partial", "openclaw_plugin.js:433 compressOnce, :441 compressOnceSync, :914 agentToolResultMiddleware and :966 message_sending fail open; validation delegated to the native/CLI seam",
                         "plugin catches errors and leaves the original; engine validation runs in the seam"),
            "opencode": ("partial", "opencode_plugin.js:400/433/471 try/catch fail open; validation delegated to the native/CLI seam",
                         "plugin catches errors and leaves the original; engine validation runs in the seam"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 process_text inside try/except in main (scripts/sutra-codex-hook.py:73-109)", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam validates (engine.py:1650 compress; JSON re-parse guard at :1326-1329)",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-core/src/pipeline.rs process_text returns None (keep original) on any decline or failure; refine validates candidate edits with preserve::preserved; json_fields re-parses the rewritten document; native falls back to the Python seam",
                     "native fails closed by declining; unsupported shapes and ambiguous input are validated by the Python seam"),
        },
    },
    {
        "id": "recovery",
        "name": "recovery (sutra_restore; TTL / size limits)",
        "group": "Safety / recovery",
        "what_full": "sutra_restore protocol with statuses ok/not_found/expired/too_large/unavailable/denied/error; modes bytes/lines/search/full/field; response capped (default 8 KiB, hard 64 KiB); max 5 matches (hard 20); TTL 168 h default; store entry cap 32 MiB. Restore is session-bound: the caller's host-supplied session must match an owner (writer session_id or callers[] session on reuse); mismatches are denied before scope bytes are read, with explicit --unscoped / SUTRA_RESTORE_UNSCOPED=1 local escape for owned entries with no caller session.",
        "surfaces": {
            "engine": ("full",
                       "core.py:193 _compress_and_store retains under content-addressed id; core.py:259 store_max_entry_bytes refusal; engine.py:103 Ref.ttl_hours; store.py:1408 get enforces TTL and derives Entry.owners from session_id + callers[] (store.py:1872 _owners); recovery.py:192 _authorization_error denies cross-session before scope bytes; recovery.py:228 restore implements all statuses/modes",
                       ""),
            "cli": ("full", "scripts/sutra-cli.py:116 cmd_restore passes --session-id / --unscoped to sutra.core.restore; explicit statuses are results not failures; recovery.py:104 _lookup_error maps statuses",
                       ""),
            "mcp": ("full", "scripts/sutra-mcp-server.py:142 sutra_restore -> sutra.core.restore (:150) without reading session args; operator env SUTRA_RESTORE_UNSCOPED opts local stdio into unscoped recovery", ""),
            "hermes": ("full", "__init__.py:308 register registers sutra_restore with TOOL_SCHEMA (recovery.py:40) -> recovery.handle_tool_call (recovery.py:590), which reads the host session_id kwarg", ""),
            "claude_code": ("partial",
                            "hook stores entries with the payload session_id (scripts/sutra-claude-code-hook.py:138); recovery is via the separately installed MCP server whose installer sets SUTRA_RESTORE_UNSCOPED=1 for local stdio (claude_code.py:265-270)",
                            "the hook does not expose sutra_restore"),
            "openclaw": ("full",
                         "openclaw_plugin.js:1000 registerTool sutra_restore passes the host tool-context session to `restore` CLI -> core.restore (openclaw_plugin.js:1052-1070)",
                         ""),
            "opencode": ("full",
                         "opencode_plugin.js:571 sutra_restore tool backed by `restore` CLI; :550-554 passes host tool-context session -> core.restore",
                         ""),
            "codex": ("partial",
                      "Codex recovery goes through the MCP server installed by codex.py with SUTRA_RESTORE_UNSCOPED=1 (codex.py:332-336); the hook itself does not expose restore",
                      "hook compresses only; restore via MCP"),
            "dsh": ("partial",
                    "dsh_host_index.js:342 mcpManager.register sutra_restore backed by `python -m sutra.mcp` with SUTRA_RESTORE_UNSCOPED=1 for the local stdio boundary",
                    "host registers `sutra_restore` in-process; the restore call goes to `python -m sutra.mcp`"),
            "napi": ("partial",
                     "sutra_store::retain verifies original bytes and TTL on reuse. Restore uses Python CLI/MCP",
                     "napi retains originals but cannot restore them"),
        },
    },
    {
        "id": "retention",
        "name": "retention / store",
        "group": "Safety / recovery",
        "what_full": "Bounded original-output store: TTL (default 168 h), max entry 32 MiB, total quota 128 MiB, max 2000 entries, 0700 dir / 0600 files, atomic writes, SHA-256 verification, sweep oldest-first on quota.",
        "surfaces": {
            "engine": ("full",
                       "core.py:281 _compress_and_store -> store.put; store.py:591 put enforces max_entry_bytes/TTL/quota; store.py:1408 get enforces TTL; store.py:prune quota sweep oldest-first",
                       ""),
            "cli": ("full", "same seam; store dir from config.resolve() store_dir (config.py:564)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam; store under $HERMES_HOME/cache/sutra-store (config.py:hermes_home/cache_dir)", ""),
            "claude_code": ("full", "same seam via hook (scripts/sutra-claude-code-hook.py:138); store shared with MCP via SUTRA_STORE_DIR (integrations.md Claude Code)", ""),
            "openclaw": ("partial", "delegates to seam store via `sutra compress` subprocess (openclaw_plugin.js:433 compressOnce)", "plugin does not manage the store itself"),
            "opencode": ("partial", "delegates to seam store via `sutra compress` subprocess (opencode_plugin.js:400 compressOnce)", "plugin does not manage the store itself"),
            "codex": ("full", "same seam via hook (scripts/sutra-codex-hook.py:97)", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam stores under core.py:193 _compress_and_store with TTL, entry cap, quota and atomic SHA-256-verified writes (store.py:591 put)",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial",
                     "rust/sutra-store/src/lib.rs validates the content ID, writes data before metadata and checks TTL on reuse",
                     "native storage lacks quota and pruning"),
        },
    },
    {
        "id": "reuse-cache",
        "name": "reuse cache (exact-duplicate within a session)",
        "group": "Safety / recovery",
        "what_full": "Exact-repeat results within one session replaced by a small marker quoting the earlier recovery id; hit verified against store (existence, size, hash, TTL); bounded 64 sessions x 128 digests, in-memory only.",
        "surfaces": {
            "engine": ("full",
                       "core.py:389 reuse.lookup before compression; core.py:412 remember after storing; reuse.py:124 lookup / :84 remember; reuse.py:47 REUSABLE_RULES (head-tail, dedupe, ansi only)",
                       ""),
            "cli": ("full", "same seam (core.py:358 process_text)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam; replay store is separate Ponytail (see ponytail row)",
                       "exact-duplicate reuse cache runs in the seam"),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no reuse cache in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no reuse cache in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam runs the reuse cache (reuse.py:124 lookup, :84 remember); the host receives the answer the reuse-checked seam produces",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no reuse cache", "no reuse cache in napi"),
        },
    },
    {
        "id": "redundancy",
        "name": "redundancy checks (call classification)",
        "group": "Safety / recovery",
        "what_full": "redundancy.classify classifies a repeated call as SAFE_TO_REUSE / REQUIRES_REVALIDATION / MUST_EXECUTE / UNKNOWN from dependency snapshots; mandatory commands (tests, lint, type checks, security scans) never skipped.",
        "surfaces": {
            "engine": ("full",
                       "redundancy.py:224 Ledger.classify; redundancy.py:59-62 SAFE_TO_REUSE/REQUIRES_REVALIDATION/MUST_EXECUTE/UNKNOWN; orchestrator.py:563 decide_execution consumes it",
                       ""),
            "cli": ("partial",
                    "cli.py:1732 _process_result / cli.py:1663 _pre_execute uses calls.lookup and core.py:420 _calls.remember records call identity; cli pre-execute command exists",
                    "CLI records call identity but classification is exercised by the Hermes/DSH pre-dispatch seam"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only compress/restore; no call classification", "MCP has no pre-call boundary"),
            "hermes": ("full", "__init__.py:195 tool_execution uses replay.store.lookup before next_call; decide_execution/classify gate the deny (orchestrator.py:563)", ""),
            "claude_code": ("missing", "PostToolUse is post-call only; no redundancy classification in the hook", "no pre-call boundary in Claude Code"),
            "openclaw": ("partial",
                         "openclaw_plugin.js:848 before_tool_call runs `pre-execute` and blocks exact recorded read repeats (blockFor)",
                         "only exact recorded read repeats, not full redundancy classification"),
            "opencode": ("missing", "opencode_plugin.js has no pre-call hook; OpenCode pre-call unverified (integrations.md)", "no pre-call boundary"),
            "codex": ("missing", "Codex PostToolUse is post-call only; no redundancy classification", "no pre-call boundary"),
            "dsh": ("partial",
                    "dsh_host_index.js tools/pre-execute runs `python -m sutra pre-execute` (cli.py:1663) and denies on a recorded repeat",
                    "spawns `python -m sutra pre-execute`; the surface does not implement redundancy in its own process"),
            "napi": ("missing", "rust/sutra-node exposes no classification or pre-execute napi function", "napi is per-text-block compression only"),
        },
    },
    {
        "id": "telemetry",
        "name": "telemetry / stats",
        "group": "Telemetry / config",
        "what_full": "Compression ratio, tokens saved, latency, recovery counts, strategy selection emitted via OpenTelemetry (opt-in); metrics.snapshot aggregates compression/restores/cleanup/store usage.",
        "surfaces": {
            "engine": ("full",
                       "telemetry.py record_compression/record_strategy/record_recovery; engine.py:1333 telemetry.record_compression and :1340 record_strategy on every compress",
                       "telemetry off by default (config.py:165 DEFAULT_TELEMETRY_ENABLED=False)"),
            "cli": ("full", "scripts/sutra-cli.py:131 cmd_config prints resolved config; metrics.snapshot (metrics.py:536) aggregates store usage", ""),
            "mcp": ("full", "same seam; core.py:_record_compression -> metrics.record_compression (core.py:74)", ""),
            "hermes": ("full", "__init__.py:155 metrics_snapshot; api_usage (__init__.py:286) record_provider_usage; record_request_rewrite (metrics.py:127)", ""),
            "claude_code": ("partial", "telemetry via seam; doctor reports compressed/restored bytes", "no host-level telemetry in the hook itself"),
            "openclaw": ("partial", "telemetry via seam subprocess; doctor CLI roundtrip reports compressed bytes", "no host-level telemetry in the plugin"),
            "opencode": ("partial", "telemetry via seam subprocess; doctor probe reports compressed bytes", "no host-level telemetry in the plugin"),
            "codex": ("partial", "telemetry via seam; doctor reports hook result", "no host-level telemetry in the hook itself"),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam records telemetry on every compress (engine.py:1362 record_compression) and dsh.py:last_saves reads the seam stats log",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no telemetry", "no telemetry in napi"),
        },
    },
    {
        "id": "config",
        "name": "config resolution & precedence",
        "group": "Telemetry / config",
        "what_full": "Single resolve() feeds engine limits, store, recovery, adapters; precedence SUTRA_MODE > mode file > SUTRA_SEARCH > balanced; invalid values warn and fall back; per-call re-resolution.",
        "surfaces": {
            "engine": ("full",
                       "config.py:564 resolve() returns one Config; config.py:_resolve_mode precedence (SUTRA_MODE env > mode file > SUTRA_SEARCH > balanced); per-call re-resolution (config.py docstring)",
                       ""),
            "cli": ("full", "scripts/sutra-cli.py:110 process_text(cfg=config.resolve())", ""),
            "mcp": ("full", "scripts/sutra-mcp-server.py:97 -> core.process_text resolves config", ""),
            "hermes": ("full", "__init__.py:142 configuration() -> config.resolve(); per call", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam resolves config", ""),
            "openclaw": ("partial", "openclaw_plugin.js:281 readSeamLimits asks `sutra config --json` once per process for the native path and forwards SUTRA_MODE/SUTRA_STORE_DIR env to the CLI subprocess; seam resolves config",
                         "plugin forwards/reads resolved config, does not implement precedence itself"),
            "opencode": ("partial", "opencode_plugin.js:309 readSeamLimits resolves the live configuration through `python -m sutra config --json` once per process and passes it to the native binding; :254 falls back to `sutra compress`, which resolves config per call",
                         "plugin asks the CLI for the live configuration and uses the install-time snapshot only when that probe is unavailable"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam resolves config", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), which resolves config per call (config.py:564); the generated config bakes no mode, so mode resolves from SUTRA_MODE, the mode file or the default unless an explicit bundle mode overrides it (dsh_host_index.js:47-54), and SUTRA_STORE_DIR is forwarded in the seam env (dsh_host_index.js:56)",
                    "same engine answer via the CLI seam; the surface does not implement config precedence in its own process"),
            "napi": ("partial",
                     "rust/sutra-node/src/lib.rs:77 process_result takes resolved settings (byte budgets, store path, TTL, mode/policy/search settings, reuse, token budget and quota); pipeline.rs configuration_is_reproducible accepts only balanced defaults; napi does not resolve env or config precedence itself",
                     "host plugins resolve config through `config --json` and pass values explicitly; unsupported settings decline to the Python seam"),
        },
    },
    {
        "id": "request-side",
        "name": "request-side optimisation (llm_request / shorten-results)",
        "group": "Request side",
        "what_full": "Older tool results in the outbound request are shortened to head/tail+marker against a recovery id; newest messages never touched; stored conversation not modified; mode-enabled in balanced/aggressive/beast (25%/10%/0% savings floors), disabled in off; explicit SUTRA_PROMPT=0 override; legacy SUTRA_SEARCH path keeps opt-in SUTRA_PROMPT=1; mode-gated caps.",
        "surfaces": {
            "engine": ("partial",
                       "engine provides retention + restore (core.restore) the request stage relies on; prompt.py:889 prepare performs the actual trimming (orchestrator.optimize_context for selection)",
                       "request-stage decision lives in prompt.py/orchestrator, not engine.compress"),
            "cli": ("missing", "scripts/sutra-cli.py is a subprocess filter; no outbound request", "not applicable"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py has no request stage", "not applicable"),
            "hermes": ("full",
                       "__init__.py:229 request_middleware (llm_request frame) -> prompt.py:889 prepare; mode-enabled request profile from ModePolicy.request (mode_policy.py), balanced 25% savings floor, off disables it; SUTRA_PROMPT=0 advanced override (config.py:564 resolve); preview caps PROMPT_CAPS_BY_MODE",
                       "verified by tests/test_mode_policy.py and tests/test_hermes_dispatch.py (mode defaults and explicit overrides)"),
            "claude_code": ("missing", "Claude Code has no boundary that receives the assembled provider request (integrations.md)", "not available"),
            "openclaw": ("missing", "openclaw_plugin.js has no request-stage hook", "not available"),
            "opencode": ("partial",
                         "opencode_plugin.js:855 experimental.chat.messages.transform collects large part.state.output and runs `sutra shorten-results` (cli.py:1251)",
                         "plugin-contract tested (tests/test_opencode_request_stage.py); live-session verification of the request stage is still pending"),
            "codex": ("missing", "Codex has no request-stage hook (integrations.md)", "not available"),
            "dsh": ("missing", "dsh.py: no request stage; harness exposes agent/request as a model route, not the outbound array (dsh.py docstring)", "deliberately absent"),
            "napi": ("missing", "rust/sutra-node exposes no request-stage napi function", "not available"),
        },
    },
    {
        "id": "ledger",
        "name": "adaptive / ledger failure path",
        "group": "Adaptive / concurrency",
        "what_full": "failure.Ledger counts hard failures per (strategy, shape); after 3 consecutive failures a strategy is skipped for that shape only; a success resets; durable JSONL sink optional.",
        "surfaces": {
            "engine": ("full",
                       "failure.py:98 Ledger; failure.py:284 record_attempts feeds evaluations; orchestrator.py:_run_plan passes ledger to optimize; failure.py:41 shape()",
                       "DISABLE_AFTER=3 (failure.py:14)"),
            "cli": ("full", "same seam (engine.py:1650 compress uses ledger)", ""),
            "mcp": ("full", "same seam (scripts/sutra-mcp-server.py:97)", ""),
            "hermes": ("full", "__init__.py:195 tool_execution -> seam search with ledger", ""),
            "claude_code": ("full", "scripts/sutra-claude-code-hook.py:138 -> seam", ""),
            "openclaw": ("partial", "delegates to `sutra compress` seam (openclaw_plugin.js:433 compressOnce)", "no ledger in the plugin"),
            "opencode": ("partial", "delegates to `sutra compress` seam (opencode_plugin.js:400 compressOnce)", "no ledger in the plugin"),
            "codex": ("full", "scripts/sutra-codex-hook.py:97 -> seam", ""),
            "dsh": ("partial",
                    "post-execute runs `python -m sutra process-result` (dsh_host_index.js:435-485), so the engine seam applies the failure ledger (failure.py:98); pre-execute also consults it via `python -m sutra pre-execute` (dsh_host_index.js:225)",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("missing", "rust/sutra-core/src/pipeline.rs process_text has no ledger", "no failure tracking in napi"),
        },
    },
    {
        "id": "concurrency",
        "name": "concurrency behaviour",
        "group": "Adaptive / concurrency",
        "what_full": "Store writes serialized (per-instance RLock) with in-process accounting; reuse index locked per process; fence cache locked; temp files unique per pid+counter; no fsync (lost entry reported missing).",
        "surfaces": {
            "engine": ("full",
                       "store.py:195 _write_lock (RLock) and :85 _ACCOUNTING_LOCK; reuse.py:49 _LOCK; optimize.py:198 _FENCE_LOCK; host temp uniqueness rust/sutra-store/src/lib.rs:10 TEMP_COUNTER atomic",
                       ""),
            "cli": ("full", "one process per invocation; store locks serialize (store.py:195 _write_lock, used at :508)", ""),
            "mcp": ("full", "one server process per profile; store locks serialize (store.py:195 _write_lock, used at :508)", ""),
            "hermes": ("full", "store locks per plugin instance (store.py:195 _write_lock, used at :508); reuse index locked (reuse.py:49)", ""),
            "claude_code": ("partial", "hook is a per-call process; store locks serialize access", "per-call process limits concurrency but store is shared"),
            "openclaw": ("partial", "one subprocess per oversized result (15 s timeout) with native binding fast path first when available; store locks serialize", "subprocess per result or in-process native binding"),
            "opencode": ("partial", "one subprocess per oversized result (15 s timeout) with native binding fast path first when available; store locks serialize", "subprocess per result or in-process native binding"),
            "codex": ("partial", "hook is a per-call process; store locks serialize", "per-call process"),
            "dsh": ("partial",
                    "one process per oversized result (4 s timeout) and store locks serialize (store.py:195 _write_lock, used at :508); the seam's concurrency behaviour is what dsh runs",
                    "delegates to the CLI seam (dsh_host_index.js:435-485 `python -m sutra process-result`), so the host receives the engine's answer; the surface does not implement it in process"),
            "napi": ("partial", "sutra_store::retain creates unique temp files and keeps concurrent writes recoverable", "store retention not locked in napi"),
        },
    },
    {
        "id": "hybrid-controller",
        "name": "request-wide hybrid optimizer (weighted greedy controller)",
        "group": "Request side",
        "what_full": "Active modes optimize the whole outbound provider request via hybrid.optimize_request: one immutable baseline, prompt.prepare tool_results then greedy preserve-gated layers (instructions, tool_catalog, assistant_history, tool_history, memory, policy), relative weighted token cost with cache-penalty guard, combined savings floor, idempotence and fail-open; off and legacy profiles disable it.",
        "surfaces": {
            "engine": ("partial",
                       "hybrid.py:3034 optimize_request; hybrid.py:100 weighted_cost; hybrid.py:32 CostWeights; mode_policy.py:70 HybridPolicy; core.process_result runs only the tool-result path and does not receive an outbound request",
                       "request-wide decision lives in hybrid.py and prompt.py, not engine.compress"),
            "cli": ("full",
                    "cli.py:1385 _optimize_request calls hybrid.py:3034 optimize_request and prints the JSON report (cli.py:1344); cli.py:1465 _shorten_spoken_results also calls optimize_request; cli.py:2557 dispatch",
                    "runs in the CLI process; invalid stdin exits 1 and a controller failure returns the original object with changed=false"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore; no request-stage tool", "not applicable: MCP has no outbound request seam"),
            "hermes": ("full",
                       "__init__.py:235 request_middleware calls hybrid.optimize_request (__init__.py:263-268) with cfg and store retainer; returns None when unchanged",
                       "full request (messages/system/tools/memory); tests/test_hybrid_hosts.py::test_hermes_middleware_runs_the_hybrid_layer_on_a_full_request"),
            "claude_code": ("missing", "scripts/sutra-claude-code-hook.py is a PostToolUse result hook; no outbound request boundary", "host exposes no request hook; route through sutra proxy for request-wide layers"),
            "openclaw": ("missing", "openclaw_plugin.js registers before_tool_call, after_tool_call, tool_result_persist, agentToolResultMiddleware and message_sending; none receives the assembled provider request", "tool-result and message-sending stages only; no request-wide claim"),
            "opencode": ("partial",
                         "opencode_plugin.js:642 and :723 gate writable spoken text behind SUTRA_OPENCODE_SPOKEN_TEXT; cli.py:1465 _shorten_spoken_results calls hybrid.optimize_request; default path cli.py:1640 prompt.prepare_structured",
                         "opt-in spoken_texts path runs hybrid on writable system/developer/assistant spoken text plus tool results; top-level system prompt and tool catalog are absent from messages.transform"),
            "codex": ("missing", "scripts/sutra-codex-hook.py is a PostToolUse hook; no outbound request boundary", "host exposes no request hook; route through sutra proxy for request-wide layers"),
            "dsh": ("missing", "dsh_host_index.js wires tools/pre-execute and tools/post-execute; no outbound request array seam", "harness exposes no request array; route through sutra proxy if needed"),
            "napi": ("missing", "rust/sutra-node exposes processResult and pass functions only; no hybrid request API", "request-wide controller is Python-only"),
        },
    },
    {
        "id": "hybrid-prose",
        "name": "request-wide prose compaction (instructions / memory)",
        "group": "Request side",
        "what_full": "Deterministic preserve-gated prose compaction (prose.py) of system/developer instructions (including nested text blocks) and memory entries in active modes; keeps code fences, inline code, markers, quotes, templates and protected spans; accepts only a strictly smaller candidate; deterministic in-process compaction without a recovery marker/id; off and legacy profiles disable it.",
        "surfaces": {
            "engine": ("partial",
                       "prose.py:120 compact_text and :165 compact_tool_description require preserve.preservation_ok (prose.py:153/205); hybrid.py:633 _layer_instructions and :2383 _layer_memory invoke them; core.process_result does not call prose.py",
                       "request prose layers run in hybrid.py, not engine.compress"),
            "cli": ("full",
                    "cli.py:1385 _optimize_request calls hybrid.optimize_request over the full request, including system/instructions and memory; controller failure returns original unchanged",
                    "tests/test_prose.py covers prose preservation; tests/test_hybrid.py covers instruction and memory layers"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore", "not applicable: no outbound request seam"),
            "hermes": ("full",
                       "__init__.py:235 request_middleware calls hybrid.optimize_request, which runs _layer_instructions and _layer_memory",
                       "tests/test_prose.py::test_hybrid_instructions_layer_preserves_fenced_system_whitespace and ::test_hybrid_instructions_layer_compacts_nested_text_blocks"),
            "claude_code": ("missing", "PostToolUse hook only; system/instructions and memory are not part of a tool result", "host exposes no request hook"),
            "openclaw": ("missing", "no assembled-request hook; tool-result middleware and message_sending only", "no request-wide seam"),
            "opencode": ("partial",
                         "opencode_plugin.js:642 and :723 send writable system/developer/assistant spoken text when SUTRA_OPENCODE_SPOKEN_TEXT=1; cli.py:1465 _shorten_spoken_results builds synthetic messages and calls hybrid.optimize_request; memory is absent",
                         "only opt-in writable spoken text; top-level system prompt and memory fields are absent"),
            "codex": ("missing", "PostToolUse hook only; no request-wide seam", "host exposes no request hook"),
            "dsh": ("missing", "dsh_host_index.js exposes pre/post tool stages, not the outbound request array", "no request-wide seam"),
            "napi": ("missing", "rust/sutra-node has no hybrid request or prose layer API", "request-wide controller is Python-only"),
        },
    },
    {
        "id": "hybrid-tool-catalog",
        "name": "tool catalog schema annotation stripping and description caps",
        "group": "Request side",
        "what_full": "Active modes strip `$schema` keys recursively from tool parameters/input_schema and compact/cap top-level and nested description strings (16/8 bytes in balanced, aggressive and beast); names, title, $id, $schema_extra, schema structure, required, enum, default, types and key order stay unchanged; no recovery marker or id.",
        "surfaces": {
            "engine": ("partial",
                       "hybrid.py:689 _layer_tool_catalog; hybrid.py:303 _strip_schema_annotations; hybrid.py:335 _compact_descriptions; mode_policy.py:86-88 schema fields and :203-226 mode caps; not in core.process_result",
                       "tool-catalog layer runs in hybrid.py, not engine.compress"),
            "cli": ("full",
                    "cli.py:1385 _optimize_request runs hybrid.optimize_request over a full request including tools",
                    "tests/test_hybrid.py::test_tool_catalog_strips_only_schema_annotation_and_caps_descriptions and ::test_schema_annotation_removal_saves_bytes_without_changing_contract"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py has no request-stage tool", "not applicable"),
            "hermes": ("full",
                       "__init__.py:235 request_middleware passes the full request, including tools, to hybrid.optimize_request",
                       "tests/test_hybrid.py::test_tool_catalog_compacts_nested_descriptions_and_preserves_structure"),
            "claude_code": ("missing", "PostToolUse hook only; tool catalog is not part of a tool result", "host exposes no request hook"),
            "openclaw": ("missing", "openclaw_plugin.js has no assembled-request hook", "tool catalog absent from its seams"),
            "opencode": ("missing", "experimental.chat.messages.transform payload has no top-level tools list", "top-level tool catalog is outside that payload; use Hermes or the proxy"),
            "codex": ("missing", "PostToolUse hook only; no request-wide seam", "host exposes no request hook"),
            "dsh": ("missing", "dsh_host_index.js exposes tool stages, not the outbound request array", "no request-wide seam"),
            "napi": ("missing", "rust/sutra-node has no tool-catalog rewrite API", "request-wide controller is Python-only"),
        },
    },
    {
        "id": "hybrid-history",
        "name": "recoverable request history compaction (assistant / tool history)",
        "group": "Request side",
        "what_full": "Older assistant messages outside keep-last (prose or recoverable preview with retained marker, dependency/citation protection, fence-safe) and extra older tool results beyond the request-stage cap via tool_history (no-op without a retainer; container/metadata preserving); marker ids only after selection and final floor; user task and protocol groups protected; off and legacy profiles disable it.",
        "surfaces": {
            "engine": ("partial",
                       "hybrid.py:1982 _layer_assistant_history; hybrid.py:2195 _layer_tool_history; hybrid.py:3034 optimize_request; placeholder replacement hybrid.py:2580-2610; core.process_result does not run request history layers",
                       "request history layers run in hybrid.py, not engine.compress"),
            "cli": ("full",
                    "cli.py:1385 _optimize_request and cli.py:1465 _shorten_spoken_results call hybrid.optimize_request with the store retainer",
                    "tests/test_hybrid_hosts.py::test_shorten_results_spoken_texts_extension_compacts_old_assistant_text; tests/test_hybrid.py covers history recovery"),
            "mcp": ("missing", "scripts/sutra-mcp-server.py exposes only sutra_compress/sutra_restore", "not applicable"),
            "hermes": ("full",
                       "__init__.py:235 request_middleware calls hybrid.optimize_request over the full message list",
                       "tests/test_hybrid_hosts.py::test_hermes_middleware_tool_history_trims_beyond_request_cap"),
            "claude_code": ("missing", "PostToolUse hook sees one result, not the request history", "host exposes no request hook"),
            "openclaw": ("missing", "no assembled-request hook; tool-result middleware and message_sending only", "no request-wide seam"),
            "opencode": ("partial",
                         "opencode_plugin.js:642 and :723 opt-in spoken assistant/system/developer text; cli.py:1465 _shorten_spoken_results calls hybrid.optimize_request; default path cli.py:1640 prompt.prepare_structured",
                         "opt-in spoken_texts path covers assistant text and tool results; other history shapes depend on the host payload"),
            "codex": ("missing", "PostToolUse hook only; no request history seam", "host exposes no request hook"),
            "dsh": ("missing", "dsh_host_index.js exposes tool stages, not the outbound request array", "no request-wide seam"),
            "napi": ("missing", "rust/sutra-node has no request-history API", "request-wide controller is Python-only"),
        },
    },
    {
        "id": "policy-guidance",
        "name": "policy guidance (uniform host carrier / conditional request layer)",
        "group": "Request side",
        "what_full": "Mode-derived bounded cost policy is delivered by every supported host while SUTRA is active (default compact: lean balanced, tiny aggressive/beast; off empty): Hermes uses its per-session system section with request middleware fallback, Claude Code and Codex use SessionStart hooks, OpenCode/OpenChamber use system/context hooks, OpenClaw uses before_prompt_build, DeepSeek Harness uses a system-prompt section, and CLI/MCP expose it; the hybrid request policy layer injects only with explicit expected-output benefit and skips requests already carrying the marker; idempotent `SUTRA cost policy` marker; never overwrites unmodeled system content or host/task/repo precedence.",
        "surfaces": {
            "engine": ("partial",
                       "hybrid.py _layer_policy and optimize_request gating; policy.section (policy.py); core.process_result does not add policy",
                       "host carriers are adapters; request policy layer lives in hybrid.py"),
            "cli": ("full",
                    "cli.py _policy_command reports the resolved section/variant/carrier; _optimize_request adds policy once with --inject-policy or expected-output benefit",
                    "tests/test_policy_uniform.py::test_cli_and_mcp_policy_visibility and tests/test_hybrid.py::test_policy_layer_requires_explicit_output_benefit"),
            "mcp": ("full",
                    "scripts/sutra-mcp-server.py exposes sutra_policy while the carrier is active and returns the resolved text",
                    "tests/test_policy_uniform.py::test_cli_and_mcp_policy_visibility"),
            "hermes": ("full",
                       "__init__.py policy.register(ctx) registers the bounded session section through register_system_prompt_section; request_middleware appends it when the section API is absent",
                       "tests/test_policy.py and tests/test_policy_uniform.py::test_hermes_section_and_fallback_give_the_same_text_once"),
            "claude_code": ("full",
                            "claude_code.py add_hook writes PostToolUse and SessionStart; scripts/sutra-claude-code-hook.py returns additionalContext for SessionStart",
                            "tests/test_policy_uniform.py::test_claude_session_start_hook_and_installer_carry_policy"),
            "openclaw": ("full",
                         "openclaw_plugin.js before_prompt_build returns appendSystemContext; render_manifest declares conversationAccess",
                         "tests/test_policy_uniform.py::test_openclaw_before_prompt_build_and_manifest_carry_policy"),
            "opencode": ("full",
                         "opencode_plugin.js experimental.chat.system.transform and v2 context hook deliver the section once",
                         "tests/test_policy_uniform.py::test_opencode_system_transform_and_v2_context_deliver_once"),
            "codex": ("full",
                      "codex.py _install_hook writes PostToolUse and SessionStart; scripts/sutra-codex-hook.py returns additionalContext for SessionStart",
                      "tests/test_policy_uniform.py::test_codex_session_start_hook_and_installer_carry_policy"),
            "dsh": ("full",
                    "dsh_host_index.js registers a sutra:cost-policy systemPrompt section resolved from the Python policy seam",
                    "tests/test_policy_uniform.py::test_dsh_system_prompt_section_carries_policy_once"),
            "napi": ("missing", "rust/sutra-node has no policy or prompt-section API", "policy is Python/host-adapter only"),
        },
    },
]

TOTAL = len(CAPABILITIES)
N_SURFACES = len(SURFACE_KEYS)


def count(status):
    return sum(1 for c in CAPABILITIES for s in SURFACE_KEYS if c["surfaces"][s][0] == status)


counts = {st: count(st) for st in ("full", "partial", "missing", "unverified")}
total_cells = TOTAL * N_SURFACES

json_doc = {
    "schema": "sutra-capability-matrix-1",
    "generated_by": "scripts/gen_capability_matrix.py",
    "repository": "https://github.com/g0GobliN/sutra",
    "capability_count": TOTAL,
    "surface_count": N_SURFACES,
    "cells": total_cells,
    "counts": counts,
    "runtime_routes": {
        "automatic_hosts": ["hermes", "claude_code", "opencode", "openclaw", "codex", "dsh"],
        "note": "\n".join(RUNTIME_ROUTES),
    },
    "surfaces": SURFACE_LABELS,
    "capabilities": [
        {
            "id": c["id"],
            "name": c["name"],
            "group": c["group"],
            "what_full": c["what_full"],
            "surfaces": {
                s: {"status": st, "evidence": ev, "note": note}
                for s, (st, ev, note) in c["surfaces"].items()
            },
        }
        for c in CAPABILITIES
    ],
}

# ---- markdown ----
def status_cell(st, ev, note):
    tag = {"full": "**full**", "partial": "**partial**", "missing": "**missing**",
           "unverified": "*unverified*"}[st]
    parts = [f"{tag} — {ev}"]
    if note:
        parts.append(f"_Note:_ {note}")
    return " ".join(parts)

lines = []
lines.append("# SUTRA capability matrix")
lines.append("")
lines.append("Every engine capability x every integration surface. Each cell is `full`, "
             "`partial`, `missing`, or `unverified` with a `file:line` evidence reference. "
             "`full` means the capability is implemented and reachable on that surface with "
             "code evidence; `partial` means it is delegated to another surface, an optional "
             "accelerator handles only part of it, or only a subset is present; `missing` means "
             "it is not present on that surface; `unverified` means no direct evidence was "
             "traced. `full` requires the engine's code to run in the surface's own process — "
             "it imports the package or links the Rust core. A per-call hook script that imports "
             "the engine is `full`: it is the SUTRA process itself, not a spawn of another "
             "surface. `partial` means the surface shells out to another surface's entry point "
             "(`sutra compress`, `python -m sutra …`), an optional in-process accelerator "
             "handles only part of the configuration, or only a subset is implemented.\n")
lines.append("")
lines.append("## Runtime routes and parity")
lines.append("")
lines.extend(RUNTIME_ROUTES)
lines.append("")
lines.append("## Counts")
lines.append("")
lines.append(f"- Capabilities: {TOTAL}")
lines.append(f"- Surfaces: {N_SURFACES}")
lines.append(f"- Cells: {total_cells}")
lines.append(f"- full: {counts['full']}, partial: {counts['partial']}, "
             f"missing: {counts['missing']}, unverified: {counts['unverified']}")
lines.append("")
lines.append("## Surfaces")
for k, label in SURFACES:
    lines.append(f"- **{k}** — {label}")
lines.append("")
lines.append("## Capability groups")
lines.append("")
lines.append("- Modes: mode off, mode balanced, mode aggressive, mode beast.")
lines.append("- Strategies / formulas: wording, ponytail, SPC, SROF, SEOF, SACE, SMESP, combined strategy search.")
lines.append("- Detection / classification: payload classification, parser detection (30 parsers), ANSI cleanup, repetition collapse, head/tail elision, JSON, traceback handling, diff protection, patch detection.")
lines.append("- Safety / recovery: protected-content preservation, validation, recovery (sutra_restore; TTL/size limits), retention / store, reuse cache, redundancy checks.")
lines.append("- Telemetry / config: telemetry / stats, config resolution & precedence.")
lines.append("- Request side: request-side optimisation, request-wide hybrid optimizer, request-wide prose compaction, tool catalog schema/description caps, recoverable request history, policy guidance.")
lines.append("- Adaptive / concurrency: adaptive / ledger failure path, concurrency behaviour.")
lines.append("")
lines.append("## Matrix")
lines.append("")
lines.append("| Capability | " + " | ".join(lbl for _, lbl in SURFACES) + " |")
lines.append("|" + "".join(" --- |" for _ in range(1 + N_SURFACES)))
for c in CAPABILITIES:
    cells = [status_cell(*c["surfaces"][s]) for s in SURFACE_KEYS]
    lines.append(f"| **{c['name']}** ({c['id']}) | " + " | ".join(cells) + " |")
lines.append("")
lines.append("## Per-capability detail")
for c in CAPABILITIES:
    lines.append(f"### {c['name']} (`{c['id']}`) — {c['group']}")
    lines.append("")
    lines.append(f"Full means: {c['what_full']}")
    lines.append("")
    for s in SURFACE_KEYS:
        st, ev, note = c["surfaces"][s]
        lines.append(f"- **{SURFACE_LABELS[s]}**: {status_cell(st, ev, note)}")
    lines.append("")
lines.append("## Gap list")
lines.append("")
lines.append("Selected `partial` / `missing` / `unverified` gaps, especially where a status could be "
             "misread as reduced behavior: what the user loses, whether the host makes it impossible "
             "(citing `docs/guides/universal-integration.md` / `docs/integrations/integrations.md`) or SUTRA has simply not "
             "wired it, and the smallest change that would close it.")
lines.append("")
gap_rows = [
    ("napi x modes (off/balanced/aggressive/beast)", "napi",
     "The native accelerator answers only the balanced default; a host using napi for off/aggressive/beast or a token budget declines to the Python seam, so it still receives the right answer but loses the in-process speedup for those modes.",
     "Accelerator coverage, not behavior loss: napi.process_result already accepts mode/policy/search/reuse/max_tokens settings and configuration_is_reproducible declines anything it cannot reproduce exactly. Smallest change: extend the native path for more mode settings or keep the Python fallback as the correctness path."),
    ("napi x JSON (json-kept/json-fields/json-compact)", "napi",
     "The native JSON fast path answers only an object with exactly one qualifying large string field and no floats; list roots, multi-field documents, floats and compaction decline to the Python seam, so only the accelerator is unavailable for those shapes.",
     "Accelerator coverage, not data loss: compress_json_document parses the object before rewriting, re-serialises JSON and declines on ambiguity. Smallest change: extend native JSON handling to shared-budget fields/compaction with parity fixtures, or rely on the Python fallback."),
    ("napi x protected-content preservation (SPC)", "napi",
     "Native candidate edits are checked by preserve::preserved, which mirrors preservation_ok and returns None for ambiguous Unicode; those ambiguous inputs decline to Python. The accelerator therefore does not cover every input, but no unvalidated native rewrite is emitted.",
     "Accelerator coverage: tests/test_node_binding.py::test_native_refinement_preserves_inline_code covers the SPC rejection; smallest change is broader native preservation coverage or keeping the Python fallback for ambiguous input."),
    ("Hermes x request-stage deployment", "hermes",
     "The llm_request stage is implemented and repository-verified (tests/test_hermes_dispatch.py), but a gateway whose installed plugin copy predates it runs only the stages its plugin.yaml declares; `sutra doctor` reports copy=stale.",
     "Deployment state, not a capability gap. Smallest change: `sutra install --client hermes` and restart the gateway so the current plugin.yaml declares llm_request/post_api_request (hermes.py deployment)."),
    ("OpenCode x request-side optimisation", "opencode",
     "experimental.chat.messages.transform + shorten-results is implemented and plugin-contract tested, but not driven by a live OpenCode session; the live OpenCode evidence covers the tool stage and does not yet prove the request hook runs.",
     "Host verification state. Smallest change: run the OpenCode request-hook loop (scripts/ab/mock_provider.py against the installed plugin) and record the model-facing request bytes."),
    ("OpenCode / Codex / Claude Code x ponytail (pre-call skip)", "opencode/codex/claude_code",
     "The shipped adapters for these hosts have no pre-call stage (OpenCode's documented `tool.execute.before` is not wired or exercised), so they cannot skip a call that already ran; they compress results instead.",
     "Host limit for the shipped adapters (integrations.md pre-call-hook table). Cannot be closed by SUTRA without a wired, verified host pre-call boundary."),
    ("MCP clients x automatic interception", "mcp",
     "MCP servers see only requests addressed to themselves; no server-side hook for another server's result, so no automatic compression/recovery on the MCP surface alone.",
     "Host limit (integrations.md). Smallest change: none within SUTRA; the user must call sutra_compress or use a client-side hook/proxy."),
    ("Cursor x any automatic integration", "—",
     "No SUTRA adapter; Cursor's postToolUse only replaces MCP tool output, not built-in tool output.",
     "Host limit / no adapter. Smallest change: write a Cursor adapter (out of scope for this matrix)."),
    ("Post-call hosts x request-wide hybrid layers", "claude_code/codex/dsh/openclaw/mcp",
     "No boundary receives the assembled outbound request, so hybrid layers (instructions, tool catalog, history, memory, policy) do not run there; tool results still compress and recover.",
     "Host limit: these adapters expose result or pre-execute hooks only. Smallest change: route the host's provider base URL through `sutra proxy` or add a verified request hook if the host exposes one."),
]
lines.append("| Gap | Surface | What is lost | Why | Smallest change |")
lines.append("|---|---|---|---|---|")
for g in gap_rows:
    lines.append("| " + " | ".join(g) + " |")
lines.append("")
lines.append("Selected remaining gaps (one line each):")
lines.append("1. napi answers only the balanced default and declines off/aggressive/beast or a `max_tokens` budget to the Python seam; the host gets the same answer, but the native accelerator is not used for those settings.")
lines.append("2. napi JSON handles one qualifying field in an object and declines list/multi-field/float/compaction shapes to Python; no payload loses safety, but native speedup does not cover those shapes.")
lines.append("3. napi SPC validates native candidate edits with preserve::preserved and declines ambiguous Unicode to Python; residual gap is accelerator coverage, not a missing safety check.")
lines.append("4. Hermes request-stage is implemented but not deployed on gateways whose plugin copy predates it (copy=stale).")
lines.append("5. The OpenCode request-stage hook remains unverified live; OpenCode tool-stage and OpenClaw 2026.12.4 tool-result evidence are recorded separately.")
lines.append("6. Post-call-only hosts (Claude Code, Codex, DeepSeek Harness, OpenClaw, MCP) have no assembled-request seam, so request-wide hybrid layers require routing through `sutra proxy`.")
lines.append("")
lines.append("## Evidence samples")
lines.append("")
lines.append("The key gap cells (napi modes, napi JSON, napi SPC, OpenClaw automatic trim, "
             "Hermes request stage) cite their `file:line` evidence directly in the matrix above.")
lines.append("")
lines.append("## Method")
lines.append("")
lines.append("Every cell cites `file:line` evidence together with the symbol or function name "
             "it points at; no cell is inferred from a binary on PATH or from documentation alone. "
             "Line numbers are recorded when a cell is authored and can drift as the code moves; "
             "the file and symbol names are the stable evidence. `ruff check .` and "
             "`python3 scripts/check_github_config.py` run clean.")
lines.append("")
lines.append("## Provenance")
lines.append("")
lines.append("This document and `docs/reference/capability-matrix.json` are generated by "
             "`scripts/gen_capability_matrix.py` from one shared data structure. The generator "
             "embeds the evidence strings and does not recompute line numbers, so verify the cited "
             "symbols when code moves and re-run it rather than editing either output by hand.")

md = "\n".join(lines) + "\n"

with open("docs/reference/capability-matrix.md", "w", encoding="utf-8") as f:
    f.write(md)
with open("docs/reference/capability-matrix.json", "w", encoding="utf-8") as f:
    json.dump(json_doc, f, indent=2)
    f.write("\n")

print("Wrote docs/reference/capability-matrix.md and docs/reference/capability-matrix.json")
print(f"Capabilities: {TOTAL}, Surfaces: {N_SURFACES}, Cells: {total_cells}")
print(f"Counts: full={counts['full']} partial={counts['partial']} missing={counts['missing']} unverified={counts['unverified']}")
